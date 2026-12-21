"""Feed signed development minutes and the daily price bands to the native replay."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from storage_lifecycle_cli import NativeS3

MINUTE = "outputs/sirui/published/rqdata-1m/rq1m-full-20261031-r01/"
REFERENCE = "outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/"
DAYS = {"2024-10-29", "2025-02-19", "2025-04-17", "2025-09-23"}


def checked(test):
    if not test:
        raise ValueError("unexpected input identity or coverage")


def fetch(item):
    key, record = item
    data = NativeS3("wenjie").get(key)
    checked(data and len(data) == record["bytes"] and sha256(data).hexdigest() == record["sha256"])
    return data


def run(config, executable):
    window = config["window"]
    day = window[-1]
    checked(day in DAYS and len(window) == 21 and window == sorted(set(window)))
    checked(all("2024-07-01" <= d <= day and len(d) == 10 for d in window))
    api = NativeS3("wenjie")
    marker = json.loads(api.get(MINUTE + "_SUCCESS"))
    manifest = api.get(MINUTE + "TRANSFER_MANIFEST.json")
    checked(sha256(manifest).hexdigest() == marker["manifest_sha256"] ==
            "1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f")
    objects = {r["path"]: r for r in json.loads(manifest)["files"]}
    checked(objects["manifest.json"]["sha256"] == config["minute_manifest"])
    keys = [f"stocks/XSHE/{i:03d}/{d}.parquet" for d in window for i in range(12)]
    digest = sha256("".join(objects[k]["sha256"] for k in keys).encode()).hexdigest()
    checked(digest == config["input_sha256"])
    band = config["band"]
    checked(band["path"] == "daily_ref/stock/" + day[:7] + ".parquet")
    checked(band["date_min"] <= day <= band["date_max"] <= "2025-09-30")
    files = [(REFERENCE + day[:7] + ".parquet", band)]
    files.extend((MINUTE + k, objects[k]) for k in keys)
    with subprocess.Popen([executable, day, config["order_sha256"]], stdin=subprocess.PIPE) as proc:
        with proc.stdin as stream, ThreadPoolExecutor(max_workers=4) as pool:
            stream.write((" ".join(window) + "\n").encode())
            for data in pool.map(fetch, files, buffersize=6):
                stream.write(str(len(data)).encode() + b"\n")
                stream.write(data)
        checked(proc.wait() == 0)


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_bytes()), sys.argv[2])
