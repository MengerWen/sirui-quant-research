"""Read committed scorer telemetry without replaying orders or matching edges."""

import json
import numpy as np
import pandas as pd


def verify_published_order_audits(output_root, manifest, *, distribution_sink=None, require_details=False,
                                  workers=1, consensus_groups=(), distribution_counts_sink=None):
    """Read each committed bucket once and verify every stock's audit evidence."""
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import formal_day_bucket_root, DAY_BUCKET_SCHEMA_VERSION
    from .formal_raw_bank_startup import file_identity

    root = formal_day_bucket_root(output_root, manifest["date"], window_token=manifest["factor_window_token"])
    if not require_details and (root / "retention.json").exists():
        from .formal_audit_retention import verified_retention, manifest_digest
        receipt = verified_retention(root)
        if (
            receipt.get("day_commit") != manifest
            and receipt["telemetry_content_sha256"] != manifest_digest(manifest)
        ):
            raise ValueError("retained audit telemetry differs from verified day")
        return dict(date=manifest["date"], row_counts=receipt["row_counts"],
                    manifest=file_identity(root / "retention.json"), retention=receipt)
    bucket_manifest = json.loads((root / "manifest.json").read_text())
    entries = bucket_manifest["metadata"]["entries"]
    components = resolve_artifact_components(root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION)
    published_hashes = bucket_manifest["metadata"].get("component_file_sha256")
    if published_hashes is not None and set(published_hashes) != set(components):
        raise ValueError("published bucket hash inventory differs from components")
    if workers > 1:
        totals = _parallel_order_audits(manifest, entries, components, published_hashes,
            workers=workers, distribution_sink=distribution_counts_sink, consensus_groups=consensus_groups)
    else:
        totals = _verify_audit_components(manifest, entries, components, published_hashes, distribution_sink)
    return dict(date=manifest["date"], row_counts=totals, manifest=file_identity(root / "manifest.json"))


def _audit_stock_frames(table):
    """顺序片段只转换当前股票；兼容历史桶内交错的股票顺序。"""
    encoded = table["code"].combine_chunks().dictionary_encode()
    codes = encoded.indices.to_numpy(zero_copy_only=False)
    names = encoded.dictionary.to_pylist()
    if not len(codes):
        return
    bounds = np.r_[0, np.flatnonzero(codes[1:] != codes[:-1]) + 1, len(codes)]
    labels = codes[bounds[:-1]]
    if len(set(labels)) == len(labels) and not pd.isna(labels).any():
        for code, start, end in zip(labels, bounds[:-1], bounds[1:]):
            yield names[int(code)], table.slice(int(start), int(end - start)).to_pandas()
    else:
        for code, positions in pd.Series(codes).groupby(codes, sort=False).indices.items():
            yield names[int(code)], table.take(positions).to_pandas()


def _audit_parquet_stock_frames(path, date):
    """股票连续的桶按批读取；完整股票仍交给原有验证器。"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    parquet = pq.ParquetFile(path)
    runs, seen = [], set()
    previous = None
    for batch in parquet.iter_batches(batch_size=65536, columns=["code"], use_threads=False):
        encoded = batch.column(0).dictionary_encode()
        if encoded.null_count:
            break
        labels = encoded.indices.to_numpy()
        names = encoded.dictionary.to_pylist()
        bounds = np.r_[0, np.flatnonzero(labels[1:] != labels[:-1]) + 1, len(labels)]
        for label, start, stop in zip(labels[bounds[:-1]], bounds[:-1], bounds[1:]):
            code = names[int(label)]
            if code != previous:
                if code in seen:
                    break
                seen.add(code)
                runs.append([code, 0])
                previous = code
            runs[-1][1] += int(stop - start)
        else:
            continue
        break
    else:
        if not runs:
            return
        del batch, encoded, labels
        batches = iter(parquet.iter_batches(batch_size=65536, use_threads=False))
        batch, offset = None, 0
        for code, count in runs:
            parts, remaining = [], count
            while remaining:
                if batch is None or offset == batch.num_rows:
                    batch, offset = next(batches), 0
                    if set(batch.column(batch.schema.get_field_index("date")).unique().to_pylist()) != {date}:
                        raise ValueError("order audit date differs from the committed factor day")
                length = min(remaining, batch.num_rows - offset)
                parts.append(batch.slice(offset, length))
                offset += length
                remaining -= length
            table = pa.Table.from_batches(parts)
            rows = table.to_pandas()
            del table, parts
            yield code, rows
            del rows
        return
    table = parquet.read()
    if table.num_rows and set(table["date"].unique().to_pylist()) != {date}:
        raise ValueError("order audit date differs from the committed factor day")
    yield from _audit_stock_frames(table)


def _verify_audit_components(manifest, entries, components, published_hashes, distribution_sink,
                             *, distribution_columns=None):
    import pyarrow.parquet as pq
    from .formal_raw_consensus_audit import verify_order_audit
    from .formal_f63_scale_audit import verify_scale_audit
    from .formal_response_audit import verify_response_winners
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    from .formal_raw_bank_startup import file_identity
    stocks = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    totals = {}
    for kind in RAW_BANK_AUDIT_SCHEMAS:
        seen, total = set(), 0
        for name, path in components.items():
            if not name.startswith(kind + "__"):
                continue
            if published_hashes is not None and file_identity(path)["file_sha256"] != published_hashes[name]:
                raise ValueError("published bucket content differs from its readback hash")
            whole_bucket = distribution_sink is not None and distribution_columns is None
            if whole_bucket:
                table = pq.ParquetFile(path).read()
                if table.num_rows and set(table["date"].unique().to_pylist()) != {manifest["date"]}:
                    raise ValueError("order audit date differs from the committed factor day")
                source = _audit_stock_frames(table)
            else:
                source = _audit_parquet_stock_frames(path, manifest["date"])
            for code, rows in source:
                if code in seen or code not in entries[kind] or len(rows) != entries[kind][code]["row_count"]:
                    raise ValueError("order audit stock coverage differs from committed entries")
                seen.add(code)
                total += len(rows)
                stock = stocks[code]
                if kind == "raw_consensus_orders":
                    verify_order_audit(rows, stock["mechanism_audit"])
                elif kind == "f63_scale_comparison":
                    verify_scale_audit(rows, stock["f63_scale_comparison"])
                elif kind == "response_template_winners":
                    verify_response_winners(rows, stock["response_template_winners"])
                elif (len(stock["f40_matching"]) != 1
                      or len(rows) != stock["f40_matching"][0]["matched_edge_count"]
                      or rows["episode_id"].duplicated().any()
                      or rows["replacement_order_id"].duplicated().any()
                      or not np.isfinite(rows["W"]).all() or (rows["W"] <= 0).any()):
                    raise ValueError("persisted F40 edges differ from the accepted one-to-one matching")
                if distribution_sink is not None and not whole_bucket:
                    columns = distribution_columns.get(kind)
                    distribution_sink(kind, rows.loc[:, columns] if columns is not None else rows)
                del rows
            if whole_bucket:
                frame = table.to_pandas()
                distribution_sink(kind, frame)
                del frame
                del table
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
    return totals


def _verify_audit_bucket(job):
    manifest, entries, components, hashes, groups, collect = job
    from .formal_mechanism_distributions import METRICS, reduce_order_distribution, combine_distribution_counts, ORDER_DISTRIBUTION_COLUMNS
    distribution = None
    def sink(kind, frame):
        nonlocal distribution
        if kind in METRICS:
            distribution = combine_distribution_counts(distribution, reduce_order_distribution(kind, frame, groups))
    totals = _verify_audit_components(manifest, entries, components, hashes, sink if collect else None,
        distribution_columns=ORDER_DISTRIBUTION_COLUMNS)
    return totals, distribution


def _parallel_order_audits(manifest, entries, components, hashes, *, workers, distribution_sink, consensus_groups):
    from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
    import multiprocessing as mp
    import sys
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    fields = ("code", "mechanism_audit", "f40_matching", "f63_scale_comparison", "response_template_winners")
    stocks = {row["code"]:{key:row[key] for key in fields} for row in manifest["stock_proxy_bank_telemetry"]}
    buckets = sorted({int(name.rsplit("__", 1)[1]) for name in components}
                     | {int(value["bucket"]) for rows in entries.values() for value in rows.values()})
    weights = dict.fromkeys(buckets, 0)
    for name, path in components.items():
        weights[int(name.rsplit("__", 1)[1])] += path.stat().st_size
    buckets.sort(key=lambda bucket: (-weights[bucket], bucket))
    def jobs():
        for bucket in buckets:
            selected = {kind:{code:dict(row_count=value["row_count"]) for code,value in rows.items()
                              if int(value["bucket"]) == bucket} for kind,rows in entries.items()}
            codes = set().union(*(set(rows) for rows in selected.values()))
            subset = dict(date=manifest["date"], stock_proxy_bank_telemetry=[stocks[code] for code in sorted(codes) if code in stocks])
            paths = {name:path for name,path in components.items() if int(name.rsplit("__",1)[1]) == bucket}
            yield subset, selected, paths, ({name:hashes[name] for name in paths} if hashes is not None else None), consensus_groups, distribution_sink is not None
    source = iter(jobs())
    totals = dict.fromkeys(RAW_BANK_AUDIT_SCHEMAS, 0)
    context = mp.get_context("forkserver" if sys.platform == "linux" else "spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
        pending = set()
        for _ in range(workers):
            job = next(source, None)
            if job is not None:
                pending.add(pool.submit(_verify_audit_bucket, job))
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                counts, distribution = future.result()
                for kind, count in counts.items():
                    totals[kind] += count
                if distribution_sink is not None and distribution is not None:
                    distribution_sink(distribution)
                job = next(source, None)
                if job is not None:
                    pending.add(pool.submit(_verify_audit_bucket, job))
    if totals != {kind:sum(int(row["row_count"]) for row in entries[kind].values()) for kind in totals}:
        raise ValueError("parallel order audit row coverage differs from committed entries")
    return totals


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
    stock_records = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    if len(stock_records) != len(manifest["stock_proxy_bank_telemetry"]) or set(stock_records) != set(manifest["available_codes"]):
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
            state_versions.extend(state_version_rows(state_evidence, **identity))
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
