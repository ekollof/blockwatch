#!/usr/bin/python3
"""Demo helper for the Blockwatch screenshot.

It serves a committed fictional report for `status` and `poll` and touches no
user config or state. `demo/run` installs it temporarily over the real helper
and restores the real one from a backup on exit.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKER = "/tmp/blockwatch-demo-served"


def main():
    args = sys.argv[1:]
    if "chart" in args:
        command = "chart"
    elif args:
        command = args[-1]
    else:
        command = ""
    if command not in ("status", "poll", "chart"):
        print(json.dumps({"ok": False, "error": "demo helper: unsupported command"}))
        return 1

    report = json.loads((HERE / "demo-report.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if command == "chart":
        chart = report.get("chart")
        if not isinstance(chart, dict):
            print(json.dumps({"ok": False, "error": "demo helper: no chart fixture"}))
            return 1
        chart["fetchedAt"] = now
        # The demo report is fictional; match the panel's fiat so the card
        # renders whichever currency the bar entry is set to.
        currency = "USD"
        if "--fiat" in args:
            index = args.index("--fiat")
            if index + 1 < len(args):
                currency = str(args[index + 1]).upper()
        chart["currency"] = currency
        chart["symbol"] = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥",
                           "CAD": "CA$", "AUD": "A$", "CHF": "CHF",
                           "CNY": "CN¥", "INR": "₹"}.get(currency, currency)
        chart["decimals"] = 0 if currency == "JPY" else 2
        print(json.dumps(chart, ensure_ascii=False, separators=(",", ":")))
        return 0

    report["checkedAt"] = now
    report["events"] = []
    report["errors"] = []
    for row in report.get("addresses", []):
        row["newEvents"] = []
    try:
        Path(MARKER).write_text(command + "\n", encoding="utf-8")
    except OSError:
        pass
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
