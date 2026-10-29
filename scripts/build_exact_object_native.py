"""使用统一冻结参数构建对象规范化与 v1 单元格哈希内核。"""
import argparse
from pathlib import Path
from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--compiler', default='g++')
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/exact_object_hash.cpp',
        args.output_root, args.compiler, library_name='libalgobench_exact_object.so',
        schema_version='formal-exact-object-native-build-v1'))


if __name__ == '__main__':
    main()
