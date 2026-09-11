"""Company-only bounded upload comparison using the existing verified publisher."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import uuid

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
allowed = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/optimization-audit-20260911').resolve()
root.relative_to(allowed)
root.mkdir(parents=True, exist_ok=False)
objects = root / ('objects-' + uuid.uuid4().hex)
objects.mkdir()
record = {'scope': 'synthetic company transport diagnostic, not factor performance acceptance',
    'source_revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(),
    'started_unix': time.time(), 'cases': [], 'source_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
try:
    with tempfile.TemporaryDirectory(prefix='sirui-publication-probe-', dir='/tmp') as scratch:
        for size in (128 * 1024, 8 * 1024**2, 64 * 1024**2):
            source = Path(scratch) / f'{size}.bin'
            source.write_bytes(os.urandom(size))
            for repetition in range(2):
                for mode in (('pipe', ObjectPublication), ('known_size', KnownSizePublication)):
                    target = objects / f'{size}-{repetition}-{mode[0]}.bin'
                    publisher = mode[1]('/home/wenjie/hdd-store', 'quota/wenjie')
                    timings = {}
                    started = time.perf_counter()
                    digest = publish_file(source, target, prepare_parent=False, timings=timings,
                        object_publication=publisher)
                    info = target.stat()
                    assert info.st_uid == os.getuid() and info.st_gid == os.getgid()
                    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == size
                    row = dict(mode=mode[0], repetition=repetition, bytes=size, sha256=digest,
                        seconds=time.perf_counter()-started, timings=timings, metadata_verified=True,
                        object=str(target), cleanup='pending')
                    record['cases'].append(row)
                    (root / 'result.json').write_text(json.dumps(record, indent=2))
                    removed = subprocess.run(['mc', 'rm', '--force', publisher.target(target)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
                    assert removed.returncode == 0
                    absent = subprocess.run(['mc', 'stat', publisher.target(target)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
                    assert absent.returncode != 0
                    row['cleanup'] = 'removed_and_absence_verified'
            source.unlink()
    record['passed'] = True
finally:
    record['completed_unix'] = time.time()
    (root / 'result.json').write_text(json.dumps(record, indent=2))
    print(json.dumps(record), flush=True)
