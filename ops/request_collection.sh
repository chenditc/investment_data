#!/usr/bin/env bash
set -euo pipefail

# Request the existing collector; this process never edits Dolt or a release.
source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)/release_gate.sh"
preflight
require_command gh
(($# == 0)) || { die "collection request accepts no arguments"; exit 2; }
[[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] \
    || { die "invalid workflow revision"; exit 1; }

current_head="$(gh api "repos/${REPOSITORY}/commits/main" --jq .sha)"
[[ "$current_head" == "$GITHUB_SHA" ]] \
    || { die "collection request requires the current main revision"; exit 1; }

runs="$(gh api --method GET \
    "repos/${REPOSITORY}/actions/workflows/data_update.yml/runs" \
    -f branch=main -f per_page=100)"
active="$(jq -er '
    .workflow_runs
    | if type == "array" then . else error("invalid workflow inventory") end
    | if all(.[]; type == "object" and (.head_branch | type) == "string"
             and (.status | type) == "string")
      then . else error("incomplete workflow inventory") end
    | [.[] | select(.head_branch == "main" and .status != "completed")]
    | length
' <<<"$runs")"
if ((active > 0)); then
    printf 'A main collector is already active or queued; no duplicate requested.\n'
    exit 0
fi

# The shared concurrency group lets this request start after the publisher exits.
# Only a successful, changed collector triggers the usual certified publication.
gh workflow run data_update.yml --repo "$REPOSITORY" --ref main -f operation=update
printf 'Requested normal main collection; publication still requires its existing validation.\n'
