import datetime
import importlib.util
import os
from pathlib import Path
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd
import tushare as ts

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('collection_window', ROOT / 'ops/collection_window.py')
MODULE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(MODULE)


class Clock:
    def __init__(self, value, stalled=False):
        self.value = value
        self.elapsed = 0
        self.sleeps = []
        self.stalled = stalled

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.elapsed += seconds
        if not self.stalled:
            self.value += datetime.timedelta(seconds=seconds)

    def monotonic(self):
        return self.elapsed


class CollectionWindowTest(unittest.TestCase):
    def run_clock(self, value, opened=True, stalled=False, checker=None):
        clock = Clock(value, stalled)
        check = checker or mock.Mock(return_value=opened)
        result = MODULE.collection_end_date(clock.now, clock.sleep, clock.monotonic, check)
        return result, clock, check

    def test_real_dec8_delivery_time_waits_for_close_in_same_run(self):
        value = datetime.datetime(2026, 12, 8, 16, 24, 49, tzinfo=ZoneInfo('Asia/Shanghai'))
        result, clock, check = self.run_clock(value)
        self.assertEqual(result, '20261208')
        self.assertEqual(sum(clock.sleeps), 2111)
        self.assertLessEqual(max(clock.sleeps), 60)
        check.assert_called_once_with(value.date())

    def test_exact_window_boundaries(self):
        for hour, minute, second, expected, wait in [
            (15, 59, 59, '20261207', 0), (16, 0, 0, '20261208', 3600),
            (16, 59, 59, '20261208', 1), (17, 0, 0, '20261208', 0),
        ]:
            with self.subTest(hour=hour, minute=minute, second=second):
                value = datetime.datetime(2026, 12, 8, hour, minute, second, tzinfo=ZoneInfo('Asia/Shanghai'))
                result, clock, check = self.run_clock(value)
                self.assertEqual(result, expected)
                self.assertEqual(sum(clock.sleeps), wait)
                if hour != 16:
                    check.assert_not_called()

    def test_utc_clock_is_converted_to_china_time(self):
        result, clock, _ = self.run_clock(datetime.datetime(2026, 12, 8, 8, 30, tzinfo=datetime.timezone.utc))
        self.assertEqual(result, '20261208')
        self.assertEqual(sum(clock.sleeps), 1800)

    def test_holiday_or_weekend_does_not_wait(self):
        value = datetime.datetime(2026, 12, 6, 16, 30, tzinfo=ZoneInfo('Asia/Shanghai'))
        result, clock, check = self.run_clock(value, opened=False)
        self.assertEqual(result, '20261205')
        self.assertEqual(clock.sleeps, [])
        check.assert_called_once()

    def test_early_runs_preserve_year_and_leap_boundaries(self):
        for day, expected in [('2027-01-01', '20261231'), ('2024-03-01', '20240229')]:
            value = datetime.datetime.fromisoformat(day).replace(hour=8, tzinfo=ZoneInfo('Asia/Shanghai'))
            result, clock, check = self.run_clock(value)
            self.assertEqual(result, expected)
            check.assert_not_called()
            self.assertEqual(clock.sleeps, [])

    def test_stalled_clock_is_bounded_by_monotonic_deadline(self):
        clock = Clock(datetime.datetime(2026, 12, 8, 16, 30, tzinfo=ZoneInfo('Asia/Shanghai')), stalled=True)
        with self.assertRaisesRegex(TimeoutError, 'exceeded one hour'):
            MODULE.collection_end_date(clock.now, clock.sleep, clock.monotonic, lambda _: True)
        self.assertEqual(sum(clock.sleeps), 3600)

    def test_calendar_error_prevents_any_wait_or_cutoff(self):
        value = datetime.datetime(2026, 12, 8, 16, 30, tzinfo=ZoneInfo('Asia/Shanghai'))
        clock = Clock(value)
        with self.assertRaisesRegex(ValueError, 'calendar unavailable'):
            MODULE.collection_end_date(clock.now, clock.sleep, clock.monotonic,
                                       mock.Mock(side_effect=ValueError('calendar unavailable')))
        self.assertEqual(clock.sleeps, [])

    def test_calendar_lookup_crossing_close_does_not_add_a_sleep(self):
        clock = Clock(datetime.datetime(2026, 12, 8, 16, 59, 59, tzinfo=ZoneInfo('Asia/Shanghai')))
        def check(_):
            clock.value += datetime.timedelta(seconds=2)
            return True
        self.assertEqual(MODULE.collection_end_date(clock.now, clock.sleep, clock.monotonic, check), '20261208')
        self.assertEqual(clock.sleeps, [])

    def test_date_change_while_waiting_fails_closed(self):
        clock = Clock(datetime.datetime(2026, 12, 8, 16, 59, 59, tzinfo=ZoneInfo('Asia/Shanghai')))
        def sleep(_):
            clock.value += datetime.timedelta(days=1)
        with self.assertRaisesRegex(RuntimeError, 'date changed'):
            MODULE.collection_end_date(clock.now, sleep, clock.monotonic, lambda _: True)

    def test_provider_calendar_is_exact_and_unambiguous(self):
        date = datetime.date(2026, 12, 8)
        good = pd.DataFrame({'cal_date': ['20261208'], 'is_open': ['1']})
        for frame, expected in [(good, True), (good.assign(is_open='0'), False)]:
            with mock.patch.dict(os.environ, TUSHARE='test-token'), mock.patch.object(ts, 'set_token'), mock.patch.object(ts, 'pro_api') as api:
                api.return_value.trade_cal.return_value = frame
                self.assertEqual(MODULE.trading_day(date), expected)
                api.return_value.trade_cal.assert_called_once_with(exchange='SSE', start_date='20261208', end_date='20261208', fields='cal_date,is_open')
        for frame in [pd.DataFrame(), good.assign(cal_date='20261207'), good.assign(is_open='unknown'), pd.concat([good, good])]:
            with mock.patch.dict(os.environ, TUSHARE='test-token'), mock.patch.object(ts, 'set_token'), mock.patch.object(ts, 'pro_api') as api:
                api.return_value.trade_cal.return_value = frame
                with self.assertRaisesRegex(ValueError, 'Cannot establish'):
                    MODULE.trading_day(date)


if __name__ == '__main__':
    unittest.main()
