"""Run from the checkout with Python -B. No checkout, network or fallback imports."""

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
PINS = {
    "ledger": "60559528348eac4616c9d89c1d15ef3dfa596e02",
    "capacity": "55b8ce2739e333fd2820f07877f98047f14b30f0",
}


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        cwd=REPO,
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
    )


def install(folder):
    prefix = "research/t0_index_alpha/"
    files = {}
    for name, rev in PINS.items():
        with zipfile.ZipFile(
            io.BytesIO(git("archive", "--format=zip", rev, prefix + name))
        ) as z:
            if z.comment.decode() != rev:
                raise ValueError("archive revision")
            for path in z.namelist():
                if path.endswith(".py"):
                    dest = folder / path
                    if not dest.exists():
                        z.extract(path, folder)
                    files[path] = hashlib.sha256(z.read(path)).hexdigest()
    if {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*.py")
    } != files:
        raise ValueError("isolated module drift")
    sys.path[:0] = [
        str(folder),
        str(REPO),
        str(REPO / "因子/algobench/src"),
        str(REPO / "scripts"),
    ]
    return files


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("audit", "probe", "synthetic", "replay"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source", type=Path)
    p.add_argument("--sha")
    args = p.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=True)
    deps = root / "deps"
    files = install(deps)
    from research.t0_index_alpha.capacity import projection
    from research.t0_index_alpha.join.full_accounts import evidence, paired
    from research.t0_index_alpha.join.relay_check.__main__ import checkpoint
    from research.t0_index_alpha.ledger import continuous, run

    for mod in (continuous, projection):
        if not Path(mod.__file__).resolve().is_relative_to(deps):
            raise ValueError("dependency shadow")
    paths = [
        *HERE.glob("*.py"),
        *HERE.parent.glob("*.py"),
        *(HERE.parent / "obligations").glob("*.py"),
        *(HERE.parent / "relay_days").glob("*.py"),
        *(HERE.parent / "relay_check").glob("*.py"),
        REPO / "research/t0_wave4_joint_oof/continuous_sizing.py",
        REPO / "research/t0_relay_ledger/dynamic_t1_ledger.py",
    ]
    sources = {
        f.relative_to(REPO).as_posix(): hashlib.sha256(
            f.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
        for f in paths
    }
    config = {
        "git": git("rev-parse", "HEAD").decode().strip(),
        "code": run.digest(sources),
        "modules": PINS,
        "import_sha": run.digest(files),
        "mode": args.mode,
        "axis": projection.AXIS,
        "calendar": projection.CALENDAR,
        "manifest": args.sha,
        "rates_ppm": [90, 590],
        "capital": 100000000,
        "arms": list(paired.ARMS),
    }
    checkpoint(
        root / "identity.json",
        config,
        lambda: {"files": sources, "days": list(map(str, projection.DAYS))},
    )
    rev = run.digest(config)
    if args.mode == "audit":
        if args.source is None:
            p.error("audit needs --source pointing to the signed control directory")
        result = evidence.audit(args.source)
    elif args.mode == "probe":
        if args.source is None or not args.sha:
            p.error("probe needs a sealed JSON and --sha")
        result = evidence.probe(paired.load(args.source, args.sha))
    elif args.mode == "synthetic":
        from research.t0_index_alpha.join.full_accounts.synthetic import exercise

        result = exercise(root, rev)
    else:
        if not args.source or not args.sha:
            p.error("replay needs --source and independent --sha")
        result = paired.replay(args.source, args.sha, root / "accounts", rev)
    paper = root / "result.json"
    if checkpoint(paper, config, lambda: result) != json.loads(run.encode(result)):
        raise ValueError("output changed")
    print(
        json.dumps(
            {
                "sha256": hashlib.sha256(paper.read_bytes()).hexdigest(),
                "mode": args.mode,
                "path": str(paper),
                "formal_days": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
