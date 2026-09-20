"""Generate the immutable candidate manifest for the 330-factor study.

The command only expands the preregistered design; it never trains a model.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))

from algobench.ml.open5m_330_candidates import write_candidate_manifest  # noqa: E402
from algobench.ml.open5m_330_contract import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    contract = load_open5m_330_contract(args.config)
    manifest = write_candidate_manifest(contract, args.out)
    summary = {
        "contract_hash": manifest["contract_hash"],
        "manifest_sha256": manifest["manifest_sha256"],
        "counts": manifest["counts"],
        "coverage": {
            key: manifest["coverage_receipt"][key]
            for key in (
                "algorithm", "algorithm_version", "seed",
                "legal_pair_count", "covered_pair_count",
                "pair_coverage_complete", "single_value_coverage_complete",
                "rejected_pair_count", "generated_row_count",
                "added_named_row_count", "deduplicated_row_count",
                "full_cartesian_product_row_count",
            )
        },
        "output": str(args.out),
        "unapproved_defaults": [row["key"] for row in manifest["unapproved_defaults"]],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
