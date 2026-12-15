"""Correct the Dec 14 ex-rights price after Tushare restated its factor."""

import json
import math
import os
from pathlib import Path
import tempfile

from ops.install_provider_scale_20261123 import Database


# CNINFO announcement 2026-090: on Dec 14 the ex-rights reference was
# 3.41, compared with the last pre-suspension close of 3.58.
ANNOUNCEMENT = "https://static.cninfo.com.cn/finalpage/2026-12-11/1225719705.PDF"
BASE = "o65cl8m810l7p8g05e7vb9gal2mqvcku"
DATE = "2026-12-14"
STOCK = "000972.SZ"
CANONICAL = "SZ000972"
RAW_TABLE = "ts_a_stock_eod_price"
CANONICAL_TABLE = "final_a_stock_eod_price"
RAW_BEFORE = 11.52898
RAW_AFTER = 12.103716792724379
FINAL_BEFORE = 11.53
FINAL_AFTER = 12.10
PROVIDER_FACTOR = 3.4285
REGISTERED_SCALE = 1.000091863918915
UNADJUSTED_FIELDS = ("open", "high", "low", "close", "volume", "amount")


def reviewed_diff(table, published):
    """Accept only the audited adjclose cell when the baseline is the old release."""
    if published["commit"] != BASE or published["date"] != DATE:
        return "FALSE"
    if table == RAW_TABLE:
        symbol, before, after = STOCK, RAW_BEFORE, RAW_AFTER
    elif table == CANONICAL_TABLE:
        symbol, before, after = CANONICAL, FINAL_BEFORE, FINAL_AFTER
    else:
        raise ValueError("Unexpected reviewed price table")
    unchanged = " AND ".join(f"(from_{field} <=> to_{field})" for field in UNADJUSTED_FIELDS)
    return (f"(diff_type='modified' AND from_symbol='{symbol}' AND to_symbol='{symbol}' "
            f"AND from_tradedate='{DATE}' AND to_tradedate='{DATE}' "
            f"AND from_adjclose={before} AND to_adjclose={after} AND {unchanged})")


def applied_published_correction(db, published):
    """Recognize both reviewed cells after the caller has checked all historical diffs."""
    if published["commit"] != BASE or published["date"] != DATE:
        return False
    raw = db.query(f"SELECT adjclose FROM {RAW_TABLE} WHERE symbol='{STOCK}' AND tradedate='{DATE}'")
    final = db.query(f"SELECT adjclose FROM {CANONICAL_TABLE} WHERE symbol='{CANONICAL}' AND tradedate='{DATE}'")
    corrected_raw = len(raw) == 1 and float(raw[0]["adjclose"]) == RAW_AFTER
    corrected_final = len(final) == 1 and float(final[0]["adjclose"]) == FINAL_AFTER
    if corrected_raw != corrected_final:
        raise ValueError("Incomplete reviewed Dec 14 ex-rights correction")
    return corrected_raw


def repair(db, load_provider, authorize):
    def row(table, symbol, as_of=""):
        rows = db.query(f"""SELECT {','.join(UNADJUSTED_FIELDS)}, adjclose
            FROM {table}{as_of} WHERE symbol='{symbol}' AND tradedate='{DATE}'""")
        # Dolt's JSON output returns SQL server numbers as strings.
        return {field: float(value) for field, value in rows[0].items()} if rows else None

    current = row(RAW_TABLE, STOCK)
    if current is None or current["adjclose"] != RAW_BEFORE:
        return
    authorize()
    if db.query(f"SELECT DOLT_MERGE_BASE('HEAD','{BASE}') h")[0]["h"] != BASE:
        raise ValueError("The verified Dec 14 source is not an ancestor")
    as_of = f" AS OF '{BASE}'"
    final = row(CANONICAL_TABLE, CANONICAL)
    if current != row(RAW_TABLE, STOCK, as_of) or final != row(CANONICAL_TABLE, CANONICAL, as_of):
        raise ValueError("Published Dec 14 prices differ from the reviewed correction base")
    if current["close"] != 3.53 or final["adjclose"] != FINAL_BEFORE:
        raise ValueError("Unexpected prices in the reviewed correction base")
    link = db.query(f"SELECT w_symbol,adj_ratio FROM ts_link_table WHERE link_symbol='{STOCK}'")
    scale = db.query(f"SELECT scale FROM ts_provider_factor_scale WHERE symbol='{STOCK}'")
    if (len(link) != 1 or link[0]["w_symbol"] != CANONICAL or float(link[0]["adj_ratio"]) != 1
            or len(scale) != 1 or float(scale[0]["scale"]) != REGISTERED_SCALE):
        raise ValueError("The registered price basis for 000972 changed")
    factor, daily = load_provider()
    if factor != PROVIDER_FACTOR or not math.isclose(
            current["close"] * factor * REGISTERED_SCALE, RAW_AFTER, rel_tol=1e-14):
        raise ValueError("Tushare did not confirm the reviewed Dec 14 factor")
    for field, provider in zip(UNADJUSTED_FIELDS, ("open", "high", "low", "close", "vol", "amount")):
        if not math.isclose(current[field], float(daily[provider]), rel_tol=1e-10, abs_tol=1e-6):
            raise ValueError(f"Tushare quote changed for {STOCK} {field}")
    with tempfile.TemporaryDirectory(prefix="reviewed-ex-rights-") as directory:
        path = Path(directory) / "correct.sql"
        path.write_text(f"""START TRANSACTION;
UPDATE {RAW_TABLE} SET adjclose={RAW_AFTER}
WHERE symbol='{STOCK}' AND tradedate='{DATE}' AND adjclose={RAW_BEFORE};
UPDATE {CANONICAL_TABLE} SET adjclose=ROUND({RAW_AFTER}, 2)
WHERE symbol='{CANONICAL}' AND tradedate='{DATE}' AND adjclose={FINAL_BEFORE};
COMMIT;
""")
        db.run("sql", "--file", str(path))
    if row(RAW_TABLE, STOCK) != {**current, "adjclose": RAW_AFTER} \
            or row(CANONICAL_TABLE, CANONICAL) != {**final, "adjclose": FINAL_AFTER}:
        raise ValueError("The Dec 14 correction did not update both adjustment cells")
    print(json.dumps({"reviewed_ex_rights_correction": STOCK, "date": DATE,
                      "base": BASE, "notice": ANNOUNCEMENT,
                      "raw_adjclose_before": RAW_BEFORE, "raw_adjclose_after": RAW_AFTER,
                      "canonical_adjclose_before": FINAL_BEFORE,
                      "canonical_adjclose_after": FINAL_AFTER}))


def load_provider():
    import tushare

    provider = tushare.pro_api(os.environ["TUSHARE"])
    query = {"ts_code": STOCK, "trade_date": DATE.replace("-", "")}
    factor, daily = provider.adj_factor(**query), provider.daily(**query)
    for frame in (factor, daily):
        if len(frame) != 1 or any(frame.iloc[0][key] != value for key, value in query.items()):
            raise ValueError("Tushare did not return the exact Dec 14 price identity")
    return float(factor.iloc[0]["adj_factor"]), daily.iloc[0]


if __name__ == "__main__":
    from ops.reconcile_unpublished import check_authority

    repair(Database("/dolt/investment_data"), load_provider, check_authority)
