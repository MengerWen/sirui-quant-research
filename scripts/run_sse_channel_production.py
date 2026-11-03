"""在固定评分检出中加载同版已发布的频道覆盖入口。"""
from __future__ import annotations

import argparse
import ast
import importlib.util
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
import run_sse_public340_factor_production as production


def install_clock_contract(module,source):
    names={'expected_equity_channels','validate_equity_channels','ensure_clock'}
    selected=[node for node in ast.parse(source).body
        if isinstance(node,ast.FunctionDef) and node.name in names]
    if len(selected)!=len(names) or {node.name for node in selected}!=names:
        raise ValueError('频道入口函数不完整或重复')
    exec(compile(ast.Module(body=selected,type_ignores=[]),'<published-sse-clock-contract>','exec'),module.__dict__)


def published_source(revision,name,path):
    raw=subprocess.check_output(['git','show',revision+':scripts/'+name],cwd=production.ROOT)
    if Path(path).read_bytes()!=raw:
        raise ValueError('频道入口与同版已发布Git对象不一致：'+name)
    return raw


def main(argv=None):
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--channel-helper-revision',required=True)
    parser.add_argument('--entry',choices=('production','admission','f40'),required=True)
    parser.add_argument('--entry-script',type=Path)
    args,remaining=parser.parse_known_args(argv)
    published_source(args.channel_helper_revision,Path(__file__).name,__file__)
    source=published_source(args.channel_helper_revision,'run_sse_public340_factor_production.py',
        Path(__file__).with_name('run_sse_public340_factor_production.py'))
    install_clock_contract(production,source)
    if args.entry=='production':
        entry=production
    elif args.entry=='admission':
        import inspect_sse_factor_admission as entry
    else:
        if args.entry_script is None or not args.entry_script.is_absolute():
            raise ValueError('F40入口须提供已发布脚本绝对路径')
        spec=importlib.util.spec_from_file_location('sse_channel_f40_entry',args.entry_script)
        entry=importlib.util.module_from_spec(spec)
        sys.modules[spec.name]=entry
        spec.loader.exec_module(entry)
    sys.argv=[str(args.entry_script or Path(__file__)),*remaining]
    return entry.main()


if __name__=='__main__':main()
