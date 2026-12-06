"""WSL2 negative-contract probes, generated synthetic rows only; no future dataset."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

work, projection, out = map(Path, sys.argv[1:4])
exe = work / "d5-ledger"
module = Path(__file__).parent
scratch = Path(tempfile.mkdtemp(prefix="negative-contract-tests-", dir=work))


def check(args, success, marker):
    p = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, env={"PATH": "/nonexistent"})
    if bool(p.returncode == 0) != success or marker not in p.stdout + p.stderr:
        raise RuntimeError((args, p.returncode, p.stdout, p.stderr))
    return {"exit_code": p.returncode, "marker": marker}


receipt = {"risk_selftest": check(["--selftest"], True, "synthetic risk tests passed")}
pure = scratch/"pure.cfg"
pure.write_text("synthetic 20000000 morning pre sz 0.95 1 2 0 0 0 0 0 0\n",encoding="ascii")
args = [projection, work, pure, work/"buy.scores", "-", "-", scratch/"must-not-write.csv", 1, "--max-date"]
receipt["reject_max_date_override"] = check([*args, "2099-01-01"], False, "--max-date 2025-09-30")
fake = scratch/"invalid-calendar";fake.mkdir()
(fake/"codes.txt").write_text("000001\n", encoding="ascii")
(fake/"calendar.txt").write_text("2024-07-01\n2099-01-01\n", encoding="ascii")
a=args.copy();a[1]=fake
receipt["reject_out_of_range_calendar_before_projection"] = check([*a,"2025-09-30"], False, "Dev-only W1 calendar violation")
# The adapter/engine rejects a synthetic future row even when the real panel
# has already been clipped. The row is generated, not a real future source.
score=scratch/"fake-score.scores";score.write_text("2099-01-01 XSHE 000001 morning 1\n",encoding="ascii")
if not (work/"capacity-warmup.bin").exists():
    receipt["reject_missing_warmup_default"] = check([*args,"2025-09-30"],False,"Signed capacity warmup missing")
joint = scratch/"joint.cfg"
joint.write_text("synthetic 20000000 morning pre joint 0.95 1 2 0 0 0 0 0 0\n",encoding="ascii")
a=args.copy();a[2]=joint
receipt["reject_unsigned_joint_warmup"] = check([*a,"2025-09-30"],False,"signed same-token SSE June capacity")
a=args.copy();a[3]=score
receipt["reject_out_of_range_native_score"] = check([*a,"2025-09-30","--allow-missing-warmup"],False,"D5 date/code not in signed Dev panel")
quote=scratch/"fake-late-prequote.txt"
quote.write_text("2024-07-01 XSHE 000001 09:34:59 09:35:01 10 10.01 100 100\n",encoding="ascii")
a=args.copy();a[5]=quote
receipt["reject_post_decision_receipt_time"] = check([*a,"2025-09-30","--allow-missing-warmup"],False,"D5 invalid prequote clock/side")
post=scratch/"fake-output.csv";post.write_text("date,arm,capital\n2099-01-01,dummy,1\n",encoding="ascii")
v=runpy.run_path(str(module/"verify.py"))
try:
    list(v["source_lines"](post))
except ValueError as e:
    if "Dev cutoff violation" not in str(e):raise
    receipt["reject_out_of_range_summary_row"]={"exception":"ValueError","marker":"Dev cutoff violation"}
else:raise AssertionError("verifier accepted a synthetic post-cutoff row")
if (scratch/"must-not-write.csv").exists():raise AssertionError("rejected engine input produced output")
(out/"unit-tests.json").write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf-8")
print(json.dumps(receipt,indent=2))
