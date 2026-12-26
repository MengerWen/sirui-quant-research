"""Load the two signed module trees in one fresh interpreter, without a checkout."""

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

PINS = {
    "ledger": "7127e1d0f46e95e719b8ce94ccf3b6403ef911ec",
    "capacity": "55b8ce2739e333fd2820f07877f98047f14b30f0",
}


def test_continuous_targets(tmp_path):
    repo = Path(__file__).resolve().parents[4]
    prefix = "research/t0_index_alpha/"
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
