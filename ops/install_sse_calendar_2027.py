"""Install the 2027 calendar announced in SSE notice 上证函〔2026〕4229号."""

import argparse
from datetime import date, timedelta

from ops.install_provider_scale_20261123 import Database
from ops.source_certificate import verify


# https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20261224_10842072.shtml
CLOSURES = (
    ((1, 1), (1, 3)),
    ((2, 5), (2, 14)),
    ((4, 3), (4, 5)),
    ((5, 1), (5, 5)),
    ((6, 9), (6, 9)),
    ((9, 15), (9, 15)),
    ((10, 1), (10, 7)),
)
FIRST_DAY = date(2027, 1, 1)
LAST_DAY = date(2027, 12, 31)
TABLE = "ts_trade_day_calendar"
CALENDAR_SQL = f"""
    SELECT DATE_FORMAT(date, '%Y-%m-%d') AS calendar_date,
           CAST(is_open AS CHAR) AS is_open
    FROM {TABLE}
    WHERE exchange = 'SSE' AND date BETWEEN '{FIRST_DAY}' AND '{LAST_DAY}'
    ORDER BY date
"""


def expected_calendar():
    closures = [(date(2027, *start), date(2027, *end)) for start, end in CLOSURES]
    result = {}
    for offset in range((LAST_DAY - FIRST_DAY).days + 1):
        day = FIRST_DAY + timedelta(days=offset)
        is_open = day.weekday() < 5 and not any(start <= day <= end for start, end in closures)
        result[day.isoformat()] = "1" if is_open else "0"
    return result


def install(db):
    expected = expected_calendar()
    rows = db.query(CALENDAR_SQL)
    existing = {row["calendar_date"]: row["is_open"] for row in rows}
    if len(rows) != len(existing) or any(expected.get(day) != flag for day, flag in existing.items()):
        raise ValueError("Existing SSE calendar rows disagree with the official 2027 schedule")
    missing = expected.keys() - existing.keys()
    if missing:
        values = ",\n".join(f"('SSE', '{day}', '{expected[day]}')" for day in sorted(missing))
        db.run("sql", "-q", f"INSERT INTO {TABLE} (exchange, date, is_open) VALUES {values}")
    updated = db.query(CALENDAR_SQL)
    expected_rows = [{"calendar_date": day, "is_open": flag} for day, flag in expected.items()]
    if updated != expected_rows:
        raise ValueError("Stored SSE calendar failed the full 2027 readback")
    print(f"Verified {len(updated)} calendar days ({sum(flag == '1' for flag in expected.values())} open)")
    return len(missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", help="Clean Dolt checkout at origin/master")
    args = parser.parse_args()
    db = Database(args.checkout)
    if db.query("SELECT COUNT(*) AS n FROM dolt_status")[0]["n"]:
        raise ValueError("The Dolt worktree must be clean before calendar maintenance")
    if db.query("SELECT DOLT_HASHOF('HEAD') AS hash") != db.query(
        "SELECT DOLT_HASHOF('origin/master') AS hash"
    ):
        raise ValueError("The Dolt worktree must start at origin/master")
    if verify(db)["result"] != "verified":
        raise ValueError("Calendar maintenance requires a certified source snapshot")
    inserted = install(db)
    if verify(db)["result"] != "verified":
        raise ValueError("Source certification changed during calendar maintenance")
    if inserted:
        changed = db.query("SELECT table_name FROM dolt_status")
        if changed != [{"table_name": TABLE}]:
            raise ValueError("Calendar maintenance changed unexpected tables")
        db.run("add", TABLE)
        db.run("commit", "-m", "Extend the SSE trading calendar through 2027 (notice 4229)")
    print(f"Inserted {inserted} SSE calendar rows")


if __name__ == "__main__":
    main()
