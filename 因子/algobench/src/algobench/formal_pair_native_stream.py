"""正式配对流的逐股 native 适配；仅最终赢家重建公共输出列。"""
from dataclasses import fields, replace
import time
from types import MappingProxyType

import numpy as np

from .formal_pair_native import current_pair_native_execution, current_native_library


def _winner_frame(sink, cursor, indices, components, signature, *, config, quote,
        order_segments, cancel_segments, cancel_spreads, tick_projection, metadata, schema):
    from .formal_pairing import _candidate_record_batch, PairCandidateBatchView
    from .formal_pair_reducers import _scored_pair_arrays_frame
    cancel, replacement = indices
    batch = _candidate_record_batch(cursor.orders, cursor.cancels, cursor._child_lookup,
        cancel_positions=cancel, replacement_positions=replacement, cancel_segments=cancel_segments,
        order_segments=order_segments, cancel_spreads=cancel_spreads,
        wall_limit_ns=round(config.pair_horizon_seconds*1e9), event_limit=config.event_horizon,
        candidate_gate_config=config, quote_tick_metadata=quote, indices_prefiltered=True,
        projected_columns=schema.names, encode_arrow=False, tick_projection=tick_projection)
    if len(batch.accepted_cancel_positions) != len(cancel):
        raise ValueError('native winner fails the reference candidate contract')
    view = PairCandidateBatchView.from_arrays(batch.view_arrays, metadata=metadata)
    source = sink._score_view_signature_arrays(view, signature, native_components=dict(zip(
        ('time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score'), components)))
    return _scored_pair_arrays_frame(source, signature)


def _reduction_result(sink, plan, cursor, row_factory, counts, elapsed, positive_gap_count):
    from .formal_pair_reducers import PairReductionResult
    stages = {}
    previous = [time.perf_counter(),time.process_time()]
    def mark(name):
        now = time.perf_counter(),time.process_time()
        stages[name] = dict(wall_seconds=now[0]-previous[0],cpu_seconds=now[1]-previous[1])
        previous[:] = now
    signatures = plan.signatures
    indices, components = plan.snapshot()
    local = {}
    for i, signature in enumerate(signatures):
        selected = indices[0] == i
        frame = (row_factory(indices[1:, selected], components[:, selected], signature)
            if selected.any() else sink.locals[signature].finish(stats=None))
        sink.locals[signature].result = frame
        local[signature] = frame
    mark('local_winners')
    indices, components = plan.transform_snapshot()
    transformed = {}
    for i, spec in enumerate(plan.transform_specs):
        selected = indices[0] == i
        frame = (row_factory(indices[1:, selected], components[:, selected], spec.signature)
            if selected.any() else sink.transform_reducers[spec].finish(stats=None))
        sink.transform_reducers[spec].result = frame
        transformed[spec.identity] = frame
    mark('transform_winners')
    indices, components, response_counts = plan.response_snapshot()
    for i, group in enumerate(plan.response_groups):
        selected = indices[0] == i
        specs = [spec for spec in sink.plan.transform_specs if any(
            output.output_identity == spec.identity and output.compute_group == group
            for output in sink.plan.response_plan.outputs)]
        signature = next(s for s in signatures if s.cache_key == group.pair_score_signature)
        if selected.any():
            frame = row_factory(indices[1:3, selected], components[:, selected], signature)
            import pandas as pd
            frame['response_action_ts'] = pd.to_datetime(indices[5, selected], unit='ns')
            frame['response_source'] = np.asarray([plan.response_source_labels[int(code)]
                for code in indices[3, selected]], dtype=object)
        else:
            frame = sink.transform_reducers[specs[0]].finish(stats=None)
        for spec in specs:
            sink.transform_reducers[spec].result = frame
            transformed[spec.identity] = frame
    mark('response_winners')
    groups = plan.group_views()
    mark('group_results')
    sink._accepted_pair_rows = sink._special_gap_audited_rows = int(counts[13])
    sink._special_positive_gap_edges = positive_gap_count
    sink._native_identity = current_native_library().identity
    sink._native_score_calls = 1
    sink._native_score_seconds = elapsed
    details = sink.telemetry_details()
    details['native_pair_engine'].update(fused_stock=True, candidate_numeric_output_arrays=0,
        retained_bytes=plan.retained_bytes(), response_queries=list(map(int, response_counts)),
        component_clock_collected=current_pair_native_execution().profile_components,finalization=stages)
    mark('telemetry')
    bbo_results = plan.bbo_results(release_graphs=True) if sink.plan.bbo_specs else ()
    mark('bbo_results')
    bursts = plan.burst_evidence()
    mark('burst_results')
    bbo_count = len(sink.plan.bbo_specs)
    if hasattr(sink, 'act_collectors'):
        sink.act_bbo_results = {spec.identity:result for spec, result in zip(
            sink.plan.bbo_specs, bbo_results[bbo_count:], strict=True)}
    return PairReductionResult(local_best=MappingProxyType(local),
        split_groups=MappingProxyType({spec:value[0] for spec, value in groups.items()}),
        merge_groups=MappingProxyType({spec:value[1] for spec, value in groups.items()}),
        burst_evidence=bursts, transformed_local_best=MappingProxyType(transformed),
        transform_errors=MappingProxyType({spec.identity:exc for spec, exc in sink._transform_errors.items()}),
        telemetry_counts=sink.plan.telemetry_counts, telemetry_details=MappingProxyType(details),
        bbo_results=MappingProxyType({spec.identity:result for spec, result in zip(sink.plan.bbo_specs,
            bbo_results[:bbo_count], strict=True)}))


def _price_telemetry(audit, metadata, config, quote, projection):
    from .formal_pair_stream import _new_price_tick_accumulator
    from .formal_pairing import _evaluate_candidate_gates_numpy
    from .formal_price_tick_telemetry import TICK_BIN_NAMES, raw_distance_bin_names
    _, _, lanes, price, samples = audit.snapshot()
    result = _new_price_tick_accumulator(metadata)
    for name, value in zip(('ordinary_lane_count', 'special_or_marketable_lane_count', 'unclassified_lane_count'), lanes):
        result[name] = int(value)
    count = int(samples[0])
    cancel, new = samples[1:1+count], samples[65:65+count]
    sampled = _evaluate_candidate_gates_numpy(audit.cursor.orders, audit.cursor.cancels,
        cancel_index=cancel, old=audit.cursor.cancels.cancel_old_position[cancel], replacement=new,
        config=config, quote_tick_metadata=quote, tick_projection=projection).price_tick_telemetry
    for i, name in enumerate(('ordinary', 'special_or_marketable')):
        target = result[name]
        for key, value in zip(('checked_rows', 'observable_rows', 'unobservable_rows', 'raw_distance_sum', 'raw_distance_max'), price[i,:5]):
            target[key] = int(value)
        target['normalized_tick_distance_histogram'] = dict(zip(TICK_BIN_NAMES, map(int, price[i,5:])))
        target['raw_price_distance_histogram'] = dict(zip(raw_distance_bin_names(int(metadata['raw_units_per_tick'])), map(int, price[i,5:])))
        for key in ('scalar_vector_reconciliation_count', 'scalar_vector_mismatch_count'):
            target[key] = int(sampled[name][key])
    for key in ('scalar_vector_reconciliation_count', 'scalar_vector_mismatch_count'):
        result[key] = int(sampled[key])
    result['native_scalar_audit_scope'] = 'first_64_quantity_accepted_per_stock'
    return result


def produce_native_pair_stream(orders, cancels, csr, *, child_lookup, order_segments, cancel_segments,
        cancel_spreads, tick_projection, config, metadata, quote, schema, dispatcher, started, telemetry_enabled):
    from .formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan, COUNT_NAMES
    from .formal_pair_native_audit import NativeCandidateAudit
    from .formal_pair_native_transforms import prepare_pair_native_transforms
    from .formal_pair_native_response import NativeResponseBundle
    from .formal_pair_native_bbo import NativeBboBundle
    from .formal_pair_stream import PairStreamSummarySink, PairStreamTelemetry, PairCandidateStreamResult
    from .formal_pair_reducers import PairReducerSink
    from .formal_pairing import PairCandidateBuildStats
    from .formal_factor_input import lookup_column
    entered_cpu = time.process_time()
    native_clocks = {}
    sinks = dispatcher._sinks
    scores = [s for s in sinks if isinstance(s, PairReducerSink)]
    summaries = [s for s in sinks if isinstance(s, PairStreamSummarySink)]
    calibration = [s for s in sinks if getattr(s, '_pair_sink_kind', None) == 'calibration'
        and callable(getattr(s, 'export_state', None)) and callable(getattr(s, 'merge_state', None))]
    gaps = [s for s in sinks if type(s).__name__ == 'SpecialGapSink' and tuple(getattr(s, 'required_columns', ()))
        == ('price_gate_lane', 'special_marketability_tick_gap')]
    if len(scores) > 1 or len(scores)+len(summaries)+len(calibration)+len(gaps) != len(sinks):
        raise ValueError('native stock stream requires registered score/summary/calibration sinks')
    if any(getattr(s, '_compute_fingerprint', False) for s in calibration):
        raise ValueError('calibration fingerprints require an explicit native field contract')
    contract = {} if not calibration else calibration[0]._config.scale_contract
    if any(s._config.scale_contract != contract for s in calibration):
        raise ValueError('native calibration sinks must share a scale contract')
    settings = current_pair_native_execution()
    cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments, cancel_segments=cancel_segments,
        cancel_spreads=cancel_spreads, tick_projection=tick_projection, config=config,
        full_enumeration_audit=metadata['pair_enumeration_audit_scope'] == 'full_window_v1')
    cursor._child_lookup = child_lookup
    root_budget = settings.root_state_bytes or settings.maximum_state_bytes//4
    fingerprint = any(s._compute_logical_fingerprint for s in summaries)
    direct_calibration = (bool(calibration) and not scores and settings.threads == 1
                          and settings.logical_partitions in (0, 1) and not settings.profile_components
                          and not fingerprint)
    direct_stock = settings.direct_stock and bool(scores) and not calibration and not fingerprint
    if direct_calibration:
        # One cursor owns all six histograms. There is no partition or merge copy.
        plan_budget = min(root_budget, settings.maximum_state_bytes // 4)
        audit_budget = settings.maximum_state_bytes - plan_budget
    elif direct_stock:
        audit_budget = settings.maximum_state_bytes // 4
        plan_budget = settings.maximum_state_bytes - audit_budget
    else:
        audit_budget = root_budget // 4
    audit = plan = responses = bbos = None
    try:
        dispatcher.begin(schema=schema, metadata=metadata)
        audit = NativeCandidateAudit(cursor, metadata, fingerprint=fingerprint,
            scale_contract=contract, state_budget=audit_budget)
        sink = scores[0] if scores else None
        signatures = () if sink is None else sink.plan.signatures
        transforms, visible = (), None
        if sink is not None:
            transforms = prepare_pair_native_transforms(cursor, sink._native_artifacts,
                [spec for spec in sink.plan.transform_specs if spec.identity not in sink._array_response_identities])
            if sink._response_evaluator is not None:
                responses = NativeResponseBundle(cursor, signatures, sink._response_evaluator)
            if sink.plan.bbo_specs:
                bbo_specs, collectors = sink.plan.bbo_specs, tuple(sink._bbo_collectors.values())
                if hasattr(sink, 'act_collectors'):
                    bbo_specs = (*bbo_specs, *sink.plan.bbo_specs)
                    collectors = (*collectors, *sink.act_collectors.values())
                bbos = NativeBboBundle(cursor, signatures, bbo_specs, collectors)
            context = sink._pair_stock_context
            visible = lookup_column(context.order_prestate, 'visible_has_add',
                context.order_prestate.positions(orders.order_id), default=0.) > 0
        if not (direct_calibration or direct_stock):
            plan_budget = root_budget * 3 // 4 - audit.retained_bytes()
        plan = NativePairReducerPlan(cursor, signatures, group_specs=() if sink is None else sink.plan.group_specs,
            burst_specs=() if sink is None else sink.plan.burst_specs, transforms=transforms,
            responses=responses, bbos=bbos, order_displayed=visible,
            state_budget=plan_budget)
        prepare_seconds = time.perf_counter()-started
        native_clocks['prepare_cpu_seconds'] = time.process_time()-entered_cpu
        compute_started = time.perf_counter()
        compute_cpu = time.process_time()
        if direct_calibration or direct_stock:
            counts, maximum_emitted = plan.advance(np.iinfo(np.int64).max)
            if not cursor.finished:
                raise RuntimeError("direct native candidate cursor did not finish")
            maximum_scanned = int(counts[-1])
            calls = 1
            parallel = dict(actual_workers=1, requested_workers=1, logical_partitions=1,
                            **({'direct_stock': True} if direct_stock else {'direct_calibration': True}),
                            histogram_state_budget=audit_budget,
                            retained_audit_bytes=audit.retained_bytes(), peak_partition_bytes=0)
        else:
            from .formal_pair_native_parallel import run_native_partitions
            counts, calls, maximum_scanned, maximum_emitted, parallel = run_native_partitions(plan, audit, summaries)
        parallel['identity_prefix_skips'] = cursor.identity_prefix_skips
        elapsed = time.perf_counter()-compute_started
        native_clocks['scan_merge_cpu_seconds'] = time.process_time()-compute_cpu
        finalize_cpu = time.process_time()
        replacements = audit.snapshot()[0]
        for summary in summaries:
            if summary._collect_replacement_order_ids:
                summary._replacement_order_ids = np.sort(orders.order_id[replacements != 0])
        for calibration_sink in calibration:
            calibration_sink.merge_state(audit.calibration_state(calibration_sink.export_state()))
        for gap in gaps:
            gap.count = audit.positive_gap_count()
        if sink is not None:
            def factory(indices, components, signature):
                return _winner_frame(sink, cursor, indices, components, signature, config=config, quote=quote,
                    order_segments=order_segments, cancel_segments=cancel_segments, cancel_spreads=cancel_spreads,
                    tick_projection=tick_projection, metadata=metadata, schema=schema)
            sink._native_result = _reduction_result(sink, plan, cursor, factory, counts, elapsed, audit.positive_gap_count())
            sink._native_result.telemetry_details['native_pair_engine']['stock_parallel'] = parallel
        numbers = {field.name:0. for field in fields(PairCandidateBuildStats) if field.name.endswith('_seconds')}
        numbers.update(build_seconds=time.perf_counter()-started, prepare_seconds=prepare_seconds,
            dispatch_seconds=elapsed)
        stats = PairCandidateBuildStats(order_count=len(orders), valid_cancel_count=len(cancels),
            raw_pair_count=int(counts[0]), basic_rejected_count=int(counts[1]), overlap_checked_count=int(counts[10]),
            accepted_pair_count=int(counts[13]), candidate_row_count=int(counts[13]), batch_count=calls,
            max_raw_pair_count=maximum_scanned, max_output_batch_rows=maximum_emitted, arrow_bytes=0,
            replace_first_live_count=int(counts[11]), replace_first_traded_count=int(counts[12]),
            segment_rejected_count=int(counts[2]), missing_segment_rejected_count=int(counts[3]),
            pair_qty_gate_rejected_count=int(counts[4]+counts[5]), pair_limit_price_gate_rejected_count=int(counts[7]),
            pair_special_price_unobservable_rejected_count=int(counts[8]), pair_gate_accepted_count=int(counts[9]),
            pair_quantity_unobservable_rejected_count=int(counts[4]), pair_quantity_distance_rejected_count=int(counts[5]),
            pair_ordinary_price_unobservable_rejected_count=int(counts[6]), pair_ordinary_price_distance_rejected_count=int(counts[7]), **numbers)
        results, finish_seconds = dispatcher.finish(stats=stats)
        stats = replace(stats, sink_finish_seconds=finish_seconds, build_seconds=time.perf_counter()-started)
        from .formal_pair_stream import PairStreamSummary
        results = tuple(replace(result, stats=stats) if isinstance(result, PairStreamSummary) else result for result in results)
        for summary in summaries:
            summary.result = next(result for owner, result in zip(sinks, results) if owner is summary)
        sink_telemetry = dict(dispatcher.telemetry())
        sink_telemetry['native_pair_engine'] = dict(stock_parallel=parallel,stages=native_clocks,
            component_clock_collected=settings.profile_components)
        price_telemetry = _price_telemetry(audit, metadata, config, quote, tick_projection)
        telemetry = PairStreamTelemetry(telemetry_enabled,
            dict(pair_stream_prepare=prepare_seconds, pair_dispatch_total=elapsed, pair_sink_finish=finish_seconds),
            sink_telemetry, price_telemetry)
        native_clocks['finalize_cpu_seconds'] = time.process_time()-finalize_cpu
        return PairCandidateStreamResult(stats, results, telemetry)
    except BaseException as exc:
        dispatcher.abort(exc)
        raise
    finally:
        teardown_cpu = time.process_time()
        if plan is not None: plan.close()
        if audit is not None: audit.close()
        if responses is not None: responses.close()
        if bbos is not None: bbos.close()
        cursor.close()
        native_clocks['teardown_cpu_seconds'] = time.process_time()-teardown_cpu
