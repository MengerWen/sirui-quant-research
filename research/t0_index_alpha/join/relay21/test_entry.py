"""Use the pinned modules even when the surrounding checkout differs."""

import subprocess
import sys
from pathlib import Path


def test_relay(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-X",
            "utf8",
            str(Path(__file__).with_name("launch.py")),
            "test",
            "--out",
            str(tmp_path),
        ],
        check=True,
    )
