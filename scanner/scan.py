#!/usr/bin/env python3
"""US small-cap momentum scanner for GitHub Actions.
Reads scanner/universe_us_smallcap.txt, screens with yfinance daily bars,
writes the top picks to $GITHUB_ENV as STOCK_LIST and to scanner/picks.json.
"""
import datetime, json, os, sys, time
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__))
UNIVERSE = os.path.join(HERE, "universe_us_smallcap.txt")
PICKS = os.path.join(HERE, "picks.json")

PRICE_MIN, PRICE_MAX = 0.30, 5.00
MIN_VOLUME = 400_000          # shares traded on the latest session
MIN_DOLLAR_VOL = 800_000      # close * volume
RELVOL_MIN = 1.3              # latest volume vs 5-day average
SECOND_SOURCE_MIN_COVERAGE = 0.90   # share of the universe the fallback must cover
sys.path.insert(0, HERE)
import sessions as exch
TOP_N = 3  # Groq free tier: 3 models x 1 stock each per run (8K TPM per model)
BATCH = 150

def load_universe():
    with open(UNIVERSE) as f:
        return [l.strip() for l in f if l.strip()]

def _finite(v):
    """A real number, or None. NaN, inf, strings and blanks are not numbers."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _collect(tickers):
    """{ticker: {"bars": frame with a real close, "newest": feed's newest row}}.

    A row whose close is missing stays out of bars, so the last usable bar is
    the last session that actually closed. The frame's newest row is kept
    separately: that is how the run can tell it is one session short instead of
    quietly reporting an older session as today's.
    """
    out = {}
    for i in range(0, len(tickers), BATCH):
        chunk = tickers[i:i + BATCH]
        try:
            data = yf.download(chunk, period="10d", interval="1d",
                               group_by="ticker", threads=True, progress=False)
        except Exception as e:
            print(f"batch {i//BATCH} download failed: {e}")
            continue
        for t in chunk:
            try:
                raw = data[t] if len(chunk) > 1 else data
                raw = raw.dropna(how="all")
                if not len(raw):
                    continue
                good = raw[[_finite(v) is not None for v in raw["Close"]]]
                if len(good) < 4:
                    continue
                out[t] = {"bars": good, "newest": raw.index[-1],
                          "newest_volume": _finite(raw["Volume"].iloc[-1])}
            except Exception:
                continue
        time.sleep(1)
    return out


def second_vendor_closes(tickers, session):
    """{ticker: (close, volume)} for that session from CNBC, the vendor the
    validation step already uses. Anything the vendor does not confirm for that
    exact session is left out rather than guessed."""
    import concurrent.futures
    import validate
    want = session.strftime("%m/%d/%y")          # CNBC stamps "12/15/26 EST"

    def one(t):
        try:
            q = validate.cnbc_quote(t)
        except Exception:
            return t, None
        stamp = (q.get("close_stamp") or "").split(" ")[0]
        close = _finite(q.get("official_close"))
        vol = _finite(str(q.get("volume") or "").replace(",", ""))
        if not stamp or stamp != want or close is None:
            return t, None
        return t, (close, vol if (vol and vol > 0) else None)

    got = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for t, v in pool.map(one, tickers):
            if v:
                got[t] = v
    return got


def resolve_session(per_ticker, log=print):
    """(session, source, stale, coverage, second) for this run.

    Use the feed's newest session when it has closes. When it does not, ask the
    second vendor for that session before stepping back a day. Stepping back is
    the last resort and it is always flagged, because the alternative is two
    days of identical picks presented as fresh.
    """
    total = len(per_ticker)
    if not total:
        return None, None, True, 0.0, {}
    newest = max(v["newest"] for v in per_ticker.values())
    have = sum(1 for v in per_ticker.values() if v["bars"].index[-1] >= newest)
    if have >= SECOND_SOURCE_MIN_COVERAGE * total:
        return newest, "yahoo", False, have / total, {}
    log("WARNING: the feed's newest bar %s has no close for %d of %d tickers; "
        "asking the second vendor for that session"
        % (newest.strftime("%Y-%m-%d"), total - have, total))
    second = second_vendor_closes(sorted(per_ticker), newest)
    if len(second) >= SECOND_SOURCE_MIN_COVERAGE * total:
        log("second vendor supplied %s for %d of %d tickers"
            % (newest.strftime("%Y-%m-%d"), len(second), total))
        return newest, "cnbc", False, len(second) / total, second
    # the session the universe mostly shares, not the newest date a few names have
    counts = {}
    for v in per_ticker.values():
        d = v["bars"].index[-1]
        counts[d] = counts.get(d, 0) + 1
    older = next((d for d in sorted(counts, reverse=True)
                  if counts[d] >= SECOND_SOURCE_MIN_COVERAGE * total),
                 max(counts, key=lambda d: counts[d]))
    log("WARNING: the second vendor did not have %s either (%d of %d). The numbers "
        "below are %s, one session older than the feed's newest bar, and the report "
        "says so." % (newest.strftime("%Y-%m-%d"), len(second), total,
                      older.strftime("%Y-%m-%d")))
    return older, "yahoo", True, len(second) / total, {}


def build_rows(per_ticker, session, source, second):
    """Rows for one session, from the feed or from the second vendor's close."""
    rows = []
    for t, v in per_ticker.items():
        try:
            bars = v["bars"]
            closes = bars["Close"].astype(float)
            vols = bars["Volume"].astype(float)
            if session in bars.index:
                c, vv = float(closes.iloc[-1]), float(vols.iloc[-1])
                hist_close, hist_vol = closes.iloc[:-1], vols.iloc[:-1]
            elif source == "cnbc" and t in second:
                c, vv = second[t]
                if vv is None:
                    # the feed's newest row carries the session's volume even when
                    # it never got a close
                    vv = v.get("newest_volume")
                hist_close, hist_vol = closes, vols
            else:
                continue                 # this ticker cannot be read on this session
            if len(hist_close) < 3 or vv is None or vv <= 0:
                continue
            c_prev = float(hist_close.iloc[-1])
            tail = hist_vol.iloc[-4:]
            v_avg = (float(tail.sum()) + vv) / (len(tail) + 1)
            c5 = float(closes.iloc[0])
            if not (PRICE_MIN <= c <= PRICE_MAX):
                continue
            if vv < MIN_VOLUME or c * vv < MIN_DOLLAR_VOL or v_avg <= 0:
                continue
            relvol = vv / v_avg
            chg1 = (c / c_prev - 1) * 100
            chg5 = (c / c5 - 1) * 100
            score = chg1 * max(relvol, 0.1) + 0.3 * chg5
            rows.append({"ticker": t, "close": round(c, 3),
                         "chg1_pct": round(chg1, 2), "chg5_pct": round(chg5, 2),
                         "relvol": round(relvol, 2), "volume": int(vv),
                         "score": round(score, 2)})
        except Exception:
            continue
    return rows


def screen(tickers):
    """(rows, session meta) for the newest session the data can support."""
    per_ticker = _collect(tickers)
    session, source, stale, coverage, second = resolve_session(per_ticker)
    if session is None:
        return [], {"session": None, "session_source": None, "session_stale": True}
    rows = build_rows(per_ticker, session, source, second)
    meta = {
        "session": session.strftime("%Y%m%d"),
        "session_label": exch.session_label(session),
        "session_source": source,
        "session_stale": bool(stale),
        "feed_newest": max(v["newest"] for v in per_ticker.values()).strftime("%Y%m%d"),
        "tickers_read": len(per_ticker),
        "session_coverage": round(coverage, 3),
    }
    return rows, meta


def write_market_closed(day, name, last_session):
    """A marker instead of a screen: the gate and the page read this and say the
    market was closed, rather than publishing a report built on an old bar."""
    payload = {
        "date": day.strftime("%Y%m%d"),
        "session": last_session.strftime("%Y%m%d") if last_session else None,
        "session_source": "calendar",
        "session_stale": True,
        "feed_newest": None,
        "session_label": exch.session_label(last_session) if last_session else None,
        "market_closed": {"date": day.strftime("%Y%m%d"), "name": name},
        "skipped": "market closed: %s" % name,
        "rows": [],
    }
    rp = os.path.join(HERE, "..", "reports")
    os.makedirs(rp, exist_ok=True)
    path = os.path.join(rp, "candidates_%s.json" % day.strftime("%Y%m%d"))
    with open(path, "w") as f:
        json.dump(payload, f, indent=1, ensure_ascii=False)
    return path


def main():
    today = datetime.date.today()
    try:
        if not exch.is_session(today):
            name = exch.holiday(today) or ("weekend" if today.weekday() >= 5 else "closed")
            last = None
            try:
                last = exch.previous_session(today)
            except exch.CalendarError:
                pass
            path = write_market_closed(today, name, last)
            print("market closed: %s (%s). No screen today; wrote %s"
                  % (today.isoformat(), name, path))
            if last:
                print("the last session was %s (%s)"
                      % (last.isoformat(), exch.session_label(last)))
            return
    except exch.CalendarError as e:
        print("WARNING: " + str(e))

    tickers = load_universe()
    print(f"universe: {len(tickers)} tickers")
    rows, meta = screen(tickers)
    print("session: %s (source: %s%s; feed newest bar: %s)"
          % (meta.get("session"), meta.get("session_source"),
             "; STALE - older than the feed" if meta.get("session_stale") else "",
             meta.get("feed_newest")))
    print(f"passed price/volume filters: {len(rows)}")
    picks = sorted(rows, key=lambda r: r["score"], reverse=True)
    strict = [r for r in picks if r["relvol"] >= RELVOL_MIN][:TOP_N]
    if len(strict) < 3:
        strict = picks[:TOP_N]  # relax relvol on quiet days
    if not strict:
        strict = [{"ticker": t} for t in ["PLUG", "SOFI", "F"]]  # never empty
    symbols = [r["ticker"] for r in strict]
    print("PICKS:", ",".join(symbols))
    with open(PICKS, "w") as f:
        json.dump({"picks": strict}, f, indent=1)

    # Sidecar for the phone page: market cap, float and sector per pick.
    # Additive only; a failure here never touches the report or STOCK_LIST.
    try:
        reports_dir = os.path.join(HERE, "..", "reports")
        os.makedirs(reports_dir, exist_ok=True)
        day = datetime.datetime.now().strftime("%Y%m%d")
        stocks = []
        for r in strict:
            t = r["ticker"]
            info = {}
            try:
                info = yf.Ticker(t).get_info() or {}
            except Exception as e:
                print(f"sidecar info failed for {t}: {e}")
            shares = info.get("sharesOutstanding")
            px = r.get("close")
            cap = None
            source = None
            if isinstance(shares, (int, float)) and shares > 0 and isinstance(px, (int, float)):
                cap = float(px) * float(shares)
                source = (f"price {px} x shares outstanding {int(shares):,} "
                          f"(yfinance, session close {day})")
            stocks.append({
                "ticker": t,
                "name": info.get("shortName") or info.get("longName") or "",
                "sector": info.get("sector") or "",
                "industry": info.get("industry") or "",
                "price_used": px,
                "shares_outstanding": shares,
                "market_cap": cap,
                "market_cap_source": source,
                "float_shares": info.get("floatShares"),
            })
        path = os.path.join(reports_dir, f"fundamentals_{day}.json")
        with open(path, "w") as f:
            json.dump({"date": day, "stocks": stocks}, f, indent=1, ensure_ascii=False)
        print(f"sidecar: reports/fundamentals_{day}.json")
    except Exception as e:
        print(f"sidecar skipped ({e}); report unaffected")
    # Candidates for the gate screen: every name that cleared the price and
    # volume filters, so scanner/his_gate.py does not have to re-download the
    # whole universe. Additive; a failure here changes nothing.
    try:
        import datetime as _dt
        _day = _dt.datetime.now().strftime("%Y%m%d")
        _rp = os.path.join(HERE, "..", "reports")
        os.makedirs(_rp, exist_ok=True)
        payload = {"date": _day}
        payload.update(meta)
        payload["rows"] = rows
        with open(os.path.join(_rp, f"candidates_{_day}.json"), "w") as f:
            json.dump(payload, f, indent=1, ensure_ascii=False)
        print(f"candidates: reports/candidates_{_day}.json "
              f"({len(rows)} rows, session {meta.get('session')})")
    except Exception as e:
        print(f"candidates skipped ({e}); report unaffected")
    # Validation: second-vendor close, divergence flag and SEC dilution flag
    # per name, written to reports/validation_YYYYMMDD.json. Additive only;
    # it never changes a pick, a score or STOCK_LIST.
    try:
        import validate as _validate
        _prices = {r["ticker"]: r.get("close") for r in strict}
        _vpath, _vout = _validate.run(symbols, prices=_prices)
        print(f"validation: {_vpath}")
    except Exception as e:
        print(f"validation skipped ({e}); report unaffected")
    env = os.environ.get("GITHUB_ENV")
    if env:
        with open(env, "a") as f:
            f.write("STOCK_LIST=" + ",".join(symbols) + "\n")

if __name__ == "__main__":
    main()
