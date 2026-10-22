"""Keep rule rejections separate from proven implementation/book mismatches."""
def report_state(row):
    failures=row.get('failures',[])
    rule_rejected=bool(failures) and all(f.get('kind')=='production_replay_error' and
        'SSE residual follows a non-exhausting execution:' in f.get('error','') for f in failures)
    rule_rejected &= bool(row.get('w2',{}).get('residual_before_level_exhaustion',0))
    differences=any(row.get('w1_differences',{}).values()) or any(row.get('w3_differences',{}).values())
    internal=differences or bool(failures and not rule_rejected)
    counts=row['w4']['counts']
    external=(not row['snapshot_only'] and row['production_replayed_events']==row['canonical_events'] and
        counts.get('existence_equal',0)<counts.get('existence_compared',0))
    return dict(unusable=bool(internal or external),
        unusable_reasons=(['internal_implementation_error'] if internal else [])+(['external_book_mismatch'] if external else []),
        strict_rule_rejected=bool(rule_rejected),
        full_replay_available=row['production_replayed_events']==row['canonical_events'] and not row['snapshot_only'])
