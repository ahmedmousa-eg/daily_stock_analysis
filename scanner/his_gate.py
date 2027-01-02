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
MOVE_MAX_PCT = 50.0        # a name that moved more than this is study-only
REPORTS = os.path.join(HERE, "..", "reports")

CANNOT_EVALUATE = [
    "a real catalyst (needs news or event classification, not price data)",
    "dilution or secondary offering risk (needs filings and share-count growth)",
    "repeated scanner alerts (needs several intraday runs, not one daily snapshot)",
    "short interest / zero-to-borrow (borrow availability is broker-side)",
    "entry confirmations: VWAP, 9 EMA, Level 2, Time & Sales, spread, 5s pullback",
]


# The rolling filter figures live in one place, written by journal.py after this
# step runs. This record only points at it: a copy here would always be one
# session behind, and a stale number is worse than none.
JOURNAL_ROLLING_FILE = "reports/journal_rolling.json"

SCREEN_LABEL = {"suitable": "مطابق للفلتر اليومي",
                "not suitable": "غير مطابق للفلتر اليومي"}

# A half day carries roughly half its usual volume, so RVOL and dollar volume
# bite harder and a low count is partly mechanical. Said once, driven by the
# session label in the record, and the thresholds are never touched.
EARLY_CLOSE_NOTE_AR = (
    "الجلسة التي فُحصت كانت نصف يوم (إغلاق 13:00 بتوقيت نيويورك)، فحجم التداول وRVOL فيها "
    "أقل من المعتاد، وبالتالي عدد أقل من الأسماء يستطيع تجاوز شرطي السيولة وRVOL مقارنة "
    "بجلسة كاملة، والشرطان نفساهما لم يتغيّرا.")


def early_close_note(label):
    """The half-day sentence when the screened session closed early, else None."""
    if isinstance(label, str) and label.startswith("early close"):
        return EARLY_CLOSE_NOTE_AR
    return None
SCREEN_NOTE = "للمتابعة فقط - المحفز والتخفيف والتأكيدات مش مفحوصة"


def _num(v):
    """True for a real number. bools, None and strings are not numbers here."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def dollar_volume(r):
    """Dollar volume traded: an explicit field when a row carries one, else close * volume.

    scan.py's candidate rows carry only ticker/close/chg1_pct/chg5_pct/relvol/volume/score,
    so the product is the normal path; the explicit field is for future rows.
    """
    for key in ("dollar_vol", "dollar_volume", "dollarVol"):
        if _num(r.get(key)):
            return float(r[key])
    if _num(r.get("close")) and _num(r.get("volume")):
        return float(r["close"]) * float(r["volume"])
    return None


def suitability(r, status):
    """A badge from the conditions the data can actually verify.

    Returns (label, reasons). It never claims to judge the trade; it judges
    whether the printed numbers support acting on the name at the open.
    """
    reasons = []
    ok = True
    if not (PRICE_MIN <= r.get("close", 0) <= PRICE_MAX):
        ok = False
        reasons.append("outside the $1-5 band")
    if r.get("moved_too_much"):
        ok = False
        reasons.append(f"moved {r.get('chg1_pct')}% in the session; study only")
    if r.get("float_status") == "unverified":
        ok = False
        reasons.append("float unverified")
    elif r.get("float_status") == "verified":
        reasons.append("float verified inside 1M-20M")
    if isinstance(r.get("relvol"), (int, float)):
        reasons.append(f"RVOL {r['relvol']}x")
    if isinstance(r.get("dollar_vol"), (int, float)):
        reasons.append(f"${r['dollar_vol']/1e6:.1f}M traded")
    if isinstance(r.get("chg1_pct"), (int, float)) and r["chg1_pct"] > 0:
        reasons.append(f"up {r['chg1_pct']}% on the day")
    reasons.append("catalyst, dilution and live entry checks are not in this data")
    label = "suitable" if ok else "not suitable"
    # the badge is a screen result, not a verdict: say so next to it
    r["screen_label"] = SCREEN_LABEL[label]
    r["screen_note"] = SCREEN_NOTE
    return label, reasons


def gate(rows, enrich=None):
    """Split rows into (matches, unverified, failed).

    failed carries the counts, plus a rejected list (every dropped name with the
    reason it was dropped) and a study_only list (moved more than MOVE_MAX_PCT).
    enrich(row) must fill float_shares / sector / market_cap.
    """
    matches, unverified = [], []
    rejected, study_only = [], []
    failed = {"price": 0, "rvol": 0, "liquidity": 0, "not_up": 0, "float": 0,
              "move": 0, "error": 0, "rejected": rejected, "study_only": study_only}

    def drop(r, reason, code):
        # A rejected row carries the numbers the decision will be tested on later:
        # the session's volume and dollar volume, and the float with its state.
        # A field is null only when the row was dropped before that number
        # existed - the float step runs after price, RVOL, liquidity and
        # direction, so an earlier drop leaves the float null and marked
        # "missing". Nothing is fetched or evaluated to fill these; a null says
        # "never tested here", not "tested and unknown".
        rejected.append({"ticker": r.get("ticker"), "close": r.get("close"),
                         "chg1_pct": r.get("chg1_pct"), "relvol": r.get("relvol"),
                         "volume": r.get("volume"),
                         "dollar_vol": r.get("dollar_vol"),
                         "float_shares": r.get("float_shares"),
                         "float_status": ("verified" if _num(r.get("float_shares"))
                                          else "missing"),
                         "reason": reason, "reason_code": code})

    for r in rows:
        try:
            _gate_row(r, matches, unverified, failed, drop, enrich)
        except Exception as e:
            # one unusable row must never kill the whole screen
            failed["error"] += 1
            drop(r, f"could not be evaluated ({type(e).__name__}: {e})", "error")
    matches.sort(key=lambda r: r["relvol"], reverse=True)
    unverified.sort(key=lambda r: r["relvol"], reverse=True)
    return matches, unverified, failed


def _gate_row(r, matches, unverified, failed, drop, enrich):
    """Evaluate one candidate row and file it. Assumes nothing about the row's keys."""
    r["dollar_vol"] = dollar_volume(r)
    for field in ("close", "chg1_pct", "relvol"):
        if not _num(r.get(field)):
            failed["error"] += 1
            drop(r, f"row carries no usable {field}", "bad_row")
            return
    if r["dollar_vol"] is None:
        failed["error"] += 1
        drop(r, "dollar volume unknown (row has no dollar_vol and no close/volume)", "bad_row")
        return

    if not (PRICE_MIN <= r["close"] <= PRICE_MAX):
        failed["price"] += 1
        drop(r, f"price ${r['close']} outside ${PRICE_MIN:.2f}-${PRICE_MAX:.2f}", "price")
        return
    if r["chg1_pct"] > MOVE_MAX_PCT:
        failed["move"] += 1
        r["moved_too_much"] = True
        failed["study_only"].append(r)
        # listed once, in the study-only section; not repeated in the rejected table
        return
    if not (RELVOL_MIN <= r["relvol"] <= RELVOL_CAP):
        failed["rvol"] += 1
        drop(r, f"RVOL {r['relvol']}x outside {RELVOL_MIN}-{RELVOL_CAP}x", "rvol")
        return
    if r["dollar_vol"] < MIN_DOLLAR_VOL:
        failed["liquidity"] += 1
        drop(r, f"only ${r['dollar_vol']/1e6:.2f}M traded", "liquidity")
        return
    if r["chg1_pct"] <= 0:
        failed["not_up"] += 1
        drop(r, f"down {r['chg1_pct']}% on the day", "not_up")
        return
    if enrich:
        try:
            enrich(r)
        except Exception as e:
            # a data-source hiccup makes the float unverified, it does not drop the name
            print(f"enrich failed {r.get('ticker')}: {e}")
    fl = r.get("float_shares")
    if not _num(fl):
        r["float_status"] = "unverified"
        r["suitability"], r["suitability_reasons"] = suitability(r, "unverified")
        unverified.append(r)
        return
    if FLOAT_MIN <= fl < FLOAT_MAX:
        r["float_status"] = "verified"
        r["suitability"], r["suitability_reasons"] = suitability(r, "verified")
        matches.append(r)
    else:
        failed["float"] += 1
        drop(r, f"float {fl/1e6:.1f}M outside 1M-20M", "float")


def legacy_ranked(rows, top_n=3):
    """The previous method, unchanged: score = chg1 * max(relvol, .1) + .3 * chg5."""
    pool = [r for r in rows if r["relvol"] >= legacy_scan.RELVOL_MIN]
    if len(pool) < top_n:
        pool = list(rows)
    return sorted(pool, key=lambda r: r.get("score", 0), reverse=True)[:top_n]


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


def render(day, matches, unverified, failed, legacy, screened, band, meta=None):
    L = []
    L.append(f"# فلتر قواعد أحمد خالد — {day}")
    L.append("")
    L.append("> نسخة مرحلية للمراجعة. ليست تقرير اليوم المنشور، ولم تُغيّر مخرجات العمل اليومي.")
    L.append("")
    L.append(f"النطاق السعري: ${band[0]:.2f} – ${band[1]:.2f} | الأسهم التي دخلت الفحص: {screened}")
    L.append("")
    meta = meta or {}
    if meta.get("session"):
        src = {"yahoo": "ياهو", "cnbc": "CNBC (احتياطي)"}.get(
            meta.get("session_source"), meta.get("session_source"))
        lab = f" — {meta['session_label']}" if meta.get("session_label") else ""
        L.append(f"جلسة الأرقام: {meta['session']} (المصدر: {src}){lab}")
        L.append("")
        if meta.get("session_stale"):
            L.append(f"> تحذير: أحدث جلسة في المصدر ({meta.get('feed_newest')}) بلا إغلاق، "
                     f"والأرقام أدناه من جلسة {meta['session']} وليست جلسة اليوم.")
            L.append("")
    if meta.get("early_close_note_ar"):
        L.append(f"> {meta['early_close_note_ar']}")
        L.append("")
    # سجل الفلتر لا يُكتب هنا: خطوة السجل تعمل بعد هذه الخطوة، فأي رقم نكتبه
    # الآن سيتخلّف جلسة كاملة. journal.py يكتبه في مكانه بعد التقييم.
    L.append("## مطابقات الفلتر")
    L.append("")
    L.append(f"> {SCREEN_NOTE}.")
    L.append("")
    if matches:
        L.append("| # | Ticker | Price | Chg% | RVOL | Dollar vol | Float | Sector | الحالة |")
        L.append("|---|--------|-------|------|------|-----------|-------|--------|--------|")
        for i, r in enumerate(matches, 1):
            L.append(f"| {i} | {r['ticker']} | {r['close']} | {r['chg1_pct']} | {r['relvol']} | "
                     f"{fmt_money(r['dollar_vol'])} | {fmt_float(r.get('float_shares'))} | {r.get('sector') or '—'} | "
                     f"{r.get('screen_label','')} |")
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
    L.append("## دراسة فقط: تحرك أكثر من 50% في الجلسة")
    L.append("")
    if failed.get("study_only"):
        L.append("هذه الأسماء تحركت أكثر من 50% في جلسة واحدة. لا تُعدّ مرشحة أبداً، تُعرض للدراسة فقط.")
        L.append("")
        for r in failed["study_only"][:10]:
            L.append(f"- {r['ticker']} — {r['close']} · {r['chg1_pct']}% · RVOL {r['relvol']}")
    else:
        L.append("لا يوجد.")
    L.append("")
    L.append("## المستبعدون، ولماذا")
    L.append("")
    if failed.get("rejected"):
        L.append("| Ticker | Price | Chg% | RVOL | سبب الاستبعاد |")
        L.append("|--------|-------|------|------|----------------|")
        for r in failed["rejected"][:25]:
            L.append(f"| {r['ticker']} | {r['close']} | {r['chg1_pct']} | {r['relvol']} | {r['reason']} |")
        if len(failed["rejected"]) > 25:
            L.append("")
            L.append(f"*(عُرض 25 من {len(failed['rejected'])}؛ القائمة الكاملة في ملف JSON)*")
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
    L.append(f"المرشحون المستبعدون: سعر {failed['price']} · تحرك أكثر من 50% {failed.get('move', 0)} · "
             f"RVOL {failed['rvol']} · سيولة {failed['liquidity']} · "
             f"ليس صاعداً {failed['not_up']} · فلوت خارج النطاق {failed['float']} · "
             f"صفوف غير قابلة للتقييم {failed.get('error', 0)}")
    L.append("")
    return "\n".join(L)


def run(rows, day=None, enrich=None, write=True, meta=None):
    day = day or datetime.datetime.now().strftime("%Y%m%d")
    matches, unverified, failed = gate(rows, enrich=enrich)
    legacy = legacy_ranked(rows)
    meta = dict(meta or {})
    meta["early_close_note_ar"] = early_close_note(meta.get("session_label"))
    text = render(day, matches, unverified, failed, legacy, len(rows),
                  (PRICE_MIN, PRICE_MAX), meta=meta)
    _now = datetime.datetime.utcnow()
    data = {
        "date": day, "staged": True, "band": [PRICE_MIN, PRICE_MAX],
        "generated_at_utc": _now.strftime("%Y-%m-%d %H:%M:%S"),
        "generated_at_cairo": (_now + datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M"),
        "gate": {"rvol": [RELVOL_MIN, RELVOL_CAP], "min_dollar_vol": MIN_DOLLAR_VOL,
                 "float": [FLOAT_MIN, FLOAT_MAX], "up_today": True},
        "screened": len(rows),
        "session": (meta or {}).get("session"),
        "session_label": (meta or {}).get("session_label"),
        "session_source": (meta or {}).get("session_source"),
        "session_stale": bool((meta or {}).get("session_stale")),
        "feed_newest": (meta or {}).get("feed_newest"),
        "matches": matches, "unverified": unverified, "legacy": legacy,
        "early_close_note_ar": meta.get("early_close_note_ar"),
        "journal_rolling_file": JOURNAL_ROLLING_FILE,
        "study_only": failed.get("study_only", []),
        "rejected": failed.get("rejected", []),
        "failed_counts": {k: v for k, v in failed.items()
                          if isinstance(v, int)},
        "cannot_evaluate": CANNOT_EVALUATE,
    }
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        with open(os.path.join(REPORTS, f"his_gate_{day}.md"), "w") as f:
            f.write(text)
        with open(os.path.join(REPORTS, f"his_gate_{day}.json"), "w") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        print(f"staged: reports/his_gate_{day}.md")
    return text, data


def load_candidates(day=None):
    """(rows, meta) from scan.py when it already ran today; otherwise screen afresh.

    meta carries the session the numbers came from, so a session that is older
    than the run date cannot pass for today's.
    """
    day = day or datetime.datetime.now().strftime("%Y%m%d")
    path = os.path.join(REPORTS, f"candidates_{day}.json")
    if os.path.exists(path):
        try:
            with open(path) as f:
                payload = json.load(f)
            meta = {k: payload.get(k) for k in
                    ("session", "session_source", "session_stale",
                     "feed_newest", "tickers_read", "session_coverage",
                     "market_closed", "skipped", "session_label")}
            return payload.get("rows", []), meta
        except Exception as e:
            print(f"candidates unreadable ({e}); screening instead")
    screened = legacy_scan.screen(legacy_scan.load_universe())
    if isinstance(screened, tuple):
        return screened
    return screened, {}


def run_market_closed(meta, day=None):
    """A record that says the market was shut, with the last session it saw."""
    day = day or datetime.datetime.now().strftime("%Y%m%d")
    closed = meta.get("market_closed") or {}
    session = meta.get("session")
    label = ""
    if session:
        try:
            label = legacy_scan.exch.session_label(legacy_scan.exch._as_date(session))
        except Exception:
            label = ""
    name = closed.get("name") or meta.get("skipped") or "closed"
    L = [f"# فلتر قواعد أحمد خالد — {day}", "",
         "> نسخة مرحلية للمراجعة. ليست تقرير اليوم المنشور، ولم تُغيّر مخرجات العمل اليومي.",
         "", f"## السوق مغلق اليوم: {name}", ""]
    if session:
        L.append(f"آخر جلسة: {session} ({label}). لا يوجد فحص جديد، ولا يُعرض أي سهم "
                 f"كمرشح لهذا اليوم.")
    else:
        L.append("لا يوجد فحص جديد، ولا يُعرض أي سهم كمرشح لهذا اليوم.")
    text = "\n".join(L) + "\n"
    data = {"date": day, "staged": True, "market_closed": closed or {"name": name},
            "skipped": meta.get("skipped"), "session": session,
            "session_label": label, "session_stale": True, "screened": 0,
            "matches": [], "unverified": [], "study_only": [], "rejected": [],
            "legacy": [], "failed_counts": {},
            "generated_at_utc": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")}
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, f"his_gate_{day}.md"), "w") as f:
        f.write(text)
    with open(os.path.join(REPORTS, f"his_gate_{day}.json"), "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(text)
    return text, data


def main():
    rows, meta = load_candidates()
    if meta.get("market_closed"):
        run_market_closed(meta)
        return

    def enrich(r):
        try:
            info = __import__("yfinance").Ticker(r["ticker"]).get_info() or {}
        except Exception as e:
            print(f"info failed {r['ticker']}: {e}")
            info = {}
        r["float_shares"] = info.get("floatShares")
        r["sector"] = info.get("sector") or ""
        r["market_cap"] = info.get("marketCap")

    text, data = run(rows, enrich=enrich, meta=meta)
    print(text)


if __name__ == "__main__":
    main()
