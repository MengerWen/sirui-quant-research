"""把单股容差证据导出为逐例审阅表，保留来源身份和原始决定量。"""
import argparse
import ast
import csv
import gzip
import hashlib
import json
from pathlib import Path


def write_csv(path, rows):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, columns or ['case'])
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False, separators=(',', ':'))
                if isinstance(value, (dict, list, tuple)) else value for key, value in row.items()})


def number(value):
    if isinstance(value, dict) and value.get('kind') == 'float':
        return float.fromhex(value['value'])
    return value


def export(source, output, *, bounded=False, bbo_review=None, round2_mode=None):
    packed = source.read_bytes()
    data = gzip.decompress(packed) if source.suffix == '.gz' else packed
    result = json.loads(data)
    boundaries = ((result.get('bounded_python') or {}).get('boundaries') if bounded else result.get('boundaries')) or {}
    if bounded and 'cancel_prefix' in (result.get('diagnostic') or {}):
        boundaries = result.get('boundaries') or {}
    if round2_mode is not None:
        if bounded or bbo_review is not None:
            raise ValueError('round two mode requires its own complete comparison evidence')
        boundaries = result['result']['diagnostic']['comparisons'][round2_mode]['boundaries'] or {}
    supplement = None
    if bbo_review is not None:
        if bounded:
            raise ValueError('a saved full-stock supplement cannot replace bounded comparison evidence')
        proof_bytes = bbo_review.read_bytes()
        if bbo_review.suffix == '.gz': proof_bytes = gzip.decompress(proof_bytes)
        proof = json.loads(proof_bytes)
        if (not proof.get('diagnostic_complete') or not proof.get('input_identity_matched')
                or proof.get('reference_sha256') != hashlib.sha256(data).hexdigest()
                or any(proof.get(key) != result.get(key) for key in ('date','code','runtime_sha256','input_identity'))
                or proof['build_identity']['source_sha256'] != result['build_identity']['source_sha256']):
            raise ValueError('BBO supplement does not verify the completed source run and input')
        boundaries = dict(boundaries,bbo=proof['diagnostic'])
        supplement = dict(source=str(bbo_review),source_sha256=hashlib.sha256(proof_bytes).hexdigest(),
            revision=proof['revision'],input_identity_matched=True)
    output.mkdir(parents=True, exist_ok=False)
    definitions, response, bbo, formal = {}, [], [], []
    identity = dict(date=result['date'], code=result['code'])
    for row in boundaries.get('response', {}).get('boundary_flips', []):
        row = dict(row)
        definition = row.pop('output_identity')
        digest = hashlib.sha256(definition.encode()).hexdigest()
        definitions[digest] = definition
        response.append(dict(identity, output=ast.literal_eval(definition)[0],
            output_identity_sha256=digest, **row))
    source_fields = ('action_ts', 'action_seq', 'cancel_order_id',
        'replacement_submit_ts', 'replacement_submit_seq')
    for group in boundaries.get('bbo', {}).get('boundary_flips', []):
        common = {key: value for key, value in group.items()
            if key not in ('changed_matches','reference_selected','native_selected','selected_source_probe_consistency')}
        changed = group.get('changed_matches')
        if changed is None:
            selections = [{(row['event_id'],0 if row['side'] == 'B' else 1,row['replacement_order_id']):row
                for row in group.get(name,[])} for name in ('reference_selected','native_selected')]
            changed = [dict(event_id=key[0],side_code=key[1],replacement_order_id=key[2],
                reference=selections[0].get(key),native=selections[1].get(key),
                source_cross_score_pending=key in selections[0] and key in selections[1])
                for key in sorted(set(selections[0]) | set(selections[1]))]
        for row in changed:
            old, new = row['reference'], row['native']
            if old is not None and new is not None and all(old[key] == new[key] for key in source_fields):
                continue
            bbo.append({**identity, **common, **row})
    comparison = boundaries.get('downstream_formal') or ({} if bounded else next(
        (row for row in result.get('comparisons', []) if row['name'] == 'formal_output'), {}))
    for row in comparison.get('float_differences', []):
        formal.append(dict(identity, **row, reference_value=number(row['left']),
            native_value=number(row['right'])))
    for name, rows in (('response', response), ('bbo', bbo), ('formal', formal)):
        write_csv(output/(name+'.csv'), rows)
    manifest = dict(schema_version='pair-native-boundary-review-tables-v1', **identity,
        comparison_scope='bounded_python' if bounded else 'full_stock',
        bbo_source_supplement=supplement,
        revision=result['revision'], source=str(source), source_sha256=hashlib.sha256(data).hexdigest(),
        packed_sha256=hashlib.sha256(packed).hexdigest(), review_required=bool(response or bbo),
        response_output_definitions=definitions, counts=dict(response=len(response), bbo=len(bbo), formal=len(formal)),
        downstream_attribution=boundaries.get('counterfactual'),
        files=[dict(file=path.name, bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            for path in sorted(output.glob('*.csv'))])
    if round2_mode is not None:
        manifest['measurement_mode'] = round2_mode
        manifest['input_identity'] = result['result']['input_identity']
    (output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--bounded', action='store_true')
    parser.add_argument('--bbo-review', type=Path)
    parser.add_argument('--round2-mode', choices=('native-p1','native-p16','native-p1-profile','native-p16-profile'))
    args = parser.parse_args()
    manifest = export(args.source, args.output, bounded=args.bounded, bbo_review=args.bbo_review,round2_mode=args.round2_mode)
    print(json.dumps(manifest['counts']))
