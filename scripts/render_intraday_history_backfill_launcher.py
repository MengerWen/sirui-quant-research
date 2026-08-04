#!/usr/bin/env python3
"""Render an exact, shell-checked launcher for the 2025 history backfill."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
from typing import Sequence


BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
RUN_ID = re.compile(
    r"^open3m_fixed_history_20250102_20260731_"
    r"\d{8}T\d{6}Z_a429f9f9_[0-9a-f]{8}$"
)
REQUIRED_TASK_FLAGS = (
    "--business-revision",
    "--execution-revision",
    "--run-id",
    "--run-root",
    "--continuation-root",
    "--local-root",
    "--source-output-root",
    "--source-continuation-root",
    "--recovery-run-root",
    "--recovery-source-execution-revision",
    "--source-runtime-handoff-root",
    "--source-calibration-output-root",
    "--source-calibration-run-id",
    "--source-calibration-revision",
    "--requested-start",
    "--requested-end",
    "--source-seed-start",
    "--expected-source-date-count",
    "--expected-recovery-date-count",
)


def _argv_sha256(argv: Sequence[str]) -> str:
    return hashlib.sha256(
        json.dumps(
            list(argv), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bash_executable() -> str:
    if os.name == "nt":
        candidates = [
            Path(r"C:\Program Files\Git\bin\bash.exe"),
            Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
        ]
        git = shutil.which("git")
        if git:
            git_root = Path(git).resolve().parent.parent
            candidates.extend(
                (git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe")
            )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return "bash"


def _absolute_posix(name: str, value: str) -> None:
    if (
        not PurePosixPath(value).is_absolute()
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"{name} must be an absolute POSIX path")


def _overlap(left: str, right: str) -> bool:
    a = PurePosixPath(left)
    b = PurePosixPath(right)
    return a == b or a in b.parents or b in a.parents


@dataclass(frozen=True)
class HistoryBackfillLauncherContract:
    business_revision: str
    execution_revision: str
    server_repo_path: str
    run_id: str
    run_root: str
    continuation_root: str
    local_root: str
    source_output_root: str
    source_continuation_root: str
    recovery_run_root: str
    recovery_source_execution_revision: str
    source_runtime_handoff_root: str
    source_calibration_output_root: str
    source_calibration_run_id: str
    source_calibration_revision: str
    requested_start: str
    requested_end: str
    source_seed_start: str
    expected_source_date_count: int
    expected_recovery_date_count: int

    def validate(self) -> None:
        if self.business_revision != BUSINESS_REVISION:
            raise ValueError("business revision is not the frozen a429 revision")
        if not SHA40.fullmatch(self.execution_revision):
            raise ValueError("execution revision must be a full lowercase Git SHA")
        if not SHA40.fullmatch(self.source_calibration_revision):
            raise ValueError("source calibration revision is invalid")
        if self.recovery_source_execution_revision != (
            "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
        ):
            raise ValueError("recovery source execution revision is invalid")
        if (
            not RUN_ID.fullmatch(self.run_id)
            or not self.run_id.endswith(self.execution_revision[:8])
        ):
            raise ValueError("run id does not bind the execution revision")
        path_values = {
            "server_repo_path": self.server_repo_path,
            "run_root": self.run_root,
            "continuation_root": self.continuation_root,
            "local_root": self.local_root,
            "source_output_root": self.source_output_root,
            "source_continuation_root": self.source_continuation_root,
            "recovery_run_root": self.recovery_run_root,
            "source_runtime_handoff_root": self.source_runtime_handoff_root,
            "source_calibration_output_root": self.source_calibration_output_root,
        }
        for name, value in path_values.items():
            _absolute_posix(name, value)
        if PurePosixPath(self.run_root).name != self.run_id:
            raise ValueError("run root must end with run id")
        if PurePosixPath(self.continuation_root) != (
            PurePosixPath(self.run_root) / "continuations" / self.run_id
        ):
            raise ValueError("continuation root identity mismatch")
        target_paths = (self.run_root, self.continuation_root, self.local_root)
        source_paths = (
            self.source_output_root,
            self.source_continuation_root,
            self.recovery_run_root,
            self.source_runtime_handoff_root,
            self.source_calibration_output_root,
        )
        if any(_overlap(target, source) for target in target_paths for source in source_paths):
            raise ValueError("launcher source and target roots overlap")
        if (
            self.requested_start != "2025-01-02"
            or self.requested_end != "2026-07-31"
            or self.source_seed_start != "2026-01-05"
            or self.expected_source_date_count != 131
            or self.expected_recovery_date_count != 232
        ):
            raise ValueError("launcher date or source-count contract mismatch")

    def task_argv(self) -> list[str]:
        self.validate()
        script = (
            PurePosixPath(self.server_repo_path)
            / "scripts"
            / "run_intraday_history_backfill_server_task.sh"
        )
        pairs = (
            ("--business-revision", self.business_revision),
            ("--execution-revision", self.execution_revision),
            ("--run-id", self.run_id),
            ("--run-root", self.run_root),
            ("--continuation-root", self.continuation_root),
            ("--local-root", self.local_root),
            ("--source-output-root", self.source_output_root),
            ("--source-continuation-root", self.source_continuation_root),
            ("--recovery-run-root", self.recovery_run_root),
            (
                "--recovery-source-execution-revision",
                self.recovery_source_execution_revision,
            ),
            ("--source-runtime-handoff-root", self.source_runtime_handoff_root),
            ("--source-calibration-output-root", self.source_calibration_output_root),
            ("--source-calibration-run-id", self.source_calibration_run_id),
            ("--source-calibration-revision", self.source_calibration_revision),
            ("--requested-start", self.requested_start),
            ("--requested-end", self.requested_end),
            ("--source-seed-start", self.source_seed_start),
            ("--expected-source-date-count", str(self.expected_source_date_count)),
            (
                "--expected-recovery-date-count",
                str(self.expected_recovery_date_count),
            ),
        )
        return ["bash", str(script), *(value for pair in pairs for value in pair)]


def render_launcher(
    *,
    contract: HistoryBackfillLauncherContract,
    launcher_script: str | Path,
    launcher_argv: str | Path,
) -> dict[str, object]:
    argv = contract.task_argv()
    script = Path(launcher_script).expanduser().resolve()
    argv_path = Path(launcher_argv).expanduser().resolve()
    if script.exists() or argv_path.exists():
        raise FileExistsError("launcher output already exists")
    if script.parent != argv_path.parent:
        raise ValueError("launcher and argv JSON must share one directory")
    body = "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -Eeuo pipefail",
            "exec " + " \\\n  ".join(shlex.quote(value) for value in argv) + ' \\\n  "$@"',
            "",
        ]
    )
    for flag in REQUIRED_TASK_FLAGS:
        if body.count(flag) != 1:
            raise ValueError(f"required launcher flag count mismatch: {flag}")
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(body, encoding="utf-8", newline="\n")
    os.chmod(script, 0o750)
    subprocess.run([_bash_executable(), "-n", str(script)], check=True)
    argv_payload = {
        "schema_version": "intraday-history-backfill-launcher-argv-v1",
        "contract": asdict(contract),
        "argv": argv,
        "argv_sha256": _argv_sha256(argv),
        "required_flags": list(REQUIRED_TASK_FLAGS),
    }
    argv_path.write_text(
        json.dumps(argv_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "launcher_script": str(script),
        "launcher_sha256": _sha256(script),
        "launcher_argv": str(argv_path),
        "launcher_argv_sha256": _sha256(argv_path),
        "argv_sha256": argv_payload["argv_sha256"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "business_revision",
        "execution_revision",
        "server_repo_path",
        "run_id",
        "run_root",
        "continuation_root",
        "local_root",
        "source_output_root",
        "source_continuation_root",
        "recovery_run_root",
        "recovery_source_execution_revision",
        "source_runtime_handoff_root",
        "source_calibration_output_root",
        "source_calibration_run_id",
        "source_calibration_revision",
        "requested_start",
        "requested_end",
        "source_seed_start",
    ):
        parser.add_argument(f"--{name.replace('_', '-')}", required=True)
    parser.add_argument("--expected-source-date-count", type=int, required=True)
    parser.add_argument("--expected-recovery-date-count", type=int, required=True)
    parser.add_argument("--launcher-script", type=Path, required=True)
    parser.add_argument("--launcher-argv", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    contract = HistoryBackfillLauncherContract(
        **{
            name: getattr(args, name)
            for name in HistoryBackfillLauncherContract.__dataclass_fields__
        }
    )
    payload = render_launcher(
        contract=contract,
        launcher_script=args.launcher_script,
        launcher_argv=args.launcher_argv,
    )
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
