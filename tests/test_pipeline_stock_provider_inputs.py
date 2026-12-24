import os
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import pandas

from ops import source_certificate, stock_provider_inputs


class StockProviderInputsTest(unittest.TestCase):
    def test_daily_quota_checkpoints_resume_only_from_the_same_published_baseline(self):
        baseline = {'commit': 'a' * 32, 'manifest_sha256': 'sha256:' + 'b' * 64}
        evidence = pandas.DataFrame(
            [{'ts_code': '688798.SH', 'trade_date': '20261221', 'adj_factor': 1.4217}])
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            first_dir, second_dir, persistent = (root / name for name in ('first', 'second', 'persistent'))
            for directory in (first_dir, second_dir, persistent):
                directory.mkdir()
            marker = root / 'hit-daily-quota'
            with mock.patch.dict(os.environ, {
                    'INVESTMENT_DATA_STOCK_INPUTS': str(first_dir),
                    'INVESTMENT_DATA_FACTOR_CHECKPOINT': str(persistent),
                    'INVESTMENT_DATA_STOCK_QUOTA_MARKER': str(marker),
                    'TUSHARE': 'test-provider-key'}):
                provider = mock.Mock()
                provider.adj_factor.side_effect = [
                    evidence, RuntimeError('您访问接口(adj_factor)频率超限(5次/天)')]
                stock_provider_inputs.set_checkpoint_scope(baseline)
                stock_provider_inputs.request(provider, 'adj_factor', trade_date='20261221')
                with self.assertRaisesRegex(RuntimeError, '5次/天'):
                    stock_provider_inputs.request(provider, 'adj_factor', trade_date='20261222')
                self.assertTrue(marker.is_file())
                checkpoint, = persistent.glob('*.fernet')
                self.assertNotIn(b'688798.SH', checkpoint.read_bytes())

                other = mock.Mock()
                other.adj_factor.side_effect = RuntimeError('network lookup')
                os.environ['INVESTMENT_DATA_STOCK_INPUTS'] = str(second_dir)
                stock_provider_inputs.set_checkpoint_scope(baseline)
                restored = stock_provider_inputs.request(other, 'adj_factor', trade_date='20261221')
                pandas.testing.assert_frame_equal(restored, evidence)
                other.adj_factor.assert_not_called()

                for file in second_dir.glob('*.json'):
                    file.unlink()
                stock_provider_inputs.set_checkpoint_scope({**baseline, 'commit': 'c' * 32})
                with self.assertRaisesRegex(RuntimeError, 'network lookup'):
                    stock_provider_inputs.request(other, 'adj_factor', trade_date='20261221')

                stock_provider_inputs.set_checkpoint_scope(baseline)
                after_expiration = time.time() + stock_provider_inputs.CHECKPOINT_LIFETIME_SECONDS + 10
                with mock.patch.object(stock_provider_inputs.time, 'time', return_value=after_expiration):
                    with self.assertRaisesRegex(RuntimeError, 'network lookup'):
                        stock_provider_inputs.request(other, 'adj_factor', trade_date='20261221')

                checkpoint.write_bytes(checkpoint.read_bytes()[:-4] + b'0000')
                with self.assertRaisesRegex(RuntimeError, 'network lookup'):
                    stock_provider_inputs.request(other, 'adj_factor', trade_date='20261221')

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

    def test_known_hourly_quota_is_paced_before_the_next_distinct_request(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
                os.environ, {'INVESTMENT_DATA_STOCK_INPUTS': directory}), \
                mock.patch.object(stock_provider_inputs.time, 'sleep') as sleep, \
                mock.patch.object(stock_provider_inputs.time, 'monotonic', return_value=104):
            timing = Path(directory) / 'adj_factor-timing.json'
            timing.write_text(json.dumps([3601, 100]))
            provider = mock.Mock()
            provider.adj_factor.return_value = pandas.DataFrame(
                [{'ts_code': '688798.SH', 'trade_date': '20261222', 'adj_factor': 1.4217}])
            stock_provider_inputs.request(provider, 'adj_factor', trade_date='20261222')
            sleep.assert_called_once_with(3597)
            provider.adj_factor.assert_called_once_with(trade_date='20261222')

    def test_only_a_current_certificate_with_full_calendar_coverage_skips_collection(self):
        certificate = {'result': 'verified', 'trade_date': '2026-12-21'}
        with mock.patch.object(source_certificate, 'verify', return_value=certificate), \
                mock.patch('ops.trading_calendar.stored_open_dates', return_value=['20261221']) as dates:
            self.assertTrue(source_certificate.verified_through(mock.Mock(), '20261221'))
            dates.return_value = ['20261221', '20261222']
            self.assertFalse(source_certificate.verified_through(mock.Mock(), '20261222'))
            dates.side_effect = ValueError('Incomplete calendar')
            self.assertFalse(source_certificate.verified_through(mock.Mock(), '20261222'))
