#!/usr/bin/env python3
"""Tests for scanner/sessions.py and the Christmas-week behaviour it drives.

The bug this exists to prevent: the journal picked the next weekday, not the
next exchange session, so a holiday or an early close could be scored as a
normal session, or a report could be published on a day the market was shut.
"""
import datetime
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sessions as exch
import journal

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS  " + name)
    else:
        failed += 1
        print("FAIL  " + name + ("  [" + str(detail) + "]" if detail else ""))


# 1. an early close is a session that ends at 13:00 ET, not a missing close
d = datetime.date(2026, 12, 24)
check("early close: 2026-12-24 is a session", exch.is_session(d) is True)
check("early close: flagged as early", exch.early_close(d) is True)
check("early close: closes 13:00 ET", exch.close_time_et(d) == datetime.time(13, 0))
check("early close: 18:00 UTC in winter",
      exch.close_utc(d) == datetime.datetime(2026, 12, 24, 18, 0), exch.close_utc(d))

# 2. a holiday is not a session
h = datetime.date(2026, 12, 25)
check("holiday: 2026-12-25 is not a session", exch.is_session(h) is False)
check("holiday: named", exch.holiday(h) == "Christmas Day", exch.holiday(h))
check("holiday: label says closed", exch.session_label(h).startswith("closed"), exch.session_label(h))

# 3. a weekend is not a session
check("weekend: Saturday 2026-12-26 is not a session",
      exch.is_session(datetime.date(2026, 12, 26)) is False)
check("weekend: Sunday 2026-12-27 is not a session",
      exch.is_session(datetime.date(2026, 12, 27)) is False)

# 4. the Thursday-to-Monday jump
check("jump: next session after Thu 2026-12-24 is Mon 2026-12-28",
      exch.next_session(d) == datetime.date(2026, 12, 28), exch.next_session(d))
check("jump: previous session before Mon 2026-12-28 is Thu 2026-12-24",
      exch.previous_session(datetime.date(2026, 12, 28)) == d,
      exch.previous_session(datetime.date(2026, 12, 28)))
note = exch.gap_note(d, datetime.date(2026, 12, 28)) or ""
check("jump: the note names the holiday", "Christmas Day" in note, note)
check("jump: the note names the weekend", "weekend" in note, note)
check("jump: the note names both sessions", "2026-12-24" in note and "2026-12-28" in note, note)

# 5. ordinary sessions, winter and summer
check("full session: 2026-12-22 closes 21:00 UTC",
      exch.close_utc(datetime.date(2026, 12, 22)) == datetime.datetime(2026, 12, 22, 21, 0),
      exch.close_utc(datetime.date(2026, 12, 22)))
check("summer session: 2026-07-15 closes 20:00 UTC",
      exch.close_utc(datetime.date(2026, 7, 15)) == datetime.datetime(2026, 7, 15, 20, 0),
      exch.close_utc(datetime.date(2026, 7, 15)))
check("observed holiday: 2026-07-03 is closed", exch.is_session(datetime.date(2026, 7, 3)) is False)
check("day after Thanksgiving is an early close",
      exch.early_close(datetime.date(2026, 11, 27)) is True)

# 6. an unknown year refuses to guess
try:
    exch.is_session(datetime.date(2029, 1, 2))
    check("unknown year raises", False, "no error")
except exch.CalendarError:
    check("unknown year raises", True)

# 7. the journal now speaks in sessions
check("journal: next_trading_day from Thu 2026-12-24 is 20261228",
      journal.next_trading_day("20261224") == "20261228", journal.next_trading_day("20261224"))
check("journal: previous_trading_day before Mon 2026-12-28 is 20261224",
      journal.previous_trading_day(datetime.date(2026, 12, 28)) == "20261224",
      journal.previous_trading_day(datetime.date(2026, 12, 28)))
check("journal: the 2026-12-24 early close is not closed at 17:30 UTC",
      journal.session_closed("20261224", now=datetime.datetime(2026, 12, 24, 17, 30)) is False)
check("journal: the 2026-12-24 early close is closed at 18:30 UTC",
      journal.session_closed("20261224", now=datetime.datetime(2026, 12, 24, 18, 30)) is True)
check("journal: a normal 2026-12-22 session is still open at 18:30 UTC",
      journal.session_closed("20261222", now=datetime.datetime(2026, 12, 22, 18, 30)) is False)

# 8. a record scored across the holiday says which session and why
with tempfile.TemporaryDirectory() as tmp:
    gate = {"date": "20261224", "session": "20261223",
            "matches": [{"ticker": "AAA", "close": 1.0, "chg1_pct": 5.0, "relvol": 4.0,
                         "float_shares": 5_000_000, "float_status": "verified",
                         "suitability": "suitable"}],
            "unverified": []}
    bars = {"AAA": [{"day": "20261223", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
                    {"day": "20261224", "open": 1.0, "high": 1.2, "low": 0.95, "close": 1.1}]}
    bp = os.path.join(tmp, "bars.json")
    with open(bp, "w") as f:
        json.dump(bars, f)
    rp = os.path.join(tmp, "reports")
    os.makedirs(rp)
    with open(os.path.join(rp, "his_gate_20261224.json"), "w") as f:
        json.dump(gate, f)
    old_bars = os.environ.get("JOURNAL_BARS")
    old_reports = os.environ.get("JOURNAL_REPORTS")
    os.environ["JOURNAL_BARS"] = bp
    journal.REPORTS = rp
    try:
        out = journal.build("20261224", write=False)
        check("record: the session measured is the early-close session",
              out.get("target_session") == "20261224", out.get("target_session"))
        check("record: the session is labelled an early close",
              "early close" in (out.get("target_session_label") or ""),
              out.get("target_session_label"))
        check("record: scored from that session", out["summary"]["matches"]["scored"] == 1,
              out["summary"])
    finally:
        if old_bars is None:
            os.environ.pop("JOURNAL_BARS", None)
        else:
            os.environ["JOURNAL_BARS"] = old_bars
        journal.REPORTS = old_reports or os.path.join(HERE, "..", "reports")

# 9. the machine-readable gate record carries the session and its label
import his_gate

rows = [{"ticker": "AAA", "close": 1.0, "chg1_pct": 5.0, "relvol": 4.0,
         "volume": 3_000_000, "score": 20.0}]
for sess, label, want in (
        ("20261222", "full session", "full session"),
        ("20261224", "early close 13:00 ET (Christmas Eve)", "early close")):
    text, data = his_gate.run(rows, day="20261224", write=False,
                              enrich=lambda r: r.update(float_shares=5_000_000),
                              meta={"session": sess, "session_label": label,
                                    "session_source": "yahoo", "session_stale": False})
    check("gate record: session is machine-readable (%s)" % sess,
          data.get("session") == sess, data.get("session"))
    check("gate record: label is machine-readable (%s)" % sess,
          want in (data.get("session_label") or ""), data.get("session_label"))
    check("gate record: the markdown shows the label (%s)" % sess,
          label in text, text[:120])

print()
print("%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
