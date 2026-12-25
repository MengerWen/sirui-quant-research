#!/usr/bin/env python3
"""wangly 独立全开发期研发线 A 实证脚本（严格 date <= 2025-09-30，零 Doris SQL，零证券代码出机）。

数据来源（全部走 sirui-server-wangly 本地环回 MinIO 原生 API + DevSealedCatalog 物理截断）：
1. published/t0fp-anchor/szse344-dev425-20261225/collection.json（425 日 344 列未缩放原始矩阵）
2. szse344-quotes-v3-20261104-01a1a0ce/collection.json（预过滤 <= 2025-09-30，四窗报价标签）
3. szse-full683-20261124/complete.json（预过滤 <= 2025-09-30，88 截点×4 通道，当日仅读 <= 09:35）
4. factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json（DorisL1 月频复权/停牌/成交额）
5. published/d4b-344-b0-predictions-20261207/morning-{b0,d4b-d-aware}.parquet（冻结参考锚点）

实验臂（严格同分母、同成熟度防火墙、纯中价板块去均值特质残差标签）：
- arm1_old344_baseline: 原始 344 列
- arm2_plus_unbind_calm_split: +双侧 F54 代数解绑(11 窗口状态) + F27/F54-F57 拆分 + 静默态零事件挽救
- arm3_plus_trait_surprise_20d: +严格因果(<= T-1)过去 20 日同槽股性(Trait)与当日惊奇度(Surprise)分解
- arm4_plus_full683_native: +SZSE-full683 原生 <=09:35/<=T-1 特征与 20 日股性/惊奇度增量
"""
from __future__ import annotations

import os

for _env_k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_env_k] = os.environ.get(_env_k, "2")
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import threading
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "因子" / "algobench" / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

pa.set_cpu_count(2)
pa.set_io_thread_count(4)

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes as assert_zero_codes_strict,
)
from research.t0_eval_fixture.experiment import WINDOW_ORDER, settle_quote_windows
from research.t0_eval_fixture.factor_factory import (
    accumulate_orthogonal_factor_sections,
    benjamini_hochberg_fdr,
    finalize_orthogonal_factor_batch,
)
from research.t0_eval_fixture.terrain import decode_l2
from research.t0_modular.contracts import (
    FEE_ROUNDTRIP_BP,
    INITIAL_EQUITY_RMB,
    assert_dev_max_date,
    assert_zero_security_codes as assert_zero_codes_contracts,
)
from research.t0_modular.m1_panel_clock import (
    STATE_CALM_VALID_ZERO,
    STATE_MISSING_OR_HALTED,
    STATE_VALID_NONZERO,
    separate_calm_zero_from_missing,
)
from research.t0_modular.m2_pure_prediction import (
    compute_newey_west_se,
    fit_group_weighted_ridge_multi,
)
from research.t0_modular.track_a_factor_factory import (
    _build_day_slices,
    _daily_zscore,
    build_f27_and_mechanism_splits,
    compute_causal_stock_slot_sigma_bp,
    decompose_trait_and_surprise,
    evaluate_coverage_curve_full,
    extract_full683_causal_features,
    unbind_dual_side_window_states,
)
from verify_guard_efficiency import CgroupMemorySampler

try:
    import zstandard as zstd
except ImportError as _exc:
    raise RuntimeError("需要 zstandard 包解析 full683 .jsonl.zst") from _exc

WANGLY_OUTPUT_ROOT = Path("/home/wangly/hdd-store/outputs/sirui")
SZSE344_COLL_REL = "published/t0fp-anchor/szse344-dev425-20261225/collection.json"
SZSE344_COLL_SHA = "08c7e93af49e89382656164209cb334c84df79d2d1c4f1e2439f86b3010b0024"
QUOTES_V3_COLL_REL = "szse344-quotes-v3-20261104-01a1a0ce/collection.json"
QUOTES_V3_COLL_SHA = "75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5"
FULL683_REL = "szse-full683-20261124/complete.json"
FULL683_SHA = "97db72f73ff37f85aeeab4c0bbc5403b742c358b7e6f2c3555463d0359732cbb"
L1_REL = "factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json"
L1_SHA = "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a"
D4B_DIR_REL = "published/d4b-344-b0-predictions-20261207"

OOF_START_DATE = "2024-07-01"
DECISION_0935_NS = (9 * 3600 + 35 * 60) * 1_000_000_000
HORIZONS: tuple[str, ...] = ("m10", "morning", "close")
PRIMARY_HORIZON = "morning"
NOTIONAL_PER_TRADE_RMB = 50_000.0
DEFAULT_COVERAGES: tuple[float, ...] = (0.01, 0.02, 0.05, 0.10, 0.15, 0.20)
SHARED_WINDOW_STATE_KEYS: tuple[str, ...] = (
    "f87", "f88", "f89", "f90", "f91", "f92", "f93", "f94", "f95", "f96", "f135",
)
TRAIT_CORE_SUBSTRINGS: tuple[str, ...] = (
    "f54_algo_union_strength__",
    "f55_algo_family_breadth__",
    "f26_aggburst_c__",
    "f27_childseq_c__",
    "f133_directional_taker_net__",
    "f131_maker_minus_taker__",
    "f132_refill_minus_withdrawal__",
    "f121_cancel_impact_signed_250ms__",
    "f04_fastcancel_1s_c__",
    "f37_complete_c__",
    "f41_reactive_c__",
    "f118_withdraw_spread_widening__",
)


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _parse_is_st(val: Any) -> bool:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return False
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if isinstance(val, (int, np.integer)):
        return int(val) == 1
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes")
    return False


class WanglyNativeMinIO:
    """线程隔离的 wangly 环回 MinIO 原生只读客户端（严禁走 S3FS 文件路径读取封存目录）。"""

    def __init__(self, root: Path = WANGLY_OUTPUT_ROOT) -> None:
        self.root = Path(root)
        self._tls = threading.local()

    def _reader(self) -> Any:
        r = getattr(self._tls, "reader", None)
        if r is None:
            from algobench.artifact_io import ObjectPublication

            pub = ObjectPublication.for_path(self.root / "probe")
            if pub is None:
                raise RuntimeError(f"未登记的对象存储根: {self.root}")
            r = pub._native_reader()
            self._tls.reader = r
        return r

    def get_bytes(
        self,
        rel_or_abs: str | Path,
        *,
        expected_sha256: str | None = None,
        max_bytes: int = 128 * 1024 * 1024,
    ) -> bytes:
        p = Path(rel_or_abs)
        if not p.is_absolute():
            p = self.root / p
        r = self._reader()
        key = r.key(p)
        with r.objects.request("GET", f"/{r.bucket}/{key}") as resp:
            if resp.status != 200:
                raise RuntimeError(f"MinIO GET 失败 status={resp.status} key={key}")
            cl_hdr = resp.headers.get("Content-Length")
            cl = int(cl_hdr) if cl_hdr else 0
            if cl > max_bytes:
                raise RuntimeError(f"MinIO 对象超过上限: {cl} > {max_bytes}")
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes or (cl > 0 and len(data) != cl):
                raise RuntimeError(f"MinIO 响应长度不符: got={len(data)} header={cl}")
        if expected_sha256 is not None:
            actual = _sha256_bytes(data)
            if actual != expected_sha256:
                raise RuntimeError(f"SHA-256 不匹配 ({key}): actual={actual} != expected={expected_sha256}")
        return data


def _round_sanitize(obj: Any) -> Any:
    """规范化浮点精度（<=5 位小数）与非有限值，避免小数位意外拼出 6 位数字并确保合法 JSON。"""
    if isinstance(obj, dict):
        return {str(k): _round_sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_round_sanitize(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer, int)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        fv = float(obj)
        if not math.isfinite(fv):
            return None
        return round(fv, 5)
    return obj


def _assert_dual_zero_security_codes(payload: Any, *, context: str) -> None:
    """双重零证券代码强校验（同时通过 contracts 与 dev_catalog 两个独立正则校验器）。"""
    assert_zero_codes_contracts(payload, context=context)
    assert_zero_codes_strict(payload, path="$")


def _select_dates(common_dev_dates: list[str], mode: str) -> list[str]:
    dev_dates = [d for d in sorted(common_dev_dates) if "2024-01-02" <= d <= DEV_MAX_DATE]
    assert_dev_max_date(dev_dates, max_allowed=DEV_MAX_DATE, context=f"select_dates_{mode}")
    if mode == "speed4d":
        picked = [d for d in dev_dates if d >= "2024-06-27"][:4]
        if len(picked) != 4:
            raise RuntimeError(f"speed4d 期望 4 日，实得 {len(picked)}")
        return picked
    if mode == "gate20d":
        # 20 个连续开发日（前 10 日预热训练，后 10 日 OOF 测试）
        pre = [d for d in dev_dates if d < OOF_START_DATE][-10:]
        post = [d for d in dev_dates if d >= OOF_START_DATE][:10]
        picked = sorted(pre + post)
        if len(picked) != 20:
            raise RuntimeError(f"gate20d 期望 20 日，实得 {len(picked)}")
        return picked
    return dev_dates


def _build_folds(dates: list[str], mode: str) -> list[tuple[str, int, int]]:
    """返回 (fold_label, te_lo, te_hi) 列表；每折训练集严格要求 day < te_lo 且 maturity < te_lo。"""
    n_d = len(dates)
    if mode == "speed4d":
        return [("speed4d_fold", 2, n_d)]
    if mode == "gate20d":
        return [("gate20d_fold", 10, n_d)]
    # 全开发期 15 个按自然月扩展的 OOF 折（2024-07 .. 2025-09，共 308 个交易日）
    by_month: dict[str, list[int]] = {}
    for i, d in enumerate(dates):
        if d >= OOF_START_DATE:
            by_month.setdefault(d[:7], []).append(i)
    folds: list[tuple[str, int, int]] = []
    for ym in sorted(by_month.keys()):
        idxs = by_month[ym]
        folds.append((ym, min(idxs), max(idxs) + 1))
    return folds


def _load_l1_reference_matrices(
    minio: WanglyNativeMinIO,
    cat: DevSealedCatalog,
    l1_manifest: Mapping[str, Any],
    dates: list[str],
    all_codes: list[str],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """加载严格 <= 2025-09 月度 DorisL1 日频参考表（复权因子、经济收盘、T-1 成交额、涨跌停、ST）。"""
    n_d, n_c = len(dates), len(all_codes)
    d_to_i = {d: i for i, d in enumerate(dates)}
    c_to_j = {c: j for j, c in enumerate(all_codes)}

    all_l1_days = sorted(str(d)[:10] for d in l1_manifest["days"] if str(d)[:10] <= DEV_MAX_DATE)
    first_pos = all_l1_days.index(dates[0])
    if first_pos <= 0:
        raise RuntimeError(f"L1 缺少首日 {dates[0]} 的前置交易日")
    prior_day_for_first = all_l1_days[first_pos - 1]
    wanted_months = {prior_day_for_first[:7], *(d[:7] for d in dates)}

    raw_close = np.full((n_d, n_c), np.nan, dtype=np.float64)
    raw_prev = np.full((n_d, n_c), np.nan, dtype=np.float64)
    lim_up = np.full((n_d, n_c), np.nan, dtype=np.float64)
    lim_dn = np.full((n_d, n_c), np.nan, dtype=np.float64)
    is_st = np.zeros((n_d, n_c), dtype=bool)
    turnover_by_day: dict[str, np.ndarray] = {}

    cols_req = ["date", "code", "market", "prev_close", "close", "limit_up", "limit_down", "total_turnover", "is_st"]
    for rec in l1_manifest["files"]:
        ym = str(rec["month"])
        if ym > DEV_MAX_DATE[:7] or ym not in wanted_months:
            continue
        raw_b = minio.get_bytes(rec["path"], expected_sha256=rec["sha256"])
        tbl = cat.read_parquet_bytes(
            raw_b,
            columns=cols_req,
            source_label=f"L1/{ym}.parquet",
            date_col="date",
        )
        ds_col = [str(x)[:10] for x in tbl["date"].to_pylist()]
        cs_col = [str(x).split(".", 1)[0].zfill(6) for x in tbl["code"].to_pylist()]
        mk_col = [str(x).lower() for x in tbl["market"].to_pylist()]
        pc_arr = tbl["prev_close"].to_numpy(zero_copy_only=False)
        cl_arr = tbl["close"].to_numpy(zero_copy_only=False)
        lu_arr = tbl["limit_up"].to_numpy(zero_copy_only=False)
        ld_arr = tbl["limit_down"].to_numpy(zero_copy_only=False)
        to_arr = tbl["total_turnover"].to_numpy(zero_copy_only=False)
        st_col = tbl["is_st"].to_pylist()

        for i in range(len(ds_col)):
            if mk_col[i] != "szse":
                continue
            ds = ds_col[i]
            if ds > DEV_MAX_DATE:
                raise RuntimeError(f"L1 越界日期: {ds}")
            j = c_to_j.get(cs_col[i])
            if j is None:
                continue
            tv = to_arr[i]
            if ds == prior_day_for_first or ds in d_to_i:
                arr_to = turnover_by_day.get(ds)
                if arr_to is None:
                    arr_to = np.zeros(n_c, dtype=np.float64)
                    turnover_by_day[ds] = arr_to
                if tv is not None and math.isfinite(float(tv)) and float(tv) >= 0.0:
                    arr_to[j] = float(tv)
            ti = d_to_i.get(ds)
            if ti is not None:
                if cl_arr[i] is not None and math.isfinite(float(cl_arr[i])):
                    raw_close[ti, j] = float(cl_arr[i])
                if pc_arr[i] is not None and math.isfinite(float(pc_arr[i])):
                    raw_prev[ti, j] = float(pc_arr[i])
                if lu_arr[i] is not None and math.isfinite(float(lu_arr[i])) and float(lu_arr[i]) > 0.0:
                    lim_up[ti, j] = float(lu_arr[i])
                if ld_arr[i] is not None and math.isfinite(float(ld_arr[i])) and float(ld_arr[i]) > 0.0:
                    lim_dn[ti, j] = float(ld_arr[i])
                is_st[ti, j] = _parse_is_st(st_col[i])

    # 累计复权因子（与 experiment.py::_load_l1_reference 一致）
    adj = np.full((n_d, n_c), np.nan, dtype=np.float64)
    econ_close = np.full((n_d, n_c), np.nan, dtype=np.float64)
    cur_adj = np.ones(n_c, dtype=np.float64)
    last_close = np.full(n_c, np.nan, dtype=np.float64)
    for t in range(n_d):
        obs = np.isfinite(raw_close[t]) & (raw_close[t] > 0.0)
        has_r = obs & np.isfinite(last_close) & (last_close > 0.0) & np.isfinite(raw_prev[t]) & (raw_prev[t] > 0.0)
        ratio = np.where(has_r, last_close / np.where(has_r, raw_prev[t], 1.0), 1.0)
        ratio = np.where(np.abs(ratio - 1.0) < 1e-6, 1.0, ratio)
        cur_adj = np.where(has_r, cur_adj * ratio, cur_adj)
        adj[t] = np.where(obs, cur_adj, np.nan)
        econ_close[t] = np.where(obs, raw_close[t] * cur_adj, np.nan)
        last_close = np.where(obs, raw_close[t], last_close)

    prev_days: list[str] = []
    for ds in dates:
        p_idx = all_l1_days.index(ds)
        prev_days.append(all_l1_days[p_idx - 1] if p_idx > 0 else prior_day_for_first)
    lag_amount = np.vstack([turnover_by_day.get(pd_s, np.zeros(n_c, dtype=np.float64)) for pd_s in prev_days])
    return adj, econ_close, lag_amount, lim_up, lim_dn, is_st


def _load_d4b_predictions(
    minio: WanglyNativeMinIO,
    cat: DevSealedCatalog,
    dates_set: set[str],
) -> dict[str, dict[tuple[str, str], float]]:
    """读取冻结参考 D4b / B0 上午折外预测（经 DevSealedCatalog 强校验 <= 2025-09-30）。"""
    out: dict[str, dict[tuple[str, str], float]] = {}
    val_doc = json.loads(minio.get_bytes(f"{D4B_DIR_REL}/validation.json"))
    expected_sha: dict[str, str] = {}
    for item in val_doc:
        nm = Path(str(item.get("path", ""))).name
        if nm and item.get("sha256"):
            expected_sha[nm] = str(item["sha256"])

    for arm_key, fname in (("ref_d4b_b0_frozen", "morning-b0.parquet"), ("ref_d4b_d_aware_frozen", "morning-d4b-d-aware.parquet")):
        raw_b = minio.get_bytes(f"{D4B_DIR_REL}/{fname}", expected_sha256=expected_sha.get(fname))
        tbl = cat.read_parquet_bytes(
            raw_b,
            columns=["date", "code", "score"],
            source_label=f"{D4B_DIR_REL}/{fname}",
            date_col="date",
        )
        ds_col = [str(x)[:10] for x in tbl["date"].to_pylist()]
        cs_col = [str(x).split(".", 1)[0].zfill(6) for x in tbl["code"].to_pylist()]
        sc_col = tbl["score"].to_numpy(zero_copy_only=False)
        mp: dict[tuple[str, str], float] = {}
        for d_s, c_s, s_v in zip(ds_col, cs_col, sc_col):
            if d_s in dates_set and s_v is not None and math.isfinite(float(s_v)):
                mp[(d_s, c_s)] = float(s_v)
        out[arm_key] = mp
    return out


def _find_dual_side_product_indices(col_names: Sequence[str]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for fk in SHARED_WINDOW_STATE_KEYS:
        tag = f"{fk}_algo_"
        bi = next((i for i, c in enumerate(col_names) if tag in c and "__side_buy__" in c), None)
        si = next((i for i, c in enumerate(col_names) if tag in c and "__side_sell__" in c), None)
        if bi is not None and si is not None:
            out[fk] = (bi, si)
    return out


def _identify_sparse_event_col_indices(col_names: Sequence[str]) -> list[int]:
    """识别可区分平静无事件合法零值的稀疏微观事件/相位/深度列。"""
    sparse_idx: list[int] = []
    for i, c in enumerate(col_names):
        if "__cph" in c or c.startswith("depth__dm"):
            sparse_idx.append(i)
            continue
        for fk in SHARED_WINDOW_STATE_KEYS:
            if f"{fk}_algo_" in c:
                sparse_idx.append(i)
                break
    return sparse_idx


def _save_arm_checkpoint(ckpt_dir: Path, arm_name: str, preds: np.ndarray, lgbm_preds: np.ndarray | None, meta: dict[str, Any]) -> None:
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        ckpt_dir / f"{arm_name}.npz",
        preds=preds.astype(np.float32),
        lgbm_preds=(np.empty((0,), dtype=np.float32) if lgbm_preds is None else lgbm_preds.astype(np.float32)),
    )
    (ckpt_dir / f"{arm_name}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_arm_checkpoint(ckpt_dir: Path, arm_name: str, expected_shape: tuple[int, int], expected_sig: str) -> tuple[np.ndarray, np.ndarray | None, dict[str, Any]] | None:
    jp = ckpt_dir / f"{arm_name}.json"
    npzp = ckpt_dir / f"{arm_name}.npz"
    if not (jp.is_file() and npzp.is_file()):
        return None
    meta = json.loads(jp.read_text(encoding="utf-8"))
    if meta.get("run_sig") != expected_sig or tuple(meta.get("preds_shape", ())) != expected_shape:
        return None
    with np.load(npzp) as zf:
        preds = zf["preds"].astype(np.float64)
        lp = zf["lgbm_preds"]
        lgbm_preds = None if lp.size == 0 else lp.astype(np.float64)
    return preds, lgbm_preds, meta


def _fit_predict_arm_folds(
    *,
    arm_name: str,
    x_mat: np.ndarray,
    y_resid_mat: np.ndarray,
    maturity_idx_mat: np.ndarray,
    eligible_mask: np.ndarray,
    prior_sigma_bp: np.ndarray,
    day_idx: np.ndarray,
    folds: list[tuple[str, int, int]],
    workers: int,
    threads_per_worker: int,
    include_lgbm: bool,
    alpha_base: float = 40.0,
) -> tuple[np.ndarray, np.ndarray | None, dict[str, Any]]:
    """按严格成熟度防火墙并行拟合组加权岭回归（三期限共享 Gram）及可选浅树 LGBM 残差校验。"""
    t0 = time.monotonic()
    n_rows = x_mat.shape[0]
    n_h = len(HORIZONS)
    oof_ridge_bp = np.full((n_rows, n_h), np.nan, dtype=np.float64)
    oof_lgbm_bp = np.full(n_rows, np.nan, dtype=np.float64) if include_lgbm else None

    sig_safe = np.maximum(5.0, np.nan_to_num(prior_sigma_bp, nan=50.0))
    y_z_all = np.clip(y_resid_mat / sig_safe[:, None], -6.0, 6.0)
    all_y_fin = np.all(np.isfinite(y_z_all), axis=1)
    max_mat_idx = np.max(maturity_idx_mat, axis=1)
    pri_h_i = HORIZONS.index(PRIMARY_HORIZON)
    lgbm_used = False

    def _run_fold(f_spec: tuple[str, int, int]) -> dict[str, Any]:
        nonlocal lgbm_used
        f_lbl, te_lo, te_hi = f_spec
        tr_idx = np.flatnonzero(eligible_mask & (day_idx < te_lo) & (max_mat_idx < te_lo) & all_y_fin)
        te_idx = np.flatnonzero(eligible_mask & (day_idx >= te_lo) & (day_idx < te_hi))
        if len(tr_idx) < 30 or len(te_idx) == 0:
            return {"label": f_lbl, "te_idx": te_idx, "n_train": int(len(tr_idx)), "pred_r": None, "pred_l": None, "n_clusters": 0}

        models = fit_group_weighted_ridge_multi(x_mat[tr_idx], y_z_all[tr_idx], alpha_base=alpha_base, chunk_rows=65_536)
        pred_r_z_te = np.column_stack([m.predict(x_mat[te_idx], chunk_rows=65_536) for m in models])
        pred_r_bp = pred_r_z_te * sig_safe[te_idx, None]

        pred_l_bp = None
        if include_lgbm and len(tr_idx) >= 500:
            try:
                import lightgbm as lgb

                pr_tr = models[pri_h_i].predict(x_mat[tr_idx], chunk_rows=65_536)
                resid_tr = np.nan_to_num(y_z_all[tr_idx, pri_h_i] - pr_tr, nan=0.0)
                reg = lgb.LGBMRegressor(
                    n_estimators=60,
                    learning_rate=0.05,
                    num_leaves=15,
                    min_child_samples=100,
                    subsample=0.8,
                    subsample_freq=1,
                    colsample_bytree=0.7,
                    max_bin=63,
                    n_jobs=max(1, int(threads_per_worker)),
                    verbose=-1,
                    random_state=42,
                )
                reg.fit(x_mat[tr_idx], resid_tr)
                p_lgb_te = reg.predict(x_mat[te_idx])
                pred_l_bp = (pred_r_z_te[:, pri_h_i] + 0.5 * p_lgb_te) * sig_safe[te_idx]
                lgbm_used = True
            except ImportError:
                pred_l_bp = None

        return {
            "label": f_lbl,
            "te_idx": te_idx,
            "n_train": int(len(tr_idx)),
            "pred_r": pred_r_bp,
            "pred_l": pred_l_bp,
            "n_clusters": int(models[0].n_clusters),
        }

    eff_w = max(1, min(int(workers), len(folds)))
    if eff_w == 1:
        fold_res = [_run_fold(f) for f in folds]
    else:
        with ThreadPoolExecutor(max_workers=eff_w) as pool:
            fold_res = list(pool.map(_run_fold, folds))

    n_train_total = 0
    clusters_last = 0
    for fr in fold_res:
        te_i = fr["te_idx"]
        n_train_total += fr["n_train"]
        if fr["pred_r"] is not None:
            oof_ridge_bp[te_i] = fr["pred_r"]
            clusters_last = fr["n_clusters"]
        if oof_lgbm_bp is not None and fr["pred_l"] is not None:
            oof_lgbm_bp[te_i] = fr["pred_l"]

    return oof_ridge_bp, oof_lgbm_bp, {
        "arm_name": arm_name,
        "n_features": int(x_mat.shape[1]),
        "n_folds": int(len(folds)),
        "last_fold_n_clusters": int(clusters_last),
        "total_fold_train_rows": int(n_train_total),
        "lgbm_residual_active": bool(lgbm_used),
        "fit_seconds": round(time.monotonic() - t0, 2),
    }


def _compute_paired_delta_summary(
    cand_daily: Mapping[str, np.ndarray],
    base_daily: Mapping[str, np.ndarray],
    eval_dates: list[str],
    *,
    hac_lag: int = 5,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    q_tags = sorted({_quarter_tag_str(d) for d in eval_dates})
    q_masks = {q: np.array([_quarter_tag_str(d) == q for d in eval_dates], dtype=bool) for q in q_tags}
    for cov_key in sorted(cand_daily.keys(), key=lambda s: float(s.rstrip("%"))):
        if cov_key not in base_daily:
            continue
        c = np.asarray(cand_daily[cov_key], dtype=np.float64)
        b = np.asarray(base_daily[cov_key], dtype=np.float64)
        diff = c - b
        mean_d = float(np.mean(diff))
        se_d = float(compute_newey_west_se(diff, max_lag=min(hac_lag, max(1, len(diff) - 1)))) if len(diff) >= 2 else float("nan")
        t_d = (mean_d / se_d) if (math.isfinite(se_d) and se_d > 0.0) else 0.0
        q_map = {q: float(np.mean(diff[q_masks[q]])) for q in q_tags}
        out[cov_key] = {
            "delta_daily_total_net_bp": round(mean_d, 5),
            "hac_se_bp": round(se_d, 5) if math.isfinite(se_d) else None,
            "hac_t_stat": round(t_d, 4),
            "ci95_low_bp": round(mean_d - 1.96 * se_d, 5) if math.isfinite(se_d) else None,
            "ci95_high_bp": round(mean_d + 1.96 * se_d, 5) if math.isfinite(se_d) else None,
            "positive_quarters": int(sum(1 for v in q_map.values() if v > 0.0)),
            "total_quarters": int(len(q_tags)),
            "quarter_signs": " / ".join(f"{q}:{'+' if v > 0 else ('-' if v < 0 else '0')}" for q, v in q_map.items()),
        }
    return out


def _quarter_tag_str(date_str: str) -> str:
    return f"{date_str[:4]}Q{(int(date_str[5:7]) - 1) // 3 + 1}"


def _build_two_sided_direction_metrics(
    scores: np.ndarray,
    y_resid_mat_pri: np.ndarray,
    y_raw_mat_pri: np.ndarray,
    cost_buy: np.ndarray,
    cost_sell: np.ndarray,
    day_idx: np.ndarray,
    dates: list[str],
    *,
    coverages: Sequence[float] = DEFAULT_COVERAGES,
) -> tuple[list[dict[str, Any]], dict[str, np.ndarray], dict[str, Any]]:
    """按 |score| 排序（正分买先、负分卖先），在同分母上评估双向联合覆盖率收益曲线。"""
    s = np.asarray(scores, dtype=np.float64)
    is_buy = s >= 0.0
    abs_s = np.abs(s)
    g_res = np.where(is_buy, y_resid_mat_pri, -y_resid_mat_pri)
    g_raw = np.where(is_buy, y_raw_mat_pri, -y_raw_mat_pri)
    c_dir = np.where(is_buy, cost_buy, cost_sell)
    return evaluate_coverage_curve_full(
        abs_s,
        g_res,
        g_raw,
        c_dir,
        day_idx,
        dates,
        coverages=coverages,
        equity_rmb=INITIAL_EQUITY_RMB,
        notional_per_trade_rmb=NOTIONAL_PER_TRADE_RMB,
        side_sign=1.0,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("speed4d", "gate20d", "full425d"), required=True)
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--checkpoint-dir", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--threads-per-worker", type=int, default=2)
    parser.add_argument("--include-lgbm-check", dest="include_lgbm", action="store_true", default=True)
    parser.add_argument("--no-lgbm-check", dest="include_lgbm", action="store_false")
    args = parser.parse_args()

    if args.workers < 1 or args.threads_per_worker < 1 or args.workers * args.threads_per_worker > 16:
        raise ValueError(f"并发配额越界: workers={args.workers} × threads={args.threads_per_worker} > 16")

    t_start = time.monotonic()
    mem_sampler = CgroupMemorySampler(interval_s=0.5).start()
    mem_sampler.set_phase("load_attach")

    minio = WanglyNativeMinIO(WANGLY_OUTPUT_ROOT)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    # 1. 校验 4 个本地原生清单 SHA-256 并在打开任何分片前硬过滤 date <= 2025-09-30
    sz344_doc = json.loads(minio.get_bytes(SZSE344_COLL_REL, expected_sha256=SZSE344_COLL_SHA))
    q_doc = json.loads(minio.get_bytes(QUOTES_V3_COLL_REL, expected_sha256=QUOTES_V3_COLL_SHA))
    f683_doc = json.loads(minio.get_bytes(FULL683_REL, expected_sha256=FULL683_SHA))
    l1_doc = json.loads(minio.get_bytes(L1_REL, expected_sha256=L1_SHA))

    sz_dates_all = [str(d)[:10] for d in sz344_doc["dates"]]
    q_days_all = [r for r in q_doc["days"]]
    f683_acc_all = f683_doc["accepted"]
    l1_days_all = [str(d)[:10] for d in l1_doc["days"]]

    sz_dates_dev = sorted(d for d in sz_dates_all if d <= DEV_MAX_DATE)
    q_dev_map = {str(r["date"])[:10]: r for r in q_days_all if str(r["date"])[:10] <= DEV_MAX_DATE}
    f683_dev_map = {str(d)[:10]: v for d, v in f683_acc_all.items() if str(d)[:10] <= DEV_MAX_DATE}
    l1_dev_set = {d for d in l1_days_all if d <= DEV_MAX_DATE}

    firewall_audit = {
        "max_date_limit": DEV_MAX_DATE,
        "database_queries": 0,
        "manifest_sha256": {
            "szse344_dev425": SZSE344_COLL_SHA,
            "quotes_v3": QUOTES_V3_COLL_SHA,
            "full683": FULL683_SHA,
            "doris_l1": L1_SHA,
        },
        "preopen_excluded_post_dev_days": {
            "szse344_dev425": int(len(sz_dates_all) - len(sz_dates_dev)),
            "quotes_v3": int(len(q_days_all) - len(q_dev_map)),
            "full683": int(len(f683_acc_all) - len(f683_dev_map)),
            "doris_l1": int(len(l1_days_all) - len(l1_dev_set)),
        },
    }

    common_dev = sorted(set(sz_dates_dev) & set(q_dev_map) & set(f683_dev_map) & l1_dev_set)
    dates = _select_dates(common_dev, args.mode)
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context="selected_dates")
    folds = _build_folds(dates, args.mode)
    legacy_cols = [str(c) for c in sz344_doc["columns"]]
    if len(legacy_cols) != 344:
        raise RuntimeError(f"SZSE344 列数异常: {len(legacy_cols)}")

    print(
        f"[INIT] mode={args.mode} dates={len(dates)} ({dates[0]}..{dates[-1]}) "
        f"folds={len(folds)} workers={args.workers}x{args.threads_per_worker} lgbm={args.include_lgbm}",
        flush=True,
    )

    # 2. 并行拉取每日 SZSE-344、quotes-v3 与 full683（当日仅保留 cutoffs[0..5]，14:30/15:00 仅存供 T+1 读取）
    t_io = time.monotonic()
    w_cols = [
        "code", "window", "window_seconds", "uncovered_seconds", "both_missing_seconds",
        "crossed_count", "no_bid_seconds", "no_ask_seconds", "bid_qty_mean", "ask_qty_mean",
        "bid_mean", "ask_mean",
    ]
    h_cols = ["code", "halted", "missing_reference"]
    win_to_idx = {w: k for k, w in enumerate(WINDOW_ORDER)}

    def _fetch_one_day(d_s: str) -> dict[str, Any]:
        # a. SZSE-344 shard
        rel_344 = f"published/t0fp-anchor/szse344-dev425-20261225/{sz344_doc['day_to_rel_shard_path'][d_s]}"
        exp_344 = sz344_doc["day_to_sha256"][d_s]
        b_344 = minio.get_bytes(rel_344, expected_sha256=exp_344)
        t_344 = cat.read_parquet_bytes(
            b_344, columns=["code", *legacy_cols], partition_date=d_s, source_label=f"sz344/{d_s}", date_col="date"
        )
        codes = [str(c).split(".", 1)[0].zfill(6) for c in t_344["code"].to_pylist()]
        x344 = np.column_stack(
            [t_344[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in legacy_cols]
        )
        del t_344, b_344

        # b. quotes-v3 windows + m10/morning/close halted flags
        q_art = q_dev_map[d_s]["artifacts"]
        b_win = minio.get_bytes(q_art["windows"]["path"], expected_sha256=q_art["windows"]["sha256"])
        t_win = cat.read_parquet_bytes(b_win, columns=w_cols, partition_date=d_s, source_label=f"qwin/{d_s}")
        del b_win
        h_maps: dict[str, dict[str, tuple[bool, bool]]] = {}
        for h_nm in HORIZONS:
            bh = minio.get_bytes(q_art[h_nm]["path"], expected_sha256=q_art[h_nm]["sha256"])
            th = cat.read_parquet_bytes(bh, columns=h_cols, partition_date=d_s, source_label=f"q{h_nm}/{d_s}")
            del bh
            hc = [str(c).split(".", 1)[0].zfill(6) for c in th["code"].to_pylist()]
            hh = th["halted"].to_pylist()
            hm = th["missing_reference"].to_pylist()
            h_maps[h_nm] = {
                c: (True if (hv is None or bool(hv)) else False, True if (mv is None or bool(mv)) else False)
                for c, hv, mv in zip(hc, hh, hm)
            }
            del th

        # c. full683 .jsonl.zst
        f_rec = f683_dev_map[d_s]
        p_l2 = Path(f_rec["root"]) / "daily" / f"{d_s}.jsonl.zst"
        b_l2_z = minio.get_bytes(p_l2, expected_sha256=f_rec["result_sha256"])
        with zstd.ZstdDecompressor().stream_reader(b_l2_z) as st:
            raw_l2 = st.read(16 * 1024 * 1024 + 1)
        if len(raw_l2) > 16 * 1024 * 1024:
            raise RuntimeError(f"full683 解压超限: {d_s}")
        hdr_line, pay_line = raw_l2.splitlines()[:2]
        hdr = json.loads(hdr_line)
        pay = json.loads(pay_line)
        cutoffs = tuple(str(x) for x in hdr["cutoffs"])
        if cutoffs[:6] != ("09:30", "09:31", "09:32", "09:33", "09:34", "09:35"):
            raise RuntimeError(f"full683 cutoffs 异常: {cutoffs[:6]}")
        i_1430 = cutoffs.index("14:30")
        i_1500 = cutoffs.index("15:00")
        obs_map: dict[str, list[list[int]]] = {}
        for row in pay["stocks"]:
            if row["status"] == "observed":
                obs_map[str(row["code"]).split(".", 1)[0].zfill(6)] = row["counts"]

        m_n = len(codes)
        c_early = np.full((m_n, 6, 4), np.nan, dtype=np.float32)
        c_tail = np.full((m_n, 2, 4), np.nan, dtype=np.float32)
        f683_obs = np.zeros(m_n, dtype=bool)
        for ri, cs in enumerate(codes):
            cnts = obs_map.get(cs)
            if cnts is not None:
                f683_obs[ri] = True
                arr_c = np.asarray(cnts, dtype=np.float32)
                c_early[ri] = arr_c[:6, :]
                c_tail[ri, 0, :] = arr_c[i_1430, :]
                c_tail[ri, 1, :] = arr_c[i_1500, :]
        del b_l2_z, raw_l2, pay

        # 将 windows 压成紧凑 dict 供后续统一构造报价矩阵
        w_dict = {col: t_win[col].to_numpy(zero_copy_only=False) for col in w_cols}
        w_dict["code"] = [str(c).split(".", 1)[0].zfill(6) for c in t_win["code"].to_pylist()]
        w_dict["window"] = [str(w) for w in t_win["window"].to_pylist()]
        del t_win
        return {
            "date": d_s,
            "codes": codes,
            "x344": x344,
            "w_dict": w_dict,
            "h_maps": h_maps,
            "c_early": c_early,
            "c_tail": c_tail,
            "f683_obs": f683_obs,
            "cutoffs": cutoffs,
        }

    day_packets: list[dict[str, Any]] = []
    io_workers = max(2, min(8, args.workers))
    with ThreadPoolExecutor(max_workers=io_workers) as pool:
        for pkt in pool.map(_fetch_one_day, dates):
            day_packets.append(pkt)
    io_load_s = round(time.monotonic() - t_io, 2)
    print(f"[IO] loaded {len(day_packets)} days in {io_load_s}s", flush=True)

    # 3. 组装全局索引、L1 参考矩阵、四窗无幸存者偏差报价标签
    all_codes = sorted({c for pkt in day_packets for c in pkt["codes"]})
    code_to_j = {c: j for j, c in enumerate(all_codes)}
    n_days, n_codes = len(dates), len(all_codes)
    board_code_is_300 = np.array([c.startswith(("300", "301", "302")) for c in all_codes], dtype=bool)

    adj, econ_close, lag_amount, _lim_up, _lim_dn, is_st_mat = _load_l1_reference_matrices(
        minio, cat, l1_doc, dates, all_codes
    )

    bid_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    ask_px = np.full((n_days, n_codes, 4), np.nan, dtype=np.float64)
    bid_ok = np.zeros((n_days, n_codes, 4), dtype=bool)
    ask_ok = np.zeros((n_days, n_codes, 4), dtype=bool)
    entry_has_feed_day: list[np.ndarray] = []

    row_counts = [len(pkt["codes"]) for pkt in day_packets]
    total_rows = int(sum(row_counts))
    day_idx = np.empty(total_rows, dtype=np.int64)
    code_idx = np.empty(total_rows, dtype=np.int64)
    board_id = np.empty(total_rows, dtype=np.int64)
    is_halted_row = np.zeros(total_rows, dtype=bool)
    has_feed_row = np.zeros(total_rows, dtype=bool)
    f683_obs_row = np.zeros(total_rows, dtype=bool)

    for t, pkt in enumerate(day_packets):
        wd = pkt["w_dict"]
        hm_m = pkt["h_maps"][PRIMARY_HORIZON]
        entry_seen: dict[str, bool] = {}
        w_codes = wd["code"]
        w_wins = wd["window"]
        dur = np.asarray(wd["window_seconds"], dtype=np.float64)
        uncov = np.asarray(wd["uncovered_seconds"], dtype=np.float64)
        bmiss = np.asarray(wd["both_missing_seconds"], dtype=np.float64)
        cross = np.asarray(wd["crossed_count"], dtype=np.float64)
        nb = np.asarray(wd["no_bid_seconds"], dtype=np.float64)
        na = np.asarray(wd["no_ask_seconds"], dtype=np.float64)
        bq = np.asarray(wd["bid_qty_mean"], dtype=np.float64)
        aq = np.asarray(wd["ask_qty_mean"], dtype=np.float64)
        bm = np.asarray(wd["bid_mean"], dtype=np.float64)
        am = np.asarray(wd["ask_mean"], dtype=np.float64)

        for i in range(len(w_codes)):
            cs = w_codes[i]
            j = code_to_j.get(cs)
            if j is None:
                continue
            wi = win_to_idx[w_wins[i]]
            halted_v, miss_ref_v = hm_m.get(cs, (True, True))
            act_v = (not halted_v) and (not miss_ref_v)
            base_ok = (
                act_v
                and math.isfinite(dur[i]) and dur[i] > 0.0
                and uncov[i] == 0.0
                and bmiss[i] == 0.0
                and cross[i] == 0.0
            )
            bg = base_ok and nb[i] < dur[i] and bq[i] > 0.0 and math.isfinite(bm[i]) and bm[i] > 0.0
            ag = base_ok and na[i] < dur[i] and aq[i] > 0.0 and math.isfinite(am[i]) and am[i] > 0.0
            bid_px[t, j, wi] = bm[i]
            ask_px[t, j, wi] = am[i]
            bid_ok[t, j, wi] = bg
            ask_ok[t, j, wi] = ag
            if wi == 0:
                entry_seen[cs] = act_v and (bmiss[i] < dur[i])
        entry_has_feed_day.append(np.array([entry_seen.get(cs, False) for cs in pkt["codes"]], dtype=bool))
        pkt["w_dict"] = {}
        pkt["h_maps"] = {}

    d_to_i = {d: i for i, d in enumerate(dates)}
    label_frames_by_h: dict[str, dict[str, Any]] = {}
    for h_nm in HORIZONS:
        label_frames_by_h[h_nm] = settle_quote_windows(
            dates, all_codes, bid_px, ask_px, bid_ok, ask_ok, adj, econ_close, lag_amount, horizon=h_nm
        )
    del bid_px, ask_px, bid_ok, ask_ok, adj, econ_close

    # 压平元数组 + 提取三期限标签
    y_raw_mat = np.full((total_rows, len(HORIZONS)), np.nan, dtype=np.float64)
    y_resid_mat = np.full((total_rows, len(HORIZONS)), np.nan, dtype=np.float64)
    cost_buy_mat = np.full((total_rows, len(HORIZONS)), np.nan, dtype=np.float64)
    cost_sell_mat = np.full((total_rows, len(HORIZONS)), np.nan, dtype=np.float64)
    maturity_idx_mat = np.full((total_rows, len(HORIZONS)), n_days + 10, dtype=np.int64)
    elig_mat = np.zeros((total_rows, len(HORIZONS)), dtype=bool)
    f5_buy_pri = np.zeros(total_rows, dtype=bool)
    f5_sell_pri = np.zeros(total_rows, dtype=bool)
    lag_amt_row = np.zeros(total_rows, dtype=np.float64)
    is_st_row = np.zeros(total_rows, dtype=bool)
    half_spread_pri_row = np.full(total_rows, np.nan, dtype=np.float64)
    raw_x344 = np.empty((total_rows, 344), dtype=np.float32)
    c_early_all = np.empty((total_rows, 6, 4), dtype=np.float32)
    c_tail_all = np.empty((total_rows, 2, 4), dtype=np.float32)

    cur = 0
    for t, pkt in enumerate(day_packets):
        d_s = pkt["date"]
        codes = pkt["codes"]
        m_n = len(codes)
        sl = slice(cur, cur + m_n)
        js = np.array([code_to_j[c] for c in codes], dtype=np.int64)
        day_idx[sl] = t
        code_idx[sl] = js
        board_id[sl] = np.where(board_code_is_300[js], 3, 2)  # 3=创业板(20%), 2=深主板(10%)
        f683_obs_row[sl] = pkt["f683_obs"]
        has_feed_row[sl] = entry_has_feed_day[t] & pkt["f683_obs"]
        is_halted_row[sl] = (~entry_has_feed_day[t])
        lag_amt_row[sl] = lag_amount[t, js]
        is_st_row[sl] = is_st_mat[t, js]
        raw_x344[sl] = pkt["x344"]
        c_early_all[sl] = pkt["c_early"]
        c_tail_all[sl] = pkt["c_tail"]

        for hi, h_nm in enumerate(HORIZONS):
            fr = label_frames_by_h[h_nm][d_s]
            # fr 行序严格对应 all_codes -> 直接按 js 索引
            el = fr["eligible"].to_numpy(dtype=bool)[js]
            gb = fr["gross_buy_bp"].to_numpy(dtype=np.float64)[js]
            gs = fr["gross_sell_bp"].to_numpy(dtype=np.float64)[js]
            sp_b = fr["spread_buy_bp"].to_numpy(dtype=np.float64)[js]
            sp_s = fr["spread_sell_bp"].to_numpy(dtype=np.float64)[js]
            mat_s = fr["maturity"].to_numpy(dtype=object)[js]
            y_mid = 0.5 * (gb - gs)
            elig_mat[sl, hi] = el
            y_raw_mat[sl, hi] = np.where(el, y_mid, np.nan)
            cost_buy_mat[sl, hi] = np.where(el, FEE_ROUNDTRIP_BP + sp_b, np.nan)
            cost_sell_mat[sl, hi] = np.where(el, FEE_ROUNDTRIP_BP + sp_s, np.nan)
            maturity_idx_mat[sl, hi] = np.array(
                [d_to_i.get(str(ms)[:10], n_days + 10) for ms in mat_s], dtype=np.int64
            )
            if h_nm == PRIMARY_HORIZON:
                f5_buy_pri[sl] = fr["f5_buy"].to_numpy(dtype=bool)[js]
                f5_sell_pri[sl] = fr["f5_sell"].to_numpy(dtype=bool)[js]
                half_spread_pri_row[sl] = np.where(el, 0.5 * sp_b, np.nan)

        pkt["x344"] = None
        pkt["c_early"] = None
        pkt["c_tail"] = None
        cur += m_n
    cutoffs_ref = day_packets[0]["cutoffs"]
    day_packets.clear()
    label_frames_by_h.clear()
    del lag_amount, is_st_mat
    gc.collect()

    # 严格同分母合格集（所有期限均双边有效入场报价 & 非未知 ST）
    eligible_common = np.all(elig_mat, axis=1) & np.all(np.isfinite(y_raw_mat), axis=1) & np.all(np.isfinite(cost_buy_mat), axis=1) & np.all(np.isfinite(cost_sell_mat), axis=1)

    # 纯中价特质残差标签：逐日扣除 (date, board_id) 截面均值（隔离 10% 深主板 vs 20% 创业板）
    _uniq_d, day_slices = _build_day_slices(day_idx)
    for hi in range(len(HORIZONS)):
        for sl in day_slices:
            for bid_val in (2, 3):
                m = sl[eligible_common[sl] & (board_id[sl] == bid_val)]
                if len(m) > 0:
                    mu_b = float(np.mean(y_raw_mat[m, hi]))
                    y_resid_mat[m, hi] = y_raw_mat[m, hi] - mu_b

    # 严格因果 (< T) 个股同槽先验波动率（基于主期限纯残差收益）
    pri_h_i = HORIZONS.index(PRIMARY_HORIZON)
    prior_sigma_bp = compute_causal_stock_slot_sigma_bp(
        y_resid_mat[:, pri_h_i],
        day_idx,
        code_idx,
        np.zeros(total_rows, dtype=np.int64),
        board_id,
        lookback_days=20,
        shrink_k=5.0,
    )

    # 4. 在未改动的原始 344 矩阵上计算：代数解绑、F27/家族/微结构拆分、20日股性/惊奇度、full683 因果特征
    mem_sampler.record_post_attach("post_raw_load")
    prod_idx_map = _find_dual_side_product_indices(legacy_cols)
    f54_bi = next(i for i, c in enumerate(legacy_cols) if "f54_algo_union_strength__" in c and "__side_buy__" in c)
    f54_si = next(i for i, c in enumerate(legacy_cols) if "f54_algo_union_strength__" in c and "__side_sell__" in c)
    prod_pairs = {fk: (raw_x344[:, bi], raw_x344[:, si]) for fk, (bi, si) in prod_idx_map.items()}
    unbind_res = unbind_dual_side_window_states(
        raw_x344[:, f54_bi], raw_x344[:, f54_si], prod_pairs, eps=1e-6, rtol=1e-3, atol=1e-4
    )
    mech_res = build_f27_and_mechanism_splits(raw_x344, legacy_cols, day_idx=day_idx)

    # 静默态零事件统计（仅统计审计，先保留 raw_x344 原始态跑完 arm1，再原地挽救供 arm2/3/4 使用！）
    sparse_col_idx = _identify_sparse_event_col_indices(legacy_cols)
    raw_wstate_idx = [i for i, c in enumerate(legacy_cols) if any(f"{fk}_algo_" in c for fk in SHARED_WINDOW_STATE_KEYS)]
    raw_cph_idx = [i for i, c in enumerate(legacy_cols) if "__cph" in c]
    raw_dm_idx = [i for i, c in enumerate(legacy_cols) if c.startswith("depth__dm")]
    bad_row_mask = is_halted_row | (~has_feed_row)
    wstate_mat_raw = raw_x344[:, raw_wstate_idx]
    calm_wstate_active_cnt = np.sum(np.isfinite(wstate_mat_raw), axis=1).astype(np.float32)
    calm_cph_active_cnt = np.sum(np.isfinite(raw_x344[:, raw_cph_idx]), axis=1).astype(np.float32)
    calm_valid_zero_frac_row = np.where(
        ~bad_row_mask,
        np.mean((~np.isfinite(raw_x344[:, sparse_col_idx])) | (raw_x344[:, sparse_col_idx] == 0.0), axis=1),
        np.nan,
    ).astype(np.float32)
    calm_summary_mat = np.column_stack([calm_valid_zero_frac_row, calm_wstate_active_cnt, calm_cph_active_cnt]).astype(np.float32)
    calm_summary_names = ("calm_valid_zero_frac_row", "calm_wstate_active_cnt", "calm_cph_active_cnt")

    # Arm 3：严格因果(<= T-1)过去 20 日同槽股性(Trait)与当日惊奇度(Surprise)分解
    zeros_slot = np.zeros(total_rows, dtype=np.int64)
    ts_cols: list[np.ndarray] = []
    ts_names: list[str] = []
    # 对 12 组买卖核心老列 + 解绑核心状态 + F27/家族关键拆分做 20 日分解
    ts_sources: list[tuple[str, np.ndarray]] = []
    for sub in TRAIT_CORE_SUBSTRINGS:
        for side_tag, s_short in (("__side_buy__", "buy"), ("__side_sell__", "sell")):
            hit = next((i for i, c in enumerate(legacy_cols) if sub in c and side_tag in c), None)
            if hit is not None:
                short = sub.split("_", 1)[0] + f"_{s_short}"
                ts_sources.append((short, raw_x344[:, hit].astype(np.float64)))
    for j, nm in enumerate(unbind_res.names):
        if nm in ("unbound__z_f91", "unbound__z_f92", "unbound__z_f95", "unbound__z_f96"):
            ts_sources.append((nm.replace("unbound__", ""), unbind_res.features[:, j].astype(np.float64)))
    for j, nm in enumerate(mech_res.names):
        if nm in ("f27_asym_buy_minus_sell", "f54_asym_buy_minus_sell", "dir_taker_sweep_minus_maker", "dir_cancel_phase_impact"):
            ts_sources.append((nm, mech_res.features[:, j].astype(np.float64)))

    for s_nm, raw_vec in ts_sources:
        z_vec = _daily_zscore(raw_vec, day_slices)
        tr_v, sur_v = decompose_trait_and_surprise(
            z_vec, day_idx, code_idx, zeros_slot, lookback_days=20, min_hist_days=5
        )
        ts_cols.append(tr_v.astype(np.float32))
        ts_names.append(f"trait20__{s_nm}")
        ts_cols.append(sur_v.astype(np.float32))
        ts_names.append(f"sur20__{s_nm}")
    trait_sur_mat = np.column_stack(ts_cols) if ts_cols else np.empty((total_rows, 0), dtype=np.float32)

    # Arm 4：SZSE-full683 严格 <=09:35 / <=T-1 特征与 20 日股性/惊奇度 + F27 市场量能同步项
    f683_res = extract_full683_causal_features(
        c_early_all, c_tail_all, day_idx, code_idx, cutoffs_ref, lookback_days=20, min_hist_days=5
    )
    del c_early_all, c_tail_all
    gc.collect()
    sync_idx = f683_res.names.index("f683_mkt_vol_sync_proxy")
    f683_sync = f683_res.features[:, sync_idx].astype(np.float64)
    f27_bi = next(i for i, c in enumerate(legacy_cols) if "f27_childseq_c__" in c and "__side_buy__" in c)
    f27_si = next(i for i, c in enumerate(legacy_cols) if "f27_childseq_c__" in c and "__side_sell__" in c)
    f27_sync_buy = (raw_x344[:, f27_bi].astype(np.float64) * np.clip(f683_sync + 1.0, 0.0, 3.0)).astype(np.float32)
    f27_sync_sell = (raw_x344[:, f27_si].astype(np.float64) * np.clip(f683_sync + 1.0, 0.0, 3.0)).astype(np.float32)
    f683_ext_mat = np.column_stack([f683_res.features, f27_sync_buy, f27_sync_sell]).astype(np.float32)
    f683_ext_names = (*f683_res.names, "f27_mkt_vol_sync_f683_buy", "f27_mkt_vol_sync_f683_sell")

    # 5. 单块预分配特征矩阵 x_buf（先用原始 344 跑 Arm 1，再原地执行静默态挽救跑 Arm 2/3/4）
    n_arm1 = 344
    n_arm2_extra = unbind_res.features.shape[1] + mech_res.features.shape[1] + calm_summary_mat.shape[1]
    n_arm2 = n_arm1 + n_arm2_extra
    n_arm3 = n_arm2 + trait_sur_mat.shape[1]
    n_arm4 = n_arm3 + f683_ext_mat.shape[1]
    x_buf = np.empty((total_rows, n_arm4), dtype=np.float32)
    x_buf[:, :n_arm1] = raw_x344
    del raw_x344
    pos = n_arm1
    x_buf[:, pos : pos + unbind_res.features.shape[1]] = unbind_res.features
    pos += unbind_res.features.shape[1]
    x_buf[:, pos : pos + mech_res.features.shape[1]] = mech_res.features
    pos += mech_res.features.shape[1]
    x_buf[:, pos : pos + calm_summary_mat.shape[1]] = calm_summary_mat
    pos += calm_summary_mat.shape[1]
    assert pos == n_arm2
    x_buf[:, pos : pos + trait_sur_mat.shape[1]] = trait_sur_mat
    pos += trait_sur_mat.shape[1]
    assert pos == n_arm3
    x_buf[:, pos : pos + f683_ext_mat.shape[1]] = f683_ext_mat
    pos += f683_ext_mat.shape[1]
    assert pos == n_arm4

    arm2_extra_names = (*unbind_res.names, *mech_res.names, *calm_summary_names)
    arm3_extra_names = tuple(ts_names)
    arm4_extra_names = f683_ext_names
    unbind_audit = unbind_res.audit
    mech_meta = mech_res.metadata
    f683_meta = f683_res.metadata
    del unbind_res, mech_res, f683_res, calm_summary_mat, trait_sur_mat, f683_ext_mat
    gc.collect()

    print(
        f"[BUFFER] rows={total_rows} cols=(arm1={n_arm1}, arm2={n_arm2}, arm3={n_arm3}, arm4={n_arm4}) "
        f"buf_gib={x_buf.nbytes / (1024**3):.2f}",
        flush=True,
    )

    run_sig = _sha256_bytes(
        f"{args.mode}|{len(dates)}|{dates[0]}|{dates[-1]}|{total_rows}|{n_arm4}|{args.include_lgbm}|v1".encode("utf-8")
    )[:16]
    mem_sampler.set_phase("fold_fit")
    arm_fit_audits: dict[str, Any] = {}
    arm_preds_ridge: dict[str, np.ndarray] = {}
    arm_preds_lgbm: dict[str, np.ndarray | None] = {}

    def _run_or_resume_arm(arm_name: str, n_cols: int) -> None:
        if args.checkpoint_dir is not None:
            hit = _load_arm_checkpoint(args.checkpoint_dir, arm_name, (total_rows, len(HORIZONS)), run_sig)
            if hit is not None:
                pr, pl, meta = hit
                arm_preds_ridge[arm_name] = pr
                arm_preds_lgbm[arm_name] = pl
                arm_fit_audits[arm_name] = {**meta, "resumed": True}
                print(f"[RESUME] {arm_name} loaded from checkpoint", flush=True)
                return
        pr, pl, meta = _fit_predict_arm_folds(
            arm_name=arm_name,
            x_mat=x_buf[:, :n_cols],
            y_resid_mat=y_resid_mat,
            maturity_idx_mat=maturity_idx_mat,
            eligible_mask=eligible_common,
            prior_sigma_bp=prior_sigma_bp,
            day_idx=day_idx,
            folds=folds,
            workers=args.workers,
            threads_per_worker=args.threads_per_worker,
            include_lgbm=args.include_lgbm,
        )
        arm_preds_ridge[arm_name] = pr
        arm_preds_lgbm[arm_name] = pl
        meta["run_sig"] = run_sig
        meta["preds_shape"] = [total_rows, len(HORIZONS)]
        arm_fit_audits[arm_name] = {**meta, "resumed": False}
        if args.checkpoint_dir is not None:
            _save_arm_checkpoint(args.checkpoint_dir, arm_name, pr, pl, meta)
        print(f"[FIT] {arm_name} cols={n_cols} fit_s={meta['fit_seconds']} clusters={meta['last_fold_n_clusters']}", flush=True)

    # 先在未挽救的原始 344 列上跑 Arm 1，随后原地执行 calm_valid_zero 与停牌缺数分离
    _run_or_resume_arm("arm1_old344_baseline", n_arm1)

    cleaned_344, state_mask_344 = separate_calm_zero_from_missing(
        x_buf[:, :n_arm1],
        is_halted_row,
        has_feed_row,
        sparse_event_col_indices=sparse_col_idx,
    )
    calm_rescue_audit = {
        "n_rows": int(total_rows),
        "halted_or_no_feed_rows": int(np.sum(bad_row_mask)),
        "f683_missing_rows": int(np.sum(~f683_obs_row)),
        "sparse_cols_count": int(len(sparse_col_idx)),
        "all344_valid_nonzero_cells": int(np.sum(state_mask_344 == STATE_VALID_NONZERO)),
        "all344_calm_valid_zero_cells": int(np.sum(state_mask_344 == STATE_CALM_VALID_ZERO)),
        "all344_missing_or_halted_cells": int(np.sum(state_mask_344 == STATE_MISSING_OR_HALTED)),
        "wstate11_calm_zero_cells": int(np.sum(state_mask_344[:, raw_wstate_idx] == STATE_CALM_VALID_ZERO)),
        "wstate11_missing_cells": int(np.sum(state_mask_344[:, raw_wstate_idx] == STATE_MISSING_OR_HALTED)),
        "cph_calm_zero_cells": int(np.sum(state_mask_344[:, raw_cph_idx] == STATE_CALM_VALID_ZERO)),
        "cph_missing_cells": int(np.sum(state_mask_344[:, raw_cph_idx] == STATE_MISSING_OR_HALTED)),
        "dm_calm_zero_cells": int(np.sum(state_mask_344[:, raw_dm_idx] == STATE_CALM_VALID_ZERO)),
        "dm_missing_cells": int(np.sum(state_mask_344[:, raw_dm_idx] == STATE_MISSING_OR_HALTED)),
    }
    x_buf[:, :n_arm1] = cleaned_344
    del cleaned_344, state_mask_344
    gc.collect()

    _run_or_resume_arm("arm2_plus_unbind_calm_split", n_arm2)
    _run_or_resume_arm("arm3_plus_trait_surprise_20d", n_arm3)
    _run_or_resume_arm("arm4_plus_full683_native", n_arm4)

    # 6. 读取冻结参考 D4b / B0 并对齐到当前 OOF 行
    mem_sampler.set_phase("ledger_curves")
    oof_day_indices = sorted({di for (_lbl, lo, hi) in folds for di in range(lo, hi)})
    oof_date_set = {dates[di] for di in oof_day_indices}
    eval_mask = eligible_common & np.isin(day_idx, oof_day_indices)
    eval_idx = np.flatnonzero(eval_mask)
    eval_dates = [dates[di] for di in sorted(set(day_idx[eval_idx].tolist()))]

    d4b_maps = _load_d4b_predictions(minio, cat, oof_date_set)
    ref_scores: dict[str, np.ndarray] = {}
    for ref_name, mp in d4b_maps.items():
        arr_ref = np.full(len(eval_idx), np.nan, dtype=np.float64)
        for loc_i, gi in enumerate(eval_idx.tolist()):
            arr_ref[loc_i] = mp.get((dates[int(day_idx[gi])], all_codes[int(code_idx[gi])]), np.nan)
        ref_scores[ref_name] = arr_ref

    # 7. 计算 Top 1%->20% 覆盖率曲线（同分母严格守恒）
    arm_order = (
        "arm1_old344_baseline",
        "arm2_plus_unbind_calm_split",
        "arm3_plus_trait_surprise_20d",
        "arm4_plus_full683_native",
    )
    ev_d = day_idx[eval_idx]
    ev_y_res_pri = y_resid_mat[eval_idx, pri_h_i]
    ev_y_raw_pri = y_raw_mat[eval_idx, pri_h_i]
    ev_cb_pri = cost_buy_mat[eval_idx, pri_h_i]
    ev_cs_pri = cost_sell_mat[eval_idx, pri_h_i]

    coverage_curves: dict[str, Any] = {
        "morning_ridge_buy": {},
        "morning_ridge_sell": {},
        "morning_ridge_two_sided": {},
        "morning_lgbm_buy": {},
        "morning_lgbm_sell": {},
        "m10_ridge_buy": {},
        "close_ridge_buy": {},
    }
    daily_series_store: dict[str, dict[str, dict[str, np.ndarray]]] = {
        k: {} for k in coverage_curves.keys()
    }
    denom_audits: dict[str, Any] = {}

    def _eval_and_store(bucket: str, label: str, sc_ev: np.ndarray, *, hi: int, side_sign: float, base_lbl: str | None) -> None:
        base_map = daily_series_store[bucket].get(base_lbl) if base_lbl else None
        gr_v = side_sign * y_resid_mat[eval_idx, hi]
        graw_v = side_sign * y_raw_mat[eval_idx, hi]
        co_v = cost_buy_mat[eval_idx, hi] if side_sign > 0 else cost_sell_mat[eval_idx, hi]
        rows, dmap, aud = evaluate_coverage_curve_full(
            sc_ev, gr_v, graw_v, co_v, ev_d, dates,
            coverages=DEFAULT_COVERAGES,
            equity_rmb=INITIAL_EQUITY_RMB,
            notional_per_trade_rmb=NOTIONAL_PER_TRADE_RMB,
            baseline_daily_net_by_cov=base_map,
            side_sign=side_sign,
        )
        coverage_curves[bucket][label] = rows
        daily_series_store[bucket][label] = dmap
        denom_audits[f"{bucket}__{label}"] = aud

    for arm_nm in arm_order:
        base_ref = None if arm_nm == "arm1_old344_baseline" else "arm1_old344_baseline"
        pr_ev = arm_preds_ridge[arm_nm][eval_idx]
        _eval_and_store("morning_ridge_buy", arm_nm, pr_ev[:, pri_h_i], hi=pri_h_i, side_sign=1.0, base_lbl=base_ref)
        _eval_and_store("morning_ridge_sell", arm_nm, pr_ev[:, pri_h_i], hi=pri_h_i, side_sign=-1.0, base_lbl=base_ref)
        r2s, d2s, a2s = _build_two_sided_direction_metrics(
            pr_ev[:, pri_h_i], ev_y_res_pri, ev_y_raw_pri, ev_cb_pri, ev_cs_pri, ev_d, dates
        )
        coverage_curves["morning_ridge_two_sided"][arm_nm] = r2s
        daily_series_store["morning_ridge_two_sided"][arm_nm] = d2s
        denom_audits[f"morning_ridge_two_sided__{arm_nm}"] = a2s
        _eval_and_store("m10_ridge_buy", arm_nm, pr_ev[:, 0], hi=0, side_sign=1.0, base_lbl=base_ref)
        _eval_and_store("close_ridge_buy", arm_nm, pr_ev[:, 2], hi=2, side_sign=1.0, base_lbl=base_ref)
        pl = arm_preds_lgbm[arm_nm]
        if pl is not None and np.any(np.isfinite(pl[eval_idx])):
            _eval_and_store("morning_lgbm_buy", arm_nm, pl[eval_idx], hi=pri_h_i, side_sign=1.0, base_lbl=base_ref)
            _eval_and_store("morning_lgbm_sell", arm_nm, pl[eval_idx], hi=pri_h_i, side_sign=-1.0, base_lbl=base_ref)

    for ref_nm, ref_sc in ref_scores.items():
        if np.any(np.isfinite(ref_sc)):
            _eval_and_store("morning_ridge_buy", ref_nm, ref_sc, hi=pri_h_i, side_sign=1.0, base_lbl="arm1_old344_baseline")
            _eval_and_store("morning_ridge_sell", ref_nm, ref_sc, hi=pri_h_i, side_sign=-1.0, base_lbl="arm1_old344_baseline")

    # 分母跨臂恒等断言
    expected_trades_map = denom_audits["morning_ridge_buy__arm1_old344_baseline"]["trades_total_by_cov"]
    for a_k, a_v in denom_audits.items():
        if a_v["trades_total_by_cov"] != expected_trades_map:
            raise AssertionError(f"覆盖率分母不守恒 ({a_k}): {a_v['trades_total_by_cov']} != {expected_trades_map}")

    # 配对 HAC 增量汇总
    paired_comparisons: dict[str, Any] = {}
    for bucket in ("morning_ridge_buy", "morning_ridge_sell", "morning_ridge_two_sided", "m10_ridge_buy", "close_ridge_buy", "morning_lgbm_buy"):
        ds_b = daily_series_store[bucket]
        pairs_b: dict[str, Any] = {}
        for cand_nm, base_nm in (
            ("arm2_plus_unbind_calm_split", "arm1_old344_baseline"),
            ("arm3_plus_trait_surprise_20d", "arm2_plus_unbind_calm_split"),
            ("arm4_plus_full683_native", "arm3_plus_trait_surprise_20d"),
            ("arm4_plus_full683_native", "arm1_old344_baseline"),
            ("arm1_old344_baseline", "ref_d4b_b0_frozen"),
        ):
            if cand_nm in ds_b and base_nm in ds_b:
                pairs_b[f"{cand_nm}__vs__{base_nm}"] = _compute_paired_delta_summary(
                    ds_b[cand_nm], ds_b[base_nm], eval_dates
                )
        paired_comparisons[bucket] = pairs_b

    # 8. 独立 BH-FDR 正交残差因子筛选台账（仅在 >= 2024-07-01 OOF 交易日运行，正交于旧 344 + D4b + 流动性 + 板块）
    oof_only_mask = eval_mask & np.array([dates[int(di)] >= OOF_START_DATE for di in day_idx], dtype=bool)
    oof_idx = np.flatnonzero(oof_only_mask)
    bh_fdr_ledger: dict[str, Any] = {"status": "skipped_no_oof_days"}
    if len({dates[int(day_idx[gi])] for gi in oof_idx}) >= 2:
        oof_dates_str = np.array([dates[int(day_idx[gi])] for gi in oof_idx], dtype=object)
        oof_uniq_dates = sorted(set(oof_dates_str.tolist()))
        oof_slots = np.full(len(oof_idx), "open_0935", dtype=object)
        # 构造基座正交矩阵：旧 344 折外分 + 冻结 D4b 分 + 滞后对数成交额 + 创业板哑变量
        arm1_oof_sc = arm_preds_ridge["arm1_old344_baseline"][oof_idx, pri_h_i]
        d4b_oof_sc = np.array(
            [d4b_maps["ref_d4b_b0_frozen"].get((dates[int(day_idx[gi])], all_codes[int(code_idx[gi])]), np.nan) for gi in oof_idx],
            dtype=np.float64,
        )
        log_lag_to = np.log1p(np.maximum(0.0, lag_amt_row[oof_idx]))
        is_chi = (board_id[oof_idx] == 3).astype(np.float64)
        base_mat = np.column_stack([arm1_oof_sc, d4b_oof_sc, log_lag_to, is_chi])

        cand_names_all: list[tuple[int, str, str]] = []
        off = n_arm1
        for j, nm in enumerate(arm2_extra_names):
            cand_names_all.append((off + j, nm, "arm2_unbind_calm_split"))
        off = n_arm2
        for j, nm in enumerate(arm3_extra_names):
            cand_names_all.append((off + j, nm, "arm3_trait_surprise_20d"))
        off = n_arm3
        for j, nm in enumerate(arm4_extra_names):
            cand_names_all.append((off + j, nm, "arm4_full683_native"))

        cand_dict: dict[str, np.ndarray] = {}
        fam_of_factor: dict[str, str] = {}
        skipped_cands: list[dict[str, Any]] = []
        for col_i, nm, fam in cand_names_all:
            vec = x_buf[oof_idx, col_i]
            fin = np.isfinite(vec)
            cov_r = float(np.mean(fin))
            if cov_r < 0.05 or int(np.sum(fin)) < 100:
                skipped_cands.append({"factor_name": nm, "family": fam, "reason": "low_coverage", "coverage": round(cov_r, 4)})
                continue
            if float(np.std(vec[fin].astype(np.float64))) <= 1e-10:
                skipped_cands.append({"factor_name": nm, "family": fam, "reason": "constant", "coverage": round(cov_r, 4)})
                continue
            cand_dict[nm] = vec
            fam_of_factor[nm] = fam

        if cand_dict:
            acc = accumulate_orthogonal_factor_sections(
                dates=oof_dates_str,
                slot_keys=oof_slots,
                feature_available_at_ns=np.full(len(oof_idx), DECISION_0935_NS, dtype=np.int64),
                decision_at_ns=np.full(len(oof_idx), DECISION_0935_NS, dtype=np.int64),
                candidate_factors=cand_dict,
                clean_residual_bp_by_horizon={
                    h_nm: y_resid_mat[oof_idx, hi].astype(np.float32) for hi, h_nm in enumerate(HORIZONS)
                },
                arrival_half_spread_bp=np.nan_to_num(half_spread_pri_row[oof_idx], nan=5.0),
                prior_liquidity_rmb=lag_amt_row[oof_idx],
                base_factors=base_mat,
                f5_lock_flags=(f5_buy_pri[oof_idx] | f5_sell_pri[oof_idx]),
                oof_dates=oof_uniq_dates,
            )
            batch_rep = finalize_orthogonal_factor_batch([acc], min_coverage_rate=0.05)

            # 按季度统计正交 IC 方向一致性
            q_tags_oof = sorted({_quarter_tag_str(d) for d in oof_uniq_dates})
            q_masks_oof = {q: np.array([_quarter_tag_str(d) == q for d in oof_uniq_dates], dtype=bool) for q in q_tags_oof}
            cand_list_acc = list(acc["cand_names"])
            hi_pri = list(acc["h_keys"]).index(PRIMARY_HORIZON)
            cnt_pri_all = acc["day_sec_cnt"][:, hi_pri, :]
            oic_pri_all = np.divide(acc["day_orth_ic"][:, hi_pri, :], cnt_pri_all, out=np.zeros_like(acc["day_orth_ic"][:, hi_pri, :]), where=cnt_pri_all > 0)

            rows_fdr: list[dict[str, Any]] = []
            for ci, nm in enumerate(cand_list_acc):
                ev = batch_rep["factors"][nm]
                pk_h = ev["peak_horizon"]
                hp = ev["by_horizon"][pk_h]
                hm = ev["by_horizon"][PRIMARY_HORIZON]
                oic_s = oic_pri_all[ci]
                pk_sign = 1.0 if float(hm["orth_rank_ic_mean"]) >= 0.0 else -1.0
                q_ic_map = {q: float(np.mean(oic_s[q_masks_oof[q]])) for q in q_tags_oof}
                same_q = int(sum(1 for v in q_ic_map.values() if v * pk_sign > 0.0))
                rows_fdr.append({
                    "factor_name": nm,
                    "family": fam_of_factor[nm],
                    "coverage_rate": ev["coverage_rate"],
                    "peak_horizon": pk_h,
                    "natural_speed_class": ev["natural_speed_class"],
                    "morning_raw_ic": hm["raw_rank_ic_mean"],
                    "morning_orth_ic": hm["orth_rank_ic_mean"],
                    "morning_orth_t": hm["orth_rank_ic_t"],
                    "morning_waist_orth_ic": hm["waist_80pct_orth_ic_mean"],
                    "morning_quarter_signs": " / ".join(f"{q}:{'+' if v > 0 else ('-' if v < 0 else '0')}" for q, v in q_ic_map.items()),
                    "morning_consistent_quarters": same_q,
                    "total_quarters": int(len(q_tags_oof)),
                    "peak_orth_ic": hp["orth_rank_ic_mean"],
                    "peak_orth_t": hp["orth_rank_ic_t"],
                    "peak_p_value": hp["orth_rank_ic_p"],
                    "fdr_q_value_peak": ev["fdr_q_value_peak"],
                    "lock_hazard_auc": ev["lock_hazard_auc_mean"],
                    "lock_top_decile_lift": ev["lock_top_decile_lift"],
                    "admitted_q05_t2": bool(ev["fdr_q_value_peak"] <= 0.05 and abs(float(hp["orth_rank_ic_t"] or 0.0)) >= 2.0),
                    "admitted_q10_t196": bool(ev["fdr_q_value_peak"] <= 0.10 and abs(float(hp["orth_rank_ic_t"] or 0.0)) >= 1.96),
                })

            rows_fdr.sort(key=lambda r: (r["fdr_q_value_peak"], -abs(float(r["peak_orth_t"] or 0.0))))
            admitted_q05 = [r for r in rows_fdr if r["admitted_q05_t2"]]
            admitted_q10 = [r for r in rows_fdr if r["admitted_q10_t196"]]
            by_fam_cnt: dict[str, dict[str, int]] = {}
            for r in rows_fdr:
                fb = by_fam_cnt.setdefault(r["family"], {"screened": 0, "admitted_q05_t2": 0, "admitted_q10_t196": 0})
                fb["screened"] += 1
                if r["admitted_q05_t2"]:
                    fb["admitted_q05_t2"] += 1
                if r["admitted_q10_t196"]:
                    fb["admitted_q10_t196"] += 1

            bh_fdr_ledger = {
                "schema": "t0_modular.wangly_track_a_bh_fdr.v1",
                "oof_days": int(len(oof_uniq_dates)),
                "oof_date_range": [oof_uniq_dates[0], oof_uniq_dates[-1]],
                "orthogonal_base_cols": ["arm1_old344_ridge_morning", "ref_d4b_b0_frozen", "log1p_lag_turnover", "board_is_chinext"],
                "total_candidates_screened": int(len(rows_fdr)),
                "skipped_candidates": skipped_cands,
                "trial_count_this_run": int(len(rows_fdr) * len(HORIZONS)),
                "admitted_q05_t2_count": int(len(admitted_q05)),
                "admitted_q10_t196_count": int(len(admitted_q10)),
                "summary_by_family": by_fam_cnt,
                "admitted_q05_t2_factors": [r["factor_name"] for r in admitted_q05],
                "admitted_q05_t2_table": admitted_q05,
                "all_screened_table": rows_fdr,
            }

    mem_sampler.stop()
    total_wall_s = round(time.monotonic() - t_start, 2)

    body: dict[str, Any] = {
        "schema": "t0_modular.wangly_track_a_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": args.mode,
        "max_date_verified": assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context="final_receipt"),
        "date_range": [dates[0], dates[-1]],
        "n_days_total": int(len(dates)),
        "n_eval_days": int(len(eval_dates)),
        "eval_date_range": [eval_dates[0], eval_dates[-1]] if eval_dates else [],
        "n_rows_total": int(total_rows),
        "n_eval_stock_days": int(len(eval_idx)),
        "n_unique_stocks_anonymized": int(len(all_codes)),
        "holdout_touched": False,
        "database_queries": 0,
        "workers_config": {
            "workers": int(args.workers),
            "threads_per_worker": int(args.threads_per_worker),
            "requested_cores": int(args.workers * args.threads_per_worker),
            "include_lgbm_check": bool(args.include_lgbm),
        },
        "timing": {
            "io_load_seconds": io_load_s,
            "total_wall_seconds": total_wall_s,
        },
        "cgroup_memory_summary": mem_sampler.summary(),
        "firewall_audit": firewall_audit,
        "label_spec": {
            "primary_horizon": PRIMARY_HORIZON,
            "horizons": list(HORIZONS),
            "label_definition": "pure_mid_return_demeaned_by_date_and_board_id_00_vs_300",
            "cost_definition": f"FEE_ROUNDTRIP_BP({FEE_ROUNDTRIP_BP}) + roundtrip_half_spread_bp",
            "equity_rmb": INITIAL_EQUITY_RMB,
            "notional_per_trade_rmb": NOTIONAL_PER_TRADE_RMB,
            "f5_buy_lock_rate_eval": float(np.mean(f5_buy_pri[eval_idx])) if len(eval_idx) else 0.0,
            "f5_sell_lock_rate_eval": float(np.mean(f5_sell_pri[eval_idx])) if len(eval_idx) else 0.0,
        },
        "unbinding_audit": unbind_audit,
        "calm_valid_zero_audit": calm_rescue_audit,
        "feature_counts": {
            "arm1_old344_baseline": int(n_arm1),
            "arm2_plus_unbind_calm_split": int(n_arm2),
            "arm3_plus_trait_surprise_20d": int(n_arm3),
            "arm4_plus_full683_native": int(n_arm4),
            "mechanism_split_meta": mech_meta,
            "full683_meta": f683_meta,
        },
        "arm_fit_audits": arm_fit_audits,
        "denominator_conservation_audit": {
            "all_arms_identical_trades_by_cov": expected_trades_map,
            "all_passed": all(bool(a["passed"]) for a in denom_audits.values()),
            "details": denom_audits,
        },
        "coverage_curves": coverage_curves,
        "paired_arm_comparisons": paired_comparisons,
        "bh_fdr_screening_ledger": bh_fdr_ledger,
        "caveats": [
            "仅限开发期 date <= 2025-09-30 独立因子与覆盖率验证，未连接下游 T+1 涨停备款账簿与实盘执行队列。",
            "SZSE-344 特征为 09:30..09:35 原始未缩放截面值，quotes-v3 采用 09:35..09:36 入场窗与 09:45/11:00/14:27 出场窗。",
            "szse-full683 当日特征严格物理切片 cutoffs[0..5] (<=09:35:00)，全天收尾画像仅使用严格上一交易日 T-1。",
            "所有收益均为纯中价板块去均值特质残差扣税费与双边半点差后的标量诊断，不替代 1 亿整户真底仓 T+1 动态账簿验收。",
        ],
    }

    body_sanitized = _round_sanitize(body)
    canon = json.dumps(body_sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body_sanitized["content_sha256"] = _sha256_bytes(canon)

    _assert_dual_zero_security_codes(body_sanitized, context=f"wangly_track_a_{args.mode}")
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(body_sanitized, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[DONE] mode={args.mode} wall={total_wall_s}s io={io_load_s}s "
        f"fdr_admitted_q05={bh_fdr_ledger.get('admitted_q05_t2_count', 0)} "
        f"saved={args.out_json}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
