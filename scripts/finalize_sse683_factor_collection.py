"""将已完整签收的沪市生产结果登记为683日引用集合。"""
import argparse,pathlib,json,dataclasses,hashlib,sys,datetime
sys.path.insert(0,'scripts')
import run_sse_public340_factor_production as production
from build_factor_result_collection import main as build_collection,load_collection
from algobench.artifact_io import publish_file
from algobench.formal_model328_manifest import content_hash


def finalize(control,expected_revision):
    r=control
    persist=pathlib.Path('/home/wenjie/hdd-store/outputs/sirui/sse-latest-20261103-01a19eb6')
    production.revision(expected_revision)
    pub=production.publication()
    state=json.loads((r/'progress.json').read_text())
    assert state['revision']==expected_revision
    assert state['stage'] in ('available_dates_complete','complete'),state['stage']
    assert state['target_end_date']=='2026-10-30' and state['accepted_count']==80
    assert state['excluded_dates']==['2026-11-02']
    request=json.loads((r.parent/'r12/collection-retained-request.json').read_text())
    assert request['exchange']=='XSHG' and len(request['banks'])==3
    retained_dates=sorted(day for row in request['banks'] for day in row['dates'])
    assert len(retained_dates)==len(set(retained_dates))==603
    accept_path=persist/'generation2/final-acceptance.json'
    accepted,digest=pub.read_json(accept_path,with_sha256=True)
    assert accepted['status']=='accepted' and accepted['stock_days']==185081
    assert len(accepted['canonical_dates'])==80 and max(accepted['canonical_dates'])=='2026-10-30'
    assert '2026-11-02' not in accepted['canonical_dates']
    request['banks'].append(dict(root=str(persist/'generation2/A/factor-bank'),dates=accepted['canonical_dates'],
     acceptance=dict(path=str(accept_path),sha256=digest),object_publication=dataclasses.asdict(pub)))
    expected=sorted(day for row in request['banks'] for day in row['dates'])
    assert len(expected)==len(set(expected))==683 and max(expected)=='2026-10-30' and '2026-11-02' not in expected
    control=r/'collection'
    control.mkdir(exist_ok=True)
    request_path=control/'request.json';out=control/'collection.json'
    assert not out.exists()
    production.durable_json(request_path,request)
    build_collection(['--request',str(request_path),'--output',str(out),'--hot-root','/tmp/wenjie-sse-latest-20261103-01a19eb6/campaign4/collection'])
    collection=load_collection(out,hot_root='/tmp/wenjie-sse-latest-20261103-01a19eb6/campaign4/collection-roundtrip')
    assert collection.dates==expected and len(collection.columns)==340
    certificates={}
    for item in request['banks']:
        ref=item['acceptance'];key=(ref['path'],ref['sha256'])
        if key not in certificates:
            document,actual=pub.read_json(pathlib.Path(ref['path']),with_sha256=True)
            assert actual==ref['sha256']
            certificates[key]=document
    assert len(certificates)==3
    total=sum(document['stock_days'] for document in certificates.values())
    assert total==1560216
    published=persist/'collections/2026-10-30/collection.json'
    assert pub.read_json(published,optional=True) is None
    publish_file(out,published,object_publication=pub,prepare_parent=False)
    index=pub.read_json(published);raw_sha=pub.readback_sha256(published)
    assert index==collection.index() and raw_sha==hashlib.sha256(out.read_bytes()).hexdigest()
    summary=dict(schema_version='sse-factor-collection-summary-v1',created_at=datetime.datetime.now().isoformat(),
     exchange='XSHG',end_date='2026-10-30',excluded_dates=['2026-11-02'],dates=683,columns=340,
     stock_days=total,retained_history_days=601,new_days=82,new_stock_days=189695,
     index=dict(path=str(published),sha256=raw_sha,content_sha256=index['content_sha256']),
     acceptance_references=[dict(path=path,sha256=sha,stock_days=document['stock_days']) for (path,sha),document in certificates.items()],
     original_panels_copied=0,collection_roundtrip_passed=True,source_acceptance_bytes_verified=True,
     historical_panel_reread=False,production_revision=state['revision'])
    summary['content_sha256']=content_hash(summary)
    summary_path=control/'summary.json';production.durable_json(summary_path,summary)
    summary_pub=persist/'collections/2026-10-30/summary.json'
    assert pub.read_json(summary_pub,optional=True) is None
    publish_file(summary_path,summary_pub,object_publication=pub,prepare_parent=False)
    assert pub.read_json(summary_pub)==summary and pub.readback_sha256(summary_pub)==hashlib.sha256(summary_path.read_bytes()).hexdigest()
    print(json.dumps(summary))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control",type=pathlib.Path,required=True)
    parser.add_argument("--expected-revision",required=True)
    args=parser.parse_args()
    expected=pathlib.Path("/home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6/takeover-01a19ff8")
    if args.control.parent.resolve(strict=True)!=expected.resolve(strict=True):
        raise ValueError("集合接续控制目录超出本任务范围")
    finalize(args.control,args.expected_revision)


if __name__=="__main__":main()
