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
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
REPORTS = os.path.join(HERE, "..", "reports")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0 Safari/537.36")

BIASES = [
    "paper fill at the next open is optimistic on names this thin; his size moves the price",
    "the universe changes between runs; names that dropped out stop being counted",
]


def _bars(ticker, days=30):
    """Daily bars through yfinance, the same engine the scanner uses, so the
    journal and the picks cannot disagree about what a session was."""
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


def build(day, write=True):
    src = os.path.join(REPORTS, "his_gate_%s.json" % day)
    if not os.path.exists(src):
        raise SystemExit("no gate report for %s" % day)
    with open(src) as f:
        gate = json.load(f)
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
            nx = _next_session(_bars(t), day)
        except Exception as e:
            nx = None
            row["score_error"] = str(e)[:120]
        if nx:
            row["next_day"] = nx["day"]
            row["next_open"] = round(nx["open"], 4)
            row["next_close"] = round(nx["close"], 4)
            row["next_high"] = round(nx["high"], 4)
            row["next_low"] = round(nx["low"], 4)
            row["open_to_close_pct"] = round((nx["close"] / nx["open"] - 1) * 100, 2)
            row["max_up_from_open_pct"] = round((nx["high"] / nx["open"] - 1) * 100, 2)
            row["max_down_from_open_pct"] = round((nx["low"] / nx["open"] - 1) * 100, 2)
            row["down_at_next_close"] = nx["close"] < nx["open"]
        else:
            row["next_day"] = None
            row["down_at_next_close"] = None
        rows.append(row)
    scored = [r for r in rows if r.get("open_to_close_pct") is not None]
    summary = {
        "names": len(rows),
        "scored": len(scored),
        "down_at_next_close": sum(1 for r in scored if r["down_at_next_close"]),
        "mean_open_to_close_pct": (round(sum(r["open_to_close_pct"] for r in scored)
                                         / len(scored), 2) if scored else None),
        "median_open_to_close_pct": (sorted(r["open_to_close_pct"] for r in scored)
                                     [len(scored) // 2] if scored else None),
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
            if r.get("open_to_close_pct") is not None:
                tot["ret"].append(r["open_to_close_pct"])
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


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if cmd == "record":
        day = sys.argv[2] if len(sys.argv) > 2 else \
            datetime.datetime.now().strftime("%Y%m%d")
        out = build(day)
        print(json.dumps(out["summary"], indent=1))
    else:
        print(json.dumps(rolling(), indent=1))
