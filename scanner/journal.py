#!/usr/bin/env python3
"""Filter-performance journal. NOT a record of his trading.

For each day the gate produced a report, this records what the filter handed him
and then measures what those names did in the NEXT session, from the next open
to the next close. It measures the filter. It cannot measure his method: his
entries need Level 2, time & sales, spread and 5-second pullbacks, and this
pipeline has no tick data.

Two biases are printed on every page it writes:
  1. A paper fill at the next open is optimistic on names this thin. His own
     size moves the price.
  2. The universe changes between runs, so names that dropped out stop being
     counted. That flatters or penalises the record without saying so.

Writes reports/journal_<day>.json and prints a rolling summary.
"""
import datetime
import glob
import sys
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sessions as exch
REPORTS = os.environ.get("JOURNAL_REPORTS") or os.path.join(HERE, "..", "reports")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0 Safari/537.36")

BIASES = [
    "paper fill at the next open is optimistic on names this thin; his size moves the price",
    "the universe changes between runs; names that dropped out stop being counted",
]

# How far a name travelled from its open inside the session. He buys early and
# sells into the first move, so open-to-close alone measures the opposite of his
# method; these steps are the ones he actually watches.
EXCURSION_STEPS = (3.0, 5.0, 8.0)
EXCURSION_DOWN = 3.0

SEQUENCE_NOTE = ("which came first from the open, +3% or -3%, on the scored session, from "
                 "one-minute bars. The first minute is included for every name, with no "
                 "special case; a single bar that touches both levels is counted ambiguous "
                 "and never guessed. A bracket test, not his method.")


def _finite(v):
    """A real number, or None. NaN and inf are not results."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _bars(ticker, days=30):
    """Daily bars through yfinance, the same engine the scanner uses, so the
    journal and the picks cannot disagree about what a session was.

    JOURNAL_BARS points at a JSON fixture in tests: {"TICKER": [bars...]}.
    """
    fixture = os.environ.get("JOURNAL_BARS")
    if fixture:
        with open(fixture) as f:
            data = json.load(f)
        return data.get(ticker.upper(), [])
    import yfinance as yf
    h = yf.Ticker(ticker).history(period="1mo", interval="1d", auto_adjust=False)
    out = []
    for idx, r in h.iterrows():
        try:
            out.append({
                "day": idx.strftime("%Y%m%d"),
                "open": float(r["Open"]), "high": float(r["High"]),
                "low": float(r["Low"]), "close": float(r["Close"]),
            })
        except Exception:
            continue
    return out


def _minute_bars(ticker, day):
    """One-minute bars for exactly that session, or [].

    JOURNAL_MINUTE_BARS points at a fixture: {"TICKER": {"YYYYMMDD": [bars]}}.
    The daily open is the reference price, the same one the excursion counts use,
    so the two figures are comparable.
    """
    fixture = os.environ.get("JOURNAL_MINUTE_BARS")
    if fixture:
        try:
            with open(fixture) as f:
                data = json.load(f)
            return data.get(ticker.upper(), {}).get(str(day), [])
        except Exception:
            return []
    import yfinance as yf
    d = exch._as_date(day)
    start = d.isoformat()
    end = (d + datetime.timedelta(days=1)).isoformat()
    try:
        h = yf.Ticker(ticker).history(start=start, end=end, interval="1m",
                                      auto_adjust=False, prepost=False)
    except Exception:
        return []
    out = []
    for idx, r in h.iterrows():
        try:
            out.append({"t": idx.strftime("%H:%M"),
                        "high": float(r["High"]), "low": float(r["Low"])})
        except Exception:
            continue
    return out


def sequence(ticker, day, open_ref):
    """Which came first from the open: a +3% touch or a -3% touch.

    A bracket test, not his method: buy the open, +3% target, -3% stop. The first
    minute is included for every name, with no special case. When one bar touches
    both levels the order cannot be known, so the name is ambiguous and is counted
    in neither direction and not in the denominator. No sequence is ever guessed.
    """
    if _finite(open_ref) is None or not open_ref:
        return {"first_touch": "unmeasured", "reason": "no open to measure from"}
    bars = _minute_bars(ticker, day)
    if not bars:
        return {"first_touch": "unmeasured", "reason": "no one-minute bars for %s" % day}
    up_at, down_at = None, None
    up_lvl = float(open_ref) * 1.03
    down_lvl = float(open_ref) * 0.97
    for i, b in enumerate(bars):
        hi, lo = _finite(b.get("high")), _finite(b.get("low"))
        if up_at is None and hi is not None and hi >= up_lvl:
            up_at = i
        if down_at is None and lo is not None and lo <= down_lvl:
            down_at = i
        if up_at is not None and down_at is not None:
            break
    out = {"bars": len(bars), "open_ref": round(float(open_ref), 4),
           "up_level": round(up_lvl, 4), "down_level": round(down_lvl, 4),
           "up_time": bars[up_at]["t"] if up_at is not None else None,
           "down_time": bars[down_at]["t"] if down_at is not None else None}
    if up_at is not None and down_at is not None and up_at == down_at:
        out["first_touch"] = "ambiguous"
        out["reason"] = "one bar touched both levels; order not knowable"
    elif up_at is None and down_at is None:
        out["first_touch"] = "none"
    elif down_at is None or (up_at is not None and up_at < down_at):
        out["first_touch"] = "up"
    else:
        out["first_touch"] = "down"
    return out


def _bar_on(bars, day):
    """The bar for exactly this session, or None.

    A measurement is only valid against the session it set out to measure, so
    the journal never substitutes a neighbouring session.
    """
    for b in bars:
        if str(b.get("day")) == str(day):
            return b
    return None


def _next_session(bars, day):
    later = [b for b in bars if b["day"] > str(day)]
    return later[0] if later else None


def _today():
    """Today, or the day JOURNAL_TODAY names.

    Tests pin the day so a fixture written months earlier still measures the
    session it names; the workflow never sets it.
    """
    pin = os.environ.get("JOURNAL_TODAY")
    if pin:
        try:
            return datetime.datetime.strptime(pin, "%Y%m%d").date()
        except ValueError:
            pass
    return datetime.date.today()


def previous_trading_day(today=None):
    """The last exchange session strictly before today."""
    try:
        return exch.previous_session(today or datetime.date.today()).strftime("%Y%m%d")
    except exch.CalendarError as e:
        print("journal: " + str(e))
        return (today or datetime.date.today()).strftime("%Y%m%d")


def next_trading_day(day):
    """The next exchange session strictly after that date, holidays included."""
    try:
        return exch.next_session(exch._as_date(day)).strftime("%Y%m%d")
    except exch.CalendarError as e:
        print("journal: " + str(e))
        return str(day)


def session_closed(day, now=None):
    """True once that session has finished, early closes included.

    A 13:00 ET close is a session that ended early, not a day without a close:
    it is closed from 18:00 UTC in winter rather than 21:00.
    """
    now = now or datetime.datetime.utcnow()
    try:
        d = exch._as_date(day)
        if not exch.is_session(d):
            return True                     # nothing to wait for
        return now >= exch.close_utc(d)
    except exch.CalendarError as e:
        print("journal: " + str(e))
        return False


def find_scoreable_day(today=None, now=None, lookback=10):
    """(day, reason, rescore) for the most recent record that still needs work.

    Three states, and only one of them is retried:
      names 0                     a genuine zero-pick day; final, never rewritten
      names > 0, scored > 0       already measured; final
      names > 0, scored 0         pending: the session closed without a usable
                                  close, so it is re-attempted on later runs,
                                  against that same session only
    """
    today = today or _today()
    d = previous_trading_day(today)
    seen, settled, pending = [], [], None
    for _ in range(lookback):
        gate = os.path.join(REPORTS, "his_gate_%s.json" % d)
        if os.path.exists(gate):
            gate_doc = {}
            try:
                with open(gate) as f:
                    gate_doc = json.load(f)
            except Exception:
                gate_doc = {}
            jp = os.path.join(REPORTS, "journal_%s.json" % d)
            if os.path.exists(jp):
                rec = {}
                try:
                    with open(jp) as f:
                        rec = json.load(f)
                except Exception:
                    rec = {}
                summ = rec.get("summary") or {}
                names = summ.get("names") or 0
                scored = summ.get("scored") or 0
                if names == 0:
                    settled.append(d)          # zero-pick day: final
                elif scored > 0:
                    settled.append(d)          # measured: final
                else:
                    target = _recorded_target(rec, gate_doc, d)
                    if target is None:
                        pending = ("record %s is unscored and its gate report names no "
                                   "session, so the session it measures cannot be fixed" % d)
                    elif session_closed(target, now=now):
                        return d, ("pending record %s: 0 of %d scored; retrying the "
                                   "%s session" % (d, names, target)), True
                    elif target is not None:
                        pending = ("record %s is waiting on the %s session, which has "
                                   "not closed yet" % (d, target))
            else:
                # the session to measure is the one after the gate's own session,
                # not the one after the file name: a pre-open report reads the
                # previous close, so the file date is one session ahead
                if gate_doc.get("session"):
                    nxt = next_trading_day(str(gate_doc["session"]))
                else:
                    nxt = next_trading_day(d)   # older reports carry no session
                if session_closed(nxt, now=now):
                    return d, "gate report %s, scored against the %s session" % (d, nxt), False
                else:
                    pending = ("gate report %s exists, but it is scored against the %s "
                               "session and that session has not closed yet" % (d, nxt))
        seen.append(d)
        d = previous_trading_day(datetime.datetime.strptime(d, "%Y%m%d").date())
    if pending:
        return None, pending, False
    if settled:
        return None, ("%s already recorded; nothing new to score"
                      % ", ".join(settled[:3])), False
    return None, ("no gate report in the last %d trading days (%s)"
                  % (lookback, ", ".join(seen[:4]))), False


def _recorded_target(rec, gate, day):
    """The session a record set out to measure.

    The gate report's own session wins: it says which session its closes came
    from, and a retry must measure the session after that one. A record's stored
    target is only a fallback, and when nothing fixes the session the answer is
    None: the record stays pending rather than being scored against a guess.
    """
    if gate.get("session"):
        return next_trading_day(str(gate["session"]))
    t = rec.get("target_session")
    if t:
        return str(t)
    for r in rec.get("names") or []:
        if r.get("next_day"):
            return str(r["next_day"])
    return None


def _round2(x):
    """Two decimals, halves away from zero. Python's round() is half-to-even, so
    round(-4.625, 2) gives -4.62 where the conventional figure is -4.63, and a
    binary float turns 1.345 into 1.34. Decimal on repr keeps both exact."""
    if x is None:
        return None
    from decimal import Decimal, ROUND_HALF_UP
    return float(Decimal(repr(float(x))).quantize(Decimal("0.01"),
                                                  rounding=ROUND_HALF_UP))


def _median(values):
    """The median: the middle value, or the mean of the two middle values.

    Taking element len // 2 is the upper-middle value when the count is even,
    which is not the median and overstates a small sample with one big mover.
    """
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    mid = len(v) // 2
    if len(v) % 2:
        return _round2(v[mid])
    # decimal arithmetic for the midpoint: -3.24 + 5.93 is 2.6899999999999995 in
    # binary floats, which would round the median to 1.34 instead of 1.35
    from decimal import Decimal
    mid_sum = Decimal(repr(float(v[mid - 1]))) + Decimal(repr(float(v[mid])))
    return _round2(float(mid_sum / 2))


def _reading(values):
    """Median first, mean second, and a plain sentence when one name drives it."""
    vals = [x for x in values if x is not None]
    if not vals:
        return {"median_open_to_close_pct": None, "mean_open_to_close_pct": None}
    med = _median(vals)
    mean = _round2(sum(vals) / len(vals))
    biggest = max(vals, key=abs)
    out = {"median_open_to_close_pct": med, "mean_open_to_close_pct": mean,
           "largest_open_to_close_pct": biggest}
    if abs(mean - med) > 5 and abs(biggest) > 2 * max(abs(med), 1.0):
        out["mean_note"] = ("the mean is dominated by one name at %+.2f%%; read the "
                            "median" % biggest)
    return out


def _excursions(rows):
    """How far the scored names actually travelled from their open, in counts.

    max_up_from_open_pct is the highest point the session reached above the open,
    not a fill: nobody bought the open and sold the high. Counts only, and the
    denominator is the scored names that carried the field, so a name with no
    usable high can never be counted as having reached a step.
    """
    have = [r for r in rows if _finite(r.get("max_up_from_open_pct")) is not None]
    n = len(have)
    out = {"scored_with_excursion": n}
    for step in EXCURSION_STEPS:
        out["reached_up_%g" % step] = sum(
            1 for r in have if _finite(r["max_up_from_open_pct"]) >= step)
    out["fell_%g" % EXCURSION_DOWN] = sum(
        1 for r in have
        if _finite(r.get("max_down_from_open_pct")) is not None
        and _finite(r["max_down_from_open_pct"]) <= -EXCURSION_DOWN)
    return out


def _sequence_stats(rows):
    """Up-first / down-first over the names whose sequence could be measured."""
    c = {"up_first": 0, "down_first": 0, "neither": 0, "ambiguous": 0, "unmeasured": 0}
    for r in rows:
        seq = (r.get("sequence") or {}).get("first_touch")
        if seq == "up":
            c["up_first"] += 1
        elif seq == "down":
            c["down_first"] += 1
        elif seq == "none":
            c["neither"] += 1
        elif seq == "ambiguous":
            c["ambiguous"] += 1
        else:
            c["unmeasured"] += 1
    c["measured"] = c["up_first"] + c["down_first"] + c["neither"]
    return c


def _stats(rows, label):
    """One sample. Verified screen matches and unverified names are never pooled."""
    group = [r for r in rows if r.get("label") == label]
    scored = [r for r in group if _finite(r.get("open_to_close_pct")) is not None]
    out = {"names": len(group), "scored": len(scored),
           "down_at_next_close": sum(1 for r in scored if r.get("down_at_next_close"))}
    out.update(_reading([_finite(r["open_to_close_pct"]) for r in scored]))
    out["excursions"] = _excursions(scored)
    out["sequence"] = _sequence_stats(scored)
    return out


def build(day, write=True, strict=True, rescore=False, target=None):
    src = os.path.join(REPORTS, "his_gate_%s.json" % day)
    if not os.path.exists(src):
        if strict:
            raise SystemExit("no gate report for %s" % day)
        return None
    with open(src) as f:
        gate = json.load(f)
    base = str(gate.get("session") or day)   # the session the numbers came from
    target = str(target or next_trading_day(base))   # the session to measure
    try:
        target_label = exch.session_label(exch._as_date(target))
        session_note = exch.gap_note(exch._as_date(base), exch._as_date(target))
    except exch.CalendarError as e:
        target_label, session_note = None, str(e)
    names = gate.get("matches", []) + gate.get("unverified", [])
    rows = []
    for n in names:
        t = n["ticker"]
        row = {
            "ticker": t,
            "label": "match" if n.get("float_status") == "verified" else "unverified",
            "report_close": n.get("close"),
            "report_chg_pct": n.get("chg1_pct"),
            "report_relvol": n.get("relvol"),
            "report_float": n.get("float_shares"),
            "suitability": n.get("suitability"),
        }
        try:
            nx = _bar_on(_bars(t), target)
        except Exception as e:
            nx = None
            row["score_error"] = str(e)[:120]
        close = _finite(nx["close"]) if nx else None
        open_ = _finite(nx["open"]) if nx else None
        if nx and (close is None or open_ is None):
            # the session exists but never produced a usable price: score nothing,
            # and do not let a missing close read as "did not go down"
            row["next_day"] = nx["day"]
            row["unscored_reason"] = (
                "session %s has no %s in the data feed; not scored"
                % (nx["day"], "close" if close is None else "open"))
            print("journal: %s not scored - %s" % (t, row["unscored_reason"]))
        elif nx:
            row["next_day"] = nx["day"]
            row["next_open"] = round(open_, 4)
            row["next_close"] = round(close, 4)
            if _finite(nx["high"]) is not None:
                row["next_high"] = round(_finite(nx["high"]), 4)
            if _finite(nx["low"]) is not None:
                row["next_low"] = round(_finite(nx["low"]), 4)
            row["open_to_close_pct"] = round((close / open_ - 1) * 100, 2)
            if _finite(nx["high"]) is not None:
                row["max_up_from_open_pct"] = round((_finite(nx["high"]) / open_ - 1) * 100, 2)
            if _finite(nx["low"]) is not None:
                row["max_down_from_open_pct"] = round((_finite(nx["low"]) / open_ - 1) * 100, 2)
            row["down_at_next_close"] = close < open_
            try:
                row["sequence"] = sequence(t, nx["day"], open_)
            except Exception as e:
                row["sequence"] = {"first_touch": "unmeasured", "reason": str(e)[:80]}
        else:
            row["next_day"] = None
            row["unscored_reason"] = ("session %s has no bar in the data feed yet"
                                      % target)
        rows.append(row)
    scored = [r for r in rows if _finite(r.get("open_to_close_pct")) is not None]
    summary = {
        "names": len(rows),
        "scored": len(scored),
        "down_at_next_close": sum(1 for r in scored if r.get("down_at_next_close")),
        "unscored": len(rows) - len(scored),
        # the sample he acts on is the verified screen matches; unverified names
        # are an appendix and are never pooled with them
        "matches": _stats(rows, "match"),
        "unverified": _stats(rows, "unverified"),
    }
    out = {
        "date": day,
        "label": "filter performance, not his performance",
        "measured_from": "next session open to next session close",
        "biases": BIASES,
        "cannot_measure": ("his entry rules: Level 2, time & sales, spread, "
                           "5-second pullbacks. No tick data in this pipeline."),
        "summary": summary,
        "names": rows,
        "sequence_note": SEQUENCE_NOTE,
        "target_session": target,
        "target_session_label": target_label,
        "session_note": session_note,
        "generated_at_utc": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if rescore:
        prev = {}
        try:
            with open(os.path.join(REPORTS, "journal_%s.json" % day)) as f:
                prev = json.load(f)
        except Exception:
            prev = {}
        if not scored:
            # still no usable price: leave the record exactly as it is
            out["wrote"] = False
            out["pending_reason"] = ("session %s still has no usable price for any name; "
                                     "the record stays pending and unchanged" % target)
            return out
        run_day = datetime.datetime.now().strftime("%Y%m%d")
        out["rescored"] = True
        out["rescored_at_utc"] = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        out["rescored_on_run"] = run_day
        out["first_recorded_at_utc"] = prev.get("generated_at_utc")
        out["previous_summary"] = prev.get("summary")
        out["rescore_note"] = ("first written %s with no usable close for %s; scored on "
                               "the %s run against that same session"
                               % (prev.get("generated_at_utc"), target, run_day))
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        payload = {k: v for k, v in out.items() if k not in ("wrote", "pending_reason")}
        with open(os.path.join(REPORTS, "journal_%s.json" % day), "w") as f:
            json.dump(payload, f, indent=1, ensure_ascii=False)
    out.setdefault("wrote", True)
    return out


def rolling():
    days = sorted(glob.glob(os.path.join(REPORTS, "journal_*.json")))
    acc = {"match": {"names": 0, "scored": 0, "down": 0, "ret": [], "rows": []},
           "unverified": {"names": 0, "scored": 0, "down": 0, "ret": [], "rows": []}}
    n_days = 0
    for p in days:
        with open(p) as f:
            d = json.load(f)
        n_days += 1
        for r in d.get("names", []):
            label = r.get("label") if r.get("label") in acc else "unverified"
            a = acc[label]
            a["names"] += 1
            if _finite(r.get("open_to_close_pct")) is not None:
                a["scored"] += 1
                a["ret"].append(_finite(r["open_to_close_pct"]))
                a["rows"].append(r)
                if r.get("down_at_next_close"):
                    a["down"] += 1
    out = {"label": "filter performance, not his performance", "days_recorded": n_days}
    for label, a in acc.items():
        block = {"names": a["names"], "scored": a["scored"],
                 "down_at_next_close": a["down"],
                 "down_rate_pct": (round(a["down"] / a["scored"] * 100, 1)
                                   if a["scored"] else None)}
        block.update(_reading(a["ret"]))
        block["excursions"] = _excursions(a["rows"])
        block["sequence"] = _sequence_stats(a["rows"])
        out[label] = block
    out["biases"] = BIASES
    out["line_ar"] = rolling_line_ar(out)
    return out


def _ar_num(v):
    """Signed two decimals: +13.01, -3.24."""
    try:
        return "%+.2f" % float(v)
    except (TypeError, ValueError):
        return ""


def rolling_line_ar(roll):
    """The one Arabic line the daily report prints about the whole record.

    Median first, mean second, then the excursion counts, verified names only:
    the unverified appendix is never merged into these figures. The last sentence
    is not decoration. The excursions are the highest point reached, not a fill,
    and a number that reads like realised profit would be a lie about his method.
    """
    m = (roll or {}).get("match") or {}
    e = m.get("excursions") or {}
    scored = m.get("scored") or 0
    if not scored:
        return None
    n = e.get("scored_with_excursion") or 0
    med = m.get("median_open_to_close_pct")
    mean = m.get("mean_open_to_close_pct")
    parts = ["سجل الفلتر حتى الآن: %d أسماء مُقاسة" % scored]
    parts.append("هبطت عند الإغلاق %d/%d" % (m.get("down_at_next_close") or 0, scored))
    if med is not None:
        parts.append("الوسيط من الافتتاح إلى الإغلاق %s%%" % _ar_num(med))
    if mean is not None:
        note = " (يقوده سهم واحد كبير)" if m.get("mean_note") else ""
        parts.append("المتوسط %s%%%s" % (_ar_num(mean), note))
    if n:
        parts.append("وصل إلى +3%% من الافتتاح %d/%d" % (e.get("reached_up_3", 0), n))
        parts.append("و+5%% %d/%d" % (e.get("reached_up_5", 0), n))
        parts.append("و+8%% %d/%d" % (e.get("reached_up_8", 0), n))
        parts.append("وهبط 3%% تحت الافتتاح %d/%d" % (e.get("fell_3", 0), n))
    sq = m.get("sequence") or {}
    note = ""
    if sq.get("measured"):
        parts.append("ووصل +3%% قبل ما ينزل 3%%: %d/%d"
                     % (sq.get("up_first", 0), sq["measured"]))
        note = (" (اختبار افتراضي: شراء عند الافتتاح، هدف +3%، وقف -3%، وليس طريقته)")
    line = "، ".join(parts) + note + ". "
    line += ("هذه أعلى نقطة وصلها السهم فوق الافتتاح وليست ربحاً محققاً: "
             "لا أحد اشترى عند الافتتاح ولا باع عند القمة.")
    return line


ROLLING_FILE_NAME = "journal_rolling.json"
BLOCK_HEAD = "## سجل الفلتر (قياس للفلتر، ليس لأرباحك)"
MATCHES_HEAD = "## مطابقات الفلتر"


def write_rolling():
    """Write reports/journal_rolling.json, the one source of the rolling figures.

    Everything that quotes them reads this file: the page fetches it, and the
    report's blockquote is patched from it below. The gate record only points at
    this file; it never carries a copy, because the gate runs before this step
    and any copy it made would lag by one session.
    """
    roll = rolling()
    roll["generated_at_utc"] = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, ROLLING_FILE_NAME), "w") as f:
        json.dump(roll, f, indent=1, ensure_ascii=False)
    return roll


def refresh_gate_markdown(day, line):
    """Put the current line into that day's report, replacing any older block.

    The gate cannot write it: it runs before this step scores the previous
    session, so anything it wrote would be a session behind. This is the only
    writer of the blockquote.
    """
    path = os.path.join(REPORTS, "his_gate_%s.md" % day)
    if not os.path.exists(path):
        return False
    with open(path) as f:
        lines = f.read().splitlines()
    out, skipping = [], False
    for l in lines:
        if l.strip() == BLOCK_HEAD:
            skipping = True
            continue
        if skipping:
            if l.startswith("## "):
                skipping = False
            else:
                continue
        out.append(l)
    if line:
        idx = next((i for i, l in enumerate(out) if l.startswith(MATCHES_HEAD)), len(out))
        out[idx:idx] = [BLOCK_HEAD, "", "> " + line, ""]
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
    return True


def _publish(day):
    """Write the rolling artefact and the report block, never failing the run."""
    try:
        roll = write_rolling()
        refresh_gate_markdown(day, roll.get("line_ar"))
    except Exception as e:
        print("journal: rolling artefact skipped (%s)" % str(e)[:120])


def _report(out, verb, day, reason):
    """Print the verified sample first, then the unverified appendix."""
    s = out["summary"]
    m = s.get("matches") or {}
    u = s.get("unverified") or {}
    med = m.get("median_open_to_close_pct")
    stats = ("median %s%%, mean %s%%" % (med, m.get("mean_open_to_close_pct"))
             if med is not None else "nothing scored")
    print("journal: %s %s - matches: %d names, %d scored, %d down at the next close; "
          "%s; unverified appendix: %d names, %d scored (reports/journal_%s.json)%s"
          % (verb, day, m.get("names", 0), m.get("scored", 0),
             m.get("down_at_next_close", 0), stats, u.get("names", 0), u.get("scored", 0),
             day, (" [%s]" % reason) if reason else ""))
    e = m.get("excursions") or {}
    if e.get("scored_with_excursion"):
        n = e["scored_with_excursion"]
        print("journal: excursions from the open (highest point reached, not a fill): "
              "+3%% %d/%d, +5%% %d/%d, +8%% %d/%d, -3%% %d/%d"
              % (e.get("reached_up_3", 0), n, e.get("reached_up_5", 0), n,
                 e.get("reached_up_8", 0), n, e.get("fell_3", 0), n))
    if out.get("session_note"):
        print("journal: " + out["session_note"])
    if m.get("mean_note"):
        print("journal: " + m["mean_note"])


def backfill_sequences():
    """Add the per-name sequence to records written before it existed.

    Only ever adds a field: no score, no excursion and no label is touched.
    Returns how many names were measured.
    """
    done = 0
    for path in sorted(glob.glob(os.path.join(REPORTS, "journal_*.json"))):
        try:
            with open(path) as f:
                rec = json.load(f)
        except Exception:
            continue
        changed = False
        for r in rec.get("names") or []:
            if _finite(r.get("open_to_close_pct")) is None:
                continue
            if isinstance(r.get("sequence"), dict) and r["sequence"].get("first_touch"):
                continue
            day = r.get("next_day") or rec.get("target_session")
            try:
                r["sequence"] = sequence(r.get("ticker"), day, r.get("next_open"))
            except Exception as e:
                r["sequence"] = {"first_touch": "unmeasured", "reason": str(e)[:80]}
            changed = True
            done += 1
        if changed:
            rec.setdefault("sequence_note", SEQUENCE_NOTE)
            with open(path, "w") as f:
                json.dump(rec, f, indent=1, ensure_ascii=False)
    return done


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "summary"

    today = _today().strftime("%Y%m%d")

    if cmd == "record-previous":
        day, reason, rescore = find_scoreable_day()
        if day is None:
            print("journal: nothing recorded - " + reason)
            _publish(today)
            return 0
        out = build(day, strict=False, rescore=rescore)
        if out is None:
            print("journal: nothing recorded - gate report for %s vanished" % day)
            _publish(today)
            return 0
        if out.get("wrote") is False:
            print("journal: %s stays pending - %s" % (day, out.get("pending_reason")))
            _publish(today)
            return 0
        _report(out, "rescored" if out.get("rescored") else "recorded", day, reason)
        _publish(today)
        return 0

    if cmd == "sequence-backfill":
        n = backfill_sequences()
        print("journal: measured the open-to-first-touch sequence for %d names" % n)
        _publish(today)
        return 0

    if cmd == "record":
        day = argv[1] if len(argv) > 1 else today
        out = build(day)
        _report(out, "recorded", day, "")
        _publish(today)
        return 0

    print(json.dumps(rolling(), indent=1))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
