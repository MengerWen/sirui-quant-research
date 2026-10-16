#!/usr/bin/env python3
"""Build the frozen 328-column factor manifest from a verified model observation."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_model328_manifest import build_feature_manifest
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authority-observation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--input-preflight-out", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--dates-file", type=Path)
    parser.add_argument("--runtime-parameters", type=Path)
    parser.add_argument("--quote-tick-validation-root", type=Path)
    parser.add_argument("--python-runtime-manifest", type=Path)
    parser.add_argument("--runtime-cache-manifest", type=Path)
    parser.add_argument("--dependency-lock", type=Path, default=ROOT / "requirements/server-py314.lock")
    parser.add_argument("--expected-revision")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    args = parser.parse_args(argv)
    result = build_feature_manifest(json.loads(args.authority_observation.read_text(encoding="utf-8")))
    atomic_write_json(args.output, result)
    if args.input_preflight_out:
        import subprocess
        from algobench.formal_model328_inputs import build_input_preflight
        from algobench.formal_raw_bank_startup import object_publication_settings
        required = (args.config, args.dates_file, args.runtime_parameters,
                    args.quote_tick_validation_root, args.expected_revision)
        if not all(required):
            parser.error("input preflight requires config, dates, runtime, quote validation and revision")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        if revision != args.expected_revision:
            raise ValueError("input preflight deployed revision differs")
        preflight = build_input_preflight(config=args.config, feature_manifest=args.output,
            dates_file=args.dates_file, runtime_parameters=args.runtime_parameters,
            quote_tick_validation_root=args.quote_tick_validation_root, revision=revision,
            python_runtime_manifest=args.python_runtime_manifest, runtime_cache_manifest=args.runtime_cache_manifest,
            dependency_lock=args.dependency_lock, object_publication=object_publication_settings(args))
        atomic_write_json(args.input_preflight_out, preflight)
    print(json.dumps({"path": str(args.output), "content_sha256": result["content_sha256"],
                      "source_counts": result["source_counts"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
