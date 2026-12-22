"""Verify existing Dolt index bars against CSI's public historical quotes."""

import hashlib
import json
import os
import sys
from decimal import Decimal, ROUND_HALF_UP

import requests

from ops.install_provider_scale_20261123 import Database
from ops.trading_calendar import stored_open_dates


CSI_QUOTES = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
REQUIRED = {
    "000300.SH": "000300",
    "399300.SZ": "000300",
    "000905.SH": "000905",
    "000906.SH": "000906",
    "000852.SH": "000852",
}
INDEX_CODES = {**REQUIRED, "000985.SH": "000985"}


def decimal(value):
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError(f"Invalid CSI price or turnover value: {value}")
    return result


def rounded(value):
    return decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def verify_bar(stored, official):
    label = f"{stored['symbol']} on {stored['trade_date']}"
    for field in ("open", "high", "low", "close"):
        if rounded(stored[field]) != rounded(official[field]):
            raise ValueError(f"Stored index {field} disagrees with CSI for {label}")
    if (decimal(stored["volume"]) * 100 != decimal(official["tradingVol"])
            or rounded(decimal(stored["amount"]) / 100000) != rounded(official["tradingValue"])
            or decimal(stored["adjclose"]) != decimal(stored["close"])):
        raise ValueError(f"Stored index volume, turnover or adjusted close disagrees with CSI for {label}")


def csi_quotes(session, code, first, last):
    response = session.get(
        CSI_QUOTES, params={"indexCode": code, "startDate": first, "endDate": last}, timeout=20,
    )
    response.raise_for_status()
    data = response.json(parse_float=Decimal)
    if data["code"] != "200" or data["success"] is not True or not isinstance(data["data"], list):
        raise ValueError(f"CSI returned no successful index history for {code}")
    rows = data["data"]
    by_date = {row["tradeDate"]: row for row in rows}
    if len(rows) != len(by_date) or any(row["indexCode"] != code for row in rows):
        raise ValueError(f"CSI returned duplicate dates or an unexpected index for {code}")
    print(f"CSI index {code} source SHA-256 {hashlib.sha256(response.content).hexdigest()}")
    return by_date


def verify_latest(db, first, cutoff, session):
    days = stored_open_dates(first, cutoff)
    if not days or days[0] != first:
        raise ValueError("Stored index verification requires the last certified trading date")
    new_dates = days[1:]
    if not new_dates:
        return
    symbols = ",".join(f"'{name}'" for name in INDEX_CODES)
    dates = ",".join(f"'{day[:4]}-{day[4:6]}-{day[6:]}'" for day in new_dates)
    rows = db.query(
        "SELECT symbol, DATE_FORMAT(tradedate, '%Y%m%d') AS trade_date, "
        "open, high, low, close, volume, amount, adjclose FROM ts_a_stock_eod_price "
        f"WHERE symbol IN ({symbols}) AND tradedate IN ({dates})"
    )
    expected = {(name, day) for name in REQUIRED for day in new_dates}
    actual = {(row["symbol"], row["trade_date"]) for row in rows}
    if not expected <= actual:
        raise ValueError(f"Stored index price coverage is incomplete: {sorted(expected - actual)}")
    prices = {code: csi_quotes(session, code, new_dates[0], new_dates[-1])
              for code in sorted({INDEX_CODES[row["symbol"]] for row in rows})}
    for row in rows:
        code = INDEX_CODES[row["symbol"]]
        day = row["trade_date"]
        if day not in prices[code]:
            raise ValueError(f"CSI index {code} is missing trading date {day}")
        verify_bar(row, prices[code][day])
    print(f"Verified {len(rows)} stored index bars against official CSI daily quotes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: python3 -m ops.verify_stored_index_prices CERTIFIED_DATE CUTOFF_DATE")
    first, cutoff = sys.argv[1:]
    with requests.Session() as session:
        verify_latest(Database(os.environ["INVESTMENT_DATA_CALENDAR_DB"]), first, cutoff, session)
