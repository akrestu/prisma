"""Setiap halaman dashboard & admin berjalan tanpa error dengan data asli, dan hak akses dihormati."""
from __future__ import annotations

import datetime as dt

import pytest
from streamlit.testing.v1 import AppTest

from auth import security
from auth.access import ADMIN, SITE_MANAGER, VIEWER, load_user
from core import ingest as ing
from core.targets import import_targets
from db import models as m
from db import repo

from .conftest import APP_DIR, TARGET

DASHBOARDS = ["overview", "hourly", "pa_ua", "time_distribution", "reliability", "production_ob", "coal_getting",
              "loader_fleet", "fuel", "data_quality"]
ADMIN_PAGES = ["users_roles", "targets_plan", "pm_interval", "sites_mapping", "audit_log", "unit_population", "operators"]


@pytest.fixture()
def world(db_session, sample_bytes, monkeypatch):
    from core.config import database_url
    s = db_session
    ing.ingest(s, sample_bytes, "Eq.Event.xlsb", username="t")
    if TARGET.exists():
        import_targets(s, TARGET.read_bytes())
    for us in s.query(m.UploadSite).filter(m.UploadSite.site_code != "UNMAPPED"):
        ing.publish(s, us, None, "t")
    security.create_user(s, "adm", "Adm", ADMIN, "Tambang-2026x", all_sites=True)
    security.create_user(s, "sm", "SM", SITE_MANAGER, "Tambang-2026x", sites=["WBK-BAU"])
    security.create_user(s, "vw", "VW", VIEWER, "Tambang-2026x", all_sites=True)
    s.commit()
    monkeypatch.setenv("DATABASE_URL", database_url(test=True))
    return s


def run(page, user):
    folder = "dashboard" if page in DASHBOARDS else "admin"
    at = AppTest.from_file(str(APP_DIR / f"pages/{folder}/{page}.py"), default_timeout=180)
    at.session_state["user"] = user
    at.session_state["f_period"] = "mtd"   # figures of the test data month, not the default (this month)
    at.run()
    return at


@pytest.mark.parametrize("page", DASHBOARDS + ADMIN_PAGES)
def test_page_runs_for_admin(world, page):
    at = run(page, load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    assert not any("do not have access" in e.value for e in at.error)


@pytest.mark.parametrize("page", DASHBOARDS + ADMIN_PAGES)
def test_page_runs_on_fresh_install(db_session, monkeypatch, page):
    """A new server has no data yet: every page must still open (pm_interval used to crash on empty frames)."""
    from core.config import database_url
    security.create_user(db_session, "adm", "Adm", ADMIN, "Tambang-2026x", all_sites=True)
    db_session.commit()
    monkeypatch.setenv("DATABASE_URL", database_url(test=True))
    at = run(page, load_user(db_session, "adm"))
    assert not at.exception, [e.value for e in at.exception]


def test_viewer_sees_dashboards_not_admin(world):
    vw = load_user(world, "vw")
    assert not run("overview", vw).exception
    for page in ADMIN_PAGES:
        assert any("do not have access" in e.value for e in run(page, vw).error)


def test_site_manager_scope_on_dashboard_and_targets(world):
    sm = load_user(world, "sm")
    at = run("overview", sm)
    assert not at.exception
    assert at.multiselect(key="f_site").options == ["WBK-BAU"]
    at = run("targets_plan", sm)
    assert not at.exception
    assert at.selectbox(key="tgt_site").options == ["WBK-BAU"]
    assert any("do not have access" in e.value for e in run("users_roles", sm).error)


def test_overview_numbers_weighted_across_sites(world):
    at = run("overview", load_user(world, "adm"))
    vals = {mt.label: mt.value for mt in at.metric}
    # MAS (T 63.252 jam, PA 71,07%) + BAU (T 35.028 jam, PA 54,49%) berbobot jam = 65,16%
    assert vals["PA (%)"] == "65.2%"
    assert vals["OB (BCM)"] == "778,796"
    assert vals["Coal (t)"] == "93,724.8"  # excludes tickets with an unknown loader (UNMAPPED 984.3 t)


def run_path(path, user):
    at = AppTest.from_file(str(APP_DIR / path), default_timeout=180)
    at.session_state["user"] = user
    at.run()
    return at


def test_data_explorer_scoped_to_user_sites(world):
    at = run_path("pages/data/explorer.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    at = run_path("pages/data/explorer.py", load_user(world, "sm"))  # Site Manager BAU
    assert not at.exception
    assert at.multiselect(key="dx_site").options == ["WBK-BAU"]
    df = at.dataframe[0].value
    assert len(df) and set(df["site"]) == {"WBK-BAU"}


def test_delete_data_admin_only_per_dataset_and_keeps_settings(world):
    from sqlalchemy import func, select

    from core.validate import PRODUCTION_DATA
    assert any("do not have access" in e.value for e in run("delete_data", load_user(world, "vw")).error)
    at = run("delete_data", load_user(world, "adm"))
    assert not at.exception
    assert any("Pick the dataset" in i.value for i in at.info)            # nothing chosen → nothing to delete
    at.session_state["del_sets"] = [PRODUCTION_DATA]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    at.text_input[0].input("delete")  # wrong case → refused
    at.button[0].click().run()
    assert any("exactly" in e.value for e in at.error)
    assert world.scalar(select(func.count()).select_from(m.FactEvent)) > 0
    n_targets = world.scalar(select(func.count()).select_from(m.Target))
    at.text_input[0].input("DELETE")
    at.button[0].click().run()
    assert not at.exception
    world.expire_all()
    for model in (m.Upload, m.UploadSite, m.FactEvent, m.FactRitase, m.DQFinding):
        assert world.scalar(select(func.count()).select_from(model)) == 0
    assert world.scalar(select(func.count()).select_from(m.Target)) == n_targets
    assert world.scalar(select(func.count()).select_from(m.User)) == 3
    assert world.scalar(select(func.count()).select_from(m.AuditLog).where(m.AuditLog.action == "delete_data")) == 1


def test_data_prod_page_tabs_by_role(world):
    at = run_path("pages/data/upload.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Import", "Edit", "Template", "Export"]
    at = run_path("pages/data/upload.py", load_user(world, "sm"))   # Site Manager: template + export only
    assert not at.exception
    assert any("Only Admins and Data Officers can import" in i.value for i in at.info)
    assert any("Only Admins and Data Officers can edit" in i.value for i in at.info)
    assert at.multiselect(key="exp_sites").options == ["WBK-BAU"]
    assert any("do not have access" in e.value for e in run_path("pages/data/upload.py", load_user(world, "vw")).error)


def test_page_summary_escapes_html(monkeypatch):
    from core import dash
    shown = []
    monkeypatch.setattr(dash.st, "markdown", lambda body, **k: shown.append(body))
    dash.summary("<img src=x onerror=alert(1)> causes 32% of down hours")
    assert "<img" not in shown[0] and "&lt;img" in shown[0]


def test_tv_version_key_changes_when_a_target_value_is_edited(world):
    from pages.tv.screen import version_key
    before = version_key("WBK-MAS")
    t = world.query(m.Target).filter(m.Target.site == "WBK-MAS").first()
    t.uoa = 0.61
    world.commit()
    assert version_key("WBK-MAS") != before


def test_week_and_shift_filters_apply_to_production_fuel_and_stoppages(world):
    from sqlalchemy import func, select
    adm = load_user(world, "adm")
    at = run("overview", adm)
    full = {mt.label: mt.value for mt in at.metric}
    at.multiselect(key="f_week").select("Week 1").run()
    w1 = {mt.label: mt.value for mt in at.metric}
    assert not at.exception
    r = m.FactRitase
    ob_w1 = world.scalar(select(func.sum(r.volume)).where(r.material_group == "OB", func.extract("day", r.date) <= 7,
                                                           r.site != "UNMAPPED"))
    assert w1["OB (BCM)"] == f"{ob_w1:,.0f}" and w1["OB (BCM)"] != full["OB (BCM)"]
    assert w1["Fuel (L)"] != full["Fuel (L)"]
    assert w1["MTBS (hrs)"] != full["MTBS (hrs)"]
    at.segmented_control(key="f_shift").set_value(["DS"]).run()   # stoppages follow the shift too
    assert {mt.label: mt.value for mt in at.metric}["MTTR (hrs)"] != w1["MTTR (hrs)"]


def test_filters_restore_from_url_and_are_remembered(world):
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/overview.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.query_params["site"] = "WBK-BAU"
    at.query_params["period"] = "last7"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.multiselect(key="f_site").value == ["WBK-BAU"]
    assert at.selectbox(key="f_period").value == "last7"
    head = next(x.value for x in at.markdown if "last 7 days" in x.value)
    assert "WBK-BAU" in head and "– 23 Sep 2026" in head
    world.expire_all()                               # remembered for the account without pressing anything
    saved = world.query(m.User).filter(m.User.username == "adm").one().default_filters
    assert saved["f_site"] == ["WBK-BAU"] and saved["f_period"] == "last7"
    # a new session without URL parameters (refresh after sign-in, another device) opens with the same filters
    at2 = run("overview", load_user(world, "adm"))
    assert at2.multiselect(key="f_site").value == ["WBK-BAU"]


def test_custom_range_keeps_the_first_click(world):
    """The range picker reruns after its first click with one date: it must stay, or the second click is lost."""
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/production_ob.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.query_params.update({"period": "custom", "from": "2026-09-01", "to": "2026-09-10"})
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    at.date_input(key="f_range").set_value((dt.date(2026, 9, 5),)).run()      # first click of a new range
    assert not at.exception, [e.value for e in at.exception]
    assert tuple(at.date_input(key="f_range").value) == (dt.date(2026, 9, 5),)
    world.expire_all()                               # the half-picked range is not remembered for the account
    saved = world.query(m.User).filter(m.User.username == "adm").one().default_filters
    assert saved["f_range"] == ["2026-09-01", "2026-09-10"]
    at.date_input(key="f_range").set_value((dt.date(2026, 9, 5), dt.date(2026, 9, 8))).run()   # second click
    assert not at.exception, [e.value for e in at.exception]
    assert any("5 – 8 Sep 2026" in x.value for x in at.markdown)


def test_compare_shows_change_against_previous_period(world):
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/overview.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.query_params["period"] = "last7"
    at.query_params["cmp"] = "1"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.toggle(key="f_cmp").value is True
    assert any("compared with" in x.value for x in at.markdown)
    assert any("vs previous" in c.value for c in at.caption)


def _earlier_month(s, site="WBK-BAU"):
    """A copy of one site's month, one month earlier, published: a date range now crosses two months."""
    from sqlalchemy import text
    us = s.query(m.UploadSite).filter(m.UploadSite.site_code == site).first()
    month = (us.month - dt.timedelta(days=1)).replace(day=1)
    new = m.Upload(filename="prev", sha256="p" * 64, month=month, summary={})
    s.add(new)
    s.flush()
    for model in (m.FactEvent, m.FactRitase, m.FactCoalTicket, m.FactFuel):
        cols = [c.key for c in model.__table__.columns if c.key not in ("id", "upload_id", "month", "date")]
        names = ",".join(f'"{c}"' for c in cols)
        s.execute(text(f'insert into {model.__tablename__} (upload_id,month,"date",{names}) '
                       f'select :u,:m,("date" - interval \'1 month\')::date,{names} from {model.__tablename__} '
                       "where upload_id=:o and site=:s"), {"u": new.id, "m": month, "o": us.upload_id, "s": site})
    s.add(m.UploadSite(upload_id=new.id, site_code=site, month=month, status="PUBLISHED", summary={}, dq_summary={}))
    s.commit()


def test_ob_production_opens_on_a_range_across_months(world):
    _earlier_month(world)
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/production_ob.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.session_state["f_period"] = "mtd"   # figures of the test data month, not the default (this month)
    at.query_params["site"] = "WBK-BAU"
    at.query_params["period"] = "ytd"
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_plan_target_is_hidden_with_shift_or_week_filter(world):
    us = world.query(m.UploadSite).filter(m.UploadSite.site_code == "WBK-BAU").first()
    world.add(m.PlanProduction(site="WBK-BAU", year=us.month.year, month=us.month.month, ob_bcm=3e6, coal_ton=3e5))
    world.commit()
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/overview.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.session_state["f_period"] = "mtd"   # figures of the test data month, not the default (this month)
    at.query_params["site"] = "WBK-BAU"
    at.run()
    card = lambda: next(x for x in at.metric if x.label == "OB (BCM)")  # noqa: E731
    assert "vs target" in card().delta
    at.segmented_control(key="f_shift").set_value(["DS"]).run()
    assert "vs target" not in card().delta and "hidden" in card().delta
    at.segmented_control(key="f_shift").set_value(["DS", "NS"])
    at.multiselect(key="f_week").set_value(["Week 1"]).run()
    assert "vs target" not in card().delta and "hidden" in card().delta
    at.multiselect(key="f_week").set_value([]).run()
    assert "vs target" in card().delta


def test_fuel_ratio_not_shown_with_a_unit_filter(world):
    at = AppTest.from_file(str(APP_DIR / "pages/dashboard/overview.py"), default_timeout=180)
    at.session_state["user"] = load_user(world, "adm")
    at.session_state["f_period"] = "mtd"   # figures of the test data month, not the default (this month)
    at.run()
    ratio = lambda: next(x for x in at.metric if x.label == "Fuel ratio").value  # noqa: E731
    assert "L/BCM" in ratio()
    at.multiselect(key="f_type").set_value([at.multiselect(key="f_type").options[0]]).run()
    assert ratio() == "—"


def test_explorer_filters_run_before_the_row_limit(world):
    us = world.query(m.UploadSite).filter(m.UploadSite.site_code == "WBK-BAU").first()
    versions = [(us.upload_id, "WBK-BAU")]
    last_unit = sorted(repo.explorer_rows(world, "Events", versions)["unit_id"])[-1]
    found = repo.explorer_rows(world, "Events", versions, limit=5, unit=last_unit.lower())
    assert len(found) == 5 and set(found["unit_id"]) == {last_unit}
    assert len(repo.explorer_rows(world, "Events", versions, search="no such text 100%")) == 0
    first, last = repo.explorer_dates(world, "Events", versions)
    one_day = repo.explorer_rows(world, "Events", versions, last, last)
    assert first < last and set(one_day["date"]) == {last}


def test_weighted_by_matches_weighted():
    import numpy as np
    import pandas as pd

    from core.periods import weighted, weighted_by
    df = pd.DataFrame({"u": list("aabbcc"), "d": [100.0, np.nan, 50.0, 70.0, 10.0, 20.0],
                       "rit": [2.0, 5.0, 1.0, 3.0, 0.0, 0.0]})
    out = weighted_by(df, ["u"], "d")
    assert out["a"] == pytest.approx(weighted(df[df["u"] == "a"], "d"))
    assert out["b"] == pytest.approx(weighted(df[df["u"] == "b"], "d"))
    assert np.isnan(out["c"]) and np.isnan(weighted(df[df["u"] == "c"], "d"))


def test_system_health_for_admin_only(world):
    world.add(m.AuditLog(username="system", action="backup_ok", detail="eq_dashboard_2026-09-28.dump 12M"))
    world.commit()
    at = run_path("pages/home.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    labels = {mt.label: mt for mt in at.metric}
    assert "Last backup" in labels and "12M" in labels["Last backup"].delta
    vw = run_path("pages/home.py", load_user(world, "vw"))
    assert "Last backup" not in {mt.label for mt in vw.metric}


def test_hourly_pages_by_role(world):
    sm = load_user(world, "sm")                                    # Site Manager BAU
    at = run_path("pages/admin/hourly_setup.py", sm)
    assert not at.exception, [e.value for e in at.exception]
    assert at.selectbox(key="hs_site").options == ["WBK-BAU"]
    at = run_path("pages/data/hourly_input.py", sm)
    assert not at.exception
    assert any("No load factors" in w.value for w in at.warning)    # setup comes first
    world.add_all([m.LoadFactor(site="WBK-BAU", material="OB - FreeDig", material_group="OB", hauler_model="777E",
                                muatan=41), m.LoaderTarget(site="WBK-BAU", unit_id="WEX019", model="CAT6020",
                                                           material_group="OB", target_per_hour=800)])
    world.commit()
    at = run_path("pages/data/hourly_input.py", sm)
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Web input", "Excel template", "Export"]
    assert at.multiselect(key="hx_sites").value == ["WBK-BAU"]          # export starts on the site in view
    vw = load_user(world, "vw")
    for p in ("pages/data/hourly_input.py", "pages/admin/hourly_setup.py"):
        assert any("do not have access" in e.value for e in run_path(p, vw).error)


def test_quick_remark_is_saved_at_once_and_can_be_deleted(world):
    world.add_all([m.LoadFactor(site="WBK-BAU", material="OB - FreeDig", material_group="OB", hauler_model="777E",
                                muatan=41), m.LoaderTarget(site="WBK-BAU", unit_id="WEX019", model="CAT6020",
                                                           material_group="OB", target_per_hour=800)])
    world.commit()
    sm = load_user(world, "sm")
    at = run_path("pages/data/hourly_input.py", sm)
    assert not at.exception, [e.value for e in at.exception]
    box = {w.label: w for w in at.selectbox}
    date, shift = at.date_input(key="hi_date").value, at.session_state["hi_shift"] or "DS"
    box["Hour"].set_value(box["Hour"].options[2])
    box["Excavator"].set_value("WEX019")
    box["Remark code"].set_value("302 - Rain")
    next(t for t in at.text_input if t.label == "Note (optional)").set_value("hujan deras")
    next(b for b in at.button if b.label == "Add").click().run()
    assert not at.exception, [e.value for e in at.exception]
    got = repo.hourly_remarks(world, "WBK-BAU", date, shift)
    assert got[["slot", "loader", "code", "remark"]].values.tolist() == [[3, "WEX019", "302", "hujan deras"]]
    assert any("302 - Rain" in x.value and "hujan deras" in x.value for x in at.markdown)
    at.button(key=f"hi_rm_del_{int(got['id'].iloc[0])}").click().run()
    world.expire_all()
    assert repo.hourly_remarks(world, "WBK-BAU", date, shift).empty


def test_hourly_dashboard_interactive_tabs(world):
    import datetime as dt

    import pandas as pd

    from core import hourly as H
    from db import repo
    lf = pd.DataFrame([("OB - FreeDig", "OB", "777E", 41.0)], columns=["material", "material_group", "hauler_model",
                                                                         "muatan"])
    tg = pd.DataFrame([("WEX019", "CAT6020", "OB", 800.0)], columns=["unit_id", "model", "material_group",
                                                                      "target_per_hour"])
    rows = pd.DataFrame([{"loader": "WEX019", "hauler_model": "777E", "hauler": None, "material": "OB - FreeDig",
                          "hauler_operator": "Budi", "r1": 8, "r2": 14, "r3": 6}])
    res = H.resolve(rows, lf, tg)
    repo.save_hourly(world, "WBK-BAU", dt.date(2026, 9, 20), "DS", "PJA", res.rows, "t")
    world.commit()
    at = run_path("pages/dashboard/hourly.py", load_user(world, "adm"))
    at.date_input(key="hp_date").set_value(dt.date(2026, 9, 20))
    at.segmented_control(key="hp_shift").set_value("DS")
    at.selectbox(key="hp_site").set_value("WBK-BAU")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Per hour", "Per fleet", "Haulers & operators", "This month", "Entered lines",
                                          "TV screen"]
    assert len(at.get("plotly_chart")) >= 4                     # pace, heatmap, fleet totals, operators (+ month)


def test_hourly_dashboard_hauler_without_trips_and_zero_target(world):
    """Start of a shift: a hauler copied from the previous shift has no trips yet, and a loader has target 0.
    Both used to divide by pd.NA, which crashed the Fleets and Haulers & operators tabs."""
    import datetime as dt

    import pandas as pd

    from core import hourly as H
    from db import repo
    lf = pd.DataFrame([("OB - FreeDig", "OB", "777E", 41.0)], columns=["material", "material_group", "hauler_model",
                                                                         "muatan"])
    tg = pd.DataFrame([("WEX019", "CAT6020", "OB", 800.0), ("WEX020", "CAT6020", "OB", 0.0)],
                      columns=["unit_id", "model", "material_group", "target_per_hour"])
    rows = pd.DataFrame([
        {"loader": "WEX019", "hauler_model": "777E", "hauler": None, "material": "OB - FreeDig",
         "hauler_operator": "Budi", "r1": 8, "r2": 14},
        {"loader": "WEX019", "hauler_model": "777E", "hauler": "WHT099", "material": "OB - FreeDig",
         "hauler_operator": "Andi", "r1": 0, "r2": 0},
        {"loader": "WEX020", "hauler_model": "777E", "hauler": None, "material": "OB - FreeDig",
         "hauler_operator": "Cici", "r1": 5, "r2": 0}])
    res = H.resolve(rows, lf, tg)
    repo.save_hourly(world, "WBK-BAU", dt.date(2026, 9, 20), "DS", "PJA", res.rows, "t")
    world.commit()
    at = run_path("pages/dashboard/hourly.py", load_user(world, "adm"))
    at.date_input(key="hp_date").set_value(dt.date(2026, 9, 20))
    at.segmented_control(key="hp_shift").set_value("DS")
    at.selectbox(key="hp_site").set_value("WBK-BAU")
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_tv_preview_hourly_past_shift(world):
    import datetime as dt
    at = run_path("pages/tv/preview.py", load_user(world, "adm"))
    at.segmented_control(key="tv_screen").set_value("hourly").run()
    assert not at.exception, [e.value for e in at.exception]
    at.date_input(key="tv_h_date").set_value(dt.date(2026, 9, 20)).run()
    assert not at.exception and any("a past shift" in c.value for c in at.caption)


def test_tv_devices_hourly_report_controls(world):
    import datetime as dt

    from auth import display
    dev, _ = display.create_device(world, "BAU hourly", "WBK-BAU", None)
    dev.screen = "hourly"
    world.commit()
    at = run_path("pages/admin/display_devices.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    at.segmented_control(key=f"hmode{dev.id}").set_value("Fixed date").run()
    assert not at.exception
    at.date_input(key=f"hdate{dev.id}").set_value(dt.date(2026, 9, 20)).run()
    world.expire_all()
    got = world.get(m.DisplayDevice, dev.id)
    assert got.hourly_date == dt.date(2026, 9, 20) and got.hourly_shift == "DS"


def test_tv_links_are_always_full_addresses(world, monkeypatch):
    from auth import display
    dev, _ = display.create_device(world, "BAU eq", "WBK-BAU", None)
    world.commit()
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    at = run_path("pages/admin/display_devices.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    at.text_input(key="tv_base").set_value("").run()           # no address known: refuse, never '/?tv=…'
    assert any("full app address" in e.value for e in at.error)
    assert at.button(key=f"regen{dev.id}").disabled
    at.text_input(key="tv_base").set_value("https://prisma.pt-wbk.id/tv_devices").run()
    at.button(key=f"regen{dev.id}").click().run()
    shown = [c.value for c in at.code]
    assert shown and shown[0].startswith("https://prisma.pt-wbk.id/?tv=") and len(shown[0]) == len("https://prisma.pt-wbk.id/?tv=XXXX-XXXX"), shown
    at.run()                                                   # the TV's own row: a copy button with its link
    assert any("Copy link" in h.proto.body and "prisma.pt-wbk.id/?tv=" in h.proto.body
               for h in at.get("html")), "no copy button"


def test_unit_population_page_shows_movements(world, parsed):
    import datetime as dt
    u = parsed.units
    unit = u.loc[u["site"] == "WBK-MAS", "unit_id"].iloc[0]
    moved = u.copy()
    moved.loc[moved["unit_id"] == unit, "site"] = "WBK-BAU"
    repo.save_population(world, u, dt.date(2026, 8, 1), "a.xlsx", "a" * 64, None)
    repo.save_population(world, moved, dt.date(2026, 9, 1), "b.xlsx", "b" * 64, None)
    world.commit()
    at = run_path("pages/admin/unit_population.py", load_user(world, "adm"))
    assert not at.exception, [e.value for e in at.exception]
    assert any(t.label == "Unit movements (1)" for t in at.tabs), [t.label for t in at.tabs]
    at.text_input(key="mv_q").input(unit).run()
    assert any(f"History of {unit}" in c.value and "→ WBK-BAU" in c.value for c in at.caption), [c.value for c in at.caption]


def test_shift_approval_page_shows_submitted_shift_and_marks_changed_lines(world):
    import datetime as dt

    from core import hourly as H
    from tests.test_hourly import LF, OPS, TG, UNITS, hauler_rows
    d = dt.date(2026, 9, 26)
    rows = lambda trips: H.resolve(hauler_rows({"hauler": "WHT026", "r1": trips}), LF, TG, UNITS, OPS).rows  # noqa: E731
    repo.save_hourly(world, "WBK-BAU", d, "DS", "PJA", rows(2), "op1")
    repo.submit_shift(world, "WBK-BAU", d, "DS", "op1")
    repo.save_hourly(world, "WBK-BAU", d, "NS", "PJA", rows(1), "op1")
    sh = repo.submit_shift(world, "WBK-BAU", d, "NS", "op1")
    repo.review_shift(world, sh.id, True, "sm")
    repo.request_change(world, "WBK-BAU", d, "NS", "PJA", rows(3), "typo jam 18-19", "op1")
    world.commit()
    at = run_path("pages/data/shift_approval.py", load_user(world, "sm"))
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Submitted shifts (1)", "Change requests (1)"]
    assert any("WBK-BAU" in x.value and "DS" in x.value for x in at.markdown)
    assert any("1 changed, new or removed" in e.label for e in at.expander)


def test_setup_checklist_shows_what_a_site_still_needs(world):
    from core import setup as SU
    before = SU.status("WBK-BAU")
    assert not before["hourly_setup"]
    world.add(m.LoadFactor(site="WBK-BAU", material="OB - FreeDig", material_group="OB", hauler_model="777E",
                           muatan=41))
    world.commit()
    assert SU.status("WBK-BAU")["hourly_setup"] and not SU.status("WBK-MAS")["hourly_setup"]
    at = run_path("pages/admin/operators.py", load_user(world, "sm"))
    assert not at.exception, [e.value for e in at.exception]
    assert any("to fill" in x.value for x in at.markdown)            # the checklist under the site choice


def test_hourly_input_splits_lines_and_trips(world):
    """Units & locations and Trips per hour are two grids over the same lines; a live shift opens on this hour."""
    from core import hourly as H
    from core.config import now_wib
    from tests.test_hourly import LF, OPS, TG, UNITS, hauler_rows
    world.add_all([m.LoadFactor(site="WBK-BAU", material="OB - FreeDig", material_group="OB", hauler_model="777E",
                                muatan=41), m.LoaderTarget(site="WBK-BAU", unit_id="WEX019", model="CAT6020",
                                                           material_group="OB", target_per_hour=800)])
    d, shift, _ = H.production_hour(now_wib())
    repo.save_hourly(world, "WBK-BAU", d, shift, "PJA",
                     H.resolve(hauler_rows({"hauler": "WHT026", "r1": 2}), LF, TG, UNITS, OPS).rows, "op1")
    world.commit()
    at = run_path("pages/data/hourly_input.py", load_user(world, "sm"))
    assert not at.exception, [e.value for e in at.exception]
    assert any("1 · Units & locations" in e.label for e in at.expander)
    assert any("2 · Trips per hour" in x.value for x in at.markdown)
    assert at.session_state[f"hi_view_WBK-BAU_{d}_{shift}"] == "This hour"
    assert any(c.value.startswith("Trips · ") for c in at.caption)
