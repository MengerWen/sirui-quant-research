"""Bind a qualified execution to immutable receipts from the same science."""
from .formal_factor_run_schedule import validate_performance_gate
from .formal_model328_manifest import content_hash


def validate_continuation(receipt_identity, execution_identity, gate, *, read_receipt):
    execution_fields = {"revision", "business_code", "resource_configs", "input_preflight_content_sha256"}
    def science(identity):
        return {key: value for key, value in identity.items() if key not in execution_fields}
    if (science(receipt_identity) != science(execution_identity) or
            execution_identity.get("performance_policy") != "record_only" or
            not execution_identity.get("revision") or not execution_identity.get("business_code")):
        raise ValueError("continuation scientific input or coverage identity differs")
    validate_performance_gate(gate, execution_identity, read_receipt=read_receipt)
    return execution_identity


def attempt_execution(store, attempt, *, read_receipt):
    document = store.read_json(f"attempts/{attempt}/execution_identity.json", optional=True)
    if document is None:
        return store.identity
    if (document.get("schema_version") != "szse-model328-continuation-execution-v1" or
            document.get("attempt") != attempt or
            document.get("receipt_identity_sha256") != content_hash(store.identity)):
        raise ValueError("continuation execution does not bind its receipt identity/attempt")
    return validate_continuation(store.identity, document["execution_identity"],
        document["performance_gate"], read_receipt=read_receipt)
