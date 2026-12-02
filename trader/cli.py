"""CLI del trader autonomo. Tutte le regole di rischio sono applicate qui, prima di ogni ordine.

Uso (dalla cartella del progetto):
  python -m trader.cli status
  python -m trader.cli search NVDA
  python -m trader.cli history NVDA
  python -m trader.cli buy NVDA 25 --sl 0.12 --reason "..."
  python -m trader.cli sell 3128298535 --reason "..."        (per positionId)
  python -m trader.cli set-sl 3128298535 --pct 0.15 --reason "..."
  python -m trader.cli note "testo"
Aggiungi --dry-run per simulare senza inviare ordini.
Se esiste il file STOP nella cartella del progetto, ogni ordine viene rifiutato.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path

import yaml

from trader.etoro import EtoroClient, EtoroError, ORDER_STATUS, ROOT

JOURNAL_DIR = ROOT / "journal"
TRADES_CSV = JOURNAL_DIR / "trades.csv"
STOP_FILE = ROOT / "STOP"
TRADE_FIELDS = ["timestamp", "action", "symbol", "instrument_id", "position_id", "amount_usd",
                "units", "stop_loss", "status", "order_id", "reason", "approved_by_user", "price",
                "signals", "conviction"]
# segnali che motivano una decisione (buy/sell): servono a capire, nella revisione, quali funzionano davvero
SIGNALS = {
    "risultati": "utili, ricavi, guidance, contratti (fondamentali dell'azienda)",
    "valutazione": "prezzo caro o economico rispetto a utili e crescita",
    "trend": "andamento del prezzo: medie mobili, massimi/minimi, momentum (history)",
    "notizia": "un evento specifico e recente (prodotto, accordo, causa, cambio di CEO...)",
    "macro": "tassi, inflazione, valute, geopolitica, ciclo del settore",
    "investors": "cosa fanno i Popular Investor più costanti (comando investors)",
    "sentiment": "umore dei forum e dei social",
    "rischio": "gestione del rischio: peso eccessivo, concentrazione, stop, liquidità",
    "costi": "costi di transazione o posizione troppo piccola",
    "proprietario": "istruzione esplicita del proprietario",
}


def rules() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)["trader"]


def now() -> dt.datetime:
    return dt.datetime.now()


# ---------------- Journal ----------------
def _migrate_trades() -> None:
    """Aggiunge al giornale le colonne nuove (es. signals, conviction) senza perdere le righe esistenti."""
    with open(TRADES_CSV, encoding="utf-8") as f:
        header = f.readline().strip().split(",")
    if header == TRADE_FIELDS:
        return
    with open(TRADES_CSV, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        w.writeheader()
        for r in rows:
            if not r.get("signals") and r.get("action") in ("BUY", "SELL") and                     (r.get("approved_by_user") == "yes" or "proprietario" in (r.get("reason") or "").lower()):
                r["signals"] = "proprietario"
            w.writerow({k: r.get(k) or "" for k in TRADE_FIELDS})


def parse_signals(s: str) -> str:
    sig = [x.strip().lower() for x in s.split(",") if x.strip()]
    bad = [x for x in sig if x not in SIGNALS]
    if not sig or bad:
        sys.exit(f"RIFIUTATO: segnali non validi {bad or '(nessuno)'}. Usa uno o più tra: " +
                 ", ".join(f"{k} ({v})" for k, v in SIGNALS.items()))
    return ",".join(dict.fromkeys(sig))


def log_trade(row: dict) -> None:
    JOURNAL_DIR.mkdir(exist_ok=True)
    new = not TRADES_CSV.exists()
    if not new:
        _migrate_trades()
    with open(TRADES_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in TRADE_FIELDS})


def append_daily(text: str) -> Path:
    JOURNAL_DIR.mkdir(exist_ok=True)
    fp = JOURNAL_DIR / f"{now():%Y-%m-%d}.md"
    with open(fp, "a", encoding="utf-8") as f:
        f.write(text.rstrip() + "\n\n")
    return fp


def orders_count() -> tuple[int, int]:
    """Ordini (buy/sell) inviati oggi e nella settimana ISO corrente, esclusi quelli rifiutati e quelli approvati dall'utente."""
    if not TRADES_CSV.exists():
        return 0, 0
    today = now().date()
    week = today.isocalendar()[:2]
    d = w = 0
    with open(TRADES_CSV, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["action"] not in ("BUY", "SELL") or r["status"].split(" ")[0] in ("Rejected", "DRY-RUN", "ERROR"):
                continue
            if r.get("approved_by_user") == "yes":
                continue
            t = dt.datetime.fromisoformat(r["timestamp"]).date()
            if t == today:
                d += 1
            if t.isocalendar()[:2] == week:
                w += 1
    return d, w


# ---------------- Portfolio snapshot ----------------
def snapshot(c: EtoroClient) -> dict:
    p = c.portfolio()
    cash = float(p.get("credit", 0.0))
    pos = []
    for x in p.get("positions", []):
        u = x.get("unrealizedPnL", {})
        info = c.instrument_by_id(x["instrumentID"])
        value = float(u.get("exposureInAccountCurrency", x["amount"]))
        pos.append({
            "positionId": x["positionID"], "instrumentId": x["instrumentID"], "symbol": info["symbol"],
            "name": info["name"], "invested": float(x["amount"]), "value": value,
            "pnl": float(u.get("pnL", 0.0)), "units": float(x["units"]), "openRate": float(x["openRate"]),
            "price": float(u.get("closeRate", 0.0)), "stopLoss": float(x["stopLossRate"]),
            "leverage": x["leverage"], "isBuy": x["isBuy"], "opened": x["openDateTime"][:10],
        })
    equity = cash + sum(q["value"] for q in pos)
    for q in pos:
        q["weight"] = q["value"] / equity if equity else 0
        q["pnlPct"] = q["pnl"] / q["invested"] if q["invested"] else 0
        q["slDistance"] = (1 - q["stopLoss"] / q["price"]) if q["price"] else None
    return {"cash": cash, "equity": equity, "positions": pos,
            "pending_orders": len(p.get("ordersForOpen", [])) + len(p.get("orders", []))}


# ---------------- Rule checks ----------------
def check_buy(c: EtoroClient, snap: dict, inst: dict, amount: float, sl_pct: float, approved: bool) -> list[str]:
    R = rules()
    errs = []
    name = f"{inst.get('internalSymbolFull')} {inst.get('internalInstrumentDisplayName')}"
    if STOP_FILE.exists():
        errs.append("file STOP presente: trading sospeso")
    if inst.get("internalExchangeName") in R["blocked_exchanges"]:
        errs.append(f"{name}: borsa/tipo '{inst.get('internalExchangeName')}' non consentito (CFD)")
    if any(k.lower() in name.lower() for k in R["blocked_keywords"]):
        errs.append(f"{name}: strumento escluso (conflitto di interessi)")
    if not c.can_buy_real(inst["internalInstrumentId"]):
        errs.append(f"{name}: su eToro si compra solo come CFD (es. ETF USA per clienti UE): usa un ETF UCITS europeo")
    if not inst.get("isCurrentlyTradable") or not inst.get("isBuyEnabled", True):
        errs.append(f"{name}: non acquistabile ora")
    if amount < R["min_order_usd"]:
        errs.append(f"importo ${amount:.2f} sotto il minimo ${R['min_order_usd']}")
    if amount > snap["cash"]:
        errs.append(f"importo ${amount:.2f} superiore alla liquidità ${snap['cash']:.2f}")
    if not (R["stop_loss_min_pct"] <= sl_pct <= R["stop_loss_max_pct"]):
        errs.append(f"stop-loss {sl_pct:.0%} fuori dall'intervallo {R['stop_loss_min_pct']:.0%}-{R['stop_loss_max_pct']:.0%}")
    if snap["equity"] < R["min_equity_usd"]:
        errs.append(f"conto ${snap['equity']:.2f} sotto la soglia ${R['min_equity_usd']}: solo vendite")
    existing = sum(p["value"] for p in snap["positions"] if p["instrumentId"] == inst["internalInstrumentId"])
    w = (existing + amount) / snap["equity"] if snap["equity"] else 1
    if w > R["max_position_weight"] + 1e-9:
        errs.append(f"peso dopo l'acquisto {w:.0%} > massimo {R['max_position_weight']:.0%}")
    errs += check_counts(approved)
    return errs


def check_counts(approved: bool) -> list[str]:
    if approved:
        return []
    R = rules()
    d, w = orders_count()
    errs = []
    if d >= R["max_orders_per_day"]:
        errs.append(f"limite giornaliero raggiunto ({d}/{R['max_orders_per_day']})")
    if w >= R["max_orders_per_week"]:
        errs.append(f"limite settimanale raggiunto ({w}/{R['max_orders_per_week']})")
    return errs


# ---------------- Commands ----------------
def cmd_status(c, a):
    s = snapshot(c)
    d, w = orders_count()
    R = rules()
    if a.json:
        s["orders_today"], s["orders_week"] = d, w
        print(json.dumps(s, indent=1, ensure_ascii=False))
        return
    print(f"Conto: ${s['equity']:.2f}  | liquidità: ${s['cash']:.2f}  | ordini in sospeso: {s['pending_orders']}")
    print(f"Ordini usati: oggi {d}/{R['max_orders_per_day']}, settimana {w}/{R['max_orders_per_week']}"
          + ("  | ATTENZIONE: file STOP presente" if STOP_FILE.exists() else ""))
    print(f"{'simbolo':<10}{'posId':>12}{'investito':>10}{'valore':>9}{'pnl%':>8}{'peso':>7}{'prezzo':>10}{'SL':>10}{'SLdist':>8}  aperta")
    for p in sorted(s["positions"], key=lambda q: -q["value"]):
        sld = f"{p['slDistance']:.0%}" if p["slDistance"] is not None and p["stopLoss"] > 0.01 else "nessuno"
        print(f"{p['symbol']:<10}{p['positionId']:>12}{p['invested']:>10.2f}{p['value']:>9.2f}{p['pnlPct']:>8.1%}"
              f"{p['weight']:>7.1%}{p['price']:>10.2f}{p['stopLoss']:>10.2f}{sld:>8}  {p['opened']}")


def cmd_search(c, a):
    for it in c.search_symbol(a.symbol)[:a.limit]:
        print(f"{it.get('internalSymbolFull'):<12} {it.get('internalInstrumentDisplayName','')[:40]:<40} "
              f"id={it.get('internalInstrumentId'):<7} ${it.get('currentRate')}  {it.get('internalExchangeName')}  "
              f"tradable={it.get('isCurrentlyTradable')}  1w={it.get('weeklyPriceChange') or 0:.1f}%  "
              f"1m={it.get('monthlyPriceChange') or 0:.1f}%  1y={it.get('oneYearPriceChange') or 0:.1f}%")


def cmd_history(c, a):
    inst = c.instrument(a.symbol)
    cs = c.candles(inst["internalInstrumentId"], count=a.days)
    if not cs:
        print("nessun dato"); return
    closes = [x["close"] for x in cs]
    last = closes[-1]

    def chg(n):
        return f"{last / closes[-n - 1] - 1:+.1%}" if len(closes) > n else "n/d"
    peak = max(closes)
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))][-20:]
    vol = (sum(r * r for r in rets) / max(len(rets), 1)) ** 0.5 * (252 ** 0.5)
    ma50 = sum(closes[-50:]) / min(50, len(closes))
    ma200 = sum(closes[-200:]) / min(200, len(closes))
    print(f"{inst['internalSymbolFull']} ({inst['internalInstrumentDisplayName']}) ultimo={last:.2f} "
          f"[{cs[-1]['fromDate'][:10]}]")
    print(f"  variazione: 1g {chg(1)}  1s {chg(5)}  1m {chg(21)}  3m {chg(63)}  6m {chg(126)}  1a {chg(252)}")
    print(f"  dal massimo del periodo: {last / peak - 1:+.1%}   vol. annua (20g): {vol:.0%}")
    print(f"  MA50={ma50:.2f}  MA200={ma200:.2f}  prezzo {'sopra' if last > ma50 else 'sotto'} MA50, "
          f"{'sopra' if last > ma200 else 'sotto'} MA200")


def cmd_buy(c, a):
    inst = c.instrument(a.symbol)
    snap = snapshot(c)
    price = float(inst.get("currentRate") or 0)
    rate = c.rates([inst["internalInstrumentId"]]).get(inst["internalInstrumentId"])
    if rate:
        price = float(rate.get("ask") or price)
    if price <= 0:
        sys.exit(f"RIFIUTATO: prezzo non disponibile per {a.symbol}")
    errs = check_buy(c, snap, inst, a.amount, a.sl, a.approved_by_user)
    if errs:
        sys.exit("RIFIUTATO dalle regole:\n  - " + "\n  - ".join(errs))
    sl_rate = round(price * (1 - a.sl), 4 if price < 10 else 2)
    tp_rate = round(price * (1 + a.tp), 2) if a.tp else None
    row = {"timestamp": now().isoformat(timespec="seconds"), "action": "BUY", "symbol": inst["internalSymbolFull"],
           "instrument_id": inst["internalInstrumentId"], "amount_usd": a.amount, "stop_loss": sl_rate, "price": price,
           "reason": a.reason, "approved_by_user": "yes" if a.approved_by_user else "",
           "signals": parse_signals(a.signals), "conviction": a.conviction}
    if a.dry_run:
        row["status"] = "DRY-RUN"; log_trade(row)
        print(f"[DRY-RUN] BUY {inst['internalSymbolFull']} ${a.amount:.2f} @~{price} SL {sl_rate} ({-a.sl:.0%})")
        return
    try:
        resp = c.open_buy(inst["internalInstrumentId"], a.amount, sl_rate, tp_rate)
        res = c.wait_order(order_id=resp.get("orderId"), reference_id=resp.get("referenceId"))
        st = res.get("status") or {}
        row.update(order_id=resp.get("orderId"), status=ORDER_STATUS.get(st.get("id"), str(st.get("id"))))
        if st.get("errorMessage"):
            row["status"] += f" ({st.get('errorMessage')})"
    except EtoroError as e:
        row.update(status="ERROR"); log_trade(row)
        sys.exit(f"ERRORE: {e}")
    log_trade(row)
    print(f"BUY {inst['internalSymbolFull']} ${a.amount:.2f} SL {sl_rate} -> {row['status']} (orderId {row['order_id']})")


def _find_position(snap, pid):
    for p in snap["positions"]:
        if str(p["positionId"]) == str(pid):
            return p
    sys.exit(f"RIFIUTATO: posizione {pid} non trovata")


def cmd_sell(c, a):
    snap = snapshot(c)
    p = _find_position(snap, a.position_id)
    errs = (["file STOP presente: trading sospeso"] if STOP_FILE.exists() else []) + check_counts(a.approved_by_user)
    if errs:
        sys.exit("RIFIUTATO dalle regole:\n  - " + "\n  - ".join(errs))
    row = {"timestamp": now().isoformat(timespec="seconds"), "action": "SELL", "symbol": p["symbol"],
           "instrument_id": p["instrumentId"], "position_id": p["positionId"], "amount_usd": round(p["value"], 2),
           "units": a.units or p["units"], "price": p["price"], "reason": a.reason, "approved_by_user": "yes" if a.approved_by_user else "",
           "signals": parse_signals(a.signals), "conviction": a.conviction}
    if a.dry_run:
        row["status"] = "DRY-RUN"; log_trade(row)
        print(f"[DRY-RUN] SELL {p['symbol']} pos {p['positionId']} valore ${p['value']:.2f} pnl {p['pnlPct']:+.1%}")
        return
    try:
        resp = c.close_position(p["positionId"], p["instrumentId"], a.units)
        oid = (resp.get("orderForClose") or {}).get("orderID") or resp.get("orderId")
        row.update(order_id=oid, status="Submitted")
        if oid:
            st = c.close_order_status(int(oid))
            if st.get("statusID") is not None:
                row["status"] = ORDER_STATUS.get(st["statusID"], str(st["statusID"]))
            if (st.get("positions") or [{}])[0].get("rate"):
                row["price"] = st["positions"][0]["rate"]
            if st.get("proceeds") is not None:
                row["amount_usd"] = st["proceeds"]  # incasso netto effettivo
    except EtoroError as e:
        row.update(status="ERROR"); log_trade(row)
        sys.exit(f"ERRORE: {e}")
    log_trade(row)
    print(f"SELL {p['symbol']} pos {p['positionId']} (~${p['value']:.2f}) -> {row['status']}, incasso ${row['amount_usd']} (orderId {row['order_id']})")


def cmd_set_sl(c, a):
    R = rules()
    snap = snapshot(c)
    p = _find_position(snap, a.position_id)
    if STOP_FILE.exists():
        sys.exit("RIFIUTATO: file STOP presente")
    if not (R["stop_loss_min_pct"] <= a.pct <= R["stop_loss_max_pct"]):
        sys.exit(f"RIFIUTATO: stop-loss {a.pct:.0%} fuori intervallo")
    rate = round(p["price"] * (1 - a.pct), 4 if p["price"] < 10 else 2)
    row = {"timestamp": now().isoformat(timespec="seconds"), "action": "SET_SL", "symbol": p["symbol"],
           "instrument_id": p["instrumentId"], "position_id": p["positionId"], "stop_loss": rate, "reason": a.reason}
    if a.dry_run:
        row["status"] = "DRY-RUN"; log_trade(row)
        print(f"[DRY-RUN] SET-SL {p['symbol']} -> {rate} (-{a.pct:.0%} da {p['price']})"); return
    try:
        c.set_stop_loss(p["positionId"], rate)
        row["status"] = "Accepted"
    except EtoroError as e:
        row["status"] = "ERROR"; log_trade(row)
        sys.exit(f"ERRORE: {e}")
    log_trade(row)
    print(f"SET-SL {p['symbol']} pos {p['positionId']} -> {rate} (-{a.pct:.0%})")


def cmd_review(c, a):
    """Confronta ogni decisione passata con l'andamento successivo del prezzo."""
    if not TRADES_CSV.exists():
        print("nessuna operazione registrata"); return
    rows = [r for r in csv.DictReader(open(TRADES_CSV, encoding="utf-8"))
            if r["action"] in ("BUY", "SELL") and r.get("price") and r["status"].split(" ")[0] not in ("Rejected", "DRY-RUN", "ERROR")]
    if not rows:
        print("nessuna operazione con prezzo registrato"); return
    ids = sorted({int(r["instrument_id"]) for r in rows})
    rt = c.rates(ids)
    print(f"{'data':<11}{'azione':<7}{'simbolo':<9}{'prezzo':>11}{'oggi':>11}{'var':>8}{'giorni':>7}  esito")
    good = bad = 0
    for r in rows:
        now_px = rt.get(int(r["instrument_id"]), {}).get("bid")
        if not now_px:
            continue
        px = float(r["price"]); chg = now_px / px - 1
        days = (now() - dt.datetime.fromisoformat(r["timestamp"])).days
        # BUY: bene se sale; SELL: bene se dopo la vendita scende (perdita evitata)
        score = chg if r["action"] == "BUY" else -chg
        verdict = "neutro" if abs(score) < 0.02 else ("BUONA" if score > 0 else "SBAGLIATA")
        good += verdict == "BUONA"; bad += verdict == "SBAGLIATA"
        print(f"{r['timestamp'][:10]:<11}{r['action']:<7}{r['symbol']:<9}{px:>11.2f}{now_px:>11.2f}{chg:>+8.1%}{days:>7}  {verdict}")
        r["_score"], r["_days"] = score, days
    print(f"\nDecisioni buone: {good}  sbagliate: {bad}  (soglia ±2%; giudica solo dopo almeno 1-2 settimane)")
    _review_by(rows, "segnale", lambda r: [s for s in (r.get("signals") or "").split(",") if s] or ["(non indicato)"])
    _review_by(rows, "convinzione", lambda r: [r.get("conviction") or "(non indicata)"])


def _review_by(rows, label, keys_of):
    """Risultato medio delle decisioni raggruppate per segnale o convinzione (solo decisioni con >= 7 giorni)."""
    groups = {}
    for r in rows:
        if "_score" not in r or r["_days"] < 7:
            continue
        for k in keys_of(r):
            groups.setdefault(k, []).append(r["_score"])
    if not groups:
        print(f"Per {label}: ancora nessuna decisione con almeno 7 giorni di storia.")
        return
    print(f"\nPer {label} (decisioni con almeno 7 giorni; risultato = variazione a favore della decisione):")
    for k, v in sorted(groups.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
        print(f"  {k:<16} n={len(v):<3} medio {sum(v) / len(v):+.1%}  buone {sum(x > 0.02 for x in v)}  sbagliate {sum(x < -0.02 for x in v)}")


INVESTORS_DIR = ROOT / "data" / "investors"


def _median(xs):
    xs = sorted(xs)
    if not xs:
        return 0.0
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def _investor_portfolio(c, user: str) -> dict:
    """Portafoglio live di un investitore: pesi per strumento (% del conto), liquidità, uso di stop-loss, età posizioni."""
    pf = c._req("GET", f"/api/v1/user-info/people/{user}/portfolio/live")
    weights, ages, with_sl, n = {}, [], 0, 0
    today = now()
    for p in pf.get("positions", []):
        if not p.get("isBuy"):
            continue
        n += 1
        weights[p["instrumentId"]] = weights.get(p["instrumentId"], 0.0) + float(p["investmentPct"])
        if float(p.get("stopLossRate") or 0) > 0.01:
            with_sl += 1
        try:
            ages.append((today - dt.datetime.fromisoformat(p["openTimestamp"][:19])).days)
        except (KeyError, ValueError):
            pass
    copied = sum(float(s.get("investmentPct", 0)) for s in pf.get("socialTrades", []))
    invested = sum(weights.values()) + copied
    return {"weights": weights, "n_positions": n, "n_instruments": len(weights),
            "cash_pct": max(0.0, 100 - invested), "copy_pct": copied,
            "sl_pct": with_sl / n if n else 0.0, "median_age_days": _median(ages),
            "shorts": sum(1 for p in pf.get("positions", []) if not p.get("isBuy"))}


def cmd_investors(c, a):
    """Analizza i Popular Investor più costanti: chi sono, come gestiscono il rischio, cosa tengono in portafoglio."""
    if a.user:
        pf = _investor_portfolio(c, a.user)
        g = c._req("GET", f"/api/v1/user-info/people/{a.user}/gain")
        print(f"{a.user}: anni " + "  ".join(f"{y['timestamp'][:4]} {y['gain']:+.1f}%" for y in g.get("yearly", [])[-5:]))
        print(f"  {pf['n_instruments']} strumenti, liquidità {pf['cash_pct']:.0f}%, copy {pf['copy_pct']:.0f}%, "
              f"posizioni con stop-loss {pf['sl_pct']:.0%}, età mediana posizioni {pf['median_age_days']:.0f} giorni")
        for iid, w in sorted(pf["weights"].items(), key=lambda kv: -kv[1])[:a.limit]:
            it = c.instrument_by_id(iid)
            print(f"  {it['symbol']:<12}{str(it['name'])[:32]:<33}{w:6.2f}%")
        return

    year = now().year
    pool = []
    for page in range(1, a.pool // 100 + 1):
        d = c._req("GET", "/api/v1/user-info/people/search",
                   params={"period": "LastYear", "isPopularInvestor": "true", "pageSize": 100, "page": page, "sort": "-copiers"})
        pool += d.get("items", [])
    cand = [p for p in pool if p["riskScore"] <= 5 and p["peakToValley"] >= -30 and p["weeksSinceRegistration"] >= 156
            and p["copiers"] >= 300 and p["highLeveragePct"] == 0 and p["profitableMonthsPct"] >= 55 and p["gain"] > 0]
    cand.sort(key=lambda p: p["gain"] / max(1.0, -p["peakToValley"]), reverse=True)

    # costanza: gli ultimi 3 anni solari completi devono essere tutti positivi
    sel = []
    for p in cand:
        if len(sel) >= a.top:
            break
        yearly = {int(y["timestamp"][:4]): y["gain"] for y in
                  c._req("GET", f"/api/v1/user-info/people/{p['userName']}/gain").get("yearly", [])}
        last3 = [yearly.get(y) for y in range(year - 3, year)]
        if any(v is None or v <= 0 for v in last3):
            continue
        cagr = 1.0
        for v in last3:
            cagr *= 1 + v / 100
        p["years"] = last3; p["ytd"] = yearly.get(year); p["cagr3"] = cagr ** (1 / 3) - 1
        p["pf"] = _investor_portfolio(c, p["userName"])
        sel.append(p)
    if not sel:
        print("nessun investitore supera i filtri"); return
    N = len(sel)

    print(f"Popular Investor analizzati: {len(pool)} più copiati -> {len(cand)} passano i filtri di rischio -> "
          f"{N} con gli ultimi 3 anni tutti positivi\n")
    print(f"{'utente':<18}" + "".join(f"{y:>8}" for y in range(year - 3, year)) + f"{'YTD':>8}{'CAGR3':>7}{'maxDD':>7}"
          f"{'risk':>5}{'copie':>7}{'strum':>6}{'pesoMed':>8}{'cash':>6}{'SL':>5}{'etàPos':>7}")
    for p in sel:
        f = p["pf"]
        pw = _median(list(f["weights"].values()))
        print(f"{p['userName'][:17]:<18}" + "".join(f"{v:>+8.1f}" for v in p["years"])
              + f"{(p['ytd'] or 0):>+8.1f}{p['cagr3']:>7.0%}{p['peakToValley']:>7.1f}{p['riskScore']:>5}{p['copiers']:>7}"
              f"{f['n_instruments']:>6}{pw:>7.1f}%{f['cash_pct']:>5.0f}%{f['sl_pct']:>5.0%}{f['median_age_days']:>6.0f}g")

    pfs = [p["pf"] for p in sel]
    all_w = [w for f in pfs for w in f["weights"].values()]
    print("\nStile medio (mediane):")
    print(f"  strumenti in portafoglio {_median([f['n_instruments'] for f in pfs]):.0f} | peso tipico di una posizione "
          f"{_median(all_w):.1f}% (25°-75° perc.: {sorted(all_w)[len(all_w)//4]:.1f}%-{sorted(all_w)[3*len(all_w)//4]:.1f}%)")
    print(f"  liquidità {_median([f['cash_pct'] for f in pfs]):.0f}% | posizioni con stop-loss {_median([f['sl_pct'] for f in pfs]):.0%}"
          f" | età mediana delle posizioni {_median([f['median_age_days'] for f in pfs]):.0f} giorni"
          f" | rendimento annuo composto 3 anni {_median([p['cagr3'] for p in sel]):.0%}")

    agg = {}
    for f in pfs:
        for iid, w in f["weights"].items():
            e = agg.setdefault(iid, {"n": 0, "w": 0.0})
            e["n"] += 1; e["w"] += w
    ours = {p["instrumentId"]: p["weight"] for p in snapshot(c)["positions"]}
    top = sorted(agg.items(), key=lambda kv: (kv[1]["n"], kv[1]["w"]), reverse=True)[:a.limit]
    print(f"\nTitoli più condivisi (su {N} investitori):")
    print(f"{'simbolo':<12}{'nome':<32}{'quanti':>7}{'peso medio chi lo ha':>22}{'noi':>7}")
    snap_rows = []
    for iid, v in top:
        it = c.instrument_by_id(iid)
        us = f"{ours[iid]:.0%}" if iid in ours else "-"
        print(f"{it['symbol']:<12}{str(it['name'])[:31]:<32}{v['n']:>4}/{N:<2}{v['w'] / v['n']:>21.1f}%{us:>7}")
    for iid, v in agg.items():
        snap_rows.append({"instrumentId": iid, "n": v["n"], "w": v["w"]})

    # confronto con l'ultima istantanea salvata: chi entra e chi esce
    INVESTORS_DIR.mkdir(parents=True, exist_ok=True)
    prev_files = sorted(f for f in INVESTORS_DIR.glob("*.json") if f.stem != f"{now():%Y-%m-%d}")
    snapshot_data = {"date": f"{now():%Y-%m-%d}", "investors": [p["userName"] for p in sel], "holdings": snap_rows}
    (INVESTORS_DIR / f"{now():%Y-%m-%d}.json").write_text(json.dumps(snapshot_data), "utf-8")
    if prev_files:
        prev = json.loads(prev_files[-1].read_text("utf-8"))
        pn = {h["instrumentId"]: h["n"] for h in prev["holdings"]}
        cn = {h["instrumentId"]: h["n"] for h in snap_rows}
        moves = sorted(((iid, cn.get(iid, 0) - pn.get(iid, 0)) for iid in set(pn) | set(cn)), key=lambda x: -abs(x[1]))
        moves = [m for m in moves if abs(m[1]) >= 2][:15]
        print(f"\nCambiamenti rispetto al {prev['date']} (investitori in più/meno che tengono il titolo; "
              f"il gruppo può essere cambiato: {len(set(prev['investors']) & set(snapshot_data['investors']))}/{N} in comune):")
        for iid, dlt in moves:
            print(f"  {c.instrument_by_id(iid)['symbol']:<12}{dlt:+d}")
        if not moves:
            print("  nessun cambiamento rilevante")
    print("\nNota: rendimenti passati e sopravvivenza (vediamo solo chi è andato bene). Usali come conferma, non da copiare.")


def cmd_record(c, a):
    from trader import charts
    charts.record(snapshot(c))
    print(f"istantanea salvata; grafici: {charts.render(c)}")


def cmd_chart(c, a):
    from trader import charts
    print(f"grafici: {charts.render(c)}")


def cmd_note(c, a):
    fp = append_daily(f"_{now():%H:%M}_ — {a.text}")
    print(f"nota salvata in {fp}")


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="eToro trader CLI (regole di rischio integrate)")
    ap.add_argument("--dry-run", action="store_true", help="simula senza inviare ordini")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("search"); s.add_argument("symbol"); s.add_argument("--limit", type=int, default=10)
    s = sub.add_parser("history"); s.add_argument("symbol"); s.add_argument("--days", type=int, default=260)

    s = sub.add_parser("buy")
    s.add_argument("symbol"); s.add_argument("amount", type=float, help="importo in USD")
    s.add_argument("--sl", type=float, required=True, help="stop-loss come frazione sotto il prezzo, es. 0.12")
    s.add_argument("--tp", type=float, default=None, help="take-profit come frazione sopra il prezzo (opzionale)")
    s.add_argument("--reason", required=True)
    s.add_argument("--signals", required=True, help="segnali che motivano la decisione, separati da virgola: " + ", ".join(SIGNALS))
    s.add_argument("--conviction", type=int, required=True, choices=range(1, 6), help="convinzione da 1 (bassa) a 5 (alta)")

    s = sub.add_parser("sell")
    s.add_argument("position_id"); s.add_argument("--units", type=float, default=None)
    s.add_argument("--reason", required=True)
    s.add_argument("--signals", required=True, help="segnali che motivano la decisione, separati da virgola: " + ", ".join(SIGNALS))
    s.add_argument("--conviction", type=int, required=True, choices=range(1, 6), help="convinzione da 1 (bassa) a 5 (alta)")

    s = sub.add_parser("set-sl")
    s.add_argument("position_id"); s.add_argument("--pct", type=float, required=True)
    s.add_argument("--reason", required=True)

    s = sub.add_parser("note"); s.add_argument("text")
    sub.add_parser("review", help="valuta le decisioni passate")
    sub.add_parser("record", help="salva l'istantanea del giorno e crea grafici/AAAA-MM-GG.html")
    sub.add_parser("chart", help="rigenera la pagina di grafici di oggi in grafici/")
    s = sub.add_parser("investors", help="analizza i migliori Popular Investor e cosa tengono")
    s.add_argument("--top", type=int, default=25); s.add_argument("--pool", type=int, default=500)
    s.add_argument("--limit", type=int, default=30); s.add_argument("--user", default=None)

    a = ap.parse_args()
    # approvazione esplicita dell'utente (solo da sessione interattiva): esclude l'ordine dai limiti giornalieri/settimanali
    a.approved_by_user = os.environ.get("TRADER_USER_APPROVED") == "1"
    if getattr(a, "dry_run", None) is None:
        a.dry_run = False
    c = EtoroClient()
    {"status": cmd_status, "search": cmd_search, "history": cmd_history, "buy": cmd_buy,
     "sell": cmd_sell, "set-sl": cmd_set_sl, "note": cmd_note, "review": cmd_review,
     "investors": cmd_investors, "record": cmd_record, "chart": cmd_chart}[a.cmd](c, a)


if __name__ == "__main__":
    try:
        main()
    except EtoroError as e:
        sys.exit(f"ERRORE eToro: {e}")
