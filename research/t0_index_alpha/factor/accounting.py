"""独立 F、T 账户日配对和单写者试验登记。"""
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from research.t0_eval_fixture.execution import dev
from research.t0_eval_fixture.factor_factory import benjamini_hochberg_fdr
from research.t0_eval_fixture.wave2_c_bridge_exporter import _write_json_atomic

from .sources import KEY, identity

RMB_PER_BP = 1e8 / 1e4
COSTS = ["gross", "entry_fee", "exit_fee", "net"]
INHERITED = {"main": 20, "factor": 471}
SPEC = {"source_sha", "sample", "feature", "label", "model", "parameters",
        "execution", "basket", "attempt_id"}


def _orders(frame, arm, days):
    identity(frame, KEY)
    if not frame.date.isin(days).all() or not frame.model_id.eq(arm).fillna(False).all():
        raise ValueError("账户或日历身份错误")
    if any(not pd.api.types.is_integer_dtype(frame[k]) for k in ("requested", "filled")):
        raise ValueError("股数须为整数")
    if (frame[["requested", "filled"]].isna().any().any() or (frame.filled < 0).any()
            or (frame.filled > frame.requested).any()):
        raise ValueError("成交股数越界")
    if (not np.isfinite(frame[COSTS].to_numpy(float)).all()
            or (frame[["entry_fee", "exit_fee"]] < 0).any().any()
            or (frame.loc[frame.filled == 0, COSTS] != 0).any().any()
            or not np.allclose(frame.gross-frame.entry_fee-frame.exit_fee,
                               frame.net, rtol=0, atol=1e-7)):
        raise ValueError("结算成本或未成交金额不守恒")
    return frame.set_index(KEY).sort_index()


def compare(base, augmented, accounts):
    """整户输入为同日历 T/F 两列 daily_total_net_bp。未申请事件按零股显式保留。"""
    days = [dev(d) for d in accounts.date]
    if not days or days != sorted(set(days)) or not np.isfinite(accounts[["T", "F"]]).all().all():
        raise ValueError("账户日历重复、乱序或收益缺失")
    t, f = _orders(base, "T", days), _orders(augmented, "F", days)
    if not t.index.equals(f.index):
        raise ValueError("全意图身份不一致")
    new = (f.filled > 0) & (t.filled == 0)
    lost = (t.filled > 0) & (f.filled == 0)
    kept = (t.filled > 0) & (f.filled > 0)
    attrib = pd.DataFrame(dict(
        new_requests=(f.requested > 0) & (t.requested == 0),
        displaced_requests=(t.requested > 0) & (f.requested == 0),
        new_fills=new, displaced_fills=lost, common_fills=kept,
        new_net=f.net.where(new, 0.), displaced_net=t.net.where(lost, 0.),
        common_delta=(f.net-t.net).where(kept, 0.),
        **{k+"_delta": f[k]-t[k] for k in COSTS},
    )).groupby(level="date").sum()
    daily = accounts.set_index("date").join(attrib).fillna(0)
    if not np.allclose(daily.new_net-daily.displaced_net+daily.common_delta,
                       daily.net_delta, rtol=0, atol=1e-7):
        raise ValueError("配对贡献不守恒")
    daily["delta_bp"] = daily.F-daily["T"]
    daily["other_account_rmb"] = daily.delta_bp*RMB_PER_BP-daily.net_delta
    return daily.reset_index()


def fingerprint(attempt):
    if (set(attempt) != SPEC or not re.fullmatch("[a-f0-9]{64}", attempt["source_sha"])
            or any(not isinstance(attempt[k], str) or not attempt[k].strip()
                   for k in SPEC-{"parameters"}) or not isinstance(attempt["parameters"], dict)):
        raise ValueError("试验身份不完整")
    raw = json.dumps(attempt, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def record(path: Path, lane, attempt, *, p=None, inherited_ids=()):
    """单写者，既有复现按主控签收的历史签名集合跳过。仅对本轮已知 p 值做 BH。"""
    if lane not in INHERITED or ((p is not None) != (lane == "factor")):
        raise ValueError("分账类型与检验不符")
    if p is not None and not 0 <= p <= 1:
        raise ValueError("非法 p")
    key = fingerprint(attempt)
    if path.exists():
        doc = json.loads(path.read_text(encoding="utf-8"))
    else:
        doc = {k: dict(inherited=n, count=n, attempts={}) for k, n in INHERITED.items()}
    for k, n in INHERITED.items():
        if doc[k]["inherited"] != n or doc[k]["count"] != n+len(doc[k]["attempts"]):
            raise ValueError("历史计数不一致")
    book = doc[lane]
    values = book["attempts"]
    if key in values:
        if values[key] != p or key in inherited_ids:
            raise ValueError("重放结果与试验身份冲突")
        return doc
    if key in inherited_ids:
        return doc
    values[key] = p
    book["count"] += 1
    if lane == "factor":
        keys = sorted(values)
        book["q"] = dict(zip(keys, benjamini_hochberg_fdr([values[k] for k in keys]).tolist()))
    _write_json_atomic(path, doc)
    if json.loads(path.read_text(encoding="utf-8")) != doc:
        raise IOError("试验回读不一致")
    return doc
