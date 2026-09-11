"""Company-only bounded publication concurrency diagnostic with verified cleanup."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import stat
import statistics
import subprocess
import sys
import tempfile
import time

repo = Path('/home/wenjie/src/sirui-quant-research')
sys.path.insert(0, str(repo / '因子/algobench/src'))
from algobench.prescreen_runtime import ObjectPublication, publish_file


class KnownSizePublication(ObjectPublication):
    def upload(self, source, target):
        attributes = f'uid={os.getuid()};gid={os.getgid()};mode={stat.S_IFREG | 0o600}'
        result = subprocess.run([self.executable, 'cp', '--quiet', '--attr', attributes,
            str(source), self.target(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=120)
        if result.returncode:
            raise RuntimeError(f'known-size upload failed with exit {result.returncode}')


root = Path(sys.argv[1]).resolve()
root.relative_to(Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/optimization-audit-20260911').resolve())
root.mkdir(parents=True, exist_ok=False)
record = dict(scope='Synthetic publication concurrency diagnostic; not factor acceptance',
    started_unix=time.time(), source_script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    source_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(), cases=[])
try:
    with tempfile.TemporaryDirectory(prefix='sirui-publication-probe-', dir='/tmp') as scratch:
        source = Path(scratch) / 'source.bin'
        source.write_bytes(os.urandom(8 * 1024**2))
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        for workers in (4, 16, 8):
            modes = [('pipe', ObjectPublication), ('known_size', KnownSizePublication)]
            if workers == 16:
                modes.reverse()
            for name, publisher_type in modes:
                objects = root / f'objects-{name}-{workers}'
                objects.mkdir()
                targets = [objects / f'{i:03d}.bin' for i in range(32)]
                case = dict(mode=name, workers=workers, file_bytes=source.stat().st_size,
                    source_sha256=digest, planned_objects=list(map(str, targets)), completed=[])
                record['cases'].append(case)
                (root / 'result.json').write_text(json.dumps(record, indent=2))
                publisher = publisher_type('/home/wenjie/hdd-store', 'quota/wenjie')
                def publish(target):
                    timings = {}
                    started = time.perf_counter()
                    actual = publish_file(source, target, prepare_parent=False, timings=timings,
                        object_publication=publisher)
                    assert actual == digest
                    info = target.stat()
                    assert info.st_uid == os.getuid() and info.st_gid == os.getgid()
                    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == source.stat().st_size
                    row = dict(path=str(target), seconds=time.perf_counter()-started, timings=timings,
                        sha256=actual, metadata_verified=True, cleanup='pending')
                    removed = subprocess.run(['mc', 'rm', '--force', publisher.target(target)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
                    assert removed.returncode == 0
                    absent = subprocess.run(['mc', 'stat', publisher.target(target)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
                    assert absent.returncode != 0
                    row['cleanup'] = 'removed_and_absence_verified'
                    return row
                started = time.perf_counter()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(publish, target) for target in targets]
                    for future in as_completed(futures):
                        case['completed'].append(future.result())
                case.update(seconds_including_cleanup=time.perf_counter()-started,
                    upload_seconds_median=statistics.median(row['timings']['copy_seconds'] for row in case['completed']),
                    upload_seconds_max=max(row['timings']['copy_seconds'] for row in case['completed']), passed=True)
                (root / 'result.json').write_text(json.dumps(record, indent=2))
    record['passed'] = True
finally:
    record['completed_unix'] = time.time()
    (root / 'result.json').write_text(json.dumps(record, indent=2))
    print(json.dumps({**record, 'cases': [{key:value for key,value in row.items()
        if key not in ('planned_objects', 'completed')} for row in record['cases']]}), flush=True)
