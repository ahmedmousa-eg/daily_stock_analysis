#!/usr/bin/env python3
"""Tests for scanner/legacy_notice.py: the closed-day report must never be an
A-share watchlist, and a real session must be left exactly as it was.

Run: python3 scanner/test_legacy_notice.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "legacy_notice.py")

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS  " + name)
    else:
        failed += 1
        print("FAIL  " + name + ("  [" + str(detail) + "]" if detail else ""))


def run(reports, day):
    env = dict(os.environ)
    env["LEGACY_REPORTS"] = reports
    p = subprocess.run([sys.executable, SCRIPT, day], capture_output=True,
                       text=True, env=env, cwd=HERE)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


CLOSED = {"date": "20261225", "market_closed": {"date": "20261225", "name": "Christmas Day"},
          "skipped": "market closed: Christmas Day", "session": "20261224",
          "session_label": "early close 13:00 ET (Christmas Eve)", "rows": []}
OPEN = {"date": "20261228", "session": "20261224", "rows": [{"ticker": "AAA"}]}

with tempfile.TemporaryDirectory() as tmp:
    with open(os.path.join(tmp, "candidates_20261225.json"), "w") as f:
        json.dump(CLOSED, f)
    with open(os.path.join(tmp, "candidates_20261228.json"), "w") as f:
        json.dump(OPEN, f)

    code, out = run(tmp, "20261225")
    path = os.path.join(tmp, "report_20261225.md")
    body = open(path).read() if os.path.exists(path) else ""
    check("closed day: exits 0 so the workflow skips the upstream run", code == 0, out)
    check("closed day: writes the day's report file", os.path.exists(path), os.listdir(tmp))
    check("closed day: names the holiday", "Christmas Day" in body, body)
    check("closed day: names the last session and its early close",
          "20261224" in body and "early close 13:00 ET (Christmas Eve)" in body, body)
    check("closed day: says there is no new report", "لا يوجد تقرير جديد اليوم" in body, body)
    check("closed day: no A-share watchlist leaks in",
          "贵州茅台" not in body and "600519" not in body, body)

    code2, out2 = run(tmp, "20261228")
    check("session day: exits 1 so the upstream run happens", code2 == 1, out2)
    check("session day: writes nothing",
          not os.path.exists(os.path.join(tmp, "report_20261228.md")), os.listdir(tmp))

    code3, out3 = run(tmp, "20261229")
    check("no candidates file: exits 1, upstream untouched", code3 == 1, out3)
    check("no candidates file: writes nothing",
          not os.path.exists(os.path.join(tmp, "report_20261229.md")), os.listdir(tmp))

print()
print("%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
