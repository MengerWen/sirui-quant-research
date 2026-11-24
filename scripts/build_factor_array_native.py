"""沿用配对内核的冻结编译参数构建独立列数组内核。"""
import argparse
from pathlib import Path

from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', required=True, type=Path)
    parser.add_argument('--compiler', default='g++')
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / '因子/algobench/native'
    print(build(source / 'factor_arrays.cpp',
        args.output_root, args.compiler, library_name='libalgobench_factor_arrays.so',
        schema_version='formal-factor-array-native-build-v1',
        additional_sources=(source / 'scorer_matrix.cpp', source / 'active_revision_ring.cpp'),
        additional_headers=(source.parent / 'experiments/szse344_cpp/opening_math.hpp',)))


if __name__ == '__main__':
    main()
