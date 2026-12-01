"""Download the trailing year of Binance USD-M 1m klines into data/{SYMBOL}_year.feather."""
import asyncio
import hashlib
import sys
import time
from pathlib import Path

import aiohttp
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.direct_network import direct_connector

DATA_DIR = ROOT / "data"
KLINES = "https://fapi.binance.com/fapi/v1/klines"
SYMBOLS = ["BREVUSDT", "IRYSUSDT", "PROMUSDT"]
PAGE = 1500  # fapi klines hard limit per request
# Window is end-exclusive; a full year back from the current UTC hour.
START = pd.Timestamp(time.strftime("%Y-%m-%dT00:00:00Z", time.gmtime(time.time() - 365 * 86400)))
END = pd.Timestamp(time.strftime("%Y-%m-%dT%H:%M:00Z", time.gmtime()))


def sha(data):
    return hashlib.sha256(data).hexdigest()


async def fetch_page(session, symbol, end_ms):
    """One page of up to PAGE candles ending just before end_ms."""
    params = {"symbol": symbol, "interval": "1m", "limit": PAGE, "endTime": end_ms}
    for attempt in range(4):
        try:
            async with session.get(KLINES, params=params) as response:
                if response.status in (418, 429):
                    raise RuntimeError(f"Rate limit {response.status}; stop rather than retrying aggressively")
                response.raise_for_status()
                rows = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            if attempt == 3:
                raise
            await asyncio.sleep(2 ** attempt)
            continue
        if not isinstance(rows, list):
            raise RuntimeError(f"Unexpected klines payload for {symbol}: {rows!r}")
        return rows
    raise RuntimeError(f"Unreachable retry state for {symbol}")


async def gather_symbol(session, symbol):
    end_ms, rows = int(END.timestamp() * 1000) - 1, []
    while True:
        page = await fetch_page(session, symbol, end_ms)
        if not page:
            break
        rows = page + rows
        end_ms = page[0][0] - 1
        first_open = page[0][0]
        if len(page) < PAGE or first_open <= int(START.timestamp() * 1000):
            break
        await asyncio.sleep(0.3)
    if not rows:
        raise RuntimeError(f"{symbol}: exchange returned no klines")
    frame = pd.DataFrame(rows, columns=["open_time", "open", "high", "low", "close", "volume",
                                        "close_time", "quote_volume", "trades",
                                        "taker_buy_volume", "taker_buy_quote_volume", "ignore"])
    for column in frame.columns:
        frame[column] = pd.to_numeric(frame[column], errors="raise")
    frame = frame[frame.open_time < int(END.timestamp() * 1000)]
    if frame.open_time.duplicated().any() or not frame.open_time.is_monotonic_increasing:
        raise ValueError(f"Duplicate or unordered candles from exchange for {symbol}")
    frame["time"] = pd.to_datetime(frame.open_time, unit="ms", utc=True)
    covered = frame.open_time.to_numpy()
    # A pre-listing gap is expected; only breaks inside the covered range are an error.
    expected = pd.date_range(frame.time.iloc[0], frame.time.iloc[-1], freq="min", tz="UTC")
    missing = len(expected) - len(frame)
    out = frame[["time", "open", "high", "low", "close", "volume"]]
    target = DATA_DIR / f"{symbol}_year.feather"
    temp = DATA_DIR / f"{symbol}_year.feather.tmp"
    out.to_feather(temp)
    temp.replace(target)
    return {"symbol": symbol, "rows": len(out), "first_open_utc": str(frame.time.iloc[0]),
            "last_open_utc": str(frame.time.iloc[-1]), "gaps_inside_coverage": int(missing),
            "feather": str(target), "sha256": sha(target.read_bytes())}


async def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=120, sock_read=90),
                                     connector=direct_connector()) as session:
        for symbol in SYMBOLS:
            print(await gather_symbol(session, symbol), flush=True)
    print("window_utc", f"{START} .. {END} (end-exclusive)")


asyncio.run(main())