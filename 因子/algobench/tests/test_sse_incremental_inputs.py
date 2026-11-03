import pytest

from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_incremental import SCHEMA, validate_inputs


def inputs():
    days=['2026-07-01','2026-07-02']
    result=dict(schema_version=SCHEMA,status='complete',runtime_sha256='runtime',scope_sha256='scope',
        labels_or_returns_read=False,parameters_reestimated=False,dates=days,parent_last_date='2026-06-30',
        phase_root='/home/wenjie/hdd-store/outputs/sirui/incremental/inputs/phases',
        phase_catalog=dict(days={d:dict(date=d,requested_codes=['600000','688001'],
            path='/home/wenjie/hdd-store/outputs/sirui/incremental/inputs/phases/'+d+'/phases.parquet') for d in days}),stock_days=4)
    result['content_sha256']=content_hash(result)
    return result


@pytest.mark.parametrize('change',['duplicate','missing_phase','wrong_date','duplicate_stock','wrong_market','denominator','reestimate','runtime','hash','phase_path','phase_root'])
def test_incremental_input_acceptance_requires_exact_frozen_scope_and_coverage(change):
    value=inputs()
    assert validate_inputs(value,runtime_sha256='runtime',scope_sha256='scope') is value
    if change=='duplicate':value['dates']*=2
    elif change=='missing_phase':value['phase_catalog']['days'].pop('2026-07-02')
    elif change=='wrong_date':value['phase_catalog']['days']['2026-07-01']['date']='2026-07-02'
    elif change=='duplicate_stock':value['phase_catalog']['days']['2026-07-01']['requested_codes']=['600000']*2
    elif change=='wrong_market':value['phase_catalog']['days']['2026-07-01']['requested_codes']=['000001']
    elif change=='denominator':value['stock_days']=3
    elif change=='reestimate':value['parameters_reestimated']=True
    elif change=='runtime':value['runtime_sha256']='changed'
    elif change=='phase_path':value['phase_catalog']['days']['2026-07-01']['path']='/another/phases.parquet'
    elif change=='phase_root':value['phase_root']='/home/wangly/hdd-store/outputs/sirui/incremental/phases'
    else:value['status']='changed'
    if change!='hash':value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError):validate_inputs(value,runtime_sha256='runtime',scope_sha256='scope')


@pytest.mark.parametrize('change',[None,'overlap','claimed_complete','nonempty_page','missing_legacy_evidence','missing_gap'])
def test_available_dates_keep_the_requested_calendar_and_proven_empty_source_gaps(change):
    value=inputs();requested=list(value['dates']);pending=requested[-1]
    value.update(dates=requested[:1],requested_dates=requested,pending_dates=[pending],
        identity=dict(dates=requested),requested_scope_complete=False,stock_days=2,
        source_gaps=[dict(date=pending,status='missing_phase_source',requested_stocks=2,
            stock_keys_sha256=content_hash(['600000','688001']),phase_source=dict(date=pending,
                source='l2.snapshot',rows=0,pages=[dict(read_rows=0)],history_probe_pages=[dict(read_rows=0)]))])
    value['phase_catalog']['days'].pop(pending)
    if change=='overlap':value['pending_dates']=[requested[0]]
    elif change=='claimed_complete':value['requested_scope_complete']=True
    elif change=='nonempty_page':value['source_gaps'][0]['phase_source']['pages'][0]['read_rows']=1
    elif change=='missing_legacy_evidence':value['source_gaps'][0]['phase_source']['history_probe_pages']=[]
    elif change=='missing_gap':value['source_gaps']=[]
    value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    if change is None:assert validate_inputs(value,runtime_sha256='runtime',scope_sha256='scope') is value
    else:
        with pytest.raises(ValueError):validate_inputs(value,runtime_sha256='runtime',scope_sha256='scope')
