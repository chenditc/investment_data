"""Reuse date-bound Tushare stock inputs within one collector run."""

import hashlib
import json
import os
from pathlib import Path
import time

import pandas


def request(provider, endpoint, **params):
    get = getattr(provider, endpoint)
    directory = os.environ.get('INVESTMENT_DATA_STOCK_INPUTS')
    if not directory:
        return get(**params)

    key = json.dumps([endpoint, params], sort_keys=True).encode()
    cache = Path(directory) / (hashlib.sha256(key).hexdigest() + '.json')
    if cache.is_file():
        return pandas.DataFrame(**json.loads(cache.read_text()))

    # Tushare can report the minute and hour limits on successive calls.
    # Wait once for each observed limit. Surface day limits and other errors.
    pending_limits = {'1次/分钟': 61, '1次/小时': 3601}
    while True:
        try:
            frame = get(**params)
            break
        except Exception as error:
            limit = next((item for item in pending_limits
                          if f'您访问接口({endpoint})频率超限({item})' in str(error)), None)
            if limit is None:
                raise
            seconds = pending_limits.pop(limit)
            print(f'::warning::Tushare {endpoint} quota {limit}; waiting {seconds} seconds.', flush=True)
            time.sleep(seconds)
    if not frame.empty:
        values = frame.to_dict(orient='split')
        # The provider's DataFrame index is not part of the response.
        values.pop('index')
        temporary = cache.with_suffix('.tmp')
        temporary.write_text(json.dumps(values))
        temporary.replace(cache)
    return frame
