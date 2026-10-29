"""Build the one-pass calibration priority primitive with frozen flags."""
import argparse
from pathlib import Path
from build_pair_native import build

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    args=parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/calibration_priority.cpp',
        args.output_root,library_name='libalgobench_calibration_priority.so',
        schema_version='calibration-priority-native-build-v1'))
