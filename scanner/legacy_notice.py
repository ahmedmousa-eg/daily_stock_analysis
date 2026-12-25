#!/usr/bin/env python3
"""Non-session days: write a market-closed notice instead of the upstream report.

The upstream pipeline writes reports/report_<day>.md every weekday, holidays
included, and on a holiday it publishes an A-share watchlist that has nothing to
do with his screen. The page links to that file, so on a holiday he could open it
and read an unrelated list as today's output.

This writes the notice and exits 0 on a non-session day, so the workflow skips
the upstream run. On a real session it exits 1 and touches nothing, which leaves
the upstream behaviour exactly as it was.
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

REPORTS = os.environ.get("LEGACY_REPORTS") or os.path.join(HERE, "..", "reports")


def candidates(day):
    """What scan.py left for today. Empty when it wrote nothing."""
    try:
        with open(os.path.join(REPORTS, "candidates_%s.json" % day)) as f:
            return json.load(f)
    except Exception:
        return {}


def build(day, meta):
    closed = meta.get("market_closed") or {}
    name = closed.get("name") or meta.get("skipped") or "closed"
    session = meta.get("session")
    label = meta.get("session_label") or ""
    # the Arabic sentence carries the early close in Arabic, the same wording the
    # page uses; the English line below keeps the raw label
    if label.startswith("early close"):
        label_ar = "إغلاق مبكر 13:00 بتوقيت نيويورك"
    else:
        label_ar = label
    last = session + (" — " + label if label else "") if session else None
    last_ar = session + (" — " + label_ar if label_ar else "") if session else None
    L = ["# تقرير اليوم — %s" % day, ""]
    L.append("> **السوق مغلق اليوم (%s).**" % name)
    L.append(">")
    if last:
        L.append("> آخر جلسة: %s. لا يوجد تقرير جديد اليوم، ولا يُعرض أي سهم." % last_ar)
    else:
        L.append("> لا يوجد تقرير جديد اليوم، ولا يُعرض أي سهم.")
    L.append("")
    L.append("Market closed today (%s). Last session: %s. No new report."
             % (name, last or "—"))
    L.append("")
    return "\n".join(L)


def main(argv=None):
    day = (argv[1] if argv and len(argv) > 1
           else datetime.date.today().strftime("%Y%m%d"))
    meta = candidates(day)
    if not meta.get("market_closed"):
        return 1                       # a real session: leave the upstream run alone
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, "report_%s.md" % day)
    with open(path, "w") as f:
        f.write(build(day, meta))
    print("market closed (%s); wrote reports/report_%s.md"
          % ((meta.get("market_closed") or {}).get("name"), day))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
