"""显式构建配对引擎并冻结源码、编译参数及动态库身份。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shlex
import subprocess
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '因子/algobench/src'))
from algobench.formal_pair_native import FROZEN_FLAGS


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def build(source: Path, output_root: Path, compiler='g++', *,
          library_name='libalgobench_pair.so', schema_version='formal-pair-native-build-v1', additional_sources=()):
    source = source.resolve(strict=True)
    dependencies = tuple(path.resolve(strict=True) for path in additional_sources)
    output_root = output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    library = output_root / library_name
    compiler_version = subprocess.check_output([compiler, '--version'], text=True).strip()
    command = [compiler, *FROZEN_FLAGS, '-o', str(library), str(source), *(str(path) for path in dependencies)]
    process = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log = output_root / 'BUILD.log'
    log.write_text(shlex.join(command) + '\n' + compiler_version + '\n' + process.stdout, encoding='utf-8')
    if process.returncode:
        raise RuntimeError(f'native pair build failed: {log}')
    linked = subprocess.check_output(['ldd', str(library)], text=True).splitlines()
    notices = {}
    for unit in (source, *dependencies):
        source_text = unit.read_text(encoding='utf-8')
        notice_start = source_text.find('/* Rectangular LAPJVsp')
        if notice_start >= 0:
            name = 'THIRD_PARTY_NOTICE.txt' if unit == source else unit.stem + '-NOTICE.txt'
            notice = output_root / name
            notice.write_text(source_text[notice_start+3:source_text.index('*/', notice_start)].strip()+'\n', encoding='utf-8')
            notices[notice.name] = sha256(notice)
    manifest = dict(schema_version=schema_version, abi=1,
        source_sha256=sha256(source), source=str(source), library=library.name,
        library_sha256=sha256(library), compiler=compiler, compiler_version=compiler_version,
        flags=list(FROZEN_FLAGS), linked_libraries=linked, platform=platform.platform(),
        build_log_sha256=sha256(log), third_party_notices=notices)
    if dependencies:
        manifest['additional_sources'] = {unit.name: sha256(unit) for unit in dependencies}
    path = output_root / 'BUILD.json'
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--source', type=Path)
    sources.add_argument('--calibration-stock-support', action='store_true')
    sources.add_argument('--calibration-merge-support', action='store_true')
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--compiler', default='g++')
    args = parser.parse_args()
    native = Path(__file__).resolve().parents[1] / '因子/algobench/native'
    if args.calibration_stock_support or args.calibration_merge_support:
        component = 'calibration-stock-support' if args.calibration_stock_support else 'calibration-merge-support'
        stem = component.replace('-', '_')
        print(build(native / (stem + '.cpp'), args.output_root, args.compiler,
                    library_name=f'libalgobench_{stem}.so', schema_version=component + '-native-v1'))
    else:
        print(build(args.source or native / 'pair_engine.cpp', args.output_root, args.compiler))


if __name__ == '__main__':
    main()
