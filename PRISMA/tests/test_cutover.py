"""Hourly Production as the official ritase from the cutover date on: merge rule, mapping, setting and the TV."""
from __future__ import annotations

import datetime as dt

import pandas as pd

from core import hourly as H
from core import tv
from db import repo
from tests.test_hourly import LF, OPS, TG, UNITS, hauler_rows

CUT = dt.date(2026, 9, 20)


def _imported(*days: int) -> pd.DataFrame:
    return pd.DataFrame([{"site": "WBK-BAU", "date": dt.date(2026, 9, d), "material_group": "OB", "rit": 10.0,
                          "volume": 410.0} for d in days], columns=H.RITASE_COLS)


def test_workbook_before_and_hourly_from_the_cutover():
    hourly = pd.DataFrame([{"site": "WBK-BAU", "date": dt.date(2026, 9, d), "material_group": "OB", "rit": 2.0,
                            "volume": 82.0} for d in (19, 20, 21)], columns=H.RITASE_COLS)
    out = H.official_ritase(_imported(18, 19, 20, 21), hourly, CUT)
    by = out.groupby("date")["volume"].sum()
    assert by[dt.date(2026, 9, 19)] == 410 and by[dt.date(2026, 9, 20)] == 82 and by[dt.date(2026, 9, 21)] == 82
    assert len(out) == 4                                  # no day counted twice
    assert H.official_ritase(_imported(19, 20), hourly, None)["volume"].sum() == 820      # no cutover: workbook only
    assert H.official_ritase(_imported(21), None, CUT).empty                               # nothing entered yet


def test_shift_lines_as_ritase_rows():
    rows = H.resolve(hauler_rows({"hauler": "WHT026", "r1": 2, "r3": 1}), LF, TG, UNITS, OPS).rows
    rit = H.as_ritase(H.to_long(rows.assign(site="WBK-BAU", date=CUT, shift="DS")))
    assert list(rit.columns) == H.RITASE_COLS and len(rit) == 2                   # hours without trips left out
    assert set(rit["hour_slot"]) == {"06-07", "08-09"} and rit["volume"].sum() == 3 * 41
    assert (rit["site_hauler"] == "WBK-BAU").all() and (rit["dist_h"] == 2600).all()


def test_cutover_setting_and_hourly_ritase(db_session):
    s = db_session
    assert repo.hourly_cutover(s) is None
    before = repo.hourly_stamp(s, ["WBK-BAU"])
    repo.set_setting(s, repo.CUTOVER_KEY, CUT.isoformat(), "admin")
    s.commit()
    assert repo.hourly_cutover(s) == CUT and repo.hourly_stamp(s, ["WBK-BAU"]) != before
    rows = H.resolve(hauler_rows({"hauler": "WHT026", "r1": 4}), LF, TG, UNITS, OPS).rows
    repo.save_hourly(s, "WBK-BAU", CUT, "DS", "", rows, "op1")
    s.commit()
    rit = repo.hourly_ritase(s, ["WBK-BAU"], CUT, CUT)
    assert rit["volume"].sum() == 4 * 41 and repo.hourly_ritase(s, ["WBK-MAS"], CUT, CUT).empty
    merged = tv._with_hourly(s, "WBK-BAU", _imported(19, 20), pd.Series([dt.date(2026, 9, 1)]))
    assert merged.groupby("date")["volume"].sum().to_dict() == {dt.date(2026, 9, 19): 410, CUT: 164}
    repo.set_setting(s, repo.CUTOVER_KEY, None, "admin")
    s.commit()
    assert repo.hourly_cutover(s) is None
    assert len(tv._with_hourly(s, "WBK-BAU", _imported(19, 20), pd.Series([dt.date(2026, 9, 1)]))) == 2


# ------------------------------------------------------------------ approved Hourly Production fills missing days
def _hourly(days, approved=True, site="WBK-BAU", month=9) -> pd.DataFrame:
    return pd.DataFrame([{"site": site, "date": dt.date(2026, month, d), "material_group": "OB", "rit": 2.0,
                          "volume": 82.0, "approved": approved} for d in days], columns=[*H.RITASE_COLS, "approved"])


def test_fill_days_without_production_data_with_approved_shifts_only():
    hourly = pd.concat([_hourly((18, 19, 22)), _hourly((23,), approved=False)], ignore_index=True)
    out = H.ritase_with_fill(_imported(18, 19), hourly, None)
    by = out.groupby("date")["volume"].sum()
    assert by.to_dict() == {dt.date(2026, 9, 18): 410, dt.date(2026, 9, 19): 410, dt.date(2026, 9, 22): 82}
    assert out.loc[out["date"] == dt.date(2026, 9, 22), "source"].eq(H.FILL).all()
    assert "approved" not in out and out.loc[out["date"] < dt.date(2026, 9, 22), "source"].isna().all()
    # another site with no Production Data at all is filled too; no Production Data anywhere works as well
    assert len(H.ritase_with_fill(_imported(18), _hourly((18,), site="WBK-MAS"), None)) == 2
    assert H.ritase_with_fill(_imported()[:0], _hourly((1, 2), month=11), None)["volume"].sum() == 164


def test_fill_keeps_the_cutover_rule():
    hourly = pd.concat([_hourly((17,)), _hourly((21,), approved=False)], ignore_index=True)
    out = H.ritase_with_fill(_imported(18), hourly, CUT)
    # before the cutover: approved shift fills 17 Sep; from it on every saved shift counts (as official_ritase)
    assert out.groupby("date")["volume"].sum().to_dict() == {dt.date(2026, 9, 17): 82, dt.date(2026, 9, 18): 410,
                                                             dt.date(2026, 9, 21): 82}
    assert out.loc[out["date"] == dt.date(2026, 9, 21), "source"].eq(H.CUTOVER).all()      # official, from hourly
    assert out.loc[out["date"] == dt.date(2026, 9, 18), "source"].isna().all()               # Production Data


def test_hourly_last_date_counts_approved_shifts(db_session):
    s = db_session
    rows = H.resolve(hauler_rows({"hauler": "WHT026", "r1": 4}), LF, TG, UNITS, OPS).rows
    sh = repo.save_hourly(s, "WBK-BAU", CUT, "DS", "", rows, "op1")
    s.commit()
    assert repo.hourly_last_date(s, ["WBK-BAU"], None) is None                  # draft: not shown
    assert repo.hourly_last_date(s, ["WBK-BAU"], CUT) == CUT                    # from the cutover on: any saved shift
    assert not repo.hourly_ritase(s, ["WBK-BAU"], CUT, CUT)["approved"].any()
    sh.status = "APPROVED"
    s.commit()
    assert repo.hourly_last_date(s, ["WBK-BAU"], None) == CUT
    assert repo.hourly_ritase(s, ["WBK-BAU"], CUT, CUT)["approved"].all()


def test_coal_estimate_takes_hourly_cg_where_no_weighbridge():
    from types import SimpleNamespace

    from core import dash
    rit = pd.DataFrame([
        {"site": "WBK-BAU", "date": dt.date(2026, 11, 1), "material_group": "CG", "volume": 30.0, "source": H.CUTOVER},
        {"site": "WBK-BAU", "date": dt.date(2026, 11, 2), "material_group": "CG", "volume": 20.0, "source": H.FILL},
        {"site": "WBK-MAS", "date": dt.date(2026, 11, 1), "material_group": "CG", "volume": 10.0, "source": H.CUTOVER},
        {"site": "WBK-BAU", "date": dt.date(2026, 10, 1), "material_group": "CG", "volume": 99.0, "source": None},
        {"site": "WBK-BAU", "date": dt.date(2026, 11, 1), "material_group": "OB", "volume": 500.0, "source": H.CUTOVER}])
    coal = pd.DataFrame([{"site": "WBK-MAS", "date": dt.date(2026, 11, 1), "ton": 12.0}])
    est = dash.coal_estimate(SimpleNamespace(rit=rit, coal=coal))
    # hourly CG of either kind counts; weighbridge wins for its site × date; Production Data ritase is not an estimate
    assert est.groupby(["site", "date"])["volume"].sum().to_dict() == {
        ("WBK-BAU", dt.date(2026, 11, 1)): 30.0, ("WBK-BAU", dt.date(2026, 11, 2)): 20.0}
