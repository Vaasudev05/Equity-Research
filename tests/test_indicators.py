# Checks the Python indicators against the JavaScript ones in docs/index.html
# (run with node on the same price series), plus a few hand-checkable values.
#
# Run all tests:  python -m unittest discover -s tests -v

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import numpy as np

import helpers
import indicators as ind

INDEX_HTML = os.path.join(helpers.ROOT, "docs", "index.html")


def js_indicators(df):
    # Pull computeEMA..computeADX straight out of index.html and run them.
    with open(INDEX_HTML, encoding="utf-8") as fh:
        src = fh.read()
    start = src.index("function computeEMA")
    end = src.index("async function loadTechnicals")
    funcs = src[start:end]
    runner = funcs + """
const d = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
const m = computeMACD(d.close);
const a = computeADX(d.high, d.low, d.close, 14);
console.log(JSON.stringify({
  ema10: computeEMA(d.close, 10), macd: m.macdLine, signal: m.signalLine, hist: m.histogram,
  rsi: computeRSI(d.close, 14), adx: a.adx, plusDI: a.plusDI, minusDI: a.minusDI
}));
"""
    tmp = tempfile.mkdtemp()
    try:
        with open(os.path.join(tmp, "data.json"), "w") as f:
            json.dump({"close": df.Close.tolist(), "high": df.High.tolist(), "low": df.Low.tolist()}, f)
        with open(os.path.join(tmp, "run.js"), "w") as f:
            f.write(runner)
        out = subprocess.run(["node", os.path.join(tmp, "run.js"), os.path.join(tmp, "data.json")],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)
    finally:
        shutil.rmtree(tmp)


def arr(lst):
    return np.array([np.nan if x is None else x for x in lst], dtype=float)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MatchesDashboardJavaScript(unittest.TestCase):
    def check(self, df):
        js = js_indicators(df)
        c, h, l = df.Close.to_numpy(), df.High.to_numpy(), df.Low.to_numpy()
        line, sig, hist = ind.macd(c)
        adx, pdi, mdi = ind.adx(h, l, c, 14)
        pairs = {
            "ema10": ind.ema(c, 10), "macd": line, "signal": sig, "hist": hist,
            "rsi": ind.rsi(c, 14), "adx": adx, "plusDI": pdi, "minusDI": mdi,
        }
        for name, py in pairs.items():
            np.testing.assert_allclose(py, arr(js[name]), rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=name)

    def test_uptrend(self):
        self.check(helpers.trending_up())

    def test_downtrend(self):
        self.check(helpers.trending_down())

    def test_random_walk(self):
        self.check(helpers.make_ohlcv(n=400, seed=11))


class HandChecked(unittest.TestCase):
    def test_sma(self):
        out = ind.sma([1, 2, 3, 4, 5], 3)
        self.assertTrue(np.isnan(out[1]))
        self.assertEqual(list(out[2:]), [2.0, 3.0, 4.0])

    def test_obv(self):
        out = ind.obv([10, 11, 10, 10, 12], [100, 50, 30, 20, 10])
        self.assertEqual(list(out), [0, 50, 20, 20, 30])

    def test_atr_constant_range(self):
        # Flat close, high-low always 2 -> every true range is 2 -> ATR is 2.
        n = 40
        c = np.full(n, 100.0)
        out = ind.atr(c + 1, c - 1, c, 14)
        self.assertAlmostEqual(out[-1], 2.0)
        self.assertTrue(np.isnan(out[13]))

    def test_rsi_all_gains_is_100(self):
        out = ind.rsi(np.arange(1.0, 40.0), 14)
        self.assertEqual(out[-1], 100.0)

    def test_rolling_max(self):
        out = ind.rolling_max([1, 3, 2, 5, 4], 3)
        self.assertEqual(list(out[2:]), [3, 5, 5])


if __name__ == "__main__":
    unittest.main()
