"""只生成B6待批准草案，不发布合同或启动业务。"""
import argparse
from pathlib import Path

import _bootstrap
from algobench.ml.szse344_b6 import build_design
from algobench.ml.szse344_contract import immutable_json, load_contract


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    draft = build_design(load_contract())
    immutable_json(args.output / 'contract-draft.json', draft)
    for stage in draft['first_stage']:
        immutable_json(args.output / ('stage1-' + stage['horizon'] + '-draft.json'),
            dict(stage, draft_hash=draft['draft_hash']))
    print(draft['draft_hash'])


if __name__ == '__main__':
    main()
