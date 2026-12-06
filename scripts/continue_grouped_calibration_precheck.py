"""Continue an authorized precheck through guarded full analysis.

Run on the local development host. Ricequant runs as a foreground SSH child;
Analysis-only continuation reuses verified inputs with a benchmarked implementation.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
HOST = "sirui-server-wangly"
CHECKOUT = "/home/wangly/src/sirui-quant-research"
DATE_PATH = "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt"
CONFIG = "因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml"
GATES = ("normal_passed", "extreme_passed", "l2_extrapolation_passed",
         "rq_extrapolation_passed", "analysis_extrapolation_passed", "canary_correctness_passed")


def require_guard(guard, revision):
    if guard.get("exit_code") != 0 or guard.get("sentinel_exit_code") != 0 or guard.get("git_revision") != revision:
        raise ValueError("guard exit or revision failed")
    if guard.get("memory_max") != "100G" or guard.get("killed_by_guard") or guard.get("guard_error"):
        raise ValueError("guard resource or termination check failed")
    if guard.get("termination_reason") or guard.get("watchdog", {}).get("triggered"):
        raise ValueError("guard watchdog or termination failed")
    for key in ("scope", "parent_slice"):
        events = guard[key]["events_delta"]
        if any(events.get(name, 0) for name in ("oom", "oom_kill", "oom_group_kill")):
            raise ValueError("guard OOM evidence failed")


def require_rq(manifest, dates, mapping):
    if manifest.get("status") != "complete" or manifest.get("date_count") != len(dates):
        raise ValueError("RQ full-date manifest is incomplete")
    rows = manifest["dates"]
    if [row["date"] for row in rows] != dates:
        raise ValueError("RQ dates differ from frozen dates")
    if (manifest.get("model"), manifest.get("industry_mapping"), manifest.get("market")) != ("v2trd", "sws_2021", "cn"):
        raise ValueError("RQ frozen model failed")
    expected = {"get_factor_exposure", "get_descriptor_exposure", "get_specific_risk", "get_stock_beta"}
    for row in rows:
        if row["t1"] != mapping[row["date"]] or len(row["queries"]) != 4 or {q["api"] for q in row["queries"]} != expected:
            raise ValueError("RQ t-1 or API coverage failed")
        for query in row["queries"]:
            if query["date_verified"] is not True or query["request_date"] != row["t1"]:
                raise ValueError("RQ request date failed")
            if query["returned_dates"] != [row["t1"]]:
                raise ValueError("RQ returned date failed")


def require_full_result(result, dates, revision):
    if result.get("status") != "awaiting_acceptance":
        raise ValueError("analysis completion receipt failed")
    if result.get("revision") != revision or result.get("completed_dates") != dates:
        raise ValueError("analysis revision or dates failed")
    if result.get("date_count") != len(dates) or result.get("expected_date_count") != len(dates):
        raise ValueError("analysis date count failed")
    for name in ("l2_complete", "timing_gate", "counts_conserved", "rq_dates_verified",
                 "unique_keys", "forbidden_fields_absent", "required_dates"):
        if result.get("checks", {}).get(name) is not True:
            raise ValueError("analysis acceptance failed: " + name)
    if len(result.get("tables", [])) != 21:
        raise ValueError("analysis table inventory failed")


class Controller:
    def __init__(self, args):
        self.args = args
        self.run_root = args.run_root.rstrip("/")
        parts = PurePosixPath(self.run_root).parts
        if not self.run_root.startswith("/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/") or ".." in parts:
            raise ValueError("unexpected run root")
        self.state = {"run_root": self.run_root, "revision": args.revision, "pid": os.getpid()}
        self.process_exits = {}
        self.checkout_revision = args.checkout_revision or args.revision
        self.remote_prefix = (f"set -euo pipefail\ncd {shlex.quote(CHECKOUT)}\nsource scripts/server-env.sh\n"
                              f"test \"$(git rev-parse HEAD)\" = {shlex.quote(self.checkout_revision)}\n"
                              "test \"$(git branch --show-current)\" = main\n"
                              "test -z \"$(git status --porcelain=v1 --untracked-files=all)\"\n")

    def record(self, stage, **values):
        self.state.update(stage=stage, updated_at=datetime.now(timezone.utc).isoformat(), **values)
        temporary = self.args.state.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.args.state)
        print(json.dumps(self.state, ensure_ascii=False), flush=True)

    def remote(self, command):
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", HOST, "tr -d '\\r' | bash -s"],
                                input=self.remote_prefix + command, text=True, encoding="utf-8", capture_output=True)
        if result.returncode:
            raise RuntimeError("remote command failed: " + result.stderr[-2000:])
        return result.stdout

    def python(self, code):
        return self.remote("python - <<'PRECHECK_AUDIT'\n" + code + "\nPRECHECK_AUDIT\n")

    def read_json(self, path):
        return json.loads(self.remote("cat -- " + shlex.quote(self.run_root + "/" + path)))

    def write_json(self, path, value):
        destination = self.run_root + "/" + path
        payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        self.remote("test ! -e " + shlex.quote(self.run_root + "/SEALED.json") + "\n"
                    + "cat > " + shlex.quote(destination) + " <<'PRECHECK_METADATA'\n" + payload + "PRECHECK_METADATA\n")

    def snapshot(self, pid, guard_path, stage):
        return json.loads(self.python(f"""
import json,os
from pathlib import Path
r=Path({self.run_root!r}); p=Path('/proc/{pid}')
try:
    command=p.joinpath('cmdline').read_bytes().replace(b'\\x00',b' ').decode(errors='replace')
    expected=str(r/({self.args.l2_launcher!r} if {stage!r}=='l2' else 'launcher-'+{stage!r}+'.sh'))
    alive=expected in command and p.joinpath('stat').read_text().rsplit(')',1)[1].split()[0] != 'Z'
except FileNotFoundError: alive=False
guard=r/{guard_path!r}
progress=r/'progress.json'
tasks=[]
for q in Path('/proc').iterdir():
    if not q.name.isdigit(): continue
    try:
        if q.stat().st_uid != os.getuid(): continue
        cmd=q.joinpath('cmdline').read_bytes().replace(b'\\x00',b' ').decode(errors='replace')
        if str(r) in cmd and any(x in cmd for x in ('run_guarded.py','run_grouped_calibration_precheck','build_grouped_calibration_precheck')):
            stat=q.joinpath('stat').read_text().rsplit(')',1)[1].split()
            if stat[0] != 'Z': tasks.append({{'pid':int(q.name),'cpu_ticks':int(stat[11])+int(stat[12]),'rss_pages':int(stat[21])}})
    except (FileNotFoundError, ProcessLookupError): pass
out={{'launcher_alive':alive,'tasks':tasks}}
for key,path in [('progress',progress),('guard',guard)]:
    if path.exists():
        try: out[key]=json.loads(path.read_text())
        except (json.JSONDecodeError,FileNotFoundError): out[key+'_being_written']=True
log=r/'performance'/('remaining-formal.log' if {stage!r}=='l2' else {stage!r}+'-formal.log')
if log.exists():
    with log.open('rb') as f:
        f.seek(max(0,log.stat().st_size-4096)); out['log_tail']=f.read().decode(errors='replace').splitlines()[-4:]
try:
    lines=p.joinpath('cgroup').read_text().splitlines()
    cg=next((x.split(':',2)[2] for x in lines if x.startswith('0::')),None)
    events=Path('/sys/fs/cgroup'+cg)/'memory.events' if cg else None
    if events and events.exists(): out['memory_events']=dict((k,int(v)) for k,v in (x.split() for x in events.read_text().splitlines()))
except FileNotFoundError: pass
print(json.dumps(out))
"""))

    def wait_guard(self, stage, pid, guard_path):
        while True:
            value = self.snapshot(pid, guard_path, stage)
            self.record(stage, snapshot=value)
            if not value["launcher_alive"]:
                guard = value.get("guard")
                if not guard:
                    raise RuntimeError("launcher exited without final guard evidence")
                require_guard(guard, self.checkout_revision)
                expected_name = "gc-remaining-" if stage == "l2" else "gc-" + stage + "-"
                if not guard["name"].startswith(expected_name):
                    raise ValueError("guard evidence belongs to another phase")
                if value["tasks"]:
                    raise RuntimeError("completed guard still has task processes")
                self.process_exits[stage] = value
                self.write_json("performance/process-exit-checks.json", self.process_exits)
                return guard
            time.sleep(self.args.poll_seconds)

    def launch_guard(self, stage, business):
        r = shlex.quote(self.run_root)
        launcher = self.run_root + "/launcher-" + stage + ".sh"
        guard = "performance/" + stage + "-guard.json"
        pointer = self.run_root + "/performance/" + stage + "-guard.pointer"
        log = self.run_root + "/performance/" + stage + "-formal.log"
        env = self.manifest["runtime"]
        prefix = self.remote_prefix + f"export PYTHONPYCACHEPREFIX={shlex.quote(env['PYTHONPYCACHEPREFIX'])}\n"
        prefix += "export SIRUI_PRECHECK_ANALYSIS_WORKERS=16 SIRUI_PRECHECK_FIT_WORKERS=16\n"
        if getattr(self.args, "start_phase", "l2") == "analysis":
            prefix += ("export SIRUI_PRECHECK_FIT_SOLVER=" + shlex.quote(self.execution["fit_solver"])
                       + " SIRUI_PRECHECK_MECHANISM_SOLVER=" + shlex.quote(self.execution["mechanism_solver"]) + "\n")
        script = prefix + (f"python scripts/run_guarded.py --name gc-{stage}-{self.args.revision[:8]} --memory-max 100G "
                          f"--manifest-pointer --manifest-out {shlex.quote(pointer)} --log {shlex.quote(log)} --lock-name heavy_task "
                          f"--watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path {r}/progress.json "
                          f"--watchdog-cpu-progress -- {business}\n"
                          f"cp \"$(cat {shlex.quote(pointer)})\" {r}/{guard}\n")
        self.remote(f"test ! -e {r}/SEALED.json\ntest ! -e {shlex.quote(log)}\n"
                    f"cat > {shlex.quote(launcher)} <<'PRECHECK_LAUNCHER'\n{script}PRECHECK_LAUNCHER\n"
                    f"bash -n {shlex.quote(launcher)}\nnohup bash {shlex.quote(launcher)} > {r}/launcher-{stage}.log 2>&1 < /dev/null &\n"
                    f"printf '%s\\n' \"$!\" > {r}/launcher-{stage}.pid\ncat {r}/launcher-{stage}.pid\n")
        pid = int(self.remote(f"cat {r}/launcher-{stage}.pid"))
        receipt = self.wait_guard(stage, pid, guard)
        self.add_stage(stage, receipt["argv"], receipt, guard)
        return receipt

    def add_stage(self, stage, command, guard=None, guard_path=None, **timings):
        row = dict(stage=stage, command=command, **timings)
        if guard is not None:
            row.update(guard_manifest=self.run_root + "/" + guard_path,
                       wall_seconds=guard["resource_usage"]["wall_seconds"], resource_usage=guard["resource_usage"])
        self.manifest["stages"].append(row)
        self.manifest["status"] = stage + "_complete"
        self.write_json("run_manifest.json", self.manifest)

    def validate_l2(self):
        return json.loads(self.python(f"""
import hashlib,json,sys
from pathlib import Path
import pandas as pd
sys.path.insert(0,str(Path.cwd()/'因子/algobench/src'))
sys.path.insert(0,str(Path.cwd()/'scripts'))
from algobench.grouped_calibration_precheck import validate_l2_counts,previous_dates
from calibrate_kernel_scales import load_full_period_calibration_config
r=Path({self.run_root!r}); m=json.loads((r/'run_manifest.json').read_text())
perf=json.loads((r/'performance/l2_stage.json').read_text())
gate=json.loads((r/'performance/timing_gate.json').read_text())
assert perf['revision']==m['revision'] and perf['runtime']==gate['runtime']
assert sorted(x['date'] for x in perf['days'])==m['selected_dates']
calibration=load_full_period_calibration_config('因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml')
assert hashlib.sha256(Path({CONFIG!r}).read_bytes()).hexdigest()==m['config_sha256']
assert m['selected_dates']==Path({DATE_PATH!r}).read_text().splitlines()
assert hashlib.sha256(Path({DATE_PATH!r}).read_bytes()).hexdigest()==m['date_sha256']
counts=[]
for d in m['selected_dates']:
    receipt=json.loads((r/f'l2/completed_dates/date={{d}}.json').read_text())
    assert receipt['status']=='complete' and receipt['revision']==m['revision']
    assert receipt['config_hash']==calibration.config_hash and receipt['candidate_retention_policy']=='none'
    for key,pathkey in [('summary_sha256','summary_path'),('date_median_sha256','date_median_path')]:
        assert hashlib.sha256(Path(receipt[pathkey]).read_bytes()).hexdigest()==receipt[key]
    f=pd.read_parquet(receipt['summary_path']); validate_l2_counts(f)
    assert len(f)==receipt['stock_day_count'] and not f.duplicated(['date','code']).any()
    assert set(f.date)=={{d}}
    counts.append(len(f))
calendar=pd.read_parquet(r/'inputs/instruments/calendar.parquet').date.astype(str).tolist()
snapshot=json.loads((r/'inputs/instruments/manifest.json').read_text())
for name,key in [('calendar.parquet','calendar_sha256'),('instruments.parquet','snapshot_sha256')]:
    assert hashlib.sha256((r/'inputs/instruments'/name).read_bytes()).hexdigest()==snapshot[key]
bars=json.loads((r/'inputs/daily_bar/manifest.json').read_text())
for name,digest in bars.items():
    assert hashlib.sha256((r/'inputs/daily_bar'/name).read_bytes()).hexdigest()==digest
print(json.dumps({{'dates':m['selected_dates'],'stock_days':sum(counts),'mapping':previous_dates(m['selected_dates'],calendar),'l2_config_hash':calibration.config_hash}}))
"""))

    def fetch_rq(self, dates):
        if not os.environ.get("RQDATAC_CONF"):
            raise RuntimeError("local RQDATAC_CONF is unavailable")
        command = [sys.executable, str(ROOT / "scripts/fetch_grouped_calibration_precheck_rqdata.py"),
                   "--ssh", "--run-root", self.run_root, "--calendar", self.run_root + "/inputs/instruments/calendar.parquet",
                   "--pycache-prefix", self.manifest["runtime"]["PYTHONPYCACHEPREFIX"], "--days", *dates]
        log = self.args.state.with_name(self.args.state.stem + "-rq-transport.log")
        started = time.perf_counter()
        with log.open("wb") as sink:
            child = subprocess.Popen(command, cwd=ROOT, stdout=sink, stderr=sink)
            while child.poll() is None:
                try:
                    snapshot = self.read_json("inputs/rq/rq_fetch_manifest.json")
                    self.record("rq", rq_child_pid=child.pid, rq_completed=len(snapshot.get("dates", [])))
                except (RuntimeError, json.JSONDecodeError):
                    self.record("rq", rq_child_pid=child.pid, monitoring="SSH unavailable; foreground fetch remains attached")
                time.sleep(self.args.poll_seconds)
        if child.returncode:
            raise RuntimeError("foreground RQ fetch failed; sanitized transport receipt: " + str(log))
        self.record("rq_complete", rq_wall_seconds=time.perf_counter() - started)
        receipt = self.read_json("inputs/rq/rq_fetch_manifest.json")
        self.add_stage("rq_full", command, business_seconds=receipt["seconds"], transport_seconds=self.state["rq_wall_seconds"],
                       credential_transport=receipt["credential_transport"])
        return receipt

    def run(self):
        self.args.state.parent.mkdir(parents=True, exist_ok=True)
        self.manifest = self.read_json("run_manifest.json")
        if getattr(self.args, "start_phase", "l2") == "analysis":
            self.run_analysis_only()
            return
        execution = json.loads(self.python(
            "import json,sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path.cwd()/'scripts'))\n"
            "from _grouped_calibration_execution import require_execution_checkout\n"
            + f"print(json.dumps(require_execution_checkout({CHECKOUT!r}, {self.args.revision!r}, {self.checkout_revision!r})))"))
        self.manifest.update(checkout_revision=self.checkout_revision, execution_mode="serial",
                             scientific_execution_identity=execution)
        self.remote_prefix += "export PYTHONPYCACHEPREFIX=" + shlex.quote(self.manifest["runtime"]["PYTHONPYCACHEPREFIX"]) + "\n"
        gate = self.read_json("performance/timing_gate.json")
        if self.manifest["revision"] != self.args.revision or len(self.manifest["selected_dates"]) != 601:
            raise ValueError("authorized full601 manifest failed")
        if gate.get("revision") != self.args.revision or any(gate.get(k) is not True for k in GATES):
            raise ValueError("timing gates failed")
        if gate.get("timing_decision") != "researcher_authorized":
            raise ValueError("researcher timing authorization is unavailable")
        self.record("l2", controller_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        guard = self.wait_guard("l2", self.args.l2_pid, self.args.l2_guard)
        self.add_stage("remaining_l2", guard["argv"], guard, self.args.l2_guard)
        for name in ("normal", "extreme"):
            require_guard(self.read_json(f"performance/{name}-guard.json"), self.args.revision)
        l2 = self.validate_l2()
        self.write_json("performance/full-l2-acceptance.json", l2)
        rq = self.fetch_rq(l2["dates"])
        require_rq(rq, l2["dates"], l2["mapping"])
        self.python(f"""
import hashlib,json
from pathlib import Path
r=Path({self.run_root!r}); m=json.loads((r/'inputs/rq/rq_fetch_manifest.json').read_text())
for row in m['dates']:
    assert hashlib.sha256((r/'inputs/rq'/('date='+row['t1'])/'normalized.parquet').read_bytes()).hexdigest()==row['normalized_sha256']
    for q in row['queries']:
        assert hashlib.sha256(Path(q['path']).read_bytes()).hexdigest()==q['sha256']
""")
        days = " ".join(l2["dates"])
        panel_guard = self.launch_guard("panel-full", "python scripts/build_grouped_calibration_precheck_panel.py --run-root "
                                        + shlex.quote(self.run_root) + " --days " + days)
        panel = self.read_json("panel/manifest.json")
        if panel["date_count"] != 601 or panel["stock_days"] != l2["stock_days"] or not all(panel["validations"].values()):
            raise ValueError("full panel validation failed")
        acceptance = dict(l2_complete=True, timing_gate=True, counts_conserved=True, rq_dates_verified=True, guard_success=False)
        self.write_json("performance/full-analysis-acceptance.json", acceptance)
        analysis_guard = self.launch_guard("analysis-full", "python scripts/run_grouped_calibration_precheck_analysis.py --run-root "
                                          + shlex.quote(self.run_root) + " --config " + shlex.quote(CONFIG)
                                          + " --revision " + self.args.revision + " --acceptance "
                                          + shlex.quote(self.run_root + "/performance/full-analysis-acceptance.json"))
        result = self.read_json("RESULT.json")
        require_full_result(result, l2["dates"], self.args.revision)
        if result["stock_days"] != l2["stock_days"]:
            raise ValueError("analysis stock-day count failed")
        if result["config_sha256"] != self.manifest["config_sha256"]:
            raise ValueError("analysis configuration hash failed")
        self.remote("test ! -e " + shlex.quote(self.run_root + "/SEALED.json") + "\n"
                    + "test \"$(find " + shlex.quote(self.run_root + "/tables") + " -maxdepth 1 -name '*.parquet' | wc -l)\" = 21\n"
                    + "test \"$(find " + shlex.quote(self.run_root + "/tables") + " -maxdepth 1 -name '*.csv' | wc -l)\" = 21\n"
                    + "test \"$(find " + shlex.quote(self.run_root + "/plots") + " -maxdepth 1 -name '*.png' | wc -l)\" = 9\n")
        result["checks"]["guard_success"] = True
        result["status"] = "complete"
        result["full_calculation_started"] = True
        result["guard_manifests"] = ["performance/normal-guard.json", "performance/extreme-guard.json", self.args.l2_guard,
                                     "performance/panel-full-guard.json", "performance/analysis-full-guard.json"]
        result["checkout_revision"] = self.checkout_revision
        result["execution_mode"] = "serial"
        result["actual_timing"] = {"remaining_l2_guard_seconds": guard["resource_usage"]["wall_seconds"],
                                   "rq_seconds": rq["seconds"], "rq_initialization_seconds": rq["initialization_seconds"],
                                   "panel_guard_seconds": panel_guard["resource_usage"]["wall_seconds"],
                                   "analysis_guard_seconds": analysis_guard["resource_usage"]["wall_seconds"]}
        self.write_json("RESULT.json", result)
        self.manifest.update(status="complete", completed_date_count=601, actual_timing=result["actual_timing"],
                             local_controller=self.state["controller_sha256"])
        self.write_json("run_manifest.json", self.manifest)
        self.record("computation_complete", evidence_sealed=False, report_and_delivery_pending=True)

    def run_analysis_only(self):
        """复用完整取数和面板回执，只启动已获授权的分析阶段。"""
        self.record("analysis_preflight", controller_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        benchmark = self.read_json(self.args.analysis_benchmark)
        benchmark_guard = self.read_json(self.args.benchmark_guard)
        require_guard(benchmark_guard, benchmark["checkout_revision"])
        expected_output = self.run_root + "/" + self.args.analysis_benchmark.rsplit("/", 1)[0]
        if "scripts/benchmark_grouped_calibration_analysis.py" not in benchmark_guard["argv"]:
            raise ValueError("analysis benchmark guard command failed")
        if expected_output not in benchmark_guard["argv"]:
            raise ValueError("analysis benchmark guard output failed")
        for option, expected in (("--revision", self.args.revision), ("--run-root", self.run_root),
                                 ("--fit-solver", benchmark["fit_solver"]),
                                 ("--mechanism-solver", benchmark["mechanism_solver"])):
            argv = benchmark_guard["argv"]
            if option not in argv or argv[argv.index(option) + 1] != expected:
                raise ValueError("analysis benchmark guard identity failed: " + option)
        self.execution = json.loads(self.python(
            "import json,sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path.cwd()/'scripts'))\n"
            "from _grouped_calibration_execution import require_analysis_checkout\n"
            + f"print(json.dumps(require_analysis_checkout({CHECKOUT!r}, {self.args.revision!r}, "
            + f"{self.checkout_revision!r}, {benchmark!r})))"))
        m = self.manifest
        if m["revision"] != self.args.revision or len(m["selected_dates"]) != 601:
            raise ValueError("authorized full601 manifest failed")
        gate = self.read_json("performance/timing_gate.json")
        if (gate.get("revision") != self.args.revision or any(gate.get(k) is not True for k in GATES)
                or gate.get("timing_decision") != "researcher_authorized"):
            raise ValueError("researcher timing gates failed")
        for name in ("normal", "extreme"):
            require_guard(self.read_json(f"performance/{name}-guard.json"), self.args.revision)
        input_revision = m.get("input_checkout_revision", m["checkout_revision"])
        l2_guard = self.read_json(self.args.l2_guard)
        panel_guard = self.read_json("performance/panel-full-guard.json")
        require_guard(l2_guard, input_revision)
        require_guard(panel_guard, input_revision)
        l2 = self.read_json("performance/full-l2-acceptance.json")
        panel = self.read_json("panel/manifest.json")
        if (l2["dates"] != m["selected_dates"] or panel["date_count"] != 601
                or panel["stock_days"] != l2["stock_days"] or not all(panel["validations"].values())
                or benchmark["config_sha256"] != m["config_sha256"]):
            raise ValueError("reusable full-panel receipts failed")
        rq = self.read_json("inputs/rq/rq_fetch_manifest.json")
        require_rq(rq, l2["dates"], l2["mapping"])
        self.python(f"""
import hashlib,json
from pathlib import Path
import pyarrow.parquet as pq
r=Path({self.run_root!r}); m=json.loads((r/'run_manifest.json').read_text())
p=json.loads((r/'panel/manifest.json').read_text())
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(8*1024*1024),b''): h.update(block)
    return h.hexdigest()
assert digest(r/'panel/precheck_panel.parquet')==p['sha256']
assert pq.read_metadata(r/'panel/precheck_panel.parquet').num_rows==p['stock_days']
assert digest(Path({CONFIG!r}))==m['config_sha256']
assert digest(Path({DATE_PATH!r}))==m['date_sha256']
assert Path({DATE_PATH!r}).read_text().splitlines()==m['selected_dates']
perf=json.loads((r/'performance/l2_stage.json').read_text())
assert perf['revision']==m['revision'] and sorted(x['date'] for x in perf['days'])==m['selected_dates']
for row in perf['days']:
    path=r/'l2/completed_dates'/('date='+row['date']+'.json')
    assert digest(path)==row['receipt_sha256']
    receipt=json.loads(path.read_text())
    assert receipt['status']=='complete' and receipt['revision']==m['revision']
    assert receipt['config_hash']=={l2['l2_config_hash']!r} and receipt['candidate_retention_policy']=='none'
print(json.dumps({{'panel_sha256':p['sha256'],'stock_days':p['stock_days'],'dates':p['date_count']}}))
""")
        m.setdefault("input_checkout_revision", input_revision)
        m.setdefault("input_execution_identity", m.get("scientific_execution_identity"))
        m.update(checkout_revision=self.checkout_revision, analysis_execution_identity=self.execution)
        self.write_json("run_manifest.json", m)
        acceptance_path = "performance/" + self.args.analysis_stage + "-acceptance.json"
        acceptance = dict(l2_complete=True, timing_gate=True, counts_conserved=True,
                          rq_dates_verified=True, guard_success=False)
        self.write_json(acceptance_path, acceptance)
        self.write_json("RESUMED.json", dict(status="analysis_resumed", revision=self.args.revision,
                        checkout_revision=self.checkout_revision, benchmark=self.args.analysis_benchmark,
                        reused_inputs=["l2", "rq", "panel"], resumed_checkpoints=self.args.resume_checkpoints,
                        updated_at=datetime.now(timezone.utc).isoformat()))
        command = ("python scripts/run_grouped_calibration_precheck_analysis.py --run-root "
                   + shlex.quote(self.run_root) + " --config " + shlex.quote(CONFIG)
                   + " --revision " + self.args.revision + " --acceptance "
                   + shlex.quote(self.run_root + "/" + acceptance_path))
        if self.args.resume_checkpoints:
            command += " --resume-checkpoints"
        analysis_guard = self.launch_guard(self.args.analysis_stage, command)
        result = self.read_json("RESULT.json")
        require_full_result(result, l2["dates"], self.args.revision)
        if result["stock_days"] != l2["stock_days"] or result["config_sha256"] != m["config_sha256"]:
            raise ValueError("analysis input identity failed")
        self.python(f"""
from pathlib import Path
r=Path({self.run_root!r})
assert not (r/'SEALED.json').exists()
assert len(list((r/'tables').glob('*.parquet')))==21
assert len(list((r/'tables').glob('*.csv')))==21
assert len(list((r/'plots').glob('*.png')))==9
""")
        result["checks"]["guard_success"] = True
        result.update(status="complete", full_calculation_started=True, checkout_revision=self.checkout_revision,
                      execution_mode="analysis_only", analysis_execution_identity=self.execution,
                      guard_manifests=["performance/normal-guard.json", "performance/extreme-guard.json",
                                       self.args.l2_guard, "performance/panel-full-guard.json",
                                       "performance/" + self.args.analysis_stage + "-guard.json"],
                      actual_timing=dict(remaining_l2_guard_seconds=l2_guard["resource_usage"]["wall_seconds"],
                                         rq_seconds=rq["seconds"], rq_initialization_seconds=rq["initialization_seconds"],
                                         panel_guard_seconds=panel_guard["resource_usage"]["wall_seconds"],
                                         analysis_guard_seconds=analysis_guard["resource_usage"]["wall_seconds"]))
        self.write_json("RESULT.json", result)
        m.update(status="complete", completed_date_count=601, actual_timing=result["actual_timing"],
                 local_controller=self.state["controller_sha256"])
        self.write_json("run_manifest.json", m)
        self.record("computation_complete", evidence_sealed=False, report_and_delivery_pending=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--checkout-revision")
    parser.add_argument("--start-phase", choices=["l2", "analysis"], default="l2")
    parser.add_argument("--l2-pid", type=int)
    parser.add_argument("--l2-launcher", default="launcher-remaining.sh")
    parser.add_argument("--l2-guard", default="guard_manifest.json")
    parser.add_argument("--analysis-benchmark")
    parser.add_argument("--benchmark-guard")
    parser.add_argument("--analysis-stage", default="analysis-optimized")
    parser.add_argument("--resume-checkpoints", action="store_true")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--poll-seconds", type=int, default=40, choices=range(30, 51))
    args = parser.parse_args()
    if args.start_phase == "l2" and args.l2_pid is None:
        parser.error("--l2-pid is required for L2 continuation")
    if args.start_phase == "analysis" and not (args.analysis_benchmark and args.benchmark_guard):
        parser.error("analysis continuation requires benchmark and guard receipts")
    for value in (args.analysis_benchmark, args.benchmark_guard, args.l2_guard):
        if value and (PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts):
            parser.error("receipt paths must be relative to the run root")
    if any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in args.analysis_stage) or not args.analysis_stage:
        parser.error("--analysis-stage must be a lowercase stage name")
    lock = args.state.with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("x", encoding="utf-8") as sink:
        sink.write(str(os.getpid()))
    controller = Controller(args)
    try:
        controller.run()
    except Exception as exc:
        controller.record("failed", exception_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        lock.unlink()


if __name__ == "__main__":
    main()
