import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40


class DueCollectionGateTest(unittest.TestCase):
    def mode(self, source="2026-12-01", target="2026-12-02", today="2026-12-02", hour="18", verification="verified"):
        env = dict(os.environ, FIXTURE_SOURCE=source, FIXTURE_TARGET=target,
                   FIXTURE_TODAY=today, FIXTURE_HOUR=hour, FIXTURE_VERIFICATION=verification)
        return subprocess.run(["bash", "-c", r'''
            source "$1"
            date() {
                case "$*" in
                    +%F) printf '%s\n' "$FIXTURE_TODAY" ;;
                    +%H) printf '%s\n' "$FIXTURE_HOUR" ;;
                    *) command date "$@" ;;
                esac
            }
            github_get_release_by_tag_optional() { return 4; }
            query_freshness() { printf '%s\t%s\n' "$FIXTURE_SOURCE" "$FIXTURE_TARGET"; }
            query_source_verification() {
                [[ "$FIXTURE_VERIFICATION" != unavailable ]] || return 1
                printf '%s\n' "$FIXTURE_VERIFICATION"
            }
            publication_mode
        ''', "bash", str(ROOT / "release_gate.sh")], env=env, capture_output=True, text=True)

    def test_post_close_stale_data_requests_collection(self):
        for hour in ("17", "18", "23"):
            with self.subTest(hour=hour):
                result = self.mode(hour=hour)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "collect\n")

    def test_before_close_still_skips(self):
        for hour in ("00", "09", "16"):
            with self.subTest(hour=hour):
                result = self.mode(hour=hour)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "skip\n")

    def test_nontrading_day_does_not_request_collection(self):
        result = self.mode(source="2026-11-26", target="2026-11-27", today="2026-11-28")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "skip\n")

    def test_fresh_source_keeps_normal_publication(self):
        result = self.mode(source="2026-12-02")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "publish\n")

    def test_fresh_but_uncertified_source_requests_collection(self):
        result = self.mode(source="2026-12-02", verification="unverified")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "collect\n")

    def test_no_collection_for_uncertified_source_before_close(self):
        result = self.mode(source="2026-12-02", hour="16", verification="unverified")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "publish\n")

    def test_online_verification_failure_keeps_local_publication_guard(self):
        result = self.mode(source="2026-12-02", verification="unavailable")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "publish\n")
        self.assertIn("mandatory local verification", result.stderr)

    def test_invalid_verification_result_is_rejected(self):
        result = self.mode(source="2026-12-02", verification="unexpected")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_future_source_is_rejected(self):
        result = self.mode(source="2026-12-03")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_bad_clock_cannot_request_writes(self):
        for hour in ("24", "invalid", "18\n19"):
            with self.subTest(hour=hour):
                result = self.mode(hour=hour)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")


class CollectionRequestTest(unittest.TestCase):
    def run_request(self, runs=(), overrides=None, head=REVISION, fail="", extra=()):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "runs.json").write_text(json.dumps(runs if isinstance(runs, dict)
                                                     else {"workflow_runs": list(runs)}))
            log = root / "calls.jsonl"
            gh = root / "gh"
            gh.write_text('''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['CALLS'],'a') as f:f.write(json.dumps(args)+'\\n')
if args[:2]==['workflow','run']:
    if os.environ['FAIL']=='dispatch':raise SystemExit(1)
elif args and args[0]=='api':
    if os.environ['FAIL']=='api':raise SystemExit(1)
    if any('/commits/main' in x for x in args):print(os.environ['HEAD'])
    else:print(Path(os.environ['INVENTORY']).read_text())
else:raise SystemExit(2)
''')
            gh.chmod(0o755)
            env = dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"],
                       GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="schedule",
                       GITHUB_REPOSITORY="chenditc/investment_data", GITHUB_REF="refs/heads/main",
                       GITHUB_SHA=REVISION, GITHUB_TOKEN="test-token", OPERATION="publish",
                       CALLS=str(log), INVENTORY=str(root / "runs.json"), HEAD=head, FAIL=fail)
            env.update(overrides or {})
            result = subprocess.run(["bash", str(ROOT / "ops/request_collection.sh"), *extra],
                                    cwd=root, env=env, capture_output=True, text=True)
            calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
            return result, calls

    def test_dispatches_only_normal_main_collection(self):
        result, calls = self.run_request()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], ["workflow", "run", "data_update.yml", "--repo",
                                    "chenditc/investment_data", "--ref", "main", "-f", "operation=update"])
        self.assertNotIn("test-token", json.dumps(calls))

    def test_active_or_queued_main_collector_is_not_duplicated(self):
        for status in ("queued", "pending", "waiting", "requested", "in_progress"):
            with self.subTest(status=status):
                result, calls = self.run_request([{"head_branch": "main", "status": status}])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(x[:2] == ["workflow", "run"] for x in calls))

    def test_completed_or_other_branch_runs_do_not_block_recovery(self):
        result, calls = self.run_request([{"head_branch": "main", "status": "completed"},
                                          {"head_branch": "feature", "status": "in_progress"}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1][:2], ["workflow", "run"])

    def test_invalid_authority_stops_before_network(self):
        for override in ({"GITHUB_REF": "refs/heads/feature"}, {"GITHUB_EVENT_NAME": "pull_request"},
                         {"GITHUB_REPOSITORY": "other/repo"}, {"GITHUB_ACTIONS": "false"},
                         {"OPERATION": "repair-2026-11-08"}, {"GITHUB_SHA": "invalid"},
                         {"GITHUB_TOKEN": ""}):
            with self.subTest(override=override):
                result, calls = self.run_request(overrides=override)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])

    def test_stale_revision_and_api_failure_never_dispatch(self):
        for options in ({"head": "b" * 40}, {"fail": "api"}):
            with self.subTest(options=options):
                result, calls = self.run_request(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(x[:2] == ["workflow", "run"] for x in calls))

    def test_incomplete_inventory_never_dispatches(self):
        for runs in ({}, {"workflow_runs": None}, {"workflow_runs": [{}]}):
            with self.subTest(runs=runs):
                result, calls = self.run_request(runs=runs)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(x[:2] == ["workflow", "run"] for x in calls))

    def test_failed_dispatch_is_reported(self):
        result, _ = self.run_request(fail="dispatch")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Requested normal main collection", result.stdout)

    def test_arbitrary_arguments_are_rejected(self):
        result, calls = self.run_request(extra=("2026-12-01",))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_workflow_excludes_collection_mode_from_docker_steps(self):
        import yaml
        workflow = yaml.safe_load((ROOT / ".github/workflows/upload_release.yml").read_text())
        steps = {step["name"]: step for step in workflow["jobs"]["publish"]["steps"]}
        request = steps["Request normal collection when due data is stale"]
        self.assertEqual(request["if"], "${{ steps.publication-gate.outputs.mode == 'collect' }}")
        self.assertEqual(request["env"]["GH_TOKEN"], "${{ secrets.GH_TOKEN }}")
        for name in ("Resolve and verify immutable publication image", "Build, validate, and publish release assets"):
            self.assertIn("mode != 'collect'", steps[name]["if"])


if __name__ == "__main__":
    unittest.main()
