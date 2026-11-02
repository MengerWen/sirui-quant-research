"""跨执行版本只复用具有完整数值对照和来源绑定的资格。"""
from .formal_model328_manifest import content_hash

SCHEMA = 'factor-production-execution-compatibility-v1'

EXECUTION_FIELDS = frozenset({'bounded_day_overlap','bounded_pool_days','raw_parent_buffer_limit_bytes'})
SHARD_EXECUTION_FIELDS = frozenset({'enabled','max_shards','minimum_input_rows','minimum_candidate_pairs',
    'target_pairs_per_shard','memory_mib_per_shard','memory_bytes_per_input_row','memory_reserve_mib',
    'admission_wait_seconds','serialize_heavy_stocks','bbo_side_partition_minimum_pairs'})


def execution_resource_change(source, target):
    """只允许已通过完整对照的派发、分片和回收配置变化。"""
    if source == target:
        return None
    def fixed(profile):
        result={key:value for key,value in profile.items() if key not in EXECUTION_FIELDS}
        shard={key:value for key,value in profile.get('production_pair_sharding',{}).items()
            if key not in SHARD_EXECUTION_FIELDS}
        result.pop('production_pair_sharding',None)
        if shard:result['production_pair_sharding']=shard
        return result
    if fixed(source)!=fixed(target):
        raise ValueError('执行兼容不能改变未登记的资源或算法配置')
    from .formal_model328_sources import resource_settings
    for profile in (source,target):
        resource_settings(profile)
        maximum=profile.get('bounded_day_overlap',1)
        lifetime=profile.get('bounded_pool_days',1)
        if (type(maximum) is not int or maximum not in (1,2)
                or type(lifetime) is not int or not maximum<=lifetime<=8):
            raise ValueError('执行兼容的有界工作池配置无效')
        buffer_bytes=profile.get('raw_parent_buffer_limit_bytes',0)
        if type(buffer_bytes) is not int or not 0 <= buffer_bytes <= 1024**3:
            raise ValueError('执行兼容的父缓冲上限必须在一GiB以内')
    changes=[key for key in sorted(EXECUTION_FIELDS) if source.get(key)!=target.get(key)]
    for key in sorted(SHARD_EXECUTION_FIELDS):
        if source.get('production_pair_sharding',{}).get(key)!=target.get('production_pair_sharding',{}).get(key):
            changes.append('production_pair_sharding.'+key)
    return dict(source_sha256=content_hash(source),target_sha256=content_hash(target),changed_paths=changes)


def certify_comparison(source, target, comparison, *, source_reference, target_reference):
    for sample in (source, target):
        if (sample.get('business_correctness_passed') is not True or sample.get('resource_passed') is not True
                or sample.get('fresh_process') is not True or sample.get('complete_business_timing') is not True
                or sample.get('profile_instrumented') is not False):
            raise ValueError('执行兼容必须来自完整、无剖析且已验收的实际样本')
    science = source['identity']['scientific_identity']
    resource_change=execution_resource_change(source['identity']['resource_configs'],target['identity']['resource_configs'])
    if (target['identity']['scientific_identity'] != science or source['columns'] != target['columns']
            or source['date'] != target['date']
            or comparison.get('status') != 'accepted' or comparison.get('values_exact') is not True
            or comparison.get('nan_positions_exact') is not True
            or comparison.get('date') != source['date']
            or comparison.get('compared_columns') != len(source['columns'])
            or not comparison.get('old_scientific_evidence_sha256')):
        raise ValueError('执行兼容的科学身份、资源或逐位对照不一致')
    body = dict(schema_version=SCHEMA, status='accepted', scientific_identity=science,
        columns=source['columns'], resource_configs=target['identity']['resource_configs'],
        source_revision=source['identity']['revision'], target_revision=target['identity']['revision'],
        source_business_code=source['identity']['business_code'], target_business_code=target['identity']['business_code'],
        source_sample=source_reference, target_sample=target_reference, comparison=comparison)
    if resource_change is not None:
        body.update(source_resource_configs=source['identity']['resource_configs'],
            execution_resource_change=resource_change)
    return {**body, 'content_sha256':content_hash(body)}


def validate_compatibility(document, *, source_revision, target_revision, target_business_code,
                           scientific_identity, resources, source_sample_sha256, read_reference, columns=None):
    body = {key:value for key,value in document.items() if key != 'content_sha256'}
    if (document.get('schema_version') != SCHEMA or document.get('status') != 'accepted'
            or document.get('content_sha256') != content_hash(body)
            or document.get('source_revision') != source_revision or document.get('target_revision') != target_revision
            or document.get('target_business_code') != target_business_code
            or document.get('scientific_identity') != scientific_identity or document.get('resource_configs') != resources
            or document.get('source_sample', {}).get('sha256') != source_sample_sha256
            or columns is not None and document.get('columns')!=list(columns)):
        raise ValueError('执行兼容凭证与原版本、当前源码、参数、资源或原样本不一致')
    source, target = (read_reference(document[key]) for key in ('source_sample','target_sample'))
    expected = certify_comparison(source,target,document['comparison'],
        source_reference=document['source_sample'],target_reference=document['target_sample'])
    if expected != document:
        raise ValueError('执行兼容样本与凭证不一致')
    return target
