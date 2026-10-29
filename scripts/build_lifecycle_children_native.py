"""使用统一冻结参数构建生命周期子事件对象内核。"""
import argparse
from pathlib import Path
from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    parser.add_argument('--compiler',default='g++')
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/lifecycle_children.cpp',
        args.output_root,args.compiler,library_name='libalgobench_lifecycle_children.so',
        schema_version='formal-lifecycle-children-native-build-v1'))


if __name__ == '__main__':
    main()
