"""Exercise the pinned layers in a fresh interpreter with no package fallback."""

import subprocess
import sys
from pathlib import Path


def test_contract(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("checks.py")),
            str(tmp_path),
        ],
        check=True,
    )
