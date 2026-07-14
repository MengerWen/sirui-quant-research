from __future__ import annotations

import argparse
import sys

from .config import load_config
from .run import run_pipeline


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run LV2 factor evaluation.")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="Run factor pipeline.")
    run.add_argument("--config", default="configs/default.yaml")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        cfg = load_config(args.config)
        outputs = run_pipeline(cfg, command=" ".join(sys.argv))
        for key, value in outputs.items():
            print(f"{key}: {value}")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
