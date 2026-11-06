"""共同 OOF 检查点；阶段结束只发布 Development 工件。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import hashlib
import importlib.metadata
import json
import platform
import time

import numpy as np

from .bootstrap import derive_seed
from .contracts import ContractError, logical_hash
from .open5m_330_ranking import build_training_spec, build_dataset, assert_effective_identity, dataset_parameters
from .open5m_330_runtime import assemble_training_block, ancestor_memory_snapshot, process_tree_rss_bytes
from .szse344_contract import checkpoints, immutable_json, require_authorization
from .szse344_evaluation import CohortStopper, checkpoint_summary, evaluate_checkpoint, tracked_lanes
from .szse344_stopping import make_stopper, primary_lane
from .szse344_search import training_units, summarize_development, select_results, validate_stage_manifest


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def execution_resources(threads,workers):
    if (type(threads) is not int or type(workers) is not int
            or min(threads,workers)<1 or threads*workers>16):
        raise ContractError('原生线程与并发总额不能超过16核，且必须为正整数')
    return dict(model_threads=threads,advance_workers=workers)


def execution_identity(contract, path_factory, *, threads=None,workers=None,input_cache_days=None,dataset_cache=None):
    versions = {}
    for name in ('numpy','pandas','pyarrow','lightgbm'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = 'not-installed'
    identity=dict(contract_hash=contract.contract_hash(), python=platform.python_version(), dependencies=versions,
        engine=f'{path_factory.__module__}.{path_factory.__qualname__}')
    if threads is not None or workers is not None:
        identity['resources']=execution_resources(threads,workers)
    if input_cache_days is not None:
        if type(input_cache_days) is not int or not 1<=input_cache_days<=683:
            raise ContractError('日块缓存必须为1至683个交易日')
        identity['input_cache_days']=input_cache_days
    if dataset_cache is not None:
        identity['dataset_cache']=dataset_cache.execution_identity()
    return identity


def training_spec(contract, candidate, *, threads, maximum, seed=None):
    spec = build_training_spec(contract.science, candidate, num_threads=threads, max_daily_cross_section=maximum)
    parameters = dict(spec.parameters)
    master = contract.science.execution.seed if seed is None else int(seed)
    for namespace, field in (('model', 'seed'), ('data', 'data_random_seed'), ('feature', 'feature_fraction_seed'), ('bagging', 'bagging_seed')):
        parameters[field] = derive_seed(f'open5m330_{namespace}', fold='runtime',
            candidate='common_random_numbers_v2', replicate=master, master_seed=master).seed32
    return replace(spec, parameters=parameters)


def check_memory(limit_bytes, *, reserve=0):
    rss = process_tree_rss_bytes() or 0
    # Linux 正式路径优先核对账户祖先 cgroup；Windows 测试只核对进程树。
    observed = ancestor_memory_snapshot()
    for row in observed:
        current = row.get('memory.current')
        for field in ('memory.high', 'memory.max'):
            maximum = row.get(field)
            if current is not None and maximum not in (None, 'max') and int(current) + reserve >= int(maximum):
                raise ContractError('账户内存余量不足，保留已完成工件')
    if rss + reserve >= limit_bytes:
        raise ContractError('训练驻留超过内存准入线')
    return rss


class NativePath:
    def __init__(self, contract, candidate, train_blocks, validation, *, threads, seed=None, memory_limit=100 * 1024**3, observer=None, dataset_cache=None):
        import lightgbm as lgb
        self.contract = contract
        self.validation = validation
        estimate = sum(b.features.nbytes + b.raw_return.nbytes for b in [*train_blocks, *validation]) * 3
        check_memory(memory_limit, reserve=estimate)
        self.observer = observer
        started = time.perf_counter()
        binding = dataset_cache.bind(contract, candidate, train_blocks, threads=threads, seed=seed) if dataset_cache else None
        if binding and binding['hit']:
            training = assemble_training_block(contract.science, candidate, train_blocks, include_features=False)
        else:
            training = assemble_training_block(contract.science, candidate, train_blocks)
        self.training_rows = int(training['target'].size)
        if observer is not None:
            observer('assemble', time.perf_counter() - started)
        self.spec = training_spec(contract, candidate, threads=threads, maximum=training['max_daily_cross_section'], seed=seed)
        started = time.perf_counter()
        if dataset_cache:
            dataset = dataset_cache.dataset(binding, self.spec, training)
        else:
            dataset = build_dataset(self.spec, training['features'], training['target'], training['weight'], group=training['group'])
        dataset.free_raw_data = True
        self.booster = lgb.Booster(params=self.spec.parameters, train_set=dataset)
        self.iteration, self.terminal, self.threads = 0, False, threads
        if validation:
            features = np.concatenate([b.features for b in validation])
            valid = lgb.Dataset(features, label=np.zeros(len(features)), reference=dataset, free_raw_data=True,
                params=dataset_parameters(self.spec))
            if self.spec.is_ranking:
                valid.set_group([b.size for b in validation])
            self.booster.add_valid(valid, 'oof')
        if observer is not None:
            observer('binning', time.perf_counter() - started)

    def _advance_rounds(self, iteration):
        if iteration < self.iteration:
            raise ContractError('原生树路径不能倒退')
        while self.iteration < iteration and not self.terminal:
            started = time.perf_counter() if self.observer is not None else 0
            self.terminal = bool(self.booster.update())
            self.iteration += 1
            if self.observer is not None:
                self.observer('round', time.perf_counter() - started)
        # 自然终止后保留同一预测参加后续共同检查点。
        self.iteration = iteration

    def advance_rounds(self, iteration):
        self._advance_rounds(iteration)

    def advance(self, iteration):
        self._advance_rounds(iteration)
        if not self.validation:
            return []
        captured = []
        def capture(prediction, dataset):
            captured.append(prediction.copy())
            return []
        started = time.perf_counter() if self.observer is not None else 0
        self.booster.eval_valid(feval=capture)
        if self.observer is not None:
            self.observer('prediction', time.perf_counter() - started)
        if len(captured) != 1:
            raise ContractError('原生验证预测未完整返回')
        return list(np.split(captured[0], np.cumsum([b.size for b in self.validation])[:-1]))

    def save(self, path):
        effective = assert_effective_identity(self.contract.science, self.spec, self.booster)
        from .open5m_330_ranking import effective_parameters
        observed = effective_parameters(self.booster)
        for field in ('seed', 'data_random_seed', 'feature_fraction_seed', 'bagging_seed', 'num_threads'):
            if observed.get(field) != self.spec.parameters[field]:
                raise ContractError(f'原生参数回读不一致：{field}')
        self.booster.save_model(str(path))
        return dict(effective_parameters=effective, actual_trees=self.booster.current_iteration(), terminal=self.terminal)

    def close(self):
        self.booster.free_dataset()
        self.booster = None
        self.validation = []


def run_cohort(contract, unit, folds, block_for, *, manifest_hash, threads=1, workers=16,
               path_factory=NativePath, subsets=None, dataset_cache=None, stopping_rule='R0',
               through=None, prefix=None, fold_parallel=False, fixed_rounds=None, seed=None):
    execution_resources(threads,workers)
    candidates = unit['candidates']
    lead, pair = candidates[0], len(candidates) == 2
    grid = checkpoints(lead['learning_rate'], lead['max_boost_round'])
    if fixed_rounds is not None:
        if fixed_rounds not in grid or through is not None or prefix is not None:
            raise ContractError('固定轮数须来自冻结检查点')
        grid = [fixed_rounds]
        stopper = None
    else:
        stopper = make_stopper(lead['learning_rate'], tracked_lanes(lead, pair=pair), stopping_rule)
    if through is not None and (through not in grid or through >= grid[-1]):
        raise ContractError('共同检查点暂停轮次不合法')
    end = grid[-1] if through is None else through
    records, curve, start = [], [], 0

    def tracked(summary):
        return {(r['strategy'], r['q']): r for r in summary
                if r['subset'] == 'all' and (r['strategy'], r['q']) in stopper.lanes}

    if prefix is not None:
        start = prefix['stopped_iteration']
        curve = list(prefix['checkpoint_curve'])
        records = list(prefix['records'])
        if (prefix.get('manifest_hash') != manifest_hash or prefix.get('unit_id') != unit['unit_id']
                or prefix.get('status') != 'development_checkpoint' or stopping_rule != 'D8'
                or prefix.get('stopping_rule') != stopping_rule or not 0 < start < end
                or [p['iteration'] for p in curve] != [i for i in grid if i <= start]):
            raise ContractError('共同检查点前缀身份或轮次不同')
        for point in curve:
            if stopper.update(point['iteration'], tracked(point['metrics'])):
                raise ContractError('共同检查点前缀已经触发D8停止')
    states = []
    started, cpu = time.perf_counter(), time.process_time()
    limit = int(contract.config['resource']['memory_limit_gib'] * 1024**3)
    for fold in folds:
        validation = [block_for(day) for day in fold.validation_dates]
        paths = [path_factory(contract, c, [block_for(d) for d in fold.train_dates], validation, threads=threads,
            **({'dataset_cache':dataset_cache} if dataset_cache is not None else {}),
            **({'seed': seed} if seed is not None else {})) for c in candidates]
        states.append((fold, validation, paths))
        check_memory(limit)
    reason = 'round_ceiling' if through is None else 'halving_checkpoint'
    predictions = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if start:
            replay = [pool.submit(p.advance_rounds, start) for _, _, paths in states for p in paths]
            for future in replay:
                future.result()
        for iteration in (i for i in grid if start < i <= end):
            check_memory(limit)

            def fold_rows(fold, validation, scores):
                if fixed_rounds is not None:
                    predictions[fold.fold_id] = scores
                if not validation and fixed_rounds is not None:
                    return []
                rows, _ = evaluate_checkpoint(lead, scores[0], validation,
                    paired_scores=scores[1] if pair else None, subsets=subsets)
                return [dict(**r, fold_id=fold.fold_id, iteration=iteration) for r in rows]

            if fold_parallel:
                def evaluate_fold(state):
                    fold, validation, paths = state
                    return fold_rows(fold, validation, [p.advance(iteration) for p in paths])
                batches = pool.map(evaluate_fold, states)
            else:
                jobs = [[pool.submit(p.advance, iteration) for p in paths] for _, _, paths in states]
                batches = (fold_rows(fold, validation, [f.result() for f in futures])
                           for (fold, validation, _), futures in zip(states, jobs, strict=True))
            current = [r for rows in batches for r in rows]
            summary = checkpoint_summary(current)
            records.extend(current)
            curve.append(dict(iteration=iteration, metrics=summary))
            if stopper is not None and stopper.update(iteration, tracked(summary)):
                reason = 'complete_oof_patience'
                break
    status = 'development_checkpoint' if reason == 'halving_checkpoint' else 'development_complete'
    result = dict(schema='szse344-cohort-v1', status=status, manifest_hash=manifest_hash,
        unit_id=unit['unit_id'], records=records, checkpoint_curve=curve, stopped_iteration=iteration,
        stop_reason=reason, wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
    result['effective_cores'] = result['cpu_seconds'] / result['wall_seconds']
    if fixed_rounds is not None:
        result.update(stop_reason='fixed_rounds', predictions=predictions)
    elif stopping_rule == 'D8':
        result['stopping_rule'] = stopping_rule
        result['protection_a'] = stopper.audit(iteration, lead['max_boost_round'],
            primary_lane=primary_lane(lead, pair=pair))
    return result, states


def run_development(contract, manifest, folds, block_for, output, *, authorization, path_factory=NativePath, threads=1, workers=16, subsets=None,
                    dataset_cache=None,input_cache_days=None):
    """全部单元完成后返回；不会调用选优、最终重训或 test。"""
    execution_resources(threads,workers)
    require_authorization(authorization, phase='development', contract_hash=contract.contract_hash(), input_hash=manifest['input_hash'])
    validate_stage_manifest(contract, manifest)
    if dataset_cache is not None and dataset_cache.input_hash!=manifest['input_hash']:
        raise ContractError('分箱缓存与Development输入身份不同')
    if manifest['contract_hash'] != contract.contract_hash() or not folds:
        raise ContractError('清单合同或折集合无效')
    calendar = sorted({d for f in folds for d in (*f.train_dates, *f.validation_dates)})
    if tuple(folds) != tuple(contract.folds(calendar)):
        raise ContractError('折集合偏离完整月扩展合同')
    expected_folds = {f.fold_id: len(f.validation_dates) for f in folds}
    if len(expected_folds) != 15 or len(set(expected_folds)) != 15:
        raise ContractError('正式 Development 必须完整覆盖15折')
    output = Path(output)
    immutable_json(output / 'manifest.json', manifest)
    execution = execution_identity(contract, path_factory, threads=threads,workers=workers,
        input_cache_days=input_cache_days,dataset_cache=dataset_cache)
    immutable_json(output / 'execution.json', execution)
    results = {}
    for unit in training_units(manifest):
        target = output / unit['unit_id']
        marker = target / 'COMMIT.json'
        if marker.exists():
            receipt = json.loads(marker.read_text(encoding='utf-8'))
            if receipt.get('manifest_hash') != logical_hash(manifest):
                raise ContractError('完成标记来自不同清单')
            if receipt.get('execution_identity') != execution:
                raise ContractError('完成标记来自不同实现或依赖版本')
            expected_files = {'models.json','metrics.json'} | {
                f'{f.fold_id}-{i}.txt' for f in folds for i in range(len(unit['candidates']))}
            if {a['name'] for a in receipt['artifacts']} != expected_files:
                raise ContractError('完成标记未覆盖全部模型和累计量')
            for artifact in receipt['artifacts']:
                if Path(artifact['name']).name != artifact['name']:
                    raise ContractError('工件路径越界')
                if sha256(target / artifact['name']) != artifact['sha256']:
                    raise ContractError('Development 工件损坏')
            result = json.loads((target / 'metrics.json').read_text(encoding='utf-8'))
            if result['manifest_hash'] != logical_hash(manifest):
                raise ContractError('Development 恢复身份不同')
        else:
            if target.exists() and any(target.iterdir()):
                raise ContractError('存在未签收单元，先核对并另行保存，禁止覆盖')
            target.mkdir(parents=True, exist_ok=True)
            result, states = run_cohort(contract, unit, folds, block_for, manifest_hash=logical_hash(manifest),
                path_factory=path_factory, threads=threads, workers=workers, subsets=subsets,dataset_cache=dataset_cache)
            model_metadata = []
            for fold, _, paths in states:
                for index, path in enumerate(paths):
                    name = f'{fold.fold_id}-{index}.txt'
                    model_metadata.append(dict(name=name, **path.save(target / name)))
                    if hasattr(path, 'close'):
                        path.close()
            immutable_json(target / 'models.json', dict(models=model_metadata))
            immutable_json(target / 'metrics.json', result)
            artifacts = [dict(name=p.name, sha256=sha256(p)) for p in sorted(target.iterdir()) if p.is_file()]
            immutable_json(marker, dict(manifest_hash=logical_hash(manifest), execution_identity=execution, artifacts=artifacts))
            del states, paths, path
        results[unit['unit_id']] = result
    summary = summarize_development(manifest, results, expected_folds=expected_folds)
    immutable_json(output / 'development.json', summary)
    return summary


def final_refit(contract, manifest, selection, block_for, calendar, output, *, authorization, threshold, development=None, path_factory=NativePath):
    require_authorization(authorization, phase='final-refit', contract_hash=contract.contract_hash(), input_hash=manifest['input_hash'], threshold=threshold)
    validate_stage_manifest(contract, manifest)
    if (selection.get('status') != 'selected' or selection.get('sharpe_threshold') != threshold
            or selection.get('input_hash') != manifest['input_hash'] or selection.get('contract_hash') != contract.contract_hash()
            or authorization.get('selection_hash') != logical_hash(selection)
            or selection.get('manifest_hash') != logical_hash(manifest) or selection.get('horizon') != manifest['horizon']):
        raise ContractError('最终重训缺少同输入、同门槛的独立选优结果')
    if development is None or select_results(development, threshold) != selection:
        raise ContractError('最终重训必须回读对应的Development累计量和选优结果')
    candidates = {r['candidate_id']: r for r in manifest['candidates']}
    units = {u['unit_id']: u for u in training_units(manifest)}
    days = [d for d in calendar if '2024-01-02' <= str(d) <= '2025-09-30']
    if len(days) != 425:
        raise ContractError('最终重训必须完整覆盖Development历史')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    frozen = []
    saved_models = {}
    for row in selection['selected']:
        if row.get('horizon') != manifest['horizon'] or row.get('stage') != manifest['stage']:
            raise ContractError('选优结果周期或阶段不同')
        unit = units[row['unit_id']]
        paths = []
        for index, candidate in enumerate(unit['candidates']):
            if len(unit['candidates']) == 2 and row['strategy'] in {'L','S'}:
                side = 'long' if row['strategy'] == 'L' else 'short'
                if candidate['side'] != side:
                    continue
            if candidate['candidate_id'] not in candidates:
                raise ContractError('选优身份不在清单')
            key = logical_hash(dict(unit=row['unit_id'], iteration=row['iteration']))[:24]
            name = f'{key}-{index}.txt'
            if name in saved_models:
                paths.append(saved_models[name])
                continue
            if (output / name).exists():
                raise ContractError('冻结模型不可覆盖')
            path = path_factory(contract, candidate, [block_for(d) for d in days], [], threads=16)
            path.advance(row['iteration'])
            detail = path.save(output / name)
            if hasattr(path, 'close'):
                path.close()
            saved_models[name] = dict(name=name, candidate_id=candidate['candidate_id'], sha256=sha256(output / name), **detail)
            paths.append(saved_models[name])
        frozen.append(dict(selection=row, models=paths))
    result = dict(status='frozen', contract_hash=contract.contract_hash(), input_hash=manifest['input_hash'],
        horizon=manifest['horizon'], selection_hash=logical_hash(selection), sharpe_threshold=threshold,
        execution_identity=execution_identity(contract, path_factory), models=frozen)
    immutable_json(output / 'FROZEN.json', result)
    return result
