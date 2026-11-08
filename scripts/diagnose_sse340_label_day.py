"""保存单个未签收股票日的四窗诊断，不生成替代标签或排除规则。"""
from dataclasses import asdict
import json
from tempfile import TemporaryDirectory

import sse340_sources as sources
import run_sse340_labels as run
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_quotes import iter_snapshot_summaries, build_quote_labels, QuoteDuplicateAudit


def main():
    day, code = '2026-01-09', '603056'
    run.admission(); run.initialize()
    if code not in run._SOURCES.identities[day]['codes']:
        raise ContractError('诊断股票不在签收股票池')
    reference, gaps = sources.reference_frame(day, run.reference_month(day[:7]), [code], run._SOURCES.calendar)
    if gaps:
        raise ContractError('诊断参考有缺口')
    telemetry, backfill, duplicate = [], [], QuoteDuplicateAudit()
    import pandas as pd
    windows = pd.concat(iter_snapshot_summaries(day, [code], reference, parser_threads=1,
        telemetry_sink=lambda r: telemetry.append(asdict(r)), backfill_sink=backfill.append,
        duplicate_sink=duplicate.consume), ignore_index=True)
    with TemporaryDirectory(dir=run.HOT, prefix='diagnostic-') as folder:
        path = run.Path(folder)/'windows.parquet'
        windows.to_parquet(path, index=False, compression='zstd')
        artifact = run.publish(path, 'diagnostics/'+day+'-'+code+'-windows.parquet')
    try:
        build_quote_labels(windows, reference, [code], day=day, enforce_floor=False)
    except ContractError as error:
        exception = str(error)
    else:
        exception = None
    result = dict(date=day, code=code, windows=artifact,
        reference=json.loads(reference.to_json(orient='records')),
        window_values=json.loads(windows.to_json(orient='records')), telemetry=telemetry,
        backfill=backfill, duplicates=duplicate.result(), exception=exception,
        raw_snapshot_persisted=False, label_rule_changed=False, revision=run._REVISION)
    record = run.put_json('diagnostics/'+day+'-'+code+'.json', result)
    print(json.dumps(dict(artifact=record, **result), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
