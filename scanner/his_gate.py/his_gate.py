#!/usr/bin/env python3
"""Staged screener built on Ahmed Khaled's gate. NOT the daily output.

Writes a separate staged report (reports/his_gate_YYYYMMDD.md and .json) and never
touches STOCK_LIST, picks.json, or the live report. The live daily job keeps running
exactly as before until the owner approves this format.

His gate, with the price band he set at 10:34 PM ($1-$5 inclusive, overriding $2-15):
  1. price         $1.00 - $5.00 inclusive
  2. RVOL          >= 3x the 5-day average, capped at 20x (an illiquid name with a tiny
                   average must not top the list)
  3. liquidity     at least $2,000,000 traded that session
  4. direction     the name is UP on the day
  5. free float    1,000,000 <= float < 20,000,000 shares

Three groups are printed separately and are never mixed:
  MATCHES      - every condition above is verified, including a known float
  UNVERIFIED   - every condition except float, which the data source did not return;
                 labelled as unverified, never promoted into matches
  LEGACY       - the old ranked picks (price 0.30-5, RVOL >= 1.3), clearly labelled as
                 the previous method, shown for reference only

Conditions this cannot evaluate, and does not pretend to: a real catalyst, dilution or
secondary offering risk, repeated intraday alerts, borrow availability, and every entry
confirmation (VWAP, 9 EMA, Level 2, Time & Sales, spread, 5s pullback).
"""
import json, os, sys, time, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scan as legacy_scan

PRICE_MIN, PRICE_MAX = 1.00, 5.00
RELVOL_MIN, RELVOL_CAP = 3.0, 20.0
MIN_DOLLAR_VOL = 2_000_000
FLOAT_MIN, FLOAT_MAX = 1_000_000, 20_000_000
REPORTS = os.path.join(HERE, "..", "reports")

CANNOT_EVALUATE = [
    "a real catalyst (needs news or event classification, not price data)",
    "dilution or secondary offering risk (needs filings and share-count growth)",
    "repeated scanner alerts (needs several intraday runs, not one daily snapshot)",
    "short interest / zero-to-borrow (borrow availability is broker-side)",
    "entry confirmations: VWAP, 9 EMA, Level 2, Time & Sales, spread, 5s pullback",
]


def gate(rows, enrich=None):
    """Split rows into (matches, unverified, failed_counts).

    enrich(row) must fill float_shares / sector / market_cap. Without it, float is
    treated as unknown and every candidate lands in unverified.
    """
    matches, unverified = [], []
    failed = {"price": 0, "rvol": 0, "liquidity": 0, "not_up": 0, "float": 0}
    for r in rows:
        if not (PRICE_MIN <= r["close"] <= PRICE_MAX):
            failed["price"] += 1
            continue
        if not (RELVOL_MIN <= r["relvol"] <= RELVOL_CAP):
            failed["rvol"] += 1
            continue
        if r["dollar_vol"] < MIN_DOLLAR_VOL:
            failed["liquidity"] += 1
            continue
        if r["chg1_pct"] <= 0:
            failed["not_up"] += 1
            continue
        if enrich:
            enrich(r)
        fl = r.get("float_shares")
        if not isinstance(fl, (int, float)):
            r["float_status"] = "unverified"
            unverified.append(r)
            continue
        if FLOAT_MIN <= fl < FLOAT_MAX:
            r["float_status"] = "verified"
            matches.append(r)
        else:
            failed["float"] += 1
    matches.sort(key=lambda r: r["relvol"], reverse=True)
    unverified.sort(key=lambda r: r["relvol"], reverse=True)
    return matches, unverified, failed


def legacy_ranked(rows, top_n=3):
    """The previous method, unchanged: score = chg1 * max(relvol, .1) + .3 * chg5."""
    pool = [r for r in rows if r["relvol"] >= legacy_scan.RELVOL_MIN]
    if len(pool) < top_n:
        pool = list(rows)
    return sorted(pool, key=lambda r: r["score"], reverse=True)[:top_n]


def fmt_money(v):
    if not isinstance(v, (int, float)):
        return "غير متاح"
    if v >= 1e9:
        return f"{v/1e9:.2f}B"
    if v >= 1e6:
        return f"{v/1e6:.1f}M"
    return f"{v:,.0f}"


def fmt_float(v):
    if not isinstance(v, (int, float)):
        return "غير معروف"
    return f"{v/1e6:.1f}M" if v >= 1e6 else f"{v:,.0f}"


def render(day, matches, unverified, failed, legacy, screened, band):
    L = []
    L.append(f"# فلتر قواعد أحمد خالد — {day}")
    L.append("")
    L.append("> نسخة مرحلية للمراجعة. ليست تقرير اليوم المنشور، ولم تُغيّر مخرجات العمل اليومي.")
    L.append("")
    L.append(f"النطاق السعري: ${band[0]:.2f} – ${band[1]:.2f} | الأسهم التي دخلت الفحص: {screened}")
    L.append("")
    L.append("## المطابقات الكاملة")
    L.append("")
    if matches:
        L.append("| # | Ticker | Price | Chg% | RVOL | Dollar vol | Float | Sector |")
        L.append("|---|--------|-------|------|------|-----------|-------|--------|")
        for i, r in enumerate(matches, 1):
            L.append(f"| {i} | {r['ticker']} | {r['close']} | {r['chg1_pct']} | {r['relvol']} | "
                     f"{fmt_money(r['dollar_vol'])} | {fmt_float(r.get('float_shares'))} | {r.get('sector') or '—'} |")
    else:
        L.append("**لا يوجد أي سهم يطابق الشروط اليوم.** لا يُعرض أي بديل مكانها.")
    L.append("")
    L.append("## فحص غير مكتمل: الفلوت غير متاح")
    L.append("")
    if unverified:
        L.append("هذه الأسهم اجتازت السعر والحجم والاتجاه، لكن مصدر البيانات لم يُرجع الفلوت. لا تُعدّ مطابقة.")
        L.append("")
        for r in unverified[:10]:
            L.append(f"- {r['ticker']} — {r['close']} · RVOL {r['relvol']} · {fmt_money(r['dollar_vol'])}")
    else:
        L.append("لا يوجد.")
    L.append("")
    L.append("## الطريقة القديمة (للمقارنة فقط، ليست مطابقة لقواعده)")
    L.append("")
    if legacy:
        for r in legacy:
            L.append(f"- {r['ticker']} — {r['close']} · score {r.get('score')} · RVOL {r['relvol']}")
    else:
        L.append("لا يوجد.")
    L.append("")
    L.append("## ما لا يستطيع هذا الفلتر تقييمه")
    L.append("")
    for c in CANNOT_EVALUATE:
        L.append(f"- {c}")
    L.append("")
    L.append(f"المرشحون المستبعدون: سعر {failed['price']} · RVOL {failed['rvol']} · سيولة {failed['liquidity']} · "
             f"ليس صاعداً {failed['not_up']} · فلوت خارج النطاق {failed['float']}")
    L.append("")
    return "\n".join(L)


def run(rows, day=None, enrich=None, write=True):
    day = day or datetime.datetime.now().strftime("%Y%m%d")
    matches, unverified, failed = gate(rows, enrich=enrich)
    legacy = legacy_ranked(rows)
    text = render(day, matches, unverified, failed, legacy, len(rows), (PRICE_MIN, PRICE_MAX))
    data = {
        "date": day, "staged": True, "band": [PRICE_MIN, PRICE_MAX],
        "gate": {"rvol": [RELVOL_MIN, RELVOL_CAP], "min_dollar_vol": MIN_DOLLAR_VOL,
                 "float": [FLOAT_MIN, FLOAT_MAX], "up_today": True},
        "screened": len(rows),
        "matches": matches, "unverified": unverified, "legacy": legacy,
        "failed_counts": failed, "cannot_evaluate": CANNOT_EVALUATE,
    }
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        with open(os.path.join(REPORTS, f"his_gate_{day}.md"), "w") as f:
            f.write(text)
        with open(os.path.join(REPORTS, f"his_gate_{day}.json"), "w") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        print(f"staged: reports/his_gate_{day}.md")
    return text, data


def main():
    rows = legacy_scan.screen(legacy_scan.load_universe())

    def enrich(r):
        try:
            info = __import__("yfinance").Ticker(r["ticker"]).get_info() or {}
        except Exception as e:
            print(f"info failed {r['ticker']}: {e}")
            info = {}
        r["float_shares"] = info.get("floatShares")
        r["sector"] = info.get("sector") or ""
        r["market_cap"] = info.get("marketCap")

    text, data = run(rows, enrich=enrich)
    print(text)


if __name__ == "__main__":
    main()
