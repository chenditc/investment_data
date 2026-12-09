import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import pandas as pd
from ops import reviewed_factor_anchor as review
from ops import reconcile_unpublished as reconciliation
from test_pipeline_factor_anchor import module as collector


class ReviewedFactorAnchorTest(unittest.TestCase):
    def setUp(self):
        self.record = json.loads(review.RECORD.read_bytes())
        r = self.record
        self.args = [r['symbol'], r['trade_date'], r['close'], r['stored_adjclose'],
                     r['aligned_revised_factor'], r['registered_scale']]

    def test_exact_review_preserves_published_cents_and_original_tolerance(self):
        r = self.record
        difference = abs(r['stored_adjclose'] / r['close'] - r['aligned_revised_factor'])
        self.assertGreater(difference, r['aligned_revised_factor'] * .00001 + .000001)
        result = review.reviewed_anchor(*self.args, published_commit=r['published_source_commit'])
        self.assertEqual(result['id'], r['id'])
        self.assertEqual(result['evidence_sha256'], hashlib.sha256(review.RECORD.read_bytes()).hexdigest())

    def test_every_identity_value_and_reference_is_pinned(self):
        for position, value in [(0, '600186.SH'), (1, '20261207'), (1, '20261209'),
                                (2, 4.63), (3, 33.74448), (4, 7.3041),
                                (4, 7.3039), (5, 1.0)]:
            with self.subTest(position=position, value=value):
                args = list(self.args); args[position] = value
                self.assertIsNone(review.reviewed_anchor(*args))
        self.assertIsNone(review.reviewed_anchor(*self.args, published_commit='a' * 32))

    def test_invalid_numeric_values_cannot_match_a_review(self):
        for position in range(2, 6):
            for value in [0., -1., float('nan'), float('inf')]:
                with self.subTest(position=position, value=value):
                    args = list(self.args); args[position] = value
                    self.assertIsNone(review.reviewed_anchor(*args))

    def test_evidence_tampering_fails_closed(self):
        with mock.patch.object(Path, 'read_bytes', return_value=b'{}'):
            with self.assertRaisesRegex(ValueError, 'evidence changed'):
                review.reviewed_anchor(*self.args)

    def test_a_record_that_changes_published_cents_is_rejected(self):
        record = copy.deepcopy(self.record)
        record['canonical_adjclose'] = 33.75
        payload = json.dumps(record).encode()
        with mock.patch.object(Path, 'read_bytes', return_value=payload), \
                mock.patch.object(review, 'RECORD_SHA256', hashlib.sha256(payload).hexdigest()):
            self.assertIsNone(review.reviewed_anchor(*self.args))

    def frames(self):
        r = self.record
        stored = pd.DataFrame({'symbol': [r['symbol']], 'close': [r['close']],
                               'adjclose': [r['stored_adjclose']]})
        fresh = pd.DataFrame({'ts_code': [r['symbol']], 'trade_date': [r['trade_date']],
                              'adj_factor': [r['revised_provider_factor']]})
        return stored, fresh

    def test_collector_accepts_only_the_reviewed_anchor_without_mutating_inputs(self):
        stored, fresh = self.frames()
        before = stored.copy(deep=True)
        original = fresh.copy(deep=True)
        with mock.patch.object(collector.pandas, 'read_sql', return_value=stored), \
                mock.patch.object(collector.pro, 'adj_factor', return_value=fresh):
            collector.verify_adjustment_anchor(mock.Mock(), '20261208',
                {'600185.SH': (self.record['registered_scale'], '20261123')})
        pd.testing.assert_frame_equal(stored, before)
        pd.testing.assert_frame_equal(fresh, original)

    def test_an_additional_unreviewed_change_still_blocks_collection(self):
        stored, fresh = self.frames()
        stored.loc[1] = ['600186.SH', 4.62, 33.74401800632522]
        fresh.loc[1] = ['600186.SH', '20261208', 1.0]
        with mock.patch.object(collector.pandas, 'read_sql', return_value=stored), \
                mock.patch.object(collector.pro, 'adj_factor', return_value=fresh):
            with self.assertRaisesRegex(RuntimeError, '600186.SH'):
                collector.verify_adjustment_anchor(mock.Mock(), '20261208',
                    {'600185.SH': (self.record['registered_scale'], '20261123')})

    def test_reconciliation_requires_the_published_source_commit(self):
        r = self.record
        bar = {'symbol': r['symbol'], 'tradedate': '2026-12-08',
               'close': r['close'], 'adjclose': r['stored_adjclose']}
        accepted = reconciliation.anchor(bar, r['revised_provider_factor'],
                                         r['registered_scale'], r['published_source_commit'])
        self.assertEqual(accepted['id'], r['id'])
        with self.assertRaisesRegex(ValueError, 'Trusted provider adjustment anchor changed'):
            reconciliation.anchor(bar, r['revised_provider_factor'], r['registered_scale'], 'a' * 32)

    def test_subsequent_day_uses_fresh_factors_with_the_existing_scale(self):
        r = self.record
        prices = pd.DataFrame({'ts_code': ['600185.SH'], 'trade_date': ['20261209'],
            'open': [4.58], 'high': [4.62], 'low': [4.40], 'close': [4.49],
            'vol': [486798.41], 'amount': [218518.059]})
        factors = pd.DataFrame({'ts_code': ['600185.SH'], 'trade_date': ['20261209'],
                                'adj_factor': [7.3041]})
        with mock.patch.object(collector.pro, 'daily', return_value=prices), \
                mock.patch.object(collector.pro, 'adj_factor', return_value=factors):
            frame = collector.get_daily('20261209', {'600185.SH': (r['registered_scale'], '20261123')})
        self.assertAlmostEqual(frame['adj_close'].iloc[0], 4.49 * 7.3041 * r['registered_scale'])
        self.assertEqual(frame['adj_factor'].iloc[0], r['aligned_revised_factor'])
