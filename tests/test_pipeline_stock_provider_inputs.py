import os
import tempfile
import unittest
from unittest import mock

import pandas

from ops import source_certificate, stock_provider_inputs


class StockProviderInputsTest(unittest.TestCase):
    def test_exact_date_and_endpoint_are_reused_across_provider_instances(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
                os.environ, {'INVESTMENT_DATA_STOCK_INPUTS': directory}):
            first = mock.Mock()
            first.adj_factor.return_value = pandas.DataFrame(
                [{'ts_code': '688798.SH', 'trade_date': '20261221', 'adj_factor': 1.4217}])
            after = mock.Mock()
            after.adj_factor.side_effect = RuntimeError('different request')
            expected = stock_provider_inputs.request(first, 'adj_factor', trade_date='20261221')
            actual = stock_provider_inputs.request(after, 'adj_factor', trade_date='20261221')
            pandas.testing.assert_frame_equal(expected, actual)
            after.adj_factor.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'different request'):
                stock_provider_inputs.request(after, 'adj_factor', trade_date='20261222')

    def test_the_hourly_quota_is_respected_and_the_daily_quota_is_propagated(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
                os.environ, {'INVESTMENT_DATA_STOCK_INPUTS': directory}), \
                mock.patch.object(stock_provider_inputs.time, 'sleep') as sleep:
            provider = mock.Mock()
            provider.adj_factor.side_effect = [
                RuntimeError('抱歉，您访问接口(adj_factor)频率超限(1次/分钟)'),
                RuntimeError('抱歉，您访问接口(adj_factor)频率超限(1次/小时)'),
                RuntimeError('抱歉，您访问接口(adj_factor)频率超限(5次/天)'),
            ]
            with self.assertRaisesRegex(RuntimeError, '5次/天'):
                stock_provider_inputs.request(provider, 'adj_factor', trade_date='20261221')
            self.assertEqual(sleep.call_args_list, [mock.call(61), mock.call(3601)])

    def test_only_a_current_certificate_with_full_calendar_coverage_skips_collection(self):
        certificate = {'result': 'verified', 'trade_date': '2026-12-21'}
        with mock.patch.object(source_certificate, 'verify', return_value=certificate), \
                mock.patch('ops.trading_calendar.stored_open_dates', return_value=['20261221']) as dates:
            self.assertTrue(source_certificate.verified_through(mock.Mock(), '20261221'))
            dates.return_value = ['20261221', '20261222']
            self.assertFalse(source_certificate.verified_through(mock.Mock(), '20261222'))
            dates.side_effect = ValueError('Incomplete calendar')
            self.assertFalse(source_certificate.verified_through(mock.Mock(), '20261222'))
