"""复用原生签收、逐日科学审计和guard验证完整结果批次。"""
from pathlib import Path
from types import SimpleNamespace

from .formal_factor_collection import FactorCollection
from .formal_factor_performance_contract import guard_business_acceptance
from .formal_factor_production_scope import checked_dates
from .formal_factor_run_schedule import SOURCES
from .formal_model328_manifest import content_hash
from .formal_production_audit import read_accepted_day_audit, sum_censoring_counts


def verify_bank(store,dates,coverage,*,exchange,guard,controller_exit,scope_absent,verify_inventory,
                execution_revision=None):
    dates=checked_dates(list(dates))
    if (controller_exit.get('exit_codes')!=[0] or scope_absent is not True
            or set(coverage)!=set(dates) or not set(dates)<=set(store.identity['canonical_dates'])):
        raise ValueError('结果批次退出、scope或目标覆盖不完整')
    execution_revision=execution_revision or store.identity['revision']
    guard_business_acceptance(guard,{'revision':execution_revision})
    collection=FactorCollection([dict(store=store,dates=dates)],exchange=exchange)
    audit_view=store
    if exchange=='XSHG':
        audit_view=SimpleNamespace(root=store.root,publisher=store.publisher,identity=store.identity,
            load=store.load,manifest={'content_sha256':store.manifest['scope_sha256']})
    daily=[]
    for day in dates:
        sources={}
        for source in (*SOURCES,'model328'):
            receipt=store.load(day,source)
            if receipt is None:
                raise ValueError('结果批次缺少原生来源签收：'+day+'/'+source)
            sources[source]=dict(sha256=store.receipt_hash(day,source),columns=len(receipt['columns']))
        panel=collection.read_day(day)
        expected=coverage[day]
        if (len(panel)!=expected['stock_days'] or content_hash(sorted(panel.code))!=expected['stock_keys_sha256']):
            raise ValueError('结果批次股票日与已验收输入不一致：'+day)
        merged=store.load(day,'model328')
        if merged.get('completion_timing',{}).get('finalization_pending') is not False:
            raise ValueError('结果日仍在完成签收收尾：'+day)
        audit,_=read_accepted_day_audit(audit_view,day)
        if (audit['observed_stock_days']+sum(audit['unavailable_stock_days'].values())!=len(panel)
                or audit['unavailable_stock_days']['registered_source_gap']!=0
                or not audit['special_gap_passed']):
            raise ValueError('结果批次科学审计覆盖或来源缺口不一致')
        inventory=verify_inventory(day)
        if not isinstance(inventory,dict) or type(inventory.get('bytes')) is not int or inventory['bytes']<=0:
            raise ValueError('结果日缺少原生对象对账')
        daily.append(dict(date=day,stock_days=len(panel),sources=sources,inventory=inventory,
            daily_audit_sha256=audit['content_sha256'],censoring=audit['censoring'],
            special_positive_gap_edges=audit['special_positive_gap_edges']))
    monthly=[]
    for month in sorted({day[:7] for day in dates}):
        record=store.read_json(Path('production_audits')/(month+'.json'))
        selected=[row for row in daily if row['date'][:7]==month]
        if (record.get('passed') is not True or record.get('run_identity_sha256')!=store.identity_hash
                or record.get('market')!=exchange
                or [row['date'] for row in record['days']]!=[row['date'] for row in selected]
                or record.get('through_date')!=selected[-1]['date']
                or record['censoring']!=sum_censoring_counts(row['censoring'] for row in selected)
                or record.get('special_positive_gap_edges')!=sum(row['special_positive_gap_edges'] for row in selected)
                or any(row['daily_audit_sha256']!=actual['daily_audit_sha256']
                    for row,actual in zip(record['days'],selected,strict=True))):
            raise ValueError('结果批次月度科学审计不一致：'+month)
        monthly.append(dict(month=month,passed=True,sha256=store._hash(store.root/'production_audits'/(month+'.json'))))
    body=dict(schema_version='factor-bank-acceptance-v1',status='accepted',exchange=exchange,
        canonical_dates=dates,stock_days=sum(row['stock_days'] for row in daily),columns=len(collection.columns),
        model_columns=collection.columns,output_root=str(store.root),run_identity_sha256=store.identity_hash,
        scientific_identity=collection.science,execution_revision=execution_revision,
        all_sources_and_merged_native_verified=True,monthly_scientific_audits_passed=True,
        guard_accepted=True,scope_absent_after_exit=True,controller_exit=controller_exit,days=daily,monthly_audits=monthly)
    return {**body,'content_sha256':content_hash(body)}
