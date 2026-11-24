"""沪市公开输入接入共享定参原语；仅输出派生支持和来源。"""
from dataclasses import replace
from pathlib import Path
import math
import time
from functools import lru_cache

import pandas as pd
import numpy as np

from .formal_calibration_scope import CORRECTED344_GROUPS
from .formal_model328_manifest import content_hash
from .formal_pair_reducers import PairReducerSink
from .formal_structural_calibration import (
    StockMetadata, StructuralCalibrationParameters, collect_structural_calibration_observations,
)

OBSERVED_SCALES = ('theta_wall_seconds', 'theta_events', 'theta_qty',
                   'theta_price_ticks', 'theta_bbo_ticks')
BINDING_VERSION = 'sse-public-marketability-from-bbo-v1'
REPO = Path(__file__).resolve().parents[4]


def pack_public_input(value):
    """仅供同次运行的内存交接；完整输入不进入持久存储。"""
    import hashlib
    import pickle
    import pyarrow as pa
    raw = pickle.dumps(value, protocol=5)
    payload = pa.compress(raw, codec='lz4_frame').to_pybytes()
    return dict(payload=payload, raw_bytes=len(raw), sha256=hashlib.sha256(payload).hexdigest())


def unpack_public_input(item):
    import hashlib
    import pickle
    import pyarrow as pa
    payload = item['payload']
    if hashlib.sha256(payload).hexdigest() != item['sha256']:
        raise ValueError('in-memory public input changed')
    return pickle.loads(pa.decompress(payload, item['raw_bytes'], codec='lz4_frame'))


def scope_manifest(*, method_version=1, historical=False):
    if method_version in (2, 3):
        if method_version == 2 and not historical:
            raise ValueError('已否决：2026-10-26 G3；沪市 v2 范围仅供显式历史复现')
        import json
        value=json.loads((REPO/f'因子/algobench/configs/sse_public_340_scope_v{method_version}.json').read_text(encoding='utf-8'))
        if (value.get('schema_version')!=f'sse-public-340-calibration-scope-v{method_version}'
                or len(value['columns'])!=340 or len(value['registrations'])!=518
                or value['content_sha256']!=content_hash({k:v for k,v in value.items() if k!='content_sha256'})):
            raise ValueError('SSE method v2 scope identity differs')
        return value
    if method_version != 1:
        raise ValueError('unknown SSE factor method version')
    from .formal_corrected344_manifest import load_corrected344_manifest
    from .sse_visible_v3 import registration_rows
    scope = load_corrected344_manifest()
    columns = pd.read_csv(REPO/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    names = []
    for row in scope['features']:
        name = row['original_column']
        if row['source'] in ('cancel_buy', 'cancel_sell'):
            name += '__side_' + row['direction']
        if name in set(columns.column) and not name.startswith(('dm03_', 'dm04_')):
            names.append(name)
    selected = columns.set_index('column', drop=False).loc[names].reset_index(drop=True)
    registrations = registration_rows(selected, public_definition='v5')
    if len(names) != 340 or len(set(names)) != 340 or len(registrations) != 518:
        raise ValueError('SSE scope requires 340 common columns and 518 registrations')
    result = dict(schema_version='sse-public-340-calibration-scope-v1', exchange='XSHG',
        columns=names, registrations=registrations, active_groups=list(CORRECTED344_GROUPS),
        excluded_groups={'z12_depth_scales': 'excluded/no_active_consumer'},
        source_scope_sha256=scope['content_sha256'], public_definition='v5')
    return {**result, 'content_sha256': content_hash(result)}


def kernel_config(*, marketability_method='public-entry-v1', method_version=1):
    from calibrate_kernel_scales import load_full_period_calibration_config
    files = {'public-entry-v1': 'formal_kernel_calibration_sse_public_entry_340_v1.yaml',
             'bbo-reference-v1': 'formal_kernel_calibration_sse_public_340_v1.yaml'}
    if marketability_method not in files:
        raise ValueError('unknown SSE marketability method')
    if method_version == 3 and marketability_method == 'public-entry-v1':
        files[marketability_method] = 'formal_kernel_calibration_sse_public_entry_340_v2.yaml'
    elif method_version != 1:
        raise ValueError('SSE scope v3 requires independent public entry kernels')
    return load_full_period_calibration_config(REPO/'因子/algobench/configs'/files[marketability_method])


@lru_cache(maxsize=4)
def scope_content_sha256(*,method_version=1,historical=False):
    """Reuse the validated immutable scope digest within one calibration process."""
    return scope_manifest(method_version=method_version,historical=historical)['content_sha256']


def bind_marketability(scales, *, source_sha256, marketability_method='public-entry-v1', method_version=1):
    from .formal_public_marketability_calibration import METHOD, SOURCE_CONTRACT
    if marketability_method not in ('public-entry-v1', 'bbo-reference-v1'):
        raise ValueError('unknown SSE marketability method')
    expected = set(OBSERVED_SCALES)
    if marketability_method == 'public-entry-v1':
        expected.add('theta_marketability_ticks')
    if (set(scales) != expected or len(source_sha256) != 64
            or any(c not in '0123456789abcdef' for c in source_sha256)):
        raise ValueError('SSE kernel method requires its explicit observed scales and source SHA256')
    values = {name: float(scales[name]) for name in scales}
    if any(not math.isfinite(value) or value <= 0 for value in values.values()):
        raise ValueError('SSE observed kernels require positive support; defaults are forbidden')
    if marketability_method == 'public-entry-v1':
        return values, dict(version=METHOD, independently_estimated=True,
            source_sha256=source_sha256, units='quote_tick', source_kind='public_order',
            source_column=SOURCE_CONTRACT[0], lane=SOURCE_CONTRACT[1],
            scope_sha256=scope_manifest(method_version=method_version)['content_sha256'])
    values['theta_marketability_ticks'] = values['theta_bbo_ticks']
    return values, dict(version=BINDING_VERSION, derived_from='theta_bbo_ticks',
        independently_estimated=False, source_sha256=source_sha256, units='quote_tick',
        scope_sha256=scope_manifest(method_version=method_version)['content_sha256'])


def _build(value, *, window_spec, quote, sinks, execution, structural=True, direct_pairs=True,
           candidate_replay=None, liquidity_impacts=False, pair_workers=1):
    from .formal_artifact_graph import Artifact
    from .formal_engine import build_shared_artifacts, COUNT_PROXY_PAIR_BATCH_CONFIG
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    if not value.options.public_order_behavior or value.options.public_definition != 'v5':
        raise ValueError('SSE calibration requires certified public v5 input')
    if quote.exchange != 'XSHG' or window_spec.market != 'XSHG':
        raise ValueError('SSE calibration requires XSHG quote and window identity')
    if value.event_prestate.attrs.get('sse_calibration_projection') and not direct_pairs:
        raise ValueError('SSE kernel projection requires direct event arrays')
    if structural:
        if value.event_prestate.attrs.get('sse_calibration_projection') not in (None,'structural_v1'):
            raise ValueError('SSE structural collection requires complete public input')
        from .formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
        columns=PAIR_REDUCER_STREAM_COLUMNS
        required={Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE, Artifact.PAIRS, Artifact.IMPACTS}
        if liquidity_impacts:
            if any(sink.plan.response_plan.outputs or sink.plan.transform_specs
                   for sink in sinks if isinstance(sink, PairReducerSink)):
                raise ValueError('SSE liquidity projection requires direct BBO collectors')
            required.remove(Artifact.IMPACTS)
    else:
        from run_open5m_kernel_calibration_szse_history import CALIBRATION_SUMMARY_STREAM_COLUMNS
        columns=CALIBRATION_SUMMARY_STREAM_COLUMNS
        required={Artifact.PAIRS}
    for sink in sinks:
        columns=tuple(dict.fromkeys((*columns,*getattr(sink,'required_columns',()))))
    if candidate_replay is not None:
        candidate_replay.require_owner(value,window=window_spec,quote=quote)
        if not structural:
            columns=tuple(dict.fromkeys((*columns,*candidate_replay.columns)))
            sinks=(*sinks,candidate_replay)
    from .formal_sse_pair_dispatch import sse_pair_backend
    def build(*args,**kwargs):
        with sse_pair_backend(value,structural=structural):
            return build_shared_artifacts(*args,**kwargs)
    return build(value.events, factor_input=value,
        replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True),
        window_spec=window_spec, quote_tick_metadata=quote, prestate_top_n=5,
        pair_candidate_window_seconds=3.11, pair_candidate_window_events=None,
        quantity_gate_fraction=.10, limit_price_gate_ticks=None, response_lookback_seconds=3.11,
        required_artifacts=required, pair_candidate_projected_columns=columns,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=direct_pairs, pair_direct_preparation=direct_pairs,
        pair_candidate_batch_config=COUNT_PROXY_PAIR_BATCH_CONFIG,
        pair_candidate_sinks=tuple(sinks), pair_execution_plan=execution, pair_scoring_mode='stream',
        pair_cancel_workers=pair_workers,
        pair_cancel_shard_mode='interleaved' if pair_workers > 1 else 'contiguous',
        pair_candidate_replay=candidate_replay if structural and candidate_replay is not None
            and (candidate_replay.ready or candidate_replay.prepared_inputs is not None) else None,
        retain_market_impacts_dataframe=True, capture_exactness_evidence=False,
        compute_pair_logical_fingerprint=False, collect_pair_replacement_order_ids=False,
        full_pair_enumeration_audit=False)


def kernel_summary_sink(quote, config):
    from run_open5m_kernel_calibration_szse_history import (
        _StreamingCalibrationSummarySink, CALIBRATION_SUMMARY_STREAM_COLUMNS,
    )
    candidate_config = replace(config, scale_contract={name: spec for name, spec in config.scale_contract.items()
        if config.source_kind(name) == 'accepted_candidate'})
    sink = _StreamingCalibrationSummarySink('.', run_id='sse-public', date=quote.date,
        code=quote.code, config=candidate_config)
    sink.required_columns = CALIBRATION_SUMMARY_STREAM_COLUMNS
    return sink


def finish_kernel_summary(value, sink, *, window_spec, quote, config, marketability_out):
    summary = dict(sink.result.summary)
    entry = ('theta_marketability_ticks' in config.scale_names
        and config.source_kind('theta_marketability_ticks') == 'public_order')
    if entry:
        from .formal_public_marketability_calibration import collect_public_marketability
        sample = collect_public_marketability(value, window_spec=window_spec, quote=quote)
        summary.update({k:v for k,v in sample.summary.items() if k.startswith('theta_marketability_ticks__')})
        summary['marketability_source'] = {k:v for k,v in sample.summary.items()
            if not k.startswith('theta_marketability_ticks__')}
        if marketability_out is not None:
            marketability_out.update(sample=sample)
    return summary


def collect_kernels(value, *, window_spec, quote, config, direct_pairs=True,candidate_replay=None,
                    marketability_out=None,diagnostic_sinks=()):
    from run_open5m_kernel_calibration_szse_history import PAIR_EXECUTION
    sink = kernel_summary_sink(quote, config)
    artifacts = _build(value, window_spec=window_spec, quote=quote, sinks=(sink,*diagnostic_sinks),
        execution=PAIR_EXECUTION, structural=False, direct_pairs=direct_pairs,candidate_replay=candidate_replay)
    summary = finish_kernel_summary(value, sink, window_spec=window_spec, quote=quote,
        config=config, marketability_out=marketability_out)
    close = getattr(artifacts.pair_candidates, 'close', None)
    if close:
        close(remove_owned_staging=True)
    return summary


class _PublicVariantReducer(PairReducerSink):
    def __init__(self, plan, *, variant, window_features):
        super().__init__(plan,response_execution_mode='optimized')
        self.variant, self.window_features = variant, window_features

    def bind_context(self, artifacts):
        options = replace(artifacts.input_options, response_variant=self.variant)
        context = replace(artifacts.pair_stock_context, input_options=options)
        super().bind_context(replace(artifacts, input_options=options, pair_stock_context=context))
        self.window_features.bind(self._bbo_inputs)

    def consume_view(self, view):
        self.window_features.begin(view)
        super().consume_view(view)

    def finish(self, **kwargs):
        try:
            return super().finish(**kwargs)
        finally:
            self.window_features.clear()


class _PublicDualVariantReducer(_PublicVariantReducer):
    def __init__(self,plan,*,window_features):
        super().__init__(plan,variant='px',window_features=window_features)
        self.shared_windows=dict(shared_window_pairs=0,shared_window_chunks=0)

    def bind_context(self,artifacts):
        from .formal_bbo_matching import BboResponseCollector
        super().bind_context(artifacts)
        options=replace(artifacts.input_options,response_variant='act')
        context=replace(artifacts.pair_stock_context,input_options=options)
        act=replace(artifacts,input_options=options,pair_stock_context=context)
        self.act_inputs=self._bbo_inputs.for_variant(act)
        self.window_features.bind(self.act_inputs)
        self.act_collectors={spec:BboResponseCollector(act,c.params,support_only=True,inputs=self.act_inputs)
            for spec,c in self._bbo_collectors.items()}

    def _consume_response_sources(self,view,scored_arrays,response_arrays):
        from .formal_bbo_matching import consume_zero_penalty_variants
        try:
            for spec,collector in self._bbo_collectors.items():
                arrays=scored_arrays[spec.signature]
                telemetry=consume_zero_penalty_variants((collector,self.act_collectors[spec]),(arrays,arrays))
                for name,value in telemetry.items():
                    self.shared_windows[name]=self.shared_windows.get(name,0)+value
            return {}
        finally:
            self._bbo_inputs.clear_batch()
            self.act_inputs.clear_batch()

    def finish(self,**kwargs):
        result=super().finish(**kwargs)
        self.act_bbo_results={spec.identity:c.finish() for spec,c in self.act_collectors.items()}
        return result

    def accept_structural_shards(self, result, window_metrics):
        self.act_bbo_results = {name: value for (variant, name), value in result.bbo_results.items()
                                if variant == 'act'}
        px = {name: value for (variant, name), value in result.bbo_results.items() if variant == 'px'}
        if set(px) != set(self.act_bbo_results):
            raise ValueError('SSE structural shards returned differing response variants')
        self.result = replace(result, bbo_results=px)
        maxima = {'limit_bytes', 'peak_bytes', 'action_projection_limit_bytes', 'action_projection_peak_bytes'}
        self.shard_window_metrics = {name: (max if name in maxima else sum)(
            row.get(name, 0) for row in window_metrics) for name in set().union(*window_metrics)}
        return self.result


def collect_structural(value, *, window_spec, quote, scales, f40_source_path=None, both_variants=True,
                       direct_pairs=True, share_window_features=True, telemetry_out=None,candidate_replay=None,
                       method_version=1, liquidity_impacts=True, diagnostic_sinks=(), pair_workers=1):
    from .formal_real_data_calibration import _structural_pair_reducer_sink, _structural_pair_execution_plan
    from .formal_f40_stages import write_f40_source
    from .formal_calibration_lineage import observed_replay_lineage
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    if set(scales) != {*OBSERVED_SCALES, 'theta_marketability_ticks'}:
        raise ValueError('SSE structure requires all six explicit runtime fields')
    if any(not math.isfinite(float(v)) or float(v) <= 0 for v in scales.values()):
        raise ValueError('SSE structure requires six positive finite runtime scales')
    if pair_workers > 1 and (not both_variants or not share_window_features
                            or candidate_replay is not None or diagnostic_sinks):
        raise ValueError('SSE structural shards require both shared response variants and one support sink')
    parameters = StructuralCalibrationParameters(**scales)
    sink = _structural_pair_reducer_sink(parameters)
    sinks = [sink]
    if both_variants:
        if value.options.response_variant != 'px':
            raise ValueError('shared SSE structure collection starts with px input')
        from .formal_bbo_matching import BboWindowFeatureCache
        features = BboWindowFeatureCache(maximum_bytes=64*1024**2 if share_window_features else 0)
        if share_window_features:
            sink=_PublicDualVariantReducer(sink.plan,window_features=features)
            sinks=[sink]
        else:
            sink = _PublicVariantReducer(sink.plan,variant='px',window_features=features)
            sinks = [sink,_PublicVariantReducer(sink.plan,variant='act',window_features=features)]
    mark=time.process_time()
    artifacts = _build(value, window_spec=window_spec, quote=quote, sinks=(*sinks, *diagnostic_sinks),
                       execution=_structural_pair_execution_plan(), direct_pairs=direct_pairs,
                       candidate_replay=candidate_replay,liquidity_impacts=liquidity_impacts,
                       pair_workers=pair_workers)
    if liquidity_impacts:
        from .formal_impacts import build_market_impacts
        artifacts=replace(artifacts,market_impacts=build_market_impacts(artifacts.event_prestate,
            liquidity_only=True,public_order_behavior=True))
    component_cpu=dict(artifacts=time.process_time()-mark)
    if telemetry_out is not None and candidate_replay is not None:
        telemetry_out['candidate_replay']=dict(used=candidate_replay.ready,
            prepared_inputs_reused=candidate_replay.prepared_inputs is not None,
            retained_bytes=candidate_replay.byte_count,overflowed=candidate_replay.overflowed,
            rows=candidate_replay.stats.candidate_row_count)
    mark=time.process_time()
    result = collect_structural_calibration_observations(value.events, artifacts,
        StockMetadata('XSHG', 'STAR' if quote.code.startswith('688') else 'Main', 'global'),
        parameters=parameters, staged_f40=True, active_groups=CORRECTED344_GROUPS)
    component_cpu['structural_supports']=time.process_time()-mark
    if telemetry_out is not None and both_variants:
        telemetry_out.update(bbo_window_features=features.telemetry())
        if share_window_features:
            telemetry_out['bbo_window_features'].update(sink.shared_windows)
        if pair_workers > 1:
            stream = artifacts.pair_candidates.stream_telemetry
            telemetry_out.update(bbo_window_features=sink.shard_window_metrics,
                structural_pair_shards={name: stream[name] for name in (
                    'parallel_workers', 'parallel_wall_seconds', 'parallel_child_cpu_seconds', 'shards')})
    if telemetry_out is not None and method_version == 3:
        details = sink.result.telemetry_details if pair_workers > 1 else sink.telemetry_details()
        telemetry_out.update({name: details[name] for name in
            ('special_positive_gap_edges', 'special_gap_audited_rows', 'accepted_pair_rows')})
        if details['special_positive_gap_edges'] is None:
            raise ValueError('SSE special-gap audit does not cover the complete candidate stream')
    source = None
    mark=time.process_time()
    if f40_source_path is not None:
        source = write_f40_source(Path(f40_source_path), artifacts, date=quote.date, code=quote.code, use_dictionary=False)
    component_cpu['f40_source']=time.process_time()-mark
    mark=time.process_time()
    lineage = observed_replay_lineage(artifacts.event_prestate,
        replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True), is_sse=True)
    if method_version != 1:
        lineage['feature_scope_sha256'] = scope_content_sha256(method_version=method_version)
    close = getattr(artifacts.pair_candidates, 'close', None)
    if close:
        close(remove_owned_staging=True)
    component_cpu['lineage_and_release']=time.process_time()-mark
    mark=time.process_time()
    from .formal_calibration_quantiles import reduce_stock_day
    variant_supports = {value.options.response_variant: result.supports['lambda42.best_R']}
    if both_variants:
        act_results=sink.act_bbo_results if share_window_features else sinks[1].result.bbo_results
        variant_supports['act'] = reduce_stock_day(np.concatenate([
            item.best_positive for item in act_results.values()]))
    if telemetry_out is not None:
        component_cpu['variant_supports']=time.process_time()-mark
        telemetry_out['component_cpu_seconds']=component_cpu
        telemetry_out['artifact_wall_seconds']=dict(artifacts.phase_seconds)
        telemetry_out['pair_child_axes_reused']=bool(
            artifacts.pair_candidates.stream_telemetry.get('pair_child_axes_reused', False))
        by_variant={value.options.response_variant:sink.result.bbo_results}
        if both_variants:
            by_variant['act']=act_results
        telemetry_out['bbo_positive_candidate_counts']={variant:{
            item.telemetry['registered_logic']:item.telemetry['positive_response_candidates']
            for item in results.values()} for variant,results in by_variant.items()}
    return result, source, lineage, variant_supports
