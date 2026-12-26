"""从双市事前面板生成双向事件。签收的原始时钟单独校验。"""
import numpy as np
import pandas as pd
import pyarrow.compute as pc

from research.t0_eval_fixture.execution import dev
from research.t0_track_b import panel_v4_schema as abi
from research.t0_wave3_joint_oof.data_loader import assert_no_post_entry_depth_leakage
from .sources import KEY, FACTORS
from .screen import _visible

KEYS = ["date", "code", "decision_at_ns", "slot_id", "trigger_kind"]
SNAP_CLOCK = "max_feature_available_at_ns"
L2_CLOCK = "max_l2_available_at_ns"
PARENT = "l2_pre60s_parent_order_net_buy_ratio"
SNAP = KEYS + [SNAP_CLOCK, "market_board", "state_flags", "pre_bid1", "pre_ask1",
               "pre_d10_bid_rmb", "pre_d10_ask_rmb", "snap_flow_signed_15s"]
L2 = KEYS + [L2_CLOCK, "valid_mask", PARENT]
GRID = np.array(abi.DECISION_CUTOFFS_NS_V2)
PROOF = ["code", "decision_ns", "trigger", "pre_event_ns", "source_received_ns",
         "pre_ask_cents", "pre_bid_cents"]
PREFIXES = ("60", "688", ("000", "001", "002", "003"), ("300", "301", "302"))


def _ordered(table, cols, day):
    assert_no_post_entry_depth_leakage(cols)
    table = table.select(cols)
    if not len(table) or any(table[k].null_count for k in KEYS):
        raise ValueError("缺少事件键")
    for col in ("date", "code"):
        table = table.set_column(table.column_names.index(col), col, pc.cast(table[col], "string"))
    df = table.to_pandas(use_threads=False)
    if not df.date.eq(day).all() or df.duplicated(["code", "decision_at_ns"]).any():
        raise ValueError("跨日或重复事件")
    if any(not pd.api.types.is_integer_dtype(df[k]) for k in cols
           if k.endswith("_ns") or k in ("trigger_kind", "slot_id", "state_flags", "market_board", "valid_mask")):
        raise ValueError("时钟与标志位须为整数")
    return df.sort_values(["code", "decision_at_ns"], ignore_index=True)


def _matching_clock(s, proof):
    """只对同事件、同盘口、同可用时刻的独立实收凭证放行。"""
    missing = pd.Series(pd.NA, dtype="Int64", index=s.index)
    if proof is None:
        return missing, missing, pd.Series(False, index=s.index), pd.Series("no_proof", index=s.index)
    p = proof[PROOF].rename(columns={"decision_ns": "decision_at_ns", "trigger": "trigger_kind"})
    p = p.loc[p.trigger_kind >= 0]
    keys = ["code", "decision_at_ns", "trigger_kind"]
    if p.isna().any().any() or any(not pd.api.types.is_integer_dtype(p[k]) for k in p if k != "code"):
        raise ValueError("实收证据须完整且时钟为整数")
    if p.duplicated(keys).any():
        raise ValueError("实收证据键重复")
    # 同一帧可以被多次引用。仅统计同一实收下已观察到的不同帧。
    by_r = ["code", "source_received_ns"]
    distinct = p.drop_duplicates(by_r+["pre_event_ns", "pre_ask_cents", "pre_bid_cents"])
    conflicts = distinct.loc[distinct.duplicated(by_r, keep=False), by_r].drop_duplicates()
    p = p.merge(conflicts.assign(conflict=True), on=by_r, how="left")
    m = s[keys].merge(p, how="left", on=keys, validate="one_to_one", sort=False)
    e, r = m.pre_event_ns, m.source_received_ns
    if ((r > s.decision_at_ns) | (e > r)).any():
        raise ValueError("实收证据越时")
    same_session = ((e >= abi.AM_OPEN_NS) & (s.decision_at_ns < abi.AM_CLOSE_NS)) | (e >= abi.PM_OPEN_NS)
    conflict = m.conflict.eq(True) & r.gt(0)
    prices = ((np.rint(s.pre_ask1*100) == m.pre_ask_cents)
              & (np.rint(s.pre_bid1*100) == m.pre_bid_cents))
    observed = (e > 0) & (e < r) & same_session
    reason = np.select([~observed, conflict, r.ne(s[SNAP_CLOCK]), ~prices],
                       ["no_frame", "same_r", "clock_mismatch", "price_mismatch"], "matched")
    return (e.where(observed).astype("Int64"), r.where(observed).astype("Int64"),
            conflict, pd.Series(reason, index=s.index))


def _concordance(depth, flow):
    # 同号取两者较小的绝对值，反向为零，缺观测保留空值。
    return np.sign(depth) * np.minimum(np.abs(depth), np.maximum(0., np.sign(depth)*flow))


def candidates(snap, l2, day, market, proof=None):
    s = _ordered(snap, SNAP, dev(day))
    l = _ordered(l2, L2, day)
    if not s[KEYS].equals(l[KEYS]):
        raise ValueError("快照与逐笔事件键不一致")
    if market not in ("XSHE", "XSHG") or not s.code.str.fullmatch("[0-9]{6}").all():
        raise ValueError("证券标识错误")
    for board, part in s.groupby("market_board"):
        if (board not in ((2, 3) if market == "XSHE" else (0, 1))
                or not part.code.str.startswith(PREFIXES[board]).all()):
            raise ValueError("市场与板块错配")
    t = s.decision_at_ns
    slot = np.maximum(0, np.searchsorted(GRID, t, side="right")-1)
    inside = t.between(abi.AM_WAKE_MIN_NS, abi.AM_WAKE_MAX_NS) | t.between(abi.PM_WAKE_MIN_NS, abi.PM_WAKE_MAX_V4_NS)
    if (not inside.all() or not s.slot_id.eq(slot).all() or not s.trigger_kind.between(0, 63).all()
            or not s.trigger_kind.eq(0).eq(t.isin(GRID)).all()):
        raise ValueError("决策时间、槽或触发类型错配")
    a, b = s[SNAP_CLOCK], l[L2_CLOCK]
    if (a > t).any() or (b > t).any():
        raise ValueError("未来特征")
    event, received, conflict, reason = _matching_clock(s, proof)
    state = s.state_flags & (abi.FLAG_BOOK_VALID | abi.FLAG_IS_ST | abi.FLAG_L1_HALTED)
    bid, ask = s.pre_d10_bid_rmb.astype(float), s.pre_d10_ask_rmb.astype(float)
    book = ((state == abi.FLAG_BOOK_VALID) & (a > 0) & (bid > 0) & (ask > 0)
            & np.isfinite(bid+ask) & (s.pre_bid1 > 0) & (s.pre_ask1 >= s.pre_bid1)
            & np.isfinite(s.pre_ask1))
    depth = ((bid-ask)/(bid+ask)).where(book)
    flow = s.snap_flow_signed_15s.where(np.isfinite(s.snap_flow_signed_15s) & book)
    parent = l[PARENT].where(l.valid_mask.eq(1) & (b > 0) & l[PARENT].between(-1, 1))
    trusted = parent if market == "XSHE" else pd.Series(np.nan, index=s.index)
    frame = pd.DataFrame(dict(
        date=day, exchange=market, code=s.code, board=s.market_board, decision_ns=t,
        slot_id=s.slot_id, trigger_kind=s.trigger_kind,
        event_id=np.where(t.eq(GRID[1]), "open", "v4_"+s.slot_id.astype(str)+"_"+s.trigger_kind.astype(str)),
        model_id="depth_flow_v1", pre_event_ns=event, observed_received_ns=received,
        same_r_conflict=conflict, clock_match=reason.eq("matched"), clock_status=reason,
        source_received_ns=pd.Series(pd.NA, index=s.index, dtype="Int64"),
        period=np.select([t < 600*abi.MINUTE_NS, t < abi.AM_CLOSE_NS, t < 875*abi.MINUTE_NS],
                         ["opening", "morning", "afternoon"], "tail"),
        feature_available_ns=a.where(a > 0).astype("Int64"),
        l2_available_upper_ns=b.where(b > 0).astype("Int64"),
        depth_bias=depth, signed_flow_15s=flow, l2_diagnostic=parent,
        parent_available_ns=np.maximum(a, b).where(book & trusted.notna()).astype("Int64"),
        x_depth_flow=_concordance(depth, flow),
        x_depth_parent=_concordance(depth, trusted),
    ))
    out = pd.concat([frame.assign(side="buy"), frame.assign(side="sell")], ignore_index=True)
    side = np.where(out.side.eq("buy"), 1, -1)
    out["strength"] = side * out.x_depth_flow
    out["candidate"] = out.strength.gt(0)
    # 单帧签收与最大可用时间均不能证明 15 秒窗口内每次输入及时且同 R 唯一。
    out["timely_proven"] = False
    out["request"] = out.candidate & out.timely_proven
    return out



def model_view(frame, w1=None):
    """生成模型接口的严格事前特征块。波动率与成熟标签由模型入口独立对齐。"""
    out = frame[KEY+["board", "source_received_ns", "feature_available_ns", "x_depth_flow"]].copy()
    r, a = out.source_received_ns, out.feature_available_ns
    if ((r > a) | (a > out.decision_ns)).any():
        raise ValueError("模型可见时钟错误")
    ok = frame.timely_proven & ((r > 0) & (r <= a) & (a <= out.decision_ns)).fillna(False) & out.x_depth_flow.notna()
    out.loc[~ok, ["x_depth_flow", "source_received_ns", "feature_available_ns"]] = pd.NA
    if w1 is not None:
        if not w1.date.isin(out.date.unique()).all():
            raise ValueError("旧因子跨日")
        old = w1.copy()
        old["side"] = old.side.map({1: "buy", -1: "sell"})
        if old.side.isna().any():
            raise ValueError("旧因子方向不明")
        for name in FACTORS:
            _visible(old, name)
            clocks = [name+"_received_ns", name+"_available_ns"]
            block = old[KEY+[name]+clocks].copy()
            block.loc[block[name].isna(), clocks] = pd.NA
            out = out.merge(block, on=KEY, how="left", validate="one_to_one")
            out.rename(columns={name: "x_"+name}, inplace=True)
            for c, dst in zip(clocks, ("source_received_ns", "feature_available_ns")):
                out[dst] = out[[dst, c]].max(axis=1).astype("Int64")
                out.drop(columns=c, inplace=True)
    return out
