"""为冻结344列因子的新增日期建立独立参考输入与覆盖凭证。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, timedelta
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys

ENTRY = 'scripts/prepare_corrected344_incremental_inputs.py'
EXEMPTION_SUPPLEMENT = 'configs/szse_incremental_quote_exemptions_20261101.yaml'
INPUT_BUDGET = 256 * 1024**2
RANGES = (('000000', '099999'), ('300000', '399999'))


def incremental_dates(calendar, start, end, *, parent_last):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first <= date.fromisoformat(parent_last) or first > last:
        raise ValueError('incremental dates must follow the complete parent calendar')
    days = []
    while first <= last:
        year = calendar['years'].get(str(first.year))
        if not year or not year.get('sources'):
            raise ValueError('incremental calendar requires registered official sources')
        value = first.isoformat()
        if first.weekday() < 5 and not any(lo <= value <= hi for lo, hi in year['closed_ranges']):
            days.append(value)
        first += timedelta(days=1)
    if not days or days[0] != start or days[-1] != end:
        raise ValueError('incremental endpoints must be complete candidate trading days')
    return days


def independent_root(root, parent):
    root, parent = Path(root).resolve(), Path(parent).resolve()
    if root == parent or root in parent.parents or parent in root.parents:
        raise ValueError('incremental inputs must preserve an independent parent bank')
    return root


def equity_rows(frame):
    return frame.loc[frame.order_book_id.astype(str).str.fullmatch(r'[03]\d{5}\.XSHE')].copy()


def validate_l1_day(day, frames):
    keys = None
    for table in ('instrument_daily', 'daily_bar', 'st_status'):
        frame = frames[table]
        current = sorted(frame.order_book_id.astype(str))
        if (not current or len(current) != len(set(current)) or not frame.date.astype(str).eq(day).all()
                or keys is not None and current != keys):
            raise ValueError('incremental L1 day/date/stock membership differs: ' + day + '/' + table)
        keys = current
    flags = frames['st_status'].is_st.astype(str)
    if not flags.isin(('0', '1')).all():
        raise ValueError('incremental ST status must retain explicit binary observations')
    return [value.split('.')[0] for value in keys]


def latest_instruments(frames, start, end):
    import pandas as pd
    from algobench.anchors.l1_fetch import build_instruments
    raw = pd.concat(frames, ignore_index=True).sort_values('date', ascending=False, kind='stable')
    for column in ('exchange', 'board_type', 'listed_date'):
        if raw.groupby('order_book_id')[column].nunique(dropna=False).gt(1).any():
            raise ValueError('incremental instrument metadata requires a dated transition: ' + column)
    return build_instruments(raw.drop_duplicates('order_book_id', keep='first'), start=start, end=end)


def reconcile_membership(universe, source_codes):
    from algobench.formal_model328_manifest import content_hash
    if set(universe.date.astype(str)) != set(source_codes):
        raise ValueError('incremental reference and source date coverage differ')
    result = []
    for day, frame in universe.groupby('date', sort=True):
        codes, observed = sorted(frame.code.astype(str)), source_codes[day]
        if codes != sorted(set(codes)) or observed != sorted(set(observed)) or set(observed) - set(codes):
            raise ValueError('incremental source stocks escape the formal lifecycle universe')
        missing = sorted(set(codes) - set(observed))
        delisted = sorted(str(row.code) for row in frame.itertuples(index=False)
                          if str(row.code) in missing and str(row.de_listed_date) == day)
        result.append(dict(date=day, stock_days=len(codes), stock_keys_sha256=content_hash(codes),
            observed_l1_stock_days=len(observed), observed_l1_stock_keys_sha256=content_hash(observed),
            missing_l1_codes=missing, delisted_on_target_date=delisted,
            unresolved_missing=sorted(set(missing) - set(delisted))))
    return result


def bind_source_identity(expected, existing, *, resume, origin_revision, execution_revision):
    if existing is None:
        if origin_revision != execution_revision:
            raise ValueError('a source origin is required to resume existing incremental inputs')
    elif not resume or existing != expected:
        raise ValueError('incremental input resume identity differs')
    return expected


def extend_exemption_catalog(frozen, supplement, *, parent_last):
    """保留完整冻结目录，仅加入日期在父批次之后的公告证据。"""
    import yaml
    from algobench.formal_quote_tick_evidence import load_rule_3315_exemption_catalog
    original, extra = (load_rule_3315_exemption_catalog(path) for path in (frozen, supplement))
    from algobench.formal_factor_production_scope import checked_dates
    checked_dates([parent_last])
    if set(original.reasons) & set(extra.reasons) or any(day <= parent_last for day, _ in extra.reasons):
        raise ValueError('incremental quote exemptions must add unique post-parent identities')
    result = yaml.safe_load(Path(frozen).read_text(encoding='utf-8'))
    result['entries'] += yaml.safe_load(Path(supplement).read_text(encoding='utf-8'))['entries']
    return result


def count_raw_rows(day, code, table):
    from snapshot.io import build_select_sql
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    plan = QueryPlan.for_research(day, [code], tables=[table],
        columns_by_table={table: ('code', 'channel_no', 'seq')})
    telemetry = []
    count = sum(len(getattr(raw, table)) for raw in iter_raw_day_by_code(plan, arrow_threads=4,
        telemetry_sink=lambda row: telemetry.append(asdict(row))))
    return dict(row_count=count, query_sha256=hashlib.sha256(
        build_select_sql(plan.code_range_spec(table, [code])).encode()).hexdigest(), queries=telemetry)


def annotate_absences(files, universe, coverage, dates, identity_sha256, execution_revision, business_revision):
    from audit_intraday_stock_day_absences import audit, _identity_sha256
    from run_formal_panel import _build_interval_universe_loader
    failures = [dict(date=row['date'], reason='formal_panel_target_daily_bar_universe_mismatch',
        missing=row['unresolved_missing'], unresolved_missing=row['unresolved_missing'], resolved_missing=[], extra=[])
        for row in coverage if row['unresolved_missing']]
    candidates = dict(schema_version='intraday-interval-quote-tick-audit-v1',
        status='diagnostic_failures_observed' if failures else 'passed',
        start=dates[0], end=dates[-1], identity_sha256=identity_sha256,
        audit_scope='unresolved daily-bar membership after declared delisting boundaries; quote-grid validation pending',
        skipped_data_failure_dates=failures)
    relative = Path('coverage/unresolved-l1-stock-days.json')
    existing = files.existing(relative)
    if existing is not None and existing != candidates:
        raise ValueError('incremental absence candidate identities changed')
    reference = files.keep(files.root / relative) if existing is not None else files.json(relative, candidates)
    proof_relative = Path('coverage/no-event-evidence.json')
    proof = files.existing(proof_relative)
    if proof is None:
        queries = []
        def counter(day, code, table):
            result = count_raw_rows(day, code, table)
            queries.extend(result['queries'])
            return result
        proof = audit(quote_audit=reference['path'], requested_start=dates[0], requested_end=dates[-1],
            business_revision=business_revision, execution_revision=execution_revision, raw_row_counter=counter)
        proof['bounded_query_telemetry'] = queries
        files.json(proof_relative, proof)
    expected = {(row['date'], code) for row in coverage for code in row['unresolved_missing']}
    actual = {(row['date'], row['code']) for row in proof['identities']}
    if (proof['status'] != 'complete' or expected != actual or proof['identity_count'] != len(expected)
            or proof['identities_sha256'] != _identity_sha256(proof['identities'])
            or proof['quote_audit']['sha256'] != reference['sha256']
            or any(row['reason'] != 'suspended_no_l1_events' or set(row['raw_l2']) != {'order', 'trade', 'cancel'}
                   or any(type(item['row_count']) is not int or item['row_count'] != 0
                          or not re.fullmatch(r'[0-9a-f]{64}', item['query_sha256']) for item in row['raw_l2'].values())
                   for row in proof['identities'])):
        raise ValueError('incremental no-event evidence does not cover the exact unresolved identities')
    base = universe
    loader = _build_interval_universe_loader({'stock_day_absence_evidence': {'payload': proof}},
        base_loader=lambda _cfg, requested: base.loc[base.date.isin(requested)].copy())
    return loader(None, dates), files.keep(files.root / proof_relative)


def frozen_scales(binding, codes, dates):
    from algobench.formal_structural_binding import resolve_stock_structural_scales
    history = binding['bundle']['parameter_groups']['f85_depth_scale']['values'].get('stock_metadata_history', {})
    result = {}
    for code in codes:
        transitions = {dates[0], dates[-1]}
        for row in history.get(code, ()):
            effective = next((day for day in dates if day >= row['date']), None)
            if effective is not None:
                transitions.add(effective)
        result[code] = {day: resolve_stock_structural_scales(binding, code, date=day) for day in sorted(transitions)}
    return result


def l2_readiness(day, bars, *, probe_codes=('000001','300750'), closing_trade_window_seconds=1):
    """日期水位抽样独立于逐股正式输入验收。"""
    import pandas as pd
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    active = bars.assign(_volume=pd.to_numeric(bars.volume, errors='raise'))
    active = active.loc[active._volume.gt(0)]
    available = set(active.order_book_id.astype(str).str.split('.').str[0])
    codes = [code for code in probe_codes if code in available]
    if len(probe_codes) != 2 or len(set(codes)) != 2:
        raise ValueError('incremental date readiness requires both registered liquid-stock probes')
    tables = ('order', 'trade', 'cancel')
    if type(closing_trade_window_seconds) is not int or not 1<=closing_trade_window_seconds<=60:
        raise ValueError('收盘到库检查窗口须为1至60秒')
    closing_start=pd.Timestamp(day+' 15:00:00')
    closing_end=closing_start+pd.Timedelta(seconds=closing_trade_window_seconds)
    intervals = (DataTimeInterval(None, day + ' 09:35:00'),
                 DataTimeInterval(day + ' 14:59:00', str(closing_end)))
    telemetry, stocks = [], []
    plan = QueryPlan.for_research(day, codes, tables=tables,
        columns_by_table={table: ('code', 'channel_no', 'seq', 'data_time') for table in tables},
        data_time_intervals_by_table={table: intervals for table in tables})
    for raw in iter_raw_day_by_code(plan, arrow_threads=4,
                                    telemetry_sink=lambda row: telemetry.append(asdict(row))):
        item = dict(code=raw.code, tables={})
        for table in tables:
            frame = getattr(raw, table)
            if frame.empty:
                raise ValueError('incremental L2 date/table probe is empty: ' + day + '/' + table)
            times = frame.data_time.astype(str)
            item['tables'][table] = dict(rows=len(frame), min_data_time=times.min(), max_data_time=times.max())
        if not closing_start<=pd.Timestamp(item['tables']['trade']['max_data_time'])<closing_end:
            raise ValueError('incremental date probe lacks the closing trade watermark: ' + day+'/'+raw.code)
        stocks.append(item)
    if sorted(item['code'] for item in stocks) != sorted(codes):
        raise ValueError('incremental L2 date probe stock coverage differs')
    return dict(date=day, scope='two-stock opening-and-closing date readiness',
                closing_trade_window=dict(start=str(closing_start),end=str(closing_end)),
                individual_stock_completeness='verified by accepted factor-day replay', stocks=stocks, queries=telemetry)


class RetainedInputs:
    def __init__(self, root, hot, publisher, *, account=None):
        self.root, self.hot, self.publisher = root, hot, publisher
        if account is None:
            from cleanup_wangly_s3 import Objects
            self.objects = Objects(timeout=20)
        else:
            from cleanup_s3_retired_trials import client
            self.objects = client(account)
        self.mount = Path('/home') / (account or 'wangly') / 'hdd-store'
        self.native_frame_readback = account is not None
        self.artifacts = {}

    def existing(self, relative):
        found = self.publisher.read_json(self.root / relative, optional=True)
        if found is not None:
            self.keep(self.root / relative)
        return found

    def _inspect(self, path, expected=None):
        path = Path(path)
        if '..' in path.parts or not path.is_absolute() or self.root not in path.parents:
            raise ValueError('incremental input artifact escapes its owned namespace')
        digest = self.publisher.readback_sha256(path)
        if expected is not None and digest != expected:
            raise ValueError('signed incremental input changed: ' + str(path))
        size = self.objects.head(path.relative_to(self.mount).as_posix())['bytes']
        value = dict(path=str(path), sha256=digest, bytes=size)
        return value

    def _remember(self, value):
        self.artifacts[value['path']] = value
        if sum(row['bytes'] for row in self.artifacts.values()) > INPUT_BUDGET:
            raise ValueError('incremental reference inputs exceed their retained byte budget')
        return value

    def keep(self, path, expected=None):
        return self._remember(self._inspect(path,expected))

    def keep_many(self, artifacts):
        """最多四路完整回读独立对象，按清单顺序登记身份及总预算。"""
        with ThreadPoolExecutor(max_workers=4) as pool:
            values=pool.map(lambda ref:self._inspect(ref['path'],ref['sha256']),artifacts)
            return [self._remember(value) for value in values]

    def publish(self, relative, writer):
        local = self.hot / relative
        local.parent.mkdir(parents=True, exist_ok=True)
        writer(local)
        return self.publish_prepared(relative)

    def publish_prepared(self, relative):
        from algobench.artifact_io import publish_file
        local = self.hot / relative
        digest = publish_file(local, self.root / relative, object_publication=self.publisher, remove_source=True)
        return self.keep(self.root / relative, digest)

    def json(self, relative, value):
        from algobench.ml.artifacts import atomic_write_json
        return self.publish(relative, lambda path: atomic_write_json(path, value))

    def parquet(self, relative, frame):
        return self.publish(relative, lambda path: frame.to_parquet(path, index=False))

    def frame(self, artifact, *, columns=None):
        import pandas as pd
        path = Path(artifact['path'])
        self.keep(path, artifact['sha256'])
        if not self.native_frame_readback:
            return pd.read_parquet(path,columns=columns)
        local = self.hot / 'readback' / path.relative_to(self.root)
        self.publisher.stage_verified(path, local, expected_sha256=artifact['sha256'],
                                      maximum_bytes=INPUT_BUDGET)
        try:
            return pd.read_parquet(local,columns=columns)
        finally:
            local.unlink()


def prepare(args):
    root = args.source_root.resolve()
    sys.path[:0] = [str(root / name) for name in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src')]
    from algobench.anchors import l1_fetch, l1_io
    from algobench.anchors.rqdata_fetch import _batch_record, _conform_frame
    from algobench.config import load_config
    from algobench.formal.reference import load_formal_universe
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_raw_bank_startup import file_identity, object_publication_settings
    from algobench.formal_runtime_corrected344 import corrected344_structural_binding
    from algobench.paths import rqdata_batch_manifest_path, rqdata_raw_path
    from build_szse_model328_quote_validation import history_dates
    from run_corrected344_factor_production import require_empty_bank
    from cleanup_wangly_s3 import Objects
    import pandas as pd
    import yaml

    def git(*values):
        return subprocess.check_output(['git', '-C', str(root), *values])
    if (git('rev-parse', 'HEAD').decode().strip() != args.expected_revision
            or git('branch', '--show-current').decode().strip() != 'main'
            or git('status', '--porcelain=v1', '--untracked-files=all').strip()
            or git('show', args.controller_revision + ':' + ENTRY) != Path(__file__).read_bytes()):
        raise ValueError('incremental input execution must match its frozen source and published controller')
    parent_raw = args.parent_acceptance.read_bytes()
    if hashlib.sha256(parent_raw).hexdigest() != args.expected_parent_acceptance_sha256:
        raise ValueError('incremental parent acceptance bytes differ')
    parent = json.loads(parent_raw)
    from algobench.formal_factor_production_scope import checked_dates, checked_sha
    checked_dates(parent['canonical_dates'])
    frozen_runtime_sha=checked_sha(parent['runtime_sha256'])
    if (parent['progress']['status'] != 'complete' or parent['controller_exit']['exit_codes'] != [0]):
        raise ValueError('incremental inputs require an accepted frozen parent')
    seed = json.loads(args.parent_preflight.read_text())
    if (seed['revision'] != parent['mathematical_revision']
            or seed['content_sha256'] != content_hash({k: v for k, v in seed.items() if k != 'content_sha256'})):
        raise ValueError('incremental parent preflight content differs')
    runtime_raw = Path(seed['fixed_inputs']['runtime']['path']).read_bytes()
    if hashlib.sha256(runtime_raw).hexdigest() != frozen_runtime_sha:
        raise ValueError('frozen numerical parameter bytes changed')
    runtime = json.loads(runtime_raw)
    calendar_path = root / 'lv2_snapshot_workspace/src/trading_holidays.json'
    dates = incremental_dates(json.loads(calendar_path.read_text()), args.start_date, args.end_date,
                              parent_last=parent['canonical_dates'][-1])
    publisher = object_publication_settings(args)
    if publisher is None:
        raise ValueError('incremental reference inputs require an independent object namespace')
    args.output_root = independent_root(args.output_root, parent['progress']['output_root'])
    identity = dict(schema_version='corrected344-incremental-inputs-v1', dates=dates,
        mathematical_revision=parent['mathematical_revision'], controller_revision=args.controller_revision,
        parent_acceptance=file_identity(args.parent_acceptance), parent_preflight=file_identity(args.parent_preflight),
        parent_run_identity_sha256=parent['run_identity_sha256'], runtime_sha256=frozen_runtime_sha,
        calendar=file_identity(calendar_path), input_policy='single-date-code-range-v1')
    args.hot_root.mkdir(parents=True, exist_ok=True)
    files = RetainedInputs(args.output_root, args.hot_root, publisher)
    previous = files.existing(Path('run_identity.json'))
    origin = args.origin_controller_revision or args.controller_revision
    identity['controller_revision'] = origin
    if origin != args.controller_revision:
        git('merge-base', '--is-ancestor', origin, args.controller_revision)
    bind_source_identity(identity, previous, resume=args.resume,
                         origin_revision=origin, execution_revision=args.controller_revision)
    if previous is None:
        require_empty_bank(Objects(timeout=20), args.output_root)
        files.json(Path('run_identity.json'), identity)
    completed = files.existing(Path('INPUTS_COMPLETE.json'))
    if completed is not None:
        if completed['identity'] != identity:
            raise ValueError('incremental input completion identity differs')
        for artifact in completed['artifacts']:
            files.keep(artifact['path'], artifact['sha256'])
        return dict(status='accepted', resumed=True, complete=files.artifacts[str(args.output_root / 'INPUTS_COMPLETE.json')],
                    retained_bytes=sum(row['bytes'] for row in files.artifacts.values()))

    bars, instruments, statuses, coverage = [], [], [], []
    for day in dates:
        observe_scope_resources()
        relative = Path('source-days') / day
        record = files.existing(relative / 'COMPLETE.json')
        if record is None:
            frames, queries = {}, []
            for table in ('instrument_daily', 'daily_bar', 'st_status'):
                frames[table] = equity_rows(l1_io.fetch_l1_day(table, day=day, exchange='XSHE',
                    ranges=RANGES, telemetry=queries.append))
                if table != 'instrument_daily':
                    frames[table] = frames[table].loc[frames[table].order_book_id.isin(frames['instrument_daily'].order_book_id)].copy()
            codes = validate_l1_day(day, frames)
            ready = l2_readiness(day, frames['daily_bar'])
            artifacts = {table: files.parquet(
                Path('quotes/l1-bars') / day / 'bars.parquet' if table == 'daily_bar' else relative / (table + '.parquet'),
                frame) for table, frame in frames.items()}
            record = dict(date=day, identity_sha256=content_hash(identity), codes=codes,
                          artifacts=artifacts, queries=queries, l2_readiness=ready)
            files.json(relative / 'COMPLETE.json', record)
        if record['identity_sha256'] != content_hash(identity) or record['date'] != day:
            raise ValueError('incremental source day belongs to a different input generation')
        frames = {table: files.frame(item) for table, item in record['artifacts'].items()}
        if validate_l1_day(day, frames) != record['codes']:
            raise ValueError('incremental signed source membership changed')
        bars.append(frames['daily_bar']); instruments.append(frames['instrument_daily']); statuses.append(frames['st_status'])
        coverage.append(dict(date=day, stock_days=len(record['codes']), stock_keys_sha256=content_hash(record['codes']),
                             l2_readiness=record['l2_readiness']))
        print(json.dumps(dict(stage='incremental_source_day', date=day, stock_days=len(record['codes']))), flush=True)

    reference_output = args.output_root / 'reference-output'
    raw_config = json.loads(json.dumps(load_config(seed['config']['path']).raw))
    raw_config['paths']['output_root'] = str(reference_output)
    config_relative = Path('reference-config.yaml')
    config_ref = files.publish(config_relative, lambda path: path.write_text(yaml.safe_dump(raw_config, allow_unicode=True), encoding='utf-8'))
    cfg = load_config(config_ref['path'])
    reference_frames = dict(trading_calendar=l1_fetch.build_trading_calendar(pd.DataFrame({'date': dates})),
        instruments=latest_instruments(instruments, dates[0], dates[-1]),
        daily_price=l1_fetch.build_daily_price(pd.concat(bars, ignore_index=True)),
        st_status=l1_fetch.build_st_status(pd.concat(statuses, ignore_index=True)))
    records = []
    for dataset, frame in reference_frames.items():
        normalized = _conform_frame(dataset, frame, provider='DorisL1', schema_version='l1-v1')
        target = rqdata_raw_path(reference_output) / dataset / (dataset + '.parquet')
        relative = target.relative_to(args.output_root)
        local = args.hot_root / relative
        local.parent.mkdir(parents=True, exist_ok=True)
        normalized.to_parquet(local, index=False)
        record = _batch_record(dataset, dataset + '__' + dates[0] + '_' + dates[-1], local, normalized,
                               status='fetched', provider='DorisL1', schema_version='l1-v1')
        if record.duplicate_primary_keys or record.abnormal_values:
            raise ValueError('incremental reference schema or value gate failed: ' + dataset)
        files.publish_prepared(relative)
        records.append(asdict(replace(record, path=str(target))))
    manifest_relative = rqdata_batch_manifest_path(reference_output).relative_to(args.output_root)
    manifest_ref = files.publish(manifest_relative, lambda path: path.write_text(
        ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in records), encoding='utf-8'))
    universe = load_formal_universe(cfg, dates)
    reconciled = reconcile_membership(universe, {day: sorted(frame.order_book_id.astype(str).str.split('.').str[0])
                                               for day, frame in zip(dates, instruments, strict=True)})
    readiness = {row['date']: row['l2_readiness'] for row in coverage}
    coverage = [{**row, 'l2_readiness': readiness[row['date']]} for row in reconciled]
    universe, absence = annotate_absences(files, universe, coverage, dates, content_hash(identity),
                                          args.controller_revision, args.expected_revision)
    binding = corrected344_structural_binding(runtime['structural_calibration'])
    scales = frozen_scales(binding, sorted(universe.code.unique()), dates)
    catalog, catalog_binding = None, None
    if args.quote_exemption_supplement is not None:
        from algobench.formal_quote_tick_evidence import DEFAULT_EXEMPTION_CATALOG
        if git('show', args.controller_revision + ':' + EXEMPTION_SUPPLEMENT) != args.quote_exemption_supplement.read_bytes():
            raise ValueError('incremental quote exemption supplement differs from its published Git blob')
        merged = extend_exemption_catalog(DEFAULT_EXEMPTION_CATALOG, args.quote_exemption_supplement,
            parent_last=parent['canonical_dates'][-1])
        artifact = files.publish(Path('quotes/rule-3315-exemptions.yaml'), lambda path: path.write_text(
            yaml.safe_dump(merged, allow_unicode=True), encoding='utf-8'))
        catalog = Path(artifact['path'])
        catalog_binding = dict(frozen=file_identity(DEFAULT_EXEMPTION_CATALOG),
            supplement=file_identity(args.quote_exemption_supplement), merged=artifact)
    quote = build_quotes(files, universe, dates, bars, history_dates, publisher, content_hash(identity),
                         exemption_catalog_path=catalog)
    if hashlib.sha256(Path(seed['fixed_inputs']['runtime']['path']).read_bytes()).hexdigest() != frozen_runtime_sha:
        raise ValueError('frozen parameters changed during incremental input preparation')
    result = dict(schema_version='corrected344-incremental-input-completion-v1', status='accepted', identity=identity,
        execution_controller_revision=args.controller_revision,
        dates=dates, stock_days=len(universe), config=config_ref, l1_manifest=manifest_ref, coverage=coverage,
        stock_day_absence_evidence=absence,
        quote_exemption_catalog=catalog_binding,
        frozen_scale_stock_count=len(scales), frozen_scale_resolution_sha256=content_hash(scales),
        quote_tick_validation_root=str(args.output_root / 'quotes'), quote_input_identity=quote,
        parameter_estimation_calls=0, scope_resource_observation=observe_scope_resources(),
        artifacts=sorted(files.artifacts.values(), key=lambda row: row['path']))
    complete = files.json(Path('INPUTS_COMPLETE.json'), result)
    return dict(status='accepted', complete=complete, dates=len(dates), stock_days=len(universe),
                retained_bytes=sum(row['bytes'] for row in files.artifacts.values()))


def build_quotes(files, universe, dates, target_bars, history_dates, publisher, identity_sha256,
                 *, exemption_catalog_path=None):
    import pandas as pd
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_quote_tick_cache import validate_szse_quote_reference_inputs
    from algobench.formal_quote_tick_evidence import build_formal_quote_tick_daily_validations
    from algobench.formal_quote_tick_collection import read_daily_bars
    codes = sorted(universe.code.astype(str).unique())
    codes_sha256 = content_hash(codes)
    known = dict(zip(dates, target_bars, strict=True))
    frames, artifacts = [], []
    calendar = list(history_dates(dates))
    for day in calendar:
        relative = Path('quotes/l1-bars') / day
        record = files.existing(relative / 'COMPLETE.json')
        if record is None:
            if day in known:
                frame = known[day]
                source = files.publisher.read_json(files.root / 'source-days' / day / 'COMPLETE.json')
                queries = [row for row in source['queries'] if row['table'] == 'daily_bar']
                bar = files.keep(source['artifacts']['daily_bar']['path'], source['artifacts']['daily_bar']['sha256'])
                telemetry = dict(date=day, policy='single-date-code-range-v1', queries=queries)
            else:
                frame, telemetry = read_daily_bars(day, codes)
                bar = files.parquet(relative / 'bars.parquet', frame)
            query = files.json(relative / 'query.json', telemetry)
            record = dict(date=day, identity_sha256=identity_sha256, codes_sha256=codes_sha256, artifacts=[bar, query])
            files.json(relative / 'COMPLETE.json', record)
        if (record['date'] != day or record['identity_sha256'] != identity_sha256
                or record['codes_sha256'] != codes_sha256):
            raise ValueError('incremental quote history resume identity differs')
        for artifact in record['artifacts']:
            files.keep(artifact['path'], artifact['sha256'])
        frames.append(files.frame(record['artifacts'][0]))
        artifacts.extend(record['artifacts'])
    collection = files.json(Path('quotes/collection_manifest.json'),
        dict(identity_sha256=identity_sha256, dates=calendar, artifacts=artifacts))
    proof = files.json(Path('quotes/source-proof.json'), dict(status='accepted', policy='single-date-code-range-v1',
        collection_manifest=collection, date_count=len(calendar),
        field_units='unadjusted raw CNY daily prices; raw share volume, turnover and trade count'))
    combined = pd.concat(frames, ignore_index=True)
    combined.attrs['bounded_query_evidence'] = dict(policy='single-date-code-range-v1',
        source_proof_path=proof['path'], source_proof_sha256=proof['sha256'],
        collection_manifest_sha256=collection['sha256'])
    def provider(start, end, requested):
        if list(requested) != codes or end != dates[-1]:
            raise ValueError('incremental quote provider scope differs')
        return combined
    options = dict(exemption_catalog_path=exemption_catalog_path) if exemption_catalog_path is not None else {}
    payloads = build_formal_quote_tick_daily_validations(universe, dates, daily_bar_provider=provider, **options)
    references = []
    for day in dates:
        selected = sorted(universe.loc[universe.date.eq(day), 'code'].astype(str))
        references.append(files.json(Path('quotes/XSHE') / day / 'quote-reference.json',
            dict(schema_version='szse-quote-tick-reference-v1', exchange='XSHE', date=day, expected_codes=selected,
                 quote_tick_daily_validation=payloads[day], source_proof=proof)))
    verified = validate_szse_quote_reference_inputs(files.root / 'quotes', canonical_dates=dates,
                                                    object_publication=publisher)
    files.json(Path('quotes/QUOTE_VALIDATION_RESULT.json'), dict(status='accepted', dates=dates,
        stock_days=len(universe), quote_references=references, input_identity=verified))
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source-root', 'parent-acceptance', 'parent-preflight', 'output-root', 'hot-root', 'object-publication-mount'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('controller-revision', 'expected-revision', 'expected-parent-acceptance-sha256', 'end-date', 'object-publication-prefix'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--start-date', required=True)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--origin-controller-revision')
    parser.add_argument('--quote-exemption-supplement', type=Path)
    result = prepare(parser.parse_args())
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
