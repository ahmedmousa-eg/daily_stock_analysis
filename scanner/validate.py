#!/usr/bin/env python3
"""Post-processing validation for the daily picks.

Writes reports/validation_YYYYMMDD.json. Read-only with respect to everything
else: it never edits the report, never touches STOCK_LIST and never changes a
pick. If anything here fails, the daily run carries on untouched.

What it adds per name:
  second_close / second_source  an official close from a second vendor (Nasdaq)
  divergent                     True when the two vendors disagree by more than
                                max(1% of price, $0.02)
  price_basis                   "previous session close" plus the venue clock
  dilution_flag / filings       SEC registrations that can dilute, last 240 days
  halt_check                    placeholder; needs an intraday feed, not faked
"""
import csv
import datetime
import io
import json
import os
import re
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPORTS = os.path.join(HERE, "..", "reports")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
SEC_UA = "daily-stock-analysis validation ahmedmousa.eg@gmail.com"

DILUTION_FORMS = {
    "S-1", "S-1/A", "S-1MEF", "S-3", "S-3/A", "S-3ASR", "S-3MEF",
    "F-1", "F-1/A", "F-3", "F-3/A", "F-3ASR",
    "424A", "424B1", "424B2", "424B3", "424B4", "424B5", "424B7", "424B8",
}
DILUTION_WINDOW_DAYS = 240


def _get(url, timeout=12, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
         "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nasdaq.com/"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _money(s):
    if s is None:
        return None
    t = str(s).replace("$", "").replace(",", "").strip()
    if not t or t in {"N/A", "--"}:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def cnbc_quote(ticker):
    """Official close, previous close, venue state and extended-hours print
    from CNBC's public quote service (a different vendor from Yahoo)."""
    url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/"
           "symbol?symbols=%s&requestMethod=itv&noform=1&partnerId=2&fund=1"
           "&exthrs=1&output=json&events=1" % ticker.upper())
    d = json.loads(_get(url, headers={"Accept": "*/*"}))[
        "FormattedQuoteResult"]["FormattedQuote"][0]
    ext = d.get("ExtendedMktQuote") or {}
    return {
        "official_close": _money(d.get("last")),
        "previous_close": _money(d.get("previous_day_closing")),
        "close_stamp": d.get("last_timedate") or "",
        "close_time": d.get("last_time") or "",
        "market_status": d.get("curmktstatus"),
        "extended_market": ({
            "session": ext.get("type"),
            "price": _money(ext.get("last")),
            "stamp": ext.get("last_timedate"),
        } if ext else None),
        "exchange": d.get("exchange"),
        "company_name": d.get("name"),
        "day_high": _money(d.get("high")),
        "day_low": _money(d.get("low")),
        "volume": d.get("volume"),
        "source": "cnbc.com public quote service (CTA feed)",
    }


_TICKER_CIK = None


def _cik_map():
    global _TICKER_CIK
    if _TICKER_CIK is not None:
        return _TICKER_CIK
    raw = _get("https://www.sec.gov/files/company_tickers.json",
               headers={"User-Agent": SEC_UA})
    m = {}
    for row in json.loads(raw).values():
        m[str(row["ticker"]).upper()] = int(row["cik_str"])
    _TICKER_CIK = m
    return m


def edgar_dilution(ticker, today=None):
    """Recent registrations that can dilute. Absence of a filing is not proof
    of safety, and an old shelf is not proof of imminent dilution."""
    today = today or datetime.date.today()
    cutoff = today - datetime.timedelta(days=DILUTION_WINDOW_DAYS)
    try:
        cik = _cik_map().get(ticker.upper())
    except Exception as e:
        return {"status": "unavailable", "error": str(e)[:120], "filings": []}
    if not cik:
        return {"status": "no_cik", "filings": [],
                "note": "ticker not found in SEC company_tickers.json"}
    url = "https://data.sec.gov/submissions/CIK%010d.json" % cik
    try:
        d = json.loads(_get(url, headers={"User-Agent": SEC_UA}))
    except Exception as e:
        return {"status": "unavailable", "error": str(e)[:120], "filings": []}
    rec = d.get("filings", {}).get("recent", {})
    forms = rec.get("form", [])
    dates = rec.get("filingDate", [])
    accs = rec.get("accessionNumber", [])
    docs = rec.get("primaryDocument", [])
    hits = []
    for i, f in enumerate(forms):
        if f not in DILUTION_FORMS:
            continue
        try:
            dt = datetime.date.fromisoformat(dates[i])
        except Exception:
            continue
        if dt < cutoff:
            continue
        acc = accs[i].replace("-", "") if i < len(accs) else ""
        doc = docs[i] if i < len(docs) else ""
        link = ("https://www.sec.gov/Archives/edgar/data/%d/%s/%s"
                % (cik, acc, doc)) if acc and doc else ""
        hits.append({"form": f, "date": dt.isoformat(), "url": link})
    return {
        "status": "ok",
        "cik": cik,
        "window_days": DILUTION_WINDOW_DAYS,
        "filings": hits,
        "dilution_flag": bool(hits),
        "note": "registration forms in the window; a flag is a reason to look, not a verdict",
    }


def run(tickers, day=None, prices=None):
    """tickers: list of symbols. prices: {ticker: primary_close} from the scanner."""
    day = day or datetime.datetime.now().strftime("%Y%m%d")
    prices = prices or {}
    names = []
    for t in tickers:
        row = {"ticker": t}
        primary = prices.get(t)
        row["primary_close"] = primary
        row["primary_source"] = "yahoo daily close (scanner)"
        try:
            q = cnbc_quote(t)
            row["second_close"] = q["official_close"]
            row["second_previous_close"] = q["previous_close"]
            row["second_source"] = q["source"]
            row["venue_market_status"] = q["market_status"]
            row["venue_close_stamp"] = q["close_stamp"]
            row["venue_exchange"] = q["exchange"]
            row["extended_market"] = q["extended_market"]
            row["second_day_high"] = q["day_high"]
            row["second_day_low"] = q["day_low"]
            row["second_volume"] = q["volume"]
        except Exception as e:
            row["second_close"] = None
            row["second_source"] = "cnbc.com public quote service"
            row["second_status"] = "unavailable"
            row["second_error"] = str(e)[:120]
        a, b = row.get("primary_close"), row.get("second_close")
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > 0:
            diff = abs(a - b)
            row["divergence_abs"] = round(diff, 4)
            row["divergence_pct"] = round(diff / a * 100, 2)
            row["divergent"] = diff > max(0.01 * a, 0.02)
        else:
            row["divergence_abs"] = None
            row["divergence_pct"] = None
            row["divergent"] = None
        row["price_basis"] = "previous session close (not a live price)"
        row["halt_check"] = {
            "status": "not_implemented",
            "reason": "halt state needs an intraday feed; not inferred from daily bars",
        }
        try:
            row["dilution"] = edgar_dilution(t)
        except Exception as e:
            row["dilution"] = {"status": "unavailable", "error": str(e)[:120],
                               "filings": []}
        names.append(row)
        time.sleep(0.4)
    out = {
        "date": day,
        "generated_at_utc": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        "generated_at_cairo": (datetime.datetime.utcnow()
                               + datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M"),
        "price_basis": "previous session close",
        "second_vendor": "cnbc.com public quote service (CTA feed)",
        "divergence_rule": "flagged when |yahoo - nasdaq| > max(1% of price, $0.02)",
        "names": names,
    }
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, "validation_%s.json" % day)
    with open(path, "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    return path, out


def main():
    import sys
    tickers = sys.argv[1:]
    if not tickers:
        p = os.path.join(REPORTS, "fundamentals_%s.json"
                         % datetime.datetime.now().strftime("%Y%m%d"))
        if os.path.exists(p):
            with open(p) as f:
                tickers = [s["ticker"] for s in json.load(f).get("stocks", [])]
            prices = {}
            with open(p) as f:
                for s in json.load(f).get("stocks", []):
                    prices[s["ticker"]] = s.get("price_used")
        else:
            prices = {}
    else:
        prices = {}
    path, out = run(tickers, prices=prices)
    print("validation: %s (%d names)" % (path, len(out["names"])))
    for n in out["names"]:
        print("  %-6s %s  divergent=%s  dilution=%s"
              % (n["ticker"], n.get("second_close"), n.get("divergent"),
                 (n.get("dilution") or {}).get("dilution_flag")))


if __name__ == "__main__":
    main()
