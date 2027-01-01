# notify.py
# Sends your phone a push notification (via the free ntfy app) when a stock's
# confirmed signal changed in the latest run. build_signals.py has already
# worked out the changes and stored them in data/signals.json.
#
# Setup (5 minutes, no account needed):
#   1. Install the "ntfy" app on your phone.
#   2. Subscribe to a long random topic name, e.g. vaasu-signals-k39dj2x
#   3. In the GitHub repo: Settings -> Secrets and variables -> Actions ->
#      New repository secret   NTFY_TOPIC = that topic name
#   Optional secret ALERT_TICKERS = BEL,GAIL,INFY   (comma separated; only
#   these generate alerts. Leave it out to be told about every tracked stock.)
#
# Without NTFY_TOPIC this script does nothing, so it is safe to leave in
# the workflow.

import json
import os
import sys

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIGNALS_PATH = os.path.join(ROOT_DIR, "data", "signals.json")
NTFY_URL = "https://ntfy.sh/"
MAX_LINES = 15


def build_message(changes, alert_filter=None):
    # Returns (title, body, priority) or None if there is nothing to say.
    rows = [c for c in changes if not alert_filter or c["symbol"] in alert_filter]
    if not rows:
        return None
    urgent = [c for c in rows if c["to"] == "SELL"]
    lines = []
    for c in rows[:MAX_LINES]:
        line = c["symbol"] + ": " + c["from"] + " -> " + c["to"]
        if c.get("price") is not None:
            line += " @ " + str(c["price"])
        if c.get("why"):
            line += " (" + c["why"] + ")"
        lines.append(line)
    if len(rows) > MAX_LINES:
        lines.append("...and " + str(len(rows) - MAX_LINES) + " more")
    title = ("Sell signal: " + ", ".join(c["symbol"] for c in urgent[:3])) if urgent \
        else "Signal changes: " + str(len(rows)) + " stock" + ("s" if len(rows) != 1 else "")
    return title, "\n".join(lines), 4 if urgent else 3


def send(topic, title, body, priority):
    # ntfy's JSON publish API (POST to the root URL) handles non-ASCII text.
    resp = requests.post(NTFY_URL, json={
        "topic": topic, "title": title, "message": body,
        "priority": priority, "tags": ["chart_with_upwards_trend"],
    }, timeout=20)
    resp.raise_for_status()


def main():
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print("NTFY_TOPIC not set - skipping phone notification.")
        return 0
    if not os.path.exists(SIGNALS_PATH):
        print("[warn] no signals.json to read.")
        return 0
    with open(SIGNALS_PATH) as f:
        data = json.load(f)
    alert_filter = {s.strip().upper() for s in os.environ.get("ALERT_TICKERS", "").split(",") if s.strip()}
    msg = build_message(data.get("changes", []), alert_filter or None)
    if not msg:
        print("No signal changes to report.")
        return 0
    title, body, priority = msg
    try:
        send(topic, title, body, priority)
        print("Sent: " + title)
    except Exception as exc:
        # A failed alert should never fail the whole data job.
        print("[warn] could not send notification: " + str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
