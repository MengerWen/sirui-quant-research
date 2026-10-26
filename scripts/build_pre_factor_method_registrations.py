"""生成两市场的相邻 v2 登记及范围；历史登记文件保持独立。"""
from pathlib import Path
import json
import runpy

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.formal_preregister_loader import load_yaml_document
from algobench.formal_model328_manifest import content_hash

ROOT=Path(__file__).resolve().parents[1]


def registry_document():
    from copy import deepcopy
    value=deepcopy(load_yaml_document(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'))
    for number in (26,27):
        old=f'params_set{number}';new=old+'c'
        value['parameter_sets'].pop(old)
        value['parameter_sets'][new]=dict(p=1.,theta_chain_length=1.,c_depth_consumption=1.,
            c_state_response_ratio=1.,cluster_link_seconds=3.11,quantity_gate_fraction=.1,observation='strict_lt_fixed_3.11_seconds')
        for row in value['records']:
            if row.get('base_factor_id')!=f'f{number}':
                continue
            row['record_id']=row['record_id'].replace('_default_v1','_adjacent_v2')
            row['record_version']='v2'
            row['specification_id']=row['specification_id'].replace('_default_v1','_adjacent_v2')
            row['formal_column']=(row['formal_column'].replace('__'+old+'__','__'+new+'__')
                .replace('__'+row['matching']+'__','__match_na__').replace('__score_v1__','__score_v2__'))
            row.update(matching='match_na',params_set_id=new,score_version='score_v2')
        key=next(key for key in value['count_proxy_registry']['source_records'] if key.startswith(f'f{number}_'))
        value['count_proxy_registry']['source_records'][key]=value['count_proxy_registry']['source_records'][key].replace('_default_v1','_adjacent_v2')
    return value


def sse_scope():
    from algobench.formal_sse_calibration import scope_manifest
    old=scope_manifest()
    rows=[]
    for source in old['registrations']:
        row=dict(source)
        payload=json.loads(row['definition_json'])
        payload.update(namespace='sse-public-v7',aggressive_cluster_contract='aggressive_cluster_v2_adjacent',
            aggressive_observation='cluster_end_ts < cutoff - 3.11 seconds',
            pair_price_contract='special_lane_similarity_theta_mkt_v1',
            marketability_method='sse-public-entry-marketability-v1')
        if row['source_column'].startswith(('f26_','f27_')):
            for key in ('source_column','column'):
                first,rest=row[key].split('__',1)
                row[key]=first+'__score_v2__'+rest
            payload.update(source_column=row['source_column'],matching='match_na',score_version='score_v2',
                params_set_id='params_set26c' if row['source_column'].startswith('f26_') else 'params_set27c',
                construction='同侧主动节点；3.11秒闭连接门、10%精确整数数量门；同侧相邻极大连续段；固定严格观察期限。')
        definition=json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':'))
        import hashlib
        digest=hashlib.sha256(definition.encode()).hexdigest()
        row.update(definition_json=definition,definition_sha256=digest,
            registration_identity=f'sse-public-v7:{digest}:{row["column"]}')
        rows.append(row)
    columns=[]
    for column in old['columns']:
        if column.startswith(('f26_','f27_')):
            first,rest=column.split('__',1);column=first+'__score_v2__'+rest
        columns.append(column)
    value={**old,'schema_version':'sse-public-340-calibration-scope-v3','columns':columns,'registrations':rows,
        'parent_content_sha256':old['content_sha256'],'factor_method_version':'adjacent_v2','observation':'strict_lt_fixed_3.11_seconds',
        'marketability_method':'sse-public-entry-marketability-v1'}
    value.pop('content_sha256')
    return {**value,'content_sha256':content_hash(value)}


def main():
    import yaml
    registry=ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'
    registry.write_text(yaml.safe_dump(registry_document(),allow_unicode=True,sort_keys=False),encoding='utf-8')
    from algobench.formal_corrected344_manifest import build_corrected344_manifest
    for name,value in (
        ('open5m_corrected_344_scope_v3.json',build_corrected344_manifest(method_version=3)),
        ('sse_public_340_scope_v3.json',sse_scope())):
        (ROOT/'因子/algobench/configs'/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    main()
