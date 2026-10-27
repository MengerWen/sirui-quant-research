"""比较两份派生列式表，按结构提速合同输出容差与边界审阅结果。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from algobench.formal_tolerance import DecisionBoundary, table_tolerance_comparison


def read_table(path):
    import pyarrow as pa
    import pyarrow.ipc as ipc
    import pyarrow.parquet as pq
    if path.suffix.lower() == '.parquet':
        return pq.read_table(path)
    with pa.memory_map(str(path), 'r') as source:
        try:
            return ipc.open_file(source).read_all()
        except pa.ArrowInvalid:
            source.seek(0)
            return ipc.open_stream(source).read_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--left', type=Path, required=True)
    parser.add_argument('--right', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--key-columns', nargs='+', default=[])
    parser.add_argument('--unordered', action='store_true')
    parser.add_argument('--discrete-columns', nargs='+', default=[])
    parser.add_argument('--boundaries', type=Path)
    args = parser.parse_args()
    boundaries = [] if args.boundaries is None else [DecisionBoundary(**row)
        for row in json.loads(args.boundaries.read_text(encoding='utf-8'))]
    result = table_tolerance_comparison(read_table(args.left), read_table(args.right),
        key_columns=args.key_columns, ordered=not args.unordered,
        discrete_columns=args.discrete_columns, boundaries=boundaries)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps(dict(status=result['status'], passed=result['passed'], output=str(args.output))))
    return 0 if result['passed'] else 2 if result['status'] == 'review_required' else 1


if __name__ == '__main__':
    raise SystemExit(main())
