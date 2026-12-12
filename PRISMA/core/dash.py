"""Dashboard foundation: PUBLISHED data per site (cached), filter bar, combined targets, shared charts."""
from __future__ import annotations

import calendar
import datetime as dt
import html
from dataclasses import dataclass, field
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import select

from auth.access import scope_filter
from core import filters as F
from core import metrics
from core import theme as T
from core.clean import week_of
from core.config import DEFAULT_CLIENT_STANDBY, UNMAPPED, WIB, today_wib
from core.targets import METRICS
from core.ui import fmt_num, fmt_pct, require, sites_for
from db import models as m
from db import repo
from db.engine import session_scope

# category bars are neutral; orange/blue are reserved for status (see core/theme.py)
COL_TYPE = COL_MODEL = COL_UNIT = T.NEUTRAL_BAR
COL_CAT = T.CAT
T.register_plotly()
CAT_LABEL = {"R": "Ready", "I": "Idle", "S": "Standby", "D": "Down"}
FONT = "IBM Plex Sans, sans-serif"
TABLES = {
    "events": (m.FactEvent, ["site", "date", "shift", "week", "seq", "unit_id", "type", "model", "operator",
                             "time_start", "hours", "hm_start", "hm_end", "status", "category", "reason_code",
                             "reason_text", "down_type"]),
    "stoppages": (m.FactStoppage, ["site", "unit_id", "type", "model", "start_date", "start_shift", "end_date",
                                   "hours", "sm_hours", "usm_hours", "main_reason", "hm_start"]),
    "ritase": (m.FactRitase, ["site", "site_hauler", "date", "hour_slot", "shift", "hauler", "hauler_model",
                              "muatan", "loader", "loader_model", "material", "material_group", "pit", "disposal",
                              "dist_v", "dist_h", "rit", "volume"]),
    "coal": (m.FactCoalTicket, ["site", "site_dt", "date", "shift", "ticket_id", "product", "seam", "dt_unit",
                                "loader", "ton", "time_in", "time_out"]),
    "fuel": (m.FactFuel, ["site", "date", "shift", "unit_id", "type", "model", "liters", "outlier"]),
    "receipt": (m.FactFuelReceipt, ["site", "date", "vendor", "unit", "dn_no", "liters"]),
}


# bounded caches: without max_entries memory grows with every month × site × table ever opened. These frames are shared,
# not copied per call (cache_data unpickles a full copy every time): anything leaving this module is a shallow copy, so
# with pandas copy-on-write a page can change its own frame without touching the cached one.
@st.cache_resource(ttl=3600, max_entries=600, show_spinner=False)
def _table(name: str, upload_id: int, site: str) -> pd.DataFrame:
    """Cached per table × upload × site (never per user). Access is filtered afterwards."""
    model, cols = TABLES[name]
    with session_scope() as s:
        return repo.frame(s, select(*[getattr(model, c) for c in cols])
                          .where(model.upload_id == upload_id, model.site == site))


@st.cache_data(ttl=3600, max_entries=60, show_spinner=False)
def _dq(upload_id: int, site: str) -> pd.DataFrame:
    with session_scope() as s:
        return repo.dq_findings(s, upload_id, site).assign(site=site)


def combine(name: str, versions: pd.DataFrame) -> pd.DataFrame:
    parts = [_table(name, int(r.upload_id), r.site) for r in versions.itertuples()]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=TABLES[name][1])


@st.cache_data(ttl=600, max_entries=60, show_spinner=False)
def _hourly_ritase(sites: tuple, d0: dt.date, d1: dt.date, stamp: str) -> pd.DataFrame:
    """Hourly Production ritase; `stamp` changes on every shift save, so new input shows at once."""
    with session_scope() as s:
        return repo.hourly_ritase(s, list(sites), d0, d1)


def ritase(versions: pd.DataFrame, allowed: list[str], fill: tuple | None = None) -> pd.DataFrame:
    """Official ritase of the versions' sites and months: Production Data before the cutover date, Hourly
    Production from it on (core.hourly.official_ritase). `fill` = (sites, from, to): also the APPROVED Hourly
    Production of those sites and dates wherever Production Data has no ritase (core.hourly.ritase_with_fill),
    months without any published version included."""
    from core import hourly as H
    imported = scope_filter(combine("ritase", versions), allowed)
    if fill:
        sites = sorted(set(fill[0]) & set(allowed))
        with session_scope() as s:
            cut = repo.hourly_cutover(s)
            stamp = repo.hourly_stamp(s, sites)
        hourly = _hourly_ritase(tuple(sites), fill[1], fill[2], stamp) if sites else None
        return H.ritase_with_fill(imported, hourly, cut)
    if versions.empty:
        return imported
    sites = sorted(set(versions["site"]) & set(allowed))
    with session_scope() as s:
        cut = repo.hourly_cutover(s)
        stamp = repo.hourly_stamp(s, sites) if cut else ""
    if cut is None:
        return imported
    d0, d1 = max(min(versions["month"]), cut), F.month_end(max(versions["month"]))
    hourly = _hourly_ritase(tuple(sites), d0, d1, stamp) if d0 <= d1 else None
    return H.official_ritase(imported, hourly.drop(columns="approved") if hourly is not None else None, cut)


def _version_key(versions: pd.DataFrame) -> tuple:
    return tuple(sorted((int(r.upload_id), r.site, r.month) for r in versions.itertuples()))


def _key_frame(key: tuple) -> pd.DataFrame:
    return pd.DataFrame(key, columns=["upload_id", "site", "month"])


@st.cache_data(ttl=3600, max_entries=60, show_spinner=False)
def _freshness(key: tuple, allowed: tuple) -> tuple:
    """(last date with events, last complete day) of the given versions."""
    ev = scope_filter(combine("events", _key_frame(key)), list(allowed))
    if ev.empty:
        return None, None
    comp = metrics.complete_days(ev)
    return ev["date"].max(), comp[comp].index.max() if comp.any() else None


@st.cache_data(ttl=3600, max_entries=4, show_spinner=False)
def _unit_types() -> dict:
    """unit_id → type from the newest Unit Population version that lists the unit (types of Hourly Production units)."""
    with session_scope() as s:
        u = repo.population_all_units(s)
    if u.empty:
        return {}
    u = u.dropna(subset=["unit_id", "type"]).sort_values("version_id")
    return dict(zip(u["unit_id"].astype(str), u["type"].astype(str), strict=True))


def _rit_side(rit: pd.DataFrame, role: str, types: dict) -> pd.DataFrame:
    """The loaders or haulers of ritase rows as (type, model, unit_id), aligned to the ritase index."""
    unit = rit[role].astype("string")
    typ = unit.map(types).fillna(role.capitalize())     # not in the unit population: Loader / Hauler
    return pd.DataFrame({"type": typ, "model": rit[f"{role}_model"].astype("string"), "unit_id": unit})


@st.cache_data(ttl=600, max_entries=60, show_spinner=False)
def _unit_options(key: tuple, allowed: tuple, d0: dt.date, d1: dt.date, stamp: str = "",
                  fill: tuple = ()) -> pd.DataFrame:
    """Type × model × unit combinations in the period: the options of the unit filters. Units of Production Data
    events, plus the loaders and haulers of the ritase (Hourly Production included), so a period with only Hourly
    Production still has units to pick. `stamp` changes with every Hourly Production save."""
    cols = ["type", "model", "unit_id"]
    parts = []
    ev = scope_filter(combine("events", _key_frame(key)), list(allowed))
    if len(ev):
        parts.append(ev.loc[(ev["date"] >= d0) & (ev["date"] <= d1), cols])
    rit = ritase(_key_frame(key), list(allowed), (fill, d0, d1) if fill else None)
    if len(rit):
        rit = rit[(rit["date"] >= d0) & (rit["date"] <= d1)]
        types = _unit_types()
        parts += [_rit_side(rit, role, types) for role in ("loader", "hauler") if role in rit]
    if not parts:
        return pd.DataFrame(columns=cols)
    out = pd.concat(parts, ignore_index=True).dropna(subset=["unit_id"])
    # one text type per column: mixed values (a numeric model next to a text one) cannot be sorted
    out = out.astype("string").fillna("—") if len(out) else out
    return out.drop_duplicates().reset_index(drop=True)


@st.cache_resource(ttl=600, max_entries=8, show_spinner=False)
def _load(key: tuple, allowed_sites: tuple, a: dt.date, b: dt.date, weeks: tuple, shift: tuple, types: tuple,
          models: tuple, units: tuple, stamp: str, fill: tuple = ()) -> tuple | None:
    """Filtered frames of one filter selection, so a rerun without a filter change costs nothing. `stamp` changes with
    every Hourly Production save and cutover change. `fill`: sites whose approved Hourly Production fills the dates
    without Production Data (ritase only; the other tables stay as published)."""
    versions, allowed = _key_frame(key), list(allowed_sites)
    ev = scope_filter(combine("events", versions), allowed)
    rit = ritase(versions, allowed, (fill, a, b) if fill else None)
    if ev.empty and (not fill or rit.empty):
        return None

    def by_date(df, col="date", shift_col="shift"):
        """Date range, week and shift filters for any table. Tables without a week column (ritase, coal, fuel,
        receipts, stoppages) get the week from their date, so Week filters every figure on the page."""
        if df.empty:
            return df
        out = df[(df[col] >= a) & (df[col] <= b)]
        if weeks:
            wk = out["week"] if "week" in out else week_of(pd.to_datetime(out[col]).dt.day).set_axis(out.index)
            out = out[wk.isin(weeks)]
        if shift_col in out and len(shift) < 2:
            out = out[out[shift_col].isin(shift)]
        return out

    def by_unit(df, col="unit_id"):
        if df.empty:
            return df
        if types and "type" in df:
            df = df[df["type"].isin(types)]
        if models and "model" in df:
            df = df[df["model"].isin(models)]
        if units:
            df = df[df[col].isin(units)]
        return df

    def by_unit_rit(df):
        """Ritase lines whose loader or hauler matches the Type, Model and Unit filters."""
        if df.empty or not (types or models or units):
            return df
        tmap, keep = _unit_types(), pd.Series(False, index=df.index)
        for role in ("loader", "hauler"):
            if role not in df:
                continue
            u = _rit_side(df, role, tmap).fillna("—")
            ok = pd.Series(True, index=df.index)
            if types:
                ok &= u["type"].isin(types)
            if models:
                ok &= u["model"].isin(models)
            if units:
                ok &= u["unit_id"].isin(units)
            keep |= ok
        return df[keep]

    # a stoppage belongs to the day and shift it started in, so MTBS/MTTR follow the same filters as the hours
    return (by_unit(by_date(ev)),
            by_unit(by_date(scope_filter(combine("stoppages", versions), allowed), "start_date", "start_shift")),
            by_unit_rit(by_date(rit)),
            by_date(scope_filter(combine("coal", versions), allowed)),
            by_unit(by_date(scope_filter(combine("fuel", versions), allowed))),
            by_date(scope_filter(combine("receipt", versions), allowed), shift_col="-"))  # deliveries: no shift


@st.cache_resource(ttl=600, max_entries=4, show_spinner=False)
def _wide(key: tuple, allowed: tuple, stamp: str) -> tuple:
    """Events and ritase of many versions (yearly views), unfiltered."""
    versions = _key_frame(key)
    return scope_filter(combine("events", versions), list(allowed)), ritase(versions, list(allowed))


def _hourly_state(sites: list[str]) -> str:
    with session_scope() as s:
        return f"{repo.hourly_cutover(s)}|{repo.hourly_stamp(s, sites)}"


def wide_data(versions: pd.DataFrame, allowed: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    sites = sorted(set(versions["site"]) & set(allowed))
    ev, rit = _wide(_version_key(versions), tuple(allowed), _hourly_state(sites))
    return ev.copy(deep=False), rit.copy(deep=False)


@dataclass
class Ctx:
    user: object
    allowed: list[str]
    sites: list[str]
    month: dt.date               # month of the end of the range (used for "this year" scopes)
    published: pd.DataFrame      # all PUBLISHED versions the user may see
    versions: pd.DataFrame       # versions of the selected sites × months in the range
    ev: pd.DataFrame
    st: pd.DataFrame
    rit: pd.DataFrame
    coal: pd.DataFrame
    fuel: pd.DataFrame
    receipt: pd.DataFrame
    date_from: dt.date
    date_to: dt.date
    months: list[dt.date] = field(default_factory=list)
    anchor: dt.date | None = None          # last date with data
    last_complete: dt.date | None = None
    preset: str = F.DEFAULT_PRESET
    compare: bool = False
    prev: object = None                    # Loaded data of the previous period (compare on and data exists)
    prev_range: tuple | None = None
    plan_hidden: bool = False              # Shift or Week filter on: the plan covers whole days of the whole period
    unit_filtered: bool = False            # Type, Model or Unit filter on: fuel and ritase (by loader or hauler) follow it
    hourly_days: list = field(default_factory=list)
    active: list = field(default_factory=list)       # extra filters that are on (Week, shift, type, model, unit)   # dates whose ritase comes from approved Hourly Production

    @property
    def single_month(self) -> bool:
        return len(self.months) == 1

    def dq(self) -> pd.DataFrame:
        parts = [_dq(int(r.upload_id), r.site) for r in self.versions.itertuples()]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    def versions_for(self, scope: str) -> pd.DataFrame:
        """Versions for wider ranges: 'month' (selected range), 'year' (year of the range end) or 'all'."""
        v = self.published[self.published["site"].isin(self.sites)]
        if scope == "month":
            return v[v["month"].isin(self.months)]
        if scope == "year":
            return v[[mo.year == self.month.year for mo in v["month"]]]
        return v


def _seed_filters(user) -> None:
    """Once per session: restore filters from the URL (a shared link), else the user's last used filters. Afterwards
    a shadow copy (`_flt`) re-seeds widgets that Streamlit dropped while the user was on a page without filters."""
    if "_flt" not in st.session_state:
        state = F.from_query(dict(st.query_params))
        with session_scope() as s:
            u = s.get(m.User, user.id)
            saved = u.default_filters if u else None
        if not state:
            state = F.from_saved(saved)
        st.session_state["_flt"] = state
        st.session_state["_flt_saved"] = saved
    for k, v in st.session_state["_flt"].items():
        if k not in st.session_state:
            st.session_state[k] = v


def _valid(key: str, options) -> None:
    """Drop stale values (from an old link or saved filters) that are not options any more."""
    if key in st.session_state and isinstance(st.session_state[key], (list, tuple)):
        ok = set(options)
        st.session_state[key] = [x for x in st.session_state[key] if x in ok]


def _persist(user, state: dict) -> None:
    """Keep the filters in the URL (refresh, share) and in the user's row (next sign-in, other devices).
    The database is written only when the filters changed, not on every rerun."""
    st.session_state["_flt"] = state
    q = F.to_query(state)
    if dict(st.query_params) != q:
        st.query_params.from_dict(q)
    saved = F.to_saved(state)
    if saved != st.session_state.get("_flt_saved"):
        with session_scope() as s:
            u = s.get(m.User, user.id)
            if u is not None:
                u.default_filters = saved
        st.session_state["_flt_saved"] = saved


@dataclass
class Loaded:
    versions: pd.DataFrame
    months: list[dt.date]
    ev: pd.DataFrame
    st: pd.DataFrame
    rit: pd.DataFrame
    coal: pd.DataFrame
    fuel: pd.DataFrame
    receipt: pd.DataFrame


def context(page: str, unit_filter: bool = True, title: str | None = None, hourly_fill: bool = False) -> Ctx:
    """Page guard + filter bar + filtered PUBLISHED data. `title` is shown when the page stops early (no data),
    so an empty page still says where the user is; otherwise the page shows its own title below the filters.
    `hourly_fill`: pages built on ritase only (OB, coal) also show the approved Hourly Production of the dates that
    have no Production Data yet, so the date range runs up to the last approved shift (core.hourly.ritase_with_fill)."""

    def halt(show, msg: str) -> None:
        if title:
            st.title(title)
        show(msg)
        st.stop()

    user = require(page)
    allowed = [x for x in sites_for(user) if x != UNMAPPED or user.is_admin]
    with session_scope() as s:
        pub = repo.published_versions(s, allowed)
    if pub.empty:
        msg = "No published data for your sites yet."
        if user.role in ("admin", "site_manager"):
            msg += " Open **Approval** to approve pending uploads."
        elif user.role == "data_officer":
            msg += " Import a workbook in **Input & upload → Upload Production Data**, then wait for Site Manager approval."
        halt(st.info, msg)
    _seed_filters(user)

    # one compact row: sites · period · dates · More (extra filters, compare) · share · reset
    r = st.columns([3, 1.6, 1.9, 0.9, 0.42, 0.42], gap="small", vertical_alignment="center")
    note = st.empty()       # a short notice under the row (period moved to the latest data)
    avail = sorted(pub["site"].unique())
    _valid("f_site", avail)
    if not st.session_state.get("f_site"):
        st.session_state["f_site"] = [x for x in avail if x != UNMAPPED] or avail
    sel = r[0].multiselect("Site", avail, key="f_site", placeholder="Choose sites", label_visibility="collapsed")
    if not sel:
        halt(st.warning, "Select at least one site.")

    mine = pub[pub["site"].isin(sel)]
    months_avail = sorted(mine["month"].unique())
    latest = mine[mine["month"] == months_avail[-1]]
    anchor, last_complete = _freshness(_version_key(latest), tuple(allowed))
    anchor = anchor or F.month_end(months_avail[-1])
    first = months_avail[0]
    fill_sites = tuple(sorted(set(sel) & set(allowed))) if hourly_fill else ()
    if fill_sites:
        with session_scope() as s:
            h_last = repo.hourly_last_date(s, list(fill_sites), repo.hourly_cutover(s))
        if h_last and h_last > anchor:
            anchor = last_complete = h_last      # an approved shift day counts as a complete day

    if st.session_state.get("f_period") not in F.PRESETS:
        st.session_state["f_period"] = F.DEFAULT_PRESET
    preset = r[1].selectbox("Period", list(F.PRESETS), format_func=F.PRESETS.get, key="f_period",
                            label_visibility="collapsed")
    custom = None
    if preset == "custom":
        rng = st.session_state.get("f_range")
        today = today_wib()
        last = max(anchor, today)       # a custom range may run up to today, past the latest uploaded data
        # one date = the user is between the two clicks of the range picker: keep it, or the second click is lost
        if not (isinstance(rng, (list, tuple)) and 1 <= len(rng) <= 2) or any(d < first or d > last for d in rng):
            d0_, d1_ = F.default_range(today)       # default: the 1st of this month to today
            st.session_state["f_range"] = (max(d0_, first), d1_)
        picked = r[2].date_input("From – to", min_value=first, max_value=last, key="f_range", format="DD/MM/YYYY",
                                 label_visibility="collapsed")
        custom = tuple(picked) if isinstance(picked, (list, tuple)) and len(picked) == 2 else None
    d0, d1 = F.preset_range(preset, anchor, first, last_complete, custom, today=today_wib())
    moved = None
    if preset in F.CALENDAR and d0 > anchor:
        # Production Data lags a few days: show the same span ending on the latest data instead of an empty page
        span, end = d1 - d0, (last_complete or anchor) if preset in ("today", "yesterday") else anchor
        moved = (d0, d1)
        d0, d1 = max(end - span, first), end
    elif preset == "last_month" and d0 == d1 == anchor:
        # preset_range falls back to the latest day when last month has no data: say so instead of a silent swap
        prev_end = F.month_start(anchor) - dt.timedelta(days=1)
        moved = (F.month_start(prev_end), prev_end)
    if preset != "custom":
        # a keyed widget keeps its first value: set it every run so the label follows the dates shown
        st.session_state["f_range_label"] = F.range_label(d0, d1)
        r[2].text_input("From – to", disabled=True, key="f_range_label", label_visibility="collapsed")

    options = None
    if unit_filter:
        options = _unit_options(_version_key(mine[mine["month"].isin(F.months_between(d0, d1))]), tuple(allowed), d0, d1,
                                _hourly_state(sorted(set(sel) & set(allowed))), fill_sites)
    weeks = st.session_state.get("f_week") or []
    if set(weeks) >= set(WEEK_OPTS):        # every week = the whole month: no Week filter
        weeks = []
    shift = st.session_state.get("f_shift") or ["DS", "NS"]
    types = (st.session_state.get("f_type") or []) if unit_filter else []
    models = (st.session_state.get("f_model") or []) if unit_filter else []
    units = (st.session_state.get("f_unit") or []) if unit_filter else []
    extra = [x for x in (f"Week {', '.join(w[-1] for w in weeks)}" if weeks else "",
                         shift[0] if len(shift) == 1 else "",
                         f"{len(types)} type(s)" if types else "", f"{len(models)} model(s)" if models else "",
                         f"{len(units)} unit(s)" if units else "") if x]
    n_more = len(extra) + bool(st.session_state.get("f_cmp"))
    with r[3].popover(f"More · {n_more}" if n_more else "More", icon=":material/tune:", width="stretch",
                      help="Week, shift and unit filters; compare with the previous period"):
        cmp_on = st.toggle("Compare with previous period", key="f_cmp",
                           help="Show the change against the previous period on the KPI cards")
        _more_filters(options)
    _actions(r[4], r[5])

    if moved:
        note.caption(f":material/info: No published data for **{F.PRESETS[preset].lower()}** "
                     f"({F.range_label(*moved)}) yet: showing the latest data, **{F.range_label(d0, d1)}**.")
    if d0 > anchor or d1 < first:
        halt(st.info, f"No published data for **{F.PRESETS[preset].lower()}** ({F.range_label(d0, d1)}) yet. "
             f"Data runs from {first:%d %b %Y} to {anchor:%d %b %Y}; pick **Last complete day** or **Month to "
             "date** to see the latest.")
    d0, d1 = max(d0, first), min(d1, anchor)

    stamp = _hourly_state(sorted(set(sel) & set(allowed)))

    def load(a: dt.date, b: dt.date) -> Loaded | None:
        avail_set = set(months_avail)
        months = [mo for mo in F.months_between(a, b) if mo in avail_set or fill_sites]
        versions = mine[mine["month"].isin(months)]
        frames = _load(_version_key(versions), tuple(allowed), a, b, tuple(weeks), tuple(sorted(shift)), tuple(types),
                       tuple(models), tuple(units), stamp, fill_sites)
        return Loaded(versions, months, *[f.copy(deep=False) for f in frames]) if frames else None

    cur = load(d0, d1)
    if cur is None:
        halt(st.info, "No event data for this selection.")
    prev_rng = prev = None
    if cmp_on:
        prev_rng = F.previous_range(preset, d0, d1)
        prev = load(*prev_rng) if prev_rng[1] >= first else None

    state = {k: st.session_state.get(k) for k in (*F.FIELDS, "f_range")}
    if preset == "custom" and custom is None:       # half-picked range: keep the last complete one in link and account
        state["f_range"] = st.session_state.get("_flt", {}).get("f_range")
    _persist(user, state)
    c = Ctx(user, allowed, sel, F.month_start(d1), pub, cur.versions, cur.ev, cur.st, cur.rit, cur.coal, cur.fuel,
            cur.receipt, d0, d1, months=cur.months, anchor=anchor, last_complete=last_complete, preset=preset,
            compare=cmp_on, prev=prev, prev_range=prev_rng, plan_hidden=bool(weeks) or len(shift) < 2,
            unit_filtered=bool(types or models or units), hourly_days=_fill_days(cur.rit), active=extra)
    coverage(c)
    return c


WEEK_OPTS = ["Week 1", "Week 2", "Week 3", "Week 4"]


@st.fragment
def _more_filters(options: pd.DataFrame | None) -> None:
    """The filters in "More". Each choice reruns only this block (Type narrows Model, Model narrows Unit); the page
    recalculates once, on Apply."""
    _valid("f_week", WEEK_OPTS)
    st.multiselect("Week of month", WEEK_OPTS, key="f_week", help="1–7, 8–14, 15–21, 22–end of each month in the "
                   "period. All four weeks, or none, means the whole month.")
    _valid("f_shift", ["DS", "NS"])
    st.segmented_control("Shift", ["DS", "NS"], selection_mode="multi", key="f_shift")
    if options is not None and options.empty:
        st.caption(":material/info: No units in these dates yet: no Production Data events and no Hourly "
                   "production lines. Pick a longer period to filter by unit.")
    elif options is not None:
        type_opts = options["type"].dropna().unique()
        _valid("f_type", type_opts)
        types = st.multiselect("Type", sorted(type_opts, key=str), key="f_type")
        e2 = options[options["type"].isin(types)] if types else options
        model_opts = e2["model"].dropna().unique()
        _valid("f_model", model_opts)
        models = st.multiselect("Model", sorted(model_opts, key=str), key="f_model")
        e3 = e2[e2["model"].isin(models)] if models else e2
        _valid("f_unit", e3["unit_id"].unique())
        st.multiselect("Unit ID", sorted(e3["unit_id"].unique(), key=str), key="f_unit")
    if st.button("Apply", key="flt_apply", type="primary", icon=":material/check:", width="stretch"):
        st.rerun()


def _actions(share, reset) -> None:
    """Icon buttons at the end of the filter row: a shareable link, reset."""
    with share.popover(":material/link:", width="stretch", help="Share this view"):
        st.caption("Filters are remembered for your account and kept in the page link. Anyone with access to "
                   "these sites sees the same view with this link.")
        base = (st.context.url or "").split("?")[0]
        q = urlencode(F.to_query({k: st.session_state.get(k) for k in (*F.FIELDS, "f_range")}), safe=",")
        st.code(f"{base}?{q}" if q else base, language=None, wrap_lines=True)
    if reset.button(":material/restart_alt:", key="flt_reset", width="stretch",
                    help="Reset filters: all sites, from the 1st of this month to today"):
        for k in (*F.FIELDS, "f_range"):
            st.session_state.pop(k, None)
        st.session_state["_flt"] = {}
        st.query_params.clear()
        st.rerun()


def coal_estimate(c: Ctx) -> pd.DataFrame:
    """CG trips from Hourly production (trips × load, in t: approved shifts filling in, or the official ritase from
    the cutover on) for the site × dates without weighbridge tickets: the provisional coal of those days. Ritase
    columns; empty when there is none."""
    r = c.rit
    if r.empty or "source" not in r:
        return r.iloc[:0]
    est = r[(r["material_group"] == "CG") & r["source"].notna()]
    if len(c.coal) and len(est):        # per site × date: one site's tickets do not hide another site's day
        have = pd.MultiIndex.from_frame(c.coal[["site", "date"]])
        est = est[~pd.MultiIndex.from_frame(est[["site", "date"]]).isin(have)]
    return est


def _fill_days(rit: pd.DataFrame) -> list:
    from core.hourly import FILL
    if rit.empty or "source" not in rit:
        return []
    return sorted(rit.loc[rit["source"] == FILL, "date"].unique())


def _day_spans(days: list) -> str:
    """[1, 2, 3, 5 Dec] → '1–3 Dec, 5 Dec' (consecutive dates joined)."""
    spans, start = [], None
    for i, d in enumerate(days):
        start = start or d
        if i + 1 == len(days) or (days[i + 1] - d).days != 1:
            spans.append(F.range_label(start, d))
            start = None
    return ", ".join(spans)


def coverage(c: Ctx) -> None:
    """One muted line above the page title: which sites and dates, how fresh, when approved."""
    approved = pd.to_datetime(c.versions["reviewed_at"]).max() if len(c.versions) else None
    parts = [html.escape(", ".join(c.sites)), f"<b>{F.range_label(c.date_from, c.date_to)}</b>",
             F.PRESETS[c.preset].lower(), *[f"<b>{html.escape(x)}</b>" for x in c.active]]
    if c.anchor:
        fresh = f"data up to {c.anchor.day} {c.anchor:%b}"
        if c.last_complete and c.last_complete != c.anchor:
            fresh += f" (last complete day {c.last_complete.day} {c.last_complete:%b})"
        parts.append(fresh)
    if approved is not None and pd.notna(approved):
        parts.append(f"approved {approved.tz_convert(WIB):%d %b %H:%M}")
    if c.hourly_days:
        parts.append(f"<b>{html.escape(_day_spans(c.hourly_days))} from Hourly production</b> (approved shifts, "
                     "provisional until Production Data is approved)")
    if c.compare and c.prev_range:
        parts.append(f"compared with {F.range_label(*c.prev_range)}" if c.prev is not None
                     else f"no published data to compare for {F.range_label(*c.prev_range)}")
    st.markdown(f'<div style="color:var(--pr-muted);font-size:.85rem;margin:0 0 -.4rem">{" · ".join(parts)}</div>',
                unsafe_allow_html=True)


# ------------------------------------------------------------------ targets & configuration
def targets_for(c: Ctx) -> dict[str, float | None]:
    """Target for the selected sites and period. Each site × month is weighted by its hours in the filtered data,
    so a range across months or sites gets one fair target. If any site-month with hours has no target → None."""
    if c.ev.empty:
        return dict.fromkeys(METRICS)
    w = (c.ev[["site", "date", "category", "hours"]]
         .assign(month=pd.to_datetime(c.ev["date"]).dt.to_period("M").dt.to_timestamp().dt.date)
         .pipe(lambda e: metrics.time_buckets(e, ["site", "month"]))["T"])
    w = w[w > 0]
    with session_scope() as s:
        rows = repo.frame(s, select(m.Target.site, m.Target.year, m.Target.month,
                                    *[getattr(m.Target, x) for x in METRICS]).where(m.Target.site.in_(c.sites)))
    if rows.empty:
        return dict.fromkeys(METRICS)
    rows["mo"] = [dt.date(int(y), int(mo), 1) for y, mo in zip(rows["year"], rows["month"], strict=True)]
    tab = rows.set_index(["site", "mo"])
    out = {}
    for x in METRICS:
        vals = tab[x].reindex(w.index)
        out[x] = None if vals.isna().any() or w.sum() == 0 else float(np.average(vals, weights=w))
    return out


PLAN_HIDDEN = "hidden: Shift or Week filter on"


def plan_for(c: Ctx) -> pd.DataFrame:
    """Daily plan of the selected sites and dates. Empty values while a Shift or Week filter is on: the plan is set per
    month, and splitting it per shift or per week would assume how production is spread."""
    plan = plan_range(c.sites, c.date_from, c.date_to)
    return plan.assign(ob_plan=np.nan, coal_plan=np.nan) if c.plan_hidden else plan


def plan_range(sites: list[str], d0: dt.date, d1: dt.date) -> pd.DataFrame:
    """Daily OB / coal plan over any date range (months joined; a monthly plan is spread over its days)."""
    parts = [plan_daily(tuple(sites), mo) for mo in F.months_between(d0, d1)]
    out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["date", "ob_plan", "coal_plan"])
    return out[(out["date"] >= d0) & (out["date"] <= d1)].reset_index(drop=True)


@st.cache_data(ttl=600, show_spinner=False)
def pm_intervals() -> pd.DataFrame:
    with session_scope() as s:
        return repo.frame(s, select(m.PMInterval.model, m.PMInterval.interval_hm, m.PMInterval.tolerance_pct))


@st.cache_data(ttl=600, show_spinner=False)
def client_standby_codes() -> set[int]:
    with session_scope() as s:
        rows = list(s.execute(select(m.StandbyGroup.reason_code, m.StandbyGroup.grp)))
    return {c for c, g in rows if g == "client"} if rows else set(DEFAULT_CLIENT_STANDBY)


@st.cache_data(ttl=600, show_spinner=False)
def plan_daily(sites: tuple[str, ...], month: dt.date) -> pd.DataFrame:
    """Daily plan per date (all selected sites): each site's monthly plan spread evenly over the calendar days
    (rows with a date, from the former daily plan, are ignored)."""
    days = calendar.monthrange(month.year, month.month)[1]
    dates = [dt.date(month.year, month.month, d) for d in range(1, days + 1)]
    with session_scope() as s:
        rows = repo.frame(s, select(m.PlanProduction.site, m.PlanProduction.date, m.PlanProduction.ob_bcm,
                                    m.PlanProduction.coal_ton)
                          .where(m.PlanProduction.site.in_(sites), m.PlanProduction.year == month.year,
                                 m.PlanProduction.month == month.month))
    out = pd.DataFrame({"date": dates, "ob_plan": 0.0, "coal_plan": 0.0})
    if rows.empty:
        return out.assign(ob_plan=np.nan, coal_plan=np.nan)
    monthly = rows[rows["date"].isna()]
    if monthly.empty:
        return out.assign(ob_plan=np.nan, coal_plan=np.nan)
    for col, src in (("ob_plan", "ob_bcm"), ("coal_plan", "coal_ton")):
        out[col] = monthly[src].sum() / days if monthly[src].notna().any() else np.nan
    return out


# ------------------------------------------------------------------ display
def kpi(col, label: str, value, target=None, kind: str = "pct", higher_better: bool = True, help: str | None = None,
        prev=None, no_target: str = "no target"):
    """KPI card: actual, target, difference (coloured). No target → 'no target'. With `prev` (compare on), a second
    line gives the change against the previous period."""
    fmt = {"pct": fmt_pct, "h": lambda v: fmt_num(v, 1) + " hrs", "n": fmt_num, "n1": lambda v: fmt_num(v, 1),
           "n2": lambda v: fmt_num(v, 2)}[kind]
    if value is None or pd.isna(value):
        col.metric(label, "—", help=help)
    elif target is None or pd.isna(target):
        col.metric(label, fmt(value), no_target, delta_color="gray", delta_arrow="off", help=help)
    else:
        diff = value - target
        dtxt = (f"{diff * 100:+.1f}%" if kind == "pct" else f"{diff:+,.1f}") + f" vs target {fmt(target)}"
        miss = T.miss_level(value, target, higher_better) == 2
        col.metric(label, fmt(value), dtxt, delta_color="orange" if miss else "gray", help=help)
    if prev is not None and not pd.isna(prev) and value is not None and not pd.isna(value):
        col.caption(change_text(value, prev, kind, higher_better))


def headline(d) -> dict:
    """Headline figures of a Ctx or Loaded (PA, UoA, MA, EU, MTBS, MTTR, MTBF, SchedDown, OB, coal, fuel).
    None → {} so `prev.get(x)` stays None when there is nothing to compare with."""
    if d is None or d.ev.empty:
        return {}
    k = metrics.kpis(d.ev).iloc[0]
    r = metrics.reliability(d.ev, d.st).iloc[0]
    return {**{x: k[x] for x in ("PA", "UoA", "MA", "EU")}, **{x: r[x] for x in ("MTBS", "MTTR", "MTBF", "SchedDown")},
            "OB": d.rit.loc[d.rit["material_group"] == "OB", "volume"].sum() if len(d.rit) else 0,
            "coal": d.coal["ton"].sum() if len(d.coal) else 0,
            "fuel": d.fuel["liters"].sum() if len(d.fuel) else 0}


def change_text(value, prev, kind: str = "n", higher_better: bool = True) -> str:
    """'▲ +2.1 pts vs previous (84.0%)' / '▼ −12% vs previous (1,203)'; worse changes are marked in orange."""
    diff = value - prev
    if kind == "pct":
        txt = f"{diff * 100:+.1f} pts"
    elif prev:
        txt = f"{diff / abs(prev):+.0%}"
    else:
        txt = f"{diff:+,.1f}"
    arrow = "▲" if diff > 0 else "▼" if diff < 0 else "="
    was = fmt_pct(prev) if kind == "pct" else fmt_num(prev, 1 if kind in ("h", "n1") else 0)
    worse = (diff < 0) if higher_better else (diff > 0)
    s = f"{arrow} {txt} vs previous ({was})"
    return f":orange[{s}]" if worse and diff != 0 else s


def plot(fig: go.Figure, height: int = 360, bottom: int = 10) -> None:
    named = [tr for tr in fig.data if getattr(tr, "showlegend", None) is not False and getattr(tr, "name", None)]
    if len(named) > 1 and fig.layout.showlegend is not False and fig.layout.legend.y is None:
        # a legend at the top collides with the chart title: put it under the x axis instead
        fig.update_layout(legend=dict(orientation="h", traceorder="normal", x=0, xanchor="left",
                                      yref="container", y=0, yanchor="bottom"))
        bottom, height = max(bottom, 56), height + 30
    fig.update_layout(template="streamlit+haulroad", height=height, margin=dict(l=10, r=10, t=48, b=bottom), legend_title_text="")
    st.plotly_chart(fig, width="stretch", config={"displaylogo": False})


def ranking(df: pd.DataFrame, cat: str, val: str, title: str, color: str, pct: bool = True, top: int = 15,
            ascending: bool = False, height: int | None = None, digits: int = 0):
    # `ascending` picks which rows (lowest or highest `top`); they are always drawn highest at the top
    d = df.sort_values(val, ascending=ascending).head(top).sort_values(val, ascending=True)
    text = d[val].map(fmt_pct) if pct else d[val].map(lambda v: fmt_num(v, digits))
    fig = go.Figure(go.Bar(x=d[val], y=d[cat].astype(str), orientation="h", marker_color=color, text=text,
                           textposition="outside", cliponaxis=False))
    top = float(d[val].max()) if len(d) and pd.notna(d[val].max()) else 0.0
    upper = max(top, 1.0 if pct else 0.0) * 1.18 or 1.0
    fig.update_layout(title=title, xaxis=dict(tickformat=".0%" if pct else ",", showgrid=True, range=[0, upper]),
                      yaxis=dict(type="category"))
    plot(fig, height or max(260, 26 * len(d) + 80))


def stacked_dist(ev: pd.DataFrame, by: str, title: str, top: int = 20):
    b = metrics.time_buckets(ev, [by])
    b = b[b["T"] > 0].sort_values("T", ascending=False).head(top)
    fig = go.Figure()
    for c in "RISD":
        fig.add_bar(y=b.index.astype(str), x=b[c] / b["T"], name=CAT_LABEL[c], orientation="h",
                    marker_color=COL_CAT[c], text=(b[c] / b["T"]).map(lambda v: f"{v:.0%}" if v >= .06 else ""),
                    textposition="inside")
    fig.update_layout(barmode="stack", title=title, xaxis=dict(tickformat=".0%", range=[0, 1]),
                      yaxis=dict(type="category", autorange="reversed"),
                      legend=dict(orientation="h", traceorder="normal", x=0, xanchor="left",
                                  yref="container", y=0, yanchor="bottom"))  # below the axis, clear of the title
    plot(fig, max(300, 26 * len(b) + 130), bottom=56)


def pareto(df: pd.DataFrame, cat: str, val: str, title: str, color: str = T.DOWN, top: int = 12):
    d = df.groupby(cat, dropna=False)[val].sum().sort_values(ascending=False).head(top)
    cum = d.cumsum() / d.sum() if d.sum() else d
    fig = go.Figure()
    fig.add_bar(x=d.index.astype(str), y=d.values, marker_color=color, name=val)
    fig.add_scatter(x=d.index.astype(str), y=cum.values, yaxis="y2", mode="lines+markers", name="cumulative",
                    line=dict(color=T.ACCENT))
    fig.update_layout(title=title, yaxis2=dict(overlaying="y", side="right", tickformat=".0%", range=[0, 1.05]),
                      xaxis=dict(type="category"), showlegend=False)
    plot(fig, 380)


def summary(*parts: str) -> None:
    """One plain sentence under the page title that says what matters most."""
    text = ". ".join(p.rstrip(".")[:1].upper() + p.rstrip(".")[1:] for p in parts if p)
    if text:
        text = html.escape(text)  # parts contain names read from uploaded workbooks (reasons, units, sites)
        st.markdown(f'<div style="border-left:3px solid {T.ACCENT};padding:2px 0 2px 12px;margin:-4px 0 14px;'
                    f'font-size:1.02rem;color:var(--pr-text)">{text}.</div>', unsafe_allow_html=True)


def reconcile(c: Ctx, sheets: list[str], measures: list[str] | None = None) -> None:
    """Why these figures can differ from the source file: what the upload left out (rows without a date or unit,
    cancelled tickets, …) and what is counted under site UNMAPPED, with the amount (L, BCM, t, h) of each. From the
    data quality findings of the versions shown; findings of uploads made before amounts were recorded show their
    count only."""
    from core.dq import EXCLUDED, UNMAPPED_RULES
    d = c.dq()
    if d.empty or "amount" not in d:
        return
    d = d[d["sheet"].isin(sheets) & d["rule"].isin(EXCLUDED.keys() | UNMAPPED_RULES.keys())]
    if UNMAPPED in c.sites:                     # UNMAPPED is shown: its figures are in the totals
        d = d[~d["rule"].isin(UNMAPPED_RULES.keys())]
    # timestamps on both sides: .dt.date of an all-empty column stays datetime64 and cannot compare with a date
    dates = pd.to_datetime(d["date"], errors="coerce")
    d = d[dates.isna() | dates.between(pd.Timestamp(c.date_from), pd.Timestamp(c.date_to))]
    if measures:
        d = d[d["measure"].isin(measures) | d["measure"].isna()]
    # a row without a site is reported to every site of its file: count it once
    d = d.drop_duplicates(["upload_id", "rule", "sheet", "row_ref", "unit_id", "detail", "measure"])
    if d.empty:
        return
    d = d.assign(effect=np.where(d["rule"].isin(EXCLUDED.keys()), "not counted", "counted under UNMAPPED"),
                 reason=d["rule"].map({**EXCLUDED, **UNMAPPED_RULES}), measure=d["measure"].fillna(""))
    g = (d.groupby(["effect", "reason", "sheet", "measure"], dropna=False)
          .agg(findings=("rule", "size"), amount=("amount", lambda s: s.sum(min_count=1))).reset_index()
          .sort_values(["effect", "amount"], ascending=[False, False]))
    head = []
    for eff in ("not counted", "counted under UNMAPPED"):
        e = g[(g["effect"] == eff) & g["amount"].notna()]
        tot = e.groupby("measure")["amount"].sum()
        if len(tot):
            head.append(" + ".join(f"{fmt_num(v)} {k}" for k, v in tot.items()) + f" {eff}")
    if not head:
        head = [f"{int(g['findings'].sum())} data quality finding(s) affect these figures"]
    with st.expander("Difference with the source file: " + " · ".join(head)):
        st.dataframe(g.assign(amount=g["amount"].map(lambda v: "" if pd.isna(v) else fmt_num(v)))
                     [["effect", "amount", "measure", "reason", "sheet", "findings"]],
                     hide_index=True, width="stretch",
                     column_config={"amount": st.column_config.TextColumn("Amount"),
                                    "findings": st.column_config.NumberColumn("Findings", format="%d")})
        st.caption("The source file adds these up; this page does not, or shows them under site UNMAPPED. Rows, Excel "
                   "row numbers and units are on the Data quality page. An empty amount: uploaded before amounts were "
                   "recorded (upload the month again to see it).")


def gap_text(name: str, value, target, unit: str = "%", higher_better: bool = True) -> str:
    """'UoA 47.3%, 12.7% below target' / '' when no target."""
    if value is None or pd.isna(value):
        return ""
    val = f"{value * 100:.1f}%" if unit == "%" else f"{value:,.1f} {unit}"
    if target is None:
        return f"{name} {val} (no target set)"
    diff = value - target
    size = f"{abs(diff) * 100:.1f}%" if unit == "%" else f"{abs(diff):,.1f} {unit}"
    side = ("above" if diff >= 0 else "below")
    return f"{name} {val}, {size} {side} target"

