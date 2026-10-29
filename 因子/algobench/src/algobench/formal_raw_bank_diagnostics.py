"""Read committed scorer telemetry without replaying orders or matching edges."""

import json
import hashlib
import sys
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter
import numpy as np
import pandas as pd


from .arrow_stocks import stock_tables as _stock_audit_tables

_ORDER_AUDIT_FIELDS = dict(raw_consensus_orders="mechanism_audit", f63_scale_comparison="f63_scale_comparison",
    response_template_winners="response_template_winners", f40_matching_edges="f40_matching")


def _order_audit_stock_evidence(stocks, kind, selected):
    field = _ORDER_AUDIT_FIELDS[kind]
    evidence = {code: {field: stocks[code][field]} for code in selected if code in stocks}
    if kind == "f40_matching_edges":
        evidence = {code: {field: [dict(matched_edge_count=rows[0]["matched_edge_count"])]
            if len(rows) == 1 else rows} for code, stock in evidence.items() for rows in (stock[field],)}
    return evidence


def order_audit_evidence_identity(manifest):
    from .formal_exactness import identities_sha256
    stocks = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    return identities_sha256(dict(date=manifest["date"], factor_window_token=manifest["factor_window_token"],
        **({"registered_source_gaps": manifest["registered_source_gaps"]} if manifest.get("registered_source_gaps") else {}),
        stocks={kind: _order_audit_stock_evidence(stocks, kind, stocks) for kind in _ORDER_AUDIT_FIELDS}))


def _order_audit_manifest(root, object_publication):
    path = root / "manifest.json"
    if object_publication:
        payload, digest = object_publication.read_json(path, with_sha256=True)
    else:
        raw = path.read_bytes()
        payload, digest = json.loads(raw), hashlib.sha256(raw).hexdigest()
    return payload, dict(path=str(path), file_sha256=digest)


def _verify_order_audit_rows(kind, rows, stock):
    from .formal_raw_consensus_audit import verify_order_audit
    from .formal_f63_scale_audit import verify_scale_audit
    from .formal_response_audit import verify_response_winners
    if kind == 'raw_consensus_orders':
        verify_order_audit(rows, stock['mechanism_audit'])
    elif kind == 'f63_scale_comparison':
        verify_scale_audit(rows, stock['f63_scale_comparison'])
    elif kind == 'response_template_winners':
        verify_response_winners(rows, stock['response_template_winners'])
    elif kind != 'f40_matching_edges':
        raise ValueError('unknown order audit kind: ' + kind)
    elif (len(stock['f40_matching']) != 1
          or len(rows) != stock['f40_matching'][0]['matched_edge_count']
          or rows['episode_id'].duplicated().any()
          or rows['replacement_order_id'].duplicated().any()
          or not np.isfinite(rows['W']).all() or (rows['W'] <= 0).any()):
        raise ValueError('persisted F40 edges differ from the accepted one-to-one matching')


def verify_in_memory_order_audits(tables, stock, *, date, code, window_token):
    """Verify the complete owned values before retaining only their summaries."""
    from .formal_derived_fragments import (
        RAW_BANK_AUDIT_SCHEMAS, PreparedRawBankAudit, prepare_raw_bank_audit,
    )
    from .formal_exactness import canonical_table_frame
    from .formal_model328_manifest import content_hash
    date, code = str(date), str(code).zfill(6)
    if str(stock.get('code', code)) != code or set(tables) != set(RAW_BANK_AUDIT_SCHEMAS):
        raise ValueError('in-memory order audit stock or table coverage differs')
    prepared, summaries = {}, {}
    for kind, schema in RAW_BANK_AUDIT_SCHEMAS.items():
        source = tables[kind]
        if isinstance(source, PreparedRawBankAudit):
            if ((source.kind, source.date, source.code) != (kind, date, code)
                    or not source.table.schema.equals(schema, check_metadata=False)):
                raise ValueError('prepared order audit partition or schema differs')
            rows = canonical_table_frame(source.table,
                arrow_int64_lists=kind == 'response_template_winners', arrow_strings=True, use_threads=False)
        else:
            source, rows, _ = prepare_raw_bank_audit(kind, source, date=date, code=code)
        if len(source.table) and (source.table['date'].unique().to_pylist() != [date]
                                  or source.table['code'].unique().to_pylist() != [code]):
            raise ValueError('in-memory order audit rows differ from their partition')
        _verify_order_audit_rows(kind, rows, stock)
        prepared[kind] = source
        summaries[kind] = dict(row_count=len(source.table), logical_fingerprint=source.logical_fingerprint,
            passed=True, anomaly_count=0)
    manifest = dict(date=date, factor_window_token=window_token, stock_proxy_bank_telemetry=[{**stock, 'code': code}])
    summary = dict(schema_version='formal-order-audit-memory-verification-v1', date=date, code=code,
        factor_window_token=window_token, row_counts={kind: row['row_count'] for kind, row in summaries.items()},
        tables=summaries, evidence_sha256=order_audit_evidence_identity(manifest), passed=True)
    summary['content_sha256'] = content_hash(summary)
    return prepared, summary


def validate_order_audit_verification(output_root, manifest, verification, *, object_publication=None):
    """Bind this run's completed readback to the committed manifest and evidence."""
    from .formal_day_buckets import formal_day_bucket_root
    root = formal_day_bucket_root(output_root, manifest["date"], window_token=manifest["factor_window_token"])
    from .formal_order_audit_retention import require_order_audits
    require_order_audits(root, publisher=object_publication)
    bucket, identity = _order_audit_manifest(root, object_publication)
    mode = manifest.get('order_audit_storage', 'full')
    if mode in ('summary', 'both'):
        from .formal_order_audit_storage import memory_summary_inventory
        _, counts, summary_digest = memory_summary_inventory(manifest, bucket)
        if (verification.get('memory_summary_sha256') != summary_digest
                or verification.get('order_audit_storage') != mode):
            raise ValueError('completed memory verification differs from signed summaries')
    else:
        counts = {kind: sum(int(row["row_count"]) for row in bucket["metadata"]["entries"][kind].values())
            for kind in _ORDER_AUDIT_FIELDS}
    if (verification.get("date") != manifest["date"] or verification.get("manifest") != identity
        or verification.get("evidence_sha256") != order_audit_evidence_identity(manifest)
        or verification.get("row_counts") != counts):
        raise ValueError("completed order audit verification differs from committed content or scientific evidence")
    return verification


def _verify_order_audit_component(job):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from .formal_raw_bank_startup import file_identity
    from .formal_exactness import canonical_table_frame
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS

    started = perf_counter()
    kind, name, path, digest, entries, stocks, day, publisher, staging_root, byte_limit, expected_size = job[:11]
    memory_summaries = job[11] if len(job) > 11 else None
    staged = Path(staging_root) / (name + ".parquet") if staging_root else None
    try:
        if staged is not None:
            size = publisher.stage_verified(path, staged, expected_sha256=digest, maximum_bytes=byte_limit)
            source = staged
        else:
            if digest is not None and file_identity(path)["file_sha256"] != digest:
                raise ValueError("published bucket content differs from its readback hash")
            source = path
            size = Path(path).stat().st_size
        if expected_size is not None and size != expected_size:
            raise ValueError("published bucket byte size differs from committed metadata")
        readback = perf_counter()
        string_columns = [field.name for field in RAW_BANK_AUDIT_SCHEMAS[kind] if pa.types.is_string(field.type)]
        table = pq.ParquetFile(source, read_dictionary=string_columns).read(use_threads=False)
        decoded = perf_counter()
        if len(table) and set(table["date"].unique().to_pylist()) != {day}:
            raise ValueError("order audit date differs from the committed factor day")
        seen, total = set(), 0
        frame_decode_seconds = 0.
        for code, stock_table in _stock_audit_tables(table):
            frame_started = perf_counter()
            rows = canonical_table_frame(stock_table,
                arrow_int64_lists=kind == "response_template_winners", arrow_strings=True, use_threads=False)
            frame_decode_seconds += perf_counter()-frame_started
            if code in seen or code not in entries or len(rows) != entries[code]["row_count"]:
                raise ValueError("order audit stock coverage differs from committed entries")
            seen.add(code)
            total += len(rows)
            stock = stocks[code]
            _verify_order_audit_rows(kind, rows, stock)
            if memory_summaries is not None:
                from .formal_exactness import frame_exactness_identity, identities_sha256
                if identities_sha256(frame_exactness_identity(rows)) != memory_summaries[code]['tables'][kind]['logical_fingerprint']:
                    raise ValueError('readback order details differ from in-memory verification')
        return dict(kind=kind, name=name, seen=sorted(seen), rows=total, bytes=size,
            readback_seconds=readback-started, decode_seconds=decoded-readback+frame_decode_seconds,
            verify_seconds=perf_counter()-decoded-frame_decode_seconds)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def order_audit_worker_count(manifest, *, workers):
    """Reserve the inline summary verifier or the configured detail workers."""
    if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 12:
        raise ValueError("order audit workers must be between one and twelve")
    return 1 if manifest.get('order_audit_storage', 'full') == 'summary' else workers


def verify_published_order_audits(output_root, manifest, *, workers=1, object_publication=None,
                                 staging_root=None, maximum_component_bytes=512*1024**2):
    """Read each committed bucket once and verify every stock's audit evidence."""
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import formal_day_bucket_root, DAY_BUCKET_SCHEMA_VERSION
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    from .formal_raw_bank_startup import file_identity

    workers = order_audit_worker_count(manifest, workers=workers)
    if bool(object_publication) != bool(staging_root) or maximum_component_bytes <= 0:
        raise ValueError("direct order audit requires bounded task-local staging")
    if staging_root:
        staging_root = Path(staging_root).resolve()
        root_output = Path(output_root).resolve()
        if (root_output == staging_root or root_output in staging_root.parents or
                staging_root in root_output.parents):
            raise ValueError("order audit staging and durable output must be disjoint")
        staging_root.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    root = formal_day_bucket_root(output_root, manifest["date"], window_token=manifest["factor_window_token"])
    from .formal_order_audit_retention import require_order_audits
    require_order_audits(root, publisher=object_publication)
    bucket_manifest, manifest_identity = _order_audit_manifest(root, object_publication)
    entries = bucket_manifest["metadata"]["entries"]
    mode = manifest.get('order_audit_storage', 'full')
    memory_summaries = None
    memory_totals = None
    summary_fields = {}
    if mode in ('summary', 'both'):
        from .formal_order_audit_storage import memory_summary_inventory, verify_summary_components
        memory_summaries, memory_totals, summary_digest = memory_summary_inventory(manifest, bucket_manifest)
        verify_summary_components(root, bucket_manifest, memory_summaries,
            publisher=object_publication, staging_root=staging_root)
        summary_fields = dict(order_audit_storage=mode, memory_summary_sha256=summary_digest)
        if mode == 'summary':
            final_digest = (object_publication.readback_sha256(root / 'manifest.json') if object_publication else
                file_identity(root / 'manifest.json')['file_sha256'])
            if final_digest != manifest_identity['file_sha256']:
                raise ValueError('published order audit manifest changed during summary verification')
            return dict(date=manifest['date'], row_counts=memory_totals, manifest=manifest_identity,
                evidence_sha256=order_audit_evidence_identity(manifest), verification_workers=1,
                verification_start_method='inline', verification_wall_seconds=perf_counter()-started,
                component_timings={}, **summary_fields)
    elif mode != 'full':
        raise ValueError('unsupported committed order audit storage mode')
    components = resolve_artifact_components(root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION,
        object_publication=object_publication, manifest_snapshot=bucket_manifest)
    published_hashes = bucket_manifest["metadata"].get("component_file_sha256")
    component_sizes = {row["name"]: row["byte_size"] for row in bucket_manifest["components"]}
    if published_hashes is not None and set(published_hashes) != set(components):
        raise ValueError("published bucket hash inventory differs from components")
    if staging_root and published_hashes is None:
        raise ValueError("direct order audit requires accepted component content hashes")
    stocks = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    evidence_sha256 = order_audit_evidence_identity(manifest)
    jobs = []
    for name, path in components.items():
        kind = name.split("__", 1)[0]
        if kind not in RAW_BANK_AUDIT_SCHEMAS:
            continue
        bucket = int(name.split("__", 1)[1])
        selected = {code: entry for code, entry in entries[kind].items() if entry["bucket"] == bucket}
        evidence = _order_audit_stock_evidence(stocks, kind, selected)
        row_counts = {code: dict(row_count=entry["row_count"]) for code, entry in selected.items()}
        jobs.append((kind, name, path, published_hashes[name] if published_hashes else None,
                     row_counts, evidence, manifest["date"], object_publication, staging_root, maximum_component_bytes,
                     component_sizes[name] if object_publication else None, memory_summaries))
    start_method = "inline" if workers == 1 else ("forkserver" if sys.platform == "linux" else "spawn")
    if workers == 1:
        results = list(map(_verify_order_audit_component, jobs))
    else:
        # 该日评分任务已完成，评分进程空闲；每个验收进程只解码一个
        # 已提交日桶，并在同一 guard 内使用一个 Arrow 线程。
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context(start_method)) as pool:
            results = list(pool.map(_verify_order_audit_component, jobs))
    totals = {}
    for kind in RAW_BANK_AUDIT_SCHEMAS:
        seen, total = set(), 0
        for result in results:
            if result["kind"] != kind:
                continue
            if seen.intersection(result["seen"]):
                raise ValueError("order audit stock appears in multiple committed buckets")
            seen.update(result["seen"])
            total += result["rows"]
        for code, entry in entries[kind].items():
            if int(entry["row_count"]) > 0 and code not in seen:
                raise ValueError("committed order audit rows are missing")
            if code in stocks and code not in seen:
                stock = stocks[code]
                expected = (sum(row["order_count"] for audit in stock["mechanism_audit"]["directional_maxima"].values()
                                for row in audit["by_side"].values()) if kind == "raw_consensus_orders"
                            else stock["f63_scale_comparison"]["order_count"] if kind == "f63_scale_comparison"
                            else stock["response_template_winners"]["order_count"] if kind == "response_template_winners"
                            else sum(row["matched_edge_count"] for row in stock["f40_matching"]))
                if expected:
                    raise ValueError("an available stock has an empty required order audit")
        totals[kind] = total
    final_digest = (object_publication.readback_sha256(root / "manifest.json") if object_publication else
        file_identity(root / "manifest.json")["file_sha256"])
    if final_digest != manifest_identity["file_sha256"]:
        raise ValueError("published order audit manifest changed during verification")
    if memory_totals is not None and totals != memory_totals:
        raise ValueError('persisted and in-memory order audit counts differ')
    return dict(date=manifest["date"], row_counts=totals, manifest=manifest_identity, evidence_sha256=evidence_sha256,
                verification_workers=workers, verification_start_method=start_method,
                verification_wall_seconds=perf_counter()-started,
                component_timings={row["name"]: {key: value for key, value in row.items() if key not in {"seen", "kind", "name"}}
                                   for row in results}, **summary_fields)


def condition_groups(values):
    """Daily terciles use average ranks; missing conditions keep a separate code."""
    values = pd.Series(values, dtype=float)
    finite = np.isfinite(values)
    result = np.full(len(values), -1, dtype=np.int8)
    ranks = values.loc[finite].rank(method="average", pct=True).to_numpy()
    result[finite] = np.minimum(2, np.ceil(3 * ranks).astype(np.int8) - 1)
    return result


def diagnostic_tables(manifest):
    day = manifest["date"]
    from .formal_production_source_gaps import validate_gap_proofs
    gaps = validate_gap_proofs(manifest.get("registered_source_gaps", []), day)
    if not gaps <= set(manifest["available_codes"]):
        raise ValueError("registered source gap lacks its physical input coverage")
    stock_records = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    if len(stock_records) != len(manifest["stock_proxy_bank_telemetry"]) or set(stock_records) != set(manifest["available_codes"]) - gaps:
        raise ValueError("stock diagnostics differ from available factor inputs")
    conditions, maxima, winners, ties, degrees, templates, coverage = [], [], [], [], [], [], []
    f63_scales = []
    response_channels = []
    state_versions = []
    matching_quality = []
    action_channels, action_maxima = [], []
    purpose_versions, purpose_coverage, purpose_activities = [], [], []
    context_versions, context_coverage = [], []
    missing = []
    for code in manifest["expected_codes"]:
        stock = stock_records.get(code)
        identity = dict(date=day, code=code)
        condition = dict(**identity, available=stock is not None,
            **({"availability_reason": "registered_source_gap" if code in gaps else
                "available" if stock is not None else "no_evidence"} if gaps else {}),
            all_order_count=np.nan, activity_orders_per_second=np.nan,
            spread_ticks=np.nan, two_sided_depth_shares=np.nan, mechanism_coverage=np.nan)
        if stock is None:
            conditions.append(condition)
            continue
        states = stock["window_states"]
        condition.update(all_order_count=stock["all_order_denominator"],
            activity_orders_per_second=stock["all_order_denominator"] / 300.,
            spread_ticks=states.get("time_weighted_spread_ticks", np.nan),
            two_sided_depth_shares=states.get("time_weighted_two_sided_topn_depth_shares", np.nan),
            mechanism_coverage=stock["mechanism_consensus_observable_share"])
        conditions.append(condition)
        context_evidence = stock.get("context_version_comparison")
        if context_evidence is None:
            missing.append(dict(**identity,evidence="context_version_comparison"))
        else:
            from .formal_context_version_comparison import context_version_rows
            for row in context_version_rows(context_evidence,**identity):
                context_versions.append({**row,"factor_id":row["token"]})
                context_coverage.append({key:value for key,value in row.items() if key!="value"})
        purpose_evidence = stock.get("purposes", {}).get("version_comparison")
        if purpose_evidence is None:
            missing.append(dict(**identity, evidence="purpose_version_comparison"))
        else:
            from .formal_purpose_version_comparison import purpose_version_rows
            purpose_versions.extend(purpose_version_rows(purpose_evidence, **identity))
            purpose_coverage.extend(dict(**identity, **row) for row in purpose_evidence["recovery_coverage"])
            for row in purpose_evidence["activities"]:
                purpose_activities.append({**identity, **row,
                    **{name+"_zero_stock_days":int(row[name+"_activity"] == 0) for name in ("p34","p35","p36")}})
        state_evidence = stock.get("window_state_comparison")
        if state_evidence is None:
            missing.append(dict(**identity, evidence="window_state_comparison"))
        else:
            from .formal_window_state_comparison import state_version_rows
            state_versions.extend(state_version_rows(state_evidence, **identity,
                registered_state_ids=stock.get("feature_scope", {}).get("retained_window_states")))
        scale_audit = stock.get("f63_scale_comparison")
        if scale_audit is None:
            missing.append(dict(**identity, evidence="f63_scale_comparison"))
        else:
            if sum(row["order_count"] for row in scale_audit["by_side"].values()) != stock["all_order_denominator"]:
                raise ValueError("F63 scale diagnostics do not conserve the public order denominator")
            for side, row in scale_audit["by_side"].items():
                summary = dict(**identity, side=side,
                    reference_spec_hash=scale_audit["reference_spec_hash"], current_spec_hash=scale_audit["current_spec_hash"],
                    reference_scale=scale_audit["reference"]["scale_ticks"], current_scale=scale_audit["current"]["scale_ticks"])
                for key, value in row.items():
                    if isinstance(value, dict):
                        summary[key + "_count"] = value["count"]
                        summary[key + "_sum"] = value["total"]
                        summary[key + "_stock_quantiles"] = json.dumps(value["quantiles"], sort_keys=True)
                    else:
                        summary[key] = value
                f63_scales.append(summary)
        for kind, values in (("context", stock["order_contexts"]["coverage_by_context"]),
                             ("window_state", states["coverage_by_state"])):
            coverage.extend(dict(**identity, kind=kind, component=name, observable_share=float(value))
                for name, value in values.items())
        for group, audit in stock["mechanism_audit"]["directional_maxima"].items():
            for side, row in audit["by_side"].items():
                key = dict(**identity, mechanism_group=group, side=side)
                observed = row["observable_count"]
                if sum(row["canonical_winner_counts"].values()) != observed or sum(item["count"] for item in row["tied_member_sets"]) != observed:
                    raise ValueError("winner and complete tie-set counts do not conserve observable orders")
                if sum(row["observed_member_count_histogram"]) != row["order_count"]:
                    raise ValueError("observable member counts do not conserve the public order universe")
                summary = dict(**key, order_count=row["order_count"], observable_count=observed,
                    positive_count=row["positive_count"], order_winner_sha256=row["order_winner_sha256"])
                for statistic in ("maximum", "runner_up", "winner_gap"):
                    summary[f"{statistic}_count"] = row[statistic]["count"]
                    summary[f"{statistic}_sum"] = row[statistic]["total"]
                    summary[f"{statistic}_stock_quantiles"] = json.dumps(row[statistic]["quantiles"], sort_keys=True)
                maxima.append(summary)
                winners.extend(dict(**key, member=member, winning_orders=count,
                    observable_orders=observed, public_orders=row["order_count"])
                    for member, count in row["canonical_winner_counts"].items())
                from .formal_raw_consensus_audit import tied_members
                for item in row["tied_member_sets"]:
                    members = tied_members(item, audit["canonical_members"])
                    ties.append(dict(**key, members=json.dumps(members, separators=(",", ":")),
                        winner_tie_count=len(members), order_count=item["count"]))
        if not stock.get("f40_matching"):
            missing.append(dict(**identity, evidence="f40_candidate_degrees"))
        for matching in stock.get("f40_matching", []):
            records = matching.get("positive_candidate_degree_by_side")
            if records is None:
                missing.append(dict(**identity, evidence="f40_candidate_degrees"))
                continue
            for row in records:
                for axis in ("episode", "replacement_order"):
                    histogram = row[axis]["histogram"]
                    if (sum(item["nodes"] for item in histogram) != row[axis]["node_count"]
                        or sum(item["nodes"] * item["degree"] for item in histogram) != row[axis]["edge_count"]):
                        raise ValueError("candidate degree histogram does not conserve nodes and edges")
                    degrees.extend(dict(**identity, side=row["side"], graph="f40_weight_above_frozen_lambda",
                        node_axis=axis, degree=item["degree"], node_count=item["nodes"])
                        for item in histogram)
            margins = matching.get("positive_candidate_margin_by_side")
            if margins is None:
                missing.append(dict(**identity, evidence="f40_candidate_weight_margins"))
            else:
                if sum(row["matched_edges"] for row in margins) != matching["matched_edge_count"]:
                    raise ValueError("F40 side matching counts differ from selected edges")
                by_side = {row["side"]: row for row in records}
                for row in margins:
                    for axis in ("episode", "replacement_order"):
                        graph, values = by_side[row["side"]][axis], row[axis]
                        nonzero = sum(item["nodes"] for item in graph["histogram"] if item["degree"] > 0)
                        conflict = sum(item["nodes"] for item in graph["histogram"] if item["degree"] > 1)
                        if (values["best"]["count"] != nonzero or values["second"]["count"] != conflict
                            or values["gap"]["count"] != conflict or row["matched_edges"] > nonzero):
                            raise ValueError("F40 weight margins do not conserve candidate node counts")
                        item = dict(**identity, side=row["side"], graph="f40_weight_above_frozen_lambda",
                            node_axis=axis, node_count=graph["node_count"], candidate_edges=graph["edge_count"],
                            nonzero_nodes=nonzero, conflict_nodes=conflict, matched_nodes=row["matched_edges"],
                            tied_best_nodes=values["tied_best_nodes"])
                        for name in ("best", "second", "gap"):
                            item.update({name+"_count": values[name]["count"], name+"_sum": values[name]["total"],
                                name+"_stock_quantiles": json.dumps(values[name]["quantiles"], sort_keys=True)})
                        matching_quality.append(item)
        if not stock.get("response_templates"):
            missing.append(dict(**identity, evidence="response_template_candidate_counts"))
        response_audit = stock.get("response_template_winners")
        if response_audit is None:
            missing.append(dict(**identity, evidence="response_template_winners"))
        else:
            for row in response_audit["by_factor_side"]:
                for channel, values in row.items():
                    if isinstance(values, dict):
                        response_channels.append(dict(**identity, factor_id=row["factor_id"],
                            side_code=row["side_code"], channel=channel, positive_orders=row["order_count"],
                            observed_count=values["count"], total=values["total"],
                            stock_quantiles=json.dumps(values["quantiles"], sort_keys=True)))
        for bank in stock.get("response_templates", []):
            audit = bank.get("action_channel_audit")
            if audit is None:
                missing.append(dict(**identity, evidence="response_action_channels"))
            else:
                if audit["action_count"] != bank["action_count"] or sum(row["action_count"] for row in audit["rows"]) != audit["action_count"]:
                    raise ValueError("response action channels omit prepared actions")
                for row in audit["rows"]:
                    key = dict(**identity, side=row["side"], action_kind=row["action_kind"],
                        action_count=row["action_count"])
                    for name, values in row["channels"].items():
                        action_channels.append(dict(**key, channel=name, observed_count=values["count"],
                            total=values["total"], stock_quantiles=json.dumps(values["quantiles"], sort_keys=True),
                            fixed_histogram=json.dumps(values.get("fixed_histogram"), sort_keys=True)))
                    if row["action_kind"] == "replace":
                        if row["chase_winners"] + row["active_winners"] != row["observed_max_actions"]:
                            raise ValueError("response channel winners omit observable actions")
                        action_maxima.append(dict(**key, **{name:row[name] for name in
                            ("observed_max_actions","tied_actions","chase_winners","active_winners")},
                            gap_count=row["gap"]["count"], gap_sum=row["gap"]["total"],
                            gap_stock_quantiles=json.dumps(row["gap"]["quantiles"], sort_keys=True),
                            fixed_histogram=json.dumps(row["gap"].get("fixed_histogram"), sort_keys=True)))
            templates.extend(dict(**identity, factor_id=factor, candidate_count=count,
                nonzero_order_count=bank["nonzero_order_count"][factor],
                event_count=bank["event_count"], action_count=bank["action_count"])
                for factor, count in bank["candidate_count"].items())
    conditions = pd.DataFrame(conditions)
    for name in ("activity_orders_per_second", "spread_ticks", "two_sided_depth_shares", "mechanism_coverage"):
        conditions[f"{name}_tercile"] = condition_groups(conditions[name])
    return dict(stock_conditions=conditions, mechanism_maxima=pd.DataFrame(maxima),
        mechanism_winners=pd.DataFrame(winners), mechanism_ties=pd.DataFrame(ties),
        candidate_degrees=pd.DataFrame(degrees), response_templates=pd.DataFrame(templates),
        candidate_matching=pd.DataFrame(matching_quality),
        f63_scale_comparison=pd.DataFrame(f63_scales),
        response_channels=pd.DataFrame(response_channels),
        response_action_channels=pd.DataFrame(action_channels),
        response_action_maxima=pd.DataFrame(action_maxima),
        window_state_comparison=pd.DataFrame(state_versions),
        purpose_version_comparison=pd.DataFrame(purpose_versions),
        purpose_recovery_coverage=pd.DataFrame(purpose_coverage),
        purpose_activities=pd.DataFrame(purpose_activities),
        context_version_comparison=pd.DataFrame(context_versions),
        context_version_coverage=pd.DataFrame(context_coverage),
        component_coverage=pd.DataFrame(coverage), missing_evidence=pd.DataFrame(missing,
            columns=["date", "code", "evidence"]))
