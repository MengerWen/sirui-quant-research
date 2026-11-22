"""Build the typed calibration assignment kernel with frozen native flags."""
import argparse
from pathlib import Path
from build_pair_native import build as build_native


def build(root, compiler='g++'):
    source=Path(__file__).resolve().parents[1]/'因子/algobench/native/calibration_assignment.cpp'
    return build_native(source,root,compiler,
        library_name='libalgobench_calibration_assignment.so',
        schema_version='calibration-assignment-native-build-v2', additional_sources=(source.with_name('pair_engine.cpp'),))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    args=parser.parse_args()
    print(build(args.output_root))
