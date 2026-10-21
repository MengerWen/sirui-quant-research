"""使用 JSON 规范运行身份，续跑已签收的可见输入验收。"""
from __future__ import annotations

import json
from unittest.mock import patch

import run_sse_visible_substitution_acceptance as acceptance


def canonical_identity(value):
    """清单序列统一为 JSON 数组，保持字段值及序列顺序。"""
    return json.loads(json.dumps(value,sort_keys=True))


def main():
    prepare=acceptance.common.prepare
    def prepared(*args,**kwargs):
        return canonical_identity(prepare(*args,**kwargs))
    with patch.object(acceptance.common,'prepare',prepared):
        return acceptance.main()


if __name__=='__main__':
    raise SystemExit(main())
