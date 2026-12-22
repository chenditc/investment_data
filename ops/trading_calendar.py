"""Read the stored SSE calendar for an incremental collection run."""
import datetime
import json
import os
from pathlib import Path

from ops.install_provider_scale_20261123 import Database


SSE_CALENDAR = (
    "SELECT DATE_FORMAT(date, '%Y%m%d') AS cal_date, "
    "CASE WHEN is_open = 1 THEN '1' WHEN is_open = 0 THEN '0' END AS is_open "
    "FROM ts_trade_day_calendar WHERE exchange = 'SSE'"
)


def stored_open_dates(start_date, end_date):
    checkout = os.environ.get("INVESTMENT_DATA_CALENDAR_DB")
    if not checkout:
        return None
    start = datetime.datetime.strptime(start_date, "%Y%m%d").date()
    end = datetime.datetime.strptime(end_date, "%Y%m%d").date()
    if start.strftime("%Y%m%d") != start_date or end.strftime("%Y%m%d") != end_date or start > end:
        raise ValueError("Invalid Dolt trading calendar window")

    snapshot = os.environ.get("INVESTMENT_DATA_CALENDAR_FILE")
    if snapshot:
        all_rows = json.loads(Path(snapshot).read_text())
        rows = [row for row in all_rows if start_date <= row["cal_date"] <= end_date]
    else:
        rows = Database(checkout).query(SSE_CALENDAR + f" AND date BETWEEN '{start}' AND '{end}' ORDER BY date")
    expected = [(start + datetime.timedelta(days=offset)).strftime("%Y%m%d")
                for offset in range((end - start).days + 1)]
    if [row["cal_date"] for row in rows] != expected or any(str(row["is_open"]) not in ("0", "1") for row in rows):
        raise ValueError(f"Incomplete Dolt SSE trading calendar for {start} through {end}")
    return [row["cal_date"] for row in rows if str(row["is_open"]) == "1"]


if __name__ == "__main__":
    print(json.dumps(Database(os.environ["INVESTMENT_DATA_CALENDAR_DB"]).query(SSE_CALENDAR + " ORDER BY date")))
