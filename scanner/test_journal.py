#!/usr/bin/env python3
"""Runs the exact command string the workflow uses, against fixtures.

The bug this exists to prevent: journal.py once shipped without a
"record-previous" command, so the workflow printed a summary, exited 0, and
recorded nothing while continue-on-error kept the run green.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "journal.py")
WORKFLOW_COMMAND = [sys.executable, SCRIPT, "record-previous"]

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS  " + name)
    else:
        failed += 1
        print("FAIL  " + name + ("  [" + str(detail) + "]" if detail else ""))


def run(reports_dir, bars_path=None):
    env = dict(os.environ)
    env["JOURNAL_REPORTS"] = reports_dir
    if bars_path:
        env["JOURNAL_BARS"] = bars_path
    else:
        env.pop("JOURNAL_BARS", None)
    p = subprocess.run(WORKFLOW_COMMAND, capture_output=True, text=True, env=env, cwd=HERE)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


BARS = {"YAAS": [
    {"day": "20261209", "open": 1.60, "high": 1.75, "low": 1.55, "close": 1.70},
    {"day": "20261210", "open": 1.72, "high": 1.80, "low": 1.40, "close": 1.43},
]}

GATE = {"date": "20261209", "matches": [
    {"ticker": "YAAS", "close": 1.57, "chg1_pct": 9.79, "relvol": 6.2,
     "float_shares": 1004919, "float_status": "verified", "suitability": "suitable"}],
    "unverified": []}

with tempfile.TemporaryDirectory() as tmp:
    bars = os.path.join(tmp, "bars.json")
    with open(bars, "w") as f:
        json.dump(BARS, f)
    reports = os.path.join(tmp, "reports")
    os.makedirs(reports)
    with open(os.path.join(reports, "his_gate_20261209.json"), "w") as f:
        json.dump(GATE, f)

    code, out = run(reports, bars)
    check("command exits 0", code == 0, out)
    check("command names the day it recorded", "recorded 20261209" in out, out)
    check("command prints the names and scored counts",
          "1 names" in out and "1 scored" in out, out)
    check("journal file written",
          os.path.exists(os.path.join(reports, "journal_20261209.json")),
          os.listdir(reports))
    written = {}
    jp = os.path.join(reports, "journal_20261209.json")
    if os.path.exists(jp):
        written = json.load(open(jp))
    check("journal carries the honest label",
          written.get("label") == "filter performance, not his performance", written.get("label"))
    check("journal scored the next session",
          written.get("summary", {}).get("scored") == 1, written.get("summary"))

    code2, out2 = run(reports, bars)
    check("second run is a no-op, not a duplicate", code2 == 0 and "already recorded" in out2, out2)

with tempfile.TemporaryDirectory() as tmp2:
    code3, out3 = run(tmp2, None)
    check("no gate report still exits 0", code3 == 0, out3)
    check("no gate report says why on stdout",
          "nothing recorded" in out3 and "no gate report" in out3, out3)

print()
print("%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
