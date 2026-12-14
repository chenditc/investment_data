import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TABLES = [
    "ts_a_stock_eod_price", "final_a_stock_eod_price", "ts_link_table",
    "ts_index_weight", "ts_provider_factor_scale",
    "ts_provider_factor_scale_manifest", "ts_provider_reconciliation",
]


def response():
    hashes = {table: str(i) * 32 for i, table in enumerate(TABLES)}
    values = ["2026-12-03", json.dumps(hashes), "a" * 40, *hashes.values(), "absent"]
    return {"data": {"sqlSelect": {
        "queryExecutionStatus": "Success",
        "columns": [{"name": name} for name in ["d", "j", "r", *[f"t{i}" for i in range(8)]]],
        "rows": [{"columnValues": [{"displayValue": value} for value in values]}],
    }}}


class SourceReadinessTest(unittest.TestCase):
    def query(self, value, status=0, target="2026-12-03"):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "response").write_text(json.dumps(value))
            curl = root / "curl"
            curl.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" >"$ARGS"\n'
                            'cat "$RESPONSE"\nexit "$STATUS"\n')
            curl.chmod(0o755)
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       RESPONSE=str(root / "response"), ARGS=str(root / "args"),
                       STATUS=str(status), GITHUB_TOKEN="secret-must-stay-off-dolthub")
            result = subprocess.run(
                ["bash", "-c", 'source "$1"; query_source_verification "$2"',
                 "bash", str(ROOT / "release_gate.sh"), target],
                env=env, capture_output=True, text=True,
            )
            arguments = (root / "args").read_text().splitlines() if (root / "args").exists() else []
            return result, arguments

    def test_matching_certificate_uses_bounded_public_read_only_query(self):
        result, args = self.query(response())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "verified\n")
        self.assertEqual(args[-1], "https://www.dolthub.com/graphql")
        self.assertNotIn("secret-must-stay-off-dolthub", " ".join(args))
        self.assertNotIn("Authorization", " ".join(args))
        for option, value in [("--connect-timeout", "10"), ("--max-time", "30"),
                              ("--retry", "1"), ("--retry-max-time", "65")]:
            self.assertEqual(args[args.index(option) + 1], value)
        payload = json.loads(args[args.index("--data-binary") + 1])
        self.assertIn('refName: "master"', payload["query"])
        self.assertIn("rowLimit: 1", payload["query"])
        sql = payload["variables"]["sql"]
        self.assertTrue(sql.startswith("SELECT "))
        self.assertNotIn(";", sql)
        for table in TABLES:
            self.assertIn(f"DOLT_HASHOF_TABLE('{table}')", sql)

    def test_fresh_date_with_yesterdays_certificate_needs_collection(self):
        fixture = response()
        fixture["data"]["sqlSelect"]["rows"][0]["columnValues"][0]["displayValue"] = "2026-12-02"
        result, _ = self.query(fixture)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "unverified\n")

    def test_official_constituents_must_match_the_certificate_when_present(self):
        fixture = response()
        values = fixture["data"]["sqlSelect"]["rows"][0]["columnValues"]
        values[-1]["displayValue"] = "a" * 32
        result, _ = self.query(fixture)
        self.assertEqual(result.stdout, "unverified\n")
        protected = json.loads(values[1]["displayValue"])
        protected["ts_index_constituent"] = "a" * 32
        values[1]["displayValue"] = json.dumps(protected)
        result, _ = self.query(fixture)
        self.assertEqual(result.stdout, "verified\n")

    def test_each_protected_table_mismatch_needs_collection(self):
        for index, table in enumerate(TABLES):
            with self.subTest(table=table):
                fixture = response()
                fixture["data"]["sqlSelect"]["rows"][0]["columnValues"][index + 3]["displayValue"] = "v" * 32
                result, _ = self.query(fixture)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "unverified\n")

    def test_malformed_certificate_needs_collection(self):
        for index, value in [(0, "2026-02-30"), (1, "not json"), (1, "null"),
                             (1, "{}"), (2, "missing-revision")]:
            with self.subTest(index=index, value=value):
                fixture = response()
                fixture["data"]["sqlSelect"]["rows"][0]["columnValues"][index]["displayValue"] = value
                result, _ = self.query(fixture)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "unverified\n")

    def test_ambiguous_or_failed_online_result_is_unknown(self):
        fixtures = [{}, {"errors": [{"message": "unavailable"}]}]
        for change in ("partial", "sql_error", "duplicate_columns", "swapped_columns",
                       "no_rows", "extra_rows", "missing_value", "null", "invalid_hash"):
            fixture = response()
            sql = fixture["data"]["sqlSelect"]
            if change == "partial":
                fixture["errors"] = [{"message": "partial failure"}]
            elif change == "sql_error":
                sql["queryExecutionStatus"] = "Error"
            elif change == "duplicate_columns":
                sql["columns"][1] = copy.deepcopy(sql["columns"][0])
            elif change == "swapped_columns":
                sql["columns"].reverse()
            elif change == "no_rows":
                sql["rows"] = []
            elif change == "extra_rows":
                sql["rows"] *= 2
            elif change == "missing_value":
                sql["rows"][0]["columnValues"].pop()
            elif change == "null":
                sql["rows"][0]["columnValues"][0]["displayValue"] = None
            else:
                sql["rows"][0]["columnValues"][3]["displayValue"] = "bad-hash"
            fixtures.append(fixture)
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                result, _ = self.query(fixture)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_http_failure_is_unknown(self):
        result, _ = self.query(response(), status=22)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_invalid_target_stops_before_network(self):
        result, args = self.query(response(), target="2026-02-30")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(args, [])


if __name__ == "__main__":
    unittest.main()
