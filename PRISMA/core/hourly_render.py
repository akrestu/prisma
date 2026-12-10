"""HTML for the hourly production TV screen (1920×1080, one screen, no scrolling, read from across the room).

Reading order: the header says where and when; the two hero panels answer "is this shift on pace?" (big shift
number, pace against the target so far, projection to shift end, bars per hour against the dashed target per hour);
the KPI matrix gives day / month to date / month for OB, coal and SR; the fleet boards show who is behind, hour by
hour, as tiles: teal = target met, orange = below, grey = rest or nothing entered yet, yellow edge = the running
hour, red edge = an hour with a breakdown. Remarks follow each board, one line per excavator.
"""
from __future__ import annotations

import datetime as dt
from html import escape

import pandas as pd

from core import brand
from core import theme as T
from core.config import WIB
from core.hourly import REMARKS, SLOTS, remark_category
from core.hourly_tv import GROUPS, HourlyTv
from core.tv_render import FONT, KIOSK_CSS, _svg

OK, MISS, NOW = T.PA_COLOR, T.MISS, T.ACCENT
UNIT = {"OB": "BCM", "CG": "t"}
TITLE = {"OB": "Overburden", "CG": "Coal"}
# Two palettes: dark for the site TV, light for screenshots shared in chat groups or bright rooms. Fills keep the
# data colours; text colours (…T) are darker in light mode so they stay readable on paper white.
THEMES = ("dark", "light")
PALETTE = {
    "dark": {**T.DARK, "NOW": NOW, "NOWT": NOW, "ONNOW": T.BG, "OK": OK, "MISS": MISS, "OKT": OK, "MISST": MISS,
             "OB": T.ACCENT, "CG": T.READY, "IDLE": T.IDLE, "OKBG": "rgba(79,193,166,.30)",
             "MISSBG": "rgba(240,138,60,.36)", "RDOWN": "#FF6B6B", "RDELAY": "#7FB3E0", "RMAINT": "#C08BE0",
             "DOTNOTE": "#C9C6BE"},
    "light": {**T.LIGHT, "NOW": NOW, "NOWT": "#8A6A00", "ONNOW": "#141517", "OK": OK, "MISS": MISS,
              "OKT": "#1E7F67", "MISST": "#B4520F", "OB": "#B88A00", "CG": "#2F78B5", "IDLE": "#7FA9CC",
              "OKBG": "rgba(79,193,166,.28)", "MISSBG": "rgba(240,138,60,.30)", "RDOWN": "#C62828",
              "RDELAY": "#2F6EA8", "RMAINT": "#8A3FB0", "DOTNOTE": "#6B6964"},
}

MONO = "'IBM Plex Mono', 'JetBrains Mono', Consolas, 'DejaVu Sans Mono', monospace"
MONTH_ID = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

CSS_TEMPLATE = """
@font-face{font-family:'IBM Plex Sans';font-weight:400;src:url(/app/static/fonts/ibm-plex-sans-400.woff2) format('woff2')}
@font-face{font-family:'IBM Plex Sans';font-weight:500;src:url(/app/static/fonts/ibm-plex-sans-500.woff2) format('woff2')}
@font-face{font-family:'IBM Plex Sans';font-weight:600;src:url(/app/static/fonts/ibm-plex-sans-600.woff2) format('woff2')}
@font-face{font-family:'IBM Plex Sans';font-weight:700;src:url(/app/static/fonts/ibm-plex-sans-700.woff2) format('woff2')}
.hv{container-type:inline-size;background:%(BG)s;color:%(TEXT)s;font-family:%(F)s;font-variant-numeric:tabular-nums;
 box-sizing:border-box;padding:1.1cqw 1.6cqw;overflow:hidden;display:flex;flex-direction:column}
.hv>.in{display:flex;flex-shrink:0;flex-direction:column;gap:.8cqw;transform-origin:0 0}.hv>.in>*{flex-shrink:0}
.hv.preview{aspect-ratio:16/9;width:100%%;border-radius:4px}
.hv.kiosk{width:min(100vw,177.78vh);height:min(100vh,56.25vw);margin:0 auto}
.hv *{box-sizing:border-box;font-family:%(F)s;min-width:0}
.hv .ft td,.hv .ft td *,.hv .kpi .a,.hv .big,.hv .clk,.hv .hr,.hv .mono{font-family:%(M)s}
.hv table,.hv td,.hv th{color:%(TEXT)s}
.hh{display:flex;justify-content:space-between;align-items:center}
.hh .l{display:flex;align-items:center;gap:1cqw}
.hh img{width:2.2cqw;height:2.2cqw}
.hh .site{font-size:1.75cqw;font-weight:700;letter-spacing:-.01em}
.hh .what{font-size:1.2cqw;color:%(MUTED)s}.hh .what b{color:%(TEXT)s;font-weight:600}
.hh .hr{font-size:1.1cqw;font-weight:600;color:%(ONNOW)s;background:%(NOW)s;padding:.2cqw .7cqw;border-radius:.1cqw}
.hh .r{display:flex;align-items:center;gap:1.5cqw;font-size:.95cqw;color:%(MUTED)s}
.hh .r b{color:%(TEXT)s;font-weight:600}
.hh .app{font-weight:700;letter-spacing:.14em;color:%(MUTED)s}
.hh .clk{font-size:2.5cqw;font-weight:700;color:%(TEXT)s;letter-spacing:-.02em;line-height:1}
.top{display:grid;grid-template-columns:1fr 1fr .78fr;gap:1.1cqw;height:13.6cqw}
.hero{display:grid;grid-template-columns:minmax(0,.95fr) minmax(0,1.05fr);gap:.6cqw;border-top:.12cqw solid var(--c);padding-top:.7cqw}
.hero .name{font-size:.95cqw;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--c)}
.hero .big{font-size:4.1cqw;font-weight:700;line-height:1.05;letter-spacing:-.02em;margin-top:.2cqw;white-space:nowrap}
.hero .big small{font-size:1.15cqw;font-weight:500;color:%(MUTED)s;margin-left:.4cqw;letter-spacing:0}
.hero .pace{font-size:.95cqw;color:%(MUTED)s;line-height:1.45;white-space:nowrap}
.hero .pace .p{font-size:1.7cqw;font-weight:700;margin-right:.5cqw}
.hero .pace b{color:%(TEXT)s;font-weight:600}
.hero .chart{width:100%%;height:100%%;display:block;object-fit:contain;object-position:center bottom}
.kpi{border-collapse:collapse;width:100%%;height:100%%;table-layout:fixed;border-top:.12cqw solid %(DIM)s}
.kpi th{font-size:.82cqw;font-weight:600;color:%(MUTED)s;text-align:left;padding:.55cqw .4cqw .2cqw;white-space:nowrap}
.kpi th:first-child{width:12%%}
.kpi td{padding:.15cqw .4cqw;vertical-align:top}
.kpi td.m{font-size:.85cqw;font-weight:700;padding-top:.45cqw}
.kpi .a{font-size:1.45cqw;font-weight:700;line-height:1.15;white-space:nowrap}
.kpi .s{font-size:.78cqw;color:%(MUTED)s;line-height:1.3}
.brd{display:flex;flex-direction:column}
.brd .bt{display:flex;align-items:baseline;gap:.6cqw;margin-bottom:.25cqw}
.brd .bt h3{margin:0;font-size:1.45cqw;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--c)}
.brd .bt span{font-size:.95cqw;color:%(MUTED)s}
.ft{width:100%%;border-collapse:collapse;table-layout:fixed}
.ft th{font-size:.8cqw;color:%(MUTED)s;font-weight:500;padding:.2cqw .35cqw;text-align:right;border-bottom:.06cqw solid %(LINE)s;white-space:nowrap}
.ft th.l,.ft td.l{text-align:left}.ft th.now{color:%(NOWT)s;font-weight:700}
.ft td{font-size:1.05cqw;padding:.06cqw;text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;vertical-align:middle}
.ft tr.rw td{border-bottom:.05cqw solid %(LINE)s}
.ft td.l,.ft td.l *{font-family:%(F)s}.ft td.l{padding:.25cqw .35cqw}
.ft td.l .u{font-family:%(M)s;font-size:1.05cqw;font-weight:700}.ft .u small{font-size:.72em;font-weight:400;color:%(MUTED)s;margin-left:.4cqw}
.ft .op{font-size:.82cqw;color:%(MUTED)s;line-height:1.25}
.ft td.hl,.ft td.ma{font-size:.7cqw;white-space:normal;line-height:1.3}.ft td.hl b{font-weight:700}
.ft td.tg{color:%(MUTED)s;padding-right:.5cqw}
.ft .c{height:2.75cqw;display:flex;align-items:center;justify-content:flex-end;padding:0 .45cqw;margin:.05cqw;font-weight:500}
.ft .c.hi{background:%(OKBG)s;color:%(OKT)s}.ft .c.lo{background:%(MISSBG)s;color:%(MISST)s}
.ft .c.rs,.ft .c.no{background:%(SURFACE)s;color:%(DIM)s;justify-content:center;font-family:%(F)s;font-size:.65cqw;letter-spacing:.08em}
.ft .c.no{letter-spacing:0;text-align:center;line-height:1.05;font-size:.68cqw}
.ft .c.now{box-shadow:inset 0 0 0 .14cqw %(NOW)s;justify-content:center;color:%(NOWT)s}
.ft .c.now.hi,.ft .c.now.lo{justify-content:flex-end}
.ft .c.bd{box-shadow:inset 0 0 0 .14cqw %(RDOWN)s}
.ft .c.fu{color:%(DIM)s;justify-content:center}
.ft td.tot{font-weight:700;padding-right:.4cqw}.ft td.ach{font-weight:700;padding-right:.2cqw}
.ft tr.tt td{font-size:.92cqw;font-weight:700;padding:.45cqw .35cqw;color:%(TEXT)s}
.ft tr.tt td small{font-weight:400;color:%(DIM)s;margin-left:.35cqw}.ft tr.tt td.l{color:%(MUTED)s}
.ft tr.tt td.tg{color:%(MUTED)s}
.ev{font-size:var(--ef,.98cqw)}
.ev .fl{display:grid;grid-template-columns:6.4cqw minmax(0,1fr);gap:.6cqw;padding:.38cqw 0 .38cqw .9cqw;align-items:baseline;
 border-left:.22cqw solid var(--c);border-bottom:.05cqw solid %(LINE)s;line-height:1.55}
.ev .fl .u{font-family:%(M)s;font-weight:700}
.ev .it .t{font-family:%(M)s;font-weight:600;margin-right:.35cqw}
.ev .it .nt{color:%(MUTED)s}
.ev .sep{color:%(DIM)s;margin:0 .6cqw}
.ev .it.bd{background:%(RDOWN)s;color:#1A0C0C;padding:.05cqw .55cqw;border-radius:.08cqw;font-weight:600}
.ev .it.bd .nt{color:#1A0C0C}.ev .it.bd .dot{display:none}
.ev .it.on{outline:.1cqw solid %(NOW)s;outline-offset:.1cqw}
.dot{display:inline-block;width:.5cqw;height:.5cqw;border-radius:50%%;background:var(--k);font-style:normal;margin-right:.4cqw;vertical-align:.08cqw}
.dot.down{--k:%(RDOWN)s}.dot.delay{--k:%(RDELAY)s}.dot.maint{--k:%(RMAINT)s}.dot.info,.dot.note{--k:%(DOTNOTE)s}
.none{font-size:.95cqw;color:%(DIM)s;padding:.4cqw 0}
.fo{margin-top:auto;display:flex;gap:1.5cqw;font-size:.82cqw;color:%(MUTED)s;align-items:center}
.fo .sw{display:inline-block;width:.8cqw;height:.8cqw;margin-right:.35cqw;vertical-align:-.1cqw}
.fo .dot{margin:0 .3cqw 0 0}.fo .r{margin-left:auto}
.hv.dense .ft .c{height:2.05cqw}.hv.dense .ft td{font-size:.88cqw}.hv.dense .ft td.l{padding:.1cqw .35cqw}
.hv.dense .top{height:12cqw}.hv.dense .hero .big{font-size:3.4cqw}.hv.dense .ft .op{font-size:.7cqw}
"""
CSS = {k: CSS_TEMPLATE % {**p, "F": FONT, "M": MONO} for k, p in PALETTE.items()}


def _n(v, d=0) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    return f"{v:,.{d}f}"


def _pct(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{v * 100:.0f}%"


def _tone(ach, p: dict | None = None) -> str:
    p = p or PALETTE["dark"]
    if ach is None or pd.isna(ach):
        return p["MUTED"]
    return p["OKT"] if ach >= 1 else (p["NOWT"] if ach >= .9 else p["MISST"])


# ------------------------------------------------------------------ hour status, shared by charts and boards
def hour_status(d: HourlyTv) -> list[str]:
    """Status of hours 1..12 of the shift on screen: ok (trips entered), rest (no fleet on site ran, but later hours
    have trips: the break), none (past hour with nothing entered yet), now (the running hour), future."""
    now = d.slot if d.live else None
    run = [any(((d.totals.get(g) or {}).get("slots") or [0.0] * 12)[k] > 0 for g in GROUPS) for k in range(12)]
    last = max((k + 1 for k in range(12) if run[k]), default=0)
    out = []
    for k in range(1, 13):
        if now and k > now:
            out.append("future")
        elif now and k == now:
            out.append("now")
        elif run[k - 1]:
            out.append("ok")
        else:
            out.append("rest" if k < last else "none")
    return out


def _projection(tot: dict, status: list[str]) -> tuple[float, float, float]:
    """(target so far, projected shift end, shift target). Hours still to come run at the average of the worked
    hours and carry the target of the last worked hour."""
    vals, tg = tot["slots"], tot["target_slots"]
    done = [k for k, s in enumerate(status) if s in ("ok", "rest", "none")]
    left = sum(1 for s in status if s in ("now", "future"))
    so_far = sum(tg[k] for k in done)
    worked = [vals[k] for k in done if vals[k] > 0]
    rate = sum(worked) / len(worked) if worked else 0.0
    ref = next((tg[k] for k in reversed(done) if tg[k]), 0.0)
    return so_far, tot["total"] + rate * left, so_far + ref * left


# ------------------------------------------------------------------ hourly bars (SVG image)
def _bars(tot: dict, status: list[str], shift: str, hour_target: float, p: dict) -> str:
    """Bars = volume per hour, teal when the hour met its target, orange below; dashed line = target per hour of the
    board's fleets. REST = the break, ? = nothing entered yet, the running hour is shaded."""
    w, h, x0, x1, top, base = 640, 330, 4, 636, 30, 286
    vals, tg = tot["slots"], tot["target_slots"]
    step = (x1 - x0) / 12
    vmax = max([*vals, hour_target, 1.0]) * 1.12
    y = lambda v: base - (base - top) * v / vmax  # noqa: E731
    out = []
    for k in range(1, 13):
        cx, bw, s = x0 + step * (k - 0.5), step * 0.78, status[k - 1]
        v, t = vals[k - 1], tg[k - 1]
        if s == "now":
            out.append(f'<rect x="{cx - bw / 2:.1f}" y="{top - 10}" width="{bw:.1f}" height="{base - top + 10}" '
                       f'fill="{p["NOW"]}" fill-opacity=".13"/>'
                       f'<rect x="{cx - bw / 2:.1f}" y="{base - 4}" width="{bw:.1f}" height="4" fill="{p["NOW"]}"/>')
        weight = ' font-weight="700"' if s == "now" else ""
        out.append(f'<text x="{cx:.1f}" y="{base + 34}" font-size="19" text-anchor="middle" '
                   f'fill="{p["NOWT"] if s == "now" else p["MUTED"]}"{weight}>{SLOTS[shift][k - 1][:2]}</text>')
        if s == "rest":
            out.append(f'<rect x="{cx - bw / 2:.1f}" y="{base - 6}" width="{bw:.1f}" height="6" fill="{p["LINE"]}"/>'
                       f'<text x="{cx:.1f}" y="{base - 14}" font-size="13" text-anchor="middle" letter-spacing="1" '
                       f'fill="{p["MUTED"]}">REST</text>')
        elif s == "none":
            dots = "".join(f'<rect x="{cx - bw / 2 + i * bw / 4 + 2:.1f}" y="{base - 5}" width="{bw / 4 - 4:.1f}" '
                           f'height="5" fill="{p["DIM"]}"/>' for i in range(4))
            out.append(f'{dots}<text x="{cx:.1f}" y="{base - 14}" font-size="17" text-anchor="middle" '
                       f'fill="{p["MUTED"]}">?</text>')
        elif s in ("ok", "now") and v:
            color = (p["OK"] if v >= t else p["MISS"]) if t else p["IDLE"]
            yy = y(v)
            out.append(f'<rect x="{cx - bw / 2:.1f}" y="{yy:.1f}" width="{bw:.1f}" height="{base - yy:.1f}" '
                       f'fill="{color}"/>'
                       f'<text x="{cx:.1f}" y="{yy - 8:.1f}" font-size="18" text-anchor="middle" '
                       f'fill="{p["TEXT"]}" fill-opacity=".85">{_n(v)}</text>')
        elif s == "ok":
            out.append(f'<rect x="{cx - bw / 2:.1f}" y="{base - 3}" width="{bw:.1f}" height="3" fill="{p["MISS"]}"/>'
                       f'<text x="{cx:.1f}" y="{base - 12}" font-size="18" text-anchor="middle" '
                       f'fill="{p["TEXT"]}" fill-opacity=".85">0</text>')
    out.append(f'<line x1="{x0}" x2="{x1}" y1="{base}" y2="{base}" stroke="{p["LINE"]}" stroke-width="2"/>')
    if hour_target:
        out.append(f'<line x1="{x0}" x2="{x1}" y1="{y(hour_target):.1f}" y2="{y(hour_target):.1f}" '
                   f'stroke="{p["TEXT"]}" stroke-width="3" stroke-dasharray="9 6"/>')
    return _svg(w, h, "".join(out))


def _hero(g: str, d: HourlyTv, status: list[str], p: dict) -> str:
    tot = d.totals.get(g) or {}
    if not tot.get("slots"):
        tot = {"slots": [0.0] * 12, "target_slots": [0.0] * 12, "running": [0] * 12, "total": 0.0, "haulers": 0,
               "trips": 0.0}
    df = d.fleets.get(g, pd.DataFrame())
    so_far, proj, shift_target = _projection(tot, status)
    pace = tot["total"] / so_far if so_far else None
    hour_target = float(df["target"].fillna(0).sum()) if len(df) else 0.0
    return (f'<div class="hero" style="--c:{p[g]}"><div>'
            f'<div class="name">{TITLE[g]} · shift</div>'
            f'<div class="big">{_n(tot["total"])}<small>{UNIT[g]}</small></div>'
            f'<div class="pace"><span class="p mono" style="color:{_tone(pace, p)}">{_pct(pace)}</span>'
            f'dari {_n(so_far)} s/d jam ini<br>'
            f'Proyeksi akhir <b>{_n(proj)}</b> / {_n(shift_target)}<br>'
            f'{len(df)} fleet · {tot.get("haulers", 0)} hauler · {_n(tot.get("trips"))} trip</div></div>'
            f'{_bars(tot, status, d.shift, hour_target, p)}</div>')


# ------------------------------------------------------------------ KPI matrix: day, month to date, month
def _kpi(d: HourlyTv, p: dict) -> str:
    mon = MONTH_ID[d.date.month - 1]
    head = (f"<tr><th></th><th>Hari · {d.date.day} {mon}</th>"
            f"<th>Kumulatif {'1–' if d.date.day > 1 else ''}{d.date.day}</th><th>Bulan</th></tr>")
    body = ""
    for key in ("OB", "Coal"):
        a, _t, ach = d.summary.get("Daily", {}).get(key, (None, None, None))
        ma, mt, mach = d.summary.get("MTD", {}).get(key, (None, None, None))
        left, _plan, done = d.summary.get("Outlook", {}).get(key, (None, None, None))
        day = (f'<div class="a">{_n(a)}</div><div class="s"><span style="color:{_tone(ach, p)}">{_pct(ach)}</span>'
               f' · outlook {_n(d.daily_outlook.get(key))}</div>')
        mtd = (f'<div class="a">{_n(ma)}</div><div class="s"><span style="color:{_tone(mach, p)}">{_pct(mach)}</span>'
               f' dari {_n(mt)}</div>')
        if left is None:
            month = '<div class="a">—</div><div class="s">no plan</div>'
        else:
            tone = p["OKT"] if done is not None and done >= 1 else _tone(d.month_pace.get(key), p)
            month = (f'<div class="a" style="color:{tone}">{_pct(done)}</div>'
                     f'<div class="s">{"sisa" if left > 0 else "ahead"} {_n(abs(left))}</div>')
        color = p["OB"] if key == "OB" else p["CG"]
        body += (f'<tr><td class="m" style="color:{color}">{key}</td><td>{day}</td><td>{mtd}</td>'
                 f'<td>{month}</td></tr>')
    sr_d = d.summary.get("Daily", {}).get("SR", (None,))[0]
    sr_m = d.summary.get("MTD", {}).get("SR", (None,))[0]
    dist = d.summary.get("MTD", {}).get("Distance", (None,))[0]
    body += (f'<tr><td class="m" style="color:{p["MUTED"]}">SR</td><td><div class="a">{_n(sr_d, 1)}</div></td>'
             f'<td><div class="a">{_n(sr_m, 1)}</div></td>'
             f'<td><div class="a">{_n(sr_m, 1)}</div><div class="s">jarak {_n(dist)} m</div></td></tr>')
    return f'<table class="kpi">{head}{body}</table>'


# ------------------------------------------------------------------ fleet boards
def _board(g: str, d: HourlyTv, status: list[str], p: dict) -> str:
    df = d.fleets.get(g, pd.DataFrame())
    tot = d.totals.get(g, {})
    labels = SLOTS[d.shift]
    cols = ('<col style="width:11.4%"><col style="width:15.2%"><col style="width:11.6%"><col style="width:3.8%">'
            + '<col style="width:4.1%">' * 12 + '<col style="width:5.4%"><col>')
    th = ("<tr><th class='l'>Loader · operator</th><th class='l'>Hauler</th>"
          "<th class='l'>Material · PIT → disposal</th><th>Target</th>"
          + "".join(f"<th class='{'now' if s == 'now' else ''}'>{lab.replace('-', '–')}</th>"
                    for lab, s in zip(labels, status, strict=True))
          + "<th>Total</th><th>Ach</th></tr>")
    rows = ""
    for r in df.itertuples(index=False):
        cells, hours = "", 0
        has_t = pd.notna(r.target) and bool(r.target)
        for k in range(1, 13):
            v, s = getattr(r, f"s{k}"), status[k - 1]
            bd = " bd" if any(remark_category(c) == "down" for c in (getattr(r, f"m{k}", "") or "").split()) else ""
            if s == "future":
                cells += "<td><div class='c fu'>·</div></td>"
            elif s == "rest":
                cells += f"<td><div class='c rs{bd}'>REST</div></td>"
            elif s == "none":
                cells += f"<td><div class='c no{bd}'>belum<br>input</div></td>"
            elif s == "now" and not v:
                cells += f"<td><div class='c now{bd}'>–</div></td>"
            else:
                hours += 1
                tone = (" hi" if v >= r.target else " lo") if has_t else ""
                cells += f"<td><div class='c{tone}{' now' if s == 'now' else ''}{bd}'>{_n(v)}</div></td>"
        ach = r.total / (r.target * hours) if has_t and hours else None
        route = " → ".join(x for x in (r.pit, r.disposal) if isinstance(x, str) and x)
        rows += (f"<tr class='rw'><td class='l'><div class='u'>{escape(str(r.loader))}"
                 f"<small>{escape(str(r.model or ''))}</small></div>"
                 f"<div class='op'>{escape(str(r.operator or '—'))}</div></td>"
                 f"<td class='l hl'><b>{r.haulers}</b> · {escape(r.hauler_ids or '')}</td>"
                 f"<td class='l ma'>{escape(str(r.material or ''))}<br>{escape(route)}</td>"
                 f"<td class='tg'>{_n(r.target)}{'*' if r.on_default else ''}</td>{cells}"
                 f"<td class='tot'>{_n(r.total)}</td>"
                 f"<td class='ach' style='color:{_tone(ach, p)}'>{_pct(ach) if ach is not None else ''}</td></tr>")
    if df.empty:
        rows = (f"<tr><td class='l' colspan='18'><div class='none'>No {TITLE[g].lower()} input for this shift yet."
                "</div></td></tr>")
    else:
        cells = ""
        for k, (v, n) in enumerate(zip(tot["slots"], tot["running"], strict=True), 1):
            s = status[k - 1]
            if s == "future":
                cells += "<td></td>"
            elif s in ("rest", "none") or (s == "now" and not v):
                cells += "<td style='text-align:center'>–</td>"
            else:
                cells += f"<td>{_n(v)}<small>{n}</small></td>"
        rows += (f"<tr class='tt'><td class='l' colspan='3'>Total {'BCM' if g == 'OB' else 'ton'} · running fleet"
                 f"</td><td class='tg'>{_n(float(df['target'].fillna(0).sum()))}</td>{cells}"
                 f"<td class='tot'>{_n(tot['total'])}</td><td></td></tr>")
    sub = (f"{'BCM' if g == 'OB' else 'ton'} per jam · {len(df)} fleet · {tot.get('haulers', 0)} hauler · "
           f"{_n(tot.get('trips'))} trip")
    return (f'<div class="brd" style="--c:{p[g]}"><div class="bt"><h3>{TITLE[g]}</h3><span>{sub}</span>'
            f'</div><table class="ft"><colgroup>{cols}</colgroup>{th}{rows}</table>{_events(d, g, p)}</div>')


def _event_item(d: HourlyTv, r) -> str:
    """One remark inline: dot, hour(s), description, truck, note. A breakdown stands out in red."""
    has = isinstance(r.code, str) and r.code
    sl = SLOTS[d.shift]   # '09-10' for one hour, '09–12' for 09-10 … 11-12
    hrs = sl[r.slot_from - 1] if r.slot_from == r.slot_to else f"{sl[r.slot_from - 1][:2]}–{sl[r.slot_to - 1][-2:]}"
    on = bool(d.live and d.slot and r.slot_from <= d.slot <= r.slot_to)
    cat = remark_category(r.code if has else None)
    desc = REMARKS.get(str(r.code), str(r.code)) if has else ""
    truck = r.hauler if isinstance(r.hauler, str) and r.hauler else ""
    note = r.remark if isinstance(r.remark, str) and r.remark else ""
    cls = "it" + (" bd" if cat == "down" else "") + (" on" if on else "")
    return (f"<span class='{cls}'><i class='dot {cat}'></i><span class='t'>{hrs}</span>"
            + (f"<b>{escape(desc)}</b>" if desc else "") + (f" · {escape(truck)}" if truck else "")
            + (f" <span class='nt'>{'— ' if desc or truck else ''}{escape(note)}</span>" if note else "") + "</span>")


def _events(d: HourlyTv, g: str, p: dict) -> str:
    """Remarks of one board, right under its table: one line per excavator, every remark in full and in hour
    order, separated by a bar (text wraps)."""
    ev = d.events
    df = d.fleets.get(g, pd.DataFrame())
    if ev is None or ev.empty or df.empty:
        return ""
    blocks = ""
    for ld in df["loader"].tolist():
        e = ev[ev["loader"] == ld].sort_values(["slot_from", "slot_to"])
        if e.empty:
            continue
        items = "<span class='sep'>|</span>".join(_event_item(d, r) for r in e.itertuples())
        blocks += (f"<div class='fl' style='--c:{p[g]}'><span class='u'>{escape(str(ld))}</span>"
                   f"<span>{items}</span></div>")
    return f'<div class="ev">{blocks}</div>' if blocks else ""


# The screen is sized on the server, as the equipment screen: the height of the content is estimated from what is on
# it (rows, wrapped hauler lists, remark lines) in cqw, and when it is taller than the 16:9 frame the whole content is
# scaled down evenly with CSS. A small script then checks the real height (fonts differ between screens) and
# scales down a little more if it is still too tall, so nothing is ever cut off.
FRAME = 56.25 - 2.2            # 16:9 height in cqw minus the vertical padding


def _lines(text: str, per_line: int) -> int:
    return max(1, -(-len(text or "") // per_line))


def content_height(d: HourlyTv, dense: bool, z: float = 1.0) -> float:
    """Estimated height of the screen content in cqw before scaling by `z` (the content is 1/z as wide then, so
    remarks and hauler lists wrap less)."""
    row_min, per = (2.2, .85) if dense else (2.9, 1.0)
    h = 2.5 + (11.7 if dense else 13.6) + 1.2 + .8 * 4            # header, top, legend, gaps
    for g in GROUPS:
        df = d.fleets.get(g, pd.DataFrame())
        h += 1.9 + 1.45 + (1.9 if len(df) else 1.6)               # title, column heads, total row
        for r in df.itertuples(index=False):
            ids = f"{r.haulers} · {r.hauler_ids or ''}"
            h += max(row_min, _lines(ids, int(34 / z)) * per + .5, 2 * per + .5)
        ev = d.events
        if ev is not None and len(ev) and len(df):
            for ld in df["loader"]:
                e = ev[ev["loader"] == ld]
                if len(e):
                    chars = sum(len(str(x or "")) + 30 for x in e["remark"])
                    h += _lines("x" * chars, int(165 / z)) * 1.52 + .8
    return h * 1.08          # margin: fonts and wrapping differ a little between screens


# A KPI figure wider than its cell (very large figures) gets a smaller font until it fits: a figure is never cut.
FIT_SCRIPT = ("<script>(function(){const hv=document.currentScript.parentElement;"
              "const cells=()=>{for(const[s,lo,f0]of[['.kpi .s',.55,.78],['.kpi .a',.9,1.45]])"
              "for(const e of hv.querySelectorAll(s)){let f=f0;e.style.fontSize='';"
              "while(f>lo&&e.scrollWidth>e.clientWidth+1){f=Math.round((f-.02)*100)/100;e.style.fontSize=f+'cqw'}}};"
              "const inn=hv.querySelector('.in'),F=parseFloat(inn.dataset.frame);let z=parseFloat(inn.dataset.z);"
              # last guard, as the old screen: if the real fonts still make it taller than the frame, scale down more
              "const over=()=>{const b=hv.getBoundingClientRect();"
              "return inn.getBoundingClientRect().bottom>b.bottom-parseFloat(getComputedStyle(hv).paddingBottom)+1};"
              "const fit=()=>{cells();while(over()&&z>0.5){z=Math.round((z-0.01)*1000)/1000;"
              "inn.style.transform='scale('+z+')';inn.style.width=(100/z)+'%';inn.style.minHeight=(F/z)+'cqw'}};"
              "(document.fonts?document.fonts.ready:Promise.resolve()).then(()=>requestAnimationFrame(fit))})()</script>")


def render(d: HourlyTv, kiosk: bool = False, now: dt.datetime | None = None, theme: str = "dark") -> str:
    """`theme` 'dark' (site TV) or 'light' (screenshots for chat groups, bright rooms)."""
    theme = theme if theme in PALETTE else "dark"
    p = PALETTE[theme]
    now = (now or dt.datetime.now(dt.UTC)).astimezone(WIB)
    mode = "kiosk" if kiosk else "preview"
    page_bg = (f".stApp,[data-testid='stAppViewContainer'],[data-testid='stMain']{{background:{p['BG']}!important}}"
               if kiosk else "")
    css = f"<style>{CSS[theme]}{KIOSK_CSS if kiosk else ''}{page_bg}</style>"
    hour = SLOTS[d.shift][d.slot - 1].replace("-", "–") if d.slot else ""
    upd = (f"Input <b>{d.updated_at.astimezone(WIB):%H:%M}</b>" + (f" · {escape(d.updated_by)}" if d.updated_by
                                                                     else "")
           if d.updated_at is not None else "no input yet")
    off = (f" · Kumulatif: official s/d {d.official_until.day} {MONTH_ID[d.official_until.month - 1]}, flash setelahnya"
           if d.official_until else "")
    head = (f'<div class="hh"><div class="l"><img alt="" src="{brand.data_uri("logo-64.png")}">'
            f'<span class="site">{escape(d.site)}</span>'
            f'<span class="what">Hourly production · <b>{d.date.day} {d.date:%b %Y}</b> · shift <b>{d.shift}</b>'
            f'</span>' + (f'<span class="hr">{hour}</span>' if d.live else "")
            + f'</div><div class="r"><span>Shift boss <b>{escape(d.coordinator or "—")}</b></span><span>{upd}</span>'
              f'<span class="app" title="{escape(brand.FULL_NAME)}">{brand.NAME}</span>'
              f'<span class="clk">{now:%H:%M}</span></div></div>')
    status = hour_status(d)
    top = f'<div class="top">{_hero("OB", d, status, p)}{_hero("CG", d, status, p)}{_kpi(d, p)}</div>'
    boards = _board("OB", d, status, p) + _board("CG", d, status, p)

    def sw(bg: str, edge: str) -> str:
        return f'<i class="sw" style="background:{bg};box-shadow:inset 0 0 0 .1cqw {edge}"></i>'

    foot = (f'<div class="fo"><span>{sw(p["OKBG"], p["OK"])}Capai target</span>'
            f'<span>{sw(p["MISSBG"], p["MISS"])}Di bawah target</span>'
            f'<span>{sw(p["SURFACE"], p["DIM"])}Istirahat / belum input</span>'
            f'<span>{sw("transparent", p["NOW"])}Jam berjalan</span>'
            f'<span>{sw("transparent", p["RDOWN"])}Jam terjadi breakdown</span>'
            f'<span><i class="dot delay"></i>Delay</span><span><i class="dot maint"></i>Maintenance</span>'
            f'<span><i class="dot note"></i>Catatan</span>'
            + ('<span>* target default lama</span>'
               if any(len(df) and df["on_default"].any() for df in d.fleets.values()) else '')
            + f'<span class="r">Garis putus-putus = target/jam · Ach = total ÷ (target/jam × jam terinput){off}'
              f'</span></div>')
    dense = content_height(d, False) > FRAME
    z = min(1.0, FRAME / content_height(d, dense))
    z = min(1.0, FRAME / content_height(d, dense, z))   # once more: wider content wraps less
    fit = (f"transform:scale({z:.4f});width:{100 / z:.3f}%;" if z < 1 else "") + f"min-height:{FRAME / z:.3f}cqw"
    return (f'{css}<div class="hv {mode}{" dense" if dense else ""} {theme}"><div class="in" data-z="{z:.4f}" data-frame="{FRAME}" style="{fit}">'
            f'{head}{top}{boards}{foot}</div>{FIT_SCRIPT}</div>')
