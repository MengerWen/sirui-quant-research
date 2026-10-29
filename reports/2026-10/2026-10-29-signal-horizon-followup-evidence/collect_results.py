"""回读本任务小型结果，保存服务器原始字节和 SHA。"""
from pathlib import Path
import argparse
import hashlib
import io
import json
import shlex
import subprocess
import tarfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--variant", choices=("n1a", "n1b"))
p.add_argument("--checks", action="store_true")
a = p.parse_args()
dest = Path(__file__).resolve().parent
root = "/home/wenjie/hdd-store/outputs/sirui/signal-horizon-decay/signal-followup-20261029-r01"
names = ["n2.json", "n2-summary.csv", "n2-signs.csv", "full-market-states.csv", "n2-guard.json"]
if a.variant:
    names += [a.variant + suffix for suffix in (".json", "-summary.csv", "-coefficients.csv", "-coefficients-daily.csv",
        "-regression-daily.csv", "-k5.json", "-price-inputs.json", "-guard.json")]
if a.checks:
    names += ["k6.json", "checks-guard.json"]
cmd = "tar -cf - -C " + shlex.quote(root) + " " + " ".join(shlex.quote(n) for n in names)
result = subprocess.run(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie", cmd], capture_output=True, check=True)
records = []
with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
    for item in archive.getmembers():
        if item.name not in names or not item.isfile():
            raise ValueError("unexpected result member")
        data = archive.extractfile(item).read()
        remote_path = root + "/" + item.name
        if item.name.endswith("-guard.json") and not data.lstrip().startswith(b"{"):
            pointer = data.decode().strip()
            if not pointer.startswith("/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/"):
                raise ValueError("unexpected guard manifest location")
            (dest / item.name.replace(".json", "-pointer.txt")).write_bytes(data)
            data = subprocess.check_output(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie", "cat " + shlex.quote(pointer)])
            remote_path = pointer
        target = dest / item.name
        target.write_bytes(data)
        actual = hashlib.sha256(data).hexdigest()
        server = subprocess.check_output(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie", "sha256sum " + shlex.quote(remote_path)], text=True).split()[0]
        if actual != server:
            raise ValueError("result readback checksum differs")
        records.append(dict(file=item.name, source=remote_path, bytes=len(data), sha256=actual))
(dest / ("readback-" + (a.variant or "n2") + ("-checks" if a.checks else "") + ".json")).write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(dict(files=len(records), bytes=sum(x["bytes"] for x in records), verified=True)))
