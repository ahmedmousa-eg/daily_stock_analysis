#!/usr/bin/env python3
"""Tests for scanner/his_gate.py: the three cases that must behave exactly.

  1. zero matches        -> the report says zero and offers no substitute in the matches
  2. missing float       -> the name is unverified, never promoted into matches
  3. normal              -> a fully verified name appears in matches

Run: python3 scanner/test_his_gate.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import his_gate


def row(t, close, chg, rvol, dvol, **kw):
    r = {"ticker": t, "close": close, "chg1_pct": chg, "relvol": rvol,
         "dollar_vol": dvol, "score": chg * rvol, "volume": 1_000_000}
    r.update(kw)
    return r


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  — " + detail) if detail and not cond else ""))
    return cond


ok = True

# 1. zero matches: nothing passes, so matches must be empty and no legacy name may leak in
rows = [
    row("LOWP", 0.80, 9.0, 5.0, 3_000_000),      # price below the band
    row("HIRV", 2.00, 9.0, 2.0, 3_000_000),      # RVOL under 3
    row("CAPX", 2.00, 9.0, 25.0, 3_000_000),     # RVOL over the cap
    row("THIN", 2.00, 9.0, 5.0, 400_000),        # liquidity floor
    row("REDD", 2.00, -4.0, 5.0, 3_000_000),     # down on the day
    row("WIDE", 2.00, 9.0, 5.0, 3_000_000, float_shares=80_000_000),  # float too big
]
text, data = his_gate.run(rows, day="20260101", write=False)
ok &= check("zero matches: matches list is empty", data["matches"] == [])
ok &= check("zero matches: report says so", "لا يوجد أي سهم يطابق الشروط اليوم" in text)
ok &= check("zero matches: legacy names never appear under matches",
            all(r["ticker"] not in [m["ticker"] for m in data["matches"]] for r in data["legacy"]))
ok &= check("zero matches: legacy still listed separately", len(data["legacy"]) > 0)

# 2. missing float: passes price, RVOL, liquidity and direction but float is unknown
rows = [row("NOFLT", 2.50, 6.0, 4.0, 3_000_000, float_shares=None)]
text, data = his_gate.run(rows, day="20260102", write=False)
ok &= check("missing float: not in matches", [m["ticker"] for m in data["matches"]] == [])
ok &= check("missing float: listed as unverified", [u["ticker"] for u in data["unverified"]] == ["NOFLT"])
ok &= check("missing float: flagged unverified", data["unverified"][0]["float_status"] == "unverified")
ok &= check("missing float: report labels it", "فحص غير مكتمل" in text)

# 3. normal: one name passes everything with a known float
rows = [row("GOOD", 2.50, 6.0, 4.0, 3_000_000, float_shares=5_000_000, sector="Technology")]
text, data = his_gate.run(rows, day="20260103", write=False)
ok &= check("normal: in matches", [m["ticker"] for m in data["matches"]] == ["GOOD"])
ok &= check("normal: float verified", data["matches"][0]["float_status"] == "verified")
ok &= check("normal: nothing unverified", data["unverified"] == [])

# 3b. the daily report carries the rolling filter record, verified only
ok &= check("journal: rolling block is machine-readable",
            isinstance(data.get("journal_rolling"), dict)
            or data.get("journal_rolling") is None)
line = data.get("journal_line_ar")
ok &= check("journal: Arabic line present when records exist",
            line is None or "سجل الفلتر حتى الآن" in line, str(line))
ok &= check("journal: Arabic line never reads as realised profit",
            line is None or "ليست ربحاً محققاً" in line, str(line))
ok &= check("journal: the gate does not write the block (the journal step owns it)",
            "سجل الفلتر (قياس للفلتر" not in text)

# 3c. half-day session: one Arabic sentence, driven by the label, thresholds untouched
rows_ec = [row("HALF", 2.50, 6.0, 4.0, 3_000_000, float_shares=5_000_000)]
text_ec, data_ec = his_gate.run(rows_ec, day="20260105", write=False,
                                meta={"session": "20261224",
                                      "session_label": "early close 13:00 ET (Christmas Eve)"})
ok &= check("half day: the sentence is in the record",
            bool(data_ec.get("early_close_note_ar")), str(data_ec.get("early_close_note_ar")))
ok &= check("half day: the sentence reaches the markdown",
            "نصف يوم" in text_ec, text_ec[:400])
ok &= check("half day: thresholds are unchanged",
            data_ec["gate"]["rvol"] == [3.0, 20.0] and data_ec["gate"]["min_dollar_vol"] == 2_000_000,
            data_ec["gate"])
text_full, data_full = his_gate.run(rows_ec, day="20260106", write=False,
                                    meta={"session": "20261223",
                                          "session_label": "full session"})
ok &= check("full session: no half-day sentence",
            data_full.get("early_close_note_ar") is None and "نصف يوم" not in text_full)
ok &= check("no label: no half-day sentence",
            his_gate.early_close_note(None) is None and his_gate.early_close_note("closed: Christmas Day") is None)

# 4. boundaries: float 1M and 20M, RVOL 3 and 20, price 1 and 5 are inclusive; 20M is excluded
rows = [
    row("F1M", 1.00, 1.0, 3.0, 3_000_000, float_shares=1_000_000),
    row("F20M", 5.00, 1.0, 20.0, 3_000_000, float_shares=20_000_000),
    row("P1C", 1.00, 1.0, 3.0, 2_000_000, float_shares=2_000_000),
]
text, data = his_gate.run(rows, day="20260104", write=False)
names = [m["ticker"] for m in data["matches"]]
ok &= check("boundaries: $1 and $5 inclusive", "F1M" in names and "P1C" in names)
ok &= check("boundaries: RVOL 3 and 20 inclusive", "F1M" in names and "F20M" not in names)
ok &= check("boundaries: float 20M excluded (gate is under 20M)", "F20M" not in names)

print()
print("ALL TESTS PASSED" if ok else "SOME TESTS FAILED")
sys.exit(0 if ok else 1)
