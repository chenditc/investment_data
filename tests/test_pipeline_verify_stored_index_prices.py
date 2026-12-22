import unittest
from unittest.mock import Mock, patch

from ops import verify_stored_index_prices as indices


class StoredIndexPricesTest(unittest.TestCase):
    def setUp(self):
        self.official = {
            "open": "3980.92", "high": "3992.63", "low": "3947.67", "close": "3956.55",
            "tradingVol": "14843071500", "tradingValue": "3925.56",
        }
        self.raw = {
            "symbol": "000300.SH", "trade_date": "20261222",
            "open": "3980.9222", "high": "3992.6276", "low": "3947.6705", "close": "3956.5488",
            "volume": "148430715", "amount": "392555503.226", "adjclose": "3956.5488",
        }

    def test_matches_csi_prices_reported_in_different_units(self):
        indices.verify_bar(self.raw, self.official)
        for field, value in (("open", "3981"), ("volume", "148430716"), ("amount", "392560000"),
                             ("adjclose", "3956.55")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "disagrees with CSI"):
                indices.verify_bar({**self.raw, field: value}, self.official)

    def test_incomplete_index_cohort_fails_before_accepting_the_existing_rows(self):
        db, session = Mock(), Mock()
        db.query.return_value = [self.raw]
        with patch.object(indices, "stored_open_dates", return_value=["20261221", "20261222"]):
            with self.assertRaisesRegex(ValueError, "coverage is incomplete"):
                indices.verify_latest(db, "20261221", "20261222", session)
        session.get.assert_not_called()
