#!/usr/bin/env python3
"""NYSE / Nasdaq trading sessions: full days, early closes and holidays.

One calendar for the whole scanner, so the screen, the gate and the journal
cannot disagree about whether a day traded or when it closed.

Dates are from the exchange calendars themselves:
  NYSE, Holidays & Trading Hours (nyse.com/markets/hours-calendars)
  Nasdaq Equity Trader Alert #2026-79, U.S. Market Holiday Reminder

A year that is not listed here raises instead of guessing: a made-up holiday is
worse than a loud failure, because it puts a report on a day the market was shut.
"""
import datetime

FULL_CLOSE_ET = datetime.time(16, 0)
EARLY_CLOSE_ET = datetime.time(13, 0)

# Full-day closures.
HOLIDAYS = {
    # 2026
    "2026-01-01": "New Year's Day",
    "2026-01-19": "Martin Luther King, Jr. Day",
    "2026-02-16": "Washington's Birthday",
    "2026-04-03": "Good Friday",
    "2026-05-25": "Memorial Day",
    "2026-06-19": "Juneteenth National Independence Day",
    "2026-07-03": "Independence Day (observed)",
    "2026-09-07": "Labor Day",
    "2026-11-26": "Thanksgiving Day",
    "2026-12-25": "Christmas Day",
    # 2027
    "2027-01-01": "New Year's Day",
    "2027-01-18": "Martin Luther King, Jr. Day",
    "2027-02-15": "Washington's Birthday",
    "2027-03-26": "Good Friday",
    "2027-05-31": "Memorial Day",
    "2027-06-18": "Juneteenth National Independence Day (observed)",
    "2027-07-05": "Independence Day (observed)",
    "2027-09-06": "Labor Day",
    "2027-11-25": "Thanksgiving Day",
    "2027-12-24": "Christmas Day (observed)",
}

# Sessions that close at 13:00 ET instead of 16:00.
EARLY_CLOSES = {
    "2026-11-27": "Day after Thanksgiving",
    "2026-12-24": "Christmas Eve",
    "2027-11-26": "Day after Thanksgiving",
}

KNOWN_YEARS = (2026, 2027)


class CalendarError(Exception):
    """The calendar has no data for that year, so nothing is assumed."""


def _as_date(day):
    if isinstance(day, datetime.datetime):
        return day.date()
    if isinstance(day, datetime.date):
        return day
    s = str(day).replace("-", "")
    return datetime.datetime.strptime(s, "%Y%m%d").date()


def _check_year(d):
    if d.year not in KNOWN_YEARS:
        raise CalendarError("the exchange calendar has no data for %d; add its "
                            "holidays and early closes before relying on it" % d.year)


def holiday(day):
    """The holiday name if that date is a full closure, else None."""
    d = _as_date(day)
    _check_year(d)
    return HOLIDAYS.get(d.isoformat())


def early_close(day):
    """True when that session closes at 13:00 ET."""
    d = _as_date(day)
    _check_year(d)
    return d.isoformat() in EARLY_CLOSES


def is_session(day):
    """True when the exchange trades that day."""
    d = _as_date(day)
    _check_year(d)
    return d.weekday() < 5 and holiday(d) is None


def close_time_et(day):
    d = _as_date(day)
    return EARLY_CLOSE_ET if early_close(d) else FULL_CLOSE_ET


def _is_dst(d):
    """US daylight time: second Sunday of March to first Sunday of November."""
    def nth_sunday(year, month, n):
        first = datetime.date(year, month, 1)
        offset = (6 - first.weekday()) % 7
        return first + datetime.timedelta(days=offset + 7 * (n - 1))
    return nth_sunday(d.year, 3, 2) <= d < nth_sunday(d.year, 11, 1)


def close_utc(day):
    """When that session ends, as a naive UTC datetime."""
    d = _as_date(day)
    offset = 4 if _is_dst(d) else 5          # ET is UTC-4 in summer, UTC-5 in winter
    close = datetime.datetime.combine(d, close_time_et(d))
    return close + datetime.timedelta(hours=offset)


def session_label(day):
    """A short human label for that date."""
    d = _as_date(day)
    name = holiday(d)
    if name:
        return "closed: %s" % name
    if d.weekday() >= 5:
        return "closed: weekend"
    if early_close(d):
        return "early close 13:00 ET (%s)" % EARLY_CLOSES[d.isoformat()]
    return "full session"


def next_session(day):
    """The first session strictly after that date."""
    d = _as_date(day) + datetime.timedelta(days=1)
    for _ in range(20):
        if is_session(d):
            return d
        d += datetime.timedelta(days=1)
    raise CalendarError("no session found after %s" % _as_date(day))


def previous_session(day):
    """The last session strictly before that date."""
    d = _as_date(day) - datetime.timedelta(days=1)
    for _ in range(20):
        if is_session(d):
            return d
        d -= datetime.timedelta(days=1)
    raise CalendarError("no session found before %s" % _as_date(day))


def gap_note(a, b):
    """Why b is the next session after a, in plain words. None when adjacent."""
    a, b = _as_date(a), _as_date(b)
    if b <= a:
        return None
    parts, d = [], a + datetime.timedelta(days=1)
    while d < b:
        if d.weekday() >= 5:
            why = "weekend"
        else:
            why = holiday(d) or "closed"
        parts.append("%s %s" % (d.isoformat(), why))
        d += datetime.timedelta(days=1)
    if not parts:
        return None
    return "the next session after %s is %s: %s" % (a.isoformat(), b.isoformat(),
                                                    "; ".join(parts))
