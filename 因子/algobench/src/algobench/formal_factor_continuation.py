"""Bind a qualified execution to immutable receipts from the same science."""
from .formal_factor_run_schedule import validate_performance_gate
from .formal_model328_manifest import content_hash


def validate_same_science(receipt_identity, execution_identity):
    execution_fields = {"revision", "business_code", "resource_configs", "input_preflight_content_sha256"}
    def science(identity):
        return {key: value for key, value in identity.items() if key not in execution_fields}
    if (science(receipt_identity) != science(execution_identity) or
            execution_identity.get("performance_policy") != "record_only" or
            not execution_identity.get("revision") or not execution_identity.get("business_code")):
        raise ValueError("continuation scientific input or coverage identity differs")
    return execution_identity


def validate_continuation(receipt_identity, execution_identity, gate, *, read_receipt):
    validate_same_science(receipt_identity,execution_identity)
    validate_performance_gate(gate, execution_identity, read_receipt=read_receipt)
    return execution_identity


CORRECTED344_CONTROL_FILES = frozenset({
    'scripts/_storage_reads.py',
    'scripts/run_open5m_kernel_campaign.py',
    'scripts/run_corrected344_factor_production.py',
    'scripts/release_model328_order_audits.py',
    'scripts/compact_accepted_day_details.py',
    'scripts/run_corrected344_factor_production.sh',
    'scripts/build_szse_model328_performance_gate.py',
    '因子/algobench/src/algobench/formal_factor_continuation.py',
    '因子/algobench/src/algobench/formal_accepted_detail_retention.py',
})


def validate_corrected344_continuation(original,execution,*,read_receipt):
    validate_same_science(original,execution)
    if (original.get('schema_version') != 'corrected-344-production-run-v1'
            or original['resource_configs'] != execution['resource_configs']):
        raise ValueError('corrected344 continuation resource or schema identity differs')
    files = []
    for identity in (original,execution):
        code = identity['business_code']
        if not code.get('files') or code.get('sha256') != content_hash(code['files']):
            raise ValueError('corrected344 continuation code inventory differs')
        mapped = {row['path']:row['sha256'] for row in code['files']}
        if len(mapped) != len(code['files']):
            raise ValueError('corrected344 continuation code paths are duplicated')
        files.append(mapped)
    backend = lambda identity: {k:v for k,v in identity['business_code'].items() if k not in ('files','sha256')}
    if backend(original) != backend(execution):
        raise ValueError('corrected344 continuation backend identity differs')
    before,after = files
    changed = {name for name in before.keys()|after.keys() if before.get(name) != after.get(name)}
    if not changed <= CORRECTED344_CONTROL_FILES:
        raise ValueError('corrected344 continuation changes a scoring dependency')
    sample = read_receipt(execution['selected_trial'])
    if (sample.get('schema_version') != 'szse-model328-complete-process-sample-v1'
            or sample.get('source') != 'model328' or sample.get('role') != 'optimized'
            or sample.get('date') not in execution['canonical_dates']
            or not 0 < sample.get('business_wall_seconds',float('inf')) < float('inf')
            or sample.get('business_correctness_passed') is not True or sample.get('resource_passed') is not True
            or sample.get('fresh_process') is not True or sample.get('complete_business_timing') is not True
            or sample.get('profile_instrumented') is not False
            or sample.get('columns') != execution['model_columns'] or len(execution['model_columns']) != 344
            or sample.get('identity',{}).get('scientific_identity') != execution['scientific_identity']
            or sample.get('identity',{}).get('resource_configs') != execution['resource_configs']):
        raise ValueError('corrected344 continuation lacks the accepted selected full-day sample')
    return execution


def attempt_execution(store, attempt, *, read_receipt):
    document = store.read_json(f"attempts/{attempt}/execution_identity.json", optional=True)
    if document is None:
        return store.identity
    if (document.get("schema_version") not in {"szse-model328-continuation-execution-v1","corrected-344-production-continuation-v1"} or
            document.get("attempt") != attempt or
            document.get("receipt_identity_sha256") != content_hash(store.identity)):
        raise ValueError("continuation execution does not bind its receipt identity/attempt")
    if document['schema_version'] == 'corrected-344-production-continuation-v1':
        return validate_corrected344_continuation(store.identity,document['execution_identity'],read_receipt=read_receipt)
    return validate_continuation(store.identity, document["execution_identity"],
        document["performance_gate"], read_receipt=read_receipt)
