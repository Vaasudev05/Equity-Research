# indicators.py
# Pure indicator maths used by the daily signal engine. No network, no I/O.
#
# EMA, MACD, RSI and ADX/DI are deliberate ports of the functions already in
# docs/index.html (computeEMA, computeMACD, computeRSI, computeADX) so that the
# per-stock Technicals panel and the Portfolio view always agree. tests/ checks
# them against the JavaScript versions with node.
#
# All functions take and return numpy arrays of the same length as the input;
# positions where an indicator is not defined yet are NaN.

import numpy as np


def ema(values, period):
    # Seeded with the first value, same recursion as computeEMA in index.html.
    values = np.asarray(values, dtype=float)
    k = 2.0 / (period + 1)
    out = np.empty(len(values))
    prev = None
    for i, v in enumerate(values):
        if np.isnan(v):
            out[i] = np.nan if prev is None else prev
            continue
        prev = v if prev is None else v * k + prev * (1 - k)
        out[i] = prev
    return out


def sma(values, period):
    values = np.asarray(values, dtype=float)
    out = np.full(len(values), np.nan)
    if len(values) < period:
        return out
    csum = np.cumsum(np.insert(values, 0, 0.0))
    out[period - 1:] = (csum[period:] - csum[:-period]) / period
    return out


def macd(closes, fast=12, slow=26, signal=9):
    closes = np.asarray(closes, dtype=float)
    line = ema(closes, fast) - ema(closes, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def rsi(closes, period=14):
    # Wilder RSI, same as computeRSI in index.html.
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    out = np.full(n, np.nan)
    if n < period + 1:
        return out
    diffs = np.diff(closes)
    gain_sum = diffs[:period][diffs[:period] > 0].sum()
    loss_sum = -diffs[:period][diffs[:period] < 0].sum()
    avg_gain = gain_sum / period
    avg_loss = loss_sum / period
    out[period] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        gain = d if d > 0 else 0.0
        loss = -d if d < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return out


def _true_range(highs, lows, closes):
    n = len(closes)
    tr = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]))
    return tr


def adx(highs, lows, closes, period=14):
    # Returns (adx, plus_di, minus_di). Port of computeADX in index.html.
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0
    tr = _true_range(highs, lows, closes)

    def wilder(arr):
        out = np.full(n, np.nan)
        if n <= period:
            return out
        out[period] = arr[1:period + 1].sum()
        for i in range(period + 1, n):
            out[i] = out[i - 1] - out[i - 1] / period + arr[i]
        return out

    s_tr, s_pdm, s_mdm = wilder(tr), wilder(plus_dm), wilder(minus_dm)
    plus_di = np.full(n, np.nan)
    minus_di = np.full(n, np.nan)
    dx = np.full(n, np.nan)
    for i in range(period, n):
        if s_tr[i]:
            plus_di[i] = 100 * s_pdm[i] / s_tr[i]
            minus_di[i] = 100 * s_mdm[i] / s_tr[i]
            di_sum = plus_di[i] + minus_di[i]
            dx[i] = 100 * abs(plus_di[i] - minus_di[i]) / di_sum if di_sum else 0.0
    out = np.full(n, np.nan)
    first = period * 2
    if first < n:
        window = dx[period:first]
        window = window[~np.isnan(window)]
        out[first] = window.mean() if len(window) else np.nan
        for i in range(first + 1, n):
            prev = out[i - 1]
            out[i] = dx[i] if np.isnan(prev) else (prev * (period - 1) + dx[i]) / period
    return out, plus_di, minus_di


def atr(highs, lows, closes, period=14):
    # Wilder ATR: seeded with the mean of the first `period` true ranges.
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    out = np.full(n, np.nan)
    if n <= period:
        return out
    tr = _true_range(highs, lows, closes)
    out[period] = tr[1:period + 1].mean()
    for i in range(period + 1, n):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def obv(closes, volumes):
    closes = np.asarray(closes, dtype=float)
    volumes = np.asarray(volumes, dtype=float)
    out = np.zeros(len(closes))
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            out[i] = out[i - 1] + volumes[i]
        elif closes[i] < closes[i - 1]:
            out[i] = out[i - 1] - volumes[i]
        else:
            out[i] = out[i - 1]
    return out


def rolling_max(values, window):
    # Max over the trailing `window` values including the current one.
    values = np.asarray(values, dtype=float)
    out = np.full(len(values), np.nan)
    for i in range(window - 1, len(values)):
        out[i] = values[i - window + 1:i + 1].max()
    return out
