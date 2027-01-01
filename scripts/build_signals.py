# build_signals.py
# Daily signal engine. Reads tracked.json (the symbols to scan), resolves each
# to an NSE or BSE ticker, pulls ~2 years of daily prices from Yahoo Finance,
# runs the indicator checklist in signals.py and writes data/signals.json,
# which the dashboard's Portfolio view reads.
#
# It also compares today's *confirmed* signal with the previous run's, and
# records any changes in signals.json["changes"] for notify.py to push to
# your phone. A signal is "confirmed" once it has held for two sessions, so a
# single noisy day does not trigger an alert.
#
# Run locally with:  python scripts/build_signals.py
# Runs automatically via .github/workflows/update-signals.yml

import json
import math
import os
import sys
import time
from datetime import date, datetime, timezone

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signals as sig_engine  # noqa: E402
import symbols  # noqa: E402

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACKED_PATH = os.path.join(ROOT_DIR, "tracked.json")
COMPANIES_PATH = os.path.join(ROOT_DIR, "companies.json")
SIGNALS_PATH = os.path.join(ROOT_DIR, "data", "signals.json")
SYMBOL_MAP_PATH = os.path.join(ROOT_DIR, "data", "symbol_map.json")

BENCHMARK = "^NSEI"
MIN_HISTORY_BARS = 30
STALE_DAYS = 10  # last bar older than this vs the Nifty = delisted / wrong ticker


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---- Yahoo Finance access (only these two functions touch the network) ----

def fetch_history(yahoo_ticker, retries=2):
    import yfinance as yf
    hist = None
    for attempt in range(retries):
        try:
            hist = yf.Ticker(yahoo_ticker).history(period="2y", interval="1d", auto_adjust=True)
            break
        except Exception as exc:
            print("  [warn] " + yahoo_ticker + " history attempt " + str(attempt + 1) + ": " + str(exc))
            time.sleep(1.5)
    return clean_history(hist)


def clean_history(hist):
    # Normalises a yfinance frame: naive date index, OHLCV only, no gaps.
    if hist is None or len(hist) == 0:
        return None
    df = hist[["Open", "High", "Low", "Close", "Volume"]].copy()
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df["Volume"] = df["Volume"].fillna(0)
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    df = df[df["Close"] > 0]
    if len(df) < MIN_HISTORY_BARS:
        return None
    return df


def fetch_fundamentals(yahoo_ticker):
    import yfinance as yf
    out = {}
    try:
        t = yf.Ticker(yahoo_ticker)
        info = t.info or {}
        out = {
            "pe": _num(info.get("trailingPE")), "eps": _num(info.get("trailingEps")),
            "roe": _num(info.get("returnOnEquity")), "de": _num(info.get("debtToEquity")),
            "sector": info.get("sector"), "name": info.get("shortName") or info.get("longName"),
            "market_cap": _num(info.get("marketCap")),
        }
        try:
            cal = t.calendar
            dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if dates:
                upcoming = [d for d in dates if d >= date.today()]
                if upcoming:
                    out["days_to_event"] = (min(upcoming) - date.today()).days
        except Exception:
            pass
    except Exception as exc:
        print("  [warn] fundamentals failed for " + yahoo_ticker + ": " + str(exc))
    return out


# ---- core logic (pure: easy to test) ---------------------------------------

def flipped_conditions(old_conds, new_conds, want_ok):
    # Labels of checklist items that flipped to `want_ok` since the last run.
    old = {c["key"]: c["ok"] for c in (old_conds or [])}
    return [c["label"] for c in new_conds
            if c["ok"] is want_ok and c["key"] in old and old[c["key"]] is (not want_ok)]


def run(tracked, fetch_hist, fetch_fund, companies, old, symbol_map, bench_df):
    names = {}
    bse_by_id = {}
    for c in companies:
        names[c["ticker"]] = c["name"]
        if c.get("exchange") == "BSE" and c.get("symbol"):
            bse_by_id[c["symbol"].upper()] = c["ticker"][:-3]

    bench_close = bench_df["Close"] if bench_df is not None else None
    ref_date = bench_close.index[-1] if bench_close is not None and len(bench_close) else None

    def fetch_checked(ticker):
        df = fetch_hist(ticker)
        if df is None:
            return None
        if ref_date is not None and (ref_date - df.index[-1]).days > STALE_DAYS:
            print("  [skip] " + ticker + " last traded " + str(df.index[-1].date()) + " - stale")
            return None
        return df

    old_stocks = (old or {}).get("stocks", {})
    stocks, unresolved, changes = {}, [], []
    new_map = {}

    for raw in tracked:
        key = str(raw).strip().upper()
        if not key or key in stocks:
            continue
        print("Scanning " + key + "...")
        yahoo, df = symbols.resolve(key, fetch_checked, bse_by_id, symbol_map.get(key))
        if yahoo is None:
            print("  [unresolved] " + key)
            unresolved.append(key)
            continue
        new_map[key] = yahoo

        fund = fetch_fund(yahoo)
        res = sig_engine.evaluate_with_history(df, bench_close, fund)
        res["symbol"] = key
        res["yahoo"] = yahoo
        res["exchange"] = symbols.exchange_of(yahoo)
        res["name"] = names.get(yahoo) or fund.get("name") or key
        if fund:
            res["fundamentals"] = {k: (round(v, 4) if isinstance(v, float) else v)
                                   for k, v in fund.items() if k != "name" and v is not None}

        prev = old_stocks.get(key) or {}
        prev_confirmed = prev.get("confirmed")
        today, yday = res["signal"], res.get("signal_1")
        if today == "N/A":
            confirmed = prev_confirmed
        elif prev_confirmed is None or today == yday:
            confirmed = today
        else:
            confirmed = prev_confirmed
        res["confirmed"] = confirmed

        if prev_confirmed and confirmed and confirmed != prev_confirmed:
            going_down = sig_engine.LABELS.index(confirmed) < sig_engine.LABELS.index(prev_confirmed)
            labels = flipped_conditions(prev.get("conditions"), res["conditions"], want_ok=not going_down)
            why = ", ".join(labels[:2])
            if going_down:
                why = ("now failing: " + why) if why else (res["exit_flags"][0] if res["exit_flags"] else "")
            else:
                why = ("now passing: " + why) if why else ""
            changes.append({"symbol": key, "name": res["name"], "from": prev_confirmed, "to": confirmed,
                            "price": res.get("price"), "why": why})
        stocks[key] = res
        time.sleep(0.2)

    market = sig_engine.market_regime(bench_close)
    market["index"] = "NIFTY 50"
    market["as_of"] = str(ref_date.date()) if ref_date is not None else None
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": market["as_of"],
        "market": market,
        "stocks": stocks,
        "unresolved": unresolved,
        "changes": changes,
    }, new_map


def main():
    tracked = load_json(TRACKED_PATH, {}).get("tickers", [])
    if not tracked:
        print("[error] tracked.json has no tickers.")
        return 1
    companies = load_json(COMPANIES_PATH, {}).get("companies", [])
    old = load_json(SIGNALS_PATH, None)
    symbol_map = load_json(SYMBOL_MAP_PATH, {})

    print("Fetching benchmark " + BENCHMARK + "...")
    bench_df = fetch_history(BENCHMARK)
    if bench_df is None:
        print("[warn] benchmark unavailable - relative strength and market regime will be blank.")

    out, new_map = run(tracked, fetch_history, fetch_fundamentals, companies, old, symbol_map, bench_df)
    if not out["stocks"]:
        print("[error] no stocks could be scanned - leaving previous data untouched.")
        return 1

    os.makedirs(os.path.dirname(SIGNALS_PATH), exist_ok=True)
    with open(SIGNALS_PATH, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    with open(SYMBOL_MAP_PATH, "w") as f:
        json.dump(new_map, f, indent=1, sort_keys=True)

    print("Wrote " + str(len(out["stocks"])) + " signals, " + str(len(out["changes"])) + " change(s), "
          + str(len(out["unresolved"])) + " unresolved: " + ", ".join(out["unresolved"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
