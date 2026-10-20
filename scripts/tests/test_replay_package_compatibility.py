"""原生回放独立使用、历史对象入口和源码身份合同。"""
from pathlib import Path
import json
import pickle
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('old,new,name', [
    ('algobench.szse_replay', 'snapshot.replay.szse', 'ReplayPlan'),
    ('algobench.szse_replay', 'snapshot.replay.szse', 'SZSEReplayBook'),
    ('algobench.szse_replay', 'snapshot.replay.szse', 'ChannelClosureEvidence'),
    ('algobench.replay_options', 'snapshot.replay.options', 'ReplayOptions'),
    ('algobench.visible_order_flow', 'snapshot.replay.visible', 'VisibleTables'),
])
def test_historical_pickle_names_resolve_to_the_public_replay_types(old, new, name):
    import importlib
    expected = getattr(importlib.import_module(new), name)
    assert getattr(importlib.import_module(old), name) is expected
    assert pickle.loads(f'c{old}\n{name}\n.'.encode()) is expected


def test_snapshot_replays_with_no_research_package_available():
    source = str(ROOT / 'lv2_snapshot_workspace/src')
    dependencies = [p for p in sys.path if p and not Path(p).resolve().is_relative_to(ROOT)]
    program = f'''
import sys, importlib.abc
sys.path[:0] = {json.dumps([source, *dependencies])}
class ResearchPackageForbidden(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'algobench' or fullname.startswith('algobench.'):
            raise AssertionError('snapshot cannot require a research package')
sys.meta_path.insert(0, ResearchPackageForbidden())
import pandas as pd
from snapshot.snapshot import build_snapshots
from snapshot.replay.options import ReplayOptions
from snapshot.replay.szse import ReplayPlan
events = pd.DataFrame(dict(code=['000001']*2, channel_no=[1,1], seq=[1,2],
    ts=pd.to_datetime(['2026-06-30 09:24:00','2026-06-30 09:24:01']),
    evtype=['order','order'], order_id=[1,2], ord_type=['L','L'], side=['B','S'],
    price_i=[100000,100100], qty=[100,200], bid_id=[0,0], ask_id=[0,0]))
frame = build_snapshots(events, code='000001', date='2026-06-30',
    sample_times=pd.to_datetime(['2026-06-30 09:30:00']))
assert frame.b1.tolist() == [100000] and frame.a1.tolist() == [100100]
assert frame.b1_v.tolist() == [100] and frame.a1_v.tolist() == [200]
assert not any(n == 'algobench' or n.startswith('algobench.') for n in sys.modules)
'''
    result = subprocess.run([sys.executable, '-I', '-c', program], text=True, capture_output=True,
                            timeout=45, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert result.returncode == 0, result.stdout + result.stderr


def _copy_snapshot_package(tmp_path):
    source = ROOT / 'lv2_snapshot_workspace/src/snapshot'
    target = tmp_path / 'lv2_snapshot_workspace/src/snapshot'
    target.mkdir(parents=True)
    for path in [*source.glob('*.py'), *source.glob('replay/*.py')]:
        dest = target / path.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    return target


def _checkout_identity(package, configured_root):
    dependencies = [p for p in sys.path if p and not Path(p).resolve().is_relative_to(ROOT)]
    program = f'''
import json, os, sys
sys.path[:0] = {json.dumps([str(package.parent), *dependencies])}
os.environ['SIRUI_REPO_ROOT'] = {str(configured_root)!r}
import snapshot.snapshot as module
print(json.dumps(dict(source=module.__file__, identity=module.snapshot_code_identity())))
'''
    result = subprocess.run([sys.executable, '-I', '-B', '-c', program],
        text=True, capture_output=True, timeout=45,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert result.returncode == 0, result.stdout + result.stderr
    record = json.loads(result.stdout)
    assert Path(record['source']).resolve() == (package / 'snapshot.py').resolve()
    return record['identity']


@pytest.mark.parametrize('relative', ['replay/options.py', 'replay/szse.py', 'replay/visible.py', 'order_semantics.py'])
def test_snapshot_identity_covers_the_executed_replay_sources(tmp_path, relative):
    target = _copy_snapshot_package(tmp_path)
    before = _checkout_identity(target, ROOT)
    path = target / relative
    path.write_bytes(path.read_bytes() + b'\n# identity probe\n')
    assert _checkout_identity(target, ROOT) != before


def test_snapshot_identity_uses_imported_sources_independently_of_data_root(tmp_path):
    target = _copy_snapshot_package(tmp_path)
    expected = _checkout_identity(target, ROOT)
    assert _checkout_identity(target, tmp_path / 'data-only') == expected
