import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from ops.install_provider_scale_20261123 import Database
from ops.trading_calendar import SSE_CALENDAR, stored_open_dates


@unittest.skipUnless(os.environ.get("DOLT_BIN") or shutil.which("dolt"), "Dolt unavailable")
class StoredTradingCalendarTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Database(Path(temporary.name))
        self.db.run("init", "--name", "Test", "--email", "test@localhost")
        self.db.run("sql", "-q", "CREATE TABLE ts_trade_day_calendar "
                    "(exchange VARCHAR(8), date DATE, is_open INT, PRIMARY KEY (exchange, date)); "
                    "INSERT INTO ts_trade_day_calendar VALUES "
                    "('SSE','2026-12-18',1),('SSE','2026-12-19',0),"
                    "('SSE','2026-12-20',0),('SSE','2026-12-21',1),('SZSE','2026-12-21',0)")

    def test_closed_calendar_days_are_present_but_excluded_from_open_dates(self):
        with patch.dict(os.environ, {"INVESTMENT_DATA_CALENDAR_DB": str(self.db.path)}):
            self.assertEqual(stored_open_dates("20261218", "20261221"), ["20261218", "20261221"])

    def test_missing_calendar_day_cannot_be_assumed_to_be_closed(self):
        with patch.dict(os.environ, {"INVESTMENT_DATA_CALENDAR_DB": str(self.db.path)}):
            with self.assertRaisesRegex(ValueError, "Incomplete Dolt SSE trading calendar"):
                stored_open_dates("20261218", "20261222")

    def test_frozen_calendar_is_reused_without_a_second_database_query(self):
        snapshot = self.db.path / "calendar.json"
        snapshot.write_text(json.dumps(self.db.query(SSE_CALENDAR + " ORDER BY date")))
        with patch.dict(os.environ, {"INVESTMENT_DATA_CALENDAR_DB": str(self.db.path),
                                     "INVESTMENT_DATA_CALENDAR_FILE": str(snapshot)}), \
                patch("ops.trading_calendar.Database") as database:
            self.assertEqual(stored_open_dates("20261218", "20261221"), ["20261218", "20261221"])
            with self.assertRaisesRegex(ValueError, "Incomplete Dolt SSE trading calendar"):
                stored_open_dates("20261218", "20261222")
        database.assert_not_called()
