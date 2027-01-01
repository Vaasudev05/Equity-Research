# Shared helpers for the tests: synthetic price series generators.

import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def make_ohlcv(n=300, drift=0.0005, vol=0.015, seed=1, start="2025-01-01", base=100.0, volume=1_000_000):
    # Random-walk OHLCV with a business-day index.
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    close = base * np.cumprod(1 + rets)
    open_ = np.concatenate([[base], close[:-1]]) * (1 + rng.normal(0, 0.003, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    vols = volume * (1 + rng.normal(0, 0.25, n)).clip(0.2)
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close, "Volume": vols}, index=idx)


def trending_up(n=300, seed=3):
    # Steady uptrend with rising volume on up days.
    df = make_ohlcv(n=n, drift=0.0030, vol=0.008, seed=seed)
    return df


def trending_down(n=300, seed=4):
    return make_ohlcv(n=n, drift=-0.0030, vol=0.008, seed=seed)


def sideways(n=300, seed=5):
    # Noisy mean-reverting range (Ornstein-Uhlenbeck style) around 100.
    rng = np.random.default_rng(seed)
    close = np.empty(n)
    x = 100.0
    for i in range(n):
        x += -0.08 * (x - 100.0) + rng.normal(0, 1.1)
        close[i] = x
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.5, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.5, n))
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                         "Volume": np.full(n, 1_000_000.0)}, index=idx)
