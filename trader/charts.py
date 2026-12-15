"""Storico giornaliero del conto e pagina di grafici locale (grafici/AAAA-MM-GG.html, una per giorno).

Ogni giro salva le posizioni del giorno in journal/positions.csv. La serie storica si ricostruisce dai prezzi
di chiusura: il valore di una posizione nel giorno d = valore salvato x chiusura(d) / prezzo salvato, usando
l'ultima istantanea disponibile fino a quel giorno. L'ultimo punto (oggi) usa i valori live.
"""
from __future__ import annotations

import csv
import datetime as dt
import json

from pathlib import Path

from trader.etoro import ROOT

JOURNAL = ROOT / "journal"
POS_CSV = JOURNAL / "positions.csv"
DEP_CSV = JOURNAL / "deposits.csv"     # versamenti/prelievi del proprietario: date,amount_usd (prelievo negativo)
CHARTS_DIR = ROOT / "grafici"            # una pagina per giorno, solo sul PC (in .gitignore)
START = dt.date(2026, 11, 27)          # inizio della gestione autonoma
BENCH = "SPY"
POS_FIELDS = ["date", "positionId", "symbol", "instrumentId", "units", "value", "price", "invested", "stopLoss", "opened"]

# tema di ogni strumento (quelli non elencati finiscono in "Altro")
THEMES = {
    "NVDA": "AI e tech", "MSFT": "AI e tech", "GOOG": "AI e tech", "GOOGL": "AI e tech", "AMZN": "AI e tech",
    "META": "AI e tech", "TSM": "AI e tech", "AAPL": "AI e tech", "MU": "AI e tech", "AVGO": "AI e tech",
    "AMD": "AI e tech", "ASML.NV": "AI e tech", "ORCL": "AI e tech", "PLTR": "AI e tech",
    "IAG.US": "Oro", "KGC": "Oro", "XDWH.DE": "Sanità", "WDEF.L": "Difesa", "NATO.L": "Difesa",
    "BZU.MI": "Industria Europa", "BRK.B": "Finanza difensiva",
    "NANO.PA": "Sanità", "GRAL": "Sanità", "MRNA": "Sanità", "ALNY": "Sanità", "DXCM": "Sanità",
    "ISRG": "Sanità",
}


def _read(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write(path, rows, fields):
    path.parent.mkdir(exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in fields} for r in rows)


def _pos_row(date: str, p: dict) -> dict:
    return {"date": date, "positionId": p["positionId"], "symbol": p["symbol"], "instrumentId": p["instrumentId"],
            "units": p["units"], "value": round(p["value"], 4), "price": p["price"], "invested": p["invested"],
            "stopLoss": p["stopLoss"], "opened": p["opened"]}


def record(snap: dict) -> None:
    """Salva l'istantanea di oggi (sostituisce quella già salvata oggi)."""
    today = dt.date.today().isoformat()
    rows = [r for r in _read(POS_CSV) if r["date"] != today]
    if not rows:
        # primo salvataggio: ricostruisce il portafoglio all'inizio della gestione
        start = START.isoformat()
        later = [p for p in snap["positions"] if p["opened"] > start]
        for p in snap["positions"]:
            if p["opened"] <= start:
                rows.append(_pos_row(start, p))
        rows.append({"date": start, "symbol": "CASH", "value": round(snap["cash"] + sum(p["invested"] for p in later), 2)})
    for p in snap["positions"]:
        rows.append(_pos_row(today, p))
    rows.append({"date": today, "symbol": "CASH", "value": round(snap["cash"], 2)})
    _write(POS_CSV, rows, POS_FIELDS)
    if not DEP_CSV.exists():
        _write(DEP_CSV, [], ["date", "amount_usd"])


def _closes(c, iid: int, days: int) -> dict:
    out = {}
    for x in c.candles(iid, count=days):
        out[x["fromDate"][:10]] = float(x["close"])
    return out


def _close_on(closes: dict, d: str):
    best = None
    for k in sorted(closes):
        if k <= d:
            best = closes[k]
        else:
            break
    return best


def build_data(c) -> dict:
    rows = _read(POS_CSV)
    if not rows:
        raise RuntimeError("nessuno storico: esegui prima `record`")
    snaps = {}
    for r in rows:
        snaps.setdefault(r["date"], []).append(r)
    snap_dates = sorted(snaps)
    today = dt.date.today().isoformat()
    ndays = (dt.date.today() - START).days + 10
    ids = sorted({int(r["instrumentId"]) for r in rows if r["symbol"] != "CASH"})
    closes = {iid: _closes(c, iid, ndays) for iid in ids}
    bench_id = c.instrument(BENCH)["internalInstrumentId"]
    bench = _closes(c, bench_id, ndays)

    # giorni: sedute della borsa USA dall'inizio + oggi
    days = sorted({d for d in bench if d >= START.isoformat()} | {today} | {d for d in snap_dates if d >= START.isoformat()})
    days = [d for d in days if d <= today]
    deposits = [(r["date"], float(r["amount_usd"])) for r in _read(DEP_CSV) if r.get("amount_usd")]

    out = []
    for d in days:
        sd = max(s for s in snap_dates if s <= d) if any(s <= d for s in snap_dates) else snap_dates[0]
        eq = 0.0
        for r in snaps[sd]:
            v = float(r["value"])
            if r["symbol"] == "CASH" or d == sd == today:
                eq += v
                continue
            cl = _close_on(closes[int(r["instrumentId"])], d)
            eq += v * cl / float(r["price"]) if cl and float(r["price"]) else v
        b = _close_on(bench, d)
        dep = sum(a for dd, a in deposits if dd <= d)
        out.append({"date": d, "equity": round(eq, 2), "deposits": dep, "bench": b})

    base = out[0]["equity"]
    b0 = out[0]["bench"]
    peak = -1e9
    prev = None
    for x in out:
        net = x["equity"] - x["deposits"]
        x["gain"] = round(net - base, 2)
        x["ret"] = round((net / base - 1) * 100, 2)
        x["benchRet"] = round((x["bench"] / b0 - 1) * 100, 2) if x["bench"] and b0 else None
        peak = max(peak, net)
        x["drawdown"] = round((net / peak - 1) * 100, 2)
        x["change"] = round(net - prev, 2) if prev is not None else 0.0
        prev = net

    last = snaps[snap_dates[-1]]
    pos = [r for r in last if r["symbol"] != "CASH"]
    cash = sum(float(r["value"]) for r in last if r["symbol"] == "CASH")
    equity = cash + sum(float(r["value"]) for r in pos)
    positions = []
    themes = {}
    for r in pos:
        v, inv, px, sl = float(r["value"]), float(r["invested"]), float(r["price"]), float(r["stopLoss"])
        positions.append({"symbol": r["symbol"], "value": v, "pnlPct": round((v / inv - 1) * 100, 1) if inv else 0,
                          "weight": round(v / equity * 100, 1),
                          "slDist": round((1 - sl / px) * 100, 1) if px and sl > 0.01 else None})
        t = THEMES.get(r["symbol"], "Altro")
        themes[t] = themes.get(t, 0) + v
    themes["Liquidità"] = cash
    return {"series": out, "positions": positions, "snapshotDate": snap_dates[-1],
            "themes": sorted(({"label": k, "value": round(v / equity * 100, 1)} for k, v in themes.items()),
                             key=lambda x: -x["value"]),
            "generated": dt.datetime.now().strftime("%d/%m/%Y %H:%M"), "start": START.isoformat(), "bench": "S&P 500 (SPY)"}


def render(c) -> str:
    data = build_data(c)
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    CHARTS_DIR.mkdir(exist_ok=True)
    out = CHARTS_DIR / f"{dt.date.today().isoformat()}.html"
    out.write_text(html, "utf-8")
    png = _screenshot(out, len(data["positions"]))
    return f"{out}" + (f" + {png}" if png else " (PNG non creato: browser non trovato)")


def _screenshot(page, n_positions: int):
    """PNG della pagina (tema chiaro) con Edge o Chrome in modalità headless."""
    import os
    import subprocess
    candidates = [Path(os.environ.get(v, "")) / s for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
                  for s in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe")]
    browser = next((b for b in candidates if b.is_file()), None)
    if not browser:
        return None
    png = page.with_suffix(".png")
    height = max(1300, 1700 + 52 * (n_positions - 11))
    subprocess.run([str(browser), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--blink-settings=preferredColorScheme=1", f"--window-size=1150,{height}",
                    f"--screenshot={png}", page.resolve().as_uri()],
                   capture_output=True, timeout=90)
    return png if png.exists() else None


TEMPLATE = r"""<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Conto eToro — andamento</title>
<style>
.viz-root{color-scheme:light;--page:#f9f9f9;--surface-1:#ffffff;--text-primary:#191919;--text-secondary:#666666;
 --grid:#e7e7e7;--axis:#c2c2c2;--series-1:#257de0;--series-2:#f47230;--pos:#257de0;--neg:#ec4647;--border:rgba(11,11,11,.10);
 --good-text:#006c10;--bad-text:#c42b2c}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;--page:#0b0b0b;
 --surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#303030;--axis:#474747;--series-1:#338ced;
 --series-2:#e76624;--pos:#338ced;--neg:#eb6263;--border:rgba(255,255,255,.10);--good-text:#53c556;--bad-text:#eb6263}}
*{box-sizing:border-box}
body{margin:0}
.viz-root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);color:var(--text-primary);
 min-height:100vh;padding:24px max(24px,calc((100% - 1100px)/2))}
h1{font-size:20px;font-weight:600;margin:0 0 4px}
.sub{color:var(--text-secondary);font-size:13px;margin:0 0 20px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:12px}
.tile,.card{background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:16px}
.tile .label{font-size:13px;color:var(--text-secondary)}
.tile .value{font-size:28px;font-weight:600;margin-top:4px}
.tile.hero .value{font-size:48px}
.tile .delta{font-size:13px;margin-top:4px;color:var(--text-secondary)}
.up{color:var(--good-text)}.down{color:var(--bad-text)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(460px,1fr));gap:12px}
.card h2{font-size:15px;font-weight:600;margin:0}
.card p{font-size:12px;color:var(--text-secondary);margin:2px 0 8px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin-bottom:4px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:14px;height:2px;border-radius:1px}
.chart{position:relative}
svg{display:block;overflow:visible}
svg text{font-size:11px;fill:var(--text-secondary);font-variant-numeric:tabular-nums}
svg text.val{fill:var(--text-primary)}
.tip{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);border-radius:8px;
 padding:8px 10px;font-size:12px;box-shadow:0 4px 16px rgba(0,0,0,.12);display:none;white-space:nowrap;z-index:2}
.tip .d{color:var(--text-secondary);margin-bottom:4px}
.tip .r{display:flex;align-items:center;gap:6px}.tip b{font-weight:600}
.tip i{display:inline-block;width:10px;height:2px}
details{margin-top:12px}summary{cursor:pointer;font-size:13px;color:var(--text-secondary)}
table{border-collapse:collapse;width:100%;font-size:12px;margin-top:8px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:4px 8px;border-bottom:1px solid var(--grid)}th:first-child,td:first-child{text-align:left}
th{color:var(--text-secondary);font-weight:500}
</style></head>
<body><div class="viz-root">
<h1>Conto eToro — andamento della gestione</h1>
<p class="sub" id="sub"></p>
<div class="tiles" id="tiles"></div>
<div class="grid">
 <div class="card"><h2>Guadagno dall'inizio</h2><p>Dollari guadagnati o persi dal 27/11, al netto dei versamenti</p><div class="chart" id="c-gain"></div></div>
 <div class="card"><h2>Variazione giorno per giorno</h2><p>Dollari guadagnati o persi in ogni seduta</p><div class="chart" id="c-change"></div></div>
 <div class="card"><h2>Rendimento rispetto al mercato</h2><p>Conto contro S&amp;P 500, entrambi in % dal 27/11</p><div class="chart" id="c-ret"></div></div>
 <div class="card"><h2>Calo dal massimo</h2><p>Quanto il conto è sotto il suo valore più alto (0% = al massimo)</p><div class="chart" id="c-dd"></div></div>
 <div class="card"><h2>Guadagno o perdita per posizione</h2><p>% rispetto al prezzo d'acquisto</p><div class="chart" id="c-pnl"></div></div>
 <div class="card"><h2>Esposizione per tema</h2><p>% del conto</p><div class="chart" id="c-theme"></div></div>
 <div class="card"><h2>Peso di ogni posizione</h2><p>% del conto; il limite per singola posizione è 25%</p><div class="chart" id="c-weight"></div></div>
 <div class="card"><h2>Distanza dallo stop-loss</h2><p>Quanto può scendere il prezzo prima della vendita automatica</p><div class="chart" id="c-sl"></div></div>
</div>
<details><summary>Tabella giorno per giorno</summary><table id="tbl"></table></details>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const S = D.series, NS = 'http://www.w3.org/2000/svg';
const fmtUsd = v => (v < 0 ? '−$' : '$') + Math.abs(v).toLocaleString('it-IT', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const fmtSUsd = v => (v > 0 ? '+' : '') + fmtUsd(v);
const fmtPct = v => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toLocaleString('it-IT', {maximumFractionDigits: 1}) + '%';
const fmtP = v => Math.abs(v).toLocaleString('it-IT', {maximumFractionDigits: 1}) + '%';
const dlab = d => d.slice(8, 10) + '/' + d.slice(5, 7);
function el(tag, attrs, parent) { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; }
function txt(parent, x, y, s, attrs = {}) { const t = el('text', Object.assign({x, y}, attrs), parent); t.textContent = s; return t; }
function ticks(min, max, n = 4) {
  if (min === max) { min -= 1; max += 1; }
  const raw = (max - min) / n, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw);
  const out = []; for (let v = Math.floor(min / step) * step; v <= max + step * 1e-9; v += step) out.push(+v.toFixed(10));
  if (out[out.length - 1] < max) out.push(out[out.length - 1] + step);
  return out;
}
function tipEl(host) { let t = host.querySelector('.tip'); if (!t) { t = document.createElement('div'); t.className = 'tip'; host.appendChild(t); } return t; }
function showTip(host, x, y, title, rows) {
  const t = tipEl(host); t.replaceChildren();
  const d = document.createElement('div'); d.className = 'd'; d.textContent = title; t.appendChild(d);
  for (const r of rows) {
    const row = document.createElement('div'); row.className = 'r';
    if (r.color) { const i = document.createElement('i'); i.style.background = r.color; row.appendChild(i); }
    const b = document.createElement('b'); b.textContent = r.value; row.appendChild(b);
    if (r.name) { const s = document.createElement('span'); s.textContent = r.name; s.style.color = 'var(--text-secondary)'; row.appendChild(s); }
    t.appendChild(row);
  }
  t.style.display = 'block';
  const w = t.offsetWidth, W = host.clientWidth;
  t.style.left = Math.min(Math.max(0, x + 12), W - w) + 'px'; t.style.top = Math.max(0, y - 10) + 'px';
}
function hideTip(host) { tipEl(host).style.display = 'none'; }

function lineChart(id, series, fmt, opts = {}) {
  const host = document.getElementById(id); host.replaceChildren();
  if (series.length > 1) {
    const lg = document.createElement('div'); lg.className = 'legend';
    for (const s of series) { const sp = document.createElement('span'); const i = document.createElement('i'); i.style.background = s.color; sp.appendChild(i); sp.appendChild(document.createTextNode(s.name)); lg.appendChild(sp); }
    host.appendChild(lg);
  }
  const W = host.clientWidth, H = 220, m = {t: 10, r: 64, b: 24, l: 56};
  const n = S.length, vals = series.flatMap(s => s.values.filter(v => v != null));
  const tk = ticks(Math.min(0, ...vals), Math.max(0, ...vals));
  const y0 = tk[0], y1 = tk[tk.length - 1];
  const X = i => n === 1 ? (m.l + W - m.r) / 2 : m.l + i * (W - m.l - m.r) / (n - 1);
  const Y = v => m.t + (y1 - v) / (y1 - y0) * (H - m.t - m.b);
  const svg = el('svg', {width: W, height: H, role: 'img', 'aria-label': host.previousElementSibling.textContent}, host);
  for (const v of tk) { el('line', {x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: v === 0 ? 'var(--axis)' : 'var(--grid)', 'stroke-width': 1}, svg); txt(svg, m.l - 8, Y(v) + 4, fmt(v), {'text-anchor': 'end'}); }
  const every = Math.max(1, Math.ceil(n / 6));
  S.forEach((p, i) => { if (i % every === 0 || i === n - 1) txt(svg, X(i), H - 6, dlab(p.date), {'text-anchor': 'middle'}); });
  for (const s of series) {
    const pts = s.values.map((v, i) => v == null ? null : [X(i), Y(v)]).filter(Boolean);
    if (opts.area && pts.length) el('path', {d: `M${pts[0][0]},${Y(0)}` + pts.map(p => `L${p[0]},${p[1]}`).join('') + `L${pts[pts.length - 1][0]},${Y(0)}Z`, fill: s.color, 'fill-opacity': .1}, svg);
    if (pts.length > 1) el('path', {d: 'M' + pts.map(p => p.join(',')).join('L'), fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'}, svg);
    const last = pts[pts.length - 1], lv = s.values.filter(v => v != null).pop();
    if (last) { el('circle', {cx: last[0], cy: last[1], r: 4, fill: s.color, stroke: 'var(--surface-1)', 'stroke-width': 2}, svg); }
    s._end = last && {x: last[0], y: last[1], v: lv};
  }
  // etichette finali (separate se si sovrappongono)
  const ends = series.filter(s => s._end).sort((a, b) => a._end.y - b._end.y);
  let prevY = -1e9; for (const s of ends) { const y = Math.max(s._end.y + 4, prevY + 13); txt(svg, s._end.x + 8, y, fmt(s._end.v), {class: 'val'}); prevY = y; }
  const cross = el('line', {y1: m.t, y2: H - m.b, stroke: 'var(--axis)', 'stroke-width': 1, visibility: 'hidden'}, svg);
  const hit = el('rect', {x: m.l - 10, y: 0, width: W - m.l - m.r + 20, height: H, fill: 'transparent'}, svg);
  const move = ev => {
    const r = svg.getBoundingClientRect(), px = ev.clientX - r.left;
    const i = n === 1 ? 0 : Math.max(0, Math.min(n - 1, Math.round((px - m.l) / ((W - m.l - m.r) / (n - 1)))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    showTip(host, X(i), ev.clientY - host.getBoundingClientRect().top, dlab(S[i].date) + '/' + S[i].date.slice(0, 4),
      series.map(s => ({color: series.length > 1 ? s.color : null, value: s.values[i] == null ? 'n/d' : fmt(s.values[i]), name: series.length > 1 ? s.name : ''})));
  };
  hit.addEventListener('pointermove', move); hit.addEventListener('pointerleave', () => { cross.setAttribute('visibility', 'hidden'); hideTip(host); });
}

function columns(id, values, fmt) {
  const host = document.getElementById(id); host.replaceChildren();
  const W = host.clientWidth, H = 220, m = {t: 18, r: 16, b: 24, l: 56}, n = values.length;
  const tk = ticks(Math.min(0, ...values), Math.max(0, ...values)), y0 = tk[0], y1 = tk[tk.length - 1];
  const Y = v => m.t + (y1 - v) / (y1 - y0) * (H - m.t - m.b);
  const slot = (W - m.l - m.r) / n, bw = Math.min(24, slot * .6);
  const svg = el('svg', {width: W, height: H, role: 'img', 'aria-label': host.previousElementSibling.textContent}, host);
  for (const v of tk) { el('line', {x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: v === 0 ? 'var(--axis)' : 'var(--grid)', 'stroke-width': 1}, svg); txt(svg, m.l - 8, Y(v) + 4, fmt(v), {'text-anchor': 'end'}); }
  const every = Math.max(1, Math.ceil(n / 6));
  values.forEach((v, i) => {
    const cx = m.l + slot * (i + .5), x = cx - bw / 2, yb = Y(0), yv = Y(v), h = Math.abs(yb - yv), r = Math.min(4, h, bw / 2);
    const color = v >= 0 ? 'var(--pos)' : 'var(--neg)';
    if (h > 0.5) {
      const d = v >= 0 ? `M${x},${yb}V${yv + r}Q${x},${yv} ${x + r},${yv}H${x + bw - r}Q${x + bw},${yv} ${x + bw},${yv + r}V${yb}Z`
                       : `M${x},${yb}V${yv - r}Q${x},${yv} ${x + r},${yv}H${x + bw - r}Q${x + bw},${yv} ${x + bw},${yv - r}V${yb}Z`;
      el('path', {d, fill: color}, svg);
    }
    if (i % every === 0 || i === n - 1) txt(svg, cx, H - 6, dlab(S[i].date), {'text-anchor': 'middle'});
    const hit = el('rect', {x: cx - slot / 2, y: m.t, width: slot, height: H - m.t - m.b, fill: 'transparent'}, svg);
    hit.addEventListener('pointermove', ev => showTip(host, cx, ev.clientY - host.getBoundingClientRect().top, dlab(S[i].date), [{value: fmt(v)}]));
    hit.addEventListener('pointerleave', () => hideTip(host));
  });
}

function hbars(id, items, fmt, opts = {}) {
  const host = document.getElementById(id); host.replaceChildren();
  const W = host.clientWidth, row = 26, bw = 14, m = {t: 4, r: 64, b: 4, l: 120};
  const H = m.t + m.b + row * items.length;
  const vals = items.map(i => i.value ?? 0), lo = Math.min(0, ...vals), hi = Math.max(0, ...vals, opts.max || 0) || 1;
  const pad = lo < 0 ? 56 : 0;  // spazio per le etichette dei valori negativi
  const X = v => m.l + pad + (v - lo) / (hi - lo) * (W - m.l - m.r - pad);
  const svg = el('svg', {width: W, height: H, role: 'img', 'aria-label': host.previousElementSibling.textContent}, host);
  if (opts.limit) el('line', {x1: X(opts.limit), x2: X(opts.limit), y1: 0, y2: H, stroke: 'var(--axis)', 'stroke-width': 1}, svg);
  el('line', {x1: X(0), x2: X(0), y1: 0, y2: H, stroke: 'var(--axis)', 'stroke-width': 1}, svg);
  items.forEach((it, k) => {
    const yc = m.t + row * k + row / 2, y = yc - bw / 2;
    txt(svg, m.l - 10, yc + 4, it.label, {'text-anchor': 'end', class: 'val'});
    if (it.value == null) { txt(svg, X(0) + 6, yc + 4, 'nessuno'); return; }
    const x0 = X(0), x1 = X(it.value), w = Math.abs(x1 - x0), r = Math.min(4, w, bw / 2);
    const color = opts.diverging ? (it.value >= 0 ? 'var(--pos)' : 'var(--neg)') : 'var(--series-1)';
    if (w > 0.5) {
      const d = it.value >= 0 ? `M${x0},${y}H${x1 - r}Q${x1},${y} ${x1},${y + r}V${y + bw - r}Q${x1},${y + bw} ${x1 - r},${y + bw}H${x0}Z`
                              : `M${x0},${y}H${x1 + r}Q${x1},${y} ${x1},${y + r}V${y + bw - r}Q${x1},${y + bw} ${x1 + r},${y + bw}H${x0}Z`;
      el('path', {d, fill: color}, svg);
    }
    txt(svg, it.value >= 0 ? Math.max(x0, x1) + 6 : Math.min(x0, x1) - 6, yc + 4, fmt(it.value), {class: 'val', 'text-anchor': it.value >= 0 ? 'start' : 'end'});
    const hit = el('rect', {x: 0, y: yc - row / 2, width: W, height: row, fill: 'transparent'}, svg);
    hit.addEventListener('pointermove', ev => { const r = host.getBoundingClientRect(); showTip(host, ev.clientX - r.left, ev.clientY - r.top, it.label, [{value: fmt(it.value)}].concat(it.extra ? [{value: it.extra}] : [])); });
    hit.addEventListener('pointerleave', () => hideTip(host));
  });
}

function tiles() {
  const last = S[S.length - 1], host = document.getElementById('tiles');
  const vs = last.benchRet == null ? null : last.ret - last.benchRet;
  const minDD = Math.min(...S.map(s => s.drawdown));
  const data = [
    {label: 'Valore del conto', value: fmtUsd(last.equity), delta: `oggi ${fmtSUsd(last.change)}`, cls: last.change >= 0 ? 'up' : 'down', hero: true},
    {label: "Guadagno dall'inizio", value: fmtSUsd(last.gain), delta: `${fmtPct(last.ret)} dal ${dlab(D.start)}`, cls: last.gain >= 0 ? 'up' : 'down'},
    {label: 'Rispetto al mercato', value: vs == null ? 'n/d' : fmtPct(+vs.toFixed(2)), delta: `S&P 500 ${fmtPct(last.benchRet ?? 0)} nello stesso periodo`, cls: vs >= 0 ? 'up' : 'down'},
    {label: 'Calo dal massimo', value: fmtPct(last.drawdown), delta: `peggiore finora ${fmtPct(minDD)}`, cls: ''},
  ];
  for (const t of data) {
    const d = document.createElement('div'); d.className = 'tile' + (t.hero ? ' hero' : '');
    for (const [c, v] of [['label', t.label], ['value', t.value], ['delta', t.delta]]) { const e = document.createElement('div'); e.className = c; e.textContent = v; if (c === 'delta' && t.cls) e.classList.add(t.cls); d.appendChild(e); }
    host.appendChild(d);
  }
  document.getElementById('sub').textContent = `Aggiornato ${D.generated} · ${S.length} sedute dal ${dlab(D.start)}/${D.start.slice(0, 4)} · posizioni al ${dlab(D.snapshotDate)}`;
}

function table() {
  const t = document.getElementById('tbl'), head = ['Data', 'Valore', 'Variazione', 'Guadagno', 'Rendimento', 'S&P 500', 'Calo dal max'];
  const tr = document.createElement('tr'); for (const h of head) { const th = document.createElement('th'); th.textContent = h; tr.appendChild(th); } t.appendChild(tr);
  for (const s of S.slice().reverse()) {
    const r = document.createElement('tr');
    for (const v of [s.date, fmtUsd(s.equity), fmtSUsd(s.change), fmtSUsd(s.gain), fmtPct(s.ret), s.benchRet == null ? 'n/d' : fmtPct(s.benchRet), fmtPct(s.drawdown)]) { const td = document.createElement('td'); td.textContent = v; r.appendChild(td); }
    t.appendChild(r);
  }
}

function draw() {
  const css = getComputedStyle(document.querySelector('.viz-root')), c1 = css.getPropertyValue('--series-1').trim(), c2 = css.getPropertyValue('--series-2').trim();
  lineChart('c-gain', [{name: 'Guadagno', values: S.map(s => s.gain), color: c1}], fmtSUsd, {area: true});
  columns('c-change', S.map(s => s.change), fmtSUsd);
  lineChart('c-ret', [{name: 'Conto', values: S.map(s => s.ret), color: c1}, {name: D.bench, values: S.map(s => s.benchRet), color: c2}], fmtPct);
  lineChart('c-dd', [{name: 'Calo dal massimo', values: S.map(s => s.drawdown), color: c1}], fmtPct, {area: true});
  const P = D.positions.slice();
  hbars('c-pnl', P.slice().sort((a, b) => b.pnlPct - a.pnlPct).map(p => ({label: p.symbol, value: p.pnlPct, extra: fmtUsd(p.value)})), fmtPct, {diverging: true});
  hbars('c-theme', D.themes.map(t => ({label: t.label, value: t.value})), fmtP);
  hbars('c-weight', P.slice().sort((a, b) => b.weight - a.weight).map(p => ({label: p.symbol, value: p.weight, extra: fmtUsd(p.value)})), fmtP, {limit: 25, max: 25});
  hbars('c-sl', P.slice().sort((a, b) => (a.slDist ?? 99) - (b.slDist ?? 99)).map(p => ({label: p.symbol, value: p.slDist})), fmtP);
}
tiles(); table(); draw();
let rt; addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(draw, 150); });
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', draw);
</script>
</div></body></html>
"""
