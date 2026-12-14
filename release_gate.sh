#!/usr/bin/env bash
set -euo pipefail

REPOSITORY="chenditc/investment_data"
API_ROOT="https://api.github.com/repos/${REPOSITORY}"
DOLTHUB_GRAPHQL_URL="https://www.dolthub.com/graphql"
ARCHIVE_NAME="qlib_bin.tar.gz"
MANIFEST_NAME="qlib_bin.manifest.json"

die() {
    printf 'Error: %s\n' "$*" >&2
    return 1
}

usage() {
    printf 'usage: %s\n' "${0##*/}" >&2
}

canonical_date() {
    local value=$1
    [[ "$value" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
        && [[ "$(date -u -d "$value" +%F 2>/dev/null)" == "$value" ]]
}

require_command() {
    command -v "$1" >/dev/null 2>&1 \
        || { die "required command is unavailable: $1"; return 1; }
}

preflight() {
    [[ "${GITHUB_ACTIONS:-}" == "true" ]] \
        || { die "release gate requires GitHub Actions authority"; return 1; }
    [[ "${GITHUB_EVENT_NAME:-}" == "schedule" \
        || "${GITHUB_EVENT_NAME:-}" == "workflow_dispatch" ]] \
        || { die "release gate requires schedule or workflow_dispatch"; return 1; }
    [[ "${GITHUB_REPOSITORY:-}" == "$REPOSITORY" ]] \
        || { die "unexpected GitHub repository"; return 1; }
    [[ "${GITHUB_REF:-}" == "refs/heads/main" ]] \
        || { die "release gate requires main branch authority"; return 1; }
    [[ "${OPERATION:-}" == "publish" ]] \
        || { die "release gate only supports publish"; return 1; }
    [[ -n "${GITHUB_TOKEN:-}" ]] \
        || { die "GITHUB_TOKEN is required"; return 1; }
    for command in cat curl jq date mktemp rm; do
        require_command "$command" || return 1
    done
}

github_get_release_by_tag_optional() {
    local tag=$1 response_file status curl_status=0
    response_file="$(mktemp /tmp/investment-data-release-gate.XXXXXXXX)" \
        || return 1
    status="$(curl -sS -o "$response_file" -w '%{http_code}' \
        --connect-timeout 10 --max-time 30 \
        --retry 1 --retry-delay 2 --retry-max-time 65 \
        -H "Authorization: Bearer ${GITHUB_TOKEN}" \
        -H "X-GitHub-Api-Version: 2022-11-28" \
        -H "Accept: application/vnd.github+json" \
        "${API_ROOT}/releases/tags/${tag}")" || curl_status=$?
    if ((curl_status != 0)); then
        rm -f -- "$response_file"
        die "GitHub release lookup failed"
        return 1
    fi
    case "$status" in
        200)
            cat "$response_file"
            rm -f -- "$response_file"
            ;;
        404)
            rm -f -- "$response_file"
            return 4
            ;;
        *)
            rm -f -- "$response_file"
            die "GitHub release lookup failed with HTTP $status"
            return 1
            ;;
    esac
}

release_identity_is_valid() {
    local release=$1 tag=$2
    jq -e --arg tag "$tag" '
        (.id | type) == "number"
        and .id > 0
        and .tag_name == $tag
        and .draft == false
        and .prerelease == false
        and (.assets | type) == "array"
    ' >/dev/null 2>&1 <<<"$release"
}

release_is_complete() {
    local release=$1
    jq -e --arg archive "$ARCHIVE_NAME" --arg manifest "$MANIFEST_NAME" '
        (.assets | length) == 2
        and ([.assets[].name] | sort) == ([$archive, $manifest] | sort)
        and all(.assets[];
            .state == "uploaded"
            and (.size | type) == "number"
            and .size > 0
            and (.digest | type) == "string"
            and (.digest | test("^sha256:[0-9a-f]{64}$"))
        )
    ' >/dev/null 2>&1 <<<"$release"
}

query_freshness() {
    local tag=$1 sql payload response values source_max_date target_trade_date
    canonical_date "$tag" \
        || { die "freshness query date is invalid"; return 1; }
    sql="SELECT (SELECT MAX(tradedate) FROM final_a_stock_eod_price) AS source_max_date, (SELECT MAX(date) FROM ts_trade_day_calendar WHERE exchange = 'SSE' AND is_open = 1 AND date <= '${tag}') AS target_trade_date"
    payload="$(jq -cn --arg sql "$sql" '{
        query: "query ReleaseFreshness($sql: String!) { sqlSelect(ownerName: \"chenditc\", repoName: \"investment_data\", refName: \"master\", queryString: $sql, rowLimit: 1) { queryExecutionStatus columns { name } rows { columnValues { displayValue } } } }",
        variables: {sql: $sql}
    }')" || return 1
    response="$(curl -fsSL --connect-timeout 10 --max-time 30 \
        --retry 1 --retry-delay 2 --retry-max-time 65 \
        -H 'Content-Type: application/json' --data-binary "$payload" \
        "$DOLTHUB_GRAPHQL_URL")" \
        || { die "DoltHub freshness query failed"; return 1; }
    values="$(jq -er '
        select((.errors // []) == [])
        | .data.sqlSelect
        | select(.queryExecutionStatus == "Success")
        | select([.columns[].name] == ["source_max_date", "target_trade_date"])
        | .rows
        | if length == 1 then .[0] else error("unexpected row count") end
        | .columnValues
        | select(length == 2 and all(.[]; (.displayValue | type) == "string"))
        | map(.displayValue)
        | @tsv
    ' <<<"$response")" \
        || { die "DoltHub freshness response is invalid"; return 1; }
    IFS=$'\t' read -r source_max_date target_trade_date <<<"$values"
    canonical_date "$source_max_date" \
        || { die "source max date is invalid"; return 1; }
    canonical_date "$target_trade_date" \
        || { die "target trade date is invalid"; return 1; }
    printf '%s\t%s\n' "$source_max_date" "$target_trade_date"
}

query_source_verification() {
    local target=$1 sql payload response values
    canonical_date "$target" || return 1
    # Short, unique aliases avoid ambiguous labels returned by the web SQL API.
    # This is a read-only hint; immutable local verification remains mandatory.
    sql="SELECT (SELECT trade_date FROM ts_collection_verification WHERE id=1) d, (SELECT table_hashes FROM ts_collection_verification WHERE id=1) j, (SELECT git_revision FROM ts_collection_verification WHERE id=1) r, DOLT_HASHOF_TABLE('ts_a_stock_eod_price') t0, DOLT_HASHOF_TABLE('final_a_stock_eod_price') t1, DOLT_HASHOF_TABLE('ts_link_table') t2, DOLT_HASHOF_TABLE('ts_index_weight') t3, DOLT_HASHOF_TABLE('ts_provider_factor_scale') t4, DOLT_HASHOF_TABLE('ts_provider_factor_scale_manifest') t5, DOLT_HASHOF_TABLE('ts_provider_reconciliation') t6"
    sql+=", CASE WHEN EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='ts_index_constituent') THEN DOLT_HASHOF_TABLE('ts_index_constituent') ELSE 'absent' END AS t7"
    payload="$(jq -cn --arg sql "$sql" '{query: "query SourceVerification($sql: String!) { sqlSelect(ownerName: \"chenditc\", repoName: \"investment_data\", refName: \"master\", queryString: $sql, rowLimit: 1) { queryExecutionStatus columns { name } rows { columnValues { displayValue } } } }", variables: {sql: $sql}}')" || return 1
    response="$(curl -fsSL --connect-timeout 10 --max-time 30 \
        --retry 1 --retry-delay 2 --retry-max-time 65 \
        -H 'Content-Type: application/json' --data-binary "$payload" \
        "$DOLTHUB_GRAPHQL_URL")" || return 1
    values="$(jq -ce '
        select((.errors // []) == []) | .data.sqlSelect
        | select(.queryExecutionStatus == "Success")
        | select([.columns[].name] == ["d","j","r","t0","t1","t2","t3","t4","t5","t6","t7"])
        | .rows | select(length == 1) | .[0].columnValues
        | select(length == 11 and all(.[]; (.displayValue | type) == "string"))
        | map(.displayValue)
        | select((.[3:10] | all(.[]; test("^[0-9a-v]{32}$")))
              and (.[10] == "absent" or (.[10] | test("^[0-9a-v]{32}$"))))
    ' <<<"$response")" || return 1
    jq -r --arg target "$target" '
        ({ts_a_stock_eod_price:.[3], final_a_stock_eod_price:.[4],
         ts_link_table:.[5], ts_index_weight:.[6], ts_provider_factor_scale:.[7],
         ts_provider_factor_scale_manifest:.[8], ts_provider_reconciliation:.[9]}
          + (if .[10] == "absent" then {} else {ts_index_constituent:.[10]} end)) as $actual
        | if .[0] == $target and (.[2] | test("^[0-9a-f]{40}$"))
             and ((.[1] | try fromjson catch null) == $actual)
          then "verified" else "unverified" end
    ' <<<"$values"
}

publication_mode() {
    local tag release status freshness source_max_date target_trade_date hour collection_due verification
    tag="$(TZ=Asia/Shanghai date +%F)" || return 1
    canonical_date "$tag" || { die "release tag is invalid"; return 1; }

    status=0
    release="$(github_get_release_by_tag_optional "$tag")" || status=$?
    if ((status == 0)); then
        release_identity_is_valid "$release" "$tag" \
            || { die "release identity, draft, prerelease, or asset shape is invalid"; return 1; }
        if release_is_complete "$release"; then
            printf 'Existing release %s has two uploaded canonical assets; validating bytes.\n' \
                "$tag" >&2
            printf 'validate-existing\n'
            return 0
        fi
        printf 'Release %s is incomplete; checking whether publication can resume.\n' \
            "$tag" >&2
    elif ((status != 4)); then
        return 1
    fi

    if ! freshness="$(query_freshness "$tag")"; then
        # This is an optimization, not publication authority. publish_current
        # builds and validates a fresh, immutable local snapshot before it can
        # create a release or upload any asset.
        printf '::warning::Online freshness check unavailable; deferring to mandatory local snapshot and archive validation.\n' >&2
        printf 'publish\n'
        return 0
    fi
    IFS=$'\t' read -r source_max_date target_trade_date <<<"$freshness"
    collection_due=false
    if [[ "$target_trade_date" == "$tag" ]]; then
        hour="$(TZ=Asia/Shanghai date +%H)" || return 1
        [[ "$hour" =~ ^(0[0-9]|1[0-9]|2[0-3])$ ]] \
            || { die "current hour is invalid"; return 1; }
        if ((10#$hour >= 17)); then collection_due=true; fi
    fi
    if [[ "$source_max_date" == "$target_trade_date" ]]; then
        if [[ "$collection_due" == true ]]; then
            if verification="$(query_source_verification "$target_trade_date")"; then
                case "$verification" in
                    unverified)
                        printf 'Source date is fresh but collector verification is stale; requesting normal collection.\n' >&2
                        printf 'collect\n'
                        return 0
                        ;;
                    verified) ;;
                    *) die "unexpected source verification result"; return 1 ;;
                esac
            else
                printf '::notice::Online source verification unavailable; keeping mandatory local verification.\n' >&2
            fi
        fi
        printf 'DoltHub is fresh at %s; publication may proceed.\n' \
            "$target_trade_date" >&2
        printf 'publish\n'
    elif [[ "$source_max_date" < "$target_trade_date" ]]; then
        if [[ "$collection_due" == true ]]; then
            printf 'DoltHub is stale after close; requesting normal collection for %s.\n' \
                "$target_trade_date" >&2
            printf 'collect\n'
            return 0
        fi
        printf 'DoltHub source date %s has not reached target trade date %s; skipping this opportunity.\n' \
            "$source_max_date" "$target_trade_date" >&2
        printf 'skip\n'
    else
        die "source max date $source_max_date is later than target trade date $target_trade_date"
        return 1
    fi
}

main() {
    if (($# != 0)); then
        usage
        return 2
    fi
    preflight || return 1
    publication_mode
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
