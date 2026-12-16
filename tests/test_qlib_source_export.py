import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

import pandas as pd
from sqlalchemy import create_engine


def _load_module():
    try:
        import fire  # noqa: F401
    except ImportError:
        fire = types.ModuleType("fire")
        fire.Fire = lambda *_args, **_kwargs: None
        sys.modules["fire"] = fire
    path = Path(__file__).resolve().parents[1] / "qlib/dump_all_to_qlib_source.py"
    spec = importlib.util.spec_from_file_location("tested_qlib_source_export", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODULE = _load_module()


class QlibSourceExportTest(unittest.TestCase):
    def test_split_symbols_are_appended_with_one_header(self):
        chunks = [
            pd.DataFrame(
                {
                    "symbol": ["SH600000", "SH600000", "SZ000001"],
                    "tradedate": ["2026-07-23", "2026-07-24", "2026-07-23"],
                    "close": [10.0, 10.1, 12.0],
                }
            ),
            pd.DataFrame(
                {
                    "symbol": ["SZ000001", "SZ000002"],
                    "tradedate": ["2026-07-24", "2026-07-24"],
                    "close": [12.1, 8.0],
                }
            ),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            row_count, symbol_count = MODULE._write_symbol_chunks(chunks, temporary)
            self.assertEqual(row_count, 5)
            self.assertEqual(symbol_count, 3)
            frame = pd.read_csv(Path(temporary) / "SZ000001.csv")
            self.assertEqual(frame["tradedate"].tolist(), ["2026-07-23", "2026-07-24"])
            self.assertEqual(
                (Path(temporary) / "SZ000001.csv")
                .read_text(encoding="utf-8")
                .count("symbol,tradedate,close"),
                1,
            )

    def test_empty_export_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "returned no rows"):
                MODULE._write_symbol_chunks([], temporary)

    def test_missing_symbol_column_fails_closed(self):
        chunks = [pd.DataFrame({"tradedate": ["2026-07-24"]})]
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "symbol column"):
                MODULE._write_symbol_chunks(chunks, temporary)

    def test_skip_exists_does_not_overwrite_preexisting_symbol(self):
        with tempfile.TemporaryDirectory() as temporary:
            existing = Path(temporary) / "SH600000.csv"
            existing.write_text("sentinel\n", encoding="utf-8")
            chunks = [
                pd.DataFrame(
                    {
                        "symbol": ["SH600000", "SZ000001"],
                        "tradedate": ["2026-07-24", "2026-07-24"],
                    }
                )
            ]
            row_count, symbol_count = MODULE._write_symbol_chunks(
                chunks,
                temporary,
                skip_exists=True,
            )
            self.assertEqual(row_count, 2)
            self.assertEqual(symbol_count, 1)
            self.assertEqual(existing.read_text(encoding="utf-8"), "sentinel\n")


    def make_price_database(self, path):
        engine = create_engine(f"sqlite:///{path}")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            for table in ("final_a_stock_eod_price", "ts_a_stock_eod_price"):
                conn.exec_driver_sql(
                    f"CREATE TABLE {table} (symbol TEXT, tradedate TEXT, open REAL, "
                    "high REAL, low REAL, close REAL, adjclose REAL, volume REAL, amount REAL)"
                )
            conn.exec_driver_sql(
                "CREATE TABLE ts_link_table (w_symbol TEXT, link_symbol TEXT)"
            )
            conn.exec_driver_sql(
                "CREATE TABLE ts_a_stock_list (ts_code TEXT, list_date TEXT, delist_date TEXT)"
            )
            conn.exec_driver_sql(
                "INSERT INTO ts_link_table VALUES ('SH600519','600519.SH'),"
                "('SH000300','000300.SH')"
            )
            conn.exec_driver_sql(
                "INSERT INTO ts_a_stock_list VALUES ('600519.SH','2001-08-27',NULL)"
            )
            conn.exec_driver_sql(
                "INSERT INTO final_a_stock_eod_price VALUES "
                "('SH600519','2026-07-23',10,12,9,11,22,250,275),"
                "('SH600519','2026-07-24',11,13,10,12,24,500,600),"
                "('SH600519','2026-07-27',11,13,10,12,24,50000,600),"
                "('SH000300','2026-07-23',10,12,9,11,11,250,275)"
            )
            conn.exec_driver_sql(
                "INSERT INTO ts_a_stock_eod_price VALUES "
                "('600519.SH','2026-07-23',10,12,9,11,44,250,275),"
                "('600519.SH','2026-07-24',11,13,10,12,48,500,600),"
                "('600519.SH','2026-07-27',11,13,10,12,48,500,600),"
                "('000300.SH','2026-07-23',10,12,9,11,11,250,275)"
            )
        return engine

    def test_verified_share_export_preserves_prices_amount_and_vwap(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine = self.make_price_database(root / "price.db")
            volume_columns = ["tradedate", "volume", "close", "adjclose", "amount", "vwap"]
            for output in (root / "first", root / "nested/second"):
                with mock.patch.object(MODULE, "create_engine", return_value=engine):
                    with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(output)}):
                        MODULE.dump_all_to_sqlib_source(
                            share_symbols=("SH600519",), start_date="2026-07-23",
                            end_date="2026-07-24", chunk_rows=1
                        )
                self.assertEqual(sorted(path.name for path in output.iterdir()), ["SH600519.csv"])
                rows = pd.read_csv(output / "SH600519.csv")
                self.assertEqual(
                    list(rows[volume_columns].itertuples(index=False, name=None)),
                    [("2026-07-23", 25000, 11, 22, 275, 11),
                     ("2026-07-24", 50000, 12, 24, 600, 12)],
                )
            self.assertEqual(
                (root / "first/SH600519.csv").read_bytes(),
                (root / "nested/second/SH600519.csv").read_bytes(),
            )

    def test_share_export_rejects_index_and_already_scaled_data_without_publishing(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine = self.make_price_database(root / "price.db")
            for symbol, end in (("SH600519", "2026-07-27"), ("SH000300", "2026-07-24")):
                with self.subTest(symbol=symbol):
                    output = root / symbol
                    with mock.patch.object(MODULE, "create_engine", return_value=engine):
                        with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(output)}):
                            with self.assertRaisesRegex(ValueError, symbol):
                                MODULE.dump_all_to_sqlib_source(
                                    share_symbols=symbol, start_date="2026-07-23",
                                    end_date=end, chunk_rows=1
                                )
                    self.assertFalse(output.exists())

    def test_share_export_refuses_existing_destination(self):
        with tempfile.TemporaryDirectory() as name:
            output = Path(name)
            existing = output / "SH600519.csv"
            existing.write_text("existing\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(output)}):
                with self.assertRaises(FileExistsError):
                    MODULE.dump_all_to_sqlib_source(
                        share_symbols="SH600519", start_date="2026-07-23", end_date="2026-07-24"
                    )
            self.assertEqual(existing.read_text(encoding="utf-8"), "existing\n")

    def test_beijing_share_export_requires_same_920_stock_code(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine = self.make_price_database(root / "price.db")
            with engine.begin() as conn:
                conn.exec_driver_sql(
                    "INSERT INTO ts_link_table VALUES "
                    "('BJ920489','920489.BJ'),('BJ920490','920489.BJ'),('BJ899050','899050.BJ')"
                )
                conn.exec_driver_sql(
                    "INSERT INTO final_a_stock_eod_price VALUES "
                    "('BJ920489','2026-07-23',10,12,9,11,11,250,275),"
                    "('BJ920490','2026-07-23',10,12,9,11,11,250,275),"
                    "('BJ899050','2026-07-23',10,12,9,11,11,250,275)"
                )
                conn.exec_driver_sql(
                    "INSERT INTO ts_a_stock_eod_price VALUES "
                    "('920489.BJ','2026-07-23',10,12,9,11,11,250,275),"
                    "('899050.BJ','2026-07-23',10,12,9,11,11,250,275)"
                )
            with mock.patch.object(MODULE, "create_engine", return_value=engine):
                with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(root / "shares")}):
                    MODULE.dump_all_to_sqlib_source(
                        share_symbols="BJ920489", start_date="2026-07-23", end_date="2026-07-23"
                    )
                for symbol in ("BJ920490", "BJ899050"):
                    with self.subTest(symbol=symbol):
                        rejected = root / symbol
                        with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(rejected)}):
                            with self.assertRaisesRegex(ValueError, symbol):
                                MODULE.dump_all_to_sqlib_source(
                                    share_symbols=symbol, start_date="2026-07-23", end_date="2026-07-23"
                                )
                        self.assertFalse(rejected.exists())
            self.assertEqual(pd.read_csv(root / "shares" / "BJ920489.csv")["volume"].tolist(), [25000])

    def test_default_export_keeps_existing_volume_unit_and_index_rows(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            engine = self.make_price_database(root / "price.db")
            output = root / "legacy"
            with mock.patch.object(MODULE, "create_engine", return_value=engine):
                with mock.patch.dict("os.environ", {"QLIB_SOURCE_DIR": str(output)}):
                    MODULE.dump_all_to_sqlib_source(chunk_rows=1)
            stock = pd.read_csv(output / "SH600519.csv")
            index = pd.read_csv(output / "SH000300.csv")
            self.assertEqual(stock["volume"].tolist(), [250, 500, 50000])
            self.assertEqual(index["volume"].tolist(), [250])
            self.assertEqual(float(stock["vwap"].iloc[0]), 11.0)


if __name__ == "__main__":
    unittest.main()
