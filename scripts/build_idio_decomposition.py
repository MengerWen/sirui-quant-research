#!/usr/bin/env python3
"""Build resumable f53 raw/idiosyncratic stage-2 shards from derived inputs."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

import yaml


def _repo_root() -> Path:
    value = os.environ.get("SIRUI_REPO_ROOT")
    return Path(value).expanduser().resolve() if value else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_engine import PreregisterCatalog  # noqa: E402
from algobench.idio_decomposition import (  # noqa: E402
    idio_config_from_document,
    run_idio_decomposition_date,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_FORMAL_PARAMS_FROZEN,
    DEFAULT_OUTPUT_ROOT,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, help="completed raw panel date YYYY-MM-DD")
    parser.add_argument(
        "--liquidity-groups",
        type=Path,
        required=True,
        help="preregistered strict-prior date/code/liquidity_group parquet",
    )
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--registry", type=Path, default=DEFAULT_FORMAL_FACTOR_PREREGISTER)
    parser.add_argument("--frozen-parameters", type=Path, default=DEFAULT_FORMAL_PARAMS_FROZEN)
    parser.add_argument("--resume", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    document = yaml.safe_load(args.registry.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("factor preregister root must be a mapping")
    catalog = PreregisterCatalog.from_path(
        args.registry, frozen_parameters_path=args.frozen_parameters
    )
    shard, manifest, skipped = run_idio_decomposition_date(
        args.output_root,
        args.date,
        liquidity_group_path=args.liquidity_groups,
        catalog=catalog,
        config=idio_config_from_document(document),
        resume=args.resume,
    )
    print(
        f"idio-stage2 date={args.date} skipped={str(skipped).lower()} "
        f"shard={shard} manifest={manifest}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
