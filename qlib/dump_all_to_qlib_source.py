import fire
import os
import re
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from sqlalchemy import bindparam, create_engine, text


EXPORT_QUERY = """
select *, amount / volume * 10 as vwap
from final_a_stock_eod_price
order by symbol, tradedate
"""


TUSHARE_EQUITY_SHARES_PER_LOT = 100

# Beijing Stock Exchange assigns 920xxx to listed stocks. An exact Tushare
# code match also covers their quotes when Dolt still lists the old codes.
SHARE_EXPORT_QUERY = """
select f.*, f.amount * 1000 / nullif(f.volume * :shares_per_lot, 0) as vwap,
       case when p.symbol is null then 0 else 1 end as verified_equity_lots
from final_a_stock_eod_price f
left join ts_link_table l on l.w_symbol = f.symbol
left join ts_a_stock_list s on s.ts_code = l.link_symbol
    and f.tradedate >= s.list_date and (s.delist_date is null or f.tradedate <= s.delist_date)
left join ts_a_stock_eod_price p on p.symbol = l.link_symbol and p.tradedate = f.tradedate
    and (
      s.ts_code is not null
      or (f.symbol like 'BJ920___' and p.symbol like '920___.BJ'
          and substr(f.symbol, 3, 6) = substr(p.symbol, 1, 6))
    )
    and p.open = f.open and p.high = f.high and p.low = f.low and p.close = f.close
    and p.volume = f.volume and p.volume >= 0
    and (f.amount is null or p.amount = f.amount)
where f.symbol in :symbols and f.tradedate between :start_date and :end_date
order by f.symbol, f.tradedate
"""


def _share_export_params(share_symbols, start_date, end_date):
  if isinstance(share_symbols, str):
    share_symbols = share_symbols.split(",")
  if not isinstance(share_symbols, (list, tuple)) or not share_symbols or any(
      not isinstance(symbol, str) or not re.fullmatch(r"[A-Z]{2}[0-9]{6}", symbol)
      for symbol in share_symbols
  ):
    raise ValueError("share_symbols must contain Qlib stock codes such as SH600519")
  for value in (start_date, end_date):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
      raise ValueError("share export requires start_date and end_date in YYYY-MM-DD format")
  if start_date > end_date:
    raise ValueError("start_date must be on or before end_date")
  return {
    "symbols": list(dict.fromkeys(share_symbols)),
    "start_date": start_date,
    "end_date": end_date,
    "shares_per_lot": TUSHARE_EQUITY_SHARES_PER_LOT,
  }


def _export_verified_shares(connection, output_dir, chunk_rows, params):
  query = text(SHARE_EXPORT_QUERY).bindparams(bindparam("symbols", expanding=True))
  chunks = pd.read_sql_query(query, connection, params=params, chunksize=chunk_rows)

  def share_chunks():
    for chunk in chunks:
      unverified = chunk.loc[chunk.pop("verified_equity_lots") != 1, ["symbol", "tradedate"]]
      if not unverified.empty:
        row = unverified.iloc[0]
        raise ValueError(f"No matching Tushare equity lot record for {row.symbol} on {row.tradedate}")
      yield chunk.assign(volume=chunk["volume"] * params["shares_per_lot"])

  output_dir = Path(output_dir)
  output_dir.parent.mkdir(parents=True, exist_ok=True)
  with TemporaryDirectory(prefix=".qlib-shares-", dir=output_dir.parent) as temporary:
    stage = Path(temporary) / "csv"
    counts = _write_symbol_chunks(share_chunks(), stage)
    missing = set(params["symbols"]) - {path.stem for path in stage.iterdir()}
    if missing:
      raise ValueError(f"No price rows for requested symbols: {', '.join(sorted(missing))}")
    if output_dir.exists():
      raise FileExistsError(output_dir)
    stage.rename(output_dir)
  return counts


def _write_symbol_chunks(chunks, output_dir, skip_exists=False):
  output_dir = Path(output_dir)
  output_dir.mkdir(parents=True, exist_ok=True)
  preexisting = {path.name for path in output_dir.glob("*.csv")} if skip_exists else set()
  emitted = set()
  row_count = 0

  for chunk in chunks:
    if chunk.empty:
      continue
    if "symbol" not in chunk.columns:
      raise ValueError("export query did not return a symbol column")
    row_count += len(chunk)
    for symbol, frame in chunk.groupby("symbol", sort=False):
      filename = f"{symbol}.csv"
      if filename in preexisting:
        continue
      path = output_dir / filename
      first_write = filename not in emitted
      frame.to_csv(
        path,
        index=False,
        mode="w" if first_write else "a",
        header=first_write,
      )
      emitted.add(filename)

  if row_count == 0:
    raise ValueError("final_a_stock_eod_price export returned no rows")
  if not emitted and not preexisting:
    raise ValueError("final_a_stock_eod_price export produced no symbol files")
  return row_count, len(emitted)


def dump_all_to_sqlib_source(
    skip_exists=False, chunk_rows=50000, share_symbols=None, start_date=None, end_date=None
):
  if not isinstance(chunk_rows, int) or isinstance(chunk_rows, bool) or chunk_rows <= 0:
    raise ValueError("chunk_rows must be a positive integer")
  script_path = os.path.dirname(os.path.realpath(__file__))
  output_dir = os.environ.get("QLIB_SOURCE_DIR", f'{script_path}/qlib_source')

  share_params = None
  if share_symbols is not None:
    share_params = _share_export_params(share_symbols, start_date, end_date)
    if skip_exists or "QLIB_SOURCE_DIR" not in os.environ:
      raise ValueError("share export requires a new QLIB_SOURCE_DIR and skip_exists=False")
    if os.path.lexists(output_dir):
      raise FileExistsError(output_dir)
  elif start_date is not None or end_date is not None:
    raise ValueError("start_date and end_date require share_symbols")

  sql_engine = create_engine(
    "mysql+pymysql://root:@127.0.0.1/investment_data",
    pool_recycle=3600,
  )
  try:
    with sql_engine.connect().execution_options(
      stream_results=True,
      max_row_buffer=chunk_rows,
    ) as connection:
      if share_params is None:
        chunks = pd.read_sql_query(text(EXPORT_QUERY), connection, chunksize=chunk_rows)
        row_count, symbol_count = _write_symbol_chunks(chunks, output_dir, skip_exists=skip_exists)
      else:
        row_count, symbol_count = _export_verified_shares(connection, output_dir, chunk_rows, share_params)
  finally:
    sql_engine.dispose()

  print(
    f"Exported {row_count} rows into {symbol_count} symbol CSV files "
    f"with chunks of at most {chunk_rows} rows"
  )

if __name__ == "__main__":
  fire.Fire(dump_all_to_sqlib_source)
