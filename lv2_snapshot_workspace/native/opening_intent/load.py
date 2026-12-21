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
# Each digest commits to the ordered roster, exact history, price bands and minute manifest.
CLOCK_SPLIT = {
    "2024-10-29": "d9846f5f4e40da37f680db00ce12db6d85eb740f33e724f92306ce2a000d1da2",
    "2025-02-19": "b3765d80077f1a2edec023e3222984e076ef874268e7295044ddb31b964eadc4",
    "2025-04-17": "f31b7d4cacb11b85cb1bab17f2944ee28c21634632878833657155bdd1e04438",
    "2025-09-23": "a957f9183bd17c76e8301182c65053b25f89e8cb21359b59dc58d6ec632f4bbf",
    "2024-10-08": "b22497ea36d9f2787f4979188890c5ca5b2eb6a7a47b65e56cff4ecac869d463",
    "2024-11-27": "6ce93dcd4a37364026e4bed9f1cee0ab8df909e1c2206a32e95df669b164f163",
    "2025-01-17": "4cf8b6b57b1649ab42e1f11cea8110879d89852c165d581bf4d424bf8767da1f",
    "2025-03-10": "006fe39b3dc2bdacc7d8daaf2f7297e7ab21e4c161948c43a48312c2da653c21",
    "2025-04-30": "4f8902c9ee2849aee884f79ac6b43646e4211c54516e33ca1f5a0df255e6d60d",
    "2025-06-20": "36f46bb734acc1d05b611b2fcb2ee4e43379207dc2ce2619166ed5a5f7981239",
    "2025-08-11": "5b2055e7bcedb235886355362c761340a7c6d28f94dde03052b6ebf6b0840a9c",
    "2025-09-30": "500bb82ce51fb563ec2de1e5e8a2af2f3929444359a7c7739b080b1741cf18e8",
}


def checked(test):
    if not test:
        raise ValueError("unexpected input identity or coverage")


def fetch(item):
    key, record = item
    data = NativeS3("wenjie").get(key)
    checked(data and len(data) == record["bytes"] and sha256(data).hexdigest() == record["sha256"])
    return data


def run(config, executable, split=False):
    window = config["window"]
    day = window[-1]
    if split:
        signed = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
        checked(sha256(signed).hexdigest() == CLOCK_SPLIT.get(day))
    else:
        checked(day in DAYS)
    checked(len(window) == 21 and window == sorted(set(window)))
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
    cmd = [executable, day, config["order_sha256"]]
    if split:
        cmd.append("--clock-split")
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        with proc.stdin as stream, ThreadPoolExecutor(max_workers=4) as pool:
            stream.write((" ".join(window) + "\n").encode())
            for data in pool.map(fetch, files, buffersize=6):
                stream.write(str(len(data)).encode() + b"\n")
                stream.write(data)
        checked(proc.wait() == 0)


def run_whole_clock(checkpoints_path, executable, out_dir, only_days=None):
    chk = json.loads(Path(checkpoints_path).read_bytes())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    calendar = chk["calendar"]
    checked(len(calendar) == 308 and calendar[0] == "2024-07-01" and calendar[-1] == "2025-09-30")
    requested = calendar if only_days is None else list(only_days)
    checked(all(d in chk["days"] for d in requested))

    pending = []
    for d in requested:
        p = out / f"{d}.json"
        if p.exists():
            rec = json.loads(p.read_bytes())
            checked(rec.get("day") == d and rec.get("status") in ("matched", "no_signal", "invalid_clock", "missing_trade"))
            continue
        pending.append(d)
    if not pending:
        print(json.dumps({"pending": 0, "skipped_existing": len(requested)}), flush=True)
        return

    api = NativeS3("wenjie")
    marker = json.loads(api.get(MINUTE + "_SUCCESS"))
    manifest = api.get(MINUTE + "TRANSFER_MANIFEST.json")
    checked(sha256(manifest).hexdigest() == marker["manifest_sha256"] == chk["transfer_manifest_sha256"])
    objects = {r["path"]: r for r in json.loads(manifest)["files"]}
    checked(objects["manifest.json"]["sha256"] == chk["minute_manifest_sha256"])

    months = sorted({d[:7] for d in pending})
    minute_days_set = set()
    for d in pending:
        rec = chk["days"][d]
        minute_days_set.update(rec["local_window"])
        minute_days_set.update(rec["prewarm_window"])
    minute_days = sorted(minute_days_set)
    checked(all("2024-05-31" <= d <= "2025-09-30" and len(d) == 10 for d in minute_days))

    band_items = []
    for m in months:
        b = chk["bands_by_month"][m]
        checked(b["path"] == f"daily_ref/stock/{m}.parquet" and b["date_max"] <= "2025-09-30")
        band_items.append((REFERENCE + f"{m}.parquet", b))

    minute_items = []
    for d in minute_days:
        for i in range(12):
            k = f"stocks/XSHE/{i:03d}/{d}.parquet"
            checked(k in objects)
            minute_items.append((MINUTE + k, objects[k]))

    spec = {
        "target_days": pending,
        "months": months,
        "minute_days": minute_days,
        "days": {d: chk["days"][d] for d in pending},
    }
    spec_path = out / "_batch_spec.json"
    spec_path.write_bytes(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    cmd = [executable, "--whole-clock", str(spec_path), str(out)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        with proc.stdin as stream, ThreadPoolExecutor(max_workers=4) as pool:
            for month, data in zip(months, pool.map(fetch, band_items, buffersize=4)):
                stream.write((month + "\n").encode("ascii"))
                stream.write(f"{len(data)}\n".encode("ascii"))
                stream.write(data)
            it = pool.map(fetch, minute_items, buffersize=16)
            for d in minute_days:
                stream.write((d + "\n").encode("ascii"))
                for _ in range(12):
                    data = next(it)
                    stream.write(f"{len(data)}\n".encode("ascii"))
                    stream.write(data)
        checked(proc.wait() == 0)


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "--whole-clock":
        only = None
        if len(sys.argv) == 7 and sys.argv[5] == "--days":
            only = [x for x in sys.argv[6].split(",") if x]
        else:
            checked(len(sys.argv) == 5)
        run_whole_clock(sys.argv[2], sys.argv[3], sys.argv[4], only)
    else:
        checked(sys.argv[3:] in ([], ["--clock-split"]))
        run(json.loads(Path(sys.argv[1]).read_bytes()), sys.argv[2], bool(sys.argv[3:]))
