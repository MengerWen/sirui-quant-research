"""Narrow winning-event evidence gathered from the shared response scan."""

import math
import numpy as np
import pandas as pd
import pyarrow as pa
from .formal_primitives import exponential_array_exact
from .formal_numeric_cell_hash import int64_ragged_array_hashes
from .formal_response_templates import _response_event_is_triggered, njit


def _any_triggered_impl(old_orders, response_orders, offsets, triggers):
    for row in range(len(old_orders)):
        if _response_event_is_triggered(row, old_orders[row], response_orders[row], offsets, triggers):
            return True
    return False


_any_triggered = njit(cache=True)(_any_triggered_impl) if njit is not None else _any_triggered_impl


def response_action_channel_summary(actions):
    """Audit every prepared action before response-event selection."""
    from .formal_raw_consensus_audit import value_summary
    from .formal_response_templates import _EncodedResponseActions
    if isinstance(actions, _EncodedResponseActions):
        arrays = actions.action_arrays
        side, replacement = arrays[3], arrays[6]
        channels = {name: arrays[position] for name, position in
            (("chase", 14), ("active_priority", 15), ("retreat", 16))}
        extras = actions.audit_columns or {}
        channels.update({name: np.asarray(extras.get("channel_"+name, np.full(len(actions), np.nan)))
            for name in ("active", "shrink")})
    else:
        side = actions.get("side", pd.Series(dtype=str)).map({"B": 0, "S": 1}).fillna(-1).to_numpy()
        replacement = actions.get("action_kind", pd.Series(dtype=str)).eq("replace").to_numpy()
        profiles = actions.get("profile_values", pd.Series(dtype=object))
        channels = {name: np.asarray([row.get(name, np.nan) for row in profiles], dtype=float)
            for name in ("chase", "active_priority", "retreat")}
        channels.update({name: pd.to_numeric(actions.get("channel_"+name,
            pd.Series(np.nan, index=actions.index)), errors="coerce").to_numpy()
            for name in ("active", "shrink")})
    rows = []
    for side_code, side_name in ((0, "buy"), (1, "sell"), (-1, "unknown")):
        for action_kind, kind_mask in (("replace", replacement), ("cancel", ~replacement)):
            mask = (side == side_code) & kind_mask
            count = int(mask.sum())
            names = ("chase", "active", "active_priority", "retreat") if action_kind == "replace" else ("shrink", "retreat")
            row = dict(side=side_name, action_kind=action_kind, action_count=count,
                channels={name: value_summary(channels[name][mask], histogram_domain=(0., 1.)) for name in names})
            if action_kind == "replace":
                chase, active, maximum = (channels[name][mask] for name in ("chase", "active", "active_priority"))
                observed = np.isfinite(chase) & np.isfinite(active)
                if (not np.array_equal(np.isfinite(maximum), observed)
                    or not np.array_equal(maximum[observed], np.maximum(chase[observed], active[observed]))):
                    raise ValueError("active-priority channel maximum violates complete observability")
                tie = observed & (chase == active)
                row.update(observed_max_actions=int(observed.sum()), tied_actions=int(tie.sum()),
                    chase_winners=int(np.count_nonzero(observed & (chase >= active))),
                    active_winners=int(np.count_nonzero(observed & (active > chase))),
                    gap=value_summary(np.where(observed, np.abs(chase - active), np.nan), histogram_domain=(0., 1.)))
            else:
                if not np.array_equal(channels["shrink"][mask], channels["retreat"][mask], equal_nan=True):
                    raise ValueError("cancel retreat channel differs from the old-order shrink action")
            rows.append(row)
    return dict(schema_version="response-action-channel-audit-v1", action_count=len(actions),
        sample_unit="prepared cancellation or local-best replacement action before event selection",
        canonical_channel_tie_order=["chase", "active"], rows=rows)


RESPONSE_WINNER_SCHEMA = pa.schema([
    ("date", pa.string()), ("code", pa.string()),
    ("factor_id", pa.string()), ("specification_id", pa.string()),
    ("response_registry_hash", pa.string()), ("event_predicate_id", pa.string()),
    ("response_order_id", pa.int64()), ("old_order_id", pa.int64()), ("side_code", pa.int8()),
    ("event_seq", pa.int64()), ("event_ts_ns", pa.int64()), ("event_type", pa.string()),
    ("event_branch", pa.string()),
    ("trigger_order_ids", pa.list_(pa.int64())),
    ("action_seq", pa.int64()), ("action_ts_ns", pa.int64()), ("action_kind", pa.string()),
    ("action_profile", pa.string()), ("wall_seconds", pa.float64()), ("event_distance", pa.int64()),
    ("pair_quality", pa.float64()), ("profile_strength", pa.float64()), ("score", pa.float64()),
    ("channel_chase", pa.float64()), ("channel_active", pa.float64()),
    ("channel_active_priority", pa.float64()), ("channel_retreat", pa.float64()),
    ("channel_shrink", pa.float64()), ("pair_wall_seconds", pa.float64()),
    ("channel_queue", pa.float64()), ("channel_target_repair", pa.float64()),
    ("pair_event_distance", pa.float64()), ("replacement_quantity", pa.float64()),
    ("remaining_quantity", pa.float64()), ("residual_log_quantity_distance", pa.float64()),
    ("symmetric_quantity_distance", pa.float64()),
    ("old_submit_seq", pa.int64()), ("old_terminal_seq", pa.int64()),
])


def gather_response_winners(lifecycle, events, actions, trace, results, *, as_arrow=False):
    from .formal_response_templates import (
        _EncodedResponseEvents, _EncodedResponseActions, _PROFILE_CODE,
        RESPONSE_TEMPLATE_SPECS, RESPONSE_REGISTRY_HASH,
    )
    specification, position = np.nonzero(results > 0)
    schema = pa.schema([field for field in RESPONSE_WINNER_SCHEMA if field.name not in ("date", "code")])
    if not len(position):
        table = pa.Table.from_batches([], schema=schema)
        if as_arrow:
            from .formal_derived_fragments import OwnedRawBankAuditInput
            return OwnedRawBankAuditInput("response_template_winners", table)
        return table.to_pandas()
    selected_event = trace[0][specification, position]
    selected_action = trace[1][specification, position]
    if np.any(selected_event < 0) or np.any(selected_action < 0):
        raise ValueError("a positive response score has no winning event/action")
    count = len(position)
    profiles = {value: key for key, value in _PROFILE_CODE.items()}
    column_hashes = None
    if isinstance(events, _EncodedResponseEvents):
        event_ts, event_seq = (values[selected_event] for values in events.event_arrays[:2])
        event_type = (events.event_types[selected_event] if events.event_types is not None
                      else np.full(count, "", dtype=object))
        event_branch = (events.event_branches[selected_event] if events.event_branches is not None
                        else np.full(count, "", dtype=object))
        trigger_quantity = events.event_arrays[8][selected_event]
        if as_arrow:
            triggers = pa.ListArray.from_arrays(pa.array(events.trigger_offsets, type=pa.int32()),
                pa.array(events.trigger_values, type=pa.int64())).take(pa.array(selected_event))
            column_hashes = {"trigger_order_ids": _gather_trigger_hashes(events, selected_event)}
        else:
            triggers = [events.trigger_values[events.trigger_offsets[i]:events.trigger_offsets[i + 1]].tolist()
                        for i in selected_event]
    else:
        ordered = pd.concat([events.loc[events.response_side.astype(str).eq(side)].sort_values(
            ["ts_ns", "seq"], kind="mergesort") for side in ("B", "S")], ignore_index=True)
        selected = ordered.iloc[selected_event]
        event_ts, event_seq = selected.ts_ns.to_numpy(), selected.seq.to_numpy()
        event_type = selected.get("event_type", pd.Series("", index=selected.index)).to_numpy()
        event_branch = selected.branch.to_numpy()
        trigger_quantity = np.asarray([value.get("qty", np.nan) for value in selected.prestate], dtype=float)
        triggers = [list(value) for value in selected.trigger_order_ids]
    if isinstance(actions, _EncodedResponseActions):
        arrays = actions.action_arrays
        old_id, side, action_seq, action_ts, replace, pair = (arrays[i][selected_action] for i in range(2, 8))
        submit, terminal = (arrays[i][selected_action] for i in (8, 9))
        new_ahead = arrays[12][selected_action]
        channels = {name: arrays[i][selected_action] for name, i in (
            ("channel_chase", 14), ("channel_active_priority", 15), ("channel_retreat", 16))}
        extras = actions.audit_columns or {}
        def extra(name):
            return np.asarray(extras.get(name, np.full(len(actions), np.nan)))[selected_action]
    else:
        selected = actions.iloc[selected_action]
        old_id, action_seq, action_ts, pair = (selected[name].to_numpy() for name in (
            "old_order_id", "seq", "ts_ns", "pair_quality"))
        side = np.where(selected.side.eq("B"), 0, 1).astype(np.int8)
        replace = selected.action_kind.eq("replace").to_numpy()
        submit = selected.old_submit_seq.to_numpy(dtype=np.int64)
        new_ahead = selected.new_qty_ahead.to_numpy(dtype=float)
        terminal = pd.to_numeric(selected.old_terminal_seq, errors="coerce").fillna(-1).to_numpy(dtype=np.int64)
        channels = {"channel_" + name: np.asarray([value.get(name, np.nan) for value in selected.profile_values], dtype=float)
                    for name in ("chase", "active_priority", "retreat")}
        def extra(name):
            return pd.to_numeric(selected.get(name, pd.Series(np.nan, index=selected.index)), errors="coerce").to_numpy()
    numeric_extras = {name: extra(name) for name in ("channel_active", "channel_shrink", "pair_wall_seconds",
        "pair_event_distance", "replacement_quantity", "remaining_quantity", "residual_log_quantity_distance")}
    quantity, remaining = numeric_extras["replacement_quantity"], numeric_extras["remaining_quantity"]
    with np.errstate(divide="ignore", invalid="ignore"):
        symmetric = np.maximum(quantity, remaining) / np.minimum(quantity, remaining) - 1.0
    profile_codes = trace[2][specification, position]
    known_profiles = np.isin(profile_codes, tuple(profiles))
    if not known_profiles.all():
        raise KeyError(int(profile_codes[~known_profiles][0]))
    old_ahead = new_ahead + trigger_quantity
    channel_queue = np.where(profile_codes == 2, np.clip((old_ahead - new_ahead) / np.maximum(old_ahead, 1.), 0, 1), np.nan)
    values = dict(
        factor_id=np.asarray([spec.factor_id for spec in RESPONSE_TEMPLATE_SPECS], dtype=object)[specification],
        specification_id=np.asarray([spec.specification_id for spec in RESPONSE_TEMPLATE_SPECS], dtype=object)[specification],
        response_registry_hash=np.broadcast_to(np.asarray(RESPONSE_REGISTRY_HASH, dtype=object), (count,)),
        event_predicate_id=np.asarray([spec.event_predicate_id for spec in RESPONSE_TEMPLATE_SPECS], dtype=object)[specification],
        response_order_id=lifecycle.order_id.to_numpy(dtype=np.int64)[position], old_order_id=old_id,
        side_code=np.where(side == 0, 1, -1).astype(np.int8), event_seq=event_seq, event_ts_ns=event_ts, event_type=event_type,
        event_branch=event_branch, channel_queue=channel_queue,
        channel_target_repair=np.where(np.isin(profile_codes, [5, 6]), trace[3][specification, position], np.nan),
        trigger_order_ids=triggers, action_seq=action_seq, action_ts_ns=action_ts,
        action_kind=np.where(replace, "replace", "cancel"),
        action_profile=np.asarray([profiles.get(i, "") for i in range(max(profiles) + 1)], dtype=object)[profile_codes],
        wall_seconds=(action_ts - event_ts) / 1e9, event_distance=action_seq - event_seq,
        pair_quality=pair, profile_strength=trace[3][specification, position], score=results[specification, position],
        old_submit_seq=submit, old_terminal_seq=terminal, symmetric_quantity_distance=symmetric,
        **channels, **numeric_extras,
    )
    if as_arrow:
        from .formal_derived_fragments import OwnedRawBankAuditInput
        from .formal_exactness import constant_string_column_hashes, dictionary_string_column_hashes
        column_hashes = dict(column_hashes or {})
        column_hashes["response_registry_hash"] = constant_string_column_hashes(RESPONSE_REGISTRY_HASH, count)
        for name in ("factor_id", "specification_id", "event_predicate_id"):
            column_hashes[name] = dictionary_string_column_hashes(
                [getattr(spec, name) for spec in RESPONSE_TEMPLATE_SPECS], specification)
        column_hashes["action_kind"] = dictionary_string_column_hashes(("cancel", "replace"), replace.astype(np.int8))
        column_hashes["action_profile"] = dictionary_string_column_hashes(
            [profiles.get(i, "") for i in range(max(profiles) + 1)], profile_codes)
        return OwnedRawBankAuditInput("response_template_winners", pa.Table.from_pydict(values, schema=schema), column_hashes)
    frame = pd.DataFrame(values)
    return pa.Table.from_pandas(frame.loc[:, schema.names], schema=schema, preserve_index=False).to_pandas()


def _gather_trigger_hashes(events, selected):
    from .formal_exactness import _canonical_small_numeric_array, _canonical_cell
    from .formal_numeric_hash import hash_array
    codes, unique = pd.factorize(selected, sort=False)
    native = int64_ragged_array_hashes(events.trigger_values, events.trigger_offsets, unique)
    if native is not None:
        hashes = native[codes]
        hashes.setflags(write=False)
        return hashes
    tokens = []
    for event in unique:
        start, stop = events.trigger_offsets[event:event+2]
        # Arrow list<int64> 的 pandas 单元格是 int64 ndarray；按该持久化类型编码。
        values = np.asarray(events.trigger_values[start:stop], dtype=np.int64)
        tokens.append(_canonical_small_numeric_array(values.dtype.str, values.shape, values.tobytes())
            if len(values) <= 20 else _canonical_cell(values))
    hashes = hash_array(np.asarray(tokens, dtype=object))[codes]
    hashes.setflags(write=False)
    return hashes


def response_winner_summary(frame, theta_wall_seconds, theta_events):
    from .formal_exactness import frame_exactness_identity
    return _response_winner_summary(frame, theta_wall_seconds, theta_events,
        frame_exactness_identity(frame))


def prepare_response_winner_audit(frame, theta_wall_seconds, theta_events, *, date, code):
    from .formal_derived_fragments import prepare_raw_bank_audit
    prepared, canonical, identity = prepare_raw_bank_audit(
        "response_template_winners", frame, date=date, code=code)
    return prepared, _response_winner_summary(canonical, theta_wall_seconds, theta_events, identity)


def _response_winner_summary(frame, theta_wall_seconds, theta_events, identity):
    counts = frame.groupby("factor_id", sort=True, observed=True).size().to_dict()
    summary = dict(schema_version="response_template_winners_v1", order_count=len(frame),
        nonzero_order_count={key: int(value) for key, value in counts.items() if value > 0},
        theta_wall_seconds=float(theta_wall_seconds), theta_events=float(theta_events),
        tie_order=["score_desc", "event_seq_desc", "action_seq_asc", "action_order_id_asc"],
        identity=identity)
    summary_columns = ("wall_seconds", "event_distance", "pair_quality", "profile_strength", "score",
        "channel_chase", "channel_active", "channel_active_priority", "channel_retreat", "channel_shrink",
        "channel_queue", "channel_target_repair")
    summary["by_factor_side"] = _response_factor_side_summary(frame, summary_columns)
    replacement = frame.loc[frame.action_kind.eq("replace"), [
        "residual_log_quantity_distance", "symmetric_quantity_distance"]]
    summary["quantity_gate_unverifiable"] = int((~np.isfinite(replacement.to_numpy()).all(axis=1)).sum())
    verify_response_winners(frame, summary, verify_identity=False)
    return summary


def _response_factor_side_summary(frame, columns):
    from .formal_raw_consensus_audit import value_summary
    view = pd.DataFrame(frame, copy=False) if frame.attrs else frame
    if view.columns.is_unique and all(isinstance(view[name].dtype, np.dtype)
            and view[name].dtype.kind in "biuf" for name in columns):
        matrix = view[list(columns)].to_numpy(dtype=float, copy=False)
        grouped = view.groupby(["factor_id", "side_code"], sort=True, observed=True)
        indices = grouped.indices
        result = []
        for (factor, side), count in grouped.size().items():
            if not count:
                continue
            rows = matrix[indices[(factor, side)]]
            result.append(dict(factor_id=factor, side_code=int(side), order_count=len(rows),
                **{name: value_summary(rows[:, column]) for column, name in enumerate(columns)}))
        return result
    numeric = frame[["factor_id", "side_code", *columns]]
    return [dict(factor_id=factor, side_code=int(side), order_count=len(rows),
        **{name: value_summary(rows[name]) for name in columns})
        for (factor, side), rows in numeric.groupby(["factor_id", "side_code"], sort=True, observed=True)
        if len(rows)]


def verify_response_winners(frame, summary, *, verify_identity=True):
    from .formal_response_templates import RESPONSE_HARD_GATE_SECONDS, RESPONSE_TEMPLATE_SPECS, RESPONSE_REGISTRY_HASH
    from .formal_exactness import frame_exactness_identity
    frame = frame.drop(columns=["date", "code"], errors="ignore").reset_index(drop=True)
    if len(frame) != summary["order_count"] or frame.duplicated(["factor_id", "response_order_id"]).any():
        raise ValueError("response winner coverage is not one row per positive order score")
    if verify_identity and frame_exactness_identity(frame) != summary["identity"]:
        raise ValueError("response winning-event evidence identity differs")
    if frame.empty:
        return
    valid_specs = {spec.factor_id: spec for spec in RESPONSE_TEMPLATE_SPECS}
    specifications = frame[["factor_id", "specification_id", "event_predicate_id", "response_registry_hash"]]
    for factor_id, rows in specifications.groupby("factor_id", sort=False, observed=True):
        if rows.empty:
            continue
        spec = valid_specs[factor_id]
        if (len(rows) != summary["nonzero_order_count"][factor_id]
            or not rows.specification_id.eq(spec.specification_id).all()
            or not rows.event_predicate_id.eq(spec.event_predicate_id).all()
            or not rows.response_registry_hash.eq(RESPONSE_REGISTRY_HASH).all()):
            raise ValueError("response winner specification differs from the frozen registry")
    numeric = frame[["score", "profile_strength", "pair_quality"]].to_numpy()
    if not np.isfinite(numeric).all() or np.any((numeric <= 0) | (numeric > 1)):
        raise ValueError("response winner strengths are outside (0, 1]")
    if (not frame.wall_seconds.between(0, RESPONSE_HARD_GATE_SECONDS).all()
        or not (frame.event_distance > 0).all() or not (frame.old_submit_seq < frame.event_seq).all()
        or ((frame.old_terminal_seq >= 0) & (frame.old_terminal_seq <= frame.event_seq)).any()):
        raise ValueError("response winner violates causal or lifetime eligibility")
    replacement = frame.action_kind.eq("replace").to_numpy()
    invalid = ((frame.residual_log_quantity_distance.to_numpy() > math.log1p(.1))
        | (frame.symmetric_quantity_distance.to_numpy() > .1)
        | (frame.pair_wall_seconds.to_numpy() > RESPONSE_HARD_GATE_SECONDS))
    if np.any(replacement & invalid):
        raise ValueError("response winner violates an inner replacement gate")
    triggers = pa.array(frame.trigger_order_ids, type=pa.list_(pa.int64()))
    if isinstance(triggers, pa.ChunkedArray):
        triggers = triggers.combine_chunks()
    if triggers.null_count or triggers.values.null_count or _any_triggered(frame.old_order_id.to_numpy(dtype=np.int64),
            frame.response_order_id.to_numpy(dtype=np.int64), triggers.offsets.to_numpy(), triggers.values.to_numpy()):
        raise ValueError("response winner includes its own triggering order")
    kernel = np.sqrt(exponential_array_exact(-frame.wall_seconds.to_numpy()/summary["theta_wall_seconds"])
        * exponential_array_exact(-frame.event_distance.to_numpy()/summary["theta_events"]))
    expected = np.clip(kernel * frame.pair_quality.to_numpy() * frame.profile_strength.to_numpy(), 0., 1.)
    if not np.array_equal(expected, frame.score.to_numpy()):
        raise ValueError("response winner does not reproduce its score exactly")
