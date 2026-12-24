"""Reuse date-bound Tushare stock inputs during a bounded reconciliation."""

import base64
import hashlib
import json
import os
from pathlib import Path
import time

import pandas

CHECKPOINT_LIFETIME_SECONDS = 36 * 3600


def set_checkpoint_scope(published):
    """Separate checkpoints belonging to different formal release baselines."""
    local = os.environ.get('INVESTMENT_DATA_STOCK_INPUTS')
    if local and os.environ.get('INVESTMENT_DATA_FACTOR_CHECKPOINT'):
        scope = [published['commit'], published['manifest_sha256']]
        (Path(local) / 'factor-scope.json').write_text(json.dumps(scope))


def factor_checkpoint(local, endpoint, params):
    checkpoint = os.environ.get('INVESTMENT_DATA_FACTOR_CHECKPOINT')
    token = os.environ.get('TUSHARE')
    scope = local / 'factor-scope.json'
    if endpoint != 'adj_factor' or not checkpoint or not token or not scope.is_file():
        return None
    # The restored Actions cache is readable by forks. Encrypt and authenticate
    # the response using a key scoped to this collector and provider credential.
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    identity = json.dumps([json.loads(scope.read_text()), endpoint, params], sort_keys=True)
    path = Path(checkpoint) / (hashlib.sha256(identity.encode()).hexdigest() + '.fernet')
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b'chenditc/investment_data factor checkpoint v1').derive(token.encode())
    return path, identity, Fernet(base64.urlsafe_b64encode(key))


def read_checkpoint(checkpoint):
    from cryptography.fernet import InvalidToken

    path, identity, cipher = checkpoint
    if not path.is_file():
        return None
    try:
        data = json.loads(cipher.decrypt(path.read_bytes(), ttl=CHECKPOINT_LIFETIME_SECONDS))
    except (InvalidToken, ValueError):
        return None
    return data['frame'] if data['identity'] == identity else None


def save_checkpoint(checkpoint, values, params):
    path, identity, cipher = checkpoint
    frame = pandas.DataFrame(**values)
    if (not {'ts_code', 'trade_date', 'adj_factor'} <= set(frame.columns)
            or not frame['trade_date'].eq(params.get('trade_date')).all()
            or frame['ts_code'].duplicated().any()):
        return False
    if 'ts_code' in params and (len(frame) != 1 or not frame['ts_code'].eq(params['ts_code']).all()):
        return False
    payload = json.dumps({'identity': identity, 'frame': values})
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(cipher.encrypt(payload.encode()))
    temporary.replace(path)
    return True


def request(provider, endpoint, **params):
    get = getattr(provider, endpoint)
    directory = os.environ.get('INVESTMENT_DATA_STOCK_INPUTS')
    if not directory:
        return get(**params)

    local = Path(directory)
    key = json.dumps([endpoint, params], sort_keys=True).encode()
    cache = local / (hashlib.sha256(key).hexdigest() + '.json')
    if cache.is_file():
        return pandas.DataFrame(**json.loads(cache.read_text()))

    checkpoint = factor_checkpoint(local, endpoint, params)
    if checkpoint:
        values = read_checkpoint(checkpoint)
        if values is not None:
            print(f'Reused a date-bound Tushare factor checkpoint for {params["trade_date"]}.', flush=True)
            cache.write_text(json.dumps(values))
            return pandas.DataFrame(**values)

    timing_file = local / f'{endpoint}-timing.json'
    interval = 0
    if timing_file.is_file():
        interval, last_success = json.loads(timing_file.read_text())
        remaining = interval - (time.monotonic() - last_success)
        if remaining > 0:
            print(f'Waiting for the observed Tushare {endpoint} quota before requesting {params["trade_date"]}.',
                  flush=True)
            time.sleep(remaining)

    # Tushare can report the minute and hour limits on successive calls.
    # Wait once for each observed limit. Surface day limits and other errors.
    pending_limits = {'1次/分钟': 61, '1次/小时': 3601}
    while True:
        try:
            frame = get(**params)
            break
        except Exception as error:
            marker = os.environ.get('INVESTMENT_DATA_STOCK_QUOTA_MARKER')
            if (checkpoint and marker and (local / 'factor-checkpoint-written').is_file()
                    and '您访问接口(adj_factor)频率超限(5次/天)' in str(error)):
                Path(marker).touch()
            limit = next((item for item in pending_limits
                          if f'您访问接口({endpoint})频率超限({item})' in str(error)), None)
            if limit is None:
                raise
            seconds = pending_limits.pop(limit)
            interval = max(interval, seconds)
            print(f'::warning::Tushare {endpoint} quota {limit}; waiting {seconds} seconds.', flush=True)
            time.sleep(seconds)
    timing_file.write_text(json.dumps([interval, time.monotonic()]))
    if not frame.empty:
        values = frame.to_dict(orient='split')
        # The provider's DataFrame index is not part of the response.
        values.pop('index')
        temporary = cache.with_suffix('.tmp')
        temporary.write_text(json.dumps(values))
        temporary.replace(cache)
        if checkpoint and save_checkpoint(checkpoint, values, params):
            (local / 'factor-checkpoint-written').touch()
    return frame
