"""Load the two signed module trees in one fresh interpreter, without a checkout."""

import io
import json
import os
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

PINS = {
    "ledger": "60559528348eac4616c9d89c1d15ef3dfa596e02",
    "capacity": "55b8ce2739e333fd2820f07877f98047f14b30f0",
}


def test_continuous_targets(tmp_path):
    repo = Path(__file__).resolve().parents[4]
    prefix = "research/t0_index_alpha/"
    signed = {}
    for name, commit in PINS.items():
        raw = subprocess.check_output(
            [
                "git",
                "--no-replace-objects",
                "archive",
                "--format=zip",
                commit,
                prefix + name,
            ],
            cwd=repo,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
        )
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            assert archive.comment.decode() == commit
            for path in archive.namelist():
                if path.endswith(".py"):
                    archive.extract(path, tmp_path)
                    key = path[:-3].replace("/", ".").removesuffix(".__init__")
                    signed[key] = sha256(archive.read(path)).hexdigest()
    pythonpath = os.pathsep.join(
        [str(tmp_path), str(repo), os.getenv("PYTHONPATH", "")]
    )
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("cases.py")),
            str(tmp_path),
            json.dumps(PINS),
        ],
        cwd=repo,
        env=dict(os.environ, PYTHONPATH=pythonpath, PYTHONOPTIMIZE="0"),
        check=True,
    )
    result = json.loads((tmp_path / "receipt.json").read_bytes())
    assert (
        result["pins"] == PINS
        and result["synthetic"]
        and not result["formal_admission"]
    )
    assert result["resume_days"] == [3, 3]
    loaded = result["loaded_sha256"]
    for module in ("ledger.events", "ledger.continuous", "capacity", "capacity.stream"):
        assert "research.t0_index_alpha." + module in loaded
    assert all(signed[k] == digest for k, digest in loaded.items())
    assert result["blockers"] == []
    assert result["order_cap"]["remaining"] == 0
    assert set(result["competition"]) == {"off", "baseline", "new"}
    for arm in result["competition"].values():
        assert len(arm["days"]) == arm["reused_days"] == 3
