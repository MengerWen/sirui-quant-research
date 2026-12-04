"""Read back frozen regression receipts and verify the T5 report baseline."""
import csv
import gzip
import json
from pathlib import Path
import subprocess
import sys

from hashlib import file_digest, sha256


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def load_w1(runtime):
    path = runtime / "active/w1-scale-recal-20261204/metrics.json"
    if digest(path) != "e3368147568ef9a763792580fd347734ce63c5807c447dd7b3b7ab048a1a11ec":
        raise ValueError("W1 metrics identity mismatch")
    return json.loads(path.read_bytes())["reproduction"]


def stage(work, runtime):
    revision = "4ad9866449f0a8d3128695510d1e57bc7f204407"
    root = Path(__file__).resolve().parent
    paths = subprocess.check_output(["git", "-C", str(root), "ls-tree", "--full-tree", "-r", "-z", "--name-only", revision])
    source, = (path for path in paths.decode("utf-8").split("\0") if path.endswith("/intraday_ml/scale_ledger.cpp"))
    (work / "source/w1.cpp").write_bytes(
        subprocess.check_output(["git", "-C", str(root), "show", f"{revision}:{source}"]))
    fixed = load_w1(runtime)["fixed_configs"]
    (work / "w1.cfg").write_bytes(("\n".join(fixed)+"\n").encode("ascii"))


def verify(work, runtime):
    w1 = load_w1(runtime)
    hashes = {}
    for name, signed in [("w1.csv", "fixed_daily_csv_sha256"), ("w1-period.csv", "fixed_period_csv_sha256")]:
        hashes[name] = digest(work / name)
        if hashes[name] != w1[signed]:
            raise ValueError(f"W1 signed parity failed: {name}")
    for name, signed in [("calendar.txt", "calendar_sha256"), ("codes.txt", "codes_text_sha256")]:
        data = (work / name).read_bytes()
        # W1 signed the Windows text representation. The native reader accepts either one.
        crlf = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        hashes[name + "_crlf"] = sha256(crlf).hexdigest()
        if hashes[name + "_crlf"] != w1[signed]:
            raise ValueError(f"W1 signed key parity failed: {name}")
    path = runtime / "active/stage1a-concentration-parity-20261204/daily-ledger.csv.gz"
    if digest(path) != "97374ee1c4eb9207559e601327bd11176455f7484eed5c196d88ec351f9adc49":
        raise ValueError("Signed 1A gzip identity mismatch")
    with gzip.open(path, "rb") as stream:
        baseline = file_digest(stream, "sha256").hexdigest()
    hashes["legacy.csv"] = digest(work / "legacy.csv")
    if hashes["legacy.csv"] != baseline:
        raise ValueError("1A signed parity failed")
    receipt = {"byte_identical": True, "w1_accounts": 54, "w1_rows": 54*566,
               "stage1a_accounts": 78, "stage1a_rows": 78*566, "sha256": hashes}
    (work / "parity.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")


def clean_parity(work):
    names = ["csi2000_" + window + "_top5_" + scope
             for window in ("morning", "close") for scope in ("market_high", "inside")]
    names.append("csi2000_passive")
    mapping = {name.replace("csi2000_", "m0_95_zero_").replace("_top5_", "_"): name for name in names}
    mapping["passive_0_zero"] = "csi2000_passive"
    with (work / "legacy.csv").open(encoding="ascii", newline="") as f:
        legacy = {(r[0],r[1]): r[2:] for r in csv.reader(f) if r[0] in names}
    with (work / "clean.csv").open(encoding="ascii", newline="") as f:
        clean = {(mapping[r[0]],r[1]): r[2:] for r in csv.reader(f) if r[0] in mapping}
    if len(legacy) != 5*566 or clean != legacy:
        raise ValueError("Zero-correction T5 path differs from its signed 1A accounts")
    path = work / "parity.json"
    receipt = json.loads(path.read_bytes())
    receipt["same_engine_t5_mask_zero_rows"] = len(legacy)
    receipt["clean_daily_sha256"] = digest(work / "clean.csv")
    path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


if __name__ == "__main__":
    {"stage": stage, "verify": verify, "clean": clean_parity}[sys.argv[1]](*map(Path, sys.argv[2:]))
