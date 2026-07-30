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
        distinct = {
            self.source_output_root,
            self.source_scratch_root,
            self.source_hot_root,
            self.continuation_root,
            self.persistent_scratch_root,
            self.hot_scratch_root,
        }
        if len(distinct) != 6:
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
GUARD_POINTER="$CONTINUATION_ROOT/guards/formal.manifest_path"
SOURCE_EVIDENCE="$CONTINUATION_ROOT/RESUME_SOURCE_EVIDENCE.json"
POST_PANEL_EVIDENCE="$CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json"
READINESS_JSON="$CONTINUATION_ROOT/INTRADAY_RESUME_READINESS.json"
READINESS_MD="$CONTINUATION_ROOT/INTRADAY_RESUME_READINESS.md"
DORIS_RECOVERY_EVIDENCE="$CONTINUATION_ROOT/DORIS_RECOVERY_EVIDENCE.json"
RESULT_JSON="$CONTINUATION_ROOT/INTRADAY_FEASIBILITY_RESUME_RESULT.json"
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
test ! -e "$CONTINUATION_ROOT"
test ! -e "$PERSISTENT_SCRATCH_ROOT"
test ! -e "$HOT_SCRATCH_ROOT"
test "$(stat -f -c %T /tmp)" = tmpfs

mkdir -p \
  "$(dirname "$CONTINUATION_ROOT")" \
  "$(dirname "$PERSISTENT_SCRATCH_ROOT")"
mkdir \
  "$CONTINUATION_ROOT" \
  "$PERSISTENT_SCRATCH_ROOT" \
  "$HOT_SCRATCH_ROOT"
mkdir -p \
  "$CONTINUATION_ROOT/logs" \
  "$CONTINUATION_ROOT/guards" \
  "$CONTINUATION_ROOT/evidence"
OWNERSHIP="$CONTINUATION_ID:$EXECUTION_REVISION"
printf '%s\n' "$OWNERSHIP" \
  > "$CONTINUATION_ROOT/.resume-launcher-owned"
printf '%s\n' "$OWNERSHIP" \
  > "$PERSISTENT_SCRATCH_ROOT/.resume-launcher-owned"
printf '%s\n' "$OWNERSHIP" \
  > "$HOT_SCRATCH_ROOT/.resume-launcher-owned"
cp --no-clobber -- "$0" "$CONTINUATION_ROOT/evidence/launcher.sh"
sha256sum "$CONTINUATION_ROOT/evidence/launcher.sh" \
  > "$CONTINUATION_ROOT/evidence/launcher.sha256"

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
  python scripts/build_intraday_resume_source_evidence.py \
    --mode pre-resume \
    --source-output-root "$SOURCE_OUTPUT" \
    --source-scratch-root "$SOURCE_SCRATCH" \
    --source-hot-root "$SOURCE_HOT" \
    --business-revision "$BUSINESS_REVISION" \
    --bench-config "$BENCH_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --json-output "$SOURCE_EVIDENCE"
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

if [[ "$PREPARATION_EXIT_CODE" -eq 0 ]]; then
  set +e
  python -u scripts/run_guarded.py \
    --name evaluation_full_resume \
    --memory-max 100G \
    --lock-name heavy_task \
    --manifest-out "$GUARD_POINTER" \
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
      --resume
  BUSINESS_EXIT_CODE="$?"
  set -e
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
  --formal-log "$FORMAL_LOG" \
  --source-output "$SOURCE_OUTPUT" \
  --continuation-root "$CONTINUATION_ROOT" \
  --hot-root "$HOT_SCRATCH_ROOT" \
  --study-config "$STUDY_CONFIG" \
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
    )
    rendered = render_launcher(contract)
    target = args.output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
