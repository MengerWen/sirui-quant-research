"""核对同一代表股集合的57成员、270列及既有三值计数。"""
import argparse
import subprocess

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt


def main():
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference',type=Path,required=True)
    parser.add_argument('--current',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    inputs = [read_receipt(path/'inputs.json.gz') for path in (args.reference,args.current)]
    for key in ('sources','parameters_sha256','price_reference_sha256','runtime_cache_sha256'):
        if inputs[0][key] != inputs[1][key]:
            raise ValueError('科学输入身份不同：'+key)
    names = sorted(path.name for path in args.reference.glob('*-v2.json.gz'))
    if names != sorted(path.name for path in args.current.glob('*-v2.json.gz')) or len(names) != 13:
        raise ValueError('需要相同的13层股票收据')
    records = []
    for name in names:
        left,right = [read_receipt(path/name) for path in (args.reference,args.current)]
        if any(row['status'] != 'complete' or len(row['member_fingerprints']['members']) != 57 or len(row['values']) != 270 for row in (left,right)):
            raise ValueError('股票收据未完整覆盖57成员和270列：'+name)
        checks = {key:left[key] == right[key] for key in ('member_fingerprints','column_sha256','counts')}
        records.append(dict(code=left['code'],checks=checks,passed=all(checks.values())))
    trees = [subprocess.check_output(['git','rev-parse',row['code_revision']+':因子/algobench/src/algobench'],text=True).strip() for row in inputs]
    result = dict(status='passed' if all(row['passed'] for row in records) else 'stopped_equivalence',
        stock_days=13,member_count=57,column_count=270,records=records,
        reference_algorithm_tree=trees[0],current_algorithm_tree=trees[1],
        reference_inputs=inputs[0],current_inputs=inputs[1],new_queries=0,persisted_detail_rows=0)
    save_receipt(args.output,result)
    print(result['status'])
    if result['status'] != 'passed':
        raise ValueError('逐位对照不一致')


if __name__ == '__main__':
    main()
