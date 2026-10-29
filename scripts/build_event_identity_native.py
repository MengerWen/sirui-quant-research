"""使用统一冻结参数构建事件触发订单身份内核。"""
import argparse
from pathlib import Path
from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    parser.add_argument('--compiler',default='g++')
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/event_identity.cpp',
        args.output_root,args.compiler,library_name='libalgobench_event_identity.so',
        schema_version='formal-event-identity-native-build-v1'))


if __name__ == '__main__':
    main()
