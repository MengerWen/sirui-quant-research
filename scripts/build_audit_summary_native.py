"""使用统一冻结参数构建短数组审计摘要内核。"""
import argparse
from pathlib import Path
from build_pair_native import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,required=True)
    parser.add_argument('--compiler',default='g++')
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[1]/'因子/algobench/native/audit_summary.cpp',
        args.output_root,args.compiler,library_name='libalgobench_audit_summary.so',
        schema_version='formal-audit-summary-native-build-v1'))


if __name__ == '__main__':
    main()
