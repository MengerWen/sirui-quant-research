"""在独立诊断命令的进程树中记录默认关闭的函数边界 CPU。"""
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
        parser.error('provide a diagnostic command after --')
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    bootstrap = root / 'bootstrap'
    bootstrap.mkdir()
    (bootstrap / 'sitecustomize.py').write_text(
        'from _factor_boundary_cpu import install\ninstall()\n', encoding='utf-8')
    environment = dict(os.environ, SIRUI_FACTOR_BOUNDARY_CPU_ROOT=str(root))
    environment['PYTHONPATH'] = os.pathsep.join((str(bootstrap), str(Path(__file__).resolve().parent), environment.get('PYTHONPATH', '')))
    return subprocess.run(command, env=environment).returncode


if __name__ == '__main__':
    sys.exit(main())
