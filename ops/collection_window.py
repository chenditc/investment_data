"""Turn a delivered late pre-close run into a bounded closing-data update."""
import datetime
import os
import sys
import time
from zoneinfo import ZoneInfo


CHINA = ZoneInfo('Asia/Shanghai')
MAX_WAIT_SECONDS = 3600


def trading_day(date):
    day = date.strftime('%Y%m%d')
    if os.environ.get('INVESTMENT_DATA_CALENDAR_DB'):
        from ops.trading_calendar import stored_open_dates
        return day in stored_open_dates(day, day)
    # Only the late pre-close path needs this extra provider request.
    import tushare as ts
    ts.set_token(os.environ['TUSHARE'])
    provider = ts.pro_api()
    frame = provider.trade_cal(exchange='SSE', start_date=day, end_date=day,
                               fields='cal_date,is_open')
    if (len(frame) != 1 or not {'cal_date', 'is_open'} <= set(frame.columns)
            or str(frame.iloc[0]['cal_date']) != day
            or str(frame.iloc[0]['is_open']) not in ('0', '1')):
        raise ValueError('Cannot establish the current trading-day close window')
    return str(frame.iloc[0]['is_open']) == '1'


def collection_end_date(clock=None, sleep=None, monotonic=None, is_trading_day=None):
    clock = clock or (lambda: datetime.datetime.now(CHINA))
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic

    def current_time():
        value = clock()
        if value.tzinfo is None:
            raise ValueError('Collection clock must include a timezone')
        return value.astimezone(CHINA)

    now = current_time()
    if now.hour == 16:
        date = now.date()
        target = now.replace(hour=17, minute=0, second=0, microsecond=0)
        deadline = monotonic() + MAX_WAIT_SECONDS
        if (is_trading_day or trading_day)(date):
            print('Delivered before close; waiting until 17:00 Asia/Shanghai '
                  '(at most one hour).', file=sys.stderr, flush=True)
            now = current_time()
            while True:
                if now.date() != date:
                    raise RuntimeError('Collection date changed while waiting for close')
                if now >= target:
                    break
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('Closing-data wait exceeded one hour')
                sleep(min(60, (target - now).total_seconds(), remaining))
                now = current_time()
    last = now.date() if now.hour >= 17 else now.date() - datetime.timedelta(days=1)
    return last.strftime('%Y%m%d')


if __name__ == '__main__':
    if len(sys.argv) != 1:
        raise SystemExit('usage: python3 ops/collection_window.py')
    print(collection_end_date())
