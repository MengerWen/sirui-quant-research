"""Pinned offline comparison. Stage from a clean object store before taking the guard."""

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
ROOT = Path("/tmp/wangly-t0ia-join-w20")
T = "research/t0_index_alpha/"
PINS = {
    "exec": "5af073aee5a1c93c5e4a778a4005ae0fb37f284b",
    "model": "8feb69fb6d97c06c7577be06434b12ff340c13cf",
    "ledger": "4e34b251b09293ea5e705cd3180b6405ee27a2f1",
    "capacity": "99af12709eb15693ee0f78d6b39ae312c32e69a7",
    "prior": "f9f55f3650d2b913fb3010be91a137f00cdbba44",
    "native": "b70d3966419b0d2cc2e10767ee3c52f6fbd443b8",
}
CLOCK_PLAN = "642a746117c4faedfeaf6d3ed52f43257738874db61bab6dc5be511a31e824fd"
CLOCK_SHA = "321a3362e96ba14b5bd698e3c9b390f113b501f5be430873d4adafbd5f106c47"
SIGNATURE = "cd7c9bceac2c8b412ff401203d5283f74560715b4415c538be4f4a3f49e0dd5e"
MANIFEST = "5024ba35f2e33a0f6e111bad9ecfa24564519662e91ec6714fa3d49bb7bba32b"
SUMMARY = "99a29698c71a8e44809fadc3992f2342a5c92eaa90e5f1ec5da66d6c1bef1fde"
DAYS = ["2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25"]
MODES = ["original", "exit_after", "both_after"]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-c", "core.autocrlf=false", *args],
        cwd=REPO,
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
    )


def encode(data):
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def publish(path, data):
    raw = encode(data)
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        with tmp.open("wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    require(path.resolve() == path and path.read_bytes() == raw, "immutable output")
    return sha(raw)


def inventory(folder):
    return {
        p.relative_to(folder).as_posix(): sha(p.read_bytes())
        for p in folder.rglob("*")
        if p.is_file()
    }


def objects():
    for k, rev in PINS.items():
        paths = [T + {"prior": "model", "native": "exec"}.get(k, k)]
        if k == "ledger":
            paths.extend(
                [
                    "因子/algobench/src/algobench",
                    "research/t0_relay_ledger",
                    "research/t0_eval_fixture",
                    "research/t0_wave1_xshg",
                ]
            )
        yield k, rev, paths


def stage(out):
    files = {}
    for k, rev, paths in objects():
        folder = out / ("archive" if k in ("prior", "native") else "deps")
        names = [
            s.decode()
            for s in git("ls-tree", "-rz", "--name-only", rev, *paths).split(b"\0")
            if s.endswith(b".py")
        ]
        require(names, "missing sources")
        for i in range(0, len(names), 70):
            with zipfile.ZipFile(
                io.BytesIO(git("archive", "--format=zip", rev, *names[i : i + 70]))
            ) as z:
                require(z.comment.decode() == rev, "git archive")
                for path in z.namelist():
                    if path.endswith(".py"):
                        if not (folder / path).exists():
                            z.extract(path, folder)
                        files[folder.name + "/" + path] = sha(z.read(path))
    plan = {
        "revision": git("rev-parse", "HEAD").decode().strip(),
        "preflight": SIGNATURE,
        "capture": [CLOCK_PLAN, CLOCK_SHA],
        "pins": PINS,
        "scripts": {
            p.name: sha(p.read_bytes().replace(b"\r\n", b"\n"))
            for p in [*HERE.glob("*.py"), HERE / "run.sh"]
        },
        "files": files,
        "dates": DAYS,
        "modes": MODES,
        "manifest": MANIFEST,
        "summary": SUMMARY,
        "arms": ["T", "D", "B"],
        "rates_ppm": [90, 590],
        "cash": 3000000,
        "lag_ms": 50,
        "memory_scaling": "resident_linear",
        "keys": 209,
        "requests": 381,
        "consumer": "ledger.close_mark",
        "roots": [f"/tmp/wangly-t0ia-model-w{i}" for i in (25, 26, 27, 28)],
    }
    return publish(out / "reconcile.json", plan)


def install(out, pin):
    raw = (out / "reconcile.json").read_bytes()
    require(sha(raw) == pin, "plan pin")
    plan = json.loads(raw)
    require(
        plan["pins"] == PINS
        and plan["scripts"]
        == {
            p.name: sha(p.read_bytes().replace(b"\r\n", b"\n"))
            for p in [*HERE.glob("*.py"), HERE / "run.sh"]
        }
        and plan["revision"] == git("rev-parse", "HEAD").decode().strip(),
        "version",
    )
    files = {
        k + "/" + name: v
        for k in ("deps", "archive")
        for name, v in inventory(out / k).items()
    }
    require(files == plan["files"], "source drift")
    sys.path[:0] = [
        str(out / "deps"),
        str(out / "deps/因子/algobench/src"),
        str(HERE.parent),
        str(REPO),
        str(REPO / "scripts"),
    ]
    from research.t0_index_alpha.exec import after_compare as ac
    from research.t0_index_alpha.ledger import close_mark as cm

    require(
        cm.PIN == MANIFEST
        and list(ac.DAYS) == DAYS == list(cm.DAYS)
        and list(ac.MODES) == MODES
        and ac.MODEL == PINS["prior"]
        and ac.EXEC == PINS["native"],
        "sources",
    )
    for module in (ac, cm, cm.sealed, cm.inventory, cm.l1_io):
        require(
            Path(module.__file__).resolve().is_relative_to(out / "deps"),
            "import shadow",
        )
    cm.verify_sources()
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["stage", "gate", "verify", "prefetch"])
    parser.add_argument("--out", type=Path, default=ROOT)
    parser.add_argument("--pin")
    parser.add_argument("--gate-sha")
    args = parser.parse_args()
    out = args.out.resolve()
    if args.mode == "prefetch":
        for _, rev, paths in objects():
            for line in git("ls-tree", "-rz", rev, *paths).split(b"\0"):
                if line.endswith(b".py"):
                    print(line.split(b"\t", 1)[0].split()[-1].decode())
        return
    if args.mode == "stage":
        print(stage(out))
        return
    require(out == ROOT, "machine")
    plan = install(out, args.pin)
    if args.mode == "verify":
        require(sha((out / "gate.json").read_bytes()) == args.gate_sha, "gate digest")
    from after import compare

    compare.run(out, plan, args.pin, args.mode)


if __name__ == "__main__":
    main()
