"""Collect dated CSI membership independently of monthly constituent weights."""

import csv
import datetime
import hashlib
import json
import re
import socket
import sys
import tempfile
import time
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import xlrd

from ops.install_provider_scale_20261123 import Database


TABLE = "ts_index_constituent"
BOOTSTRAP = Path(__file__).with_name("index_constituents_20261214.json")
FIRST_DATE = datetime.date(2026, 12, 14)
INDEX_CODES = {
    "399300.SZ": ("000300", 300),
    "000905.SH": ("000905", 500),
    "000906.SH": ("000906", 800),
    "000852.SH": ("000852", 1000),
    "000985.SH": ("000985", None),
}
EXCHANGES = {
    "Shanghai Stock Exchange": "SH",
    "Shenzhen Stock Exchange": "SZ",
    "Beijing Stock Exchange": "BJ",
}
BASE_URL = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons"
MAX_WORKBOOK_BYTES = 5 * 1024 * 1024
DOWNLOAD_ERRORS = (URLError, socket.timeout, TimeoutError, ConnectionError, IncompleteRead)
SOURCE_COLUMNS = (
    "日期Date", "指数代码 Index Code", "指数名称 Index Name",
    "指数英文名称Index Name(Eng)", "成份券代码Constituent Code",
    "成份券名称Constituent Name", "成份券英文名称Constituent Name(Eng)",
    "交易所Exchange", "交易所英文名称Exchange(Eng)",
)
STOCK_CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)", re.ASCII)
SHA256 = re.compile(r"[a-f0-9]{64}", re.ASCII)


def parse_date(value):
    date = datetime.datetime.strptime(value, "%Y%m%d").date()
    if date.strftime("%Y%m%d") != value:
        raise ValueError("Expected a YYYYMMDD constituent date")
    return date


def parse_workbook(payload, expected_code):
    sheet = xlrd.open_workbook(file_contents=payload).sheet_by_index(0)
    if tuple(sheet.row_values(0)) != SOURCE_COLUMNS:
        raise ValueError(f"Unexpected CSI columns for {expected_code}")
    dates = set()
    symbols = []
    for row_no in range(1, sheet.nrows):
        row = sheet.row_values(row_no)
        if row[1] != expected_code or row[8] not in EXCHANGES:
            raise ValueError(f"Unexpected CSI index or exchange for {expected_code}")
        dates.add(parse_date(row[0]))
        symbols.append(f"{row[4]}.{EXCHANGES[row[8]]}")
    if len(dates) != 1:
        raise ValueError(f"Missing or mixed CSI dates for {expected_code}")
    return dates.pop(), symbols


def validate_cohort(snapshots):
    if set(snapshots) != set(INDEX_CODES):
        raise ValueError("Expected all five official constituent snapshots")
    members = {}
    for index, (symbols, checksum) in snapshots.items():
        expected = INDEX_CODES[index][1]
        if expected is not None and len(symbols) != expected:
            raise ValueError(f"Incomplete CSI cohort for {index}")
        if not SHA256.fullmatch(checksum) or any(not STOCK_CODE.fullmatch(s) for s in symbols):
            raise ValueError(f"Invalid CSI snapshot identity for {index}")
        members[index] = set(symbols)
        if len(members[index]) != len(symbols):
            raise ValueError(f"Duplicate constituent for {index}")
    csi300, csi500, csi800, csi1000, csiall = (members[index] for index in INDEX_CODES)
    if csi300 & csi500 or csi300 | csi500 != csi800:
        raise ValueError("CSI 800 does not match the CSI 300 and CSI 500 cohorts")
    if csi800 & csi1000 or not (csi800 | csi1000) <= csiall or not 4000 <= len(csiall) <= 6500:
        raise ValueError("Inconsistent CSI 1000 or CSI All Share cohort")


def load_bootstrap():
    manifest = json.loads(BOOTSTRAP.read_text())
    source = BOOTSTRAP.with_suffix(".csv")
    if manifest["trade_date"] != FIRST_DATE.isoformat():
        raise ValueError("Unexpected bootstrap constituent date")
    if hashlib.sha256(source.read_bytes()).hexdigest() != manifest["csv_sha256"]:
        raise ValueError("Bootstrap constituent data checksum mismatch")
    snapshots = {index: ([], manifest["indices"][index]["sha256"]) for index in INDEX_CODES}
    with source.open(newline="") as stream:
        for row in csv.DictReader(stream):
            snapshots[row["index_code"]][0].append(row["stock_code"])
    validate_cohort(snapshots)
    return snapshots


def download_workbook(code):
    url = f"{BASE_URL}/{code}cons.xls"
    for delay in (2, 4, None):
        try:
            with urlopen(url, timeout=20) as response:
                return response.read(MAX_WORKBOOK_BYTES + 1)
        except DOWNLOAD_ERRORS as error:
            if isinstance(error, HTTPError) and error.code not in (408, 429) and not 500 <= error.code < 600:
                raise
            if delay is None:
                raise
            print(f"::warning::Retrying CSI workbook {code} in {delay}s: {error}", file=sys.stderr)
            time.sleep(delay)


def download_current():
    dates = set()
    snapshots = {}
    for index, (code, _) in INDEX_CODES.items():
        payload = download_workbook(code)
        if len(payload) > MAX_WORKBOOK_BYTES:
            raise ValueError(f"CSI workbook exceeds the size limit for {index}")
        date, symbols = parse_workbook(payload, code)
        dates.add(date)
        snapshots[index] = symbols, hashlib.sha256(payload).hexdigest()
    if len(dates) != 1:
        raise ValueError("CSI is still updating the five constituent workbooks")
    validate_cohort(snapshots)
    return dates.pop(), snapshots


def store_snapshot(db, day, snapshots):
    validate_cohort(snapshots)
    db.run("sql", "-q", f"""CREATE TABLE IF NOT EXISTS {TABLE} (
      index_code VARCHAR(16) NOT NULL,
      trade_date DATE NOT NULL,
      stock_code VARCHAR(16) NOT NULL,
      source_sha256 CHAR(64) NOT NULL,
      PRIMARY KEY (index_code, trade_date, stock_code)
    )""")
    stored = db.query(
        f"SELECT index_code, stock_code FROM {TABLE} WHERE trade_date = '{day}'"
    )
    expected = {(index, symbol) for index, (symbols, _) in snapshots.items() for symbol in symbols}
    if stored:
        if {(row["index_code"], row["stock_code"]) for row in stored} != expected:
            raise ValueError(f"CSI snapshot conflicts with recorded membership on {day}")
        return
    values = [
        f"('{index}','{day}','{symbol}','{checksum}')"
        for index, (symbols, checksum) in snapshots.items()
        for symbol in sorted(symbols)
    ]
    with tempfile.TemporaryDirectory(prefix="csi-constituents-") as directory:
        sql = Path(directory) / "snapshot.sql"
        sql.write_text(f"INSERT INTO {TABLE} VALUES\n" + ",\n".join(values) + ";\n")
        db.run("sql", "--file", str(sql))
    print(f"Recorded {len(values)} official CSI constituent rows dated {day}")


def collect(db, end_date):
    if end_date < FIRST_DATE:
        return
    store_snapshot(db, FIRST_DATE, load_bootstrap())
    if end_date == FIRST_DATE:
        return
    try:
        date, snapshots = download_current()
    except DOWNLOAD_ERRORS + (ValueError, xlrd.XLRDError) as error:
        # A transient workbook problem shouldn't replace an existing snapshot.
        print(f"::warning::CSI constituent refresh unavailable: {error}", file=sys.stderr)
        return
    if FIRST_DATE <= date <= end_date:
        store_snapshot(db, date, snapshots)
    else:
        print(f"::warning::CSI constituent date {date} is outside the collection cutoff {end_date}", file=sys.stderr)


def require_price_date(db, end_date):
    """Require complete official membership for the prices being certified."""
    price_date, = db.query(
        "SELECT DATE_FORMAT(MAX(tradedate), '%Y-%m-%d') AS trade_date FROM final_a_stock_eod_price"
    )
    day = datetime.date.fromisoformat(price_date["trade_date"])
    if not FIRST_DATE <= day <= end_date:
        raise ValueError(f"Cannot verify CSI membership for price date {day}")
    snapshots = {}
    for row in db.query(
        f"SELECT index_code, stock_code, source_sha256 FROM {TABLE} WHERE trade_date = '{day}'"
    ):
        index, checksum = row["index_code"], row["source_sha256"]
        symbols, recorded_checksum = snapshots.setdefault(index, ([], checksum))
        if recorded_checksum != checksum:
            raise ValueError(f"Mixed CSI workbook checksums for {index} on {day}")
        symbols.append(row["stock_code"])
    try:
        validate_cohort(snapshots)
    except ValueError as error:
        raise ValueError(f"Cannot verify CSI membership for price date {day}: {error}") from error
    print(f"Verified official CSI membership for price date {day}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not (len(args) == 1 or len(args) == 2 and args[1] == "--require-price-date"):
        raise SystemExit("usage: python3 -m ops.collect_index_constituents YYYYMMDD [--require-price-date]")
    database = Database("/dolt/investment_data")
    cutoff = parse_date(args[0])
    collect(database, cutoff)
    if len(args) == 2:
        require_price_date(database, cutoff)
