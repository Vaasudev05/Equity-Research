# Tests for the signal engine, symbol resolver, change detection and alerts.

import json
import unittest
from unittest import mock

import numpy as np
import pandas as pd

import helpers
import build_signals
import notify
import signals as sg
import symbols


def bench_from(df, drift=0.0004, seed=9):
    b = helpers.make_ohlcv(n=len(df), drift=drift, vol=0.008, seed=seed, start=str(df.index[0].date()))
    return b["Close"]


class SignalLogic(unittest.TestCase):
    def test_strong_uptrend_is_a_buy(self):
        df = helpers.trending_up()
        res = sg.evaluate(df, bench_from(df))
        self.assertIn(res["signal"], ("BUY", "STRONG BUY"))
        self.assertGreaterEqual(res["score"] / res["possible"], 0.6)

    def test_downtrend_is_a_sell_with_exit_flags(self):
        df = helpers.trending_down()
        res = sg.evaluate(df, bench_from(df))
        self.assertEqual(res["signal"], "SELL")
        self.assertIn("Closed below 50 EMA", res["exit_flags"])

    def test_range_bound_market_rarely_gives_strong_buy(self):
        # Trend indicators lag, so a range will still produce some false
        # signals; the checklist should keep STRONG BUY the exception.
        df = helpers.sideways()
        b = bench_from(df)
        sigs = [sg.evaluate(df.iloc[:end], b.iloc[:end])["signal"] for end in range(120, 300, 3)]
        self.assertLess(sigs.count("STRONG BUY") / len(sigs), 0.2)

    def test_short_history_gives_na(self):
        res = sg.evaluate(helpers.make_ohlcv(n=40))
        self.assertEqual(res["signal"], "N/A")

    def test_no_200_day_history_skips_that_rule(self):
        df = helpers.trending_up(n=120)
        res = sg.evaluate(df, bench_from(df))
        c = {x["key"]: x for x in res["conditions"]}
        self.assertIsNone(c["above_sma200"]["ok"])
        self.assertEqual(res["possible"], 9)
        self.assertIn("Short history", res["flags"])

    def test_missing_benchmark_skips_relative_strength(self):
        res = sg.evaluate(helpers.trending_up())
        c = {x["key"]: x for x in res["conditions"]}
        self.assertIsNone(c["rel_strength"]["ok"])

    def test_extreme_pe_caps_strong_buy(self):
        df = helpers.trending_up()
        bench = bench_from(df)
        plain = sg.evaluate(df, bench)
        pricey = sg.evaluate(df, bench, {"pe": 700})
        if plain["signal"] == "STRONG BUY":
            self.assertEqual(pricey["signal"], "BUY")
        self.assertTrue(any("P/E 700" in c for c in pricey["cautions"]))

    def test_bear_market_downgrades_buys(self):
        df = helpers.trending_up()
        bear = bench_from(df, drift=-0.003, seed=21)  # falling index -> below its 200 SMA
        res = sg.evaluate(df, bear)
        self.assertEqual(res["regime"], "Bear")
        base = sg.evaluate(df, bench_from(df))
        self.assertLessEqual(sg.LABELS.index(res["signal"]), sg.LABELS.index(base["signal"]))
        self.assertIn("Weak market", res["flags"])

    def test_atr_stop_is_below_price_in_uptrend(self):
        df = helpers.trending_up()
        res = sg.evaluate(df, bench_from(df))
        self.assertLess(res["stop"], res["price"])
        self.assertFalse(res["stop_breached"])
        self.assertGreater(res["risk_pct"], 0)

    def test_thin_volume_flag(self):
        df = helpers.trending_up()
        df["Volume"] = 100.0  # Rs ~10k a day
        self.assertIn("Thin volume", sg.evaluate(df)["flags"])

    def test_json_safe(self):
        res = sg.evaluate_with_history(helpers.trending_up(), bench_from(helpers.trending_up()))
        json.dumps(res)  # no NaN/numpy types should survive

    def test_history_signals_present(self):
        res = sg.evaluate_with_history(helpers.trending_up())
        self.assertIn(res["signal_1"], sg.LABELS + ["N/A"])
        self.assertIn(res["signal_2"], sg.LABELS + ["N/A"])

    def test_breakout_detected(self):
        df = helpers.sideways()
        prior_high = df.Close.iloc[-56:-1].max()
        self.assertFalse(sg.evaluate(df)["ind"]["breakout55"] and df.Close.iloc[-1] <= prior_high)
        # push the last close well above the prior 55-day range
        df.iloc[-1, df.columns.get_loc("Close")] = prior_high * 1.05
        df.iloc[-1, df.columns.get_loc("High")] = df.Close.iloc[-1] * 1.01
        res = sg.evaluate(df)
        self.assertTrue(res["ind"]["breakout55"])
        self.assertTrue(res["ind"]["breakout20"])
        self.assertEqual(res["ind"]["days_since_breakout"], 0)
        self.assertTrue({c["key"]: c for c in res["conditions"]}["breakout"]["ok"])


class Resolver(unittest.TestCase):
    def test_aliases_and_series_suffix(self):
        self.assertEqual(symbols.clean("brittania"), "BRITANNIA")
        self.assertEqual(symbols.clean("ALPEXSOLAR-SM"), "ALPEXSOLAR")
        self.assertEqual(symbols.clean("M&M"), "M&M")
        self.assertEqual(symbols.clean("INFY.NS"), "INFY.NS")

    def test_nse_first_then_bse(self):
        cands = symbols.candidates("KANOHAR", {"KANOHAR": "539999"})
        self.assertEqual(cands, ["KANOHAR.NS", "539999.BO", "KANOHAR.BO"])

    def test_previously_resolved_goes_first(self):
        self.assertEqual(symbols.candidates("BEL", None, "BEL.BO")[0], "BEL.BO")

    def test_resolve_falls_back_to_bse(self):
        seen = []

        def fetch(t):
            seen.append(t)
            return "df" if t.endswith(".BO") else None

        yahoo, hist = symbols.resolve("ZZZ", fetch)
        self.assertEqual(yahoo, "ZZZ.BO")
        self.assertEqual(seen, ["ZZZ.NS", "ZZZ.BO"])

    def test_resolve_unfound(self):
        self.assertEqual(symbols.resolve("NOPE", lambda t: None), (None, None))
        self.assertEqual(symbols.exchange_of("X.NS"), "NSE")
        self.assertEqual(symbols.exchange_of("500002.BO"), "BSE")


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.up = helpers.trending_up()
        self.down = helpers.trending_down()
        self.bench = pd.DataFrame({"Close": bench_from(self.up)})
        self.companies = [
            {"ticker": "UPCO.NS", "name": "Up Company Ltd"},
            {"ticker": "540001.BO", "name": "Bse Only Ltd", "exchange": "BSE", "symbol": "BSEONLY"},
        ]
        self.data = {"UPCO.NS": self.up, "540001.BO": self.up, "DOWNCO.NS": self.down}

    def _run(self, tracked, old=None, symbol_map=None, data=None):
        data = data or self.data
        return build_signals.run(tracked, lambda t: data.get(t), lambda t: {}, self.companies,
                                 old, symbol_map or {}, self.bench)

    def test_resolves_both_exchanges_and_reports_unresolved(self):
        out, new_map = self._run(["UPCO", "BSEONLY", "DOWNCO", "GHOST"])
        self.assertEqual(set(out["stocks"]), {"UPCO", "BSEONLY", "DOWNCO"})
        self.assertEqual(out["stocks"]["BSEONLY"]["yahoo"], "540001.BO")
        self.assertEqual(out["stocks"]["BSEONLY"]["exchange"], "BSE")
        self.assertEqual(out["stocks"]["UPCO"]["name"], "Up Company Ltd")
        self.assertEqual(out["unresolved"], ["GHOST"])
        self.assertEqual(new_map["BSEONLY"], "540001.BO")
        json.dumps(out)

    def test_first_run_has_no_changes(self):
        out, _ = self._run(["UPCO"])
        self.assertEqual(out["changes"], [])
        self.assertEqual(out["stocks"]["UPCO"]["confirmed"], out["stocks"]["UPCO"]["signal"])

    def test_change_requires_two_day_confirmation(self):
        out1, _ = self._run(["UPCO"])
        prev = json.loads(json.dumps(out1))
        prev["stocks"]["UPCO"]["confirmed"] = "SELL"  # pretend yesterday's confirmed state was SELL
        prev["stocks"]["UPCO"]["conditions"] = [dict(c, ok=False) for c in prev["stocks"]["UPCO"]["conditions"]]

        out2, _ = self._run(["UPCO"], old=prev)
        today, yday = out2["stocks"]["UPCO"]["signal"], out2["stocks"]["UPCO"]["signal_1"]
        if today == yday:
            self.assertEqual(len(out2["changes"]), 1)
            ch = out2["changes"][0]
            self.assertEqual((ch["symbol"], ch["from"]), ("UPCO", "SELL"))
            self.assertTrue(ch["why"].startswith("now passing"))
        else:
            self.assertEqual(out2["changes"], [])
            self.assertEqual(out2["stocks"]["UPCO"]["confirmed"], "SELL")

    def test_symbol_map_used_first(self):
        calls = []
        build_signals.run(["UPCO"], lambda t: (calls.append(t), self.up)[1], lambda t: {}, self.companies,
                          None, {"UPCO": "UPCO.NS"}, self.bench)
        self.assertEqual(calls[0], "UPCO.NS")

    def test_stale_ticker_is_rejected(self):
        stale = self.up.copy()
        stale.index = stale.index - pd.Timedelta(days=60)
        out, _ = self._run(["UPCO"], data={"UPCO.NS": stale})
        self.assertEqual(out["unresolved"], ["UPCO"])

    def test_works_without_benchmark(self):
        out, _ = build_signals.run(["UPCO"], lambda t: self.up, lambda t: {}, self.companies, None, {}, None)
        self.assertEqual(out["market"]["regime"], "Unknown")
        self.assertEqual(len(out["stocks"]), 1)

    def test_clean_history(self):
        df = self.up.copy()
        df.index = df.index.tz_localize("Asia/Kolkata")
        df.iloc[5, 3] = np.nan
        cleaned = build_signals.clean_history(df)
        self.assertIsNone(cleaned.index.tz)
        self.assertEqual(len(cleaned), len(df) - 1)
        self.assertIsNone(build_signals.clean_history(df.iloc[:10]))


class Alerts(unittest.TestCase):
    changes = [
        {"symbol": "BEL", "from": "BUY", "to": "HOLD", "price": 410.5, "why": "now failing: MACD above signal line"},
        {"symbol": "GAIL", "from": "HOLD", "to": "SELL", "price": 180.0, "why": "Closed below 50 EMA"},
    ]

    def test_message_and_priority(self):
        title, body, prio = notify.build_message(self.changes)
        self.assertIn("GAIL", title)
        self.assertEqual(prio, 4)
        self.assertIn("BEL: BUY -> HOLD @ 410.5", body)

    def test_filter_to_my_tickers(self):
        title, body, prio = notify.build_message(self.changes, {"BEL"})
        self.assertNotIn("GAIL", body)
        self.assertEqual(prio, 3)
        self.assertIsNone(notify.build_message(self.changes, {"INFY"}))
        self.assertIsNone(notify.build_message([]))

    def test_no_topic_sends_nothing(self):
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch("notify.requests.post") as post:
            self.assertEqual(notify.main(), 0)
            post.assert_not_called()

    def test_send_posts_json(self):
        with mock.patch("notify.requests.post") as post:
            notify.send("my-topic", "T", "B ₹1", 3)
            args, kwargs = post.call_args
            self.assertEqual(args[0], "https://ntfy.sh/")
            self.assertEqual(kwargs["json"]["topic"], "my-topic")
            self.assertEqual(kwargs["json"]["message"], "B ₹1")


if __name__ == "__main__":
    unittest.main()
