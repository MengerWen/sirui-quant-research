"""Run the Arrow C++ four-source panel merger on files verified by their receipts."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess

from .formal_factor_resources import SourceFailure

ROOT = Path(__file__).resolve().parents[4]


def _sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


@lru_cache(maxsize=4)
def _identity(path):
    identity = json.loads(subprocess.check_output([str(path),'--identity'],timeout=15))
    native = ROOT/'因子/algobench/native'
    expected = dict(abi=1,source_sha256=_sha(native/'merge_factor_panels.cpp'),
        parquet_header_sha256=_sha(native/'kernel_fit_parquet.hpp'),json_header_sha256=_sha(ROOT/'third_party/nlohmann-json/json.hpp'))
    if not identity.get('arrow_version') or any(identity.get(key) != value for key,value in expected.items()):
        raise ValueError('panel merger source identity differs')
    return {**identity,'binary_sha256':_sha(path)}


def panel_merger():
    mode=os.environ.get('SIRUI_FACTOR_MERGE_ENGINE','auto')
    if mode not in ('auto','native','python'):
        raise ValueError('factor merge engine must be auto, native or python')
    if mode=='python':
        return None
    explicit=os.environ.get('SIRUI_FACTOR_MERGE_BINARY')
    name='merge_factor_panels'+('.exe' if os.name=='nt' else '')
    path=Path(explicit).resolve() if explicit else ROOT/'.local-output/native/bin'/name
    if mode=='auto' and not explicit and not path.exists():
        return None
    return path,_identity(path)


def write_native_panel(build, request, staged, destination):
    with staged.open('xb') as stream:
        proc=subprocess.run([str(build[0])],input=json.dumps(request,ensure_ascii=False).encode(),
                            stdout=stream,stderr=subprocess.PIPE)
    if proc.returncode==3 and os.environ.get('SIRUI_FACTOR_MERGE_ENGINE','auto')=='auto':
        return False
    if proc.returncode:
        raise SourceFailure(proc.stderr.decode('utf-8',errors='replace').strip() or 'native panel merge failed')
    staged.replace(destination)
    return True
