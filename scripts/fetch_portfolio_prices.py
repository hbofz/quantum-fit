"""Download the portfolio sample's prices: daily closes adjusted for dividends and splits, from Yahoo Finance.

Usage: python scripts/fetch_portfolio_prices.py [OUT]

OUT defaults to samples/portfolio/daily_closes.csv. The file has a date column and one column per ticker, with only
the trading days on which every ticker has a close. Yahoo recomputes adjusted closes after each dividend or split, so
a later download can differ slightly from an earlier one.
"""
import csv
import json
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

TICKERS = ["AMD", "AVGO", "BAC", "COP", "CVX", "GS", "JNJ", "JPM", "KO", "MA", "MS", "MSFT", "NVDA", "PEP", "V", "XOM"]
FIRST, LAST = "2024-11-18", "2026-11-13"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={start}&period2={end}&interval=1d"
OUT = Path(__file__).resolve().parents[1] / "samples" / "portfolio" / "daily_closes.csv"


def closes(ticker: str) -> dict[str, float]:
    """Adjusted close by ISO date, the date taken in the exchange's own time zone."""
    start = int(datetime.fromisoformat(FIRST).replace(tzinfo=UTC).timestamp())
    end = int((datetime.fromisoformat(LAST).replace(tzinfo=UTC) + timedelta(days=1)).timestamp())
    request = urllib.request.Request(URL.format(ticker=ticker, start=start, end=end),
                                     headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.load(response)["chart"]["result"][0]
    offset = timedelta(seconds=result["meta"]["gmtoffset"])
    adjusted = result["indicators"]["adjclose"][0]["adjclose"]
    found = {}
    for t, value in zip(result["timestamp"], adjusted):
        day = (datetime.fromtimestamp(t, UTC) + offset).date().isoformat()
        if value is not None and FIRST <= day <= LAST:
            found[day] = value
    return found


def main(out: Path = OUT) -> None:
    prices = {}
    for ticker in TICKERS:
        prices[ticker] = closes(ticker)
        time.sleep(0.5)  # gently, one request at a time
    days = sorted(set.intersection(*(set(p) for p in prices.values())))
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["date", *TICKERS])
        for day in days:
            writer.writerow([day, *(round(prices[t][day], 2) for t in TICKERS)])
    print(f"{len(days)} trading days, {days[0]} to {days[-1]}, written to {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT)
