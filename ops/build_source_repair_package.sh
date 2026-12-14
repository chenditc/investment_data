#!/usr/bin/env bash
set -euo pipefail
source /investment_data/upload_release.sh
preflight publish
today="$(TZ=Asia/Shanghai date +%F)"
tag="${REPAIR_ARTIFACT_TAG:-$today}"
if [[ ! "$tag" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
    || [[ "$(date -u -d "$tag" +%F 2>/dev/null)" != "$tag" || "$tag" > "$today" ]]; then
    die "repair artifact date must be a valid non-future YYYY-MM-DD"
    exit 1
fi
commit="$(select_normal_dolt_commit)"
build_pair "$tag" "$commit" /output
printf 'Built and validated repair package for Dolt commit %s\n' "$commit"
