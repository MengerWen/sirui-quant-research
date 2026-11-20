"""Bind the frozen Python benchmark to a preregistered SZSE344 experiment date."""
import argparse
import json
from pathlib import Path

import _bootstrap
from algobench.config import load_config
from algobench.formal_model328_manifest import content_hash
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
from algobench.formal_reference import load_formal_universe
from algobench.ml.artifacts import atomic_write_json, sha256_file
from benchmark_corrected344_factors import verify_preflight_files
from compare_factor_bank_days import accepted_sample


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "protocol", "baseline", "collection", "hot-root", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--date", required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    protocol = json.loads(args.protocol.read_bytes())
    if (protocol["schema_version"] != "szse344-cpp-comparison-protocol-v1"
            or sha256_file(_bootstrap.CHECKOUT_ROOT / protocol["plan"]) != protocol["plan_file_sha256"]):
        raise ValueError("registered benchmark plan identity differs")
    roles = {row["day"]: row for row in protocol["roles"]}
    role = roles.get(args.date)
    if role is None:
        raise ValueError("benchmark date is outside the registered experiment")
    seed = json.loads(args.seed.read_bytes())
    if (seed["schema_version"] != "corrected-344-single-day-input-preflight-v1"
            or seed["status"] != "accepted"
            or seed["revision"] != protocol["groups"]["A"].split()[0]
            or seed["content_sha256"] != content_hash({k: v for k, v in seed.items() if k != "content_sha256"})):
        raise ValueError("experimental benchmark seed differs from the frozen Python entry point")
    verify_preflight_files(seed)
    baseline = json.loads(args.baseline.read_bytes())
    selected, = [row for row in baseline["historical_dates"] if row["day"] == args.date]
    collection = json.loads(args.collection.read_bytes())
    if (collection["exchange"] != "XSHE"
            or collection["content_sha256"] != content_hash({k: v for k, v in collection.items() if k != "content_sha256"})):
        raise ValueError("benchmark requires the intact signed history index")
    bank, = [row for row in collection["banks"] if args.date in row["dates"]]
    sample = accepted_sample(bank, day=args.date, exchange="XSHE", hot_root=args.hot_root)
    science = sample["identity"]["scientific_identity"]
    if (science["feature_manifest_sha256"] != protocol["scope_content_sha256"]
            or science["feature_manifest_sha256"] != seed["feature_manifest_sha256"]
            or science["runtime_content_sha256"] != seed["runtime_content_sha256"]
            or science["replay_parameter_binding"] != seed["replay_parameter_binding"]
            or bank["identity_sha256"] != selected["bank_identity_sha256"]):
        raise ValueError("the signed stock day differs from the frozen benchmark inputs")
    universe = load_formal_universe(load_config(seed["config"]["path"]), [args.date])
    codes = sorted(universe.code.astype(str))
    keys = content_hash(codes)
    if len(codes) != selected["stock_count"] or keys != sample["identity"]["stock_keys_sha256"][args.date]:
        raise ValueError("benchmark universe differs from the signed stock day")
    quote = load_cached_quote_tick_validations(universe, [args.date], root=seed["quote_tick_validation_root"],
        window_token="win_0930_0935")[args.date]
    preflight = dict(seed, selected_date=args.date, stock_keys_sha256={args.date: keys},
        quote_validation_hash=quote["validation_hash"],
        selected_workload=dict(date=args.date, stock_days=len(codes), rows=selected["table_rows"],
            input_rows=selected["total_rows"], signed_bank_identity_sha256=bank["identity_sha256"]),
        experiment_preparation=dict(role=role, seed_sha256=sha256_file(args.seed),
            protocol_sha256=sha256_file(args.protocol), historical_data_sha256=sha256_file(args.baseline)))
    preflight["content_sha256"] = content_hash({k: v for k, v in preflight.items() if k != "content_sha256"})
    atomic_write_json(args.output, preflight)
    print(json.dumps(dict(date=args.date, stocks=len(codes), sha256=sha256_file(args.output))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
