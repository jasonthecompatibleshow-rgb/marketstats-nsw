#!/usr/bin/env python3
"""MarketStats Suburb Investment Report generator (print HTML + inline SVG -> A4 PDF via headless Chromium).

Usage:
  python3 etl/generate_report.py 2127
  python3 etl/generate_report.py 2127 --white-label "Acme Mortgage Brokers" [--client "Sam Citizen"]
  python3 etl/generate_report.py 2127 --key U2 --html-only

Uses ONLY the built site data in web/data/ (DCJ Rent & Sales, ABS Census/ASGS, RBA F6, APRA, AIHW) and the
same gearing engine as the website (web/assets/common.js, ported 1:1 below). No numbers are invented: every
figure is read from web/data/*.json or calculated from those values with the documented assumptions.
"""
import argparse, datetime, html, json, math, os, pathlib, statistics, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / "bin" / "python"
try:
    import playwright  # noqa: F401
except ImportError:  # re-run inside the project venv (playwright + geopandas live there)
    if VENV_PY.exists() and pathlib.Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        os.execv(str(VENV_PY), [str(VENV_PY), __file__, *sys.argv[1:]])

DATA = ROOT / "web" / "data"
OUTDIR = ROOT / "reports"
J = lambda f: json.loads((DATA / f).read_text())

D_LONG = {"A": "All dwellings", "U": "Units / flats", "H": "Houses", "T": "Townhouses"}
D_ONE = {"A": "dwelling", "U": "unit", "H": "house", "T": "townhouse"}
B_LABEL = {"t": "All beds", "1": "1 bed", "2": "2 bed", "3": "3 bed", "4": "4+ bed"}
PRICE_FOR = {"A": "A", "U": "S", "T": "S", "H": "N"}
P_LABEL = {"A": "All dwellings", "S": "Strata", "N": "Non-strata"}
INDIGO, TEAL, SLATE = "#4f46e5", "#0d9488", "#64748b"
SERIES_COL = {"t": "#312e81", "1": "#0d9488", "2": "#4f46e5", "3": "#d97706", "4": "#db2777"}

# ---------------------------------------------------------------- formatting
def money(v, dp=0):
    if v is None: return "—"
    s = f"{abs(v):,.{dp}f}"
    return ("−$" if v < 0 else "$") + s
def smoney(v):
    if v is None: return "—"
    return ("+$" if v >= 0 else "−$") + f"{abs(round(v)):,.0f}"
def price_fmt(v):
    if v is None: return "—"
    return f"${v/1e6:.2f}m" if v >= 1e6 else f"${round(v/1000):,.0f}k"
def pct(v, dp=1):
    return "—" if v is None else f"{v:.{dp}f}%"
def spct(v, dp=1):
    if v is None: return "—"
    return ("+" if v > 0 else "−" if v < 0 else "") + f"{abs(v):.{dp}f}%"
def esc(s): return html.escape(str(s))
def ordinal_top(rank, n):  # rank 1 = best
    p = rank / n * 100
    return (f"Top {max(1, math.ceil(p))}%" if p <= 50 else f"Bottom {max(1, math.ceil(100 - p + 100 / n))}%")

# ---------------------------------------------------------------- gearing engine (port of web/assets/common.js)
def typical(cfg, r, d, b):
    price, rent = r.get("p_" + PRICE_FOR[d]), r.get("r_" + d + b)
    if not price or not rent: return None
    c = cfg["costs"][d]
    return dict(price=price, rent=rent, lvr=cfg["lvr_pct"], rate=cfg["rate"]["value"], term=cfg["term_years"],
                repay=cfg["repayment"], vacWeeks=cfg["vacancy_weeks"], mgmtPct=cfg["mgmt_pct"], maintPct=cfg["maintenance_pct"],
                strata=c["strata"], council=c["council"], insurance=c["insurance"], landTax=cfg["land_tax"]["default"],
                deprec=0, taxRate=37, medicare=cfg["medicare_pct"])

def evaluate(x, cfg):
    loan = x["price"] * x["lvr"] / 100
    i = x["rate"] / 100; im = i / 12; n = x["term"] * 12
    principal = 0.0
    if x["repay"] == "io":
        interest = loan * i; repayment = interest
    else:
        pmt = loan * im / (1 - (1 + im) ** -n) if im else loan / n
        bal = loan; interest = 0.0
        for _ in range(12):
            it = bal * im; interest += it; bal -= pmt - it
        repayment = pmt * 12; principal = repayment - interest
    gross = x["rent"] * 52
    received = x["rent"] * (52 - x["vacWeeks"])
    mgmt = received * x["mgmtPct"] / 100; maint = gross * x["maintPct"] / 100
    holding = x["strata"] + x["council"] + x["insurance"] + x["landTax"]
    expenses = mgmt + maint + holding
    taxable = received - expenses - interest - (x.get("deprec") or 0)
    cash = received - expenses - repayment
    band = cfg.get("neutral_band_weekly", 20)
    gearing = "positive" if taxable / 52 > band else "negative" if taxable / 52 < -band else "neutral"
    mr = (x["taxRate"] + (x["medicare"] if x["taxRate"] > 0 else 0)) / 100
    tax = -taxable * mr
    return dict(loan=loan, deposit=x["price"] - loan, interest=interest, principal=principal, repayment=repayment, gross=gross,
                received=received, vacancy=gross - received, mgmt=mgmt, maint=maint, holding=holding, expenses=expenses,
                taxable=taxable, cash=cash, weekly=cash / 52, taxableWeekly=taxable / 52, gearing=gearing, tax=tax,
                afterTax=cash + tax, afterTaxWeekly=(cash + tax) / 52,
                grossYield=gross / x["price"] * 100, netYield=(received - expenses) / x["price"] * 100)

def break_even(x, cfg):
    f = lambda r: evaluate({**x, "rate": r}, cfg)["taxable"]
    if f(0) <= 0: return 0.0
    lo, hi = 0.0, 30.0
    if f(hi) > 0: return None
    for _ in range(40):
        m = (lo + hi) / 2
        if f(m) > 0: lo = m
        else: hi = m
    return (lo + hi) / 2

def cash_break_even(x, cfg):  # rate at which pre-tax P&I cash flow is zero
    f = lambda r: evaluate({**x, "rate": r}, cfg)["cash"]
    if f(0.0001) <= 0: return 0.0
    lo, hi = 0.0001, 30.0
    for _ in range(40):
        m = (lo + hi) / 2
        if f(m) > 0: lo = m
        else: hi = m
    return (lo + hi) / 2

# ---------------------------------------------------------------- data helpers
def rent_ok(r, k): return r.get("r_" + k) is not None and not r.get("rl_" + k) and (r.get("rn_" + k) or 0) > 30
def price_ok(r, s): return r.get("p_" + s) is not None and not r.get("pl_" + s) and (r.get("pn_" + s) or 0) > 30

def region_of(lon, lat):
    """ABS ASGS 2021 SA2/SA3/SA4/GCC containing the postcode's representative point."""
    shp = ROOT / "data-raw" / "sa2" / "SA2_2021_AUST_GDA2020.shp"
    try:
        import geopandas as gpd
        from shapely.geometry import Point
        g = gpd.read_file(shp, bbox=(lon - .01, lat - .01, lon + .01, lat + .01))
        g = g[g.geometry.notna()]
        hit = g[g.contains(Point(lon, lat))]
        if len(hit):
            h = hit.iloc[0]
            return dict(sa2=h.SA2_NAME21, sa3=h.SA3_NAME21, sa4=h.SA4_NAME21, gcc=h.GCC_NAME21)
    except Exception as e:  # pragma: no cover
        print("region lookup skipped:", e, file=sys.stderr)
    return {}

def haversine(a, b):
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))

def series_stats(vals):
    pts = [(i, v) for i, v in enumerate(vals) if v is not None]
    if not pts: return None
    pk = max(pts, key=lambda p: p[1]); tr = min(pts, key=lambda p: p[1])
    return dict(peak=pk, trough=tr, first=pts[0], last=pts[-1])

def cagr(v0, v1, years):
    if not v0 or not v1 or years <= 0: return None
    return ((v1 / v0) ** (1 / years) - 1) * 100

# ---------------------------------------------------------------- SVG charts
def nice_ticks(lo, hi, n=5):
    if hi == lo: hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = min((s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw), default=10 * mag)
    a = math.floor(lo / step) * step; b = math.ceil(hi / step) * step
    t, out = a, []
    while t <= b + step * 1e-9:
        out.append(round(t, 10)); t += step
    return out

def line_chart(series, qlabels, w=720, h=250, yfmt=lambda v: f"{v:,.0f}", focus=None, y_pad=0.06, note=None):
    """series: list of dict(label, values, color, width, dots_only, dashed). focus: label of series to annotate."""
    L, R, T, B = 58, 16, 22, 30
    allv = [v for s in series for v in s["values"] if v is not None]
    lo, hi = min(allv), max(allv)
    pad = (hi - lo) * y_pad
    ticks = nice_ticks(lo - pad, hi + pad)
    y0, y1 = ticks[0], ticks[-1]
    n = len(qlabels)
    X = lambda i: L + (w - L - R) * i / (n - 1)
    Y = lambda v: T + (h - T - B) * (1 - (v - y0) / (y1 - y0))
    o = [f'<svg viewBox="0 0 {w} {h}" width="100%" class="chart" xmlns="http://www.w3.org/2000/svg" font-family="Inter, sans-serif">']
    for t in ticks:
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="#e5e7eb" stroke-width="1"/>')
        o.append(f'<text x="{L-8}" y="{Y(t)+3.5:.1f}" text-anchor="end" font-size="10" fill="#64748b">{esc(yfmt(t))}</text>')
    jun = [i for i, lab in enumerate(qlabels) if lab.startswith("Jun")]
    step = max(1, math.ceil(len(jun) / max(1, (w - L - R) // 50)))
    for j, i in enumerate(jun):
        lab = qlabels[i]
        if j % step == 0:
            o.append(f'<line x1="{X(i):.1f}" x2="{X(i):.1f}" y1="{h-B}" y2="{h-B+4}" stroke="#94a3b8"/>')
            o.append(f'<text x="{X(i):.1f}" y="{h-B+16}" text-anchor="middle" font-size="10" fill="#64748b">{lab[-4:]}</text>')
    o.append(f'<line x1="{L}" x2="{w-R}" y1="{h-B}" y2="{h-B}" stroke="#94a3b8"/>')
    for s in series:
        vals, col = s["values"], s["color"]
        if s.get("dots_only"):
            for i, v in enumerate(vals):
                if v is not None:
                    o.append(f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="3.4" fill="#fff" stroke="{col}" stroke-width="1.8"/>')
            continue
        segs, cur = [], []
        for i, v in enumerate(vals):
            if v is None:
                if cur: segs.append(cur); cur = []
            else: cur.append((X(i), Y(v)))
        if cur: segs.append(cur)
        dash = ' stroke-dasharray="4 3"' if s.get("dashed") else ""
        for sg in segs:
            if len(sg) == 1:
                o.append(f'<circle cx="{sg[0][0]:.1f}" cy="{sg[0][1]:.1f}" r="2" fill="{col}"/>')
            else:
                pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in sg)
                o.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="{s.get("width", 1.8)}" stroke-linejoin="round" stroke-linecap="round"{dash}/>')
    if focus:
        s = next((s for s in series if s["label"] == focus), None)
        st = s and series_stats(s["values"])
        if st:
            def mark(pt, txt, above, col):
                x, y = X(pt[0]), Y(pt[1])
                ty = y - 9 if above else y + 16
                anchor = "start" if x < L + 70 else "end" if x > w - R - 90 else "middle"
                o.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="{col}" stroke="#fff" stroke-width="1.5"/>')
                o.append(f'<text x="{x:.1f}" y="{ty:.1f}" text-anchor="{anchor}" font-size="10" font-weight="600" fill="{col}" paint-order="stroke" stroke="#fff" stroke-width="3">{esc(txt)}</text>')
            mark(st["peak"], f"Peak {yfmt(st['peak'][1])} · {qlabels[st['peak'][0]]}", True, "#0f766e")
            if st["trough"][0] != st["peak"][0]:
                mark(st["trough"], f"Low {yfmt(st['trough'][1])} · {qlabels[st['trough'][0]]}", False, "#b45309")
    if note:
        o.append(f'<text x="{L+6}" y="{T-8}" text-anchor="start" font-size="10.5" font-weight="700" fill="#312e81">{esc(note)}</text>')
    o.append("</svg>")
    return "".join(o)

def legend(series):
    out = []
    for s in series:
        st = f'background:{s["color"]}' + (";border-radius:50%;width:8px;height:8px" if s.get("dots_only") else "")
        out.append(f'<span><i style="{st}"></i>{esc(s["label"])}</span>')
    return '<div class="legend">' + "".join(out) + "</div>"

def hbar(rows, w=330, fmt=lambda v: f"{v:.2f}%", color=TEAL, hi_color=INDIGO, label_w=118):
    """rows: list of (label, value, highlight)."""
    rows = [r for r in rows if r[1] is not None]
    if not rows: return ""
    rh, L, R = 20, label_w, 58
    h = rh * len(rows) + 6
    vmax = max(abs(r[1]) for r in rows) or 1
    neg = any(r[1] < 0 for r in rows); allneg = all(r[1] <= 0 for r in rows)
    if allneg: zx, span = w - R + 52 - 52, (w - L - R)   # bars grow leftwards from the right edge
    elif neg: zx, span = L + (w - L - R) * 0.5, (w - L - R) * 0.5
    else: zx, span = L, (w - L - R)
    if allneg: zx = w - 8; span = w - L - 8 - 54
    o = [f'<svg viewBox="0 0 {w} {h}" width="100%" xmlns="http://www.w3.org/2000/svg" font-family="Inter, sans-serif">']
    for i, (lab, v, hl) in enumerate(rows):
        y = 3 + i * rh
        bw = span * abs(v) / vmax
        x = zx if v >= 0 else zx - bw
        col = hi_color if hl else color
        o.append(f'<text x="{L-6}" y="{y+13}" text-anchor="end" font-size="9.5" fill="#334155" font-weight="{700 if hl else 400}">{esc(lab)}</text>')
        o.append(f'<rect x="{x:.1f}" y="{y+3}" width="{max(bw,1):.1f}" height="{rh-7}" rx="3" fill="{col}" opacity="{1 if hl else .55}"/>')
        tx = (x + bw + 4) if v >= 0 else (x - 4)
        o.append(f'<text x="{tx:.1f}" y="{y+13}" text-anchor="{"start" if v >= 0 else "end"}" font-size="9.5" fill="#0f172a" font-weight="600">{esc(fmt(v))}</text>')
    if neg and not allneg: o.append(f'<line x1="{zx}" x2="{zx}" y1="0" y2="{h}" stroke="#94a3b8"/>')
    o.append("</svg>")
    return "".join(o)

def rate_chart(x, cfg, current, w=720, h=210):
    """Weekly pre-tax P&I cash flow against interest rate for 60/70/80/90% LVR, with break-even markers."""
    L, R, T, B = 58, 16, 14, 30
    rates = [r / 10 for r in range(30, 81)]
    lv_col = {60: "#0d9488", 70: "#4f46e5", 80: "#1e1b4b", 90: "#db2777"}
    data = {lv: [evaluate({**x, "rate": r, "lvr": lv, "repay": "pi"}, cfg)["weekly"] for r in rates] for lv in lv_col}
    allv = [v for vs in data.values() for v in vs] + [0]
    ticks = nice_ticks(min(allv), max(allv))
    y0, y1 = ticks[0], ticks[-1]
    X = lambda r: L + (w - L - R) * (r - 3) / 5
    Y = lambda v: T + (h - T - B) * (1 - (v - y0) / (y1 - y0))
    o = [f'<svg viewBox="0 0 {w} {h}" width="100%" class="chart" xmlns="http://www.w3.org/2000/svg" font-family="Inter, sans-serif">']
    for t in ticks:
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="{"#64748b" if t == 0 else "#e5e7eb"}" stroke-width="{1.3 if t == 0 else 1}"/>')
        o.append(f'<text x="{L-8}" y="{Y(t)+3.5:.1f}" text-anchor="end" font-size="10" fill="#64748b">{"$0" if t == 0 else esc(smoney(t))}</text>')
    for r in range(3, 9):
        o.append(f'<text x="{X(r):.1f}" y="{h-B+16}" text-anchor="middle" font-size="10" fill="#64748b">{r}.0%</text>')
    o.append(f'<line x1="{X(current):.1f}" x2="{X(current):.1f}" y1="{T}" y2="{h-B}" stroke="#4f46e5" stroke-dasharray="3 3"/>')
    o.append(f'<text x="{X(current)+4:.1f}" y="{T+10}" font-size="9.5" font-weight="700" fill="#4f46e5">RBA {current:.2f}%</text>')
    for lv, vs in data.items():
        pts = " ".join(f"{X(r):.1f},{Y(v):.1f}" for r, v in zip(rates, vs))
        o.append(f'<polyline points="{pts}" fill="none" stroke="{lv_col[lv]}" stroke-width="{2.6 if lv == cfg["lvr_pct"] else 1.6}"/>')
        be = cash_break_even({**x, "lvr": lv}, cfg)
        if be and 3 <= be <= 8:
            o.append(f'<circle cx="{X(be):.1f}" cy="{Y(0):.1f}" r="3.6" fill="#fff" stroke="{lv_col[lv]}" stroke-width="2"/>')
    o.append("</svg>")
    return "".join(o)

LOGO = ('<svg class="logo" viewBox="0 0 32 32" aria-hidden="true" xmlns="http://www.w3.org/2000/svg"><defs><linearGradient id="msg{id}" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#4f46e5"/><stop offset="1" stop-color="#0d9488"/></linearGradient></defs><rect width="32" height="32" rx="9" fill="url(#msg{id})"/>'
        '<rect x="7" y="17" width="4" height="8" rx="1.5" fill="#fff" opacity=".7"/><rect x="14" y="13" width="4" height="12" rx="1.5" fill="#fff" opacity=".85"/>'
        '<rect x="21" y="8" width="4" height="17" rx="1.5" fill="#fff"/><path d="M6.5 13.5 13 9.5l4.5 2.5 8-6" fill="none" stroke="#fff" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round" opacity=".9"/></svg>')

CSS = """
@font-face{font-family:Inter;src:url('__FONT__') format('woff2');font-weight:100 900;font-display:block}
@page{size:A4;margin:17mm 13mm 15mm 13mm}
*{box-sizing:border-box}
html{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font-family:Inter,system-ui,sans-serif;color:#0f172a;font-size:9.4pt;line-height:1.42;margin:0;font-feature-settings:'tnum' 1,'cv11' 1}
h1,h2,h3{margin:0;letter-spacing:-.01em}
h2{font-size:15pt;color:#1e1b4b;font-weight:750;margin:0 0 2px}
h3{font-size:10.5pt;color:#1e1b4b;font-weight:700;margin:12px 0 5px}
.sec{break-before:page}
.kicker{font-size:7.6pt;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#0d9488;margin-bottom:2px}
.lede{color:#475569;margin:2px 0 10px;font-size:9.2pt}
.muted{color:#64748b} .small{font-size:7.8pt} .tiny{font-size:7pt}
.hero{background:linear-gradient(120deg,#1e1b4b 0%,#3730a3 45%,#0f766e 100%);color:#fff;border-radius:14px;padding:16px 20px 15px;position:relative;overflow:hidden}
.hero:after{content:'';position:absolute;right:-60px;top:-70px;width:260px;height:260px;border-radius:50%;background:rgba(255,255,255,.06)}
.hero .brandrow{display:flex;align-items:center;gap:8px;font-weight:700;font-size:10pt;opacity:.95}
.hero .brandrow .logo{width:22px;height:22px}
.hero .brandrow .wl{margin-left:auto;font-weight:600;font-size:8.2pt;background:rgba(255,255,255,.14);padding:3px 9px;border-radius:99px}
.hero h1{font-size:23pt;font-weight:800;margin:10px 0 2px;letter-spacing:-.02em}
.hero .sub{font-size:10.5pt;opacity:.92}
.hero .meta{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:9px;font-size:8pt;opacity:.88}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:7px;margin:11px 0 9px}
.kpi{border:1px solid #e2e8f0;border-radius:10px;padding:8px 9px 7px;background:#fff;break-inside:avoid}
.kpi .l{font-size:7pt;color:#64748b;text-transform:uppercase;letter-spacing:.06em;font-weight:650}
.kpi .v{font-size:14.5pt;font-weight:780;color:#1e1b4b;margin:2px 0 1px;letter-spacing:-.02em;white-space:nowrap}
.kpi .v small{font-size:9pt;font-weight:600}
.kpi .s{font-size:7.2pt;color:#64748b;line-height:1.3}
.kpi.neg .v{color:#b91c1c} .kpi.pos .v{color:#15803d} .kpi.hl{background:#eef2ff;border-color:#c7d2fe}
.badges{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 10px}
.badge{display:inline-flex;align-items:center;gap:5px;font-size:7.8pt;font-weight:650;padding:4px 9px;border-radius:99px;background:#f1f5f9;color:#334155;border:1px solid #e2e8f0}
.badge.ind{background:#eef2ff;color:#3730a3;border-color:#c7d2fe} .badge.teal{background:#f0fdfa;color:#0f766e;border-color:#99f6e4}
.badge.high{background:#f0fdf4;color:#166534;border-color:#bbf7d0} .badge.mod{background:#fffbeb;color:#92400e;border-color:#fde68a} .badge.low{background:#fef2f2;color:#991b1b;border-color:#fecaca}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.card{border:1px solid #e2e8f0;border-radius:12px;padding:11px 13px;background:#fff;break-inside:avoid}
.card.tint{background:#f8fafc} .card.ind{background:#eef2ff;border-color:#c7d2fe}
.take{border-left:4px solid #4f46e5;background:linear-gradient(90deg,#eef2ff,#f8fafc);border-radius:0 12px 12px 0;padding:10px 14px;break-inside:avoid}
.take h3{margin:0 0 5px}
.take ul{margin:0;padding-left:16px} .take li{margin:3px 0}
table{width:100%;border-collapse:collapse;font-size:8.1pt}
thead{display:table-header-group} tr{break-inside:avoid}
th{text-align:right;font-weight:650;color:#475569;font-size:7.1pt;text-transform:uppercase;letter-spacing:.04em;padding:5px 6px;border-bottom:1.5px solid #cbd5e1;background:#f8fafc;vertical-align:bottom}
td{text-align:right;padding:4px 6px;border-bottom:1px solid #eef2f7;white-space:nowrap}
th:first-child,td:first-child{text-align:left}
tr.grp td{background:#f1f5f9;font-weight:700;color:#1e1b4b;text-align:left;font-size:8pt;padding:5px 6px}
tr.tot td{font-weight:700} tr.hl td{background:#eef2ff} tr.sup td{color:#94a3b8}
td.pos{color:#15803d} td.neg{color:#b91c1c}
.flag{color:#d97706;font-weight:700}
.chartcard{border:1px solid #e2e8f0;border-radius:12px;padding:9px 11px 7px;break-inside:avoid;margin-bottom:9px}
.chartcard .ct{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.chartcard .ct b{font-size:9.6pt;color:#1e1b4b}
.legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:7.6pt;color:#475569;margin:2px 0 0}
.legend i{display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:4px;vertical-align:middle}
.chart{display:block}
.stat-row{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;margin:4px 0 2px}
.stat{background:#f8fafc;border-radius:8px;padding:6px 8px} .stat .l{font-size:7pt;color:#64748b;text-transform:uppercase;letter-spacing:.05em;font-weight:650} .stat .v{font-size:11pt;font-weight:750;color:#1e1b4b}
.ledger td{padding:3.1px 6px} .ledger td.lbl{color:#334155} .ledger tr.sub td{font-weight:700;border-top:1.2px solid #cbd5e1}
.ledger tr.big td{font-weight:800;font-size:8.8pt;background:#eef2ff}
.matrix td,.matrix th{text-align:center;padding:3px 4px} .matrix th{padding:4px} .matrix td:first-child,.matrix th:first-child{text-align:left}
.matrix td.c{font-weight:650;border:2px solid #fff;border-radius:6px}
.g3{background:#bbf7d0;color:#14532d} .g2{background:#dcfce7;color:#166534} .a1{background:#fef3c7;color:#92400e} .a2{background:#fed7aa;color:#9a3412} .r1{background:#fecaca;color:#991b1b} .r2{background:#fca5a5;color:#7f1d1d}
.matrix td.flip{outline:2px solid #15803d;outline-offset:-3px}
.matrix tr.cur td{font-weight:800} .matrix tr.cur td:first-child{color:#4f46e5}
.keyrow{display:flex;flex-wrap:wrap;gap:5px 12px;font-size:7.4pt;color:#475569;margin-top:6px;align-items:center}
.keyrow i{display:inline-block;width:14px;height:10px;border-radius:3px;vertical-align:middle;margin-right:4px}
.note{font-size:7.6pt;color:#64748b;margin-top:5px;line-height:1.38}
.callout{background:#f0fdfa;border:1px solid #99f6e4;border-radius:10px;padding:8px 11px;font-size:8.3pt;color:#134e4a;break-inside:avoid}
.callout.amber{background:#fffbeb;border-color:#fde68a;color:#78350f}
.src td{white-space:normal;text-align:left;vertical-align:top;font-size:7.1pt;padding:3px 6px} .src th{text-align:left}
.legal{font-size:7.25pt;color:#475569;line-height:1.4} .legal p{margin:0 0 4px}
.avoid{break-inside:avoid}
table.dense td{padding:2.4px 6px;font-size:7.8pt} table.dense tr.grp td{padding:3px 6px}
.wlbox{border:1.5px dashed #a5b4fc;border-radius:12px;padding:10px 13px;background:#fafaff;break-inside:avoid;font-size:8.4pt}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:7px}
"""

# ---------------------------------------------------------------- report model
class Report:
    def __init__(self, poa, key=None, white_label=None, client=None):
        self.S, self.META, self.CFG, self.AI = J("stats.json"), J("meta.json"), J("config.json"), J("aihw.json")
        if poa not in self.S: sys.exit(f"Postcode {poa} not in MarketStats data")
        self.poa, self.r = poa, self.S[poa]
        tsf = DATA / "ts" / f"{poa}.json"
        self.ts = json.loads(tsf.read_text()) if tsf.exists() else {"r": {}, "rn": {}, "p": {}, "pn": {}, "y": {}}
        self.QS, self.QL = self.META["quarters"], self.META["qlabels"]
        self.iR, self.iS = self.QS.index(self.META["rent_q"]), self.QS.index(self.META["sales_q"])
        self.white_label, self.client = white_label, client
        self.key = key or self.pick_key()
        if not typical(self.CFG, self.r, self.key[0], self.key[1]): sys.exit(f"No rent + price pair for segment {self.key}")
        self.d, self.b = self.key[0], self.key[1]
        self.ps = PRICE_FOR[self.d]
        self.region = region_of(*self.r["c"])
        self.rate = self.CFG["rate"]["value"]
        self.seg = f"{B_LABEL[self.b].lower()} {D_ONE[self.d]}" if self.b != "t" else D_LONG[self.d].lower()
        self.seg_short = f"{D_LONG[self.d].split(' ')[0]} {B_LABEL[self.b].lower()}"

    def pick_key(self):
        best = None
        for d in "UHT":
            for b in "1234":
                k = d + b
                if self.r.get("r_" + k) and self.r.get("p_" + PRICE_FOR[d]) and not self.r.get("rl_" + k):
                    n = self.r.get("rn_" + k) or 0
                    if not best or n > best[0]: best = (n, k)
        if best: return best[1]
        for k in ("Ut", "Ht", "At"):
            if self.r.get("r_" + k) and self.r.get("p_" + PRICE_FOR[k[0]]): return k
        sys.exit("No rent + price pair available for this postcode")

    def ev(self, d, b, **over):
        x = typical(self.CFG, self.r, d, b)
        if not x: return None, None
        x.update(over)
        return x, evaluate(x, self.CFG)

    def nsw_rank(self, field_fn, ok_fn, higher_better=True):
        vals = []
        for p, r in self.S.items():
            if ok_fn(r):
                v = field_fn(r)
                if v is not None: vals.append((v, p))
        vals.sort(key=lambda t: -t[0] if higher_better else t[0])
        rank = next((i + 1 for i, (_, p) in enumerate(vals) if p == self.poa), None)
        med = statistics.median(v for v, _ in vals) if vals else None
        return rank, len(vals), med

    def reliability(self):
        n = self.r.get("rn_" + self.key) or 0; sn = self.r.get("pn_" + self.ps) or 0
        low = self.r.get("rl_" + self.key) or self.r.get("pl_" + self.ps)
        if low or n <= 30 or sn <= 30: lvl, cls = "Low", "low"
        elif n >= 100 and sn >= 50: lvl, cls = "High", "high"
        else: lvl, cls = "Moderate", "mod"
        return lvl, cls, n, sn

    def ts_r(self, k): return self.ts["r"].get(k)
    def ts_p(self, s): return self.ts["p"].get(s)

    def change(self, vals, i_last, q_back):
        if not vals or i_last - q_back < 0: return None
        a, b = vals[i_last - q_back], vals[i_last]
        return (b / a - 1) * 100 if a and b else None

    # ---------------------------------------------------------- page 1: executive investor snapshot
    def snapshot(self):
        r, k, d, b, ps, seg = self.r, self.key, self.d, self.b, self.ps, self.seg
        x, o = self.ev(d, b); _, oio = self.ev(d, b, repay="io")
        be = break_even(x, self.CFG); cbe = cash_break_even(x, self.CFG)
        rent, price, n, sn = r["r_" + k], r["p_" + ps], r.get("rn_" + k), r.get("pn_" + ps)
        lvl, cls, _, _ = self.reliability()
        okk = lambda rr: rent_ok(rr, k) and price_ok(rr, ps)
        y_rank = self.nsw_rank(lambda rr: rr.get("y_" + k), okk)
        g5_rank = self.nsw_rank(lambda rr: rr.get("r5_" + k), lambda rr: rent_ok(rr, k) and rr.get("r5_" + k) is not None)
        def cashf(rr):
            xx = typical(self.CFG, rr, d, b); return evaluate(xx, self.CFG)["weekly"] if xx else None
        c_rank = self.nsw_rank(cashf, okk)
        aff_rank = self.nsw_rank(lambda rr: rr.get("p_" + ps), lambda rr: price_ok(rr, ps), higher_better=False)
        names = r.get("names", [])
        reg = self.region
        region_txt = " · ".join(t for t in [reg.get("sa3") and f"{reg['sa3']} (SA3)", reg.get("sa4") and f"{reg['sa4']} (SA4)", reg.get("gcc")] if t)
        if self.white_label:
            brand = f'{LOGO.format(id="h")}<span>{esc(self.white_label)}</span><span style="opacity:.65;font-weight:500">· Suburb Investment Report</span><span class="wl">Data &amp; analysis: MarketStats</span>'
        else:
            brand = f'{LOGO.format(id="h")}<span>MarketStats</span><span style="opacity:.65;font-weight:500">· Suburb Investment Report</span><span class="wl">NSW · open-data edition</span>'
        rate_date = datetime.date.fromisoformat(self.CFG["rate"]["date"]).strftime("%b %Y")
        hero = f"""<div class="hero"><div class="brandrow">{brand}</div>
<h1>{esc(self.poa)} · {esc(', '.join(names[:3]) or 'NSW postcode')}</h1>
<div class="sub">{esc(region_txt) or 'New South Wales'}{(' · ' + f"{r['area']:.1f} km²") if r.get('area') else ''} · focus segment: {esc(seg)}s</div>
<div class="meta"><span>Rents: {esc(self.META['rent_period'])} (new bonds)</span><span>Sales: {esc(self.META['sales_period'])}</span><span>Rate: RBA F6 {self.rate:.2f}% ({rate_date})</span><span>Generated {datetime.date.today().strftime('%d %b %Y')}</span>{f'<span>Prepared for {esc(self.client)}</span>' if self.client else ''}</div></div>"""
        gv = o["gearing"]
        kp = [
            ("Median rent", f"${rent:,.0f}<small>/wk</small>", f"{seg} · {n:,.0f} new bonds" if n else seg, "hl"),
            ("Median price", price_fmt(price), f"{P_LABEL[ps].lower()} · {sn:,.0f} sales" if sn else P_LABEL[ps], ""),
            ("Gross yield", pct(o["grossYield"], 2), f"net {pct(o['netYield'], 2)} after holding costs", ""),
            ("Cash flow", smoney(o["weekly"]) + "<small>/wk</small>", f"pre-tax P&I · IO {smoney(oio['weekly'])}/wk", "neg" if o["weekly"] < 0 else "pos"),
            ("Gearing", {"positive": "Positive", "negative": "Negative", "neutral": "Neutral"}[gv], f"tax result {smoney(o['taxableWeekly'])}/wk", "neg" if gv == "negative" else "pos" if gv == "positive" else ""),
            ("Break-even rate", pct(be, 2) if be is not None else "—", f"vs {self.rate:.1f}% today at {self.CFG['lvr_pct']}% LVR", "hl"),
        ]
        kpis = '<div class="kpis">' + "".join(f'<div class="kpi {c}"><div class="l">{l}</div><div class="v">{v}</div><div class="s">{esc(s)}</div></div>' for l, v, s, c in kp) + "</div>"
        bd = [f'<span class="badge {cls}">● Data reliability: {lvl} ({n or 0:,.0f} bonds · {sn or 0:,.0f} sales)</span>']
        def rb(rk, label, css):
            rank, N, _ = rk
            if rank and N >= 10: bd.append(f'<span class="badge {css}">{ordinal_top(rank, N)} of {N} NSW postcodes · {label}</span>')
        rb(y_rank, f"{seg} gross yield", "ind"); rb(g5_rank, f"5-yr {seg} rent growth", "teal")
        rb(c_rank, f"{seg} cash flow", "ind"); rb(aff_rank, f"lowest {P_LABEL[ps].lower()} price", "teal")
        badges = '<div class="badges">' + "".join(bd) + "</div>"
        # ---- takeaway: rules over real numbers only
        tk = []
        tot_n = r.get("rn_At")
        deepest = b != "t" and n and all((r.get("rn_" + dd + bb) or 0) <= n for dd in "UHT" for bb in "1234")
        share = f" ({n / tot_n * 100:.0f}% of all {tot_n:,.0f} new bonds in the postcode)" if n and tot_n else ""
        lead = f"<b>{seg.capitalize()}s are the deepest rental segment</b>{share}" if deepest else f"<b>{seg.capitalize()}s</b>{share}"
        tk.append(f"{lead}: median <b>${rent:,.0f}/wk</b>, {spct(r.get('rg_' + k))} on a year ago and {spct(r.get('r5_' + k))} over five years.")
        rank, N, med = y_rank
        if rank:
            tk.append(f"Gross yield of <b>{o['grossYield']:.2f}%</b> ranks <b>#{rank} of {N}</b> NSW postcodes with reliable {seg} samples (NSW median {med:.2f}%).")
        if o["weekly"] < 0:
            tk.append(f"At {self.CFG['lvr_pct']}% LVR and {self.rate:.1f}% (P&amp;I, 30 yrs), a typical {seg} costs about <b>{money(-o['weekly'])}/wk to hold before tax</b> "
                      f"({money(-oio['weekly'])}/wk interest-only); after tax at 37% + Medicare the estimate is <b>{smoney(o['afterTaxWeekly'])}/wk</b>.")
        else:
            tk.append(f"At {self.CFG['lvr_pct']}% LVR and {self.rate:.1f}%, a typical {seg} returns about <b>{smoney(o['weekly'])}/wk before tax</b> (P&amp;I).")
        if be is not None:
            gap = self.rate - be
            tk.append(f"It would be neutrally geared at an interest rate of about <b>{be:.2f}%</b> ({abs(gap):.2f} pts {'below' if gap > 0 else 'above'} today's rate); "
                      f"pre-tax P&amp;I cash flow only breaks even at about {cbe:.2f}% because principal repayments are not deductible.")
        if be is not None and be < self.rate:
            flips = [lv for lv in (70, 60) if (break_even({**x, "lvr": lv}, self.CFG) or 0) > self.rate]
            if flips:
                lv = flips[0]
                tk.append(f"With a larger deposit it flips: at <b>{lv}% LVR</b> the break-even rate is {break_even({**x, 'lvr': lv}, self.CFG):.2f}%, so it is <b>positively geared at today's rate</b> (see the stress test).")
        pv, rv = self.ts_p(ps), self.ts_r(k)
        p5 = cagr(pv[self.iS - 20] if pv else None, pv[self.iS] if pv else None, 5)
        r5c = cagr(rv[self.iR - 20] if rv else None, rv[self.iR] if rv else None, 5)
        if p5 is not None and r5c is not None:
            tk.append(f"Rents have compounded at <b>{r5c:.1f}% a year</b> over five years against <b>{p5:.1f}% a year</b> for {P_LABEL[ps].lower()} prices, "
                      + ("so yields have widened: the case here is income-led rather than capital-growth-led." if r5c > p5 else "so yields have compressed as prices outpaced rents."))
        tk.append(f"Caveat: DCJ sales are not split by bedrooms, so every {D_ONE[d]} size is priced at the {P_LABEL[ps].lower()} median; treat bedroom yields as indicative.")
        self.facts = dict(o=o, oio=oio, be=be, cbe=cbe, x=x)
        take = '<div class="take"><h3>Investor takeaway</h3><ul>' + "".join(f"<li>{t}</li>" for t in tk) + "</ul></div>"
        rows = []
        for dd in "UHTA":
            for bb in "t1234":
                kk = dd + bb
                xx = typical(self.CFG, r, dd, bb)
                if not xx or (r.get("rn_" + kk) or 0) <= 30 or r.get("rl_" + kk): continue
                rows.append((f"{D_LONG[dd].split(' ')[0]} {B_LABEL[bb].lower()}", evaluate(xx, self.CFG)["weekly"], kk == k))
        bars = hbar(rows[:8], w=340, fmt=lambda v: smoney(v) + "/wk", color="#f87171", hi_color="#b91c1c") if rows else ""
        series = [{"label": self.seg_short, "values": rv or [], "color": INDIGO, "width": 2.2}]
        spark = line_chart(series, self.QL, w=360, h=165, yfmt=lambda v: f"${v:,.0f}", focus=self.seg_short) if rv else ""
        first = self.QL[next(i for i, v in enumerate(rv) if v is not None)] if rv else ""
        mini = f"""<div class="cols" style="margin-top:10px">
<div class="card"><div class="kicker" style="color:#b91c1c">Weekly pre-tax cash flow by segment</div><div class="small muted" style="margin-bottom:3px">{self.CFG['lvr_pct']}% LVR · {self.rate:.1f}% P&amp;I · segments with more than 30 bonds</div>{bars}</div>
<div class="card"><div class="kicker">{esc(self.seg_short)} rent since 2017</div><div class="small muted" style="margin-bottom:2px">Median weekly rent, new bonds, {esc(first)} – {esc(self.QL[self.iR])}</div>{spark}</div></div>"""
        return hero + kpis + badges + take + mini

    # ---------------------------------------------------------- section 2: bedroom-matched matrix
    def matrix(self):
        r = self.r
        head = ("<table><thead><tr><th>Segment</th><th>Median rent /wk</th><th>New bonds</th><th>12-mth change</th><th>5-yr change</th>"
                "<th>Price basis</th><th>Median price</th><th>Gross yield</th><th>Cash flow /wk</th><th>Break-even rate</th></tr></thead><tbody>")
        cls_of = lambda v: "pos" if (v or 0) > 0 else "neg" if (v or 0) < 0 else ""
        body = []
        for d in "UHTA":
            have = [b for b in "t1234" if r.get("r_" + d + b) is not None]
            body.append(f'<tr class="grp"><td colspan="10">{D_LONG[d]}</td></tr>')
            if not have:
                body.append('<tr class="sup"><td colspan="10" style="text-align:left">— No published median: 10 or fewer new bonds in every bedroom category this quarter (suppressed by DCJ).</td></tr>')
                continue
            for b in "t1234":
                k = d + b; ps = PRICE_FOR[d]
                rent = r.get("r_" + k)
                lab = "All bedrooms" if b == "t" else B_LABEL[b]
                if rent is None:
                    body.append(f'<tr class="sup"><td>{lab}</td><td>—</td><td>≤10</td><td>—</td><td>—</td><td>{P_LABEL[ps]}</td><td>—</td><td>—</td><td>—</td><td>—</td></tr>')
                    continue
                fl = '<span class="flag">*</span>' if r.get("rl_" + k) else ""
                n = r.get("rn_" + k); price = r.get("p_" + ps)
                pfl = '<span class="flag">*</span>' if r.get("pl_" + ps) else ""
                x = typical(self.CFG, r, d, b)
                o = evaluate(x, self.CFG) if x else None
                be = break_even(x, self.CFG) if x else None
                y = r.get("y_" + k); yfl = '<span class="flag">*</span>' if r.get("yl_" + k) else ""
                cls = "hl" if k == self.key else ("tot" if b == "t" else "")
                g1, g5 = r.get("rg_" + k), r.get("r5_" + k)
                body.append(f'<tr class="{cls}"><td>{lab}{" ◆" if k == self.key else ""}</td><td>${rent:,.0f}{fl}</td><td>{f"{n:,.0f}" if n else "11–30"}</td>'
                            f'<td class="{cls_of(g1)}">{spct(g1)}</td><td class="{cls_of(g5)}">{spct(g5)}</td>'
                            f'<td>{P_LABEL[ps]}</td><td>{price_fmt(price)}{pfl if price else ""}</td><td>{pct(y, 2)}{yfl if y else ""}</td>'
                            f'<td class="{"neg" if o and o["weekly"] < 0 else "pos" if o else ""}">{smoney(o["weekly"]) if o else "—"}</td><td>{pct(be, 2) if be is not None else "—"}</td></tr>')
        tbl = head + "".join(body) + "</tbody></table>"
        if len(body) > 20: tbl = tbl.replace("<table>", '<table class="dense">', 1)
        tot = r.get("rn_At") or 0
        mix = [(B_LABEL[b], r.get("rn_A" + b) / tot * 100, False) for b in "1234" if r.get("rn_A" + b) and tot]
        mix_svg = hbar(mix, w=330, fmt=lambda v: f"{v:.0f}%", color=TEAL, label_w=70) if mix else '<p class="small muted">Bedroom split suppressed.</p>'
        ladder = [(f"{D_LONG[d].split(' ')[0]} {B_LABEL[b].lower()}" + ("*" if r.get("rl_" + d + b) else ""), r.get("r_" + d + b), d + b == self.key)
                  for d in "UHT" for b in "1234" if r.get("r_" + d + b)]
        lad_svg = hbar(ladder, w=330, fmt=lambda v: f"${v:,.0f}", color="#818cf8", hi_color=INDIGO, label_w=90)
        held = r.get("held")
        turn = f"{tot / held * 100:.1f}%" if held and tot else "—"
        side = f"""<div class="cols" style="margin-top:11px">
<div class="card"><div class="kicker">Rent ladder by bedroom</div><div class="small muted" style="margin-bottom:3px">Median weekly rent, {esc(self.META['rent_period'])}; * = 11–30 bonds</div>{lad_svg}</div>
<div class="card"><div class="kicker">Rental market depth</div><div class="stat-row" style="grid-template-columns:repeat(3,1fr)">
<div class="stat"><div class="l">Bonds held</div><div class="v">{f"{held:,.0f}" if held else "—"}</div></div>
<div class="stat"><div class="l">New bonds (qtr)</div><div class="v">{f"{tot:,.0f}" if tot else "—"}</div></div>
<div class="stat"><div class="l">Re-let share</div><div class="v">{turn}</div></div></div>
<div class="small muted" style="margin:6px 0 2px">Share of new bonds by bedrooms (all dwellings)</div>{mix_svg}</div></div>"""
        cav = """<div class="callout amber" style="margin-top:10px"><b>Strata vs non-strata caveat.</b> NSW DCJ publishes rents by dwelling type × bedrooms, but sales only as
All / Strata / Non-strata. MarketStats pairs unit and townhouse rents with the <b>strata</b> median and house rents with the <b>non-strata</b> median, for every bedroom count,
so a 3-bed unit is priced the same as a 1-bed unit: larger-stock yields are overstated and studio yields understated. "Re-let share" = new bonds lodged this quarter ÷ bonds held.</div>"""
        return f"""<section class="sec"><div class="kicker">Section 2</div><h2>Rental market &amp; bedroom-matched yield matrix</h2>
<p class="lede">Every DCJ rent cell for {esc(self.poa)}, with its sample size, growth, matched price basis, gross yield, typical-investor cash flow and break-even interest rate. ◆ = report focus segment.</p>
{tbl}<div class="note"><span class="flag">*</span> DCJ flags 11–30 bonds or sales (small sample, interpret with care). — / ≤10 = suppressed by DCJ. Cash flow (pre-tax, P&amp;I) and break-even: {self.CFG['lvr_pct']}% LVR, {self.rate:.1f}% over 30 yrs, costs as in Section 4. 12-month change is DCJ's annual change in the median; 5-yr change compares with {esc(self.QL[self.iR - 20])}.</div>
{cav}{side}</section>"""

    # ---------------------------------------------------------- section 3: trends
    def trends(self):
        d, b, k, ps = self.d, self.b, self.key, self.ps
        def bed_series(src):
            out = []
            for bb in "t1234":
                v = src.get(d + bb)
                if v and sum(x is not None for x in v) >= 18:
                    out.append({"label": f"{D_LONG[d].split(' ')[0]} {B_LABEL[bb].lower()}", "values": v, "color": SERIES_COL[bb],
                                "width": 2.6 if bb == b else 1.4, "dashed": bb == "t" and b != "t"})
            return out
        rs = bed_series(self.ts["r"])
        rv = self.ts_r(k)
        r5 = cagr(rv[self.iR - 20], rv[self.iR], 5) if rv and rv[self.iR - 20] else None
        rchart = line_chart(rs, self.QL, h=198, yfmt=lambda v: f"${v:,.0f}", focus=self.seg_short,
                            note=f"{self.seg_short}: 5-yr CAGR {spct(r5)}" if r5 is not None else None)
        ps_series, sparse = [], []
        for s, col in (("S", INDIGO), ("N", TEAL), ("A", "#94a3b8")):
            v = self.ts_p(s)
            if not v: continue
            cnt = sum(x is not None for x in v)
            if cnt >= 12: ps_series.append({"label": f"{P_LABEL[s]} median", "values": v, "color": col, "width": 2.6 if s == ps else 1.4, "dashed": s == "A"})
            elif cnt: sparse.append(f"{P_LABEL[s]} median published in only {cnt} of 36 quarters (11–30 sales), so it is not charted")
        pv = self.ts_p(ps)
        p5 = cagr(pv[self.iS - 20], pv[self.iS], 5) if pv and pv[self.iS - 20] and pv[self.iS] else None
        pchart = (line_chart([s_ for s_ in ps_series if not s_.get("dots_only")] or ps_series, self.QL, h=186, yfmt=price_fmt, focus=f"{P_LABEL[ps]} median",
                             note=f"{P_LABEL[ps]} median: 5-yr CAGR {spct(p5)}" if p5 is not None else None)
                  if ps_series else "<p class='muted'>No sales series published.</p>")
        ys = bed_series(self.ts["y"])
        yv = self.ts["y"].get(k) or []
        yfirst = next((x for x in yv if x is not None), None); ylast = next((x for x in reversed(yv) if x is not None), None)
        ychart = line_chart(ys, self.QL, h=172, yfmt=lambda v: f"{v:.1f}%", focus=self.seg_short,
                            note=(f"{self.seg_short}: {yfirst:.2f}% → {ylast:.2f}%" if yfirst and ylast else None)) if ys else ""
        def row(label, vals, il):
            fi = next(i for i, v in enumerate(vals) if v is not None)
            out = [label] + [spct(self.change(vals, il, q)) for q in (4, 12, 20, il - fi)]
            out.append(spct(cagr(vals[fi], vals[il], (il - fi) / 4)))
            return out
        rows = []
        if rv: rows.append(row(f"Rent · {self.seg_short}", rv, self.iR))
        tv = self.ts_r(d + "t")
        if tv and d + "t" != k: rows.append(row(f"Rent · {D_LONG[d].split(' ')[0]} all beds", tv, self.iR))
        if pv and pv[self.iS]: rows.append(row(f"Price · {P_LABEL[ps]} median", pv, self.iS))
        tt = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r_) + "</tr>" for r_ in rows)
        first_r = self.QL[next(i for i, v in enumerate(rv) if v is not None)] if rv else ""
        table = f"""<table><thead><tr><th>Series</th><th>1 yr</th><th>3 yr</th><th>5 yr</th><th>Since first quarter</th><th>CAGR since first</th></tr></thead><tbody>{tt}</tbody></table>
<div class="note">Rents to {esc(self.QL[self.iR])} (first comparable quarter {esc(first_r)}; DCJ changed its rent method from Sep 2017); prices to {esc(self.QL[self.iS])}. Point-to-point medians; isolated spikes (more than 2.5× or under 0.4× the surrounding 9-quarter median) are removed from history only.</div>"""
        return f"""<section class="sec"><div class="kicker">Section 3</div><h2>9-year trends (2017–2026)</h2>
<p class="lede">36 quarters of DCJ medians for {esc(self.poa)}. Peak and low are marked on the focus series ({esc(self.seg_short)}); 5-year compound annual growth (CAGR) is shown top-left.</p>
<div class="chartcard"><div class="ct"><b>Median weekly rent · {esc(D_LONG[d])}</b><span class="small muted">new bonds, by bedrooms</span></div>{rchart}{legend(rs)}</div>
<div class="chartcard"><div class="ct"><b>Median sale price</b><span class="small muted">quarterly, by contract date</span></div>{pchart}{legend(ps_series)}{('<div class="note" style="margin-top:2px">' + esc('; '.join(sparse)) + '.</div>') if sparse else ''}</div>
<div class="chartcard"><div class="ct"><b>Gross yield trajectory · {esc(D_LONG[d])}</b><span class="small muted">same-quarter rent × 52 ÷ {esc(P_LABEL[ps].lower())} median</span></div>{ychart}{legend(ys)}</div>
<div class="avoid">{table}</div></section>"""

    # ---------------------------------------------------------- section 4: cash flow & gearing stress test
    def gearing(self):
        f = self.facts; x, o, oio = f["x"], f["o"], f["oio"]
        c = self.CFG
        mr = 37 + c["medicare_pct"]
        L = lambda label, a, b_, cls="": f'<tr class="{cls}"><td class="lbl">{label}</td><td>{a}</td><td>{b_}</td></tr>'
        m = money
        neg = lambda v: money(-v) if v else "$0"
        ledger = f"""<table class="ledger"><thead><tr><th>Year 1 · typical {esc(self.seg)}</th><th>P&amp;I</th><th>Interest-only</th></tr></thead><tbody>
{L("Price (" + P_LABEL[self.ps].lower() + " median)", m(x['price']), m(x['price']))}
{L(f"Deposit ({100 - c['lvr_pct']}%)", m(o['deposit']), m(oio['deposit']))}
{L(f"Loan ({c['lvr_pct']}% LVR, {c['term_years']} yrs)", m(o['loan']), m(oio['loan']))}
{L(f"Gross rent (${x['rent']:,.0f} × 52)", m(o['gross']), m(oio['gross']))}
{L(f"Less vacancy ({c['vacancy_weeks']} weeks)", neg(o['vacancy']), neg(oio['vacancy']))}
{L("Rent received", m(o['received']), m(oio['received']), "sub")}
{L(f"Management ({c['mgmt_pct']:.0f}% of rent received)", neg(o['mgmt']), neg(oio['mgmt']))}
{L(f"Maintenance ({c['maintenance_pct']:.0f}% of gross rent)", neg(o['maint']), neg(oio['maint']))}
{L("Strata levies", neg(x['strata']), neg(x['strata']))}
{L("Council rates &amp; water", neg(x['council']), neg(x['council']))}
{L("Insurance", neg(x['insurance']), neg(x['insurance']))}
{L("Land tax (under threshold)", neg(x['landTax']), neg(x['landTax']))}
{L("Total holding costs", neg(o['expenses']), neg(oio['expenses']), "sub")}
{L(f"Loan interest ({x['rate']:.2f}%)", neg(o['interest']), neg(oio['interest']))}
{L("Principal repaid", neg(o['principal']), "$0")}
{L("Pre-tax cash flow (year)", smoney(o['cash']), smoney(oio['cash']), "sub")}
{L("Pre-tax cash flow /wk", smoney(o['weekly']) + "/wk", smoney(oio['weekly']) + "/wk", "big")}
{L("Rental tax result (gearing basis)", smoney(o['taxable']), smoney(oio['taxable']))}
{L(f"Est. tax refund at {mr}% (37% + Medicare)", smoney(o['tax']), smoney(oio['tax']))}
{L("After-tax cash flow /wk (est.)", smoney(o['afterTaxWeekly']) + "/wk", smoney(oio['afterTaxWeekly']) + "/wk", "big")}
</tbody></table>"""
        rates = [4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5]
        if self.rate not in rates: rates = sorted(rates + [self.rate])
        lvrs = [60, 70, 80, 90]
        cell_cls = lambda w: "g3" if w >= 50 else "g2" if w >= 0 else "a1" if w >= -100 else "a2" if w >= -200 else "r1" if w >= -350 else "r2"
        def mat(repay):
            hd = "<tr><th>Interest rate</th>" + "".join(f"<th>{l}% LVR<br><span style='font-weight:500;text-transform:none'>loan {price_fmt(x['price'] * l / 100)}</span></th>" for l in lvrs) + "</tr>"
            rows_, flips = [], 0
            for rt in rates:
                tds = []
                for lv in lvrs:
                    oo = evaluate({**x, "rate": rt, "lvr": lv, "repay": repay}, c)
                    w = oo["weekly"]; flip = oo["gearing"] == "positive"
                    flips += flip
                    tds.append(f'<td class="c {cell_cls(w)}{" flip" if flip else ""}">{smoney(w)}{" ▲" if flip else ""}</td>')
                cur = abs(rt - self.rate) < 1e-9
                rows_.append(f'<tr class="{"cur" if cur else ""}"><td>{rt:.2f}%{" ◀ RBA now" if cur else ""}</td>{"".join(tds)}</tr>')
            return f'<table class="matrix"><thead>{hd}</thead><tbody>{"".join(rows_)}</tbody></table>', flips
        m_pi, f_pi = mat("pi"); m_io, f_io = mat("io")
        flip_txt = []
        for lv in lvrs:
            be_l = break_even({**x, "lvr": lv}, c)
            flip_txt.append(f"{lv}%: <b>{pct(be_l, 2) if be_l is not None else '—'}</b>")
        key = """<div class="keyrow"><span><i class="g3"></i>≥ +$50/wk</span><span><i class="g2"></i>$0 to +$49</span><span><i class="a1"></i>−$1 to −$100</span><span><i class="a2"></i>−$101 to −$200</span>
<span><i class="r1"></i>−$201 to −$350</span><span><i class="r2"></i>below −$350</span><span><i style="outline:2px solid #15803d;outline-offset:-2px;background:#fff"></i>▲ positively geared (tax result above +$20/wk)</span></div>"""
        if f_pi or f_io:
            flips = f"Cells marked ▲ are positively geared: {f_pi} of the P&amp;I and {f_io} of the interest-only scenarios."
        else:
            flips = f"No tested scenario is positively geared: a typical {esc(self.seg)} here is negatively geared at every rate and deposit shown."
        return f"""<section class="sec"><div class="kicker">Section 4 · MarketStats exclusive</div><h2>Cash-flow &amp; gearing stress test</h2>
<p class="lede">What it costs to hold a typical {esc(self.seg)} in {esc(self.poa)} at today's investor rate, and how that changes with rates and deposit size.
Competitor suburb reports stop at a single "indicative yield"; this is the number an investor's lender and accountant will ask about.</p>
<div class="cols" style="grid-template-columns:1.1fr .9fr">
<div class="card" style="padding:8px 9px">{ledger}</div>
<div>
<div class="card ind"><div class="kicker">Break-even interest rate</div>
<div style="font-size:24pt;font-weight:800;color:#1e1b4b;letter-spacing:-.02em;line-height:1.15">{pct(f['be'], 2)}</div>
<div class="small">Rate at which the rental tax result is zero (neutrally geared) at {c['lvr_pct']}% LVR, versus <b>{self.rate:.2f}%</b> today
(RBA F6 average new investor variable rate). Pre-tax P&amp;I cash flow only reaches zero at <b>{pct(f['cbe'], 2)}</b>, because principal repayments are not deductible.</div>
<div class="small" style="margin-top:6px">Neutral-gearing rate by LVR · {' · '.join(flip_txt)}</div></div>
<div class="card" style="margin-top:9px"><div class="kicker">Yield after costs</div>
<div class="stat-row" style="grid-template-columns:1fr 1fr"><div class="stat"><div class="l">Gross yield</div><div class="v">{pct(o['grossYield'], 2)}</div></div>
<div class="stat"><div class="l">Net yield</div><div class="v">{pct(o['netYield'], 2)}</div></div></div>
<div class="note">Net yield = (rent received − holding costs) ÷ price, before interest and tax.</div></div>
<div class="callout" style="margin-top:9px"><b>Not included:</b> stamp duty and purchase costs, LMI (relevant at 90% LVR), depreciation (Div 40/43), rent rises during the year and offset balances.
Depreciation on newer strata stock can materially improve the after-tax figure; a quantity surveyor's schedule is needed to estimate it.</div>
</div></div>
<div class="chartcard" style="margin-top:10px"><div class="ct"><b>Weekly pre-tax cash flow vs interest rate (P&amp;I)</b><span class="small muted">○ = rate where cash flow reaches $0 for that LVR</span></div>{rate_chart(x, c, self.rate)}{legend([{"label": f"{lv}% LVR", "color": col} for lv, col in ((60, "#0d9488"), (70, "#4f46e5"), (80, "#1e1b4b"), (90, "#db2777"))])}</div>
<div class="sec"><div class="kicker">Section 4 · continued</div><h2 style="font-size:13pt">Interest-rate × LVR stress test</h2>
<p class="lede" style="margin-bottom:4px">Weekly cash flow for a typical {esc(self.seg)} ({price_fmt(x['price'])}, ${x['rent']:,.0f}/wk) across rates and deposit sizes. ▲ = positively geared.</p></div>
<div class="avoid"><h3 style="margin-top:4px">Principal &amp; interest · weekly pre-tax cash flow</h3>{m_pi}</div>
<div class="avoid"><h3>Interest-only · weekly cash flow <span class="muted" style="font-weight:500">(≈ the rental tax result that decides gearing)</span></h3>{m_io}
{key}<div class="note">Each cell re-runs the full year-1 model for that rate and LVR, with everything else held constant. {flips} In the P&amp;I table a ▲ can sit on a negative cash flow: the tax result is positive, but principal repayments (not deductible) still cost cash.</div></div>
<div class="avoid"><h3>Gearing by segment · {c['lvr_pct']}% LVR at {self.rate:.2f}%</h3>{self.segment_table()}</div>
</section>"""

    def segment_table(self):
        r, c = self.r, self.CFG
        rows = []
        for dd in "UHTA":
            for bb in "t1234":
                kk = dd + bb
                xx = typical(c, r, dd, bb)
                if not xx: continue
                if kk != self.key and (r.get("rl_" + kk) or (r.get("rn_" + kk) or 0) <= 30): continue
                if len(rows) >= 9: break
                o = evaluate(xx, c); oi = evaluate({**xx, "repay": "io"}, c)
                be, cbe = break_even(xx, c), cash_break_even(xx, c)
                low = r.get("rl_" + kk) or r.get("pl_" + PRICE_FOR[dd])
                g = {"positive": "Positive", "negative": "Negative", "neutral": "Neutral"}[o["gearing"]]
                rows.append(f'<tr class="{"hl" if kk == self.key else ""}"><td>{D_LONG[dd].split(" ")[0]} {B_LABEL[bb].lower()}{"<span class=flag>*</span>" if low else ""}</td>'
                            f'<td>${xx["rent"]:,.0f}</td><td>{price_fmt(xx["price"])}</td><td class="neg">{smoney(o["weekly"])}</td><td class="{"neg" if oi["weekly"] < 0 else "pos"}">{smoney(oi["weekly"])}</td>'
                            f'<td class="{"neg" if o["afterTaxWeekly"] < 0 else "pos"}">{smoney(o["afterTaxWeekly"])}</td><td>{g}</td><td><b>{pct(be, 2) if be is not None else "—"}</b></td><td>{pct(cbe, 2)}</td></tr>')
        return ("<table><thead><tr><th>Segment</th><th>Rent /wk</th><th>Price</th><th>P&amp;I /wk</th><th>IO /wk</th><th>After tax /wk</th><th>Gearing</th><th>Neutral-gearing rate</th><th>Cash break-even (P&amp;I)</th></tr></thead><tbody>"
                + "".join(rows) + '</tbody></table><div class="note">Segments with more than 30 new bonds (max 9). <span class="flag">*</span> small DCJ price sample (11–30). After tax = P&amp;I at 37% + Medicare. Neutral-gearing rate = break-even interest rate for the tax result. 3- and 4-bed strata rows use the all-bedroom strata median price, so their yield and gearing are overstated (see Section 2 caveat).</div>')

    # ---------------------------------------------------------- section 5: peers
    def peers(self):
        k, ps, d, b, me = self.key, self.ps, self.d, self.b, self.r
        ok = lambda rr: rent_ok(rr, k) and price_ok(rr, ps)
        cand = [(p, rr) for p, rr in self.S.items() if p != self.poa and ok(rr)]
        near = sorted(cand, key=lambda t: haversine(me["c"], t[1]["c"]))[:5]
        nearset = {p for p, _ in near}
        pr = me["p_" + ps]
        band = [(p, rr) for p, rr in cand if p not in nearset and abs(rr["p_" + ps] / pr - 1) <= 0.10]
        band = sorted(band, key=lambda t: -(t[1].get("y_" + k) or 0))[:5]
        self.peer_sets = (near, band)
        def rowd(p, rr, cls=""):
            x = typical(self.CFG, rr, d, b); o = evaluate(x, self.CFG); be = break_even(x, self.CFG)
            nm = ", ".join(rr.get("names", [])[:2])
            if len(nm) > 30: nm = nm[:29] + "…"
            g5 = rr.get("r5_" + k); g1 = rr.get("rg_" + k)
            dk = f"{haversine(me['c'], rr['c']):.1f}" if p != self.poa else "—"
            return (f'<tr class="{cls}"><td><b>{p}</b> <span class="muted">{esc(nm)}</span></td><td>{dk}</td><td>${rr["r_" + k]:,.0f}</td><td>{price_fmt(rr["p_" + ps])}</td>'
                    f'<td>{pct(rr.get("y_" + k), 2)}</td><td>{spct(g1)}</td><td>{spct(g5)}</td><td class="{"neg" if o["weekly"] < 0 else "pos"}">{smoney(o["weekly"])}</td>'
                    f'<td>{pct(be, 2) if be is not None else "—"}</td></tr>')
        allok = [rr for _, rr in self.S.items() if ok(rr)]
        med = lambda f_: statistics.median([v for v in (f_(rr) for rr in allok) if v is not None])
        medcash = statistics.median([evaluate(typical(self.CFG, rr, d, b), self.CFG)["weekly"] for rr in allok])
        hd = "<thead><tr><th>Postcode</th><th>Km away</th><th>Rent /wk</th><th>Price</th><th>Gross yield</th><th>Rent 12m</th><th>Rent 5y</th><th>Cash flow /wk</th><th>Break-even</th></tr></thead>"
        trow = rowd(self.poa, me, "hl")
        nswrow = (f'<tr class="tot"><td>NSW median <span class="muted">({len(allok)} postcodes)</span></td><td>—</td><td>${med(lambda rr: rr["r_" + k]):,.0f}</td>'
                  f'<td>{price_fmt(med(lambda rr: rr["p_" + ps]))}</td><td>{pct(med(lambda rr: rr.get("y_" + k)), 2)}</td><td>{spct(med(lambda rr: rr.get("rg_" + k)))}</td>'
                  f'<td>{spct(med(lambda rr: rr.get("r5_" + k)))}</td><td>{smoney(medcash)}</td><td>—</td></tr>')
        allrows = [(self.poa, me)] + near + band
        bars_y = hbar([(p, rr.get("y_" + k), p == self.poa) for p, rr in allrows], w=340, fmt=lambda v: f"{v:.2f}%", label_w=44)
        bars_g = hbar([(p, rr.get("r5_" + k), p == self.poa) for p, rr in allrows], w=340, fmt=spct, color="#818cf8", label_w=44)
        segl = f"{B_LABEL[b].lower()} {D_ONE[d]}s" if b != "t" else D_LONG[d].lower()
        bandtxt = "".join(rowd(p, rr) for p, rr in band) or '<tr><td colspan="9" class="muted">No other reliable postcode within ±10% of this price.</td></tr>'
        return f"""<section class="sec"><div class="kicker">Section 5</div><h2>Peer &amp; neighbour benchmarking</h2>
<p class="lede">{esc(segl.capitalize())} in {esc(self.poa)} against its five nearest NSW postcodes and five similar-price postcodes ({esc(P_LABEL[ps].lower())} median within ±10%), highest yield first.
Only postcodes with more than 30 new bonds and more than 30 sales (and no DCJ small-sample flag) are compared.</p>
<h3>Nearest neighbours</h3><table>{hd}<tbody>{trow}{"".join(rowd(p, rr) for p, rr in near)}{nswrow}</tbody></table>
<h3>Similar-price alternatives across NSW</h3><table>{hd}<tbody>{trow}{bandtxt}</tbody></table>
<div class="cols" style="margin-top:12px"><div class="card"><div class="kicker">Gross yield · {esc(segl)}</div>{bars_y}</div><div class="card"><div class="kicker">5-year rent growth · {esc(segl)}</div>{bars_g}</div></div>
<div class="note">Distance is between ABS postal-area representative points. Cash flow (pre-tax, P&amp;I) and break-even use the same {self.CFG['lvr_pct']}% LVR / {self.rate:.1f}% model for every postcode, with each postcode's own rent and price. The NSW median row is the median of each column across all qualifying postcodes.</div></section>"""

    # ---------------------------------------------------------- section 6: demographics & AIHW
    def demographics(self):
        r, S = self.r, self.S
        def nmed(f):
            v = [f(x) for x in S.values()]; v = [a for a in v if a is not None]
            return statistics.median(v) if v else None
        rti_f = lambda x: x["c_rent"] / x["c_hhinc"] * 100 if x.get("c_rent") and x.get("c_hhinc") else None
        cur = (r["r_At"] / r["c_hhinc"] * 100) if r.get("r_At") and r.get("c_hhinc") else None
        fmt = lambda key, f: f(r[key]) if r.get(key) else "—"
        cells = [("Population", fmt("c_pop", lambda v: f"{v:,.0f}"), f"NSW postcode median {nmed(lambda x: x.get('c_pop')):,.0f}"),
                 ("Median age", fmt("c_age", lambda v: f"{v:.0f}"), f"NSW median {nmed(lambda x: x.get('c_age')):.0f}"),
                 ("Household income", fmt("c_hhinc", lambda v: f"${v:,.0f}/wk"), f"NSW median ${nmed(lambda x: x.get('c_hhinc')):,.0f}/wk"),
                 ("Household size", fmt("c_hhsize", lambda v: f"{v:.1f}"), f"NSW median {nmed(lambda x: x.get('c_hhsize')):.1f}"),
                 ("Census median rent", fmt("c_rent", lambda v: f"${v:,.0f}/wk"), f"NSW median ${nmed(lambda x: x.get('c_rent')):,.0f}/wk"),
                 ("Mortgage repayment", fmt("c_mortg", lambda v: f"${v:,.0f}/mth"), f"NSW median ${nmed(lambda x: x.get('c_mortg')):,.0f}/mth"),
                 ("Rent-to-income 2021", pct(rti_f(r)), f"NSW median {pct(nmed(rti_f))} · Census rent ÷ income"),
                 ("2026 rent vs 2021 income", pct(cur), f"{self.META['rent_period']} median ÷ 2021 income")]
        cen = '<div class="grid4">' + "".join(f'<div class="kpi"><div class="l">{l}</div><div class="v" style="font-size:12.5pt">{v}</div><div class="s">{esc(s)}</div></div>' for l, v, s in cells) + "</div>"
        A, meta = self.AI["state"], self.AI["meta"]
        def last(key, f="nsw"):
            s = A.get(key); return (s["years"][-1], s[f][-1], s) if s and s.get(f) else (None, None, None)
        yS, vS, _ = last("cra_stress"); _, vSev, _ = last("cra_stress", "nsw_severe"); _, vAus, _ = last("cra_stress", "aus")
        yR, vR, _ = last("cra_recipients"); ySh, vSh, _ = last("social_share"); yW, vW, sW = last("waitlist")
        cards = [("Rent Assistance recipients in rental stress", pct(vS), f"NSW, June {yS} · Australia {pct(vAus)} · severe (over 50% of income) {pct(vSev)}"),
                 ("Income units receiving Rent Assistance", f"{vR:,.0f}", f"NSW, June {yR}"),
                 ("Households in social housing", pct(vSh, 2), f"NSW share of all households, 30 June {ySh}"),
                 ("Public housing waitlist", f"{vW:,.0f}", f"NSW households, 30 June {yW} ({sW['nsw'][-2]:,.0f} a year earlier)")]
        aih = '<div class="grid4">' + "".join(f'<div class="kpi"><div class="l" style="text-transform:none;letter-spacing:0;font-size:7.4pt">{l}</div><div class="v" style="font-size:13pt">{v}</div><div class="s">{esc(s)}</div></div>' for l, v, s in cards) + "</div>"
        def ychart(key, fields, yfmt, title):
            s = A.get(key)
            if not s: return ""
            labs = [f"Jun {y}" for y in s["years"]]
            ser = [{"label": lab, "values": s[f], "color": col, "width": 2.2 if f == "nsw" else 1.5, "dashed": f != "nsw"} for f, lab, col in fields if s.get(f)]
            return f'<div class="card" style="padding:8px 10px"><div class="kicker">{title}</div>{line_chart(ser, labs, w=360, h=150, yfmt=yfmt)}{legend(ser)}</div>'
        aih_charts = (ychart("cra_stress", [("nsw", "NSW", INDIGO), ("aus", "Australia", "#94a3b8"), ("nsw_severe", "NSW severe (over 50%)", "#db2777")], lambda v: f"{v:.0f}%", "Rent Assistance recipients in rental stress")
                      + ychart("waitlist", [("nsw", "NSW", TEAL)], lambda v: f"{v/1000:.0f}k", "NSW public housing waitlist (households)"))
        sa2_all = self.AI["sa2"].get(self.poa) or []
        sa2 = [t for t in sa2_all if t[2] >= 0.05][:6]
        if sa2:
            rows = "".join(f'<tr><td>{esc(n)} <span class="muted">({c})</span></td><td>{sh * 100:.0f}%</td><td>{a:,.0f}</td><td>{b_:,.0f}</td><td>{c3:,.0f}</td><td>{spct((c3 / a - 1) * 100) if a else "—"}</td></tr>'
                           for c, n, sh, a, b_, c3 in sa2)
            sa2t = f"""<table><thead><tr><th>SA2 (ABS 2021)</th><th>Share of postcode area</th><th>June 2023</th><th>June 2024</th><th>June 2025</th><th>2-yr change</th></tr></thead><tbody>{rows}</tbody></table>
<div class="note">Income units receiving Commonwealth Rent Assistance, AIHW table CRA.2b. <b>SA2-level, not postcode</b>: each SA2 is shown whole, with the share of {esc(self.poa)}'s area it covers; values are never split or summed into a postcode figure.{f" {len(sa2_all) - len(sa2)} SA2(s) covering under 5% of the postcode, or beyond the first six, are omitted." if len(sa2_all) > len(sa2) else ""}</div>"""
        else:
            sa2t = '<p class="muted small">No SA2-level Rent Assistance counts overlap this postcode.</p>'
        return f"""<section class="sec"><div class="kicker">Section 6</div><h2>Demographics &amp; housing demand context</h2>
<p class="lede">Who lives in {esc(self.poa)} (ABS Census 2021, postal area) and the rental-stress backdrop from AIHW. NSW comparisons are medians across NSW postal areas.</p>
<h3>ABS Census 2021 profile · postal area {esc(self.poa)}</h3>{cen}
<div class="note">Census figures are from August 2021 and are not inflation-adjusted. "2026 rent vs 2021 income" divides a 2026 new-bond rent by 2021 household income, so it overstates current stress; it is shown only as a signal of how far rents have run ahead of 2021 incomes.</div>
<h3>AIHW housing assistance · NSW state-level</h3>{aih}
<div class="cols" style="margin-top:9px">{aih_charts}</div>
<h3>AIHW Rent Assistance · overlapping SA2s</h3>{sa2t}
<div class="callout" style="margin-top:10px"><b>Attribution.</b> {esc(meta['cra_attribution'])} Social housing share: based on Australian Institute of Health and Welfare; Australian Bureau of Statistics material. Source: AIHW, <i>{esc(meta['report'])}</i>, released {esc(meta['released'])}, {esc(meta['url'])}.
Licensed under {esc(meta['licence'])} ({esc(meta['licence_url'])}). AIHW does not endorse MarketStats or this report. Census: Source: Australian Bureau of Statistics, 2021 Census General Community Profile, CC BY 4.0.</div>
</section>"""

    # ---------------------------------------------------------- section 7: methodology & legal
    def method(self):
        c = self.CFG
        costs = "; ".join(f"{D_LONG[d].lower()}: strata ${v['strata']:,}, council &amp; water ${v['council']:,}, insurance ${v['insurance']:,}" for d, v in c["costs"].items() if d in "UHT")
        wl = ""
        if self.white_label:
            wl = (f'<div class="wlbox" style="margin-bottom:10px"><b>Prepared by {esc(self.white_label)}</b>{" for " + esc(self.client) if self.client else ""}. '
                  f'Data and analysis supplied by MarketStats from open government data under the licences below. {esc(self.white_label)} is responsible for any advice given in connection with this report.</div>')
        src = [("NSW DCJ Rent and Sales Report: rent and sales tables, Sep 2017 to latest", "Rents, new bonds, bonds held, sale prices, sales counts, history", "CC BY 4.0 · © State of New South Wales (Department of Communities and Justice). Modified: aggregated, ratios calculated."),
               ("ABS 2021 Census GCP (POA, SAL) and ASGS Ed. 3 boundaries (POA, SAL, SA2)", "Demographics, suburb names, SA3/SA4 region, distances", "CC BY 4.0 · Source: Australian Bureau of Statistics."),
               (f"RBA Statistical Table F6, series {c['rate']['series']} ({c['rate']['date']})", "Default interest rate (average new investor variable rate)", "CC BY 4.0 · Source: Reserve Bank of Australia."),
               ("APRA Quarterly ADI Property Exposures, June 2026", "Citation for the 80% LVR assumption (cited, not ingested)", "CC BY 4.0 · © Australian Prudential Regulation Authority."),
               ("AIHW Housing assistance in Australia 2026: CRA.9, CRA.2b, SOCIALSHARE.1, HOUSEHOLDS.28", "NSW rental stress, social housing and waitlist; SA2 Rent Assistance counts", "CC BY 4.0 · Based on Australian Institute of Health and Welfare material."),
               ("Revenue NSW land tax thresholds and rates (2026 land tax year)", "Land tax threshold and rate inputs only", "Not CC-licensed: only the statutory threshold and rate figures are used; no Revenue NSW text or tables are reproduced.")]
        srct = "<table class='src'><thead><tr><th>Dataset</th><th>Used for</th><th>Licence &amp; attribution</th></tr></thead><tbody>" + "".join(
            f"<tr><td>{esc(a)}</td><td>{esc(b)}</td><td>{esc(c_)}</td></tr>" for a, b, c_ in src) + "</tbody></table>"
        return f"""<section class="sec"><div class="kicker">Section 7</div><h2>Methodology, data sources &amp; disclaimer</h2>
{wl}<div class="cols">
<div class="card tint"><div class="kicker">Assumptions (typical investor)</div><div class="legal">
<p><b>Loan:</b> {c['lvr_pct']}% LVR (20% deposit, the usual no-LMI ceiling; APRA June 2026: 29.7% of new loans funded had LVR ≥ 80%); {c['term_years']}-year principal &amp; interest, with interest-only shown alongside. Rate {c['rate']['value']}%: {esc(c['rate']['note'])}, {esc(c['rate']['date'])}.</p>
<p><b>Income:</b> DCJ median weekly rent for new bonds × 52, less {c['vacancy_weeks']} weeks' vacancy.</p>
<p><b>Costs:</b> management {c['mgmt_pct']:.0f}% of rent received; maintenance {c['maintenance_pct']:.0f}% of gross rent; flat state-wide holding costs ({costs}); land tax $0 (single property, land value under the ${c['land_tax']['threshold']:,} threshold). These are assumptions, not postcode data.</p>
<p><b>Gearing:</b> {esc(c['gearing_note'])}</p>
<p><b>Tax:</b> after-tax estimate at the 37% marginal rate (2026-27 resident rates) plus {c['medicare_pct']}% Medicare levy. Estimate only.</p>
<p><b>Break-even rate:</b> the interest rate, solved by bisection, at which the rental tax result is zero, all else equal.</p></div></div>
<div class="card tint"><div class="kicker">Data rules</div><div class="legal">
<p><b>Rents</b> are DCJ medians of new bonds lodged with NSW Fair Trading in the {esc(self.META['rent_period'])}; <b>sales</b> are DCJ medians of contracts in the {esc(self.META['sales_period'])}. Sales lag rents by one quarter and are revised as late notices arrive.</p>
<p><b>Sample sizes:</b> DCJ suppresses cells with 10 or fewer bonds or sales (shown —); 11–30 are published but flagged (<span class="flag">*</span>). Rankings, peers and percentile badges use only postcodes with more than 30 bonds and more than 30 sales.</p>
<p><b>Reliability badge:</b> High = at least 100 bonds and 50 sales for the focus segment; Moderate = more than 30 of each; Low = any flagged or smaller sample.</p>
<p><b>Yield</b> = rent × 52 ÷ matched median price (units and townhouses: strata; houses: non-strata). Sales are not split by bedrooms, so bedroom yields are indicative.</p>
<p><b>Trends:</b> 36 quarters from Sep 2017 (DCJ method break); isolated spikes removed from history only.</p>
<p><b>Geography:</b> ABS 2021 postal areas; region = ABS SA3/SA4 containing the postcode's representative point. AIHW figures are NSW state-level or SA2-level and labelled as such.</p></div></div></div>
<h3>Data sources &amp; attribution</h3>{srct}
<h3>Important information</h3><div class="legal">
<p><b>General information only. Not financial, tax, legal or credit advice.</b> This report is general in nature and does not take into account your objectives, financial situation or needs. Before acting, consider whether it is appropriate for you and obtain advice from a licensed financial adviser, registered tax agent and/or credit representative. It is not a valuation, a credit assessment, or a recommendation to buy, sell or hold any property.</p>
<p>Figures are medians for a whole postcode and segment; an individual property can differ significantly. Cash-flow, gearing and tax figures are illustrative estimates from the stated assumptions, which may not match any actual loan, levies, rates, insurance, vacancy or tax position. Interest rates, rents and prices change. Past performance is not a reliable indicator of future performance.</p>
<p>Data comes from the public bodies listed above under their licences and may contain errors, revisions or omissions. MarketStats does not guarantee its accuracy or completeness and, to the extent permitted by law, accepts no liability for any loss arising from reliance on this report. No government agency endorses MarketStats or this report. MarketStats does not use Cotality/CoreLogic, PropTrack or Domain data.</p>
<p class="muted">Report ID MS-{esc(self.poa)}-{esc(self.key)}-{datetime.date.today().strftime('%Y%m%d')} · data built {esc(self.META['built_at'])} · generator etl/generate_report.py</p></div></section>"""

    def html(self):
        names = ", ".join(self.r.get("names", [])[:3])
        css = CSS.replace("__FONT__", (ROOT / "web" / "vendor" / "inter@4.1" / "InterVariable.woff2").as_uri())
        body = f"<section>{self.snapshot()}</section>" + self.matrix() + self.trends() + self.gearing() + self.peers() + self.demographics() + self.method()
        return (f'<!doctype html><html lang="en-AU"><head><meta charset="utf-8"><title>MarketStats Suburb Investment Report · {esc(self.poa)} {esc(names)}</title>'
                f"<style>{css}</style></head><body>{body}</body></html>")

    def header_footer(self):
        brand = esc(self.white_label) if self.white_label else "MarketStats"
        logo = LOGO.format(id="hf").replace('class="logo"', 'width="11" height="11" style="vertical-align:-2px;margin-right:4px"')
        names = esc(", ".join(self.r.get("names", [])[:2]))
        hdr = (f'<div style="font-family:Inter,sans-serif;font-size:7px;color:#64748b;width:100%;margin:0 13mm;padding-top:2mm;display:flex;justify-content:space-between;align-items:center;border-bottom:0.5px solid #e2e8f0;padding-bottom:1.5mm">'
               f'<span style="font-weight:700;color:#312e81">{logo}{brand}<span style="font-weight:500;color:#64748b"> · Suburb Investment Report</span></span>'
               f'<span>{esc(self.poa)} · {names} · rents {esc(self.META["rent_period"])}</span></div>')
        pw = " · Data &amp; analysis: MarketStats" if self.white_label else ""
        ftr = (f'<div style="font-family:Inter,sans-serif;font-size:6.6px;color:#94a3b8;width:100%;margin:0 13mm;display:flex;justify-content:space-between">'
               f'<span>General information only, not financial advice. Data: © State of NSW (DCJ), ABS, RBA, APRA, AIHW, CC BY 4.0{pw}</span>'
               f'<span style="color:#475569;font-weight:600">Page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>')
        return hdr, ftr


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("postcode")
    ap.add_argument("--key", help="focus segment, e.g. U2, H3, Ut (default: deepest reliable bedroom segment)")
    ap.add_argument("--white-label", help="Pro tier: brand the report for a broker / buyer's agent")
    ap.add_argument("--client", help="optional 'Prepared for' name")
    ap.add_argument("--out", help="output PDF path")
    ap.add_argument("--html-only", action="store_true")
    a = ap.parse_args()
    rep = Report(a.postcode, a.key, a.white_label, a.client)
    OUTDIR.mkdir(exist_ok=True)
    suffix = "-WhiteLabel" if a.white_label else ""
    pdf = pathlib.Path(a.out) if a.out else OUTDIR / f"MarketStats-Report-{a.postcode}{suffix}.pdf"
    htmlf = pdf.with_suffix(".html")
    htmlf.write_text(rep.html())
    print(f"focus segment {rep.key} ({rep.seg}); html {htmlf}")
    if a.html_only: return
    from playwright.sync_api import sync_playwright
    hdr, ftr = rep.header_footer()
    with sync_playwright() as p:
        br = p.chromium.launch()
        pg = br.new_page()
        pg.goto(htmlf.as_uri(), wait_until="networkidle")
        pg.evaluate("document.fonts.ready")
        pg.pdf(path=str(pdf), format="A4", print_background=True, display_header_footer=True, header_template=hdr, footer_template=ftr,
               margin={"top": "17mm", "bottom": "15mm", "left": "13mm", "right": "13mm"}, prefer_css_page_size=True)
        br.close()
    print(f"wrote {pdf}")


if __name__ == "__main__":
    main()
