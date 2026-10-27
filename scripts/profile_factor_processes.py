"""Run an explicit diagnostic command with CPU profiles for its process tree."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', required=True, type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('provide the diagnostic command after --')
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    bootstrap = root / 'bootstrap'
    bootstrap.mkdir()
    (bootstrap / 'sitecustomize.py').write_text(
        'from _factor_process_profile import install\ninstall()\n', encoding='utf-8')
    environment = os.environ.copy()
    environment['SIRUI_FACTOR_PROFILE_ROOT'] = str(root)
    environment['PYTHONPATH'] = os.pathsep.join((str(bootstrap),
        str(Path(__file__).resolve().parent), environment.get('PYTHONPATH', '')))
    return subprocess.run(command, env=environment).returncode


if __name__ == '__main__':
    sys.exit(main())
