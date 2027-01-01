# Tests for the NSE + BSE company list builder (no network).

import json
import os
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts scripts/ on the path)
import fetch_companies as fc

NSE_CSV = (
    "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
    "RELIANCE,Reliance Industries Limited,EQ,29-NOV-1995,10,1,INE002A01018,10\n"
    "M&M,Mahindra & Mahindra Limited,EQ,01-JAN-1996,5,1,INE101A01026,5\n"
    '"QUOTED","Name, With Comma Limited",EQ,01-JAN-2000,1,1,INE999Z01011,1\n'
)

BSE_ROWS = [
    {"SCRIP_CD": "500325", "scrip_id": "RELIANCE", "Scrip_Name": "RELIANCE INDUSTRIES LTD.", "ISIN_NUMBER": "INE002A01018", "Status": "Active"},
    {"SCRIP_CD": "539999", "scrip_id": "KANOHAR", "Scrip_Name": "KANOHAR PACKAGING LTD", "ISIN_NUMBER": "INE000000001", "Status": "Active"},
    {"SCRIP_CD": "540000", "scrip_id": "OLDCO", "Scrip_Name": "SUSPENDED CO", "ISIN_NUMBER": "INE000000002", "Status": "Suspended"},
    {"SCRIP_CD": "540001", "scrip_id": "M&M", "Scrip_Name": "NO ISIN BUT SAME SYMBOL", "Status": "Active"},
    {"SCRIP_CD": "", "scrip_id": "BROKEN", "Scrip_Name": "NO CODE"},
    "not a dict",
]


class Companies(unittest.TestCase):
    def test_parse_nse_reads_isin_and_quoted_names(self):
        companies, isins, symbols = fc.parse_nse(NSE_CSV)
        self.assertEqual([c["ticker"] for c in companies], ["RELIANCE.NS", "M&M.NS", "QUOTED.NS"])
        self.assertEqual(companies[2]["name"], "Name, With Comma Limited")
        self.assertIn("INE002A01018", isins)
        self.assertIn("M&M", symbols)

    def test_bse_keeps_only_bse_only_active_listings(self):
        _, isins, symbols = fc.parse_nse(NSE_CSV)
        out = fc.parse_bse(BSE_ROWS, isins, symbols)
        self.assertEqual(out, [{"ticker": "539999.BO", "name": "KANOHAR PACKAGING LTD",
                                "exchange": "BSE", "symbol": "KANOHAR"}])

    def test_bse_failure_keeps_previous_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "companies.json")
            old_bse = {"ticker": "539999.BO", "name": "Kanohar", "exchange": "BSE", "symbol": "KANOHAR"}
            json.dump({"companies": [{"ticker": "X.NS", "name": "X"}, old_bse]}, open(path, "w"))
            resp = mock.Mock(text=NSE_CSV)
            resp.raise_for_status = lambda: None
            with mock.patch.object(fc, "OUTPUT_PATH", path), \
                    mock.patch.object(fc.requests, "get", return_value=resp), \
                    mock.patch.object(fc, "fetch_bse_rows", side_effect=RuntimeError("blocked")):
                fc.main()
            result = json.load(open(path))
            self.assertEqual(result["nse_count"], 3)
            self.assertEqual(result["bse_only_count"], 1)
            self.assertIn(old_bse, result["companies"])

    def test_implausibly_small_bse_response_is_rejected(self):
        resp = mock.Mock()
        resp.raise_for_status = lambda: None
        resp.json = lambda: BSE_ROWS
        with mock.patch.object(fc.requests, "get", return_value=resp):
            with self.assertRaises(ValueError):
                fc.fetch_bse_rows()


if __name__ == "__main__":
    unittest.main()
