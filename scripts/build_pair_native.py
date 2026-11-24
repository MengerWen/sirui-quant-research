"""显式构建配对引擎并冻结源码、编译参数及动态库身份。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shlex
from shutil import copyfile
import subprocess
import sys

from _numpy_svml_sources import SVML_EXPM1, SVML_FILES, SVML_LOG, SVML_REVISION

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '因子/algobench/src'))
from algobench.formal_pair_native import FROZEN_FLAGS, NATIVE_SOURCE


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def build(source: Path, output_root: Path, compiler='g++', *, library_name='libalgobench_pair.so',
          schema_version='formal-pair-native-build-v1', additional_sources=(), additional_headers=(),
          svml_source=None):
    source = source.resolve(strict=True)
    dependencies = tuple(path.resolve(strict=True) for path in additional_sources)
    native_source = NATIVE_SOURCE.resolve()
    headers = {path.resolve(strict=True) for path in additional_headers}
    if native_source in (source, *dependencies):
        headers.add(native_source.with_name('pair_frozen_loop.hpp'))
    if source == native_source and library_name == 'libalgobench_pair.so':
        dependencies += tuple(native_source.with_name(name)
            for name in ('bbo_price_window_counts.cpp', 'bbo_linear_windows.cpp'))
    frozen_math = None
    if svml_source is not None:
        if source != native_source or library_name != 'libalgobench_pair.so':
            raise ValueError('the frozen SVML backend belongs to the pair engine build')
        svml_source = svml_source.resolve(strict=True)
        svml_files = {**SVML_FILES, **SVML_LOG, **SVML_EXPM1}
        if {name: sha256(svml_source / name) for name in svml_files} != svml_files:
            raise ValueError('SVML sources differ from the frozen NumPy 2.4.6 revision')
        unit = source.with_name('pair_svml_math.cpp')
        headers.add(unit.with_suffix('.hpp'))
        dependencies += (unit, *(svml_source / name for name in svml_files if name.endswith('.s')))
        frozen_math = dict(backend='numpy_svml_avx512', revision=SVML_REVISION, files=svml_files)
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
    if frozen_math:
        notice = output_root / 'SVML-LICENSE.txt'
        copyfile(svml_source / 'LICENSE', notice)
        notices[notice.name] = sha256(notice)
    manifest = dict(schema_version=schema_version, abi=1,
        source_sha256=sha256(source), source=str(source), library=library.name,
        library_sha256=sha256(library), compiler=compiler, compiler_version=compiler_version,
        flags=list(FROZEN_FLAGS), linked_libraries=linked, platform=platform.platform(),
        build_log_sha256=sha256(log), third_party_notices=notices)
    if dependencies:
        manifest['additional_sources'] = {unit.name: sha256(unit) for unit in dependencies}
    if headers:
        manifest['source_headers'] = {unit.name: sha256(unit) for unit in sorted(headers)}
    if frozen_math:
        manifest['frozen_math'] = frozen_math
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
    parser.add_argument('--svml-source', type=Path, help='local pinned NumPy SVML sources for independent float64 math')
    args = parser.parse_args()
    native = Path(__file__).resolve().parents[1] / '因子/algobench/native'
    if args.calibration_stock_support or args.calibration_merge_support:
        if args.svml_source:
            parser.error('--svml-source requires the pair engine')
        component = 'calibration-stock-support' if args.calibration_stock_support else 'calibration-merge-support'
        stem = component.replace('-', '_')
        print(build(native / (stem + '.cpp'), args.output_root, args.compiler,
                    library_name=f'libalgobench_{stem}.so', schema_version=component + '-native-v1'))
    else:
        print(build(args.source or native / 'pair_engine.cpp', args.output_root, args.compiler,
                    svml_source=args.svml_source))


if __name__ == '__main__':
    main()
