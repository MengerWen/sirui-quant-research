"""从完整签收日审计重新封存沪市规范日历的月度科学审计。"""
from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import _bootstrap
from algobench.formal_factor_run_schedule import ReceiptStore,SOURCES
from algobench.formal_production_audit import ProductionAuditJournal
import run_sse_public340_factor_production as production


def reconcile(store):
    days=store.identity['canonical_dates']
    for day in days:
        for source in (*SOURCES,'model328'):
            receipt=store.load(day,source)
            if receipt is None or source=='model328' and receipt['completion_timing']['finalization_pending'] is not False:
                raise ValueError('月度封存需先完成全部日期的正式签收：'+day+'/'+source)
    view=SimpleNamespace(manifest={'content_sha256':store.manifest['scope_sha256']},
        root=store.root,publisher=store.publisher,identity=store.identity,
        identity_hash=store.identity_hash,load=store.load,write_json=store.write_json)
    journal=ProductionAuditJournal(view)
    if journal.market!='XSHG':raise ValueError('月度封存仅接受已登记沪市科学范围')
    for day in days:journal.record(day)
    return dict(passed=True,dates=days,months=sorted({day[:7] for day in days}),
        run_identity_sha256=store.identity_hash,source='complete signed daily scientific audits',sql_queries=0)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    for name in ('bank','control','hot','output'):
        p.add_argument('--'+name,type=Path,required=True)
    args=p.parse_args();production.revision(args.expected_revision)
    pub=production.publication();identity=pub.read_json(args.bank/'run_identity.json')
    store=ReceiptStore(args.bank,args.hot,identity,production.production_manifest(),publisher=pub)
    value=reconcile(store)
    production.save(args,Path('monthly-reconciliation.json'),value)


if __name__=='__main__':main()
