"""轨道 B（wenjie 双市）端到端 CLI 入口：Phase 1/2 3日速度门与425日封存、Phase 3 沪深双市 v2 实证与 SHA256SUMS 落盘。"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子" / "algobench" / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_track_b.dual_market_eval_v2 import run_xshg_0sql_eval_v2, run_xshe_eval_v2
from research.t0_track_b.xshe_panel_runner import run_xshe_phase1_pipeline, run_xshe_phase2_pipeline


def _git_rev(repo_root: Path) -> str:
    return subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()


def write_sha256sums_and_audit_zero_codes(out_dir: Path) -> Path:
    json_files = sorted(p for p in out_dir.glob("*.json") if p.is_file())
    lines: list[str] = []
    for p in json_files:
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        digest = sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.name}")
    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=("pilot-phase1", "full-phase1", "pilot-phase2", "full-phase2",
                 "eval-xshe", "eval-xshg", "eval-dual", "full-all"),
    )
    parser.add_argument("--bin-dir", type=Path, default=REPO_ROOT / "lv2_snapshot_workspace/native/t0_stage0/build")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--spec-path", type=Path, default=None)
    parser.add_argument("--book-json", type=Path, default=None)
    args = parser.parse_args()

    rev = _git_rev(REPO_ROOT)
    args.work_dir.mkdir(parents=True, exist_ok=True)

    if args.stage in ("pilot-phase1", "full-phase1"):
        mode = "pilot" if args.stage == "pilot-phase1" else "full"
        res = run_xshe_phase1_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode=mode)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage in ("pilot-phase2", "full-phase2"):
        mode = "pilot" if args.stage == "pilot-phase2" else "full"
        res = run_xshe_phase2_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode=mode)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "eval-xshe":
        assert args.spec_path is not None and args.book_json is not None
        res = run_xshe_eval_v2(spec_path=args.spec_path, book_json_path=args.book_json, out_dir=args.work_dir)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "eval-xshg":
        assert args.book_json is not None
        res = run_xshg_0sql_eval_v2(book_json_path=args.book_json, out_dir=args.work_dir)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "eval-dual":
        assert args.spec_path is not None and args.book_json is not None
        run_xshe_eval_v2(spec_path=args.spec_path, book_json_path=args.book_json, out_dir=args.work_dir)
        run_xshg_0sql_eval_v2(book_json_path=args.book_json, out_dir=args.work_dir)
    elif args.stage == "full-all":
        assert args.spec_path is not None and args.book_json is not None
        run_xshe_phase1_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode="full")
        run_xshe_phase2_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode="full")
        run_xshe_eval_v2(spec_path=args.spec_path, book_json_path=args.book_json, out_dir=args.work_dir)
        run_xshg_0sql_eval_v2(book_json_path=args.book_json, out_dir=args.work_dir)

    sums = write_sha256sums_and_audit_zero_codes(args.work_dir)
    print(f"SHA256SUMS written: {sums}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
