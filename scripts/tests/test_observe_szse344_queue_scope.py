"""外部分钟采样绑定实际scope，写出可逐行读取的资源记录。"""
import json
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from observe_szse344_queue_scope import query


def test_snapshot_follows_bound_scope_and_appends_json_lines(tmp_path,capsys):
    group=tmp_path/'scope';group.mkdir()
    for name,value in {'cpu.stat':'usage_usec 1000000\n','memory.current':'100',
        'memory.peak':'200','memory.swap.current':'0'}.items():
        (group/name).write_text(value)
    (tmp_path/'minute.jsonl').write_text(json.dumps(dict(scope=str(group),model_rounds=12))+'\n')
    (tmp_path/'budget.json').write_text(json.dumps(dict(started_monotonic=time.monotonic(),limit_seconds=7200)))
    source=query(str(tmp_path),'exit.json')
    exec(compile(source,'scope-query','exec'),{})
    exec(compile(source,'scope-query','exec'),{})
    rows=[json.loads(s) for s in (tmp_path/'operator-minute.jsonl').read_text().splitlines()]
    assert len(rows)==2 and all(r['scope']==str(group) for r in rows)
    assert rows[1]['effective_cores']==0 and rows[1]['interval_seconds']>0
    output=[json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert output[-1]['rounds']==12 and output[-1]['swap_bytes']==0
