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


# Pin the journal's notion of today: these fixtures name 20261209, and a fixed
# fixture date must keep measuring that session however long the repo lives.
PINNED_TODAY = "20261210"


def run(reports_dir, bars_path=None):
    env = dict(os.environ)
    env["JOURNAL_REPORTS"] = reports_dir
    env["JOURNAL_TODAY"] = PINNED_TODAY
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

# --- median definition and sample separation -------------------------------
sys.path.insert(0, HERE)
import journal as journal_mod

check("median of an even count is the mean of the two middle values",
      journal_mod._median([-6.01, -3.24, -7.95, 125.43]) == -4.63,
      journal_mod._median([-6.01, -3.24, -7.95, 125.43]))
check("median of an odd count is the middle value",
      journal_mod._median([3.0, -1.0, 2.0]) == 2.0,
      journal_mod._median([3.0, -1.0, 2.0]))
check("median of four values is not the upper-middle one",
      journal_mod._median([1.0, 2.0, 3.0, 10.0]) == 2.5,
      journal_mod._median([1.0, 2.0, 3.0, 10.0]))

with tempfile.TemporaryDirectory() as tmp4:
    gate4 = {"date": "20261209", "session": "20261208",
             "matches": [{"ticker": "AAA", "close": 1.0, "chg1_pct": 5.0, "relvol": 4.0,
                          "float_shares": 5_000_000, "float_status": "verified",
                          "suitability": "suitable"}],
             "unverified": [{"ticker": "BBB", "close": 1.0, "chg1_pct": 5.0, "relvol": 4.0,
                             "float_shares": None, "float_status": "unverified"}]}
    bars4 = {"AAA": [{"day": "20261208", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
                     {"day": "20261209", "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}],
             "BBB": [{"day": "20261208", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
                     {"day": "20261209", "open": 1.0, "high": 1.0, "low": 0.8, "close": 0.9}]}
    b4 = os.path.join(tmp4, "bars.json")
    with open(b4, "w") as f:
        json.dump(bars4, f)
    r4 = os.path.join(tmp4, "reports")
    os.makedirs(r4)
    with open(os.path.join(r4, "his_gate_20261209.json"), "w") as f:
        json.dump(gate4, f)
    code4, out4 = run(r4, b4)
    rec4 = {}
    p4 = os.path.join(r4, "journal_20261209.json")
    if os.path.exists(p4):
        rec4 = json.load(open(p4))
    summ4 = rec4.get("summary", {})
    check("separate samples: verified match counted on its own",
          (summ4.get("matches") or {}).get("scored") == 1, summ4)
    check("separate samples: unverified kept in its own appendix",
          (summ4.get("unverified") or {}).get("names") == 1, summ4)
    check("separate samples: no pooled mean or median at the top level",
          "mean_open_to_close_pct" not in summ4 and "median_open_to_close_pct" not in summ4,
          summ4)
    check("report prints the verified sample first",
          "matches: 1 names, 1 scored" in out4, out4)

    # --- excursions: the move he actually trades, not buy-open-hold-close -----
    me = (summ4.get("matches") or {}).get("excursions") or {}
    check("excursions: verified name counted at +3, +5 and +8",
          me.get("reached_up_3") == 1 and me.get("reached_up_5") == 1
          and me.get("reached_up_8") == 1, me)
    check("excursions: drawdown below the open counted",
          me.get("fell_3") == 1, me)
    check("excursions: denominator is the scored names that carry the field",
          me.get("scored_with_excursion") == 1, me)
    ue = (summ4.get("unverified") or {}).get("excursions") or {}
    check("excursions: unverified kept in its own sample",
          ue.get("reached_up_3") == 0 and ue.get("fell_3") == 1, ue)
    check("journal prints the excursion line",
          "excursions from the open" in out4 and "+8% 1/1" in out4, out4)

    # --- rolling record and the Arabic line the daily report quotes -----------
    env5 = dict(os.environ)
    env5["JOURNAL_REPORTS"] = r4
    env5["JOURNAL_TODAY"] = PINNED_TODAY
    env5.pop("JOURNAL_BARS", None)
    p5 = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True,
                        env=env5, cwd=HERE)
    try:
        roll = json.loads(p5.stdout)
    except Exception:
        roll = {}
    rm = roll.get("match") or {}
    re_ = rm.get("excursions") or {}
    check("rolling: verified excursions aggregated across files",
          re_.get("reached_up_8") == 1 and re_.get("fell_3") == 1, roll)
    check("rolling: verified count is not inflated by the unverified name",
          rm.get("scored") == 1, rm)
    line = roll.get("line_ar") or ""
    check("rolling: Arabic line quotes the steps", "+3%" in line and "+8%" in line, line)
    check("rolling: Arabic line says these are not realised profit",
          "ليست ربحاً محققاً" in line, line)
    check("rolling: Arabic line names the median before the mean",
          line.find("الوسيط") >= 0 and line.find("الوسيط") < line.find("المتوسط"), line)

# --- rolling artefact and the report block it writes ----------------------
with tempfile.TemporaryDirectory() as tmp6:
    r6 = os.path.join(tmp6, "reports")
    os.makedirs(r6)
    gate6 = {"date": "20261209", "matches": [
        {"ticker": "AAA", "close": 1.0, "chg1_pct": 5.0, "relvol": 4.0,
         "float_shares": 5_000_000, "float_status": "verified", "suitability": "suitable"}]}
    with open(os.path.join(r6, "his_gate_20261209.json"), "w") as f:
        json.dump(gate6, f)
    bars6 = {"AAA": [{"day": "20261209", "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1},
                     {"day": "20261210", "open": 1.1, "high": 1.5, "low": 1.0, "close": 1.4}]}
    b6 = os.path.join(tmp6, "bars.json")
    with open(b6, "w") as f:
        json.dump(bars6, f)
    # today's report, as the gate would leave it: no journal block
    with open(os.path.join(r6, "his_gate_20261210.md"), "w") as f:
        f.write("# report\n\nجلسة الأرقام: 20261209\n\n## مطابقات الفلتر\n\nAAA\n")
    code6, out6 = run(r6, b6)
    rollp = os.path.join(r6, "journal_rolling.json")
    roll6 = json.load(open(rollp)) if os.path.exists(rollp) else {}
    check("rolling artefact: written by the journal step", os.path.exists(rollp), out6)
    check("rolling artefact: carries the line the page reads",
          bool(roll6.get("line_ar")) and "+3%" in (roll6.get("line_ar") or ""), roll6.get("line_ar"))
    check("rolling artefact: counts the session scored in this run",
          (roll6.get("match") or {}).get("scored") == 1, roll6.get("match"))
    md = open(os.path.join(r6, "his_gate_20261210.md")).read()
    check("report block: the journal writes it", "سجل الفلتر (قياس للفلتر" in md, md)
    check("report block: it quotes the same line as the artefact",
          (roll6.get("line_ar") or "x") in md, md)
    check("report block: it sits above the matches section",
          md.find("سجل الفلتر") < md.find("## مطابقات الفلتر"), md)
    check("report block: written once, not duplicated", md.count("سجل الفلتر (قياس للفلتر") == 1, md)

# --- the open-to-first-touch sequence, from one-minute bars ---------------
MIN_BARS = {
    "UPFIRST":  {"20261209": [{"t": "09:30", "high": 1.01, "low": 0.99},
                              {"t": "09:31", "high": 1.04, "low": 1.00},
                              {"t": "09:32", "high": 1.05, "low": 0.95}]},
    "DOWNFIRST": {"20261209": [{"t": "09:30", "high": 1.01, "low": 0.99},
                               {"t": "09:31", "high": 1.00, "low": 0.96}]},
    "AMBIG":    {"20261209": [{"t": "09:30", "high": 1.04, "low": 0.96}]},
    "NONE":     {"20261209": [{"t": "09:30", "high": 1.01, "low": 0.99},
                              {"t": "09:31", "high": 1.02, "low": 0.98}]},
    "FIRSTMIN": {"20261209": [{"t": "09:30", "high": 1.04, "low": 1.00}]},
}
with tempfile.TemporaryDirectory() as tmp7:
    mb = os.path.join(tmp7, "minute.json")
    with open(mb, "w") as f:
        json.dump(MIN_BARS, f)
    os.environ["JOURNAL_MINUTE_BARS"] = mb
    try:
        seq = journal_mod.sequence
        check("sequence: +3% before -3% counts as up first",
              seq("UPFIRST", "20261209", 1.00)["first_touch"] == "up",
              seq("UPFIRST", "20261209", 1.00))
        check("sequence: -3% before +3% counts as down first",
              seq("DOWNFIRST", "20261209", 1.00)["first_touch"] == "down",
              seq("DOWNFIRST", "20261209", 1.00))
        check("sequence: one bar touching both is ambiguous, never guessed",
              seq("AMBIG", "20261209", 1.00)["first_touch"] == "ambiguous",
              seq("AMBIG", "20261209", 1.00))
        check("sequence: touching neither level is neither, still measured",
              seq("NONE", "20261209", 1.00)["first_touch"] == "none",
              seq("NONE", "20261209", 1.00))
        check("sequence: the first minute counts, with no special case",
              seq("FIRSTMIN", "20261209", 1.00)["first_touch"] == "up"
              and seq("FIRSTMIN", "20261209", 1.00)["up_time"] == "09:30",
              seq("FIRSTMIN", "20261209", 1.00))
        check("sequence: no bars is unmeasured, not a guess",
              seq("MISSING", "20261209", 1.00)["first_touch"] == "unmeasured",
              seq("MISSING", "20261209", 1.00))
        check("sequence: no open is unmeasured",
              seq("UPFIRST", "20261209", None)["first_touch"] == "unmeasured")
        agg = journal_mod._sequence_stats([
            {"sequence": {"first_touch": "up"}}, {"sequence": {"first_touch": "down"}},
            {"sequence": {"first_touch": "none"}}, {"sequence": {"first_touch": "ambiguous"}},
            {"sequence": {"first_touch": "unmeasured"}}, {}])
        check("sequence: the denominator is the measured names only",
              agg["measured"] == 3 and agg["up_first"] == 1 and agg["down_first"] == 1
              and agg["ambiguous"] == 1 and agg["unmeasured"] == 2, agg)
    finally:
        os.environ.pop("JOURNAL_MINUTE_BARS", None)

print()
print("%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
