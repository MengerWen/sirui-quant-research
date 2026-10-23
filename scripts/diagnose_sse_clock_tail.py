"""复用正式公开回环，检查跨日 f26 单股时钟尾部。"""
from __future__ import annotations

from dataclasses import replace
import json
import math
import os
from unittest.mock import patch

import verify_sse_crossday_polish as cross

a, common, np, pd = cross.a, cross.common, cross.np, cross.pd
DAY, CODE = '2024-10-08', '300187'
COLUMN = 'f26_aggburst_c__side_sell__den_all_orders__win_0930_0935'


def main():
    if os.environ.get('USER') != 'wenjie':
        raise RuntimeError('wenjie only')
    a.DAY = DAY
    identity = common.prepare_cached_day(DAY, cross.RAW / DAY)
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=a.source.REPLAY)
    codes = sorted(code for code in common.INDICES['order'] if code.startswith(('00', '30')))
    bases = (600000, 601000, 603000, 605000)
    a.FAKE = {code: str(bases[i // 1000] + i % 1000) for i, code in enumerate(codes)}
    parts = [[], [], []]

    def consume(row):
        for target, frame in zip(parts, row['frames']):
            target.append(frame)

    _, publication_timing = a.pool_run(a.publication, codes, budget=600, consume=consume)
    frames = dict(zip(('order', 'trade', 'cancel'), [pd.concat(x, ignore_index=True) for x in parts]))
    a.Q, clock_timing = a.channel_indices(frames)
    del frames, parts
    s, _, q, _, _, _, baseline, *_ = a.loop_inputs(CODE)
    import algobench.formal_scorers as scorers
    original_build = scorers.build_aggressive_clusters
    original_output = scorers._aggressive_cluster_output
    details = {}
    expected_path = cross.ROOT / ('crossday-' + DAY) / 'vectors.npz'
    with np.load(expected_path, allow_pickle=False) as archive:
        i = archive['codes'].tolist().index(CODE)
        j = archive['columns'].tolist().index(COLUMN)
        expected = {label: float(archive['px_' + label][i, j]) for label in ('S', 'Q')}
    for label, value in (('S', s), ('Q', q)):
        captured = {}
        parameters_by_artifact = {}

        def build(*args, **kwargs):
            result = original_build(*args, **kwargs)
            parameters_by_artifact[id(result)] = {key: kwargs[key] for key in (
                'theta_wall_seconds', 'theta_events', 'theta_qty', 'p', 'c_depth_consumption')}
            return result

        def output(artifacts, name, artifact, scores):
            result = original_output(artifacts, name, artifact, scores)
            if name == 'aggressive_burst':
                captured['parameters'] = parameters_by_artifact[id(artifact)]
                nodes = artifact.nodes.loc[artifact.nodes.side.eq('S')].sort_values('aggressive_first_seq')
                clusters = artifact.clusters.loc[artifact.clusters.side.eq('S')].copy()
                clusters['score'] = clusters.cluster_id.map(scores)
                first = nodes.drop_duplicates('cluster_id').set_index('cluster_id')
                clusters['first_order_id'] = clusters.cluster_id.map(first.order_id)
                clusters['first_opponent_depth'] = clusters.cluster_id.map(first.opponent_depth_topn_pre)
                captured['nodes'] = nodes
                captured['clusters'] = clusters
                captured['positive_orders'] = int((result.scores.reindex(nodes.order_id).fillna(0) > 0).sum())
                captured['unavailable_orders'] = int(result.scores.reindex(nodes.order_id).isna().sum())
            return result

        with patch.object(scorers, 'build_aggressive_clusters', build), patch.object(
            scorers, '_aggressive_cluster_output', output
        ):
            values, _, timing = common.evaluate(value.events, baseline, None, factor_input=value)
        actual = float(values[COLUMN])
        if not cross.m.c.exact([actual], [expected[label]])[0]:
            raise ValueError('clock tail differs from accepted vector: ' + label)
        params = captured['parameters']
        horizon = (-math.log(0.01)) ** (1 / params['p'])
        nodes = captured.pop('nodes')
        edges = []
        records = list(nodes.itertuples(index=False))
        for old, new in zip(records, records[1:]):
            events = max(int(new.aggressive_first_seq) - int(old.aggressive_first_seq) - 1, 0)
            wall = max((new.aggressive_first_ts - old.aggressive_first_ts).total_seconds(), 0)
            edges.append(dict(old_order_id=int(old.order_id), new_order_id=int(new.order_id),
                message_gap=events, wall_seconds=wall,
                connected=old.cluster_id == new.cluster_id,
                event_horizon=params['theta_events'] * horizon,
                wall_horizon=params['theta_wall_seconds'] * horizon))
        clusters = captured.pop('clusters')
        details[label] = dict(value=actual, expected=expected[label], reference_bitwise_equal=True,
            **captured, nodes=len(nodes), clusters=clusters.to_dict('records'), edges=edges, timing=timing)
    old = {(r['old_order_id'], r['new_order_id']): r for r in details['S']['edges']}
    changed = [dict(S=old[key], Q=row) for row in details['Q']['edges']
        if (key := (row['old_order_id'], row['new_order_id'])) in old
        and row['connected'] != old[key]['connected']]
    result = dict(date=DAY, code=CODE, column=COLUMN, revision=a.revision(),
        source_vector_path=str(expected_path), source_vector_sha256=a.sha(expected_path),
        identity=identity, publication_timing=publication_timing, clock_timing=clock_timing,
        changed_connections=changed, details=details)
    # 服务器保留完整的有界股票诊断；交付只取结构统计和发生连接变化的边。
    path = cross.ROOT / 'clock-tail-300187.json'
    a.write(path, result)
    print(json.dumps(dict(path=str(path), values={k:v['value'] for k,v in details.items()},
        changed_connections=len(changed))), flush=True)


if __name__ == '__main__':
    main()
