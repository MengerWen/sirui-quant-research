"""回读本任务的小型汇总与 guard 凭证，并逐文件核对传输 SHA。"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess


FILES = ("k1-first-round.json", "k1.json", "k1-minute-clock.csv", "k1-unit-daily.csv", "k1-price-range.json",
         "k2.json", "k2-daily.csv", "k3.json", "analysis.json", "summary.csv", "stock_groups.csv",
         "market_states.csv", "state_values.csv", "periods.csv", "price_coverage.csv", "diagnostics.json",
         "cleanup-prepared-r02.json", "cleanup-receipt-r02.json")
PHASES = ("k1-d9", "publish", "k2", "k3", "analyze")


def main():
    remote = """
import base64,hashlib,json
from pathlib import Path
root=Path('/home/wenjie/hdd-store/outputs/sirui/signal-horizon-decay/rq1m-szse-signal-20261029-r01')
files=FILES
phases=PHASES
records={}
def record(name,path):
    data=path.read_bytes()
    if len(data)>5*1024*1024:
        raise ValueError('summary exceeds the evidence budget')
    records[name]=dict(source=str(path),bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),
                       data=base64.b64encode(data).decode('ascii'))
for name in files:
    if (root/name).is_file():
        record(name,root/name)
for phase in phases:
    pointer=root/(phase+'-guard.path')
    if pointer.is_file():
        path=Path(pointer.read_text().strip())
        if path.parent!=Path('/home/wenjie/hdd-store/outputs/sirui/algobench/reports/guard'):
            raise ValueError('unexpected guard provenance')
        record(phase+'-guard.json',path)
print(json.dumps(records))
""".replace("files=FILES", "files=" + repr(FILES)).replace("phases=PHASES", "phases=" + repr(PHASES))
    process = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "RequestTTY=no", "sirui-server-wenjie", "python3 -"],
                             input=remote, capture_output=True, text=True, encoding="utf-8", check=True, timeout=120)
    records = json.loads(process.stdout)
    root = Path(__file__).resolve().parent
    inventory = {}
    for name, item in records.items():
        data = base64.b64decode(item.pop("data"), validate=True)
        if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("evidence checksum mismatch: " + name)
        (root / name).write_bytes(data)
        inventory[name] = item
    receipt = dict(retrieved_at=datetime.now(timezone.utc).isoformat(), files=inventory)
    (root / "result-readback.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(dict(files=len(inventory), bytes=sum(x["bytes"] for x in inventory.values()))))


if __name__ == "__main__":
    main()
