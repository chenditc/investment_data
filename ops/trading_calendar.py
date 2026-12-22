"""Read the stored SSE calendar for an incremental collection run."""
import datetime
import os

from ops.install_provider_scale_20261123 import Database


def stored_open_dates(start_date, end_date):
    checkout = os.environ.get("INVESTMENT_DATA_CALENDAR_DB")
    if not checkout:
        return None
    start = datetime.datetime.strptime(start_date, "%Y%m%d").date()
    end = datetime.datetime.strptime(end_date, "%Y%m%d").date()
    if start.strftime("%Y%m%d") != start_date or end.strftime("%Y%m%d") != end_date or start > end:
        raise ValueError("Invalid Dolt trading calendar window")

    rows = Database(checkout).query(
        "SELECT DATE_FORMAT(date, '%Y%m%d') AS cal_date, is_open "
        "FROM ts_trade_day_calendar WHERE exchange = 'SSE' "
        f"AND date BETWEEN '{start}' AND '{end}' ORDER BY date"
    )
    expected = [(start + datetime.timedelta(days=offset)).strftime("%Y%m%d")
                for offset in range((end - start).days + 1)]
    if [row["cal_date"] for row in rows] != expected or any(str(row["is_open"]) not in ("0", "1") for row in rows):
        raise ValueError(f"Incomplete Dolt SSE trading calendar for {start} through {end}")
    return [row["cal_date"] for row in rows if str(row["is_open"]) == "1"]
