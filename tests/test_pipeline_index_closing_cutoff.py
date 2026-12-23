import datetime
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd
import tushare as ts

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('index_closing', ROOT / 'tushare/dump_index_eod_price.py')
MODULE = importlib.util.module_from_spec(spec)
with mock.patch.dict(os.environ, TUSHARE='test-token'), mock.patch.object(ts, 'set_token'), mock.patch.object(ts, 'pro_api'):
    spec.loader.exec_module(MODULE)


def quote(day='20261204', code='000300.SH'):
    return pd.DataFrame([dict(ts_code=code, trade_date=day, open=10, high=11,
                              low=9, close=10, vol=100, amount=1000)])


class IndexClosingCutoffTest(unittest.TestCase):
    def test_china_close_boundary_and_utc_clock(self):
        for hour, minute, expected in [(16, 59, '20261203'), (17, 0, '20261204')]:
            now = datetime.datetime(2026, 12, 4, hour, minute, tzinfo=ZoneInfo('Asia/Shanghai'))
            self.assertEqual(MODULE.closed_price_date('20500101', now), expected)
        utc = datetime.datetime(2026, 12, 4, 8, 59, tzinfo=datetime.timezone.utc)
        self.assertEqual(MODULE.closed_price_date('20500101', utc), '20261203')

    def test_year_month_leap_and_weekend_boundaries(self):
        for day, expected in [('2027-01-01', '20261231'), ('2024-03-01', '20240229'),
                              ('2026-12-07', '20261206')]:
            now = datetime.datetime.fromisoformat(day).replace(hour=16, tzinfo=ZoneInfo('Asia/Shanghai'))
            self.assertEqual(MODULE.closed_price_date('20500101', now), expected)

    def test_explicit_historical_end_is_preserved_and_bad_dates_rejected(self):
        now = datetime.datetime(2026, 12, 7, 18, tzinfo=ZoneInfo('Asia/Shanghai'))
        self.assertEqual(MODULE.closed_price_date('20261130', now), '20261130')
        for value in ('20260230', '2026124', 'not-a-date'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                MODULE.closed_price_date(value, now)

    def run_dump(self, cutoff, dates, frame, check):
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(MODULE, 'file_path', temporary), \
                mock.patch.object(MODULE, 'index_list', ['000300.SH']), \
                mock.patch.object(MODULE, 'closed_price_date', return_value=cutoff), \
                mock.patch.object(MODULE, 'pro') as provider:
            provider.trade_cal.return_value = pd.DataFrame({'cal_date': dates})
            provider.index_daily.return_value = frame
            check(provider, Path(temporary))

    def test_preclose_request_only_exports_previous_completed_day(self):
        def check(pro, root):
            MODULE.dump_index_data(start_date='20261203')
            pro.trade_cal.assert_called_once_with(exchange='SSE', is_open='1', start_date='20261203', end_date='20261206', fields='cal_date')
            pro.index_daily.assert_called_once_with(ts_code='000300.SH', start_date='20261203', end_date='20261204')
            result = pd.read_csv(root / 'index/000300.SH.csv')
            self.assertEqual(result['trade_date'].tolist(), [20261204])
        self.run_dump('20261206', ['20261203', '20261204'], quote(), check)

    def test_after_close_exports_current_day(self):
        def check(pro, root):
            MODULE.dump_index_data(start_date='20261204')
            pro.index_daily.assert_called_once_with(ts_code='000300.SH', start_date='20261204', end_date='20261207')
            self.assertEqual(pd.read_csv(root / 'index/000300.SH.csv')['trade_date'].tolist(), [20261207])
        self.run_dump('20261207', ['20261204', '20261207'], quote('20261207'), check)

    def test_provider_cannot_return_today_before_cutoff(self):
        def check(pro, root):
            with self.assertRaisesRegex(ValueError, 'response exceeds'):
                MODULE.dump_index_data(start_date='20261204')
            self.assertFalse(list(root.glob('index/*.csv')))
        self.run_dump('20261206', ['20261204'], quote('20261207'), check)

    def test_one_per_minute_limit_waits_and_paces_remaining_requests(self):
        def check(pro, root):
            limit = Exception("抱歉，您访问接口(index_daily)频率超限(1次/分钟)，具体频次详情：https://tushare.pro/document/1?doc_id=108。")
            pro.index_daily.side_effect = [limit, quote(), pd.DataFrame()]
            with mock.patch.object(MODULE, 'index_list', ['000300.SH', '000905.SH']), \
                    mock.patch.object(MODULE.time, 'sleep') as sleep:
                MODULE.dump_index_data(start_date='20261204')
            request = mock.call(ts_code='000300.SH', start_date='20261204', end_date='20261204')
            self.assertEqual(pro.index_daily.call_args_list, [request, request,
                mock.call(ts_code='000905.SH', start_date='20261204', end_date='20261204')])
            self.assertEqual(sleep.call_args_list, [mock.call(61), mock.call(61)])
            self.assertTrue((root / 'index/000300.SH.csv').is_file())
        self.run_dump('20261204', ['20261204'], quote(), check)

    def test_hourly_limit_requires_opt_in_to_verify_stored_bars(self):
        def check(pro, root):
            pro.index_daily.side_effect = Exception(MODULE.ONE_PER_HOUR_LIMIT)
            with self.assertRaisesRegex(Exception, "1次/小时"):
                MODULE.dump_index_data(start_date='20261204')
            with self.assertRaises(SystemExit) as caught:
                MODULE.dump_index_data(start_date='20261204', allow_hourly_limit=True)
            self.assertEqual(caught.exception.code, MODULE.QUOTA_UNAVAILABLE)
            self.assertFalse(list(root.glob('index/*.csv')))
        self.run_dump('20261204', ['20261204'], quote(), check)

    def test_daily_quota_uses_stored_bar_verification_only_when_enabled(self):
        def check(pro, root):
            pro.index_daily.side_effect = Exception(MODULE.FIVE_PER_DAY_LIMIT)
            with self.assertRaisesRegex(Exception, "5次/天"):
                MODULE.dump_index_data(start_date='20261204', allow_hourly_limit=True)
            pro.index_daily.reset_mock()
            with mock.patch.object(MODULE.time, 'sleep') as sleep:
                with self.assertRaises(SystemExit) as caught:
                    MODULE.dump_index_data(start_date='20261204', allow_quota_fallback=True)
            self.assertEqual(caught.exception.code, MODULE.QUOTA_UNAVAILABLE)
            pro.index_daily.assert_called_once()
            sleep.assert_not_called()
            self.assertFalse(list(root.glob('index/*.csv')))
        self.run_dump('20261204', ['20261204'], quote(), check)

    def test_future_or_duplicate_calendar_stops_before_price_request(self):
        for dates in (['20261204', '20261207'], ['20261204', '20261204']):
            def check(pro, root):
                with self.assertRaisesRegex(ValueError, 'calendar exceeds'):
                    MODULE.dump_index_data(start_date='20261204')
                pro.index_daily.assert_not_called()
            self.run_dump('20261206', dates, quote(), check)

    def test_exact_page_boundary_does_not_request_an_empty_extra_page(self):
        dates = pd.bdate_range('2000-01-03', periods=4000).strftime('%Y%m%d').tolist()
        def check(pro, root):
            MODULE.dump_index_data(start_date='20000101')
            pro.index_daily.assert_called_once_with(ts_code='000300.SH', start_date=dates[0], end_date=dates[-1])
        self.run_dump('20261206', dates, pd.DataFrame(), check)

    def test_page_endpoints_do_not_drift_between_indices(self):
        dates = pd.bdate_range('2000-01-03', periods=4001).strftime('%Y%m%d').tolist()
        def check(pro, root):
            with mock.patch.object(MODULE, 'index_list', ['000300.SH', '000905.SH']):
                MODULE.dump_index_data(start_date='20000101')
            self.assertEqual(pro.index_daily.call_args_list, [
                mock.call(ts_code=code, start_date=a, end_date=b)
                for code in ['000300.SH', '000905.SH']
                for a, b in [(dates[0], dates[3999]), (dates[4000], dates[4000])]
            ])
        self.run_dump('20261206', dates, pd.DataFrame(), check)


if __name__ == '__main__':
    unittest.main()
