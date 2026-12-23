import tushare as ts
import os
import datetime
import pandas
import fire
import time
from zoneinfo import ZoneInfo

ts.set_token(os.environ["TUSHARE"])
pro=ts.pro_api()
file_path = os.path.dirname(os.path.realpath(__file__))

def get_trade_cal(start_date, end_date):
    if os.environ.get('INVESTMENT_DATA_CALENDAR_DB'):
        from ops.trading_calendar import stored_open_dates
        return pandas.DataFrame({'cal_date': stored_open_dates(start_date, end_date)})
    df = pro.trade_cal(exchange='SSE', is_open='1',
                            start_date=start_date,
                            end_date=end_date,
                            fields='cal_date')
    df = df.sort_values(by="cal_date").reset_index(drop=True)
    return df

index_list = ['399300.SZ', '000905.SH', '000300.SH', '000906.SH', '000852.SH', '000985.SH']
required_price_fields = ["open", "high", "low", "close", "vol", "amount"]
ONE_PER_MINUTE_LIMIT = "您访问接口(index_daily)频率超限(1次/分钟)"
ONE_PER_HOUR_LIMIT = "您访问接口(index_daily)频率超限(1次/小时)"
FIVE_PER_DAY_LIMIT = "您访问接口(index_daily)频率超限(5次/天)"
ONE_MINUTE_INTERVAL = 61
QUOTA_UNAVAILABLE = 76

def drop_incomplete_price_rows(df, index_name):
    missing_columns = [column for column in required_price_fields if column not in df.columns]
    if missing_columns:
        raise ValueError(f"Missing required price columns for {index_name}: {missing_columns}")

    incomplete_mask = df[required_price_fields].replace("", pandas.NA).isna().any(axis=1)
    if incomplete_mask.any():
        skipped_rows = df.loc[incomplete_mask, ["ts_code", "trade_date", *required_price_fields]]
        skipped_items = [
            f"{row.ts_code} {row.trade_date}" for row in skipped_rows.head(10).itertuples(index=False)
        ]
        skipped_desc = ", ".join(skipped_items)
        if len(skipped_rows) > len(skipped_items):
            skipped_desc = f"{skipped_desc}, ..."
        print(f"Skipping {len(skipped_rows)} incomplete price rows for {index_name}: {skipped_desc}")
        df = df.loc[~incomplete_mask].copy()

    return df

def closed_price_date(end_date, now=None):
    requested = str(end_date)
    parsed = datetime.datetime.strptime(requested, '%Y%m%d').date()
    if parsed.strftime('%Y%m%d') != requested:
        raise ValueError('Index end date must use YYYYMMDD')
    now = (now or datetime.datetime.now(ZoneInfo('Asia/Shanghai'))).astimezone(ZoneInfo('Asia/Shanghai'))
    due = now.date() if now.hour >= 17 else now.date() - datetime.timedelta(days=1)
    return min(parsed, due).strftime('%Y%m%d')


def dump_index_data(start_date="19900101", end_date="20500101", skip_exists=True,
                    allow_hourly_limit=False, allow_quota_fallback=False):
    start_date = str(start_date)
    if datetime.datetime.strptime(start_date, '%Y%m%d').strftime('%Y%m%d') != start_date:
        raise ValueError('Index start date must use YYYYMMDD')
    end_date = closed_price_date(end_date)
    if start_date > end_date:
        raise ValueError('Index start date is after the completed-day cutoff')
    trade_date_df = get_trade_cal(start_date, end_date)
    dates = trade_date_df['cal_date'].tolist()
    if len(dates) != len(set(dates)) or any(
            not isinstance(d, str) or len(d) != 8 or not d.isdigit()
            or not start_date <= d <= end_date for d in dates):
        raise ValueError('Index calendar exceeds the requested completed-day window')

    if not os.path.exists(f"{file_path}/index/"):
        os.makedirs(f"{file_path}/index/")

    request_delay = 0
    for index_name in index_list:
        print(f"Processing {index_name}")
        filename = f'{file_path}/index/{index_name}.csv'
        result_df_list = []
        for offset in range(0, len(trade_date_df), 4000):
            slice_start = trade_date_df['cal_date'].iloc[offset]
            end_index = min(offset + 3999, len(trade_date_df) - 1)
            slice_end = trade_date_df['cal_date'].iloc[end_index]
            if request_delay:
                time.sleep(request_delay)
            for attempt in range(2):
                try:
                    df = pro.index_daily(ts_code=index_name, start_date=slice_start, end_date=slice_end)
                    break
                except Exception as error:
                    message = str(error)
                    hourly_limited = ONE_PER_HOUR_LIMIT in message
                    daily_limited = FIVE_PER_DAY_LIMIT in message
                    if ((allow_hourly_limit and hourly_limited)
                            or (allow_quota_fallback and (hourly_limited or daily_limited))):
                        limit = "five requests per day" if daily_limited else "one request per hour"
                        print(f"::warning::Tushare index_daily allows {limit}. Checking stored index bars.")
                        raise SystemExit(QUOTA_UNAVAILABLE) from None
                    if attempt or ONE_PER_MINUTE_LIMIT not in message:
                        raise
                    request_delay = ONE_MINUTE_INTERVAL
                    print(f"::warning::Tushare index_daily allows one request per minute. Waiting {request_delay}s.")
                    time.sleep(request_delay)
            if df.empty:
                continue
            if (not df['ts_code'].eq(index_name).all()
                    or not df['trade_date'].map(lambda d: isinstance(d, str) and slice_start <= d <= slice_end).all()):
                raise ValueError(f'Index response exceeds the requested completed-day window: {index_name}')
            result_df_list.append(df)
        if len(result_df_list) == 0:
            continue
        result_df = pandas.concat(result_df_list)
        result_df = drop_incomplete_price_rows(result_df, index_name)
        if result_df.empty:
            continue
        result_df["tradedate"] = result_df["trade_date"]
        result_df["volume"] = result_df["vol"]
        result_df["symbol"] = result_df["ts_code"]
        result_df["adjclose"] = result_df["close"]
        result_df.to_csv(filename, index=False)

if __name__ == '__main__':
    fire.Fire(dump_index_data)
