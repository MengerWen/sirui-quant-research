"""将本任务的操作脚本按 LF 通过 SSH stdin 发送，不分发业务源码。"""
import argparse
from pathlib import Path
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("script", type=Path)
p.add_argument("--log", type=Path)
a = p.parse_args()
script = a.script.read_text(encoding="utf-8-sig").replace("\r", "")
r = subprocess.run(["ssh", "-o", "BatchMode=yes", "sirui-server-wenjie", "bash -s"],
                   input=script.encode("utf-8"), capture_output=True)
output = (r.stdout + r.stderr).decode("utf-8", errors="replace")
if a.log:
    a.log.write_text(output, encoding="utf-8")
print(output, end="")
raise SystemExit(r.returncode)
