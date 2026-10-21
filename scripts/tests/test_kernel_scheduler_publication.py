"""股票级调度日志驻本地，封口证据经已验证对象通道发布。"""
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel
from snapshot.scheduler import SchedulerRun, SchedulerSettings


@pytest.mark.parametrize('fail',[False,True])
def test_scheduler_keeps_changing_files_local_and_publishes_closed_evidence(tmp_path, monkeypatch, fail):
    output,hot=tmp_path/'object',tmp_path/'hot';calls=[]
    monkeypatch.setattr(kernel,'_object_publication_for',lambda path:object())
    def publish(source,target):
        assert source.is_file() and hot in source.parents and output in target.parents
        calls.append(target.name)
    monkeypatch.setattr(kernel,'_publish_large_file',publish)
    telemetry = hot/'performance'/'query_telemetry.jsonl'
    telemetry.parent.mkdir(parents=True)
    telemetry.write_text('{}\n', encoding='utf-8')
    class Scheduler:
        def run(self,plans,**kwargs):
            assert hot in kwargs['manifest_path'].parents
            assert kwargs['progress_path']==kwargs['progress_hot_path']
            kwargs['progress_path'].parent.mkdir(parents=True, exist_ok=True)
            kwargs['progress_path'].write_text('{}\n',encoding='utf-8')
            if fail:raise ValueError('input failed')
            return SchedulerRun(SchedulerSettings.from_env(extract_workers=1,compute_workers=1,
                compute_queue_depth=1,parser_threads_per_stream=1,materialized_day_limit=1),(),())
    if fail:
        with pytest.raises(ValueError,match='input failed'):
            kernel.run_calibration_scheduler(Scheduler(),[],output_root=output,hot_root=hot,on_day_complete=lambda *a:None)
        assert calls==['scheduler_progress.jsonl', 'query_telemetry.jsonl']
    else:
        result=kernel.run_calibration_scheduler(Scheduler(),[],output_root=output,hot_root=hot,on_day_complete=lambda *a:None)
        assert result.progress_jsonl_path==str(output/'scheduler_progress.jsonl')
        assert result.progress_checkpoint_path==''
        assert set(calls)=={'scheduler_manifest.jsonl','scheduler_progress.jsonl','query_telemetry.jsonl'}


@pytest.mark.parametrize('native', [False, True])
def test_query_telemetry_append_uses_the_admitted_filesystem(tmp_path, monkeypatch, native):
    output, hot = tmp_path/'output', tmp_path/'hot'
    monkeypatch.setattr(kernel, '_object_publication_for', lambda path: object() if native else None)
    calls = []
    monkeypatch.setattr(kernel, 'append_query_telemetry', lambda item, *, output_root: calls.append(output_root))
    kernel.append_calibration_query_telemetry(object(), output_root=output, hot_root=hot)
    assert calls == [hot if native else output]
