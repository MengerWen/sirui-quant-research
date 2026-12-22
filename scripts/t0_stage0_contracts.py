"""Pure checks used by both stages. Data outside Development never enters a query."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math
import re

FIRST, LAST, DAYS = '2024-01-02', '2025-09-30', 425
PROBES = ('2024-06-03', '2024-08-15', '2024-10-08')
BUDGET = {'snapshot': 1800, 'sse': 3600}
SIZE = 800_000_000
PREFIX = 'outputs/sirui/trials/t0fp-stage0-v3-20261222/'
MAX_STOCK_ROWS_LIMIT = 32_000_000
COMPATIBLE_BASE_REVISION = '0664ee8dda2891c8ded40c5281cc93457e9a8a48'
COMPATIBLE_BASE_IDENTITY = '594f7f9b67c37ef997e35c0edeab9a6abd46663de1a67d9319062129c5750555'
SCIENCE_EXECUTION_KEYS = (
    'protocol', 'reference_sha256', 'supplement_sha256',
    'threads', 'day_lanes', 'query_workers', 'sql_slots',
)
BIT_IDENTITY_PROOF_SCHEMA = 't0-stage0-3day-bit-identity-proof-v1'
Q = [50_000, 100_000, 200_000, 500_000, 1_000_000]
TIMES = [560, 565, *range(570, 601), *range(605, 691, 5), *range(780, 881, 5),
         *range(881, 898), 900]
CUTOFFS = [f'{t//60:02d}:{t%60:02d}' for t in TIMES]
GROUP = re.compile(r'(XSHG\.(main|star)|XSHE\.(main|chinext))\.(csi300|csi500|csi1000|csi2000|other)')
CLOCK = ('rows', 'null', 'other_day', 'before', 'equal', 'causal', 'in_window', 'pairs',
         'same_s', 'same_10ms', 'same_stamp', *(f'latency.{i}' for i in range(23)))


def require(test, msg):
    if not test:
        raise ValueError(msg)


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True, allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def day_check(day):
    require(date.fromisoformat(day).isoformat() == day and FIRST <= day <= LAST, 'outside development')
    return day


def calendar_check(days):
    require(len(days) == DAYS and days == sorted(set(days)) and days[0] == FIRST and days[-1] == LAST
            and set(PROBES) <= set(days), 'calendar coverage')
    for day in days:
        require(date.fromisoformat(day_check(day)).weekday() < 5, 'unexpected calendar day')
    return days


def membership(sets):
    require(set(sets) == {'csi300', 'csi500', 'csi1000', 'csi2000'}, 'missing index series')
    mapping = {}
    for name, codes in sets.items():
        expected = int(name[3:])
        ok_len = (1950 <= len(codes) <= 2000) if name == 'csi2000' else (len(codes) == expected)
        require(ok_len and len(set(codes)) == len(codes), 'index count or duplicates')
        for code in codes:
            require(re.fullmatch(r'[0-9]{6}', code) and code not in mapping, 'invalid or overlapping membership')
            mapping[code] = name
    return mapping


def szse_check(day, actual, reference):
    require(day_check(day) in PROBES and actual['date'] == day, 'pair date')
    require(reference['date'] == day and actual['science_sha256'] == reference['science_sha256']
            and re.fullmatch('[a-f0-9]{64}', actual['science_sha256']), 'SZSE stock vectors differ')
    for value in (actual, reference):
        matrix = value['curve']
        require(len(matrix) == 88 and all(len(row) == 4 and all(type(n) is int and n >= 0 for n in row)
                                         for row in matrix), 'invalid SZSE counts')
        require(all(all(x <= y for x, y in zip(prev, row)) for prev, row in zip(matrix, matrix[1:])),
                'SZSE not cumulative')
    require(actual['curve'] == reference['curve'], 'SZSE integer count mismatch')
    return {k: actual[k] for k in ('date', 'science_sha256', 'curve')}


def guard_check(record, revision):
    events = record['scope']['events_delta']
    require(all(events[k]==0 for k in ('high','max','oom','oom_kill'))
            and not record.get('guard_error') and not record.get('termination_reason'), 'guard violation')
    require(record['mode'] == 'systemd' and record['lock_name'] == 'heavy_task'
            and record['git_revision'] == revision and record['exit_code'] == 0
            and not record['killed_by_guard'] and record['scope_empty_after_cleanup'] is not False
            and record['memory_swap_max'] == '0' and record['cpu_quota'] == '1600%'
            and record['memory_max'] == '100G' and record['peak_source'] == 'memory.peak'
            and 0 < record['scope_memory_peak_bytes'] < (20 << 30), 'guard or memory not accepted')
    window = record['trading_window']
    require(window['policy'] == 'freeze' and not window['test_override']
            and not window.get('test_skipped_timers'), 'trading protection')
    seconds = window['active_wall_seconds']
    cpu = record['resource_usage']['cpu_usage_seconds']
    require(0 < seconds <= record['resource_usage']['wall_seconds'] and cpu > 0
            and math.isfinite(seconds + cpu), 'missing resource evidence')
    return dict(scope_memory_peak_bytes=record['scope_memory_peak_bytes'], swap_max_bytes=0,
                wall_s=record['resource_usage']['wall_seconds'], active_s=seconds,
                frozen_s=window['frozen_seconds'], cpu_s=cpu, effective_cores=cpu/seconds,
                guard_sha256=sha(encode(record)))


def project(rows, overhead=0, batch_walls=None, day_lanes=1):
    require(math.isfinite(overhead) and overhead>=0,'invalid setup')
    require(type(day_lanes) is int and 1 <= day_lanes <= 3, 'invalid day_lanes')
    require(len(rows) == 3 and [r['day'] for r in rows] == list(PROBES), 'all pilot dates required')
    totals = {}
    for family, ceiling in BUDGET.items():
        phase = [r[family] for r in rows]
        verified_text = 0
        for item in phase:
            require(re.fullmatch('[a-f0-9]{64}', item['binary_sha256']), 'bad binary digest')
            if item.get('text_sha256') is not None:
                require(item['binary_sha256'] == item['text_sha256'], 'transport mismatch')
                verified_text += 1
            require(item['wall_s'] > 0 and math.isfinite(item['wall_s']) and
                    item['bytes'] > 0 and item['rows'] > 0, 'missing trial measurements')
        require(verified_text >= 1, 'transport parity not verified')
        contended_sum = sum(x['wall_s'] for x in phase)
        contended_max = max(x['wall_s'] for x in phase)
        aux_3d = 0.0
        if batch_walls is not None:
            bw = batch_walls[family]
            require(bw > 0 and math.isfinite(bw), 'invalid batch wall')
            aux_3d = float(batch_walls.get(family + '_aux_s', 0.0))
            require(aux_3d >= 0 and math.isfinite(aux_3d), 'invalid aux wall')
        steady_3d = contended_sum / day_lanes + aux_3d
        tail_drain = (1.0 - 1.0 / day_lanes) * contended_max
        elapsed = steady_3d * DAYS / 3 + tail_drain + overhead
        totals[family] = dict(projected_s=elapsed, ceiling_s=ceiling, passed=elapsed <= ceiling)
    projected_bytes = max(max(sum(r[f]['bytes'] for f in BUDGET),r['packed_bytes'])
                          for r in rows) * DAYS + 2_000_000
    return dict(families=totals, projected_bytes=projected_bytes,
                passed=all(r['passed'] for r in totals.values()) and projected_bytes < SIZE)


def ratio(n, d):
    return n / d if d else None


def science_execution(execution):
    require(isinstance(execution, dict) and set(SCIENCE_EXECUTION_KEYS) <= set(execution),
            'incomplete execution configuration')
    return {k: execution[k] for k in SCIENCE_EXECUTION_KEYS}


def science_identity(execution, calendar):
    return sha(encode(dict(science_execution=science_execution(execution),
                           calendar=calendar_check(list(calendar)))))


def validate_bit_identity_proof(proof, *, base_execution=None, candidate_execution=None,
                                candidate_identity=None, calendar=None):
    validate_export(proof)
    require(isinstance(proof, dict) and proof.get('schema') == BIT_IDENTITY_PROOF_SCHEMA,
            'bad bit-identity proof schema')
    require(proof.get('base_revision') == COMPATIBLE_BASE_REVISION
            and proof.get('base_identity') == COMPATIBLE_BASE_IDENTITY,
            'unexpected compatible base identity')
    require(re.fullmatch('[a-f0-9]{40}', str(proof.get('candidate_revision', '')))
            and re.fullmatch('[a-f0-9]{64}', str(proof.get('candidate_identity', ''))),
            'bad candidate identity')
    require(type(proof.get('max_stock_rows_limit')) is int
            and proof['max_stock_rows_limit'] >= MAX_STOCK_ROWS_LIMIT,
            'insufficient stock row admission limit')
    require(proof.get('s3_prefix') == PREFIX and proof.get('s3_writes_performed') == 0
            and proof.get('all_days_bit_identical') is True,
            'proof S3 immutability or global parity violated')
    base_exec = proof.get('base_execution')
    cand_exec = proof.get('candidate_execution')
    require(isinstance(base_exec, dict) and isinstance(cand_exec, dict)
            and base_exec.get('revision') == COMPATIBLE_BASE_REVISION
            and cand_exec.get('revision') == proof['candidate_revision']
            and science_execution(base_exec) == science_execution(cand_exec),
            'science execution parameters diverged')
    if base_execution is not None:
        require(base_exec == base_execution, 'base execution differs from pilot')
    if candidate_execution is not None:
        require(cand_exec == candidate_execution, 'candidate execution differs from active binary')
    if candidate_identity is not None:
        require(proof['candidate_identity'] == candidate_identity, 'candidate identity differs')
    if calendar is not None:
        require(proof.get('science_identity') == science_identity(cand_exec, calendar),
                'science identity differs from calendar')
    else:
        require(re.fullmatch('[a-f0-9]{64}', str(proof.get('science_identity', ''))),
                'missing science identity digest')
    days_map = proof.get('days')
    require(isinstance(days_map, dict) and list(days_map) == list(PROBES),
            '3-day bit-identity proof dates differ')
    for day in PROBES:
        entry = days_map[day]
        require(isinstance(entry, dict) and entry.get('date') == day
                and entry.get('bit_identical') is True
                and entry.get('book_cost_monotone') is True,
                'day parity or book monotonicity not established')
        require(re.fullmatch('[a-f0-9]{64}', str(entry.get('signed_zst_sha256', '')))
                and entry.get('recomputed_zst_sha256') == entry['signed_zst_sha256'],
                'compressed zst payload sha256 differs')
        require(type(entry.get('signed_zst_bytes')) is int and entry['signed_zst_bytes'] > 0
                and entry.get('recomputed_zst_bytes') == entry['signed_zst_bytes'],
                'compressed zst byte length differs')
        require(re.fullmatch('[a-f0-9]{64}', str(entry.get('signed_body_sha256', '')))
                and entry.get('recomputed_body_sha256') == entry['signed_body_sha256'],
                'uncompressed payload sha256 differs')
        for fam in BUDGET:
            f = entry.get(fam)
            require(isinstance(f, dict)
                    and re.fullmatch('[a-f0-9]{64}', str(f.get('signed_binary_sha256', '')))
                    and f.get('recomputed_binary_sha256') == f['signed_binary_sha256']
                    and f.get('pilot_binary_sha256') == f['signed_binary_sha256'],
                    f'{fam} binary_sha256 differs')
            require(re.fullmatch('[a-f0-9]{64}', str(f.get('signed_input_sha256', '')))
                    and f.get('recomputed_input_sha256') == f['signed_input_sha256'],
                    f'{fam} L1 input sha256 differs')
    return (COMPATIBLE_BASE_IDENTITY,)


def validate_export(obj):
    """Reject security identifiers while keeping numeric observations and SHA digests."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            require(key.lower() not in {'code','codes','order_book_id','ticker','symbol','order_id','stock_id'},
                    'security field in export')
            validate_export(key)
            validate_export(value)
    elif isinstance(obj, (list,tuple)):
        for value in obj:
            validate_export(value)
    elif isinstance(obj, str):
        if re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}',obj):
            return
        require(not re.search(r'(?<![0-9A-Za-z])(?:[036][0-9]{5})(?![0-9A-Za-z])',obj)
                and not re.search(r'\d{6}\.(?:XSHE|XSHG|SH|SZ)\b',obj), 'stock-like string in export')
    else:
        require(obj is None or isinstance(obj,(bool,int)) or isinstance(obj,float) and math.isfinite(obj),
                'non-scalar export')


def columns(family):
    names = [f'{prefix}.{field}' for prefix in (['clock'] if family=='snapshot' else ['order','trade','cancel'])
             for field in CLOCK]
    if family=='snapshot':
        names += ['clock.pulse_rows','clock.occupied_s','clock.occupied_10ms']
        names += ['book.'+k for k in ('sampled','valid','crossed','ambiguous','half_spread','conflicts',
                                       'unofficial','turnover_delta','turnover_comparisons','volume_reset')]
        sides = ['known','empty','unknown','locked',
                 *(f'{k}.{j}' for k in ('count','cost','matched_cost','insufficient') for j in range(5)),
                 'cancel_delta','cancel_compared','cancel_reset','cancel_missing']
    else:
        require(family=='sse','unknown collector')
        names += ['events.'+k for k in ('duplicate','neutral_trades','neutral_money','reverse_time','isolated_gap',
                                        *(f'gaps.{i}' for i in range(5)))]
        sides = ['submissions','observed_money','residual_money','active_money','active_trades','cancels',
                 'cancel_money','pairs_1s','pairs_1500ms','with_prior_1s','with_prior_1500ms',
                 *(f'ages.{i}' for i in range(6)),
                 *(f'{k}.{j}' for k in ('opened','ended','live') for j in range(4))]
    return names + [side+'.'+k for side in ('buy','sell') for k in sides]


def validate_science(science, family, day, expected):
    names = columns(family)
    require(set(science)=={'date','cutoffs','columns','q_yuan','stock_vector_sha256','groups','latency_upper_ns'}
            and science['date'] == day_check(day) and science['cutoffs'] == CUTOFFS
            and science['columns'] == names and science['q_yuan'] == Q and
            re.fullmatch('[a-f0-9]{64}', science['stock_vector_sha256']), 'bad science header')
    require(science['latency_upper_ns']==[0,1000,10000,100000,
            *(i*1_000_000 for i in (1,2,5,10,20,50,100,200,500)),
            *(i*1_000_000_000 for i in (1,2,5,10,30,60,300,900,3600,86400))], 'clock boundaries')
    require(set(science['groups']) == set(expected) and expected, 'missing or extra stratum')
    for key, group in science['groups'].items():
        require(set(group)=={'stocks','st','observed','st_observed','l1_trades','sums'}
                and all(type(n) is int and n >= 0 for k,n in group.items() if k!='sums'), 'group fields')
        require(GROUP.fullmatch(key) and (family=='snapshot' or key.startswith('XSHG.')), 'unknown group')
        require((group['stocks'], group['st'], group['l1_trades']) == expected[key]
                and 0 <= group['st_observed'] <= min(group['st'], group['observed'])
                and group['observed'] <= group['stocks'], 'L1 population differs')
        values = group['sums']
        require(len(values)==len(names)*90 and all(type(n) is int and n>=0 for n in values),
                'bad sufficient statistic')
        for offset in range(0,len(values),len(names)):
            row = dict(zip(names, values[offset:offset+len(names)]))
            for prefix in ('clock',) if family=='snapshot' else ('order','trade','cancel'):
                n = row[prefix+'.causal']
                require(sum(row[f'{prefix}.latency.{i}'] for i in range(23)) == n
                        and row[prefix+'.equal'] == row[prefix+'.latency.0']
                        and n+row[prefix+'.null']+row[prefix+'.other_day'] <= row[prefix+'.rows'],
                        'clock denominator')
            for side in ('buy','sell'):
                if family=='snapshot':
                    require(row['clock.occupied_s'] <= row['clock.occupied_10ms'] <= row['clock.pulse_rows'],
                            'arrival buckets')
                    costs = [row[f'{side}.matched_cost.{i}'] for i in range(5)]
                    short = [row[f'{side}.insufficient.{i}'] for i in range(5)]
                    counts = [row[f'{side}.count.{i}'] for i in range(5)]
                    require(costs==sorted(costs) and short==sorted(short) and counts==sorted(counts, reverse=True)
                            and short[-1] <= row[side+'.known'] and counts[0] <= row['book.valid']
                            and row[side+'.locked'] <= row[side+'.empty'] <= row[side+'.known'], 'book invariant')
                else:
                    require(sum(row[f'{side}.ages.{i}'] for i in range(6)) == row[side+'.cancels']
                            and sum(row[f'{side}.opened.{i}'] for i in range(4)) == row[side+'.submissions']
                            and row[side+'.pairs_1s'] <= row[side+'.pairs_1500ms'], 'event invariant')


def derive(family, row):
    """Ratios always use pooled sufficient statistics, never an average of averages."""
    rates = {}
    for name in ('clock',) if family=='snapshot' else ('order','trade','cancel'):
        for field in ('causal','in_window','equal','before','other_day','null','same_s','same_10ms','same_stamp'):
            den = 'pairs' if field.startswith('same_') else 'rows'
            rates[f'{name}.{field}_rate'] = ratio(row[f'{name}.{field}'],row[f'{name}.{den}'])
    if family == 'snapshot':
        for suffix in ('s','10ms'):
            rates['clock.rows_per_occupied_'+suffix] = ratio(row['clock.pulse_rows'],row['clock.occupied_'+suffix])
        rates['book.half_spread_bp'] = ratio(row['book.half_spread'],row['book.valid']*1_000_000)
        for side in ('buy','sell'):
            for i,q in enumerate(Q):
                rates[f'{side}.impact_bp.{q}'] = ratio(row[f'{side}.cost.{i}'],row[f'{side}.count.{i}']*1_000_000)
                rates[f'{side}.matched_bp.{q}'] = ratio(row[f'{side}.matched_cost.{i}'],row[f'{side}.count.4']*1_000_000)
                rates[f'{side}.insufficient_rate.{q}'] = ratio(row[f'{side}.insufficient.{i}'],row[side+'.known'])
            rates[side+'.locked_rate'] = ratio(row[side+'.locked'],row[side+'.known'])
    else:
        rates['events.silent_gt_1s'] = ratio(row['events.gaps.4'],sum(row[f'events.gaps.{i}'] for i in range(5)))
        for side in ('buy','sell'):
            for tau in ('1s','1500ms'):
                rates[f'{side}.pair_density.{tau}'] = ratio(row[f'{side}.pairs_{tau}'],row[side+'.submissions'])
                rates[f'{side}.repost_share.{tau}'] = ratio(row[f'{side}.with_prior_{tau}'],row[side+'.submissions'])
    return rates


def aggregate(accumulator, science):
    for name, group in science['groups'].items():
        target = accumulator.setdefault(name, {k: [0]*len(v) if k=='sums' else 0 for k,v in group.items()})
        for key, value in group.items():
            if key == 'sums':
                target[key] = [x+y for x,y in zip(target[key],value,strict=True)]
            else:
                target[key] += value


def daily_summary(family, science):
    names = columns(family)
    clocks = ('clock',) if family=='snapshot' else ('order','trade','cancel')
    selected = [i for i,k in enumerate(names) if k.split('.')[0] in clocks]
    result = {}
    for key, group in science['groups'].items():
        result[key] = dict(stocks=group['stocks'], st=group['st'], observed=group['observed'],
                           st_observed=group['st_observed'], l1_trades=group['l1_trades'],
                           clock=[sum(group['sums'][i::len(names)]) for i in selected])
    return dict(columns=[names[i] for i in selected], groups=result)


def st_coverage(daily):
    result = {}
    for day, payload in daily.items():
        for group, item in payload['snapshot']['groups'].items():
            key = day_check(day)[:4]+'.'+group.split('.')[0]
            values = result.setdefault(key,dict(stocks=0,st=0,observed=0,st_observed=0))
            for field in values:
                values[field] += item[field]
    require(set(result)=={f'{y}.{m}' for y in (2024,2025) for m in ('XSHG','XSHE')},'ST year coverage')
    for values in result.values():
        require(0 < values['st'] < values['stocks'],'degenerate ST status')
        values['positive_rate'] = ratio(values['st'],values['stocks'])
    return result


def atlas(family, groups, latency):
    names = columns(family)
    axes = ('clock','book') if family=='snapshot' else ('events','survival')
    result = {axis: dict(cutoffs=CUTOFFS, groups={}, scale=1_000_000, latency_upper_ns=latency,
                         q_yuan=Q, date_count=DAYS, first=FIRST, last=LAST) for axis in axes}
    for key,group in groups.items():
        entries = {axis: {k:v for k,v in group.items() if k!='sums'} for axis in axes}
        cumulative = {}
        for offset in range(0,len(group['sums']),len(names)):
            row = dict(zip(names,group['sums'][offset:offset+len(names)],strict=True))
            row.update(derive(family,row))
            if family=='sse':
                for side in ('buy','sell'):
                    for i in range(4):
                        field = f'{side}.opened.{i}'
                        cumulative[field] = cumulative.get(field,0) + row[field]
                        row[f'{side}.survival.{i}'] = ratio(row[f'{side}.live.{i}'], cumulative[field])
            for axis in axes:
                if family=='snapshot':
                    selected = {k:v for k,v in row.items() if (axis=='clock') == k.startswith('clock.')}
                else:
                    selected = {k:v for k,v in row.items() if (axis=='survival') ==
                                (k.split('.')[1] in ('opened','ended','live','survival'))}
                entry = entries[axis]
                entry.setdefault('columns',list(selected))
                entry.setdefault('values',[]).append(list(selected.values()))
        for axis in axes:
            result[axis]['groups'][key] = entries[axis]
    return result
