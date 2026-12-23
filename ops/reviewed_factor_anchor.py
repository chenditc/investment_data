"""Recognize a reviewed provider correction without changing any stored price."""
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path


RECORD = Path(__file__).with_name('reviewed_factor_anchor_20261208.json')
RECORD_SHA256 = '79635227d9ae59089a530207e0cc0a2e0b12f030358b5781d55a1ca215e7cb76'
SECOND_RECORD = Path(__file__).with_name('reviewed_factor_anchor_600567_20261208.json')
SECOND_RECORD_SHA256 = 'bae068d09083a23115291832fdff0ab66963cff7d39ef2dde4c2e22711f5bc6b'

AWINIC_SYMBOL = '688798.SH'
AWINIC_EFFECTIVE_DATE = '20261221'
AWINIC_REGISTERED_SCALE = 0.9997889850179363
AWINIC_PREVIOUS_PROVIDER_FACTOR = 1.4214
AWINIC_RESTATED_PROVIDER_FACTOR = 1.4217


def effective_provider_scale(symbol, trade_date, registered_scale):
    """Keep the audited Awinic series on its published basis."""
    day = str(trade_date).replace('-', '')
    if symbol != AWINIC_SYMBOL or day < AWINIC_EFFECTIVE_DATE:
        return registered_scale
    if not math.isclose(registered_scale, AWINIC_REGISTERED_SCALE, rel_tol=1e-14):
        raise ValueError('The reviewed provider scale for 688798.SH changed')
    # The Dec 21 published raw bar was scaled from 1.4214. Tushare now
    # reports 1.4217 on both sides of the publication cutoff, as confirmed
    # by the single-stock history query in Actions run 51376232159.
    return registered_scale * AWINIC_PREVIOUS_PROVIDER_FACTOR / AWINIC_RESTATED_PROVIDER_FACTOR


def reviewed_anchor(symbol, trade_date, close, adjclose, aligned_factor, scale,
                    published_commit=None):
    record_path, record_sha256 = ((SECOND_RECORD, SECOND_RECORD_SHA256)
                                 if symbol == '600567.SH' else (RECORD, RECORD_SHA256))
    payload = record_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != record_sha256:
        raise ValueError('Reviewed factor anchor evidence changed')
    record = json.loads(payload)
    day = str(trade_date).replace('-', '')
    if symbol != record['symbol'] or day != record['trade_date']:
        return None
    if published_commit is not None and published_commit != record['published_source_commit']:
        return None
    values = [(close, record['close']), (adjclose, record['stored_adjclose']),
              (aligned_factor, record['aligned_revised_factor']),
              (scale, record['registered_scale'])]
    if any(not math.isfinite(float(a)) or not math.isclose(float(a), b, rel_tol=1e-12, abs_tol=1e-12)
           for a, b in values):
        return None
    if not math.isclose(record['revised_provider_factor'] * float(scale),
                        float(aligned_factor), rel_tol=1e-12, abs_tol=1e-12):
        return None
    def cents(value):
        return Decimal(str(value)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    # Both the old and revised raw anchor must export the same canonical cents.
    ratio = record['canonical_link_ratio']
    expected = cents(record['canonical_adjclose'])
    if (cents(float(adjclose) / ratio) != expected
            or cents(float(close) * float(aligned_factor) / ratio) != expected):
        return None
    return {'id': record['id'], 'evidence_sha256': record_sha256,
            'published_source_commit': record['published_source_commit']}
