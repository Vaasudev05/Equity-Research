# fetch_companies.py
# Builds companies.json, the list that powers the dashboard search box.
#
#   * every NSE listed equity   -> ticker "SYMBOL.NS"
#   * BSE-listed equities that are NOT also listed on NSE
#                               -> ticker "<scrip code>.BO", exchange "BSE"
#
# Stocks listed on both exchanges appear once, as NSE (that is where most of
# the volume is). BSE-only entries carry "exchange": "BSE" and "symbol" (the
# BSE short name) so search and the signal engine can find them.
#
# If the BSE list cannot be fetched (their API is stricter about non-browser
# requests than NSE's), the BSE entries from the previous companies.json are
# kept, so a bad run never deletes them. The NSE list is still required.
#
# Run locally with: python scripts/fetch_companies.py
# Also runs weekly via .github/workflows/update-companies.yml

import csv
import io
import json
import os
import sys

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_PATH = os.path.join(ROOT_DIR, "companies.json")

NSE_EQUITY_LIST_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
BSE_LIST_URL = ("https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w"
                "?Group=&Scripcode=&industry=&segment=Equity&status=Active")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
NSE_HEADERS = {"User-Agent": UA, "Accept": "text/csv,application/csv,*/*"}
BSE_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.bseindia.com/",
    "Origin": "https://www.bseindia.com",
}
MIN_PLAUSIBLE_BSE_ROWS = 500  # fewer than this means the response is not the real list


def parse_nse(csv_text):
    # Returns (companies, isins, symbols) from NSE's EQUITY_L.csv.
    reader = csv.reader(io.StringIO(csv_text.strip()))
    header = [h.strip() for h in next(reader, [])]
    try:
        symbol_idx = header.index("SYMBOL")
        name_idx = header.index("NAME OF COMPANY")
    except ValueError:
        raise ValueError("expected columns not found in NSE CSV header: " + str(header))
    isin_idx = next((i for i, h in enumerate(header) if "ISIN" in h.upper()), None)

    companies, isins, symbols = [], set(), set()
    for parts in reader:
        if len(parts) <= max(symbol_idx, name_idx):
            continue
        symbol = parts[symbol_idx].strip()
        name = parts[name_idx].strip()
        if not symbol or not name:
            continue
        companies.append({"ticker": symbol + ".NS", "name": name})
        symbols.add(symbol.upper())
        if isin_idx is not None and len(parts) > isin_idx and parts[isin_idx].strip():
            isins.add(parts[isin_idx].strip().upper())
    return companies, isins, symbols


def _pick(row, *names):
    # Case-insensitive field lookup, tolerant of small changes in BSE's keys.
    lowered = {str(k).lower(): v for k, v in row.items()}
    for n in names:
        v = lowered.get(n)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def parse_bse(rows, nse_isins, nse_symbols):
    # Keeps only BSE-listed equities that are not already in the NSE list.
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = _pick(row, "status")
        if status and status.lower() != "active":
            continue
        code = _pick(row, "scrip_cd", "scripcode", "scrip_code")
        sid = _pick(row, "scrip_id", "scripid").upper()
        name = _pick(row, "scrip_name", "issuer_name", "scripname")
        isin = _pick(row, "isin_number", "isin").upper()
        if not code or not sid or not name:
            continue
        if (isin and isin in nse_isins) or (not isin and sid in nse_symbols):
            continue
        ticker = code + ".BO"
        if ticker in seen:
            continue
        seen.add(ticker)
        out.append({"ticker": ticker, "name": name, "exchange": "BSE", "symbol": sid})
    return out


def fetch_bse_rows():
    resp = requests.get(BSE_LIST_URL, headers=BSE_HEADERS, timeout=45)
    resp.raise_for_status()
    rows = resp.json()
    if isinstance(rows, dict):  # some responses wrap the list
        rows = rows.get("Table") or rows.get("data") or []
    if not isinstance(rows, list) or len(rows) < MIN_PLAUSIBLE_BSE_ROWS:
        raise ValueError("BSE response did not look like the full scrip list")
    return rows


def previous_bse_entries():
    try:
        with open(OUTPUT_PATH) as f:
            return [c for c in json.load(f).get("companies", []) if c.get("exchange") == "BSE"]
    except (OSError, ValueError):
        return []


def main():
    print("Fetching NSE equity list...")
    try:
        response = requests.get(NSE_EQUITY_LIST_URL, headers=NSE_HEADERS, timeout=30)
        response.raise_for_status()
        nse, nse_isins, nse_symbols = parse_nse(response.text)
    except Exception as exc:
        print("[error] could not fetch NSE equity list: " + str(exc))
        print("[note] NSE sometimes blocks non-browser requests. If this")
        print("[note] keeps failing, the URL or headers may need updating.")
        sys.exit(1)
    if not nse:
        print("[error] unexpected empty response from NSE")
        sys.exit(1)

    print("Fetching BSE equity list...")
    try:
        bse = parse_bse(fetch_bse_rows(), nse_isins, nse_symbols)
        print("BSE-only listings found: " + str(len(bse)))
    except Exception as exc:
        bse = previous_bse_entries()
        print("[warn] could not fetch BSE list (" + str(exc) + ").")
        print("[warn] keeping " + str(len(bse)) + " BSE entries from the previous run.")

    companies = nse + bse
    with open(OUTPUT_PATH, "w") as f:
        json.dump({"companies": companies, "count": len(companies),
                   "nse_count": len(nse), "bse_only_count": len(bse)}, f, indent=2)
    print("Wrote " + str(len(companies)) + " companies (" + str(len(nse)) + " NSE + "
          + str(len(bse)) + " BSE-only) to " + OUTPUT_PATH)


if __name__ == "__main__":
    main()
