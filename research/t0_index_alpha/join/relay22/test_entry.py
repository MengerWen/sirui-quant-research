"""Isolate the fixed producer imports."""

import subprocess
import sys
from pathlib import Path


def test_structured(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-X",
            "utf8",
            str(Path(__file__).with_name("launch.py")),
            "test",
            str(tmp_path),
        ],
        check=True,
    )
