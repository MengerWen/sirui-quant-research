import sys
from pathlib import Path

import nbformat
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from build_open5m_depth_match_report import build_notebooks,plot_scatter,render_html
from algobench.depth_match_registry import depth_match_columns,depth_match_contract
from algobench.depth_match_run import atomic_json


def test_notebooks_all_columns_and_smoke(tmp_path):
    (tmp_path/'evaluation').mkdir()
    pd.DataFrame([{'formal_column':c,'n':40} for c in depth_match_columns()]).to_parquet(tmp_path/'evaluation/daily_ic.parquet')
    atomic_json(tmp_path/'evaluation/evaluation_manifest.json',{'status':'complete','revision':'a'*40})
    index=build_notebooks(tmp_path,'a'*40)
    assert len(index['notebooks'])==24
    for name in index['notebooks']:
        nb=nbformat.read(tmp_path/'notebooks'/name,as_version=4)
        nbformat.validate(nb)
        namespace={}
        for cell in nb.cells:
            if cell.cell_type=='code':
                code=cell.source.replace('Path("..").resolve()',repr(str(tmp_path)))
                exec(compile(code,name,'exec'),namespace)
        assert len(namespace['daily'])==1


def test_scatter_uses_all_finite_points_and_constant_ols(tmp_path):
    x=np.arange(100,dtype=float);y=2*x+1;x[-1]=np.nan
    evidence=plot_scatter(x,y,tmp_path/'scatter.png')
    assert evidence['full_points']==evidence['zoom_points']==99
    assert evidence['fit_n']==99
    assert (tmp_path/'scatter.png').is_file()


def test_offline_html_search_and_period_controls():
    html=render_html(depth_match_contract(),[],[],{'audit.json':'e30='},'a'*40)
    for token in ('dm01_exact_buy','dm12_persistent_sell','type="date"','download','buy','sell','累计 IC'):
        assert token in html
    assert '<script src=' not in html


def test_full_synthetic_report_pipeline(tmp_path):
    from algobench.depth_match_run import commit_day,file_hash
    from algobench.depth_match_registry import depth_match_registry_hash
    from algobench.depth_match_evaluation import evaluate_frames,LABEL
    from evaluate_open5m_depth_match import write_evaluation
    from build_open5m_depth_match_report import build_report
    from nbclient import NotebookClient
    import os
    root=Path(os.environ.get('DM_SYNTHETIC_SMOKE_ROOT',str(tmp_path)))
    root.mkdir(parents=True,exist_ok=True)
    day='2026-04-01';codes=[f'{i:06d}' for i in range(40)];revision='a'*40
    p=pd.DataFrame([dict(date=day,code=code,**{c:(0. if c.startswith('dm04') else i/80) for c in depth_match_columns()}) for i,code in enumerate(codes)])
    d=p[['date','code']].copy();d['N']=80;d['buy_orders']=40;d['sell_orders']=40
    for c in depth_match_columns():
        d[c+'__numerator']=p[c]*80;d[c+'__observable']=40;d[c+'__unknown']=0
    identity=dict(date=day,codes=codes,revision=revision,registry_hash=depth_match_registry_hash(),config_hash='b'*64)
    commit_day(root/'panel/days'/day,identity,p,d,{'expected_stocks':40,'completed_stocks':40,'failed_stocks':0})
    atomic_json(root/'panel/run_manifest.json',dict(status='complete',revision=revision,config_hash='b'*64,
        dates=[day],benchmark=True,columns=list(depth_match_columns()),
        day_manifests={day:file_hash(root/'panel/days'/day/'manifest.json')}))
    l=p[['date','code']].copy();l[LABEL]=np.linspace(-.02,.02,40)
    path=root/'labels/days'/f'{day}.parquet';path.parent.mkdir(parents=True);l.to_parquet(path,index=False)
    relative=path.relative_to(root).as_posix();h=file_hash(path)
    atomic_json(root/'labels/label_inventory.json',dict(status='complete',revision=revision,
        panel_manifest_hash=file_hash(root/'panel/run_manifest.json'),files={relative:h},
        days=[dict(date=day,target_path=relative,target_hash=h)]))
    results=evaluate_frames(p,l,d)
    write_evaluation(root,results,revision,{'synthetic':True},0.)
    report=build_report(root,revision)
    assert (root/report['html']).is_file()
    for c in depth_match_columns():assert c in (root/report['html']).read_text(encoding='utf-8')
    nb=nbformat.read(root/'notebooks'/f'{depth_match_columns()[0]}.ipynb',as_version=4)
    client=NotebookClient(nb,timeout=60,kernel_name='python3',resources={'metadata':{'path':str(root/'notebooks')}})
    client.execute()
    assert nb.cells[-1].execution_count==1
    atomic_json(root/'SYNTHETIC_SMOKE.json',dict(synthetic=True,all_columns=24,notebook_kernel_smoke=True,
        independent_ic_passed=results['independent_ic_audit']['passed'],report=report['html']))
