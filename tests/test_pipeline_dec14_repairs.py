import datetime
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ops import collect_index_constituents as constituents
from ops import repair_ex_rights_000972 as ex_rights
from ops.install_provider_scale_20261123 import Database


class CsiDownloadTest(unittest.TestCase):
    def test_retries_a_timeout_while_reading_the_workbook(self):
        with patch.object(constituents, "urlopen") as request, patch.object(constituents.time, "sleep") as sleep:
            response = request.return_value.__enter__.return_value
            response.read.side_effect = [socket.timeout("read timed out"), b"workbook"]
            self.assertEqual(constituents.download_workbook("000300"), b"workbook")
            self.assertEqual(request.call_count, 2)
            response.read.assert_called_with(constituents.MAX_WORKBOOK_BYTES + 1)
            sleep.assert_called_once_with(2)

    def test_exhausted_timeout_preserves_the_last_recorded_membership(self):
        with patch.object(constituents, "urlopen", side_effect=socket.timeout("read timed out")) as request:
            with patch.object(constituents.time, "sleep"), patch.object(constituents, "store_snapshot") as store:
                db = Mock()
                constituents.collect(db, datetime.date(2026, 12, 17))
        self.assertEqual(request.call_count, 3)
        store.assert_called_once_with(db, constituents.FIRST_DATE, constituents.load_bootstrap())

    def test_missing_workbook_is_not_retried(self):
        error = HTTPError(constituents.BASE_URL, 404, "not found", None, None)
        with patch.object(constituents, "urlopen", side_effect=error) as request:
            with self.assertRaises(HTTPError):
                constituents.download_workbook("000300")
        self.assertEqual(request.call_count, 1)


@unittest.skipUnless(os.environ.get("DOLT_BIN") or shutil.which("dolt"), "Dolt unavailable")
class Dec14RepairsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(Path(directory.name))
        self.db.run("init", "--name", "Test", "--email", "test@localhost")

    def test_official_membership_import_is_dated_complete_and_idempotent(self):
        constituents.collect(self.db, datetime.date(2026, 12, 11))
        self.assertEqual(self.db.query("SHOW TABLES"), [])
        for _ in range(2):
            constituents.collect(self.db, constituents.FIRST_DATE)
        rows = self.db.query(
            "SELECT index_code, COUNT(*) n, MIN(trade_date) day FROM ts_index_constituent "
            "GROUP BY index_code"
        )
        self.assertEqual({row["index_code"]: row["n"] for row in rows}, {
            "399300.SZ": 300, "000905.SH": 500, "000906.SH": 800,
            "000852.SH": 1000, "000985.SH": 5210,
        })
        self.assertTrue(all(str(row["day"])[:10] == "2026-12-14" for row in rows))

    def test_weight_fallback_checks_membership_on_latest_price_date(self):
        prior = constituents.FIRST_DATE
        today = datetime.date(2026, 12, 15)
        self.db.run("sql", "-q", "CREATE TABLE final_a_stock_eod_price (tradedate DATE); "
                    f"INSERT INTO final_a_stock_eod_price VALUES ('{today}')")
        snapshot = constituents.load_bootstrap()
        constituents.store_snapshot(self.db, prior, snapshot)
        with self.assertRaisesRegex(ValueError, str(today)):
            constituents.require_price_date(self.db, today)
        constituents.store_snapshot(self.db, today, snapshot)
        constituents.require_price_date(self.db, today)
        self.db.run("sql", "-q", f"DELETE FROM ts_index_constituent WHERE trade_date='{today}' "
                    "AND index_code='000905.SH' AND stock_code='000009.SZ'")
        with self.assertRaisesRegex(ValueError, str(today)):
            constituents.require_price_date(self.db, today)

    def test_reviewed_correction_checks_provider_and_changes_only_two_adjclose_cells(self):
        schema = "(symbol VARCHAR(16), tradedate DATE, open DOUBLE, high DOUBLE, low DOUBLE, "
        schema += "close DOUBLE, volume DOUBLE, amount DOUBLE, adjclose DOUBLE, PRIMARY KEY(symbol,tradedate))"
        self.db.run("sql", "-q", f"CREATE TABLE {ex_rights.RAW_TABLE} {schema}; "
                    f"CREATE TABLE {ex_rights.CANONICAL_TABLE} {schema}; "
                    "CREATE TABLE ts_link_table (w_symbol VARCHAR(16), link_symbol VARCHAR(16), adj_ratio DOUBLE); "
                    "CREATE TABLE ts_provider_factor_scale (symbol VARCHAR(16), scale DOUBLE); "
                    "INSERT INTO ts_link_table VALUES ('SZ000972', '000972.SZ', 1); "
                    f"INSERT INTO ts_provider_factor_scale VALUES ('000972.SZ', {ex_rights.REGISTERED_SCALE}); "
                    "INSERT INTO ts_a_stock_eod_price VALUES "
                    "('000972.SZ','2026-12-14',3.53,3.67,3.5,3.53,121471,43459.871,11.52898), "
                    "('000972.SZ','2026-12-10',3.52,3.58,3.50,3.58,1,1,11.69228); "
                    "INSERT INTO final_a_stock_eod_price VALUES "
                    "('SZ000972','2026-12-14',3.53,3.67,3.5,3.53,121471,43459.871,11.53)")
        self.db.run("add", "-A")
        self.db.run("commit", "-m", "Original publication")
        base = self.db.query("SELECT DOLT_HASHOF('HEAD') h")[0]["h"]
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = subprocess.Popen(
            [self.db.binary, "sql-server", "--host", "127.0.0.1", "--port", str(port)],
            cwd=self.db.path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(server.wait, 15)
        self.addCleanup(server.terminate)
        for _ in range(50):
            if (self.db.path / ".dolt/sql-server.info").is_file():
                break
            self.assertIsNone(server.poll())
            time.sleep(0.1)
        self.assertEqual(self.db.query("SELECT 1 AS n"), [{"n": "1"}])
        daily = {"open": 3.53, "high": 3.67, "low": 3.5, "close": 3.53,
                 "vol": 121471, "amount": 43459.871}
        authorize = Mock()
        with patch.object(ex_rights, "BASE", base):
            with self.assertRaisesRegex(ValueError, "reviewed Dec 14 factor"):
                ex_rights.repair(self.db, lambda: (3.42, daily), authorize)
            self.assertFalse(self.db.query("SELECT * FROM dolt_status"))
            ex_rights.repair(self.db, lambda: (3.4285, daily), authorize)
            for table, old, new in [
                (ex_rights.RAW_TABLE, 11.52898, ex_rights.RAW_AFTER),
                (ex_rights.CANONICAL_TABLE, 11.53, 12.10),
            ]:
                diff = f"DOLT_DIFF('{base}','WORKING','{table}')"
                changed, = self.db.query(f"SELECT from_adjclose, to_adjclose FROM {diff}")
                self.assertEqual(float(changed["from_adjclose"]), old)
                self.assertEqual(float(changed["to_adjclose"]), new)
                allowed = ex_rights.reviewed_diff(table, {"commit": base, "date": ex_rights.DATE})
                self.assertEqual(len(self.db.query(f"SELECT * FROM {diff} WHERE {allowed}")), 1)
            ex_rights.repair(self.db, Mock(side_effect=AssertionError("must be idempotent")), authorize)
