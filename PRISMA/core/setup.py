"""Setup pages per site: one site choice shared by all of them, and a checklist of what the site still needs."""
from __future__ import annotations

import streamlit as st
from sqlalchemy import func, select

from auth.access import can_open
from core.config import today_wib
from db import models as m
from db import repo
from db.engine import session_scope

SHARED = "_setup_site"        # not a widget key: Streamlit drops widget state when another page opens

# what a site needs before Hourly production and the dashboards work fully, in the order it is usually set up
ITEMS = [  # (page key, label, page file)
    ("targets_plan", "Plan & targets", "pages/admin/targets_plan.py"),
    ("hourly_targets", "Productivity", "pages/admin/hourly_targets.py"),
    ("hourly_setup", "Load factors", "pages/admin/hourly_setup.py"),
    ("haul_routes", "PIT & disposals", "pages/admin/pit_disposal.py"),
    ("operators", "Operators", "pages/admin/operators.py"),
]

HELP = {"targets_plan": "OB and coal plan and the KPI targets of this month",
        "hourly_targets": "Target per hour of the excavator models"}


def site_picker(container, sites: list[str], key: str, label: str = "Site") -> str:
    """A site selectbox that starts on the site last chosen on any setup page."""
    last = st.session_state.get(SHARED)
    if key not in st.session_state and last in sites:
        st.session_state[key] = last
    site = container.selectbox(label, sites, key=key)
    st.session_state[SHARED] = site
    return site


def status(site: str) -> dict[str, bool]:
    """Which setup items the site has (page key → filled in)."""
    t = today_wib()
    with session_scope() as s:
        plan = s.scalar(select(func.count()).select_from(m.PlanProduction).where(
            m.PlanProduction.site == site, m.PlanProduction.year == t.year, m.PlanProduction.month == t.month,
            m.PlanProduction.ob_bcm.is_not(None)))
        target = s.scalar(select(func.count()).select_from(m.Target).where(
            m.Target.site == site, m.Target.year == t.year, m.Target.month == t.month))
        return {"targets_plan": bool(plan and target),
                "hourly_targets": not repo.hourly_model_targets(s, site).empty,
                "hourly_setup": not repo.load_factors(s, site).empty,
                "haul_routes": not repo.haul_locations(s, site).empty,
                "operators": not repo.operators(s, site).empty}


def checklist(site: str, user, here: str) -> None:
    """One line under the site choice: each setup item of the site, done or still to fill, linking to its page."""
    done = status(site)
    todo = [k for k, *_ in ITEMS if not done[k]]
    head = (f":green[:material/check_circle: **{site} set up**]" if not todo else
            f":orange[:material/pending: **{site}: {len(todo)} of {len(ITEMS)} to fill**]")
    # widths follow the label lengths, so no label wraps onto a second line
    cols = st.columns([1.6, 1.15, 1.05, 1.1, 1.2, 1.0], gap="small", vertical_alignment="center")
    cols[0].markdown(head)
    for col, (key, label, path) in zip(cols[1:], ITEMS, strict=True):
        icon = ":material/check_circle:" if done[key] else ":material/radio_button_unchecked:"
        tip = HELP.get(key)
        if key != here and can_open(user, key) and _link(col, path, label, icon, tip):
            continue
        col.markdown(f"{icon} {'**' + label + '**' if key == here else label}")


def _link(col, path: str, label: str, icon: str, tip: str | None = None) -> bool:
    """A link to the page; False when the page is not in the navigation (a page run on its own, as in tests)."""
    try:
        col.page_link(path, label=label, icon=icon, help=tip)
    except Exception:
        return False
    return True
