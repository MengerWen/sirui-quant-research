"""Bridge full-market model outputs to immutable, side-specific decision records."""

import math
from dataclasses import dataclass, replace

import pandas as pd

from research.t0_index_alpha import factor
from research.t0_index_alpha.factor.sources import FACTORS
from research.t0_index_alpha.ledger.run import digest
from research.t0_index_alpha.model import comparison as model

from .window import proof_flags, verified_view

ARMS = ("C", "D", "B", "R", "T", "TR", "F")
SIDES = {1: "buy", -1: "sell"}
BOARDS = ("main", "star", "main", "chinext")


@dataclass(frozen=True)
class Signal:
    date: str
    exchange: str
    code: str
    decision_ns: int
    event_id: str
    side: str
    board: int
    arm: str
    model_id: str
    fold: int
    test_start: str
    status: str
    score: float | None
    source_received_ns: int | None
    feature_available_ns: int | None
    mature_max: str | None
    source_sha256: str | None
    feature_sha256: str | None
    residual: float | None = None
    window_sha256: str | None = None

    def require_visible(self, ns):
        if (
            self.status != "ok"
            or self.decision_ns != ns
            or not visible(self.source_received_ns, self.feature_available_ns, ns)
        ):
            raise ValueError("invalid score or timing")
        if self.arm == "F" and self.model_id.startswith("F_depth_flow_"):
            sha(self.window_sha256)

    @property
    def key(self):
        return tuple(getattr(self, k) for k in model.KEY)


@dataclass(frozen=True)
class Projection:
    panel: pd.DataFrame  # factor.features, model_id=F
    rows: list  # factor.screen on inner OOF only
    name: str
    source_sha256: str  # verified manifest including history and frozen projection
    mature_max: str
    tree_target: str


def sha(value):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or set(value) - set("0123456789abcdef")
    ):
        raise ValueError("invalid SHA256")
    return value


def visible(received, available, decision):
    return (
        all(type(v) is int for v in (received, available, decision))
        and 0 < received <= available <= decision
    )


def _value(row, key):
    v = row.get(key)
    return None if pd.isna(v) else v


def _signal(row, arm, mature, feature):
    score = _value(row, "score" if arm in ("D", "B") else "score_bp")
    r, a = (_value(row, k) for k in model.CLOCK)
    status = row["status"]
    if status == "ok":
        sha(row["source_sha256"])
        if not (
            visible(r, a, row["decision_ns"])
            and model.validate_iso_date(mature) < row["test_start"]
            and math.isfinite(score)
        ):
            raise ValueError("score timing or maturity")
    return Signal(
        *(row[k] for k in model.KEY),
        row["board"],
        arm,
        row["model_id"],
        row["fold"],
        row["test_start"],
        status,
        score if score is not None and math.isfinite(score) else None,
        r,
        a,
        mature,
        _value(row, "source_sha256"),
        feature,
    )


def _augment(groups, projection, window, dates):
    trees = {k: v["T"] for k, v in groups.items()}
    name = projection.name if projection else "missing"
    for k, t in trees.items():
        groups[k]["F"] = replace(
            t,
            arm="F",
            model_id=f"F_{name}_{t.model_id}",
            status="missing_factor",
            score=None,
            source_received_ns=None,
            feature_available_ns=None,
            source_sha256=None,
        )
    if projection is None:
        return
    if name not in FACTORS:
        raise ValueError("unknown factor")
    source = sha(projection.source_sha256)
    for row in projection.rows:
        if (row["train_start"], row["calibration_start"], row["first_day"]) != tuple(
            dates[:3]
        ):
            raise ValueError("wrong inner fold")
    p = projection.panel.reset_index(drop=True).copy()
    if not p.model_id.eq("F").all():
        raise ValueError("factor model")
    if "timely_proven" in p:
        p.loc[~proof_flags(p), name] = pd.NA
    keys = []
    bases = []
    for x in p.to_dict("records"):
        k = tuple(x[c] for c in model.KEY[:-1]) + (SIDES.get(x["side"]),)
        if k not in groups or x["board"] != BOARDS[trees[k].board]:
            raise ValueError("factor slot or board")
        keys.append(k)
        base = [groups[k][a] for a in ("B", "D", "T")]
        if all(s.status == "ok" for s in base):
            bases.append(
                [
                    *(s.score for s in base),
                    max(s.source_received_ns for s in base),
                    max(s.feature_available_ns for s in base),
                ]
            )
        else:
            bases.append([None] * 5)
    for j, col in enumerate(
        ("B0", "D4b", "T", "base_received_ns", "base_available_ns")
    ):
        p[col] = pd.array([v[j] for v in bases], dtype="Int64" if j >= 3 else "Float64")
    out = factor.project(p, projection.rows, window, "direction")
    for k, row in zip(keys, out.to_dict("records"), strict=True):
        residual = _value(row, name + "_residual")
        if residual is None or not row[name + "_inner_pass"]:
            continue
        base = [groups[k][a] for a in ("B", "D", "T")]
        groups[k]["F"] = replace(
            groups[k]["F"],
            status="ok",
            score=trees[k].score,
            residual=residual,
            source_received_ns=row[name + "_received_ns"],
            feature_available_ns=row[name + "_available_ns"],
            mature_max=max(projection.mature_max, *(s.mature_max for s in base)),
            source_sha256=digest([source, *(s.source_sha256 for s in base)]),
            feature_sha256=digest([trees[k].feature_sha256, name, source]),
        )


def prepare_fold(
    days,
    fold,
    predictions,
    audits,
    *,
    target="absolute_bp",
    verified=None,
    legacy=None,
    projection: Projection | None = None,
    depth_flow=None,
    depth_sha256=None,
):
    """Use exactly one compare_fold result, one score target and one factor per run."""
    windows = list(model.folds(days))
    if (
        type(fold) is not int
        or not 0 <= fold < len(windows)
        or target not in model.TARGETS
    ):
        raise ValueError("fold or target")
    a, b, c, d = windows[fold]
    dates = [days[i] for i in (a, b, c, d - 1)]
    result = {day: [] for day in days[c:d]}
    if predictions.fold.isna().any() or (
        verified is not None and verified.fold.isna().any()
    ):
        raise ValueError("missing fold")
    if predictions.fold.eq(f"f{fold}").all():
        predictions = predictions.assign(fold=fold)
    if verified is not None and verified.fold.eq(f"f{fold}").all():
        verified = verified.assign(fold=fold)
    if "mode" in predictions and (
        not predictions["mode"].isin(["strict", "diagnostic"]).all()
        or (predictions.status.eq("ok") & ~predictions["mode"].eq("strict")).any()
    ):
        raise ValueError("diagnostic scores cannot trade")
    if not (
        predictions.date.isin(result).all()
        and predictions.fold.eq(fold).all()
        and predictions.test_start.eq(days[c]).all()
    ):
        raise ValueError("prediction fold")
    if "timely_proven" in predictions:
        predictions = predictions.copy()
        predictions.loc[
            predictions.status.eq("ok") & ~proof_flags(predictions), "status"
        ] = "missing_evidence"
    if verified is not None and "timely_proven" in verified:
        verified = verified.copy()
        verified["source_sha256"] = verified.source_sha256.where(proof_flags(verified))
    refs, _ = model.align_frozen(predictions, verified=verified, legacy=legacy)
    metadata = {}
    for item in audits:
        key = tuple(item[k] for k in ("exchange", "board", "side", "anchor"))
        if key in metadata or item["fold"] != fold or item["dates"] != dates:
            raise ValueError("audit fold")
        for group, stop in (("core", days[b]), ("val", days[c])):
            info = item[group]
            if info["n"] and model.validate_iso_date(info["mature_max"]) >= stop:
                raise ValueError("immature history")
        metadata[key] = item
    groups = {}
    for x in predictions.loc[predictions.model_id.str.endswith("_" + target)].to_dict(
        "records"
    ):
        anchor = (
            x["event_id"] if x["event_id"] in ("open", "open_093505") else "intraday"
        )
        if (anchor == "open" and x["decision_ns"] != model.OPEN_NS) or (
            anchor == "open_093505"
            and x["decision_ns"] != model.OPENING_ANCHOR_SLOT_V5_NS
        ):
            raise ValueError("wrong anchor time")
        meta = metadata[(x["exchange"], x["board"], x["side"], anchor)]
        if x["status"] == "ok" and (
            meta.get("diagnostic") or not x.get("usable", True)
        ):
            raise ValueError("unverified prediction")
        if x["status"] == "diagnostic" and "diagnostic_score_bp" in x:
            x["score_bp"] = x["diagnostic_score_bp"]
        if any(sha(x[k]) != meta[k] for k in ("source_sha256", "feature_sha256")):
            raise ValueError("audit hash")
        mature = meta["val"].get("mature_max")
        if x["status"] == "ok" and (not mature or not meta["core"].get("mature_max")):
            raise ValueError("missing maturity")
        s = _signal(x, x["model_id"].split("_")[0], mature, x["feature_sha256"])
        group = groups.setdefault(s.key, {})
        if group:
            first = next(iter(group.values()))
            if (
                first.board,
                first.status,
                first.source_received_ns,
                first.feature_available_ns,
            ) != (s.board, s.status, s.source_received_ns, s.feature_available_ns):
                raise ValueError("inconsistent model evidence")
        group[s.arm] = s
    for x in refs.to_dict("records"):
        s = _signal(x, x["model_id"], _value(x, "mature_max"), None)
        groups[s.key][s.arm] = s
    if projection and (
        projection.tree_target != target
        or model.validate_iso_date(projection.mature_max) >= days[c]
    ):
        raise ValueError("projection maturity or base target")
    if depth_flow is not None:
        if projection is not None:
            raise ValueError("one factor per run")
        _flow(groups, depth_flow, sha(depth_sha256))
    else:
        _augment(groups, projection, days[c:d], dates)
    for k in sorted(groups):
        result[k[0]].extend(groups[k][arm] for arm in ARMS[1:])
    return result


def _flow(groups, frame, source):
    """Sign the adapter's raw signal once per side. Never use a supplied request or forward outcome."""
    for group in groups.values():
        t = group["T"]
        group["F"] = replace(
            t,
            arm="F",
            model_id="F_depth_flow_" + t.model_id,
            status="missing_factor",
            source_received_ns=None,
            feature_available_ns=None,
            source_sha256=None,
            score=None,
        )
    if (
        frame.duplicated(model.KEY).any()
        or not frame.model_id.eq("depth_flow_v1").all()
    ):
        raise ValueError("depth flow identity")
    if not pd.api.types.is_integer_dtype(frame.decision_ns):
        raise ValueError("depth flow requires integer clocks")
    for row in verified_view(frame).to_dict("records"):
        event = row["pre_event_ns"]
        key = tuple(row[c] for c in model.KEY)
        if key not in groups or row["board"] != groups[key]["T"].board:
            raise ValueError("depth flow slot")
        t = groups[key]["T"]
        x = _value(row, "x_depth_flow")
        if x is None or pd.isna(event) or t.status != "ok":
            continue
        r, a = (row[k] for k in model.CLOCK)
        if not (
            0 < event < r <= a <= t.decision_ns and math.isfinite(x) and abs(x) <= 1
        ):
            raise ValueError("depth flow clock or value")
        groups[key]["F"] = replace(
            groups[key]["F"],
            status="ok",
            score=t.score,
            residual=x if t.side == "buy" else -x,
            window_sha256=sha(row["window_sha256"]),
            source_received_ns=max(r, t.source_received_ns),
            feature_available_ns=max(a, t.feature_available_ns),
            source_sha256=digest([source, t.source_sha256]),
            feature_sha256=digest([t.feature_sha256, "depth_flow_v1"]),
        )
