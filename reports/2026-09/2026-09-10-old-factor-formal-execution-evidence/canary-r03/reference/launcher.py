from pathlib import Path
import subprocess,json,time,os
root=Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/canary-5dd55f0d-20260422-000001-reference-r03')
command=['python', 'scripts/run_open5m_raw_bank.py', '--config', '/home/wenjie/src/sirui-quant-research/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml', '--runtime-parameters', '/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json', '--output-root', '/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/canary-5dd55f0d-20260422-000001-reference-r03', '--scratch-root', '/home/wenjie/hdd-store/scratch/sirui/old-factor-bank/canary-5dd55f0d-20260422-000001-reference-r03', '--expected-revision', '5dd55f0d3dfa670b78c19e336128d74c5ce8f018', '--date', '2026-04-22', '--diagnostic-stock', '000001', '--local-temp-root', '/home/wenjie/.cache/sirui-f40', '--extract-workers', '1', '--compute-workers', '2', '--compute-queue-depth', '4', '--parser-threads', '2', '--materialized-day-limit', '1']
command.extend(['--execution-variant', 'reference'])
start=time.monotonic()
guard=['python','scripts/run_guarded.py','--name','rawbank-reference-5dd55f0d-r03','--memory-max','100G','--lock-name','heavy_task','--watchdog-timeout','600','--watchdog-check-interval','30','--watchdog-cpu-progress','--watchdog-path',str(root/'progress.json'),'--manifest-out',str(root/'guard_manifest.path'),'--log',str(root/'business.log'),'--',*command]
(root/'launcher_identity.json').write_text(json.dumps({'argv':guard,'pid':os.getpid(),'started_unix':time.time(),'numba_cache_dir':os.environ['NUMBA_CACHE_DIR']},indent=2))
code=subprocess.run(guard).returncode
pointer=root/'guard_manifest.path'
if pointer.exists(): (root/'guard_manifest.json').write_bytes(Path(pointer.read_text().strip()).read_bytes())
(root/'launcher_result.json').write_text(json.dumps({'exit_code':code,'ready_wall_seconds':time.monotonic()-start,'completed_unix':time.time()},indent=2))
if code==0: subprocess.run(['python','scripts/build_open5m_raw_bank_acceptance.py','--run-root',str(root)],check=True,stdout=(root/'acceptance.log').open('w'))
