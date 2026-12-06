#!/usr/bin/env python3
"""Render the exact guarded launcher for the failed intraday continuation."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import Sequence


BUSINESS_SHA = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
CONTINUATION_ID = re.compile(
    r"^open3m_evaluation_full_resume_"
    r"\d{8}T\d{6}Z_[0-9a-f]{8}_[0-9a-f]{8}$"
)


@dataclass(frozen=True)
class ResumeLauncherContract:
    business_revision: str
    execution_revision: str
    server_repo_path: str
    source_output_root: str
    source_scratch_root: str
    source_hot_root: str
    continuation_id: str
    continuation_root: str
    persistent_scratch_root: str
    hot_scratch_root: str
    study_config: str
    task17_readiness: str
    prior_continuation_root: str | None = None
    panel_continuation_root: str | None = None
    factor_continuation_root: str | None = None
    notebook_local_root: str | None = None
    resume_from_output_validation: bool = False

    def validate(self) -> None:
        if self.business_revision != BUSINESS_SHA:
            raise ValueError(
                "business_revision must equal the frozen business SHA"
            )
        if not SHA40.fullmatch(self.execution_revision):
            raise ValueError(
                "execution_revision must be a full lowercase Git SHA"
            )
        if (
            not CONTINUATION_ID.fullmatch(self.continuation_id)
            or not self.continuation_id.endswith(
                "_"
                + self.business_revision[:8]
                + "_"
                + self.execution_revision[:8]
            )
        ):
            raise ValueError("continuation_id has an invalid identity")
        path_values = (
            ("server_repo_path", self.server_repo_path),
            ("source_output_root", self.source_output_root),
            ("source_scratch_root", self.source_scratch_root),
            ("source_hot_root", self.source_hot_root),
            ("continuation_root", self.continuation_root),
            ("persistent_scratch_root", self.persistent_scratch_root),
            ("hot_scratch_root", self.hot_scratch_root),
            ("study_config", self.study_config),
            ("task17_readiness", self.task17_readiness),
        )
        for name, value in path_values:
            if (
                not PurePosixPath(value).is_absolute()
                or "\n" in value
                or "\r" in value
            ):
                raise ValueError(f"{name} must be an absolute POSIX path")
        if self.prior_continuation_root is not None and (
            not PurePosixPath(self.prior_continuation_root).is_absolute()
            or "\n" in self.prior_continuation_root
            or "\r" in self.prior_continuation_root
        ):
            raise ValueError(
                "prior_continuation_root must be an absolute POSIX path"
            )
        for name, value in (
            ("panel_continuation_root", self.panel_continuation_root),
            ("factor_continuation_root", self.factor_continuation_root),
            ("notebook_local_root", self.notebook_local_root),
        ):
            if value is not None and (
                not PurePosixPath(value).is_absolute()
                or "\n" in value
                or "\r" in value
            ):
                raise ValueError(f"{name} must be an absolute POSIX path")
        if self.notebook_local_root is None:
            raise ValueError("notebook_local_root is required")
        if (
            self.resume_from_output_validation
            and (
                self.prior_continuation_root is None
                or self.panel_continuation_root is None
                or self.factor_continuation_root is None
                or self.notebook_local_root is None
            )
        ):
            raise ValueError(
                "output-validation recovery requires explicit prior, panel, "
                "factor, and local Notebook roots"
            )
        distinct = {
            self.source_output_root,
            self.source_scratch_root,
            self.source_hot_root,
            self.continuation_root,
            self.persistent_scratch_root,
            self.hot_scratch_root,
            *(
                (self.notebook_local_root,)
                if self.notebook_local_root is not None
                else ()
            ),
        }
        expected_distinct = 7 if self.notebook_local_root is not None else 6
        if len(distinct) != expected_distinct:
            raise ValueError("source, continuation, and scratch roots must be distinct")
        if PurePosixPath(self.continuation_root).name != self.continuation_id:
            raise ValueError("continuation_root must end with continuation_id")
        if (
            PurePosixPath(self.persistent_scratch_root).name
            != self.continuation_id
        ):
            raise ValueError(
                "persistent_scratch_root must end with continuation_id"
            )
        if not PurePosixPath(self.hot_scratch_root).name.endswith(
            self.continuation_id
        ):
            raise ValueError("hot_scratch_root must end with continuation_id")


def _q(value: object) -> str:
    return shlex.quote(str(value))


BODY = r'''
FORMAL_LOG="$CONTINUATION_ROOT/logs/formal.log"
GUARD_POINTER="$CONTINUATION_ROOT/evidence/execution_guard/formal.manifest_path"
SOURCE_EVIDENCE="$CONTINUATION_ROOT/RESUME_SOURCE_EVIDENCE.json"
POST_PANEL_EVIDENCE="$CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json"
READINESS_JSON="$CONTINUATION_ROOT/INTRADAY_RESUME_READINESS.json"
READINESS_MD="$CONTINUATION_ROOT/INTRADAY_RESUME_READINESS.md"
DORIS_RECOVERY_EVIDENCE="$CONTINUATION_ROOT/DORIS_RECOVERY_EVIDENCE.json"
RESULT_JSON="$CONTINUATION_ROOT/INTRADAY_FEASIBILITY_RESUME_RESULT.json"
CANONICAL_PANEL_EVIDENCE="$CONTINUATION_ROOT/CANONICAL_PANEL_EVIDENCE.json"
PRE_NOTEBOOK_RESULT="$SOURCE_OUTPUT/algobench/FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
FORMAL_STUDY_RESULT="$SOURCE_OUTPUT/algobench/FORMAL_STUDY_RESULT.json"
NOTEBOOK_TARGET_ROOT="$CONTINUATION_ROOT/notebooks"
NOTEBOOK_LOCAL_STAGING_ROOT="$NOTEBOOK_LOCAL_ROOT/staging"
NOTEBOOK_LOCAL_CACHE_ROOT="$NOTEBOOK_LOCAL_ROOT/cache"
NOTEBOOK_RUNTIME_ROOT="$NOTEBOOK_LOCAL_ROOT/runtime"
NOTEBOOK_MANIFEST="$NOTEBOOK_TARGET_ROOT/NOTEBOOK_EXECUTION_MANIFEST.json"
NOTEBOOK_ARCHIVE="$NOTEBOOK_LOCAL_CACHE_ROOT/formal_notebooks.tar.gz"
NOTEBOOK_ARCHIVE_TARGET="$CONTINUATION_ROOT/formal_notebooks.tar.gz"
NOTEBOOK_ARCHIVE_SHA256_TARGET="$CONTINUATION_ROOT/FORMAL_NOTEBOOKS_SHA256SUMS"
BENCH_CONFIG="因子/algobench/configs/default.yaml"

cd "$SERVER_REPO_PATH"
source scripts/server-env.sh
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "$EXECUTION_REVISION"
test "$(git rev-parse origin/main)" = "$EXECUTION_REVISION"
git diff --exit-code "$BUSINESS_REVISION" "$EXECUTION_REVISION" -- \
  因子/algobench/src \
  因子/clusterlob/src \
  因子/factor_lab/src \
  因子/lowlat/src \
  lv2_snapshot_workspace/src \
  因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml \
  因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml \
  PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml \
  scripts/run_formal_panel.py \
  scripts/evaluate_formal_factors.py \
  scripts/validate_intraday_study_outputs.py \
  scripts/record_intraday_evaluation_stage.py

if pgrep -af \
  'run_formal_panel|run_guarded|intraday_feasibility_resume|evaluate_formal_factors|validate_intraday_study_outputs' |
  grep -v -E 'pgrep -af|grep -v'
then
  printf '%s\n' 'heavy task already running' >&2
  exit 1
fi

test -d "$SOURCE_OUTPUT"
test -d "$SOURCE_SCRATCH"
test -d "$SOURCE_HOT"
test -d "$SOURCE_SCRATCH/runtime-bundle"
test -f "$SOURCE_SCRATCH/runtime-bundle/RUNTIME_BUNDLE.json"
test -f "$SOURCE_OUTPUT/RUN_MANIFEST.json"
test -f "$SOURCE_OUTPUT/INTRADAY_FEASIBILITY_RESULT.json"
test -f "$SOURCE_OUTPUT/EVALUATION_STAGES.json"
test -f "$STUDY_CONFIG"
test -f "$TASK17_READINESS"
if [[ -n "$PRIOR_CONTINUATION_ROOT" ]]; then
  test -d "$PRIOR_CONTINUATION_ROOT"
  test -f "$PRIOR_CONTINUATION_ROOT/RESUME_SOURCE_EVIDENCE.json"
  test -f "$PRIOR_CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json"
  test -f "$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json"
  test -f "$PRIOR_CONTINUATION_ROOT/INTRADAY_FEASIBILITY_RESUME_RESULT.json"
  test -f "$PRIOR_CONTINUATION_ROOT/logs/formal.log"
fi
test ! -e "$CONTINUATION_ROOT"
test ! -e "$PERSISTENT_SCRATCH_ROOT"
test ! -e "$HOT_SCRATCH_ROOT"
test ! -e "$NOTEBOOK_LOCAL_ROOT"
test "$(stat -f -c %T /tmp)" = tmpfs
NOTEBOOK_LOCAL_PARENT="$(dirname "$NOTEBOOK_LOCAL_ROOT")"
test -d "$NOTEBOOK_LOCAL_PARENT"
NOTEBOOK_LOCAL_FSTYPE="$(stat -f -c %T "$NOTEBOOK_LOCAL_PARENT")"
case "$NOTEBOOK_LOCAL_FSTYPE" in
  fuse*|s3fs) printf '%s\n' 'Notebook local root is object-store FUSE' >&2; exit 1 ;;
esac
findmnt -T "$NOTEBOOK_LOCAL_PARENT" -o TARGET,FSTYPE,OPTIONS
df -hT "$NOTEBOOK_LOCAL_PARENT"
NOTEBOOK_LOCAL_AVAILABLE_BYTES="$(
  df --output=avail -B1 "$NOTEBOOK_LOCAL_PARENT" | tail -n 1 | tr -d ' '
)"
test "$NOTEBOOK_LOCAL_AVAILABLE_BYTES" -ge 10737418240

mkdir -p \
  "$(dirname "$CONTINUATION_ROOT")" \
  "$(dirname "$PERSISTENT_SCRATCH_ROOT")"
mkdir \
  "$CONTINUATION_ROOT" \
  "$PERSISTENT_SCRATCH_ROOT" \
  "$HOT_SCRATCH_ROOT" \
  "$NOTEBOOK_LOCAL_ROOT"
mkdir -p \
  "$CONTINUATION_ROOT/logs" \
  "$CONTINUATION_ROOT/guards" \
  "$CONTINUATION_ROOT/evidence/execution_guard" \
  "$NOTEBOOK_LOCAL_STAGING_ROOT" \
  "$NOTEBOOK_LOCAL_CACHE_ROOT" \
  "$NOTEBOOK_RUNTIME_ROOT/tmp" \
  "$NOTEBOOK_RUNTIME_ROOT/jupyter" \
  "$NOTEBOOK_RUNTIME_ROOT/ipython" \
  "$NOTEBOOK_RUNTIME_ROOT/xdg-cache" \
  "$NOTEBOOK_RUNTIME_ROOT/matplotlib"
OWNERSHIP="$CONTINUATION_ID:$EXECUTION_REVISION"
printf '%s\n' "$OWNERSHIP" \
  > "$CONTINUATION_ROOT/.resume-launcher-owned"
printf '%s\n' "$OWNERSHIP" \
  > "$PERSISTENT_SCRATCH_ROOT/.resume-launcher-owned"
printf '%s\n' "$OWNERSHIP" \
  > "$HOT_SCRATCH_ROOT/.resume-launcher-owned"
printf '%s\n' "$OWNERSHIP" \
  > "$NOTEBOOK_LOCAL_ROOT/.resume-launcher-owned"
for diagnostic_path in \
  "$CONTINUATION_ROOT" \
  "$PERSISTENT_SCRATCH_ROOT" \
  "$NOTEBOOK_LOCAL_ROOT"
do
  findmnt -T "$diagnostic_path" -o TARGET,FSTYPE,OPTIONS
  stat -f -c '%T %m' "$diagnostic_path"
  df -hT "$diagnostic_path"
done
cp --no-clobber -- "$0" "$CONTINUATION_ROOT/evidence/launcher.sh"
sha256sum "$CONTINUATION_ROOT/evidence/launcher.sh" \
  > "$CONTINUATION_ROOT/evidence/launcher.sha256"
if [[ -n "$PRIOR_CONTINUATION_ROOT" ]]; then
  mkdir "$CONTINUATION_ROOT/evidence/prior_continuation"
  cp --no-clobber -- \
    "$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json" \
    "$PRIOR_CONTINUATION_ROOT/INTRADAY_FEASIBILITY_RESUME_RESULT.json" \
    "$PRIOR_CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json" \
    "$PRIOR_CONTINUATION_ROOT/logs/formal.log" \
    "$CONTINUATION_ROOT/evidence/prior_continuation/"
fi

build_doris_recovery_evidence() {
  local raw_root="$CONTINUATION_ROOT/evidence/doris_recovery_raw"
  mkdir "$raw_root"
  local round endpoint result day table round_root
  for round in 1 2 3; do
    round_root="$raw_root/round-$round"
    mkdir "$round_root"
    for endpoint in 192.168.204.21 192.168.204.22; do
      curl --fail --silent --show-error --max-time 10 \
        "http://${endpoint}:8030/api/bootstrap" \
        > "$round_root/bootstrap-${endpoint}.json"
      jq -e '.code == 0 and .msg == "success"' \
        "$round_root/bootstrap-${endpoint}.json" >/dev/null
      result="$(
        mysql \
          "--login-path=${SIRUI_DB_LOGIN_PATH}" \
          "--database=${SIRUI_DB_NAME}" \
          --host="$endpoint" \
          --port=9030 \
          --protocol=TCP \
          --connect-timeout=10 \
          --batch --raw --skip-column-names \
          --execute 'SELECT 1;'
      )"
      test "$result" = 1
    done
    mysql \
      "--login-path=${SIRUI_DB_LOGIN_PATH}" \
      "--database=${SIRUI_DB_NAME}" \
      --connect-timeout=10 \
      --batch --raw \
      --execute 'SHOW FRONTENDS;' \
      > "$round_root/frontends.tsv"
    table_date_check_count=0
    for day in 2026-06-03 2026-06-15 2026-06-30; do
      for table in '`order`' trade cancel; do
        result="$(
          mysql \
            "--login-path=${SIRUI_DB_LOGIN_PATH}" \
            "--database=${SIRUI_DB_NAME}" \
            --connect-timeout=10 \
            --batch --raw --skip-column-names \
            --execute \
              "SELECT EXISTS(SELECT 1 FROM ${table} WHERE date='${day}' LIMIT 1);"
        )"
        test "$result" = 1
        table_date_check_count="$((table_date_check_count + 1))"
      done
    done
    test "$table_date_check_count" -eq 9
    python - \
      "$round" \
      "$round_root/frontends.tsv" \
      "$round_root/round.json" <<'PY'
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

round_number = int(sys.argv[1])
frontend_path = Path(sys.argv[2])
target = Path(sys.argv[3])
with frontend_path.open(encoding="utf-8", newline="") as stream:
    rows = list(csv.DictReader(stream, delimiter="\t"))
expected_hosts = {"192.168.204.21", "192.168.204.22"}
joined_alive = [
    row
    for row in rows
    if row.get("Join", "").lower() == "true"
    and row.get("Alive", "").lower() == "true"
]
masters = [
    row for row in joined_alive
    if row.get("IsMaster", "").lower() == "true"
]
if (
    {row.get("Host") for row in joined_alive} != expected_hosts
    or len(joined_alive) != 2
    or len(masters) != 1
    or any(int(row.get("ReplayedJournalId", "0")) <= 0 for row in joined_alive)
):
    raise SystemExit("Doris frontend membership contract failed")
payload = {
    "round": round_number,
    "observed_at": datetime.now(timezone.utc).isoformat(),
    "status": "passed",
    "bootstrap_endpoint_count": 2,
    "direct_sql_endpoint_count": 2,
    "alive_joined_frontend_count": len(joined_alive),
    "master_count": len(masters),
    "table_date_check_count": 9,
    "frontends": [
        {
            "host": row["Host"],
            "role": row["Role"],
            "is_master": row["IsMaster"].lower() == "true",
            "joined": row["Join"].lower() == "true",
            "alive": row["Alive"].lower() == "true",
            "replayed_journal_id": int(row["ReplayedJournalId"]),
            "version": row["Version"],
        }
        for row in joined_alive
    ],
}
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
temporary.write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
    if [[ "$round" -lt 3 ]]; then
      sleep 45
    fi
  done
  python - "$raw_root" "$DORIS_RECOVERY_EVIDENCE" <<'PY'
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

root = Path(sys.argv[1])
target = Path(sys.argv[2])
rounds = [
    json.loads(path.read_text(encoding="utf-8"))
    for path in sorted(root.glob("round-*/round.json"))
]
if len(rounds) != 3 or [row["round"] for row in rounds] != [1, 2, 3]:
    raise SystemExit("Doris recovery round inventory mismatch")
payload = {
    "schema_version": "doris_recovery_evidence_v1",
    "created_at": datetime.now(timezone.utc).isoformat(),
    "status": "passed",
    "probe_contract": "doris_4_bootstrap_code_plus_direct_fe_sql_v1",
    "rounds": rounds,
    "infrastructure_risk": (
        "two_electable_frontends_no_single_node_fault_tolerance"
    ),
    "failures": [],
}
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
temporary.write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
}

set +e
(
  set -Eeuo pipefail
  build_doris_recovery_evidence
  if [[ -n "$PRIOR_CONTINUATION_ROOT" ]]; then
    cp --no-clobber -- \
      "$PRIOR_CONTINUATION_ROOT/RESUME_SOURCE_EVIDENCE.json" \
      "$SOURCE_EVIDENCE"
    cp --no-clobber -- \
      "$PRIOR_CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json" \
      "$POST_PANEL_EVIDENCE"
  else
    python scripts/build_intraday_resume_source_evidence.py \
      --mode pre-resume \
      --source-output-root "$SOURCE_OUTPUT" \
      --source-scratch-root "$SOURCE_SCRATCH" \
      --source-hot-root "$SOURCE_HOT" \
      --business-revision "$BUSINESS_REVISION" \
      --bench-config "$BENCH_CONFIG" \
      --study-config "$STUDY_CONFIG" \
      --json-output "$SOURCE_EVIDENCE"
  fi
  python scripts/build_intraday_resume_readiness.py \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --source-evidence "$SOURCE_EVIDENCE" \
    --task17-readiness "$TASK17_READINESS" \
    --doris-recovery-evidence "$DORIS_RECOVERY_EVIDENCE" \
    --json-output "$READINESS_JSON" \
    --report-output "$READINESS_MD"
  jq -e '
    (.status == "passed") and
    (.ready == true) and
    (.reused_date_count == 41) and
    (.missing_date_count == 19) and
    (.semantic_diff_empty == true) and
    ((.failures // []) | length == 0)
  ' "$READINESS_JSON" >/dev/null
)
PREPARATION_EXIT_CODE="$?"
set -e
BUSINESS_EXIT_CODE="$PREPARATION_EXIT_CODE"

export SIRUI_GUARD_RUNTIME_ROOT="$HOT_SCRATCH_ROOT/guard-runtime"
export SIRUI_HOT_SCRATCH_WARNING_BYTES=4294967296
export SIRUI_HOT_SCRATCH_HARD_LIMIT_BYTES=8589934592
export SIRUI_TASK_GUARD_POINTER="$GUARD_POINTER"
export SIRUI_RESUME_FORMAL_LOG="$FORMAL_LOG"
RECOVERY_ARGS=()
if [[ -n "$PRIOR_CONTINUATION_ROOT" ]]; then
  RECOVERY_ARGS+=(
    --resume-from-factor-evaluation
    --prior-continuation-root "$PRIOR_CONTINUATION_ROOT"
  )
  if [[ "$RESUME_FROM_OUTPUT_VALIDATION" = 1 ]]; then
    RECOVERY_ARGS+=(--resume-from-output-validation)
  fi
fi

if [[ "$PREPARATION_EXIT_CODE" -eq 0 ]]; then
  set +e
  python -u scripts/run_guarded.py \
    --name evaluation_full_resume \
    --memory-max 100G \
    --lock-name heavy_task \
    --manifest-pointer --manifest-out "$GUARD_POINTER" \
    --log "$FORMAL_LOG" \
    --poll-interval 1 \
    --watchdog-timeout 7200 \
    --watchdog-check-interval 30 \
    --watchdog-path "$FORMAL_LOG" \
    --watchdog-path "$SOURCE_OUTPUT" \
    --watchdog-path "$PERSISTENT_SCRATCH_ROOT" \
    --watchdog-path "$HOT_SCRATCH_ROOT" \
    --watchdog-cpu-progress \
    --watchdog-cpu-min-delta-seconds 60 \
    -- \
      bash scripts/run_intraday_feasibility_resume_server_task.sh \
      --task evaluation_full_resume \
      --business-revision "$BUSINESS_REVISION" \
      --execution-revision "$EXECUTION_REVISION" \
      --source-output-root "$SOURCE_OUTPUT" \
      --source-scratch-root "$SOURCE_SCRATCH" \
      --source-hot-root "$SOURCE_HOT" \
      --continuation-id "$CONTINUATION_ID" \
      --continuation-root "$CONTINUATION_ROOT" \
      --persistent-scratch-root "$PERSISTENT_SCRATCH_ROOT" \
      --hot-scratch-root "$HOT_SCRATCH_ROOT" \
      --study-config "$STUDY_CONFIG" \
      --source-evidence "$SOURCE_EVIDENCE" \
      --resume-readiness "$READINESS_JSON" \
      --post-panel-evidence "$POST_PANEL_EVIDENCE" \
      "${RECOVERY_ARGS[@]}" \
      --resume
  BUSINESS_EXIT_CODE="$?"
  set -e
fi

if [[ "$BUSINESS_EXIT_CODE" -eq 0 ]]; then
  FORMAL_STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml"
  FORMAL_EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
  FORMAL_REGISTRY="PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
  CONTROL_SCRIPT_SHA256="$(
    sha256sum scripts/formal_study_control.py | awk '{print $1}'
  )"
  VALIDATION_COMPATIBILITY_PATCH_SHA256="$(
    jq -r \
      '.control_compatibility.source_patch.patch_sha256' \
      "$SOURCE_OUTPUT/INTRADAY_VALIDATION.json"
  )"
  [[ "$VALIDATION_COMPATIBILITY_PATCH_SHA256" =~ ^[0-9a-f]{64}$ ]]
  SHORT_EXECUTION_REVISION="${EXECUTION_REVISION:0:8}"
  NOTEBOOK_START_EPOCH="$(date +%s)"
  set +e
  (
    set -Eeuo pipefail
    cd "$SERVER_REPO_PATH"
    test "$(git rev-parse HEAD)" = "$EXECUTION_REVISION"
    test -z "$(git status --porcelain)"
    python scripts/build_intraday_resume_result.py \
      --source-output "$SOURCE_OUTPUT" \
      --continuation-root "$CONTINUATION_ROOT" \
      --business-revision "$BUSINESS_REVISION" \
      --execution-revision "$EXECUTION_REVISION" \
      --continuation-id "$CONTINUATION_ID" \
      --prior-continuation-root "$PRIOR_CONTINUATION_ROOT" \
      --panel-continuation-root "$PANEL_CONTINUATION_ROOT" \
      --canonical-panel-output "$CANONICAL_PANEL_EVIDENCE"

    python scripts/formal_study_control.py prepare \
      --study-config "$FORMAL_STUDY_CONFIG" \
      --output-root "$SOURCE_OUTPUT/algobench" \
      --business-revision "$BUSINESS_REVISION" \
      --execution-revision "$EXECUTION_REVISION" \
      --control-revision "$EXECUTION_REVISION" \
      --control-script-sha256 "$CONTROL_SCRIPT_SHA256" \
      --compatibility-patch-sha256 \
        "$VALIDATION_COMPATIBILITY_PATCH_SHA256" \
      --run-dir "$CONTINUATION_ROOT" \
      --start-epoch "$NOTEBOOK_START_EPOCH" \
      --json-output "$PRE_NOTEBOOK_RESULT"

    EVALUATION_MANIFEST_HASHES="$(
      python - "$SOURCE_OUTPUT/algobench" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
evaluation_id = "intraday_open3m_vwap0944_0945_v1"
path = root / "evaluations" / f"evaluation={evaluation_id}" / "manifest.json"
print(json.dumps({evaluation_id: hashlib.sha256(path.read_bytes()).hexdigest()}))
PY
    )"
    export SIRUI_FORMAL_OUTPUT_ROOT="$SOURCE_OUTPUT/algobench"
    export SIRUI_EXPECTED_REVISION="$BUSINESS_REVISION"
    export SIRUI_EVALUATION_MANIFEST_HASHES="$EVALUATION_MANIFEST_HASHES"
    export SIRUI_FORMAL_STUDY_RESULT_PATH="$PRE_NOTEBOOK_RESULT"
    export SIRUI_OUTPUT_ROOT="$SOURCE_OUTPUT"
    export SIRUI_SCRATCH_ROOT="$PERSISTENT_SCRATCH_ROOT"
    export SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT="$NOTEBOOK_LOCAL_CACHE_ROOT"
    export TMPDIR="$NOTEBOOK_RUNTIME_ROOT/tmp"
    export JUPYTER_RUNTIME_DIR="$NOTEBOOK_RUNTIME_ROOT/jupyter"
    export IPYTHONDIR="$NOTEBOOK_RUNTIME_ROOT/ipython"
    export XDG_CACHE_HOME="$NOTEBOOK_RUNTIME_ROOT/xdg-cache"
    export MPLCONFIGDIR="$NOTEBOOK_RUNTIME_ROOT/matplotlib"

    NOTEBOOK_GUARD_NAME="q2_intraday_notebooks_$SHORT_EXECUTION_REVISION"
    NOTEBOOK_GUARD_POINTER="$CONTINUATION_ROOT/guards/$NOTEBOOK_GUARD_NAME.manifest_path"
    python -u scripts/run_guarded.py \
      --name "$NOTEBOOK_GUARD_NAME" \
      --memory-max 100G \
      --lock-name heavy_task \
      --manifest-pointer --manifest-out "$NOTEBOOK_GUARD_POINTER" \
      --log "$CONTINUATION_ROOT/logs/$NOTEBOOK_GUARD_NAME.log" \
      --poll-interval 1 \
      --watchdog-timeout 7200 \
      --watchdog-check-interval 30 \
      --watchdog-path "$NOTEBOOK_LOCAL_STAGING_ROOT" \
      --watchdog-path "$NOTEBOOK_LOCAL_CACHE_ROOT" \
      --watchdog-path "$NOTEBOOK_TARGET_ROOT" \
      --watchdog-cpu-progress \
      --watchdog-cpu-min-delta-seconds 60 \
      -- \
        python -u scripts/build_formal_notebooks.py \
        --registry "$FORMAL_REGISTRY" \
        --evaluation-config "$FORMAL_EVALUATION_CONFIG" \
        --execute \
        --output-root "$NOTEBOOK_TARGET_ROOT" \
        --staging-root "$NOTEBOOK_LOCAL_STAGING_ROOT"

    test -s "$NOTEBOOK_MANIFEST"
    jq -e '
      (.status == "complete") and
      (.expected == 165) and
      (.generated == 165) and
      (.executed == 165) and
      (.failed == 0) and
      (.evaluation_ids == ["intraday_open3m_vwap0944_0945_v1"])
    ' "$NOTEBOOK_MANIFEST" >/dev/null

    python scripts/formal_study_control.py complete \
      --study-config "$FORMAL_STUDY_CONFIG" \
      --output-root "$SOURCE_OUTPUT/algobench" \
      --business-revision "$BUSINESS_REVISION" \
      --execution-revision "$EXECUTION_REVISION" \
      --control-revision "$EXECUTION_REVISION" \
      --control-script-sha256 "$CONTROL_SCRIPT_SHA256" \
      --compatibility-patch-sha256 \
        "$VALIDATION_COMPATIBILITY_PATCH_SHA256" \
      --run-dir "$CONTINUATION_ROOT" \
      --start-epoch "$NOTEBOOK_START_EPOCH" \
      --pre-notebook-result "$PRE_NOTEBOOK_RESULT" \
      --notebook-manifest "$NOTEBOOK_MANIFEST" \
      --canonical-panel-evidence "$CANONICAL_PANEL_EVIDENCE" \
      --factor-continuation-root "$FACTOR_CONTINUATION_ROOT" \
      --current-stage-ledger \
        "$CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json" \
      --current-guard-pointer "$GUARD_POINTER" \
      --notebook-guard-pointer "$NOTEBOOK_GUARD_POINTER" \
      --notebook-local-cache-root "$NOTEBOOK_LOCAL_CACHE_ROOT" \
      --notebook-archive "$NOTEBOOK_ARCHIVE" \
      --notebook-archive-target "$NOTEBOOK_ARCHIVE_TARGET" \
      --notebook-archive-sha256-target \
        "$NOTEBOOK_ARCHIVE_SHA256_TARGET" \
      --json-output "$FORMAL_STUDY_RESULT"
    jq -e '
      (.status == "complete") and
      (.validations.evaluation_bindings ==
        ["intraday_open3m_vwap0944_0945_v1"]) and
      (.validations.notebooks.executed == 165) and
      (.validations.notebooks.failed == 0)
    ' "$FORMAL_STUDY_RESULT" >/dev/null
  )
  NOTEBOOK_PUBLICATION_EXIT_CODE="$?"
  set -e
  if [[ "$NOTEBOOK_PUBLICATION_EXIT_CODE" -ne 0 ]]; then
    BUSINESS_EXIT_CODE="$NOTEBOOK_PUBLICATION_EXIT_CODE"
  fi
fi

if [[ "$BUSINESS_EXIT_CODE" -eq 0 ]]; then
  set +e
  find "$HOT_SCRATCH_ROOT" -mindepth 1 -depth -type d -empty -delete
  HOT_CLEANUP_EXIT_CODE="$?"
  set -e
  if [[ "$HOT_CLEANUP_EXIT_CODE" -ne 0 ]]; then
    BUSINESS_EXIT_CODE="$HOT_CLEANUP_EXIT_CODE"
  fi
fi

set +e
python scripts/build_intraday_resume_result.py \
  --source-evidence "$SOURCE_EVIDENCE" \
  --post-panel-evidence "$POST_PANEL_EVIDENCE" \
  --resume-readiness "$READINESS_JSON" \
  --stage-ledger \
    "$CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json" \
  --guard-pointer "$GUARD_POINTER" \
  --canonical-panel-evidence "$CANONICAL_PANEL_EVIDENCE" \
  --source-output "$SOURCE_OUTPUT" \
  --continuation-root "$CONTINUATION_ROOT" \
  --hot-root "$HOT_SCRATCH_ROOT" \
  --study-config "$STUDY_CONFIG" \
  --notebook-archive "$NOTEBOOK_ARCHIVE_TARGET" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --continuation-id "$CONTINUATION_ID" \
  --business-exit-code "$BUSINESS_EXIT_CODE" \
  --json-output "$RESULT_JSON"
FINALIZER_EXIT_CODE="$?"
set -e

if [[ "$BUSINESS_EXIT_CODE" -ne 0 ]]; then
  exit "$BUSINESS_EXIT_CODE"
fi
exit "$FINALIZER_EXIT_CODE"
'''.lstrip()


def render_launcher(contract: ResumeLauncherContract) -> str:
    contract.validate()
    values = {
        "BUSINESS_REVISION": contract.business_revision,
        "EXECUTION_REVISION": contract.execution_revision,
        "SERVER_REPO_PATH": contract.server_repo_path,
        "SOURCE_OUTPUT": contract.source_output_root,
        "SOURCE_SCRATCH": contract.source_scratch_root,
        "SOURCE_HOT": contract.source_hot_root,
        "CONTINUATION_ID": contract.continuation_id,
        "CONTINUATION_ROOT": contract.continuation_root,
        "PERSISTENT_SCRATCH_ROOT": contract.persistent_scratch_root,
        "HOT_SCRATCH_ROOT": contract.hot_scratch_root,
        "STUDY_CONFIG": contract.study_config,
        "TASK17_READINESS": contract.task17_readiness,
        "PRIOR_CONTINUATION_ROOT": contract.prior_continuation_root or "",
        "PANEL_CONTINUATION_ROOT": contract.panel_continuation_root or "",
        "FACTOR_CONTINUATION_ROOT": contract.factor_continuation_root or "",
        "NOTEBOOK_LOCAL_ROOT": contract.notebook_local_root or "",
        "RESUME_FROM_OUTPUT_VALIDATION": (
            1 if contract.resume_from_output_validation else 0
        ),
    }
    assignments = "\n".join(
        f"{name}={_q(value)}" for name, value in values.items()
    )
    script = (
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n\n"
        + assignments
        + "\n"
        + BODY
    )
    if any(
        marker in script
        for marker in (
            "<PLACEHOLDER>",
            "__BUSINESS_REVISION__",
            "__EXECUTION_REVISION__",
        )
    ):
        raise ValueError("rendered launcher contains an unresolved placeholder")
    return script


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--server-repo-path", required=True)
    parser.add_argument("--source-output-root", required=True)
    parser.add_argument("--source-scratch-root", required=True)
    parser.add_argument("--source-hot-root", required=True)
    parser.add_argument("--continuation-id", required=True)
    parser.add_argument("--continuation-root", required=True)
    parser.add_argument("--persistent-scratch-root", required=True)
    parser.add_argument("--hot-scratch-root", required=True)
    parser.add_argument("--study-config", required=True)
    parser.add_argument("--task17-readiness", required=True)
    parser.add_argument("--prior-continuation-root")
    parser.add_argument("--panel-continuation-root")
    parser.add_argument("--factor-continuation-root")
    parser.add_argument("--notebook-local-root", required=True)
    parser.add_argument(
        "--resume-from-output-validation",
        action="store_true",
    )
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    contract = ResumeLauncherContract(
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        server_repo_path=args.server_repo_path,
        source_output_root=args.source_output_root,
        source_scratch_root=args.source_scratch_root,
        source_hot_root=args.source_hot_root,
        continuation_id=args.continuation_id,
        continuation_root=args.continuation_root,
        persistent_scratch_root=args.persistent_scratch_root,
        hot_scratch_root=args.hot_scratch_root,
        study_config=args.study_config,
        task17_readiness=args.task17_readiness,
        prior_continuation_root=args.prior_continuation_root,
        panel_continuation_root=args.panel_continuation_root,
        factor_continuation_root=args.factor_continuation_root,
        notebook_local_root=args.notebook_local_root,
        resume_from_output_validation=args.resume_from_output_validation,
    )
    rendered = render_launcher(contract)
    target = args.output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
