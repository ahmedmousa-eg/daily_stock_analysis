#!/usr/bin/env python3
"""US small-cap momentum scanner for GitHub Actions.
Reads scanner/universe_us_smallcap.txt, screens with yfinance daily bars,
writes the top picks to $GITHUB_ENV as STOCK_LIST and to scanner/picks.json.
"""
import json, os, sys, time
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__))
UNIVERSE = os.path.join(HERE, "universe_us_smallcap.txt")
PICKS = os.path.join(HERE, "picks.json")

PRICE_MIN, PRICE_MAX = 0.30, 5.00
MIN_VOLUME = 400_000          # shares traded on the latest session
MIN_DOLLAR_VOL = 800_000      # close * volume
RELVOL_MIN = 1.3              # latest volume vs 5-day average
TOP_N = 3  # Groq free tier: 3 models x 1 stock each per run (8K TPM per model)
BATCH = 150

def load_universe():
    with open(UNIVERSE) as f:
        return [l.strip() for l in f if l.strip()]

def screen(tickers):
    rows = []
    for i in range(0, len(tickers), BATCH):
        chunk = tickers[i:i+BATCH]
        try:
            data = yf.download(chunk, period="10d", interval="1d",
                               group_by="ticker", threads=True, progress=False)
        except Exception as e:
            print(f"batch {i//BATCH} download failed: {e}")
            continue
        for t in chunk:
            try:
                df = data[t].dropna() if len(chunk) > 1 else data.dropna()
                if len(df) < 4:
                    continue
                closes = df["Close"].astype(float)
                vols = df["Volume"].astype(float)
                c, c_prev = closes.iloc[-1], closes.iloc[-2]
                v, v_avg = vols.iloc[-1], vols.iloc[-5:].mean()
                if not (PRICE_MIN <= c <= PRICE_MAX):
                    continue
                if v < MIN_VOLUME or c * v < MIN_DOLLAR_VOL or v_avg <= 0:
                    continue
                relvol = v / v_avg
                chg1 = (c / c_prev - 1) * 100
                c5 = closes.iloc[0]
                chg5 = (c / c5 - 1) * 100
                score = chg1 * max(relvol, 0.1) + 0.3 * chg5
                rows.append({"ticker": t, "close": round(c, 3),
                             "chg1_pct": round(chg1, 2), "chg5_pct": round(chg5, 2),
                             "relvol": round(relvol, 2), "volume": int(v),
                             "score": round(score, 2)})
            except Exception:
                continue
        time.sleep(1)
    return rows

def main():
    tickers = load_universe()
    print(f"universe: {len(tickers)} tickers")
    rows = screen(tickers)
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
        import datetime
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
        with open(os.path.join(_rp, f"candidates_{_day}.json"), "w") as f:
            json.dump({"date": _day, "rows": rows}, f, indent=1, ensure_ascii=False)
        print(f"candidates: reports/candidates_{_day}.json ({len(rows)} rows)")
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
