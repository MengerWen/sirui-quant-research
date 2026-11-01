"""跨执行版本只复用具有完整数值对照和来源绑定的资格。"""
from .formal_model328_manifest import content_hash

SCHEMA = 'factor-production-execution-compatibility-v1'


def certify_comparison(source, target, comparison, *, source_reference, target_reference):
    for sample in (source, target):
        if (sample.get('business_correctness_passed') is not True or sample.get('resource_passed') is not True
                or sample.get('fresh_process') is not True or sample.get('complete_business_timing') is not True
                or sample.get('profile_instrumented') is not False):
            raise ValueError('执行兼容必须来自完整、无剖析且已验收的实际样本')
    science = source['identity']['scientific_identity']
    if (target['identity']['scientific_identity'] != science or source['columns'] != target['columns']
            or source['date'] != target['date']
            or source['identity']['resource_configs'] != target['identity']['resource_configs']
            or comparison.get('status') != 'accepted' or comparison.get('values_exact') is not True
            or comparison.get('nan_positions_exact') is not True
            or comparison.get('date') != source['date']
            or comparison.get('compared_columns') != len(source['columns'])
            or not comparison.get('old_scientific_evidence_sha256')):
        raise ValueError('执行兼容的科学身份、资源或逐位对照不一致')
    body = dict(schema_version=SCHEMA, status='accepted', scientific_identity=science,
        columns=source['columns'], resource_configs=source['identity']['resource_configs'],
        source_revision=source['identity']['revision'], target_revision=target['identity']['revision'],
        source_business_code=source['identity']['business_code'], target_business_code=target['identity']['business_code'],
        source_sample=source_reference, target_sample=target_reference, comparison=comparison)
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
