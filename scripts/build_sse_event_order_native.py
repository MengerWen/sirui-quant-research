"""Build the stable event-order provider with the common frozen compiler flags."""
import argparse
from pathlib import Path
from build_pair_native import build


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    parser.add_argument('--compiler',default='g++')
    args=parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/sse_event_order.cpp',
        args.output_root,args.compiler,library_name='libalgobench_sse_event_order.so',
        schema_version='sse-event-order-native-build-v1'))


if __name__=='__main__':
    main()
