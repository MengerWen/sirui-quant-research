"""Build the typed calibration assignment kernel with frozen native flags."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shlex
import subprocess
import _bootstrap
from algobench.formal_pair_native import FROZEN_FLAGS


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def build(root, compiler='g++'):
    source=Path(__file__).resolve().parents[1]/'因子/algobench/native/calibration_assignment.cpp'
    root=Path(root).resolve()
    root.mkdir(parents=True,exist_ok=False)
    library=root/'libalgobench_calibration_assignment.so'
    version=subprocess.check_output([compiler,'--version'],text=True).strip()
    command=[compiler,*FROZEN_FLAGS,'-o',str(library),str(source)]
    result=subprocess.run(command,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    log=root/'BUILD.log'
    log.write_text(shlex.join(command)+'\n'+version+'\n'+result.stdout,encoding='utf-8')
    if result.returncode:
        raise RuntimeError('calibration assignment build failed: '+str(log))
    text=source.read_text(encoding='utf-8')
    notice=root/'THIRD_PARTY_NOTICE.txt'
    begin=text.index('/* Rectangular LAPJVsp')
    notice.write_text(text[begin+3:text.index('*/',begin)].strip()+'\n',encoding='utf-8')
    manifest=dict(schema_version='calibration-assignment-native-build-v1',abi=1,
        source_sha256=sha(source),library=library.name,library_sha256=sha(library),
        compiler_version=version,flags=list(FROZEN_FLAGS),platform=platform.platform(),
        linked_libraries=subprocess.check_output(['ldd',str(library)],text=True).splitlines(),
        build_log_sha256=sha(log),third_party_notices={notice.name:sha(notice)})
    path=root/'BUILD.json'
    path.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    return path


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    args=parser.parse_args()
    print(build(args.output_root))
