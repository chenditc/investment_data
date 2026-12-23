"""Read the affected stock's recent adjustment factors through one provider request."""
import json
from pathlib import Path

from diagnose_factor_20261222 import tushare


SYMBOL = "688798.SH"
DATE_RANGE = {"ts_code": SYMBOL, "start_date": "20261218", "end_date": "20261223"}
EXPECTED_DAYS = {"20261218", "20261221", "20261222", "20261223"}


rows, proof = tushare("adj_factor", "20261218-20261223", "ts_code,trade_date,adj_factor", DATE_RANGE)
if any(row["ts_code"] != SYMBOL for row in rows) or len(rows) != len(EXPECTED_DAYS) \
        or {row["trade_date"] for row in rows} != EXPECTED_DAYS:
    raise ValueError("Incomplete or unexpected provider history")
result = {"source": "Tushare adj_factor", "input": proof,
          "rows": sorted(rows, key=lambda row: row["trade_date"])}
Path("factor-comparison.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result), flush=True)
