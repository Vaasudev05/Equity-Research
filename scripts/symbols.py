# symbols.py
# Turns the plain symbols you type in your lists (BEL, M&M, ALPEXSOLAR-SM, ...)
# into Yahoo Finance tickers, trying NSE first and then BSE.
#
#   BEL            -> BEL.NS
#   some BSE-only  -> <scrip code>.BO   (looked up in companies.json)
#   BRITTANIA      -> BRITANNIA.NS      (known spelling fix, see ALIASES)
#
# The resolver itself does no network I/O: build_signals.py passes in a
# `fetch` callable that returns price history (or None) for a Yahoo ticker.

import re

# Spelling slips in the symbol list -> the real exchange symbol.
# Add to this when the pipeline reports an unresolved symbol.
ALIASES = {
    "BRITTANIA": "BRITANNIA",
    "HINDUILVR": "HINDUNILVR",
}

# NSE series suffixes people copy from the exchange (SME, trade-for-trade...)
_SERIES_SUFFIX = re.compile(r"-(SM|BE|BZ|ST|SZ|N\d)$")


def clean(symbol):
    s = str(symbol).strip().upper().replace(" ", "")
    if s.endswith(".NS") or s.endswith(".BO"):
        return s
    s = _SERIES_SUFFIX.sub("", s)
    return ALIASES.get(s, s)


def candidates(symbol, bse_by_id=None, previously_resolved=None):
    # Ordered list of Yahoo tickers to try for one symbol.
    s = clean(symbol)
    if s.endswith(".NS") or s.endswith(".BO"):
        return [s]
    out = []
    if previously_resolved:
        out.append(previously_resolved)
    out.append(s + ".NS")
    code = (bse_by_id or {}).get(s)
    if code:
        out.append(code + ".BO")
    out.append(s + ".BO")
    seen = set()
    return [x for x in out if not (x in seen or seen.add(x))]


def exchange_of(yahoo_ticker):
    if yahoo_ticker.endswith(".NS"):
        return "NSE"
    if yahoo_ticker.endswith(".BO"):
        return "BSE"
    return "?"


def resolve(symbol, fetch, bse_by_id=None, previously_resolved=None):
    # Returns (yahoo_ticker, history) for the first candidate whose history
    # `fetch` accepts, or (None, None) if none work.
    for cand in candidates(symbol, bse_by_id, previously_resolved):
        hist = fetch(cand)
        if hist is not None:
            return cand, hist
    return None, None
