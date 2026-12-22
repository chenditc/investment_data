"""Compare the 12/21 and 12/22 provider data with immutable public Dolt snapshots."""

import hashlib
import json
import math
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen


PUBLISHED = "flfe55el3st13130r26eve9i21asl7ov"
CANDIDATE = "c9ba9jcekbqog9ipa0rgqi5jaiojp6fe"
EXCLUDED = {"399300.SZ", "000905.SH", "000300.SH", "000906.SH", "000852.SH", "000985.SH"}
QUOTE_FIELDS = ("open", "high", "low", "close", "volume", "amount")
QUERY = """
query Audit($sql:String!) {
  sqlSelect(ownerName:"chenditc", repoName:"investment_data", refName:"master",
            queryString:$sql, rowLimit:6500) {
    queryExecutionStatus columns { name } rows { columnValues { displayValue } }
  }
}
"""


def request(url, data):
    body = json.dumps(data).encode()
    with urlopen(Request(url, data=body, headers={"Content-Type": "application/json"}),
                 timeout=70) as response:
        return json.load(response)


def dolt(sql):
    response = request("https://www.dolthub.com/graphql", {"query": QUERY, "variables": {"sql": sql}})
    data = response["data"]["sqlSelect"]
    if data["queryExecutionStatus"] != "Success":
        raise ValueError("DoltHub snapshot query failed")
    columns = [column["name"] for column in data["columns"]]
    return [dict(zip(columns, [value["displayValue"] for value in row["columnValues"]]))
            for row in data["rows"]]


def tushare(api, day, fields, extra=None):
    params = dict(extra) if extra is not None else {"trade_date": day}
    token = os.environ["TUSHARE"]
    payload = {"api_name": api, "token": token, "params": params, "fields": fields}
    for retry in (True, False):
        response = request("https://api.tushare.pro", payload)
        if response.get("code") == 0:
            break
        message = str(response.get("msg", "")).replace(token, "[redacted]")[:180]
        if retry and ("次/分钟" in message or "每分钟" in message):
            print(f"Tushare {api} {day} reached a per-minute limit; waiting 61 seconds", flush=True)
            time.sleep(61)
            continue
        raise RuntimeError(f"Tushare {api} {day} error {response.get('code')}: {message}")
    data = response["data"]
    rows = [dict(zip(data["fields"], row)) for row in data["items"]]
    checksum = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    if not rows:
        raise ValueError(f"Tushare {api} returned no rows")
    if extra is None and (any(row["trade_date"] != day for row in rows)
                          or len(rows) != len({row["ts_code"] for row in rows})):
        raise ValueError(f"Wrong-date or duplicate Tushare {api} rows")
    return rows, {"sha256": checksum, "rows": len(rows)}


def report():
    field_sql = ",".join(QUOTE_FIELDS)
    scales = {r["symbol"]: float(r["scale"]) for r in dolt(
        f"SELECT symbol,scale FROM ts_provider_factor_scale AS OF '{PUBLISHED}'")}
    result = {}
    for date, revision in (("2026-12-21", PUBLISHED), ("2026-12-22", CANDIDATE)):
        day = date.replace("-", "")
        raw = {r["symbol"]: r for r in dolt(
            f"SELECT symbol,adjclose,{field_sql} FROM ts_a_stock_eod_price AS OF '{revision}' "
            f"WHERE tradedate='{date}'") if r["symbol"] not in EXCLUDED}
        rows, proof = tushare("adj_factor", day, "ts_code,trade_date,adj_factor")
        factors = {row["ts_code"]: float(row["adj_factor"]) for row in rows}
        mismatches = []
        for symbol, row in sorted(raw.items()):
            factor = factors.get(symbol)
            stored = float(row["adjclose"]) / float(row["close"])
            scale = scales.get(symbol, 1.0)
            aligned = factor * scale if factor is not None else None
            if aligned is None:
                basis = "missing"
            elif abs(stored - aligned) <= abs(aligned) * .00001 + .000001:
                continue
            elif abs(stored - factor) <= abs(factor) * .00001 + .000001:
                basis = "provider_identity"
            else:
                basis = "unknown"
            mismatches.append({"symbol": symbol, "close": float(row["close"]),
                               "stored_adjclose": float(row["adjclose"]), "stored": stored,
                               "provider": factor, "scale": scale, "aligned": aligned, "basis": basis})
        result[date] = {"source_stock_rows": len(raw), "adjustment_input": proof,
                        "review_symbol_factor": factors["688798.SH"],
                        "adjustment_mismatches": mismatches}
        print(f"{date} compared {len(raw)} stocks. Exact reviewed factor {factors['688798.SH']}.",
              flush=True)
        if revision == CANDIDATE:
            prices, quote_proof = tushare("daily", day, "ts_code,trade_date,open,high,low,close,vol,amount")
            price_by_symbol = {row["ts_code"]: row for row in prices}
            differing = []
            for symbol in sorted(raw.keys() & price_by_symbol.keys()):
                fields = [field for field in QUOTE_FIELDS if not math.isclose(
                    float(raw[symbol][field]), float(price_by_symbol[symbol]["vol" if field == "volume" else field]),
                    rel_tol=1e-10, abs_tol=1e-6)]
                if fields:
                    differing.append({"symbol": symbol, "fields": fields})
            result[date]["quote_input"] = quote_proof
            result[date]["quote_coverage"] = {"missing": sorted(raw.keys() - price_by_symbol.keys()),
                                             "extra": sorted(price_by_symbol.keys() - raw.keys()),
                                             "different": differing}
        else:
            time.sleep(61)
    return result


if __name__ == "__main__":
    evidence = report()
    Path("factor-comparison.json").write_text(json.dumps(evidence, indent=2) + "\n")
    for day, proof in evidence.items():
        mismatches = proof["adjustment_mismatches"]
        proof["adjustment_mismatches"] = [
            row for row in mismatches if row["basis"] != "provider_identity" or row["symbol"] == "688798.SH"]
        proof["adjustment_mismatch_count"] = len(mismatches)
        print(day, json.dumps(proof, sort_keys=True))
