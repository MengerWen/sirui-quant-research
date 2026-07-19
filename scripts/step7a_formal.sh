#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "STEP7A=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

: "${SIRUI_REPO_ROOT:?SIRUI_REPO_ROOT is not set}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is not set}"
: "${STEP7A_PREFLIGHT_JSON:?STEP7A_PREFLIGHT_JSON is not set}"
: "${STEP7A_CANARY_RESULT:?STEP7A_CANARY_RESULT is not set}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh

REVISION="$(git rev-parse HEAD)"
test "$REVISION" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
jq -e '
  (.status == "PASS")
  and (.revision == $revision)
  and (.training_date_count == 728)
  and (.l2_queries == 0)
  and (.rqdata_access == false)
' --arg revision "$REVISION" "$STEP7A_PREFLIGHT_JSON" >/dev/null
jq -e '
  (.passed == true)
  and (.revision == $revision)
  and (.dates == ["2020-01-02","2020-01-03","2020-01-06","2020-01-07"])
  and (.resume == false)
  and (.extract_workers == 4)
  and (.compute_workers == 8)
  and (.parser_threads_per_stream == 8)
  and (.memory_max == "100G")
' --arg revision "$REVISION" "$STEP7A_CANARY_RESULT" >/dev/null

ROOT="$SIRUI_OUTPUT_ROOT/algobench"
ACCEPT="$ROOT/reports/acceptance"
mkdir -p "$ACCEPT/runs" "$ACCEPT/CHAIN.jsonl.d"
exec 9>"$ACCEPT/acceptance-chain.lock"
flock -n 9
RUN_DIR="$ACCEPT/runs/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)"
mkdir "$RUN_DIR"
GUARDS="$RUN_DIR/guards"
LOGS="$RUN_DIR/logs"
mkdir "$GUARDS" "$LOGS"
: > "$RUN_DIR/scheduler_manifests.list"

export SIRUI_GEN_ALLOWLIST='^(因子/algobench/configs/params_set01_frozen\.yaml$|因子/algobench/reports/PARAMS_SET01_CALIBRATION\.md$|因子/algobench/reports/calibration/|因子/algobench/research/新factors/)'
check_guard() {
  local pointer="$1" manifest
  test -s "$pointer"
  manifest="$(cat "$pointer")"
  test -s "$manifest"
  jq -e '
    (.exit_code == 0)
    and (.killed_by_guard == false)
    and (.termination_reason == null)
    and (.scope.events_source == "memory.events")
    and (.parent_slice.events_source == "memory.events.local")
    and (.scope.events_delta.oom_kill == 0)
    and (.scope.events_delta.oom == 0)
    and (.scope.events_delta.max == 0)
    and (.parent_slice.events_delta.oom_kill == 0)
  ' "$manifest" >/dev/null
}
check_scheduler() {
  local manifest="$1"
  test -s "$manifest"
  head -n 1 "$manifest" | jq -e '
    (.record_type == "run")
    and (.extract_workers == 4)
    and (.compute_workers == 8)
    and (.parser_threads_per_stream == 8)
    and (.materialized_day_limit == 1)
    and (.max_materialized_days_observed <= 1)
    and (.max_compute_tasks_in_flight_observed <= 8)
  ' >/dev/null
}
record_storage_advisory() {
  {
    printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    df -B1 "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
    du -sb \
      "$ROOT/panel_win0930_1030" \
      "$ROOT/pair_candidates" \
      "$ROOT/placebo_sufficient" 2>/dev/null || true
  } >> "$RUN_DIR/storage_advisory.log" 2>&1 || true
}
clean_gate() {
  git -c core.quotepath=false status --porcelain \
    | tee "$RUN_DIR/git_porcelain.txt"
  awk -v allow="$SIRUI_GEN_ALLOWLIST" '
    { path=substr($0,4); if (path !~ allow) bad=1 }
    END { exit bad }
  ' "$RUN_DIR/git_porcelain.txt"
}
snapshot_tree() {
  local output="$1"
  shift
  {
    for root in "$@"; do
      if test -d "$root"; then
        find "$root" -type f -print0
      fi
    done
  } | sort -z | xargs -0 -r sha256sum > "$output"
}

clean_gate
record_storage_advisory
snapshot_tree "$RUN_DIR/canonical_pre.sha256" \
  "$ROOT/panel_win0930_1030" \
  "$ROOT/pair_candidates" \
  "$ROOT/placebo_sufficient"
cp "$STEP7A_PREFLIGHT_JSON" "$RUN_DIR/preflight.json"
cp "$STEP7A_CANARY_RESULT" "$RUN_DIR/canary_result.json"

mapfile -t CHUNKS < <(python - <<'PY'
from datetime import date, timedelta

start, end = date(2020, 1, 2), date(2022, 12, 31)
current = start
while current <= end:
    following = date(
        current.year + (current.month == 12),
        current.month % 12 + 1,
        1,
    )
    print(
        current.isoformat(),
        min(following - timedelta(days=1), end).isoformat(),
    )
    current = following
PY
)

for chunk in "${CHUNKS[@]}"; do
  read -r CSTART CEND <<< "$chunk"
  record_storage_advisory
  du -sb "$ROOT/pair_candidates" 2>/dev/null \
    | tee -a "$LOGS/candidate_growth.log" || true
  MARKER="$RUN_DIR/scheduler_start_${CSTART}"
  touch "$MARKER"
  python scripts/run_guarded.py \
    --name "train_panel_${CSTART}" --memory-max 100G \
    --manifest-out "$GUARDS/train_panel_${CSTART}.manifest_path" \
    --log "$LOGS/train_panel_${CSTART}.log" \
    --watchdog-timeout 7200 \
    --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
    --watchdog-path "$ROOT/panel_win0930_1030/shards" -- \
    python -u scripts/run_formal_panel.py \
      --start "$CSTART" --end "$CEND" \
      --phase train --workers 4 --compute-workers 8 \
      --parser-threads 8 --stock-day-progress --resume
  check_guard "$GUARDS/train_panel_${CSTART}.manifest_path"
  SUMMARY="$(
    grep -E 'formal-panel dates=[0-9]+ processed=[0-9]+ skipped=[0-9]+ failed=0' \
      "$LOGS/train_panel_${CSTART}.log" | tail -n 1
  )"
  test -n "$SUMMARY"
  PROCESSED="$(
    printf '%s\n' "$SUMMARY" \
      | sed -E 's/.* processed=([0-9]+) .*/\1/'
  )"
  if test "$PROCESSED" -gt 0; then
    mapfile -d '' -t NEW_SCHEDULERS < <(
      find "$ROOT/panel_win0930_1030/scheduler" \
        -type f -name 'scheduler_*.jsonl' -newer "$MARKER" -print0
    )
    test "${#NEW_SCHEDULERS[@]}" -gt 0
    for scheduler_manifest in "${NEW_SCHEDULERS[@]}"; do
      check_scheduler "$scheduler_manifest"
      printf '%s\n' "$scheduler_manifest" \
        >> "$RUN_DIR/scheduler_manifests.list"
    done
  fi
done

while IFS= read -r -d '' pointer; do
  manifest="$(cat "$pointer")"
  sha256sum "$manifest"
done < <(find "$GUARDS" -name '*.manifest_path' -print0 | sort -z) \
  > "$RUN_DIR/guard_manifests.sha256"
sort -u "$RUN_DIR/scheduler_manifests.list" \
  -o "$RUN_DIR/scheduler_manifests.list"
while IFS= read -r manifest; do
  test -n "$manifest" || continue
  sha256sum "$manifest"
done < "$RUN_DIR/scheduler_manifests.list" \
  > "$RUN_DIR/scheduler_manifests.sha256"
sha256sum \
  "$RUN_DIR/canonical_pre.sha256" \
  "$RUN_DIR/guard_manifests.sha256" \
  "$RUN_DIR/scheduler_manifests.sha256" \
  "$RUN_DIR/preflight.json" \
  "$RUN_DIR/canary_result.json" \
  "$RUN_DIR/git_porcelain.txt" \
  "$RUN_DIR/storage_advisory.log" \
  "$LOGS/candidate_growth.log" \
  > "$RUN_DIR/step7a_artifacts.sha256"

jq -n \
  --arg revision "$REVISION" \
  --arg run_dir "$RUN_DIR" \
  --arg guard_manifests_sha256 "$(sha256sum "$RUN_DIR/guard_manifests.sha256" | cut -d' ' -f1)" \
  --arg scheduler_manifests_sha256 "$(sha256sum "$RUN_DIR/scheduler_manifests.sha256" | cut -d' ' -f1)" \
  --arg artifacts_sha256 "$(sha256sum "$RUN_DIR/step7a_artifacts.sha256" | cut -d' ' -f1)" \
  '{
    step:"7A",
    genesis:true,
    utc:(now|todate),
    revision:$revision,
    run_dir:$run_dir,
    guard_manifests_sha256:$guard_manifests_sha256,
    scheduler_manifests_sha256:$scheduler_manifests_sha256,
    artifacts_sha256:$artifacts_sha256
  }' > "$RUN_DIR/STEP7A_SUCCESS.json.tmp"
jq -e '.step == "7A" and .genesis == true' \
  "$RUN_DIR/STEP7A_SUCCESS.json.tmp" >/dev/null
mv "$RUN_DIR/STEP7A_SUCCESS.json.tmp" "$RUN_DIR/STEP7A_SUCCESS.json"
STEP7A_MARKER_SHA256="$(
  sha256sum "$RUN_DIR/STEP7A_SUCCESS.json" | cut -d' ' -f1
)"
if ! printf '%s\t%s\n' "$RUN_DIR/STEP7A_SUCCESS.json" \
  "$STEP7A_MARKER_SHA256" >> "$ACCEPT/CHAIN.jsonl.d/7A.tsv"; then
  mv "$RUN_DIR/STEP7A_SUCCESS.json" \
    "$RUN_DIR/STEP7A_SUCCESS.json.unpublished"
  exit 1
fi
test "$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f1)" \
  = "$RUN_DIR/STEP7A_SUCCESS.json"
test "$(tail -n 1 "$ACCEPT/CHAIN.jsonl.d/7A.tsv" | cut -f2)" \
  = "$STEP7A_MARKER_SHA256"

printf 'STEP7A=PASS revision=%s run_dir=%s\n' "$REVISION" "$RUN_DIR"
