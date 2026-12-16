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
REPORTS = os.environ.get("JOURNAL_REPORTS") or os.path.join(HERE, "..", "reports")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0 Safari/537.36")

BIASES = [
    "paper fill at the next open is optimistic on names this thin; his size moves the price",
    "the universe changes between runs; names that dropped out stop being counted",
]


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


def _next_session(bars, day):
    later = [b for b in bars if b["day"] > str(day)]
    return later[0] if later else None


def previous_trading_day(today=None):
    """The last weekday before today. Holidays are not handled: a holiday finds
    no gate report and the resolver simply walks further back."""
    d = (today or datetime.date.today()) - datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime("%Y%m%d")


def next_trading_day(day):
    d = datetime.datetime.strptime(str(day), "%Y%m%d").date() + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d.strftime("%Y%m%d")


def session_closed(day, now=None):
    """True once the US session on `day` has finished. The close is 16:00 ET,
    which is 21:00 UTC in winter and 20:00 UTC in summer, so 21:00 UTC is the
    conservative line in both."""
    now = now or datetime.datetime.utcnow()
    today = now.strftime("%Y%m%d")
    if str(day) < today:
        return True
    if str(day) > today:
        return False
    return now.hour >= 21


def find_scoreable_day(today=None, now=None, lookback=10):
    """The most recent day that has a gate report AND whose next session has
    closed. Older unrecorded days are still picked up when the newest one is
    waiting on a session. Returns (day, reason); day is None when nothing can
    be scored yet, with the reason on stdout."""
    today = today or datetime.date.today()
    d = previous_trading_day(today)
    seen, recorded, pending = [], [], None
    for _ in range(lookback):
        gate = os.path.join(REPORTS, "his_gate_%s.json" % d)
        if os.path.exists(gate):
            if os.path.exists(os.path.join(REPORTS, "journal_%s.json" % d)):
                recorded.append(d)
            else:
                nxt = next_trading_day(d)
                if session_closed(nxt, now=now):
                    return d, "gate report %s, scored against the %s session" % (d, nxt)
                pending = ("gate report %s exists, but it is scored against the %s "
                           "session and that session has not closed yet" % (d, nxt))
        seen.append(d)
        d = previous_trading_day(datetime.datetime.strptime(d, "%Y%m%d").date())
    if pending:
        return None, pending
    if recorded:
        return None, ("%s already recorded; nothing new to score"
                      % ", ".join(recorded[:3]))
    return None, ("no gate report in the last %d trading days (%s)"
                  % (lookback, ", ".join(seen[:4])))


def build(day, write=True, strict=True):
    src = os.path.join(REPORTS, "his_gate_%s.json" % day)
    if not os.path.exists(src):
        if strict:
            raise SystemExit("no gate report for %s" % day)
        return None
    with open(src) as f:
        gate = json.load(f)
    base = str(gate.get("session") or day)   # the session the numbers came from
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
            nx = _next_session(_bars(t), base)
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
                "next session %s has no %s in the data feed; not scored"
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
        else:
            row["next_day"] = None
            row["unscored_reason"] = "no session after %s in the data feed" % base
        rows.append(row)
    scored = [r for r in rows if _finite(r.get("open_to_close_pct")) is not None]
    summary = {
        "names": len(rows),
        "scored": len(scored),
        "down_at_next_close": sum(1 for r in scored if r.get("down_at_next_close")),
        "mean_open_to_close_pct": (round(sum(_finite(r["open_to_close_pct"]) for r in scored)
                                         / len(scored), 2) if scored else None),
        "median_open_to_close_pct": (sorted(_finite(r["open_to_close_pct"]) for r in scored)
                                     [len(scored) // 2] if scored else None),
        "unscored": len(rows) - len(scored),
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
        "generated_at_utc": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        with open(os.path.join(REPORTS, "journal_%s.json" % day), "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
    return out


def rolling():
    days = sorted(glob.glob(os.path.join(REPORTS, "journal_*.json")))
    tot = {"days": 0, "names": 0, "scored": 0, "down": 0, "ret": []}
    for p in days:
        with open(p) as f:
            d = json.load(f)
        s = d.get("summary", {})
        tot["days"] += 1
        tot["names"] += s.get("names", 0)
        tot["scored"] += s.get("scored", 0)
        tot["down"] += s.get("down_at_next_close", 0)
        for r in d.get("names", []):
            if _finite(r.get("open_to_close_pct")) is not None:
                tot["ret"].append(_finite(r["open_to_close_pct"]))
    rets = sorted(tot["ret"])
    return {
        "label": "filter performance, not his performance",
        "days_recorded": tot["days"],
        "names": tot["names"],
        "scored": tot["scored"],
        "down_at_next_close": tot["down"],
        "down_rate_pct": (round(tot["down"] / tot["scored"] * 100, 1)
                          if tot["scored"] else None),
        "mean_pct": round(sum(rets) / len(rets), 2) if rets else None,
        "median_pct": rets[len(rets) // 2] if rets else None,
        "biases": BIASES,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "summary"

    if cmd == "record-previous":
        day, reason = find_scoreable_day()
        if day is None:
            print("journal: nothing recorded - " + reason)
            return 0
        out = build(day, strict=False)
        if out is None:
            print("journal: nothing recorded - gate report for %s vanished" % day)
            return 0
        s = out["summary"]
        print("journal: recorded %s - %d names, %d scored, %d down at the next close "
              "(reports/journal_%s.json) [%s]"
              % (day, s["names"], s["scored"], s["down_at_next_close"], day, reason))
        return 0

    if cmd == "record":
        day = argv[1] if len(argv) > 1 else datetime.datetime.now().strftime("%Y%m%d")
        out = build(day)
        s = out["summary"]
        print("journal: recorded %s - %d names, %d scored, %d down at the next close"
              % (day, s["names"], s["scored"], s["down_at_next_close"]))
        return 0

    print(json.dumps(rolling(), indent=1))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
