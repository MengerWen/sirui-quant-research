"""单条 SSH 回读小型结果，在来源端重读 SHA 并保留原始字节。"""
from pathlib import Path
import argparse
import base64
import hashlib
import gzip
import json
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--variant", choices=("n1a", "n1b"))
p.add_argument("--checks", action="store_true")
p.add_argument("--industry", action="store_true")
p.add_argument("--coverage-probe", action="store_true")
p.add_argument("--industry-fill", action="store_true")
p.add_argument("--cleanup", action="store_true")
a = p.parse_args()
dest = Path(__file__).resolve().parent
root = "/home/wenjie/hdd-store/outputs/sirui/signal-horizon-decay/signal-followup-20261029-r01"
names = ["n2.json", "n2-summary.csv", "n2-signs.csv", "full-market-states.csv", "n2-guard.json"]
if a.variant:
    names += [a.variant + suffix for suffix in (".json", "-summary.csv", "-coefficients.csv", "-coefficients-daily.csv",
        "-regression-daily.csv", "-k5.json", "-price-inputs.json", "-guard.json")]
if a.checks:
    names += ["k6.json", "checks-guard.json"]
if a.industry:
    names += ["industry-guard.json", "industry-r02-guard.json", "industry-r03-guard.json"]
if a.coverage_probe:
    names += ["industry-coverage-probe.json", "industry-probe-guard.json"]
if a.industry_fill:
    names += ["industry-fill-guard.json"]
if a.cleanup:
    names += ["cleanup-prepared.json", "final-audit.json"]
aliases = {"industry-guard.json": "industry-entry-guard.json", "industry-r02-guard.json": "industry-adapter-guard.json",
           "industry-r03-guard.json": "industry-guard.json"}
specs = [dict(file=aliases.get(name, name), source=root + "/" + name, guard=name.endswith("-guard.json")) for name in names]
if a.industry:
    industry = "/home/wenjie/hdd-store/outputs/sirui/published/rqdata-industry/signal-industry-20261029-r01/"
    specs += [dict(file="industry-"+name, source=industry+name, guard=False) for name in ("manifest.json", "codes.json")]
program = "specs = " + repr(specs) + "\n" + '''
from pathlib import Path
import base64,hashlib,json
records=[]
for item in specs:
 path=Path(item['source']); data=path.read_bytes()
 if item['guard'] and not data.lstrip().startswith(b'{'):
  pointer=data.decode('utf-8').strip()
  assert pointer.startswith('/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard/')
  records.append(dict(file=item['file'].replace('.json','-pointer.txt'),source=str(path),data=base64.b64encode(data).decode(),sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
  path=Path(pointer);data=path.read_bytes()
 sha=hashlib.sha256(path.read_bytes()).hexdigest()
 assert sha==hashlib.sha256(data).hexdigest(),str(path)
 records.append(dict(file=item['file'],source=str(path),data=base64.b64encode(data).decode(),sha256=sha))
print(json.dumps(records,ensure_ascii=True))
'''
r = subprocess.run(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie", "/usr/bin/python3.14 -"],
                   input=program.encode("utf-8"), capture_output=True, check=True)
if not r.stdout:
    raise RuntimeError("empty SSH readback response")
records = json.loads(r.stdout)
summary = []
for item in records:
    data = base64.b64decode(item.pop("data"), validate=True)
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError("source/readback SHA mismatch: " + item["file"])
    if item["file"] == "industry-manifest.json":
        packed = gzip.compress(data, mtime=0)
        assert gzip.decompress(packed) == data
        item["file"] += ".gz"
        (dest / item["file"]).write_bytes(packed)
        summary.append(dict(**item, bytes=len(packed), uncompressed_bytes=len(data),
                            stored_sha256=hashlib.sha256(packed).hexdigest(), storage_format="gzip"))
    else:
        (dest / item["file"]).write_bytes(data)
        summary.append(dict(**item, bytes=len(data)))
receipt = dest / ("readback-" + (a.variant or "n2") + ("-checks" if a.checks else "") + ".json")
receipt.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(dict(files=len(summary), bytes=sum(x["bytes"] for x in summary), verified=True)))
