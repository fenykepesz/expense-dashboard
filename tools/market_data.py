"""Dollar rates and stock prices from free online sources.

Only a date and, for a price, the stock's symbol are sent. Nothing is saved
here: the app shows what was found and the user accepts it.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TIMEOUT_SECONDS = 10
DAYS_BACK = 12  # far enough to pass a weekend next to a holiday

RATE_URL = ("https://edge.boi.gov.il/FusionEdgeServer/sdmx/v2/data/dataflow/"
            "BOI.STATISTICS/EXR/1.0/RER_USD_ILS")
PRICE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"  # unofficial, may stop working


class LookupFailed(Exception):
    """Nothing usable was found. The message is shown to the user."""


def _get(url, params):
    request = urllib.request.Request(
        f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8-sig")


def usd_rate(date):
    """Shekels per dollar on `date`, or on the last day before it that has a
    rate: {"rate", "date"}. Source: Bank of Israel."""
    start = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=DAYS_BACK)).strftime("%Y-%m-%d")
    try:
        lines = _get(RATE_URL, {"startperiod": start, "endperiod": date, "format": "csv"}).strip().splitlines()
        header = lines[0].split(",")
        day, rate = header.index("TIME_PERIOD"), header.index("OBS_VALUE")
        rows = [line.split(",") for line in lines[1:]]
        found = max((r[day], float(r[rate])) for r in rows if r[rate] and start <= r[day] <= date)
    except (OSError, ValueError, IndexError) as e:
        raise LookupFailed("Could not get the dollar rate from the Bank of Israel.") from e
    return {"rate": found[1], "date": found[0]}


def usd_stock_price(symbol, date):
    """Price in dollars at the close of `date`, or of the last trading day
    before it: {"price", "date"}. Source: Yahoo Finance."""
    if not re.fullmatch(r"[A-Z0-9.^=-]{1,15}", symbol):
        raise LookupFailed(f"{symbol} does not look like a stock symbol.")
    day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    try:
        result = json.loads(_get(PRICE_URL + urllib.parse.quote(symbol), {
            "period1": int((day - timedelta(days=DAYS_BACK)).timestamp()),
            # Up to now, so that a split after `date` is seen
            "period2": int((datetime.now(timezone.utc) + timedelta(days=1)).timestamp()),
            "interval": "1d", "events": "split",
        }))["chart"]["result"][0]
        offset = result["meta"]["gmtoffset"]

        def exchange_day(timestamp):
            return datetime.fromtimestamp(timestamp + offset, timezone.utc).strftime("%Y-%m-%d")

        closes = zip(result["timestamp"], result["indicators"]["quote"][0]["close"])
        found = max((exchange_day(t), c) for t, c in closes if c is not None and exchange_day(t) <= date)
        splits = [exchange_day(s["date"]) for s in result.get("events", {}).get("splits", {}).values()]
        currency = result["meta"]["currency"]
    except urllib.error.HTTPError as e:
        raise LookupFailed(f"Yahoo Finance does not know {symbol}." if e.code == 404
                           else f"Could not get the price of {symbol} from Yahoo Finance.") from e
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise LookupFailed(f"Could not get the price of {symbol} from Yahoo Finance.") from e
    if currency != "USD":
        raise LookupFailed(f"Yahoo Finance does not list {symbol} in dollars.")
    if any(s > found[0] for s in splits):
        raise LookupFailed(f"{symbol} was split after this date, so its old price is not comparable.")
    return {"price": round(found[1], 4), "date": found[0]}
