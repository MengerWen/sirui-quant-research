"""Canonical coverage, priority order and durable per-source factor receipts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re

from .formal_model328_manifest import content_hash, source_columns, SOURCE_COUNTS
from .ml.artifacts import atomic_write_json, sha256_file
from .artifact_io import publish_file

SOURCES = tuple(SOURCE_COUNTS)
FATAL_FAILURES = frozenset({"oom", "guard", "watchdog", "global_contract", "database", "trading_window", "performance"})


def business_clock():
    from sirui_trading_window import active_monotonic
    return active_monotonic()


def performance_required(identity):
    policy = identity.get("performance_policy", "strict")
    if policy not in {"strict", "record_only"}:
        raise ValueError("unknown factor performance policy")
    return policy == "strict"


def ordered_dates(canonical, priority):
    canonical, priority = tuple(canonical), tuple(priority)
    if not canonical or canonical != tuple(sorted(set(canonical))):
        raise ValueError("canonical dates must be sorted and unique")
    for day in (*canonical, *priority):
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("date must be canonical ISO text")
    if len(priority) != len(set(priority)) or not set(priority) <= set(canonical):
        raise ValueError("priority dates are duplicated or outside canonical coverage")
    return priority + tuple(day for day in canonical if day not in priority)


def load_priority_dates(path):
    raw = Path(path).read_text(encoding="utf-8")
    value = json.loads(raw) if raw.lstrip().startswith(("[", "{")) else raw.splitlines()
    if isinstance(value, dict):
        value = value["priority_dates"]
    if not isinstance(value, list) or any(not isinstance(day, str) for day in value):
        raise ValueError("priority file must contain a date list")
    return tuple(value)


def apply_plan_priority(plans, priority, canonical):
    order = ordered_dates(canonical, priority)
    positions = {day: i for i, day in enumerate(order)}
    if any(plan.date not in positions for plan in plans):
        raise ValueError("query plan date lies outside canonical coverage")
    return sorted(plans, key=lambda plan: positions[plan.date])


class ReceiptStore:
    """Publish data before the commit marker; resume rechecks bytes and scope."""
    def __init__(self, root, hot_root, identity, manifest, *, publisher=None, source_read_workers=1):
        self.root = Path(os.path.abspath(root)) if publisher else Path(root).resolve()
        self.hot_root = Path(hot_root).resolve()
        if publisher:
            publisher.target(self.root / "run_identity.json")
        if self.root == self.hot_root or self.root in self.hot_root.parents or self.hot_root in self.root.parents:
            raise ValueError("hot receipts and durable results must be disjoint")
        if type(source_read_workers) is not int or not 1 <= source_read_workers <= len(SOURCES):
            raise ValueError("source read workers outside the four-source budget")
        self.source_read_workers = source_read_workers
        self.identity, self.manifest, self.publisher = identity, manifest, publisher
        self.identity_hash = content_hash(identity)

    def read_sources(self, read, *, sources=SOURCES):
        if self.source_read_workers == 1:
            return [read(source) for source in sources]
        with ThreadPoolExecutor(max_workers=self.source_read_workers) as workers:
            return list(workers.map(read, sources))

    def _hash(self, path):
        from .formal_accepted_detail_retention import current_hash
        return current_hash(path, self.publisher)

    def read_json(self, relative, *, optional=False):
        path = self.root / relative
        if self.publisher:
            return self.publisher.read_json(path, optional=optional)
        if optional and not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def write_json(self, relative, document):
        relative = Path(relative)
        target = (Path(os.path.abspath(self.root / relative)) if self.publisher else
            (self.root / relative).resolve())
        if self.root not in target.parents:
            raise ValueError("receipt target escapes run root")
        local = self.hot_root / relative
        atomic_write_json(local, document)
        return publish_file(local, target, object_publication=self.publisher,
            prepare_parent=not bool(self.publisher))

    def _base(self, day, source):
        if day not in self.identity["canonical_dates"] or source not in (*SOURCES, "model328"):
            raise ValueError("receipt date/source lies outside run identity")
        return Path("day_receipts") / day / source

    def state(self, day, source, status, *, attempt, **detail):
        if status not in {"pending", "running", "computed", "accepted", "failed"}:
            raise ValueError("unknown source state")
        if status == "accepted":
            raise ValueError("accepted state requires a complete verified receipt")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", attempt):
            raise ValueError("attempt must be a safe task-local identifier")
        document = dict(date=day, source=source, status=status, attempt=attempt,
                        run_identity_sha256=self.identity_hash, **detail)
        self.write_json(Path("attempts") / attempt / "source_states" / day / (source + ".json"), document)
        return self.write_json(self._base(day, source) / "state.json", document)

    def validate_receipt(self, receipt):
        day, source = receipt["date"], receipt["source"]
        self._base(day, source)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", receipt.get("attempt", "")):
            raise ValueError("accepted receipt attempt must be a safe task-local identifier")
        if receipt.get("run_identity_sha256") != self.identity_hash or receipt.get("status") != "accepted":
            raise ValueError("accepted source identity/status differs")
        expected = ([item["model_column"] for item in self.manifest["features"]] if source == "model328"
                    else list(source_columns(self.manifest, source)))
        if receipt.get("columns") != expected or receipt.get("stock_keys_sha256") != self.identity["stock_keys_sha256"][day]:
            raise ValueError("source columns or stock-day coverage differs")
        artifacts = receipt.get("artifacts", [])
        if not {"panel", "audit", "manifest"} <= {item["role"] for item in artifacts}:
            raise ValueError("source receipt is missing panel/audit/manifest")
        paths = []
        for item in artifacts:
            path = Path(os.path.abspath(item["path"])) if self.publisher else Path(item["path"]).resolve()
            from .formal_accepted_detail_retention import matches_identity
            if self.root not in path.parents or not matches_identity(path, item["sha256"], self._hash(path)):
                raise ValueError("source artifact path/hash differs")
            paths.append(path)
        if len(paths) != len(set(paths)):
            raise ValueError("source receipt contains duplicate artifacts")
        if receipt.get("business_correctness_passed") is not True or receipt.get("resource_passed") is not True:
            raise ValueError("source correctness/resource acceptance is missing")
        if source == "model328":
            pressure = day in self.identity["priority_dates"]
            seconds = receipt.get("business_wall_seconds")
            if receipt.get("date_class") != ("pressure" if pressure else "ordinary") or not isinstance(seconds, (int, float)) or not 0 < seconds < float("inf"):
                raise ValueError("merged day timing/classification differs")
            source_hashes = self.read_sources(lambda name: (name, self.receipt_hash(day, name)))
            if receipt.get("source_receipts") != dict(source_hashes):
                raise ValueError("merged day does not bind all four accepted sources")
            if pressure:
                if receipt.get("performance_target_kind") != "best_effort":
                    raise ValueError("pressure day must use its fixed best-effort contract")
            elif receipt.get("requires_completion_timing") and not receipt.get("completion_timing"):
                if receipt.get("performance_passed") is not None:
                    raise ValueError("day performance is pending the durable completion clock")
            elif receipt.get("performance_passed") is not (seconds <= 300. and receipt.get("complete_business_timing", True)):
                raise ValueError("ordinary day performance result differs from 300-second limit")
        return receipt

    def accept(self, receipt):
        receipt = self.validate_receipt(receipt)
        base = self._base(receipt["date"], receipt["source"])
        digest = self.write_json(base / "receipt.json", receipt)
        self.write_json(base / "COMMIT.json", dict(receipt_sha256=digest, run_identity_sha256=self.identity_hash))
        self.write_json(Path("attempts") / receipt["attempt"] / "source_states" / receipt["date"] / (receipt["source"] + ".json"),
            dict(date=receipt["date"], source=receipt["source"], status="accepted", attempt=receipt["attempt"],
                 receipt_sha256=digest, run_identity_sha256=self.identity_hash))
        return digest

    def accept_completed_day(self, receipt, *, started, fresh_sources, clock=business_clock, finalize=None):
        """Close the clock after accepted data, receipts and COMMIT readback."""
        receipt = {**receipt, "requires_completion_timing": True, "performance_passed": None,
                   "complete_business_timing": False}
        digest = self.accept(receipt)
        finished = clock()
        base = self._base(receipt["date"], "model328")
        timing = dict(date=receipt["date"], attempt=receipt["attempt"], run_identity_sha256=self.identity_hash,
            receipt_sha256=digest, start_active_seconds=started, finish_active_seconds=finished,
            business_wall_seconds=finished-started, complete_business_timing=bool(fresh_sources and finalize is None),
            finalization_pending=finalize is not None,
            boundary="first source work through verified durable day COMMIT; repair stages are identified separately")
        self.write_json(base / "completion_timing.json", timing)
        if finalize is not None:
            self.load(receipt["date"], "model328")
            finalize(self, receipt["date"])
            finished = clock()
            timing.update(finish_active_seconds=finished, business_wall_seconds=finished-started,
                complete_business_timing=bool(fresh_sources), finalization_pending=False,
                boundary="first source work through verified durable day COMMIT and accepted-order audit release")
            self.write_json(base / "completion_timing.json", timing)
        return self.load(receipt["date"], "model328")

    def load(self, day, source):
        accepted = self.load_with_sha256(day, source)
        return None if accepted is None else accepted[0]

    def load_with_sha256(self, day, source):
        """Return the validated receipt and the digest bound by its commit marker."""
        base = self._base(day, source)
        document = self.read_json(base / "COMMIT.json", optional=True)
        if document is None:
            return None
        expected_digest = document.get("receipt_sha256")
        if document.get("run_identity_sha256") != self.identity_hash:
            raise ValueError("source commit marker hash/identity differs")
        path = self.root / base / "receipt.json"
        publisher = self.publisher
        if publisher:
            receipt, digest = publisher.read_json(path, with_sha256=True)
        else:
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
        if digest != expected_digest:
            raise ValueError("source commit marker hash/identity differs")
        if not publisher:
            receipt = json.loads(raw.decode("utf-8"))
        if source == "model328" and receipt.get("requires_completion_timing"):
            timing = self.read_json(base / "completion_timing.json", optional=True)
            if timing is None: return None
            if (timing.get("receipt_sha256") != digest or
                    timing.get("run_identity_sha256") != self.identity_hash or timing.get("date") != day or
                    timing.get("attempt") != receipt["attempt"] or timing.get("business_wall_seconds") !=
                    timing.get("finish_active_seconds", 0)-timing.get("start_active_seconds", 0)):
                raise ValueError("day completion timing receipt identity/clock differs")
            receipt = {**receipt, "business_wall_seconds": timing["business_wall_seconds"],
                "complete_business_timing": timing["complete_business_timing"], "completion_timing": timing,
                "performance_passed": day in self.identity["priority_dates"] or
                    (timing["complete_business_timing"] and timing["business_wall_seconds"] <= 300.)}
        receipt = self.validate_receipt(receipt)
        if (receipt["date"], receipt["source"]) != (day, source):
            raise ValueError("source receipt key differs")
        return receipt, digest

    def receipt_hash(self, day, source):
        accepted = self.load_with_sha256(day, source)
        if accepted is None:
            raise ValueError("source has no accepted commit")
        return accepted[1]


def gate_execution_contract(identity):
    if "business_code" not in identity: return identity
    return {k: v for k, v in identity.items() if k not in {"revision", "input_preflight_content_sha256"}}


def validate_performance_gate(gate, identity, *, read_receipt):
    if gate.get("status") != "accepted" or gate_execution_contract(gate.get("identity", {})) != gate_execution_contract(identity):
        raise ValueError("performance gate identity/status differs")
    if not performance_required(identity):
        if gate.get("performance_policy") != "record_only":
            raise ValueError("recorded performance gate policy differs")
        sample = read_receipt(gate["sample"])
        equivalent = gate.get("equivalence", {})
        if (sample.get("source") != "model328" or sample.get("date") not in identity["canonical_dates"] or
                sample.get("date_class") != "ordinary" or sample.get("date") in identity["priority_dates"] or
                sample.get("columns") != identity["model_columns"] or
                gate_execution_contract(sample.get("identity", {})) != gate_execution_contract(identity) or
                sample.get("role") != "optimized" or sample.get("fresh_process") is not True or
                sample.get("complete_business_timing") is not True or sample.get("profile_instrumented") is not False or
                not sample.get("business_correctness_passed") or not sample.get("resource_passed") or
                not 0 < sample.get("business_wall_seconds", float("inf")) < float("inf") or
                set(sample.get("source_receipts", {})) != set(SOURCES) or
                equivalent.get("status") != "accepted" or equivalent.get("date") != sample["date"] or
                equivalent.get("compared_columns") != len(identity["model_columns"]) or
                equivalent.get("values_exact") is not True or equivalent.get("nan_positions_exact") is not True or
                not equivalent.get("old_scientific_evidence_sha256")):
            raise ValueError("recorded performance requires a complete correct/resource-accepted equivalent sample")
        return gate
    samples = gate.get("ordinary_samples", {})
    if len(samples) != 3:
        raise ValueError("performance gate requires three ordinary sample dates")
    for day, runs in samples.items():
        if day in identity["priority_dates"] or day not in identity["canonical_dates"] or len(runs) < 3:
            raise ValueError("ordinary sample classification or repetition count differs")
        attempts = set()
        for item in runs:
            receipt = read_receipt(item)
            if (receipt.get("date") != day or receipt.get("date_class") != "ordinary" or
                    receipt.get("source") != "model328" or receipt.get("columns") != identity["model_columns"] or
                    not receipt.get("business_correctness_passed") or not receipt.get("resource_passed") or
                    not receipt.get("performance_passed") or not 0 < receipt.get("business_wall_seconds", float("inf")) <= 300. or
                    gate_execution_contract(receipt.get("identity", {})) != gate_execution_contract(identity) or receipt.get("fresh_process") is not True or
                    receipt.get("complete_business_timing") is not True or receipt.get("profile_instrumented") is not False or
                    set(receipt.get("source_receipts", {})) != set(SOURCES)):
                raise ValueError("ordinary sample is incomplete or exceeds 300 seconds")
            attempt = receipt.get("attempt")
            if not attempt or attempt in attempts:
                raise ValueError("ordinary samples must use independent attempts")
            attempts.add(attempt)
    comparisons = gate.get("pressure_comparisons", {})
    if set(comparisons) != set(identity["priority_dates"]):
        raise ValueError("performance gate pressure comparisons are incomplete")
    for day, item in comparisons.items():
        if not item.get("output_equivalent") or not item.get("bottleneck_evidence"):
            raise ValueError("pressure comparison lacks equivalence or optimization evidence")
        for name in ("baseline", "optimized"):
            receipt = read_receipt(item[name])
            if (receipt.get("date") != day or receipt.get("source") != "model328" or
                    receipt.get("date_class") != "pressure" or not receipt.get("business_correctness_passed") or
                    not receipt.get("resource_passed") or not receipt.get("complete_business_timing") or
                    receipt.get("columns") != identity["model_columns"] or not receipt.get("fresh_process") or
                    receipt.get("profile_instrumented") is not False or
                    set(receipt.get("source_receipts", {})) != set(SOURCES)):
                raise ValueError("pressure comparison lacks a complete correct/resource-accepted day")
            observed = receipt.get("identity", {})
            if (observed.get("scientific_identity") != identity.get("scientific_identity") or
                    observed.get("resource_configs") != identity.get("resource_configs") or
                    (name == "optimized" and gate_execution_contract(observed) != gate_execution_contract(identity))):
                raise ValueError("pressure comparison scientific/resource identity differs")
    return gate


class FactorController:
    def __init__(self, store, *, adapters, merge_day, attempt, performance_gate, read_gate_receipt,
                 clock=business_clock, finalize_day=None):
        if set(adapters) != set(SOURCES):
            raise ValueError("factor controller requires all four source adapters")
        validate_performance_gate(performance_gate, store.identity, read_receipt=read_gate_receipt)
        self.store, self.adapters, self.merge_day, self.attempt = store, adapters, merge_day, attempt
        self.clock = clock
        self.finalize_day = finalize_day

    def run(self, *, repair_dates=()):
        failed, accepted, stopped = [], [], False
        pressure = self.store.identity["priority_dates"]
        dates = ordered_dates(self.store.identity["canonical_dates"], pressure)
        if repair_dates:
            if not set(repair_dates) <= set(dates) or len(set(repair_dates)) != len(repair_dates):
                raise ValueError("repair dates lie outside the run or are duplicated")
            dates = tuple(day for day in dates if day in repair_dates)
        for day in dates:
            if day not in pressure and any(self.store.load(p, "model328") is None for p in pressure):
                break
            existing = self.store.load(day, "model328")
            if existing is not None and self.finalize_day is not None:
                self.finalize_day(self.store, day)
                timing = existing.get("completion_timing", {})
                if timing.get("finalization_pending"):
                    timing = {**timing, "finalization_pending": False, "complete_business_timing": False,
                        "boundary": "accepted-day finalization repair; complete fresh-process timing unavailable"}
                    self.store.write_json(self.store._base(day, "model328") / "completion_timing.json", timing)
                    existing = self.store.load(day, "model328")
            if existing is not None and existing["date_class"] == "ordinary" and not existing["performance_passed"] and performance_required(self.store.identity):
                failed.append(dict(date=day, source="model328", failure_kind="performance", attempt=self.attempt,
                    reason="complete-day performance must be reaccepted after optimization"))
                stopped = True
                break
            if existing is not None and (existing["date_class"] == "pressure" or existing["performance_passed"] or not performance_required(self.store.identity)):
                accepted.append(day)
                continue
            day_failed = False
            fresh_sources = all(self.store.load(day, name) is None for name in SOURCES)
            day_started = self.clock()
            for source in SOURCES:
                if self.store.load(day, source) is not None:
                    continue
                state = self.store.read_json(self.store._base(day, source) / "state.json", optional=True)
                if state is not None:
                    if state.get("attempt") == self.attempt and state.get("status") in {"running", "computed", "failed"}:
                        failed.append(dict(date=day, source=source, failure_kind="interrupted", attempt=self.attempt))
                        day_failed = True
                        continue
                self.store.state(day, source, "running", attempt=self.attempt)
                phase = "scoring"
                try:
                    receipt = self.adapters[source](day, self.attempt, self.store)
                    self.store.state(day, source, "computed", attempt=self.attempt)
                    phase = "acceptance"
                    self.store.accept(receipt)
                except Exception as error:
                    kind = getattr(error, "failure_kind", "global_contract" if phase == "acceptance" else "date_local")
                    failure = dict(date=day, source=source, attempt=self.attempt, failure_kind=kind,
                                   error_type=type(error).__name__, error=str(error))
                    self.store.state(day, source, "failed", **{k:v for k,v in failure.items() if k not in {"date", "source"}})
                    failed.append(failure)
                    day_failed = True
                    if kind in FATAL_FAILURES:
                        stopped = True
                        break
            if stopped:
                break
            if day_failed:
                continue
            try:
                receipt = self.merge_day(day, self.attempt, self.store)
                receipt = self.store.accept_completed_day(receipt, started=day_started, fresh_sources=fresh_sources,
                    clock=self.clock, finalize=self.finalize_day)
            except Exception as error:
                kind = getattr(error, "failure_kind", "global_contract")
                failure = dict(date=day, source="model328", attempt=self.attempt, failure_kind=kind,
                    error_type=type(error).__name__, error=str(error))
                self.store.state(day, "model328", "failed", **{k:v for k,v in failure.items() if k not in {"date", "source"}})
                failed.append(failure)
                stopped = kind in FATAL_FAILURES
                if stopped:
                    break
                continue
            accepted.append(day)
            if receipt["date_class"] == "ordinary" and not receipt["performance_passed"] and performance_required(self.store.identity):
                failed.append(dict(date=day, source="model328", failure_kind="performance", attempt=self.attempt))
                stopped = True
                break
        result = dict(accepted_dates=accepted, failures=failed, stopped=stopped,
                      complete=not failed and all(self.store.load(day, "model328") is not None for day in self.store.identity["canonical_dates"]))
        self.store.write_json(Path("attempts") / self.attempt / "result.json", result)
        return result
