# signals.py
# Turns a stock's daily OHLCV history into a transparent Buy / Hold / Sell
# signal. Every rule below is one point on a checklist the dashboard shows
# (tick or cross), so you can always see *why* a stock got its signal.
#
# Layers, in order:
#   1. Checklist score   - trend, strength, momentum, volume, relative
#                          strength vs Nifty, breakout structure.
#   2. Market regime     - Nifty below its 200-day average downgrades buys.
#   3. Entry quality     - overbought / stretched stocks cap at BUY, not
#                          STRONG BUY (wait for a pullback).
#   4. Valuation gate    - extreme P/E caps at BUY. Other fundamentals only
#                          show as cautions; they do not change the signal.
#   5. Risk levels       - ATR-based initial stop and trailing stop.
#
# Thresholds sit at the top of the file so they are easy to tune after
# back-testing. These are rules of thumb, not a guarantee of anything.

import numpy as np
import pandas as pd

import indicators as ind

# ---- tunable thresholds ----------------------------------------------
MIN_BARS = 60               # below this we do not issue a signal
ADX_TREND = 25              # ADX above this = a real trend
RSI_LOW, RSI_HIGH = 50, 70  # healthy momentum zone
RSI_EXTENDED = 70           # above this = overbought / stretched
EXTENDED_VS_EMA50 = 1.20    # close more than 20% above 50 EMA = stretched
STRONG_BUY_RATIO = 0.8
BUY_RATIO = 0.6
HOLD_RATIO = 0.4
BREAKOUT_WINDOW = 55        # breakout = close above the prior 55-session high
BREAKOUT_LOOKBACK = 3       # ...within the last 3 sessions
VOL_SPIKE = 1.5             # volume vs 20-day average counted as a spike
ATR_INITIAL_MULT = 2.0      # initial stop = close - 2 x ATR
ATR_TRAIL_MULT = 3.0        # trailing stop = 22-day high - 3 x ATR
PE_CAUTION = 75             # trailing P/E above this caps STRONG BUY at BUY
DEBT_EQUITY_CAUTION = 200   # yfinance reports D/E in percent (200 = 2.0x)
LOW_ROE = 0.08
THIN_TRADED_VALUE = 1e7     # < Rs 1 crore average daily traded value
EVENT_WARN_DAYS = 10

LABELS = ["SELL", "HOLD", "BUY", "STRONG BUY"]


def _f(x, digits=2):
    # numpy float -> plain float rounded, NaN -> None (valid JSON)
    if x is None:
        return None
    try:
        if np.isnan(x):
            return None
    except TypeError:
        return None
    return round(float(x), digits)


def market_regime(bench_close):
    # bench_close: pandas Series of Nifty closes, ascending.
    out = {"regime": "Unknown"}
    if bench_close is None or len(bench_close) < 50:
        return out
    c = bench_close.to_numpy(dtype=float)
    s50 = ind.sma(c, 50)[-1]
    s200 = ind.sma(c, 200)[-1] if len(c) >= 200 else np.nan
    out.update({
        "close": _f(c[-1]), "sma50": _f(s50), "sma200": _f(s200),
        "ret_63d": _f((c[-1] / c[-64] - 1) * 100) if len(c) > 63 else None,
    })
    if np.isnan(s200):
        out["regime"] = "Bull" if c[-1] > s50 else "Neutral"
    elif c[-1] < s200:
        out["regime"] = "Bear"
    elif s50 > s200 and c[-1] > s50:
        out["regime"] = "Bull"
    else:
        out["regime"] = "Neutral"
    return out


def _cond(key, label, ok, detail):
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def _crossed(a, b, lookback, bullish):
    # True if series a crossed b (up if bullish else down) in the last
    # `lookback` sessions.
    n = len(a)
    for i in range(n - lookback, n):
        if i < 1 or np.isnan(a[i]) or np.isnan(b[i]) or np.isnan(a[i - 1]) or np.isnan(b[i - 1]):
            continue
        if bullish and a[i] > b[i] and a[i - 1] <= b[i - 1]:
            return True
        if (not bullish) and a[i] < b[i] and a[i - 1] >= b[i - 1]:
            return True
    return False


def evaluate(df, bench=None, fundamentals=None):
    # df: DataFrame with Open/High/Low/Close/Volume, ascending DatetimeIndex.
    # bench: Series of benchmark (Nifty) closes. fundamentals: optional dict.
    n = len(df)
    if n < MIN_BARS:
        return {"signal": "N/A", "score": None, "possible": None, "conditions": [],
                "flags": ["Short history"], "cautions": [], "exit_flags": [],
                "note": "Only " + str(n) + " sessions of data - too new for a reliable signal."}

    o = df["Open"].to_numpy(float)
    h = df["High"].to_numpy(float)
    l = df["Low"].to_numpy(float)
    c = df["Close"].to_numpy(float)
    v = df["Volume"].to_numpy(float)
    last = n - 1

    ema10, ema20, ema50 = ind.ema(c, 10), ind.ema(c, 20), ind.ema(c, 50)
    sma200 = ind.sma(c, 200) if n >= 200 else np.full(n, np.nan)
    has200 = not np.isnan(sma200[last])
    macd_line, macd_sig, macd_hist = ind.macd(c)
    rsi14 = ind.rsi(c, 14)
    adx14, pdi, mdi = ind.adx(h, l, c, 14)
    atr14 = ind.atr(h, l, c, 14)
    obv = ind.obv(c, v)
    obv_ema = ind.ema(obv, 20)

    price = c[last]
    day_chg = (c[last] / c[last - 1] - 1) * 100 if n > 1 else 0.0

    # ---- new indicators ------------------------------------------------
    # relative strength vs Nifty (percentage points over 63 / 126 sessions)
    rs63 = rs126 = None
    if bench is not None and len(bench) > 0:
        b = bench.reindex(df.index).ffill().to_numpy(float)
        def rel(period):
            if n > period and not np.isnan(b[last]) and not np.isnan(b[last - period]) and b[last - period] > 0:
                return ((c[last] / c[last - period] - 1) - (b[last] / b[last - period] - 1)) * 100
            return None
        rs63, rs126 = rel(63), rel(126)

    regime = market_regime(bench.loc[:df.index[last]] if bench is not None else None)

    # breakout structure: a close above the prior N-session high. The 55-day
    # version is the one on the checklist (a 20-day high is cleared at the top
    # of almost every range, so it is shown for information only).
    def recent_breakout(window):
        days_since = None
        for i in range(last, max(last - 10, window) - 1, -1):
            if c[i] > c[i - window:i].max():
                days_since = last - i
                break
        return (days_since is not None and days_since < BREAKOUT_LOOKBACK), days_since

    breakout55, days_since_breakout = recent_breakout(BREAKOUT_WINDOW)
    breakout20, _ = recent_breakout(20)
    avg_vol20 = v[last - 20:last].mean() if n > 21 else np.nan
    vol_ratio = v[last] / avg_vol20 if avg_vol20 and not np.isnan(avg_vol20) else None
    high52 = c[-252:].max()
    pct_from_high = (c[last] / high52 - 1) * 100

    # ATR stops
    atr_now = atr14[last]
    stop_initial = price - ATR_INITIAL_MULT * atr_now if not np.isnan(atr_now) else None
    stop_trail = (h[-22:].max() - ATR_TRAIL_MULT * atr_now) if not np.isnan(atr_now) else None
    stop = None
    stop_breached = False
    if stop_initial is not None:
        stop = max(stop_initial, stop_trail)
        stop_breached = bool(price < stop_trail)

    # ---- checklist -------------------------------------------------------
    conds = []
    conds.append(_cond("above_ema50", "Price above 50 EMA", bool(price > ema50[last]),
                       "Close " + str(_f(price)) + " vs 50 EMA " + str(_f(ema50[last]))))
    if has200:
        conds.append(_cond("above_sma200", "Price above 200-day average", bool(price > sma200[last]),
                           "Close " + str(_f(price)) + " vs 200 SMA " + str(_f(sma200[last]))))
    else:
        conds.append(_cond("above_sma200", "Price above 200-day average", None, "Under 200 sessions of history"))
    conds.append(_cond("ema_trend", "10 EMA above 50 EMA", bool(ema10[last] > ema50[last]),
                       "10 EMA " + str(_f(ema10[last])) + " vs 50 EMA " + str(_f(ema50[last]))))
    a = adx14[last]
    conds.append(_cond("adx_trend", "ADX above " + str(ADX_TREND) + " (real trend)",
                       None if np.isnan(a) else bool(a > ADX_TREND), "ADX " + str(_f(a, 1))))
    conds.append(_cond("di_bull", "+DI above -DI (buyers in control)",
                       None if np.isnan(pdi[last]) else bool(pdi[last] > mdi[last]),
                       "+DI " + str(_f(pdi[last], 1)) + " / -DI " + str(_f(mdi[last], 1))))
    conds.append(_cond("macd_bull", "MACD above signal line", bool(macd_line[last] > macd_sig[last]),
                       "Histogram " + str(_f(macd_hist[last]))))
    r = rsi14[last]
    conds.append(_cond("rsi_zone", "RSI in " + str(RSI_LOW) + "-" + str(RSI_HIGH) + " zone",
                       None if np.isnan(r) else bool(RSI_LOW <= r <= RSI_HIGH),
                       "RSI " + str(_f(r, 1)) + (" (overbought)" if r > RSI_EXTENDED else "")))
    conds.append(_cond("obv_up", "Volume confirming (OBV above its 20 EMA)", bool(obv[last] > obv_ema[last]),
                       "Volume ratio " + (str(_f(vol_ratio, 1)) + "x" if vol_ratio else "n/a")))
    conds.append(_cond("rel_strength", "Beating Nifty over 3 months", None if rs63 is None else bool(rs63 > 0),
                       "vs Nifty: " + ((("+" if rs63 >= 0 else "") + str(_f(rs63, 1)) + " pts (3M)") if rs63 is not None else "n/a")
                       + ((", " + ("+" if rs126 >= 0 else "") + str(_f(rs126, 1)) + " pts (6M)") if rs126 is not None else "")))
    bk_detail = ("Closed above the prior " + str(BREAKOUT_WINDOW) + "-day high " + str(days_since_breakout) + " session(s) ago"
                 if breakout55 else str(_f(abs(pct_from_high), 1)) + "% below the 52-week high")
    conds.append(_cond("breakout", "Breakout above " + str(BREAKOUT_WINDOW) + "-day high", bool(breakout55), bk_detail))

    possible = sum(1 for x in conds if x["ok"] is not None)
    score = sum(1 for x in conds if x["ok"] is True)
    ratio = score / possible if possible else 0
    if ratio >= STRONG_BUY_RATIO:
        idx = 3
    elif ratio >= BUY_RATIO:
        idx = 2
    elif ratio >= HOLD_RATIO:
        idx = 1
    else:
        idx = 0
    raw_signal = LABELS[idx]

    # ---- overrides ---------------------------------------------------------
    flags = []
    extended = bool((not np.isnan(r) and r > RSI_EXTENDED) or price > ema50[last] * EXTENDED_VS_EMA50)
    if extended:
        flags.append("Extended")
        if idx == 3:
            idx = 2
    if regime["regime"] == "Bear":
        flags.append("Weak market")
        if idx >= 2:
            idx -= 1
    if not has200:
        flags.append("Short history")
    if np.nanmean(v[-20:] * c[-20:]) < THIN_TRADED_VALUE:
        flags.append("Thin volume")

    cautions = []
    fund = fundamentals or {}
    pe = fund.get("pe")
    if pe is not None and pe > PE_CAUTION:
        cautions.append("P/E " + str(round(pe)) + " - priced for perfection")
        if idx == 3:
            idx = 2
    eps = fund.get("eps")
    if eps is not None and eps < 0:
        cautions.append("Loss-making (negative EPS)")
    roe = fund.get("roe")
    if roe is not None and roe < LOW_ROE and (eps is None or eps >= 0):
        cautions.append("Low ROE " + str(round(roe * 100, 1)) + "%")
    de = fund.get("de")
    financial = "financ" in str(fund.get("sector") or "").lower()
    if de is not None and de > DEBT_EQUITY_CAUTION and not financial:
        cautions.append("High debt (D/E " + str(round(de / 100, 1)) + "x)")
    days_to_event = fund.get("days_to_event")
    if days_to_event is not None and 0 <= days_to_event <= EVENT_WARN_DAYS:
        cautions.append("Results due in " + str(days_to_event) + " day(s)")

    signal = LABELS[idx]

    # ---- exit watch (mostly useful for holdings) -----------------------------
    exit_flags = []
    if price < ema50[last]:
        exit_flags.append("Closed below 50 EMA")
    if _crossed(ema10, ema50, 3, bullish=False):
        exit_flags.append("10 EMA crossed below 50 EMA")
    if not np.isnan(mdi[last]) and not np.isnan(a) and mdi[last] > pdi[last] and a > 20:
        exit_flags.append("-DI above +DI with ADX " + str(_f(a, 0)))
    if _crossed(macd_line, macd_sig, 3, bullish=False):
        exit_flags.append("MACD crossed below signal")
    if stop_breached:
        exit_flags.append("Below trailing stop")

    # ---- plain-English note ----------------------------------------------------
    if signal == "STRONG BUY":
        note = "Trend, momentum and volume line up. Suggested stop " + str(_f(stop)) + "."
    elif signal == "BUY":
        if extended:
            note = "Trend is positive but stretched - better entry on a pullback toward " + str(_f(ema20[last])) + "."
        elif regime["regime"] == "Bear":
            note = "Setup is good but the Nifty is below its 200-day average - size down."
        else:
            note = "Trend positive. Suggested stop " + str(_f(stop)) + "."
    elif signal == "HOLD":
        note = "Mixed signals - no edge either way. Wait for the checklist to improve."
    else:
        note = "Trend is weak or broken. Avoid new buys; holders should review the exit levels."

    return {
        "signal": signal, "raw_signal": raw_signal, "score": score, "possible": possible,
        "price": _f(price), "change_pct": _f(day_chg), "date": str(df.index[last].date()),
        "conditions": conds, "flags": flags, "cautions": cautions, "exit_flags": exit_flags,
        "stop": _f(stop), "stop_initial": _f(stop_initial), "stop_trail": _f(stop_trail),
        "stop_breached": stop_breached,
        "risk_pct": _f((price - stop) / price * 100) if stop is not None and not stop_breached else None,
        "note": note,
        "ind": {
            "adx": _f(a, 1), "plus_di": _f(pdi[last], 1), "minus_di": _f(mdi[last], 1),
            "rsi": _f(r, 1), "macd": _f(macd_line[last], 2), "macd_signal": _f(macd_sig[last], 2),
            "macd_hist": _f(macd_hist[last], 2), "obv_above_ema": bool(obv[last] > obv_ema[last]),
            "vol_ratio": _f(vol_ratio, 2), "atr": _f(atr_now), "atr_pct": _f(atr_now / price * 100) if not np.isnan(atr_now) else None,
            "ema10": _f(ema10[last]), "ema20": _f(ema20[last]), "ema50": _f(ema50[last]), "sma200": _f(sma200[last]),
            "rs63": _f(rs63, 1), "rs126": _f(rs126, 1), "pct_from_52w_high": _f(pct_from_high, 1),
            "breakout20": breakout20, "breakout55": breakout55, "days_since_breakout": days_since_breakout,
        },
        "regime": regime["regime"],
        "spark": [round(float(x), 2) for x in c[-60:]],
    }


def evaluate_with_history(df, bench=None, fundamentals=None):
    # Evaluates today plus the two previous sessions so the pipeline can
    # require a signal to hold for two days before alerting.
    today = evaluate(df, bench, fundamentals)
    today["signal_1"] = evaluate(df.iloc[:-1], bench, fundamentals)["signal"] if len(df) > MIN_BARS else None
    today["signal_2"] = evaluate(df.iloc[:-2], bench, fundamentals)["signal"] if len(df) > MIN_BARS + 1 else None
    return today
