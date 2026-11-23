"""Build the Shanghai public price-level reducer with the shared native flags."""
import argparse
from pathlib import Path

from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--compiler', default='g++')
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1] / '因子/algobench/native/sse_public_levels.cpp',
        args.output_root, args.compiler, library_name='libsse_public_levels.so',
        schema_version='sse-public-levels-native-build-v1'))


if __name__ == '__main__':
    main()
