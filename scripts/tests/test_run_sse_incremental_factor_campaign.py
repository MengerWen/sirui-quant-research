from datetime import date,timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_sse_incremental_factor_campaign as campaign


def fake_campaign(tmp_path):
    value=campaign.Campaign.__new__(campaign.Campaign)
    value.args=SimpleNamespace(control=tmp_path/'control',hot=tmp_path/'hot',output=tmp_path/'output',
        batch='A',attempt='bounded',expected_revision='a'*40,native_build=tmp_path/'BUILD.json',
        incremental_inputs=tmp_path/'INPUTS_COMPLETE.json',clock_root=tmp_path/'hot/A/clocks',
        admission_inventory=None,execution_compatibility=None,parent_tail_inventory=tmp_path/'parent.json',
        expected_parent_sha256='b'*64)
    value.days=[(date(2026,7,1)+timedelta(days=i)).isoformat() for i in range(82)]
    value.args.control.mkdir();value.dates_path=value.args.control/'dates-A.json'
    value.dates_path.write_text(json.dumps(value.days))
    value.inventory_path=value.args.output/'admission-inventory.json'
    value.cache_roots=[tmp_path/'hot/stock-heavy/exclusive/matches'];value.result_roots=[tmp_path/'out/stock-heavy']
    value.state=lambda *a,**k:None
    return value


def test_descriptor_controller_covers_all_82_days_in_fixed_four_day_processes(tmp_path):
    value=fake_campaign(tmp_path);commands=[]
    value.guarded=lambda label,command:commands.append((label,command))
    value.describe()
    assert commands[0][1][2]=='prepare'
    described=[]
    for label,command in commands:
        if Path(command[1]).name=='inspect_sse_factor_admission.py':
            args=campaign.production.parser(commands=('inspect',)).parse_args(command[2:])
            days=list(campaign.production.selected_dates(args))
            assert len(days)<=4 and args.formal_production and args.clock_root is None
            assert not args.f40_cache_root
            described+=days
    assert described==value.days
    assert Path(commands[-1][1][1]).name=='build_sse_admission_inventory.py'


def test_normal_production_uses_full_canonical_prepare_and_two_day_processes(tmp_path):
    value=fake_campaign(tmp_path);commands=[]
    value.args.admission_inventory=value.inventory_path
    def record(label,command):
        commands.append(command);value.stages.append(dict(label=label))
    value.stages=[];value.guarded=record
    value.prepare_normal('ready')
    canonical=campaign.production.parser().parse_args(commands[0][2:])
    assert list(campaign.production.selected_dates(canonical))==value.days
    assert canonical.admission_inventory==value.inventory_path
    assert canonical.stock_result_root==value.result_roots
    assert canonical.f40_cache_root is None and canonical.clock_root is None
    value.run_dates(value.days,'production')
    produced=[]
    for command in commands[1:]:
        args=campaign.production.parser().parse_args(command[2:])
        days=list(campaign.production.selected_dates(args))
        assert len(days)<=2 and args.command=='run' and args.formal_production
        produced+=days
    assert produced==value.days


def test_campaign_forwards_the_explicit_raw_stock_resource_profile(tmp_path):
    value=fake_campaign(tmp_path);value.args.resource_config=tmp_path/'resources.json'
    command=value.normal()
    parsed=campaign.production.parser().parse_args(['prepare',*command])
    assert parsed.resource_config==value.args.resource_config


def test_append_campaign_selects_only_explicit_input_dates_and_forwards_recovery(tmp_path):
    inputs=dict(dates=['2026-07-10','2026-07-13','2026-07-14','2026-07-15'])
    path=tmp_path/'dates.json';path.write_text(json.dumps(['2026-07-13','2026-07-14']))
    assert campaign.campaign_dates(inputs,{},path)==['2026-07-13','2026-07-14']
    with pytest.raises(ValueError):campaign.campaign_dates(inputs,{'2026-07-13':{}},path)
    path.write_text(json.dumps(['2026-07-14','2026-07-13']))
    with pytest.raises(ValueError):campaign.campaign_dates(inputs,{},path)
    value=fake_campaign(tmp_path);value.args.trade_side_recovery=tmp_path/'policy.json'
    args=campaign.production.parser().parse_args(['prepare',*value.normal()])
    assert args.trade_side_recovery==value.args.trade_side_recovery


@pytest.mark.parametrize('change',['valid','source','coverage','float','guard','sha'])
def test_bulk_dispatch_requires_accepted_same_input_qualification(change):
    inputs={'path':'inputs','sha256':'a'*64};inventory={'qualification_dates':['2026-07-01']}
    value=dict(status='accepted',exchange='XSHG',canonical_dates=inventory['qualification_dates'],
        inputs_complete=inputs,all_stock_float_bits_verified=True,all_sources_and_merged_native_verified=True,
        monthly_scientific_audits_passed=True,guard_accepted=True)
    value['content_sha256']=campaign.production.content_hash(value)
    if change=='valid':campaign.qualification_acceptance(value,inputs,inventory);return
    if change=='source':value['inputs_complete']={'path':'other'}
    if change=='coverage':value['canonical_dates']=[]
    if change=='float':value['all_stock_float_bits_verified']=False
    if change=='guard':value['guard_accepted']=False
    if change=='sha':value['content_sha256']='bad'
    else:value['content_sha256']=campaign.production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError):campaign.qualification_acceptance(value,inputs,inventory)


def test_trade_side_deferrals_preserve_requested_scope_and_require_source_evidence(tmp_path):
    inputs=dict(content_sha256='a'*64,dates=['2026-07-10','2026-07-13'])
    rows=[dict(date='2026-07-10',status='candidate_compatible'),
        dict(date='2026-07-13',status='blocked_source_trade_side',rows=3,
            side_counts={'NULL':3},telemetry=[dict(read_rows=3)])]
    value=dict(schema_version='sse-trade-side-readiness-probe-v1',
        input_content_sha256=inputs['content_sha256'],rows=rows)
    path=tmp_path/'deferrals.json';path.write_text(json.dumps(value))
    deferred,ref=campaign.source_deferrals(path,inputs)
    assert sorted(deferred)==['2026-07-13'] and len(ref['sha256'])==64
    assert inputs['dates']==['2026-07-10','2026-07-13']
    rows[1]['side_counts']={'B':3};path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='不合法值'):campaign.source_deferrals(path,inputs)
    rows[1]['side_counts']={'NULL':3};value['input_content_sha256']='b'*64
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='输入身份'):campaign.source_deferrals(path,inputs)


def test_ready_dates_are_produced_before_describing_the_next_window(tmp_path):
    value=fake_campaign(tmp_path);value.days=value.days[:5];events=[]
    value.accepted_dates=lambda:[]
    value.compare_ordinary=lambda inventory:None
    value.window_inventory=lambda days,label:(events.append(('describe',days)) or
        dict(tails=[],paired_new_stocks={}))
    value.prepare_normal=lambda label:events.append(('prepare',label))
    value.run_dates=lambda days,label:(events.append(('produce',days)) or {'label':label})
    value.finish=lambda binding:events.append(('finish',binding))
    value.advance()
    assert [(kind,days) for kind,days in events if kind in ('describe','produce')]==[
        ('describe',value.days[:2]),('produce',value.days[:2]),
        ('describe',value.days[2:4]),('produce',value.days[2:4]),
        ('describe',value.days[4:]),('produce',value.days[4:])]


def test_resumed_windows_preserve_completed_days_and_prepare_tails_before_ordinary_stocks(tmp_path):
    value=fake_campaign(tmp_path);value.days=value.days[:5];events=[]
    value.accepted_dates=lambda:value.days[:2]
    value.compare_ordinary=lambda inventory:None
    heavy=dict(date=value.days[2],code='600000')
    paired=dict(date=value.days[2],code='688001',require_paired_comparison=True)
    value.window_inventory=lambda days,label:(events.append(('describe',days)) or
        dict(tails=[heavy] if heavy['date'] in days else [],paired_new_stocks={'STAR':paired}))
    value.stock=lambda row:events.append(('stock',row['code']))
    value.prepare_normal=lambda label:None
    value.run_dates=lambda days,label:(events.append(('produce',days)) or {'label':label})
    value.finish=lambda binding:None
    value.advance()
    assert events[:4]==[('describe',value.days[2:4]),('stock','600000'),
        ('stock','688001'),('produce',value.days[2:4])]
    assert events.count(('stock','688001'))==1
    assert all(not set(days)&set(value.days[:2]) for kind,days in events if kind=='produce')


def test_each_recovery_attempt_keeps_existing_inventory_references_immutable(tmp_path):
    value=fake_campaign(tmp_path);commands=[];value.prepare_normal=lambda label:None
    value.guarded=lambda label,command:commands.append(command)
    value.load_inventory=lambda days:None
    value.window_inventory(value.days[:2],'w000')
    first=commands[-1][commands[-1].index('--publish')+1]
    value.args.attempt='resumed'
    value.window_inventory(value.days[:2],'w000')
    second=commands[-1][commands[-1].index('--publish')+1]
    assert first!=second


def test_cutoff_keeps_canonical_identity_and_never_dispatches_preserved_later_results(tmp_path):
    value=fake_campaign(tmp_path);value.days=['2026-10-29','2026-10-30','2026-11-02']
    value.args.end_date='2026-10-30';value.accepted_dates=lambda:['2026-11-02']
    calls=[]
    value.window_inventory=lambda days,label:(calls.append(('describe',days)) or dict(tails=[],paired_new_stocks={}))
    value.compare_ordinary=lambda inventory:None;value.prepare_normal=lambda label:None
    value.run_dates=lambda days,label:(calls.append(('run',days)) or {'label':label})
    value.finish=lambda binding:None
    value.advance()
    assert calls==[('describe',value.days[:2]),('run',value.days[:2])]
    assert value.days==['2026-10-29','2026-10-30','2026-11-02']


def test_cutoff_is_applied_to_monthly_audit_and_final_acceptance(tmp_path):
    value=fake_campaign(tmp_path);value.days=['2026-10-30','2026-11-02'];value.args.end_date='2026-10-30'
    value.inputs={'requested_dates':value.days};value.deferred_days={};commands=[];verified=[]
    value.guarded=lambda label,command:commands.append(command)
    value.verify=lambda label,binding,days=None:verified.append(days)
    value.finish({'manifest':'unused'})
    path=Path(commands[0][commands[0].index('--date-file')+1])
    assert json.loads(path.read_bytes())==['2026-10-30']
    assert verified==[['2026-10-30']]


def test_explicit_pending_date_keeps_target_and_allows_independent_production(tmp_path):
    value=fake_campaign(tmp_path);value.days=value.days[:4]
    value.args.defer_date=[value.days[0]];value.accepted_dates=lambda:[];calls=[];states=[]
    value.window_inventory=lambda days,label:(calls.append(days) or dict(tails=[],paired_new_stocks={}))
    value.compare_ordinary=lambda inventory:None;value.prepare_normal=lambda label:None
    value.run_dates=lambda days,label:{'label':label}
    value.finish=lambda binding:pytest.fail('存在待查日期时不能签收完整目标')
    value.state=lambda stage,**extra:states.append((stage,extra))
    value.advance()
    assert calls==[value.days[1:2],value.days[2:4]]
    assert value.target_dates()==value.days
    assert states[-1][0]=='pending_dates_remaining'
    assert states[-1][1]['pending_dates']==value.days[:1]
    assert states[-1][1]['accepted_count']==3


def test_pending_date_must_belong_to_current_target(tmp_path):
    value=fake_campaign(tmp_path);value.args.defer_date=['2027-01-01']
    with pytest.raises(ValueError,match='待查日期'):value.pending_dates()
