"""Publish verified experiment panels through the frozen result reader's receipt contract."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from algobench.artifact_io import ObjectPublication, publish_file, sha256
from algobench.formal_factor_collection import FactorCollection
from algobench.formal_factor_run_schedule import ReceiptStore, business_clock
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import merge_factor_sources, publish_source, source_panel_frame
from algobench.formal_production_audit import read_accepted_day_audit
from algobench.ml.artifacts import atomic_write_json
from algobench.object_reference_barrier import publication_operation


class _ExperimentPublication(ObjectPublication):
    native_parquet_uploads = True
    native_readback_max_bytes = 16 * 1024**2

    @publication_operation
    def create_run_identity(self, root, hot_root, identity):
        reader = self._native_reader()
        if not reader.objects.absent(reader.key(root)) or self.directory_has_entries(root):
            raise ValueError("native experimental output prefix already has objects")
        local = hot_root / "run_identity.json"
        target = root / local.name
        atomic_write_json(local, identity)
        reader.upload_control_file(local, target, create_only=True)
        if self.readback_sha256(target) != sha256(local):
            raise ValueError("native experimental run identity differs after readback")


class _ExperimentReceiptStore(ReceiptStore):
    @publication_operation
    def _hash(self, path):
        return self.publisher._native_reader().verified_reference_sha256(path)


SOURCE_READ_WORKERS = 4


def publish_experiment_panels(target, hot, *, day, manifest, scientific_identity, execution,
                              panels, audits, merged, order_maxima_path, f40_audit_path, production_audit, evidence, resources,
                              validate_readback, started):
    phase_seconds = {}
    phase_started = business_clock()

    def complete_phase(name):
        nonlocal phase_started
        now = business_clock()
        phase_seconds[name] = now - phase_started
        phase_started = now

    account = _ExperimentPublication("/home/wangly/hdd-store", "sirui-wangly/wangly", native_control_reads=True)
    namespace = Path(account.mount_root) / "outputs/sirui/published/szse-model328-factor-bank/szse344-cpp-20261120-01a1f4b7"
    target = Path(target)
    if target.parent != namespace or not target.name.startswith("native-panel-"):
        raise ValueError("native experiment publication requires a fresh task-specific panel prefix")
    attempt = target.name
    if not attempt.replace("-", "").isalnum():
        raise ValueError("native experimental day output has an invalid name")
    codes = merged["code"].tolist()
    identity = dict(schema_version="szse344-native-experiment-panel-run-v1", canonical_dates=[day], priority_dates=[],
        model_columns=list(merged.columns[2:]), stock_keys_sha256={day: content_hash(codes)},
        scientific_identity=scientific_identity, execution=execution, acceptance_scope="experiment_panels_and_retained_diagnostics")
    store = _ExperimentReceiptStore(target, hot, identity, manifest, publisher=account, source_read_workers=SOURCE_READ_WORKERS)
    account.create_run_identity(store.root, store.hot_root, identity)
    complete_phase("run_identity")
    maxima_target = store.root / "native_diagnostics" / day / "old-order-maxima.parquet"
    f40_target = maxima_target.with_name(f40_audit_path.name)

    def publish_and_accept(source):
        verified = dict(scope=identity["acceptance_scope"], panels_exact=True,
                        comparison=evidence["sources"][source])

        def prepare_source(limits):
            return publish_source(store, day, source, attempt, panels[source], audits[source], verified, execution,
                                  limits, prepare_mounted_parent=False, keep_staged_panel=True)

        if source == "old":
            diagnostics = {"order_maxima": (order_maxima_path, maxima_target),
                           "f40_matching_digests": (f40_audit_path, f40_target)}
            for role, (local, remote) in diagnostics.items():
                verified[role] = dict(path=str(remote), sha256=sha256(local))
            verified["production_audits"] = [production_audit]
            scheduler = resources["scheduler"]
            workers = min(4, scheduler["derived_publication_workers"])

            def publish_diagnostic(role):
                local, remote = diagnostics[role]
                publish_file(local, remote, expected_sha256=verified[role]["sha256"],
                             object_publication=account, remove_source=False, prepare_parent=False)

            if workers >= 3:
                limits = {**resources, "scheduler": {**scheduler, "derived_publication_workers": workers - 2}}
                with ThreadPoolExecutor(max_workers=2) as writer:
                    pending = [writer.submit(publish_diagnostic, role) for role in diagnostics]
                    receipt = prepare_source(limits)
                    for task in pending:
                        task.result()
            else:
                for role in diagnostics:
                    publish_diagnostic(role)
                receipt = prepare_source(resources)
            receipt["artifacts"].extend(dict(role=role, **verified[role]) for role in diagnostics)
        else:
            receipt = prepare_source(resources)
        store.accept(receipt)
        return source, verified

    # 每个来源写入独立目录，其各四个对象共用本日的 16 路上限。
    with ThreadPoolExecutor(max_workers=4) as writers:
        source_evidence = dict(writers.map(publish_and_accept, panels))
    complete_phase("sources")
    merged_receipt = merge_factor_sources(store, day, attempt, codes=codes, started=started,
                                          prepare_parent=False, use_staged_panels=True)
    merged_artifact = next(row for row in merged_receipt["artifacts"] if row["role"] == "panel")
    validate_readback(merged, source_panel_frame(store, merged_artifact))
    complete_phase("merge_and_readback")
    merged_receipt = store.accept_completed_day(
        merged_receipt, started=started, fresh_sources=True)
    complete_phase("day_commit")
    # The completed day still goes through the standard reader's full artifact verification.
    readback = ReceiptStore(target, hot, identity, manifest, publisher=account,
                            source_read_workers=SOURCE_READ_WORKERS)
    restored = FactorCollection([readback], exchange="XSHE").read_day(day)
    validate_readback(merged, restored)
    restored_audit, _ = read_accepted_day_audit(readback, day)
    if restored_audit != production_audit:
        raise ValueError("the original production auditing reader returned different native evidence")
    receipt_sha256 = readback.receipt_hash(day, "model328")
    complete_phase("accepted_reader")
    return dict(root=str(store.root), run_identity_sha256=store.identity_hash, scope=identity["acceptance_scope"],
        day_receipt_sha256=receipt_sha256, source_receipts=merged_receipt["source_receipts"],
        order_maxima_sha256=source_evidence["old"]["order_maxima"]["sha256"],
        f40_matching_digests_sha256=source_evidence["old"]["f40_matching_digests"]["sha256"],
        phase_seconds=phase_seconds, business_wall_seconds=phase_started-started)
