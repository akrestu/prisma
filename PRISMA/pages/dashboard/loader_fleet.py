"""Loader & hauler productivity for OB (BCM/h) and CG (t/h) with haul distance, hourly → yearly, against the
site's productivity target per model (internal or client), Setup → Productivity targets."""
from functools import cache

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core import dash
from core import prod_target as PT
from core import theme as T
from core.periods import (
    PERIOD_LABEL,
    PERIODS,
    UNIT,
    bucket,
    bucket_order,
    fleet_summary,
    pretty,
    productivity,
    split_hourly,
    with_week,
)
from core.ui import excel_download, fmt_num
from db import repo
from db.engine import session_scope

c = dash.context("loader_fleet", unit_filter=False, title="Loader & hauler productivity", hourly_fill=True)
st.title("Loader & hauler productivity")
st.caption("Productivity of each loader and its haulers against target.")

with session_scope() as s:
    ld_def, hl_def = repo.productivity_targets(s, c.sites)
a, b, bb = st.columns([3, 2, 2])
basis = bb.segmented_control("Target", list(PT.BASES), default="internal", key="prod_basis",
                             format_func=lambda x: "Internal (WBK)" if x == "internal" else "Client (BAU)",
                             help="Productivity target per model of each unit's site (Setup → Productivity targets). "
                                  "Internal uses the client value where the internal one is empty."
                             ) or "internal"
period = a.segmented_control("Granularity", PERIODS, default="daily", format_func=PERIOD_LABEL.get,
                             key="prod_period") or "daily"
group = b.segmented_control("Material", ["OB", "CG"], default="OB", key="prod_group",
                            format_func=lambda g: "OB (BCM)" if g == "OB" else "Coal getting (t)") or "OB"
unit = UNIT[group]
st.caption({
    "hourly": "Hourly profile over the selected dates (by production hour 06-07 … 05-06).",
    "daily": "Per day within the selected dates.",
    "weekly": "Per week of each month within the selected dates (1–7, 8–14, 15–21, 22–end).",
    "monthly": "Per month within the selected dates (pick a longer range, e.g. This year, to see more months).",
    "yearly": "Per year within the selected dates (pick a range across years to compare them).",
}[period])

# every granularity reads the selected dates, so the cards always match the range in the header
with st.spinner(f"Calculating {group} productivity ({PERIOD_LABEL[period].lower()})…", show_time=True):
    ev, rit = c.ev, c.rit
    if rit.empty or rit[rit["material_group"] == group].empty:
        st.info(f"No {group} trips for this selection.")
        st.stop()

    rit = with_week(rit)
    # trips from Hourly production on a site × date without Equipment Events have no Ready hours
    has_ev = set(zip(ev["site"], ev["date"], strict=True)) if len(ev) else set()
    filled = (rit["source"].notna() & pd.Series([k not in has_ev for k in zip(rit["site"], rit["date"], strict=True)],
                                                index=rit.index)) if "source" in rit else pd.Series(False, index=rit.index)
    if period == "hourly":
        evb = split_hourly(ev)
        key = ["hour_slot"]
        rit = rit[~filled]       # an hour slot sums many days: leave out the days without hours
        if rit[rit["material_group"] == group].empty:
            st.info(f"The hourly profile needs Ready hours from Production Data; the {group} trips of these dates "
                    "come from Hourly production only. Pick **Daily** to see their volume.")
            st.stop()
    else:
        evb = ev
        key = ["date"]
    # productivity per unit per base key (hour slot or date), then rolled up to the chosen period
    ld = productivity(rit, evb, "loader", key, group)
    hl = productivity(rit, evb, "hauler", key, group)
    fill_keys = (set(zip(rit.loc[filled, "loader"], rit.loc[filled, "date"], strict=True)),
                 set(zip(rit.loc[filled, "hauler"], rit.loc[filled, "date"], strict=True))) if period != "hourly" else (set(), set())
    for df, fk in ((ld, fill_keys[0]), (hl, fill_keys[1])):
        if len(df):
            # volume_h: volume of the unit-days with Ready hours, the numerator of every per-hour figure
            has_h = [(u, d) not in fk for u, d in zip(df["unit"], df[key[0]], strict=True)]
            df["volume_h"], df["rit_h"] = df["volume"].where(has_h, 0.0), df["rit"].where(has_h, 0.0)
            if period == "hourly":
                df["bucket"] = df["hour_slot"]
            else:
                tmp = with_week(df.assign(date=pd.to_datetime(df["date"])))
                df["bucket"] = bucket(tmp, period).to_numpy()

    fl = fleet_summary(ld, ["bucket"])
    fh = fleet_summary(hl, ["bucket"])
    order = bucket_order(fl.index, period)
    fl, fh = fl.reindex(order), fh.reindex(order)
    labels = [pretty(x, period) for x in order]

tot_l, tot_h = fleet_summary(ld, []), fleet_summary(hl, [])
material = "OB" if group == "OB" else "CG - Coal Getting"


@cache    # one lookup per role × model × site in this run, not one per unit
def target_of(role: str, model, site=None) -> float | None:
    """Target of a model at the unit's site (Setup → Productivity targets)."""
    tbl = ld_def if role == "loader" else hl_def
    tbl = tbl[tbl["site"] == site] if site is not None and len(tbl) else tbl
    fn, arg = (PT.model_target, material) if role == "loader" else (PT.hauler_target, group)
    if basis == "internal":                     # internal first, client where the internal value is empty
        return PT.first_target(fn, model, arg, tbl)
    return fn(model, arg, tbl, basis)


unit_site = {r: rit.dropna(subset=[r]).groupby(r)["site"].first().to_dict() if "site" in rit else {}
             for r in ("loader", "hauler")}


def fleet_target(df: pd.DataFrame, role: str) -> float | None:
    """Ready-hour weighted default of the units that have one (the fleet's yardstick)."""
    if df.empty:
        return None
    u = df.groupby("unit").agg(model=("model", "first"), h=("ready_h", "sum"))
    u["t"] = [target_of(role, mo, unit_site[role].get(un)) for un, mo in zip(u.index, u["model"], strict=True)]
    u = u.dropna(subset=["t"])
    return float((u["t"] * u["h"]).sum() / u["h"].sum()) if len(u) and u["h"].sum() else None


tgt_l, tgt_h = fleet_target(ld, "loader"), fleet_target(hl, "hauler")
best = ld.groupby("unit").agg(v=("volume_h", "sum"), h=("ready_h", "sum"))
best = (best["v"] / best["h"].where(best["h"] > 0)).dropna().sort_values(ascending=False)
dash.summary(f"Loaders move {fmt_num(tot_l['per_hour'].iloc[0], 1)} {unit} per Ready hour and haulers "
             f"{fmt_num(tot_h['per_hour'].iloc[0], 1)} {unit}",
             f"average haul {fmt_num(tot_l['dist_h'].iloc[0] / 1000, 2)} km horizontal and "
             f"{fmt_num(tot_l['dist_v'].iloc[0])} m vertical",
             f"best loader {best.index[0]} at {fmt_num(best.iloc[0], 1)} {unit}/h" if len(best) else "")
dash.reconcile(c, ['Hauler Trips', 'Equipment Events'])
k = st.columns(6)
k[0].metric(f"{group} volume ({unit})", fmt_num(tot_l["volume"].iloc[0]))   # unit in the label: six cards are narrow
k[1].metric("Trips", fmt_num(tot_l["rit"].iloc[0]))
dash.kpi(k[2], f"Loader {unit}/h", tot_l["per_hour"].iloc[0], tgt_l, kind="n1",
         help="Volume / loader Ready hours; target = site target per model weighted by Ready hours")
dash.kpi(k[3], f"Hauler {unit}/h", tot_h["per_hour"].iloc[0], tgt_h, kind="n1",
         help="Volume / hauler Ready hours; target = site target per model weighted by Ready hours")
k[4].metric("Horizontal distance", f"{fmt_num(tot_l['dist_h'].iloc[0])} m", "trip-weighted", delta_color="off")
k[5].metric("Vertical distance", f"{fmt_num(tot_l['dist_v'].iloc[0])} m", "trip-weighted", delta_color="off")

left, right = st.columns(2)
with left:
    fig = go.Figure()
    fig.add_bar(x=labels, y=fl["volume"], name=f"Volume ({unit})", marker_color=T.ACCENT if group == "OB" else T.READY,
                opacity=.55)
    fig.add_scatter(x=labels, y=fl["per_hour"], name=f"Loader {unit}/h", yaxis="y2", line=dict(color=T.PA_COLOR, width=3))
    fig.add_scatter(x=labels, y=fh["per_hour"], name=f"Hauler {unit}/h", yaxis="y2", line=dict(color=T.MISS, width=3))
    per = {"hourly": "hour", "daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    fig.update_layout(title=f"{group} volume & productivity per {per}",
                      xaxis=dict(type="category"), yaxis=dict(title=unit),
                      yaxis2=dict(overlaying="y", side="right", title=f"{unit} per Ready hour"))
    dash.plot(fig, 380)
with right:
    fig = go.Figure()
    fig.add_scatter(x=labels, y=fl["dist_h"], name="Horizontal (m)", line=dict(color=T.PA_COLOR, width=3))
    fig.add_scatter(x=labels, y=fl["dist_v"], name="Vertical (m)", yaxis="y2", line=dict(color=T.ACCENT, width=3))
    fig.update_layout(title=f"{group} haul distance (trip-weighted)", xaxis=dict(type="category"),
                      yaxis=dict(title="horizontal (m)"), yaxis2=dict(overlaying="y", side="right", title="vertical (m)"))
    dash.plot(fig, 380)


PER_COL = {"hourly": "Hour", "daily": "Date", "weekly": "Week", "monthly": "Month", "yearly": "Year"}[period]


def unit_table(df: pd.DataFrame, role: str, per_bucket: bool = False) -> pd.DataFrame:
    """One row per unit (total of the selected dates) or, with `per_bucket`, per unit and hour/day/week/month/year."""
    by = ["unit", "bucket"] if per_bucket else ["unit"]
    g = df.groupby(by).agg(model=("model", "first"), volume=("volume", "sum"), trips=("rit", "sum"),
                           ready_h=("ready_h", "sum"), work_h=("work_h", "sum"), volume_h=("volume_h", "sum"),
                           rit_h=("rit_h", "sum"))
    w = df.assign(wh=df["dist_h"] * df["rit"], wv=df["dist_v"] * df["rit"]).groupby(by)[["wh", "wv"]].sum()
    g["per_hour"] = g["volume_h"] / g["ready_h"].where(g["ready_h"] > 0)
    g["per_hour_work"] = g["volume_h"] / g["work_h"].where(g["work_h"] > 0)
    g["trips_per_hour"] = g["rit_h"] / g["ready_h"].where(g["ready_h"] > 0)
    g["dist_h"], g["dist_v"] = w["wh"] / g["trips"], w["wv"] / g["trips"]
    g = g.drop(columns=["volume_h", "rit_h"]).reset_index()
    g["target"] = [target_of(role, mo, unit_site[role].get(un)) for un, mo in zip(g["unit"], g["model"], strict=True)]
    g["ach"] = g["per_hour"] / g["target"]
    if per_bucket:
        # units by their total volume (largest first), each unit's periods in time order
        rank = g.groupby("unit")["volume"].sum().rank(ascending=False, method="first")
        pos = {b: i for i, b in enumerate(bucket_order(g["bucket"].unique(), period))}
        g = (g.assign(_r=g["unit"].map(rank), _p=g["bucket"].map(pos)).sort_values(["_r", "_p"])
             .drop(columns=["_r", "_p"]))
        # full labels (the chart's short ones drop the year / month): 01 Dec 2023, 2023-12 Week 1-7, Dec 2023
        g["bucket"] = [pd.Timestamp(x).strftime("%d %b %Y") if period == "daily"
                       else x if period == "weekly" else pretty(x, period) for x in g["bucket"]]
        g = g[["unit", "bucket"] + [x for x in g.columns if x not in ("unit", "bucket")]]
    else:
        g = g.sort_values("volume", ascending=False)
    return g.rename(columns={"unit": role.title(), "bucket": PER_COL, "model": "Model", "volume": f"Volume ({unit})",
                             "trips": "Trips",
                             "ready_h": "Ready h", "work_h": "Ready+Idle h", "per_hour": f"{unit}/Ready h",
                             "per_hour_work": f"{unit}/(Ready+Idle) h", "trips_per_hour": "Trips/Ready h",
                             "dist_h": "Horizontal (m)", "dist_v": "Vertical (m)",
                             "target": f"Target {unit}/h", "ach": "Achievement"})


cfg = lambda cols: {x: st.column_config.NumberColumn(format="percent" if x == "Achievement" else "%,.1f")  # noqa: E731
                    for x in cols}
per_bucket = st.toggle(f"Detail per {PER_COL.lower()}", value=True, key="prod_per_bucket",
                       help=f"On: one row per unit and {PER_COL.lower()} of the selected dates. "
                            "Off: one row per unit with its total. The ranking always shows the totals.")
num_cols = lambda t: [x for x in t.columns if pd.api.types.is_numeric_dtype(t[x])]  # noqa: E731
t1, t2 = st.tabs(["Loaders", "Haulers"])
with t1:
    tl = unit_table(ld, "loader")
    show = unit_table(ld, "loader", True) if per_bucket else tl
    a, b = st.columns([1, 1.6])
    with a:
        dash.ranking(tl.dropna(subset=[f"{unit}/Ready h"]), "Loader", f"{unit}/Ready h", f"Loader {unit} per Ready hour",
                     T.ACCENT if group == "OB" else T.READY, pct=False, digits=1)
    with b:
        st.dataframe(show, hide_index=True, width="stretch", height=420, column_config=cfg(num_cols(show)))
        excel_download(show, f"loader_productivity_{group}_{period}.xlsx", key="dl_ld")
with t2:
    th = unit_table(hl, "hauler", per_bucket)
    mdl = hl.groupby("model").agg(volume=("volume_h", "sum"), ready_h=("ready_h", "sum"), rit=("rit", "sum")).reset_index()
    mdl["per_hour"] = mdl["volume"] / mdl["ready_h"].where(mdl["ready_h"] > 0)
    a, b = st.columns([1, 1.6])
    with a:
        dash.ranking(mdl.dropna(subset=["per_hour"]), "model", "per_hour", f"Hauler {unit} per Ready hour by model",
                     T.PA_COLOR, pct=False, digits=1)
    with b:
        st.dataframe(th, hide_index=True, width="stretch", height=420, column_config=cfg(num_cols(th)))
        excel_download(th, f"hauler_productivity_{group}_{period}.xlsx", key="dl_hl")

st.caption(f"Targets: productivity target per model of each unit's site, {PT.BASIS_LABEL[basis].lower()}"
           f"{' (client where empty)' if basis == 'internal' else ''} "
           "(Setup → Productivity targets); a model without a target has none. "
           "Ready hours come from the Equipment Events sheet; days taken from Hourly production have none yet, so "
           "they add volume, trips and distance but not to the per-hour figures. A unit working on both OB and CG in the same "
           f"{'hour' if period == 'hourly' else 'day'} has its hours shared by its trip share. "
           "Distances are averages weighted by trips.")
