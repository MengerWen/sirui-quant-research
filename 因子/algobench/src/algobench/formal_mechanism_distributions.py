"""Bounded annual distributions read from committed order-level evidence."""

import json
from pathlib import Path
import shutil
import tempfile

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .formal_artifact_commit import resolve_artifact_components
from .formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION
from .formal_raw_bank_evaluation import shape_bins
from .formal_raw_bank_startup import file_identity
from .ml.artifacts import atomic_write_json


METRICS = {
    "raw_consensus_orders": ("maximum", "runner_up", "winner_gap"),
    "response_template_winners": ("score", "pair_quality", "profile_strength", "channel_chase",
        "channel_active", "channel_active_priority", "channel_retreat", "channel_shrink",
        "channel_queue", "channel_target_repair"),
    "f40_matching_edges": ("W",),
}
KEYS = ["kind", "mechanism", "side", "metric", "bin_id"]
ORDER_DISTRIBUTION_COLUMNS = {
    "raw_consensus_orders": ("mechanism_group", "side_code", "maximum", "runner_up"),
    "response_template_winners": ("factor_id", "side_code", *METRICS["response_template_winners"]),
    "f40_matching_edges": ("W",),
    "f63_scale_comparison": (),
}


def distribution_counts(values):
    """Use the formal fixed bins and retain missing and out-of-domain observations."""
    values = np.asarray(values, dtype=float)
    bins, edges = shape_bins(values, (0., 1.))
    finite = np.isfinite(values)
    counts = np.bincount(bins[bins >= 0], minlength=100).astype(np.int64)
    special = {-1: int((~finite).sum()), -2: int((finite & (values < 0)).sum()),
        -3: int((finite & (values > 1)).sum())}
    assert int(counts.sum()) + sum(special.values()) == len(values)
    return counts, special, edges


def reduce_order_distribution(kind, frame, groups):
    if kind not in METRICS:
        raise ValueError("unknown mechanism distribution source")
    # 只共享只读统计列，避免复制身份、订单列表和其他审计载荷。
    data = pd.DataFrame({name: frame[name] for name in ORDER_DISTRIBUTION_COLUMNS[kind]}, copy=False)
    if kind == "raw_consensus_orders":
        if not set(data.mechanism_group).issubset(range(len(groups))):
            raise ValueError("unknown consensus group in distribution evidence")
        data["mechanism"] = data.mechanism_group.map(dict(enumerate(groups)))
        data["winner_gap"] = data.maximum - data.runner_up
    elif kind == "response_template_winners":
        data["mechanism"] = data.factor_id
    else:
        data["mechanism"] = "f40_iceberg_c"
        data["side_code"] = 0
    if not set(data.side_code).issubset({-1, 0, 1}):
        raise ValueError("unknown side in distribution evidence")
    # F40's persisted selected-edge table has no side. Do not infer one from IDs.
    sides = {-1: "sell", 0: "unpartitioned" if kind == "f40_matching_edges" else "unknown", 1: "buy"}
    rows = []
    for (mechanism, side), part in data.groupby(["mechanism", "side_code"], sort=True):
        for metric in METRICS[kind]:
            counts, special, edges = distribution_counts(part[metric])
            key = dict(kind=kind, mechanism=mechanism, side=sides[side], metric=metric)
            rows.extend(dict(**key, bin_id=i, count=int(count)) for i, count in enumerate(counts))
            rows.extend(dict(**key, bin_id=i, count=count) for i, count in special.items())
    return pd.DataFrame(rows, columns=[*KEYS, "count"]).set_index(KEYS)


def combine_distribution_counts(current, addition):
    if current is None:
        return addition
    return pd.concat([current, addition]).groupby(level=KEYS, sort=True).sum().astype(np.int64)


def annual_distribution_table(day_tables):
    """Report pooled order counts and equal-date bin probabilities separately."""
    total = None
    for day, table in day_tables:
        data = table.reset_index()
        data["year"] = "2026H1" if day.startswith("2026-") else day[:4]
        denominator = data.groupby(KEYS[:-1], dropna=False)["count"].transform("sum")
        data["probability_sum"] = (data["count"] / denominator.where(denominator > 0)).fillna(0.)
        data["observed_date_count"] = (denominator > 0).astype(np.int64)
        data = data.rename(columns={"count":"observation_count"}).set_index(["year", *KEYS])
        total = data if total is None else pd.concat([total, data]).groupby(level=["year", *KEYS], sort=True).sum()
    if total is None:
        raise ValueError("annual distribution requires a declared date sequence")
    result = total.reset_index()
    result["mean_daily_probability"] = result.pop("probability_sum") / result.observed_date_count.where(result.observed_date_count > 0)
    totals = result.groupby(["year", *KEYS[:-1]], dropna=False).observation_count.transform("sum")
    result["pooled_observation_share"] = result.observation_count / totals.where(totals > 0)
    edges = np.linspace(0., 1., 101)
    result["bin_left"] = [edges[i] if i >= 0 else np.nan for i in result.bin_id]
    result["bin_right"] = [edges[i+1] if i >= 0 else np.nan for i in result.bin_id]
    result["category"] = result.bin_id.map({-1:"missing", -2:"underflow", -3:"overflow"}).fillna("bounded_value")
    return result


def reduce_action_distributions(channels, maxima):
    rows = []
    for frame, gap in ((channels, False), (maxima, True)):
        for row in frame.itertuples(index=False):
            histogram = json.loads(row.fixed_histogram)
            if not histogram or histogram.get("domain") != [0., 1.] or histogram.get("bin_count") != 100:
                raise ValueError("prepared-action distribution requires the fixed histogram evidence")
            counts = [*histogram["counts"], histogram["missing_count"],
                histogram["underflow_count"], histogram["overflow_count"]]
            if len(counts) != 103 or any(not isinstance(value, int) or value < 0 for value in counts):
                raise ValueError("prepared-action histogram counts are invalid")
            observed = row.gap_count if gap else row.observed_count
            if sum(counts) != row.action_count or sum(counts[:100])+sum(counts[101:]) != observed:
                raise ValueError("prepared-action histogram does not conserve its population")
            key = dict(kind="response_prepared_actions", mechanism=row.action_kind,
                side=row.side, metric="winner_gap" if gap else row.channel)
            rows.extend(dict(**key, bin_id=i, count=value) for i, value in zip([*range(100), -1, -2, -3], counts))
    return pd.DataFrame(rows, columns=[*KEYS, "count"]).set_index(KEYS).groupby(level=KEYS).sum().astype(np.int64)


def evaluate_action_distributions(accepted, root, local_temp_root, *, publish_outputs):
    destination = Path(root)/"prepared_action_distributions"
    destination.mkdir(parents=True, exist_ok=True)
    names = ("response_action_channels", "response_action_maxima")
    completed = []
    for day in accepted["dates"]:
        directory = Path(root)/"diagnostics"/day
        original = json.loads((directory/"receipt.json").read_text(encoding="utf-8"))
        hashes = {row["name"]:row["sha256"] for row in original["files"]}
        source = dict(date=day, code=file_identity(Path(__file__)),
            diagnostic_receipt=file_identity(directory/"receipt.json"),
            files={name:hashes[name+".parquet"] for name in names})
        receipt_path = destination/f"{day}.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if receipt["source"] != source or any(file_identity(destination/row["name"])["file_sha256"] != row["sha256"] for row in receipt["files"]):
                raise ValueError("prepared-action distribution resume identity differs")
        else:
            tables = []
            for name in names:
                path = directory/f"{name}.parquet"
                if file_identity(path)["file_sha256"] != source["files"][name]:
                    raise ValueError("prepared-action diagnostic content changed")
                tables.append(pd.read_parquet(path))
            daily = reduce_action_distributions(*tables)
            with tempfile.TemporaryDirectory(prefix="action-distributions-", dir=local_temp_root) as local:
                local = Path(local)
                daily.reset_index().to_parquet(local/f"{day}.parquet", index=False)
                files = publish_outputs(local, destination)
            receipt = dict(source=source, files=files)
            atomic_write_json(receipt_path, receipt)
        completed.append(file_identity(receipt_path))
    tables = ((day, pd.read_parquet(destination/f"{day}.parquet").set_index(KEYS)) for day in accepted["dates"])
    with tempfile.TemporaryDirectory(prefix="annual-actions-", dir=local_temp_root) as local:
        local = Path(local)
        annual_distribution_table(tables).to_parquet(local/"annual_prepared_action_channels.parquet", index=False)
        files = publish_outputs(local, destination)
    result = dict(passed=True, date_count=len(completed), day_receipts=completed, files=files,
        population="Every prepared action before response-event selection, including unobservable channels",
        quantiles_estimated=False, source_values_clipped=False)
    atomic_write_json(destination/"result.json", result)
    return result


def evaluate_order_distributions(accepted, root, local_temp_root, *, publish_outputs):
    audits = accepted["order_audits"]
    if [row["date"] for row in audits] != accepted["dates"]:
        raise ValueError("distribution source dates differ from accepted factor dates")
    destination = Path(root)/"mechanism_distributions"
    destination.mkdir(parents=True, exist_ok=True)
    identity = dict(schema_version="raw-bank-order-distributions-v1", sources=audits,
        code=file_identity(Path(__file__)),
        binning_code=file_identity(Path(__file__).with_name("formal_raw_bank_evaluation.py")),
        metrics=METRICS, domain=[0., 1.], bins=100,
        population="All persisted consensus orders; positive response winners; selected F40 edges",
        pooling="Order observations and equal dates with an observed population; no averaged quantiles")
    # JSON normalization makes tuples stable across process restart.
    identity = json.loads(json.dumps(identity))
    identity_path = destination/"identity.json"
    if identity_path.exists() and json.loads(identity_path.read_text(encoding="utf-8")) != identity:
        raise ValueError("distribution resume identity differs")
    if not identity_path.exists():
        atomic_write_json(identity_path, identity)
    identity_reference = file_identity(identity_path)
    completed = []
    for source in audits:
        day = source["date"]
        manifest_identity = source["manifest"]
        if file_identity(manifest_identity["path"]) != manifest_identity:
            raise ValueError("distribution bucket manifest changed after acceptance")
        bucket_root = Path(manifest_identity["path"]).parent
        if "retention" in source:
            from .formal_audit_retention import verified_retention
            retained = verified_retention(bucket_root)
            if retained != source["retention"] or retained["row_counts"] != source["row_counts"]:
                raise ValueError("accepted retention evidence changed")
            receipt_path = destination/f"{day}.json"
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if receipt["identity"] != identity_reference or any(file_identity(destination/row["name"])["file_sha256"] != row["sha256"] for row in receipt["files"]):
                    raise ValueError("distribution resume artifact differs")
            else:
                with tempfile.TemporaryDirectory(prefix="retained-distribution-", dir=local_temp_root) as local:
                    local = Path(local)
                    counts_path = retained.get("distribution_counts_path", "distribution_counts.parquet")
                    if counts_path not in retained["retained_files"]:
                        raise ValueError("distribution counts are not bound by retention")
                    shutil.copyfile(bucket_root / counts_path, local/f"{day}.parquet")
                    files = publish_outputs(local, destination)
                receipt = dict(identity=identity_reference, date=day, row_counts=source["row_counts"], files=files)
                atomic_write_json(receipt_path, receipt)
            completed.append(receipt)
            continue
        manifest = json.loads(Path(manifest_identity["path"]).read_text(encoding="utf-8"))
        components = resolve_artifact_components(bucket_root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION)
        expected_hashes = manifest["metadata"]["component_file_sha256"]
        receipt_path = destination/f"{day}.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if receipt["identity"] != identity_reference or any(file_identity(destination/row["name"])["file_sha256"] != row["sha256"] for row in receipt["files"]):
                raise ValueError("distribution resume artifact differs")
        else:
            entries = manifest["metadata"]["entries"]
            group_orders = {tuple(entry["metadata"]["consensus_groups"])
                for entry in entries["raw_consensus_orders"].values() if entry["metadata"].get("consensus_groups")}
            if len(group_orders) > 1 or (not group_orders and source["row_counts"]["raw_consensus_orders"]):
                raise ValueError("distribution consensus group mapping is inconsistent")
            groups = next(iter(group_orders), ())
            total = pd.DataFrame(columns=[*KEYS, "count"]).set_index(KEYS).astype(np.int64)
            row_counts = {kind: 0 for kind in METRICS}
            for name, path in sorted(components.items()):
                kind = name.split("__", 1)[0]
                if kind not in METRICS:
                    continue
                columns = ["date", *(["mechanism_group", "side_code", "maximum", "runner_up"]
                    if kind == "raw_consensus_orders" else ["factor_id", "side_code", *METRICS[kind]]
                    if kind == "response_template_winners" else ["W"])]
                with tempfile.TemporaryDirectory(prefix="order-audit-read-", dir=local_temp_root) as local:
                    staged = Path(local)/"component.parquet"
                    shutil.copyfile(path, staged)
                    if file_identity(staged)["file_sha256"] != expected_hashes[name]:
                        raise ValueError("distribution order audit content changed")
                    for batch in pq.ParquetFile(staged).iter_batches(batch_size=131072, columns=columns):
                        frame = batch.to_pandas()
                        if set(frame.date) - {day}:
                            raise ValueError("distribution order audit date differs")
                        row_counts[kind] += len(frame)
                        total = combine_distribution_counts(total, reduce_order_distribution(kind, frame, groups))
            if row_counts != {kind: source["row_counts"][kind] for kind in METRICS}:
                raise ValueError("distribution row coverage differs from accepted audits")
            with tempfile.TemporaryDirectory(prefix="order-distributions-", dir=local_temp_root) as local:
                local = Path(local)
                total.reset_index().to_parquet(local/f"{day}.parquet", index=False)
                files = publish_outputs(local, destination)
            receipt = dict(identity=identity_reference, date=day, row_counts=row_counts, files=files)
            atomic_write_json(receipt_path, receipt)
        completed.append(receipt)
    with tempfile.TemporaryDirectory(prefix="annual-distributions-", dir=local_temp_root) as local:
        local = Path(local)
        for kind in METRICS:
            tables = ((day, pd.read_parquet(destination/f"{day}.parquet", filters=[("kind", "=", kind)]).set_index(KEYS))
                for day in accepted["dates"])
            annual_distribution_table(tables).to_parquet(local/f"annual_{kind}.parquet", index=False)
        files = publish_outputs(local, destination)
    result = dict(passed=True, date_count=len(completed), identity=identity_reference,
        files=files, day_receipts=[file_identity(destination/f"{row['date']}.json") for row in completed],
        quantiles_estimated=False, source_values_clipped=False)
    atomic_write_json(destination/"result.json", result)
    return result
