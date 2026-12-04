"""Price history for the panel chart.

One CoinGecko market_chart request per coin, range and fiat currency. The
request contains a coin id and a currency code, never an address, label or
key. The series is downsampled to a sparkline-sized list; the service caches
the result for five minutes, so opening the panel does not hammer the API.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from . import http
from .rates import COIN_IDS, FIATS, normalize_fiat
from .util import BlockwatchError, require_dict, require_list

RANGES = {
    "1D": "1",
    "1W": "7",
    "1M": "30",
    "1Y": "365",
}

COIN_NAMES = {
    "BTC": "Bitcoin",
    "LTC": "Litecoin",
    "DOGE": "Dogecoin",
    "ETH": "Ethereum",
    "SOL": "Solana",
    "XMR": "Monero",
}

MAX_POINTS = 120
MAX_SOURCE_POINTS = 100_000


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BlockwatchError("chart price is not a number")
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        raise BlockwatchError("chart price is not a number") from None
    if not math.isfinite(price) or price <= 0:
        raise BlockwatchError("chart price is out of range")
    return price


def downsample(points, limit=MAX_POINTS):
    """Keep the shape and both endpoints of a long series."""
    if len(points) <= limit:
        return list(points)
    step = (len(points) - 1) / (limit - 1)
    out = []
    previous = -1
    for index in range(limit):
        position = round(index * step)
        if position == previous:
            continue
        out.append(points[position])
        previous = position
    return out


def fetch_chart(coin, fiat, range_code):
    coin = str(coin or "").upper()
    if coin not in COIN_IDS:
        raise BlockwatchError("unknown coin for the chart")
    range_code = str(range_code or "").upper()
    days = RANGES.get(range_code)
    if days is None:
        raise BlockwatchError("unknown chart range")
    currency = normalize_fiat(fiat)
    url = (f"https://api.coingecko.com/api/v3/coins/{COIN_IDS[coin]}/market_chart"
           f"?vs_currency={currency.lower()}&days={days}")
    document = require_dict(
        http.request_json(url, timeout=20, max_bytes=4_000_000),
        "chart response")
    raw = require_list(document.get("prices"), "prices", limit=MAX_SOURCE_POINTS)

    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            points.append(_price(item[1]))
        except BlockwatchError:
            continue
    if len(points) < 2:
        raise BlockwatchError("chart provider returned too little history")

    points = downsample(points)
    first = points[0]
    last = points[-1]
    change = last - first
    percent = (change / first * 100.0) if first else 0.0
    if not math.isfinite(change) or not math.isfinite(percent):
        raise BlockwatchError("chart change is out of range")
    info = FIATS[currency]
    return {
        "ok": True,
        "coin": coin,
        "name": COIN_NAMES.get(coin, coin),
        "currency": currency,
        "symbol": info["symbol"],
        "decimals": info["decimals"],
        "range": range_code,
        "points": points,
        "first": first,
        "last": last,
        "change": change,
        "changePercent": percent,
        "fetchedAt": _now(),
    }
