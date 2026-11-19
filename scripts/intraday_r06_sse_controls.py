"""Project signed Shanghai production controls for the fixed R06 samples."""
import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess

import _bootstrap
import pandas as pd

from algobench.sse_phase import phase_statuses
from intraday_r06_rolling_sources import read_json
from probe_intraday_r06_rolling_factors import scope


ROOT = Path(__file__).resolve().parents[1]
STORE = "/home/wenjie/hdd-store/"
PRODUCTION = STORE + "outputs/sirui/sse-factor-production-20261101-01a192e5"
CLOCKS = {
    "2024-07-02": ("A", "9dd54416a0335c9ea649553ba5563700e8eec1c9a86d83e69b2c99630db72522"),
    "2024-10-23": ("B", "6c5ad4fca7b99df84e95e4979d79d4bac07cb7ab5cc68fa38e711c2573025dcc"),
    "2026-06-30": ("B", "75e9f1dd9d8831432ccab382f301e2f110fe7c9b661301993fa31b69c7f625f7"),
}
PREFLIGHTS = {
    "A": "86f78285981026b279b0a834db44ae4e7036b674b613acf020f9aee85cd3a2e7",
    "B": "ec90b4a92f2a4f7f38c46098e5a638cbcb8c2e852ec3a2aa3b9f7ac2e77c92e3",
}
PHASES = {
    "2024-07-02": ("3f18c2e7aa20fefc17b9cf7397e834f75c2663cb81b1f6a0baa51866f0f1a052", 98371),
    "2024-10-23": ("d4ff6d5acca3b7c327830aa1857936786477ea0f26abe2d30f0b91d102f3485c", 79147),
    "2026-06-30": ("ace095a3623889bfb0d06c67f185239a01a89abe6b436e3f3dfb3f579a7df6a5", 79281),
}


def original(path, expect=None, *, maximum=16 * 1024**2):
    import shlex
    if not path.startswith(STORE + "outputs/sirui/"):
        raise ValueError("control outside the accepted Shanghai results")
    key = shlex.quote("quota/wenjie/" + path.removeprefix(STORE))
    for _ in range(2):
        raw = subprocess.check_output(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie",
                                       f"mc cat {key}"], timeout=180)
        if 0 < len(raw) <= maximum and (expect is None or sha256(raw).hexdigest() == expect):
            return raw
    raise ValueError(f"invalid published control {path}")


def prepare(output):
    manifest = ROOT / "PLAN/2026-11-19-r06-rolling-factor-sources.json"
    configured = read_json(manifest, sha256(manifest.read_bytes()).hexdigest())
    approved = configured["anchors"]["XSHG"]
    collection = json.loads(original(approved["path"], approved["sha256"]))
    runtime = configured["refresh_runtime"]["XSHG"]
    runtime_document = json.loads(original(runtime["path"], runtime["sha256"]))
    science = collection["scientific_identity"]
    if science["runtime_sha256"] != runtime["sha256"] or science["scope_sha256"] != runtime_document["scope_sha256"]:
        raise ValueError("official collection and runtime disagree")
    sources = runtime_document["source_files"]
    targets = {}
    for batch in ("A", "B"):
        plan = scope(batch, None)
        factors = [c["formal_column"] for c in plan["columns"]["XSHG"] if c["group"] != "gainmass"]
        for stock in plan["stock_days"]:
            if stock["market"] == "XSHG":
                targets.setdefault(stock["date"], {}).setdefault(stock["code"], set()).update(factors)
    if set(targets) != set(CLOCKS):
        raise ValueError("signed Shanghai dates differ from the fixed plan")
    output.mkdir(exist_ok=False)
    for source in (runtime, *sources.values()):
        (output / source["sha256"]).write_bytes(original(source["path"], source["sha256"]))
    for day, (group, digest) in CLOCKS.items():
        codes = targets[day]
        clock_path = f"{PRODUCTION}/{group}/clocks/{day}/clock.json"
        clock = json.loads(original(clock_path, digest))
        base = f"{PRODUCTION}/{group}/factor-bank/day_receipts/{day}/model328"
        commit = json.loads(original(f"{base}/COMMIT.json"))
        receipt = json.loads(original(f"{base}/receipt.json", commit["receipt_sha256"]))
        bank, = [row for row in collection["banks"] if day in row["dates"]]
        if (receipt["date"] != day or receipt["status"] != "accepted"
                or receipt["run_identity_sha256"] != commit["run_identity_sha256"]
                or bank["root"] != f"{PRODUCTION}/{group}/factor-bank"
                or bank["identity_sha256"] != commit["run_identity_sha256"]
                or not receipt["business_correctness_passed"] or not receipt["resource_passed"]):
            raise ValueError(f"invalid formal Shanghai receipt {day}")
        panel, = [row for row in receipt["artifacts"] if row["role"] == "panel"]
        wanted = sorted(set.union(*codes.values()))
        values = pd.read_parquet(io.BytesIO(original(panel["path"], panel["sha256"])),
                                 columns=["code", *wanted]).set_index("code", verify_integrity=True)
        anchors = {code: {name: None if pd.isna(value := values.at[code, name]) else float(value)
                          for name in sorted(names)} for code, names in codes.items()}
        phase_sha, phase_bytes = PHASES[day]
        phase_ref = dict(path=f"{STORE}outputs/sirui/sse-public340-calibration-20261026/phases/{day}/phases.parquet",
                         sha256=phase_sha, bytes=phase_bytes)
        phase_file = original(phase_ref["path"], phase_ref["sha256"])
        if len(phase_file) != phase_ref["bytes"]:
            raise ValueError("phase source length differs")
        statuses = phase_statuses(pd.read_parquet(io.BytesIO(phase_file)), codes)
        payload = dict(date=day, runtime=runtime, dependencies=sources, anchors=anchors,
            anchor_dtypes={name: str(values[name].dtype) for name in wanted},
            phase={code: vars(status) for code, status in statuses.items()}, phase_source=phase_ref,
            opening=clock, opening_source={"path": clock_path, "sha256": digest}, collection=approved,
            panel=panel, receipt_sha256=commit["receipt_sha256"], preflight_sha256=PREFLIGHTS[group])
        data = json.dumps(payload, sort_keys=True, allow_nan=False).encode()
        (output / f"{day}.json").write_bytes(data)
        print(day, sha256(data).hexdigest(), len(data), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    prepare(parser.parse_args().output)
