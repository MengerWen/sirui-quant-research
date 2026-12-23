"""波次 3 轨 D v3（1 亿元 T+1 动态现金接力、两融信用、动态期指对冲与 7×4+Legacy 正式评估）CLI 入口。

提供五个子命令：
- validate-contracts：核验 4 冻结文件 SHA256、v1.2 总契约、AST 零裸读 Parquet、book.json 20 组、时延直方图与只读 TrialLedger 7/2；
- benchmark-speed-gate：执行 4 种核心模式 + D-1 紧现金压力各 10,000 事件十项守恒 fuzzing + 42 臂赛马吞吐与 308 日外推速度门；
- scan-warmup-curves：在预热期（<= 2024-06-28, 0 OOF）扫描曲线 A/B 并确定性锁定各切片 f_fut* / c* / credit_star_rmb；
- run-formal-matrix：读取预热曲线拐点，运行 7×(4 现实架构 + Wave 2 Legacy 100k Taker + 可选 100/0) 正式评估矩阵与 HAC/BH-FDR 汇总；
- run-race：保持兼容旧版 7 底仓 × 双现金制度（可选 +PURE_SPOT_100_0 诊断，或传入 --formal-matrix 切换 v3 正式矩阵）。
"""
from __future__ import annotations

import os

for _env_var in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_env_var, "1")

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Sequence

import numpy as np
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子" / "algobench" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from algobench.ml.baseline_fill_rules import MINUTE, SECOND
from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.execution import _offset
from research.t0_relay_ledger import (
    BookSliceImpactModel,
    DEFAULT_ACK_LAG_NS,
    DEFAULT_BUY_FEE_RATE,
    DEFAULT_OVERNIGHT_BORROW_APR,
    DEFAULT_SELL_FEE_RATE,
    DEFAULT_SEND_LAG_NS,
    DynamicT1RelayLedger,
    EQUITY_CONSERVATION_TOL_RMB,
    FillEvent,
    FuturesOverlayPosition,
    INITIAL_EQUITY_RMB,
    MANDATORY_PORTFOLIO_SLICES,
    SELL_FIRST_MODE_LOCKED_NO_RELAY,
    SELL_FIRST_MODE_STRICT,
    compute_limit_prices,
    compute_price_cage_limit,
    estimate_ack_lag_ns_from_histogram,
    generate_synthetic_multiday_universe_and_signals,
    load_track_c_signal_stream_sealed,
    run_fair_portfolio_race,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
    verify_inherited_trial_ledgers,
)

EXPECTED_BOOK_JSON_SHA256 = "de830979fc4de7cbc0f0aca21ed5be1f1572a8b37e95f26b6cc93056e6540682"
EXPECTED_EVAL_KERNEL_SHA256 = "1728417014945be80085d13959eeef0c4a22d1ad7d0b2bd494bb50e7fac43ff0"
EXPECTED_DEV_CATALOG_SHA256 = "a98f634ab1449a8e4e185d0d2b67e40e85229e21d5177f053a64e668e4885d4b"
EXPECTED_WAVE_SPEC_SCHEMA_SHA256 = "89dd32f37ef3ce0f15505067f18adf17671be6c3b582fa4414f8b3085811d279"


def write_sha256sums_and_audit_zero_codes(out_dir: Path) -> Path:
    json_files = sorted(p for p in out_dir.glob("*.json") if p.is_file())
    lines: list[str] = []
    for p in json_files:
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        digest = sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.name}")
    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return sums_path


def _write_json_checked(path: Path, payload: dict[str, Any]) -> None:
    assert_zero_security_codes(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def verify_track_d_contracts(
    *,
    contracts_json: Path,
    book_json: Path,
    events_json: Path | None = None,
    clock_json: Path | None = None,
    use_clock_fallback: bool = False,
    xshe_trial_ledger: Path | None = None,
    xshg_trial_ledger: Path | None = None,
) -> dict[str, Any]:
    contracts_doc = json.loads(contracts_json.read_text(encoding="utf-8"))
    inv = contracts_doc.get("frozen_invariants", {})

    actual_shas = {
        "eval_kernel_py": file_sha256(REPO_ROOT / "research/t0_eval_fixture/eval_kernel.py"),
        "dev_catalog_py": file_sha256(REPO_ROOT / "research/t0_eval_fixture/dev_catalog.py"),
        "wave_spec_schema_py": file_sha256(REPO_ROOT / "research/t0_eval_fixture/wave_spec_schema.py"),
        "book_json": file_sha256(book_json),
    }
    expected_shas = {
        "eval_kernel_py": str(inv.get("frozen_eval_kernel_sha256", EXPECTED_EVAL_KERNEL_SHA256)),
        "dev_catalog_py": str(inv.get("frozen_dev_catalog_sha256", EXPECTED_DEV_CATALOG_SHA256)),
        "wave_spec_schema_py": str(inv.get("frozen_wave_spec_schema_sha256", EXPECTED_WAVE_SPEC_SCHEMA_SHA256)),
        "book_json": EXPECTED_BOOK_JSON_SHA256,
    }
    mismatches = {
        k: {"expected": expected_shas[k], "actual": actual_shas[k]}
        for k in expected_shas
        if actual_shas[k] != expected_shas[k]
    }
    if mismatches:
        raise RuntimeError(f"冻结文件 SHA256 不匹配: {mismatches}")

    pkg_root = REPO_ROOT / "research/t0_relay_ledger"
    ast_violations = list(scan_ast_raw_parquet_violations(pkg_root))
    cli_path = Path(__file__).resolve()
    ast_violations.extend(
        scan_source_for_raw_parquet_violations(
            cli_path.read_text(encoding="utf-8"),
            rel_path="scripts/run_t0_relay_ledger.py",
        )
    )
    if ast_violations:
        raise RuntimeError(f"检测到裸读 Parquet AST 违约: {ast_violations}")

    book_doc = json.loads(book_json.read_text(encoding="utf-8"))
    book_model = BookSliceImpactModel(book_doc)
    if len(book_model.groups_available) != 20:
        raise RuntimeError(f"book.json 分组数应为 20，实测 {len(book_model.groups_available)}")

    events_doc = json.loads(events_json.read_text(encoding="utf-8")) if events_json is not None and events_json.is_file() else None
    clock_doc = json.loads(clock_json.read_text(encoding="utf-8")) if clock_json is not None and clock_json.is_file() else None
    ack_info = estimate_ack_lag_ns_from_histogram(
        events_doc,
        quantile=0.95,
        metric_prefix="trade.latency",
        min_ack_lag_ns=DEFAULT_ACK_LAG_NS,
        clock_doc=clock_doc,
        use_clock_fallback=use_clock_fallback,
    )
    ack_xshe = estimate_ack_lag_ns_from_histogram(
        events_doc,
        quantile=0.95,
        metric_prefix="trade.latency",
        market="XSHE",
        min_ack_lag_ns=DEFAULT_ACK_LAG_NS,
        clock_doc=clock_doc,
        use_clock_fallback=False,
    )
    ack_xshg = estimate_ack_lag_ns_from_histogram(
        events_doc,
        quantile=0.95,
        metric_prefix="trade.latency",
        market="XSHG",
        min_ack_lag_ns=DEFAULT_ACK_LAG_NS,
        clock_doc=clock_doc,
        use_clock_fallback=False,
    )

    trial_ledgers_info = None
    if xshe_trial_ledger is not None or xshg_trial_ledger is not None:
        if xshe_trial_ledger is None or xshg_trial_ledger is None:
            raise ValueError("须同时传入 --xshe-trial-ledger 与 --xshg-trial-ledger")
        trial_ledgers_info = verify_inherited_trial_ledgers(
            xshe_trial_ledger, xshg_trial_ledger, expected_xshe=7, expected_xshg=2
        )

    result: dict[str, Any] = {
        "schema": "t0fp.wave3.track_d_contracts_validation.v2",
        "contracts_schema": str(contracts_doc.get("schema", "")),
        "contracts_sha256": file_sha256(contracts_json),
        "frozen_sha256_verified": actual_shas,
        "frozen_sha256_all_match": True,
        "ast_raw_parquet_violations": 0,
        "book_group_count": len(book_model.groups_available),
        "book_q_yuan": [int(round(q)) for q in book_model.q_yuan.tolist()],
        "ack_lag_estimation_all": ack_info,
        "ack_lag_estimation_xshe": ack_xshe,
        "ack_lag_estimation_xshg": ack_xshg,
        "inherited_trial_ledgers_verified": trial_ledgers_info,
        "database_queries": 0,
        "oof_days_touched": 0,
        "trial_budget_consumed": 0,
        "status": "ok",
    }
    assert_zero_security_codes(result)
    return result


def run_random_conservation_fuzz(
    *,
    n_events: int = 10_000,
    seed: int = 20261223,
    ack_lag_ns: int = DEFAULT_ACK_LAG_NS,
    sell_first_mode: str = SELL_FIRST_MODE_STRICT,
    tight_cash_d1_stress: bool = False,
    intraday_margin_credit_rmb: float = 0.0,
    allow_intraday_futures_hedge: bool = False,
    overnight_borrow_apr: float = DEFAULT_OVERNIGHT_BORROW_APR,
) -> dict[str, Any]:
    """固定种子随机 >= 10,000 笔事件压力测试：覆盖 strict、locked_no_relay、两融日内信用+F5 隔夜息、动态期指对冲与 D-1 欠配降级。"""
    t0 = time.perf_counter()
    rng = np.random.default_rng(int(seed))
    fuzz_dates = [
        "2024-05-20", "2024-05-21", "2024-05-22", "2024-05-23", "2024-05-24",
        "2024-05-27", "2024-05-28", "2024-05-29", "2024-05-30", "2024-05-31",
        "2024-06-03", "2024-06-04", "2024-06-05", "2024-06-06", "2024-06-07",
        "2024-06-11", "2024-06-12", "2024-06-13", "2024-06-14", "2024-06-17",
    ]
    n_stocks = 24
    codes = [f"60{i+1:04d}" if i % 2 == 0 else f"00{i+1:04d}" for i in range(n_stocks)]
    init_marks: dict[str, float] = {}
    lim_ups: dict[str, float] = {}
    lim_downs: dict[str, float] = {}
    init_shares: dict[str, int] = {}
    code_boards: dict[str, str] = {}

    if tight_cash_d1_stress:
        per_stk_target = 99_950_000.0 / n_stocks
    elif sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
        per_stk_target = 100_000_000.0 / n_stocks
    elif intraday_margin_credit_rmb > 0.0:
        # 刻意极紧自由现金，强制买先真实动用两融日内信用并触发 F5 跨夜 6.5% 计息
        per_stk_target = 99_980_000.0 / n_stocks
    elif allow_intraday_futures_hedge:
        per_stk_target = 95_000_000.0 / n_stocks
    else:
        per_stk_target = 80_000_000.0 / n_stocks

    spot_mv = 0.0
    for i, c in enumerate(codes):
        px = round(float(rng.uniform(8.0, 95.0)), 2)
        b = "60" if i % 2 == 0 else "00"
        ld, lu = compute_limit_prices(px, b)
        qty = (int(per_stk_target / px) // 100) * 100
        init_marks[c] = px
        lim_downs[c] = ld
        lim_ups[c] = lu
        init_shares[c] = qty
        code_boards[c] = b
        spot_mv += float(qty) * px

    dyn_hedge_insts: tuple[tuple[str, float], ...] = ()
    dyn_hedge_marks: dict[str, float] | None = None
    if sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
        fut_im = 0.0
        fut_var = 0.0
        fut_pos: tuple[FuturesOverlayPosition, ...] = ()
        free_cash = 0.0
        init_equity = spot_mv
    elif tight_cash_d1_stress:
        fut_im = 0.0
        fut_var = 0.0
        fut_pos = ()
        free_cash = 15_000.0
        init_equity = spot_mv + free_cash
    elif intraday_margin_credit_rmb > 0.0:
        fut_im = 0.0
        fut_var = 0.0
        fut_pos = ()
        free_cash = INITIAL_EQUITY_RMB - spot_mv
        init_equity = INITIAL_EQUITY_RMB
    elif allow_intraday_futures_hedge:
        fut_im = 0.0
        fut_var = 0.0
        fut_pos = ()
        free_cash = INITIAL_EQUITY_RMB - spot_mv
        init_equity = INITIAL_EQUITY_RMB
        dyn_hedge_insts = (("IC", 0.5), ("IM", 0.5))
        dyn_hedge_marks = {"IC": 5500.0, "IM": 5800.0}
    else:
        fut_im = 3_000_000.0
        fut_var = 2_000_000.0
        fut_pos = (
            FuturesOverlayPosition("IC", 10_000_000.0 / 5500.0, 5500.0, 0.15),
            FuturesOverlayPosition("IM", 10_000_000.0 / 5800.0, 5800.0, 0.15),
        )
        free_cash = INITIAL_EQUITY_RMB - spot_mv - fut_im - fut_var
        init_equity = INITIAL_EQUITY_RMB

    ledger = DynamicT1RelayLedger(
        current_date=fuzz_dates[0],
        initial_equity_rmb=init_equity,
        initial_free_cash_rmb=free_cash,
        initial_settled_shares=init_shares,
        initial_marks=init_marks,
        limit_up_prices=lim_ups,
        limit_down_prices=lim_downs,
        initial_futures_positions=fut_pos,
        futures_initial_margin_rmb=fut_im,
        futures_variation_cash_rmb=fut_var,
        ack_lag_ns=ack_lag_ns,
        send_lag_ns=DEFAULT_SEND_LAG_NS,
        conservation_tol_rmb=EQUITY_CONSERVATION_TOL_RMB,
        sell_first_mode=sell_first_mode,
        code_boards=code_boards,
        intraday_margin_credit_rmb=intraday_margin_credit_rmb,
        overnight_borrow_apr=overnight_borrow_apr,
        allow_intraday_futures_hedge=allow_intraday_futures_hedge,
        dynamic_hedge_instruments=dyn_hedge_insts,
        dynamic_hedge_initial_marks=dyn_hedge_marks,
    )

    day_idx = 0
    ts_cursor = _offset(fuzz_dates[0]) + (9 * 60 + 31) * MINUTE
    oid_seq = 0
    lid_seq = 0
    open_buy_legs: list[tuple[str, str, int]] = []
    open_sell_legs: list[tuple[str, str, int]] = []
    blocked_buy_first_count = 0

    def _oid() -> str:
        nonlocal oid_seq
        oid_seq += 1
        return f"fz_o_{oid_seq}"

    def _lid() -> str:
        nonlocal lid_seq
        lid_seq += 1
        return f"fz_l_{lid_seq}"

    target_events = int(n_events)
    safety_iters = 0
    max_iters = target_events * 4
    while ledger.event_count < target_events and safety_iters < max_iters:
        safety_iters += 1
        ts_cursor += 1_000_000_000
        # 周期性触发跨日结转（每 ~600 笔事件切一天，覆盖 T+1 解锁、跨夜 F5 与连续涨停追保）
        if ledger.event_count > 0 and ledger.event_count % 600 == 0 and day_idx + 1 < len(fuzz_dates):
            day_idx += 1
            next_d = fuzz_dates[day_idx]
            new_marks: dict[str, float] = {}
            new_lu: dict[str, float] = {}
            new_ld: dict[str, float] = {}
            f5_sell_codes = {
                c for _lid_k, c, _q in open_sell_legs
                if tight_cash_d1_stress
            }
            for i, c in enumerate(codes):
                b = "60" if i % 2 == 0 else "00"
                mark_c = ledger.limit_up_px[c] if c in f5_sell_codes else ledger.last_mark_px[c]
                new_marks[c] = mark_c
                ld, lu = compute_limit_prices(mark_c, b)
                new_ld[c] = ld
                new_lu[c] = lu
            ledger.end_of_day_rollover(
                next_d,
                next_marks=new_marks if tight_cash_d1_stress else None,
                next_limit_ups=new_lu,
                next_limit_downs=new_ld,
            )
            ts_cursor = _offset(next_d) + (9 * 60 + 31) * MINUTE
            continue

        op = float(rng.random())
        if op < 0.28:
            # 买先开+成交+确认（locked_no_relay 模式下验证必被硬拒绝）
            c = codes[int(rng.integers(0, n_stocks))]
            uncomm = ledger.uncommitted_sellable_shares(c)
            if sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                ref_px = ledger.last_mark_px[c]
                ok_b, reason_b = ledger.submit_buy_first_entry(
                    order_id=_oid(),
                    leg_id=_lid(),
                    code=c,
                    qty=100,
                    order_limit_px=ref_px,
                    t_decision_ns=ts_cursor,
                    t_order_send_ns=ts_cursor + 1_000_000,
                    ref_px=ref_px,
                )
                assert not ok_b and reason_b == "locked_proceeds_no_relay_forbids_buy_first"
                blocked_buy_first_count += 1
                continue
            if uncomm < 100 or ledger.available_buying_power_rmb < 30_000.0:
                continue
            ref_px = ledger.last_mark_px[c]
            b = code_boards[c]
            lim_px = compute_price_cage_limit(ref_px, "buy", b, ledger.limit_down_px[c], ledger.limit_up_px[c])
            qty = min(uncomm, max(100, (int(rng.integers(1, 20)) * 100)))
            oid, lid = _oid(), _lid()
            ok, _ = ledger.submit_buy_first_entry(
                order_id=oid,
                leg_id=lid,
                code=c,
                qty=qty,
                order_limit_px=lim_px,
                t_decision_ns=ts_cursor,
                t_order_send_ns=ts_cursor + 1_000_000,
                ref_px=ref_px,
                beta_h=float(rng.uniform(0.8, 1.3)),
            )
            if not ok:
                continue
            r_fill = float(rng.random())
            if r_fill < 0.15:
                q_fill = 0
            elif r_fill < 0.40:
                q_fill = max(100, (qty // 2 // 100) * 100)
            else:
                q_fill = qty
            fill_px = round(min(lim_px, max(ledger.limit_down_px[c], ref_px * float(rng.uniform(0.995, 1.005)))), 2)
            fee = float(q_fill) * fill_px * DEFAULT_BUY_FEE_RATE
            t_fill = ts_cursor + 10_000_000
            t_ack = t_fill + ack_lag_ns
            ledger.on_buy_first_entry_fill(
                FillEvent(oid, "buy_first_entry", c, "buy", ts_cursor + 1_000_000, t_fill, t_ack, q_fill, fill_px, fee)
            )
            ledger.on_buy_first_entry_ack(oid, t_ack)
            if q_fill > 0:
                open_buy_legs.append((lid, c, q_fill))
                if allow_intraday_futures_hedge:
                    ledger.rebalance_dynamic_hedge(t_ack)
            ts_cursor = t_ack

        elif op < 0.56:
            # 卖先开+成交+确认（strict 模式严守涨停准备金；locked_no_relay 锁 100% 净回款）
            c = codes[int(rng.integers(0, n_stocks))]
            uncomm = ledger.uncommitted_sellable_shares(c)
            if uncomm < 100:
                continue
            ref_px = ledger.last_mark_px[c]
            b = code_boards[c]
            lim_px = compute_price_cage_limit(ref_px, "sell", b, ledger.limit_down_px[c], ledger.limit_up_px[c])
            qty = min(uncomm, max(100, (int(rng.integers(1, 20)) * 100)))
            oid, lid = _oid(), _lid()
            ok, _ = ledger.submit_sell_first_entry(
                order_id=oid,
                leg_id=lid,
                code=c,
                qty=qty,
                order_limit_px=lim_px,
                t_decision_ns=ts_cursor,
                t_order_send_ns=ts_cursor + 1_000_000,
                ref_px=ref_px,
            )
            if not ok:
                continue
            r_fill = float(rng.random())
            if r_fill < 0.15:
                q_fill = 0
            elif r_fill < 0.40:
                q_fill = max(100, (qty // 2 // 100) * 100)
            else:
                q_fill = qty
            fill_px = round(max(lim_px, min(ledger.limit_up_px[c], ref_px * float(rng.uniform(0.995, 1.005)))), 2)
            fee = float(q_fill) * fill_px * DEFAULT_SELL_FEE_RATE
            t_fill = ts_cursor + 10_000_000
            t_ack = t_fill + ack_lag_ns
            ledger.on_sell_first_entry_fill(
                FillEvent(oid, "sell_first_entry", c, "sell", ts_cursor + 1_000_000, t_fill, t_ack, q_fill, fill_px, fee)
            )
            ledger.on_sell_first_entry_ack(oid, t_ack)
            if q_fill > 0:
                open_sell_legs.append((lid, c, q_fill))
            ts_cursor = t_ack

        elif op < 0.72 and open_buy_legs:
            # 买先平仓（含 8% 概率触发 F5 跨夜锁死后再延后解锁）
            idx = int(rng.integers(0, len(open_buy_legs)))
            lid, c, rem_q = open_buy_legs[idx]
            oid = _oid()
            ref_px = ledger.last_mark_px[c]
            ok, _ = ledger.submit_buy_first_exit(order_id=oid, leg_id=lid, qty=rem_q, t_order_send_ns=ts_cursor, ref_px=ref_px)
            if not ok:
                continue
            t_fill = ts_cursor + 10_000_000
            t_ack = t_fill + ack_lag_ns
            if float(rng.random()) < 0.08 and day_idx + 1 < len(fuzz_dates):
                ledger.on_buy_first_exit_fill(
                    FillEvent(
                        oid, "buy_first_exit", c, "sell", ts_cursor, t_fill, t_ack,
                        0, 0.0, 0.0, True, fuzz_dates[day_idx + 1], (9 * 60 + 35) * MINUTE, ledger.last_mark_px[c]
                    )
                )
                ledger.on_buy_first_exit_ack(oid, t_ack)
            else:
                exit_px = ledger.last_mark_px[c]
                fee = float(rem_q) * exit_px * DEFAULT_SELL_FEE_RATE
                ledger.on_buy_first_exit_fill(
                    FillEvent(oid, "buy_first_exit", c, "sell", ts_cursor, t_fill, t_ack, rem_q, exit_px, fee)
                )
                ledger.on_buy_first_exit_ack(oid, t_ack)
                open_buy_legs.pop(idx)
            ts_cursor = t_ack

        elif op < 0.88 and open_sell_legs:
            # 卖先买回平仓（覆盖 locked_no_relay 欠配转出与 D-1 追保不足安全降级）
            idx = int(rng.integers(0, len(open_sell_legs)))
            lid, c, rem_q = open_sell_legs[idx]
            oid = _oid()
            ref_px = ledger.last_mark_px[c]
            ok, _ = ledger.submit_sell_first_exit(order_id=oid, leg_id=lid, qty=rem_q, t_order_send_ns=ts_cursor, ref_px=ref_px)
            if not ok:
                continue
            t_fill = ts_cursor + 10_000_000
            t_ack = t_fill + ack_lag_ns
            if float(rng.random()) < (0.18 if tight_cash_d1_stress else 0.08) and day_idx + 1 < len(fuzz_dates):
                ledger.on_sell_first_exit_fill(
                    FillEvent(
                        oid, "sell_first_exit", c, "buy", ts_cursor, t_fill, t_ack,
                        0, 0.0, 0.0, True, fuzz_dates[day_idx + 1], (9 * 60 + 35) * MINUTE, ledger.limit_up_px[c]
                    )
                )
                ledger.on_sell_first_exit_ack(oid, t_ack)
            else:
                if sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY:
                    exit_px = float(np.clip(round(ref_px * float(rng.uniform(0.99, 1.025)), 2), ledger.limit_down_px[c], ledger.limit_up_px[c]))
                elif tight_cash_d1_stress and ledger.total_reserve_deficit_rmb > 1e-6:
                    exit_px = float(ledger.limit_up_px[c])
                else:
                    exit_px = ref_px
                fee = float(rem_q) * exit_px * DEFAULT_BUY_FEE_RATE
                ledger.on_sell_first_exit_fill(
                    FillEvent(oid, "sell_first_exit", c, "buy", ts_cursor, t_fill, t_ack, rem_q, exit_px, fee)
                )
                ledger.on_sell_first_exit_ack(oid, t_ack)
                open_sell_legs.pop(idx)
            ts_cursor = t_ack

        elif op < 0.91 and ledger.base_underweight_shares:
            uw_codes = sorted(ledger.base_underweight_shares)
            c = uw_codes[int(rng.integers(0, len(uw_codes)))]
            ledger.recover_underweight_shares(c, ledger.last_mark_px[c], ts_cursor, use_free_cash=False)

        elif op < 0.96:
            # 随机股票盯市价格波动（严格裁剪在当日涨跌停内）
            c = codes[int(rng.integers(0, n_stocks))]
            old = ledger.last_mark_px[c]
            hi = 1.03 if (tight_cash_d1_stress or sell_first_mode == SELL_FIRST_MODE_LOCKED_NO_RELAY) else 1.015
            nxt = float(np.clip(round(old * float(rng.uniform(0.985, hi)), 2), ledger.limit_down_px[c], ledger.limit_up_px[c]))
            ledger.mark_stock_price(c, nxt, ts_cursor)

        else:
            # 随机期指盯市波动与动态对冲调仓/追保
            if allow_intraday_futures_hedge:
                new_dyn = {
                    inst: max(1000.0, round(ledger._dynamic_hedge_ref_px[inst] * float(rng.uniform(0.992, 1.008)), 2))
                    for inst, _w in dyn_hedge_insts
                }
                ledger.rebalance_dynamic_hedge(ts_cursor, futures_marks=new_dyn)
            else:
                new_fut = {}
                for inst, pos in ledger.futures_positions.items():
                    new_fut[inst] = max(1000.0, round(pos.mark_px * float(rng.uniform(0.992, 1.008)), 2))
                ledger.mark_futures_and_settle_variation(new_fut, ts_cursor, reanchor_initial_margin=True)

    fsum_max_diff = ledger.assert_exact_spot_mv_audit()
    bs = ledger.get_by_side_breakdown()
    by_side_fee_err = abs(
        float(bs["buy_first"]["fees_rmb"])
        + float(bs["sell_first"]["fees_rmb"])
        + ledger.cum_dynamic_hedge_fees_rmb
        - ledger.cum_fees_rmb
    )
    mtm_bucket_err = abs(
        (
            ledger.cum_spot_gross_mtm_pnl_rmb
            + ledger.cum_futures_mtm_pnl_rmb
            + ledger.cum_dynamic_hedge_gross_mtm_rmb
        )
        - ledger.cum_gross_mtm_pnl_rmb
    )
    elapsed_s = time.perf_counter() - t0
    if ledger.event_count < target_events:
        raise RuntimeError(f"fuzzing 事件数不足: {ledger.event_count} < {target_events}")

    return {
        "seed": int(seed),
        "sell_first_mode": str(sell_first_mode),
        "tight_cash_d1_stress": bool(tight_cash_d1_stress),
        "intraday_margin_credit_rmb": float(intraday_margin_credit_rmb),
        "allow_intraday_futures_hedge": bool(allow_intraday_futures_hedge),
        "target_events": target_events,
        "actual_events": int(ledger.event_count),
        "wall_seconds": round(elapsed_s, 4),
        "events_per_second": round(ledger.event_count / max(elapsed_s, 1e-9), 1),
        "max_conservation_err_rmb": float(ledger.max_conservation_err_rmb),
        "fsum_audit_max_diff_rmb": float(fsum_max_diff),
        "by_side_fee_reconciliation_err_rmb": float(by_side_fee_err),
        "mtm_bucket_reconciliation_err_rmb": float(mtm_bucket_err),
        "min_free_cash_rmb": float(ledger.min_free_cash_rmb),
        "peak_reserved_buyback_cash_rmb": float(ledger.peak_reserved_buyback_cash_rmb),
        "peak_pending_buy_frozen_cash_rmb": float(ledger.peak_pending_buy_frozen_cash_rmb),
        "relay_funded_buys_count": int(ledger.relay_funded_buys_count),
        "blocked_buy_first_count": int(blocked_buy_first_count),
        "margin_funded_buys_count": int(ledger.margin_funded_buys_count),
        "peak_margin_borrowed_rmb": float(ledger.peak_margin_borrowed_rmb),
        "peak_overnight_margin_borrowed_rmb": float(ledger.peak_overnight_margin_borrowed_rmb),
        "overnight_margin_carry_events": int(ledger.overnight_margin_carry_events),
        "cum_margin_interest_rmb": float(ledger.cum_margin_interest_rmb),
        "dynamic_hedge_trades_count": int(ledger.dynamic_hedge_trades_count),
        "dynamic_hedge_fees_rmb": float(ledger.cum_dynamic_hedge_fees_rmb),
        "dynamic_hedge_slippage_rmb": float(ledger.cum_dynamic_hedge_slippage_rmb),
        "f5_locked_events": int(ledger.f5_locked_events),
        "margin_call_events": int(ledger.margin_call_events),
        "reserve_topup_shortfall_events": int(ledger.reserve_topup_shortfall_events),
        "peak_reserve_deficit_rmb": float(ledger.peak_reserve_deficit_rmb),
        "forced_underweight_events": int(ledger.forced_underweight_events),
        "underweight_gt_1_lot_events": int(ledger.underweight_gt_1_lot_events),
        "peak_underweight_notional_rmb": float(ledger.peak_underweight_notional_rmb),
        "underweight_recovered_shares": int(ledger.underweight_recovered_shares),
        "filled_entries": int(ledger.filled_entries),
        "filled_exits": int(ledger.filled_exits),
        "passed": bool(
            ledger.max_conservation_err_rmb < EQUITY_CONSERVATION_TOL_RMB
            and fsum_max_diff < EQUITY_CONSERVATION_TOL_RMB
            and by_side_fee_err < EQUITY_CONSERVATION_TOL_RMB
            and mtm_bucket_err < EQUITY_CONSERVATION_TOL_RMB
            and ledger.min_free_cash_rmb >= 0.0
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-contracts", help="核验冻结文件哈希、AST 零裸读、20 组 book.json、直方图与 TrialLedger 底数")
    p_val.add_argument("--contracts-json", type=Path, required=True)
    p_val.add_argument("--book-json", type=Path, required=True)
    p_val.add_argument("--events-json", type=Path, default=None)
    p_val.add_argument("--clock-json", type=Path, default=None)
    p_val.add_argument("--xshe-trial-ledger", type=Path, default=None)
    p_val.add_argument("--xshg-trial-ledger", type=Path, default=None)
    p_val.add_argument("--use-clock-fallback", action="store_true")
    p_val.add_argument("--work-dir", type=Path, default=None)

    p_spd = sub.add_parser("benchmark-speed-gate", help="运行 4 核心模式 + D-1 压力 10k 事件 fuzzing 与 42 臂 308 日外推速度门")
    p_spd.add_argument("--out-dir", type=Path, required=True)
    p_spd.add_argument("--book-json", type=Path, required=True)
    p_spd.add_argument("--events-json", type=Path, default=None)
    p_spd.add_argument("--clock-json", type=Path, default=None)
    p_spd.add_argument("--fuzz-events", type=int, default=10_000)
    p_spd.add_argument("--race-days", type=int, default=10)
    p_spd.add_argument("--use-clock-fallback", action="store_true")

    p_cur = sub.add_parser("scan-warmup-curves", help="预热期 (<=2024-06-28, 0 OOF) 两条物理诊断拐点曲线扫描")
    p_cur.add_argument("--out-dir", type=Path, required=True)
    p_cur.add_argument("--book-json", type=Path, required=True)
    p_cur.add_argument("--events-json", type=Path, default=None)
    p_cur.add_argument("--clock-json", type=Path, default=None)
    p_cur.add_argument("--signal-parquet", type=Path, default=None)
    p_cur.add_argument("--n-synthetic-days", type=int, default=12)
    p_cur.add_argument("--target-ticket-rmb", type=float, default=30_000.0)
    p_cur.add_argument("--curve-b-spot-ratio", type=float, default=0.95)
    p_cur.add_argument("--use-clock-fallback", action="store_true")

    p_fm = sub.add_parser("run-formal-matrix", help="运行 7×(4 现实架构 + Wave 2 Legacy 100k Taker + 可选 100/0) 正式评估矩阵")
    p_fm.add_argument("--out-dir", type=Path, required=True)
    p_fm.add_argument("--book-json", type=Path, required=True)
    p_fm.add_argument("--events-json", type=Path, default=None)
    p_fm.add_argument("--clock-json", type=Path, default=None)
    p_fm.add_argument("--signal-parquet", type=Path, default=None)
    p_fm.add_argument("--warmup-curves-json", type=Path, default=None)
    p_fm.add_argument("--n-synthetic-days", type=int, default=15)
    p_fm.add_argument("--target-ticket-rmb", type=float, default=30_000.0)
    p_fm.add_argument("--min-notional-mode", type=str, default="sliced_20k_30k", choices=("auto", "sliced_20k_30k", "legacy_100k_parity"))
    p_fm.add_argument("--include-100-0-diagnostic", action="store_true")
    p_fm.add_argument("--use-clock-fallback", action="store_true")

    p_race = sub.add_parser("run-race", help="运行 7 底仓 × 双标准化现金制度（或 --formal-matrix 切换 v3 正式矩阵）")
    p_race.add_argument("--out-dir", type=Path, required=True)
    p_race.add_argument("--book-json", type=Path, required=True)
    p_race.add_argument("--events-json", type=Path, default=None)
    p_race.add_argument("--clock-json", type=Path, default=None)
    p_race.add_argument("--signal-parquet", type=Path, default=None)
    p_race.add_argument("--warmup-curves-json", type=Path, default=None)
    p_race.add_argument("--formal-matrix", action="store_true")
    p_race.add_argument("--n-synthetic-days", type=int, default=15)
    p_race.add_argument("--target-ticket-rmb", type=float, default=30_000.0)
    p_race.add_argument("--min-notional-mode", type=str, default="auto", choices=("auto", "sliced_20k_30k", "legacy_100k_parity"))
    p_race.add_argument("--include-100-0-diagnostic", action="store_true")
    p_race.add_argument("--use-clock-fallback", action="store_true")
    return parser


def _resolve_ack_lag(
    events_json: Path | None,
    clock_json: Path | None,
    use_clock_fallback: bool,
) -> dict[str, Any]:
    e_doc = json.loads(events_json.read_text(encoding="utf-8")) if events_json and events_json.is_file() else None
    c_doc = json.loads(clock_json.read_text(encoding="utf-8")) if clock_json and clock_json.is_file() else None
    return estimate_ack_lag_ns_from_histogram(
        e_doc,
        quantile=0.95,
        metric_prefix="trade.latency",
        min_ack_lag_ns=DEFAULT_ACK_LAG_NS,
        clock_doc=c_doc,
        use_clock_fallback=use_clock_fallback,
    )


def _load_race_inputs(
    *,
    signal_parquet: Path | None,
    book_model: BookSliceImpactModel,
    n_synthetic_days: int,
    target_ticket_rmb: float,
) -> dict[str, Any]:
    if signal_parquet is not None:
        cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
        sigs = load_track_c_signal_stream_sealed(signal_parquet, catalog=cat, max_date=DEV_MAX_DATE)
        dates = sorted({s.date for s in sigs})
        universe: dict[str, dict[str, Any]] = {}
        by_slice: dict[str, set[str]] = {s: set() for s in MANDATORY_PORTFOLIO_SLICES}
        for s in sigs:
            px = float(s.ref_price if s.ref_price is not None else 10.0)
            universe.setdefault(s.code, {
                "market": s.market,
                "board": s.board,
                "native_pool": "other" if s.pool_slice == "NON_INDEX_LIQUID" else s.pool_slice.lower(),
                "init_px": px,
            })
            if s.pool_slice in by_slice:
                by_slice[s.pool_slice].add(s.code)
        slice_weights = {}
        for s_name, c_set in by_slice.items():
            chosen = sorted(c_set) if c_set else sorted(universe)
            w = 1.0 / len(chosen)
            slice_weights[s_name] = {c: w for c in chosen}
        return {
            "dates": dates,
            "universe": universe,
            "slice_weights": slice_weights,
            "signals": sigs,
            "daily_close_marks": {},
            "daily_limit_ups": {},
            "daily_limit_downs": {},
            "daily_futures_marks": None,
            "daily_spot_index_marks": None,
            "intraday_futures_marks": None,
            "data_source": "sealed_track_c_v1_1_parquet",
            "custom_basket_meta": None,
            "stress_day": None,
        }
    synth = generate_synthetic_multiday_universe_and_signals(
        n_days=n_synthetic_days,
        book_model=book_model,
        target_ticket_rmb=target_ticket_rmb,
        include_stress_day=True,
    )
    synth["data_source"] = "synthetic_warmup_le_2024_06_28"
    return synth


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate-contracts":
        res = verify_track_d_contracts(
            contracts_json=args.contracts_json,
            book_json=args.book_json,
            events_json=args.events_json,
            clock_json=args.clock_json,
            use_clock_fallback=args.use_clock_fallback,
            xshe_trial_ledger=args.xshe_trial_ledger,
            xshg_trial_ledger=args.xshg_trial_ledger,
        )
        if args.work_dir is not None:
            _write_json_checked(args.work_dir / "contracts_validation_receipt.json", res)
            write_sha256sums_and_audit_zero_codes(args.work_dir)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "benchmark-speed-gate":
        book_doc = json.loads(args.book_json.read_text(encoding="utf-8"))
        book_model = BookSliceImpactModel(book_doc)
        ack_info = _resolve_ack_lag(args.events_json, args.clock_json, args.use_clock_fallback)
        ack_ns = int(ack_info["effective_ack_lag_ns"])

        fuzz_res = run_random_conservation_fuzz(n_events=args.fuzz_events, ack_lag_ns=ack_ns)
        fuzz_locked_res = run_random_conservation_fuzz(
            n_events=args.fuzz_events,
            seed=20261224,
            ack_lag_ns=ack_ns,
            sell_first_mode=SELL_FIRST_MODE_LOCKED_NO_RELAY,
        )
        fuzz_margin_res = run_random_conservation_fuzz(
            n_events=args.fuzz_events,
            seed=20261226,
            ack_lag_ns=ack_ns,
            sell_first_mode=SELL_FIRST_MODE_STRICT,
            intraday_margin_credit_rmb=30_000_000.0,
            overnight_borrow_apr=DEFAULT_OVERNIGHT_BORROW_APR,
        )
        fuzz_hedge_res = run_random_conservation_fuzz(
            n_events=args.fuzz_events,
            seed=20261227,
            ack_lag_ns=ack_ns,
            sell_first_mode=SELL_FIRST_MODE_STRICT,
            allow_intraday_futures_hedge=True,
        )
        fuzz_d1_stress_res = run_random_conservation_fuzz(
            n_events=args.fuzz_events,
            seed=20261225,
            ack_lag_ns=ack_ns,
            sell_first_mode=SELL_FIRST_MODE_STRICT,
            tight_cash_d1_stress=True,
        )

        synth = generate_synthetic_multiday_universe_and_signals(
            n_days=args.race_days,
            book_model=book_model,
            target_ticket_rmb=30_000.0,
            include_stress_day=True,
        )
        t_race = time.perf_counter()
        matrix_res = run_formal_oof_evaluation_matrix(
            dates=synth["dates"],
            universe=synth["universe"],
            slice_weights=synth["slice_weights"],
            signals=synth["signals"],
            daily_close_marks=synth["daily_close_marks"],
            daily_limit_ups=synth["daily_limit_ups"],
            daily_limit_downs=synth["daily_limit_downs"],
            daily_futures_marks=synth["daily_futures_marks"],
            daily_spot_index_marks=synth["daily_spot_index_marks"],
            intraday_futures_marks=synth["intraday_futures_marks"],
            slices=MANDATORY_PORTFOLIO_SLICES,
            include_100_0_diagnostic=True,
            ack_lag_ns=ack_ns,
            book_model=book_model,
        )
        race_wall_s = time.perf_counter() - t_race
        per_arm_day_s = race_wall_s / float(matrix_res["total_arms"] * matrix_res["n_days"])
        proj_308d_15arm_s = per_arm_day_s * 308.0 * 15.0
        proj_308d_28arm_s = per_arm_day_s * 308.0 * 28.0
        proj_308d_42arm_s = per_arm_day_s * 308.0 * 42.0
        rss_gib = float(psutil.Process().memory_info().rss) / float(1024**3)
        all_fuzz = (fuzz_res, fuzz_locked_res, fuzz_margin_res, fuzz_hedge_res, fuzz_d1_stress_res)
        max_err = max(
            max(float(f["max_conservation_err_rmb"]) for f in all_fuzz),
            float(matrix_res["max_conservation_err_rmb"]),
        )
        max_side_err = float(matrix_res["max_side_reconciliation_err_rmb"])
        max_four_col_err = float(matrix_res["max_four_col_reconciliation_err_rmb"])
        passed = bool(
            all(f["passed"] for f in all_fuzz)
            and max_err < EQUITY_CONSERVATION_TOL_RMB
            and max_side_err < EQUITY_CONSERVATION_TOL_RMB
            and max_four_col_err < EQUITY_CONSERVATION_TOL_RMB
            and proj_308d_42arm_s < 600.0
            and rss_gib < 4.0
        )

        receipt: dict[str, Any] = {
            "schema": "t0fp.wave3.track_d_speed_gate.v3",
            "database_queries": 0,
            "oof_days_touched": 0,
            "trial_budget_consumed": 0,
            "ack_lag_estimation": ack_info,
            "fuzz_10k_benchmark": fuzz_res,
            "fuzz_10k_locked_no_relay": fuzz_locked_res,
            "fuzz_10k_margin_intraday_credit": fuzz_margin_res,
            "fuzz_10k_dynamic_futures_hedge": fuzz_hedge_res,
            "fuzz_10k_d1_stress": fuzz_d1_stress_res,
            "multi_arm_race_benchmark": {
                "n_days": matrix_res["n_days"],
                "total_arms": matrix_res["total_arms"],
                "total_signals": len(synth["signals"]),
                "total_ledger_events": matrix_res["total_ledger_events"],
                "wall_seconds": round(race_wall_s, 4),
                "ms_per_arm_day": round(per_arm_day_s * 1000.0, 3),
                "projected_308d_15arm_wall_s": round(proj_308d_15arm_s, 2),
                "projected_308d_28arm_wall_s": round(proj_308d_28arm_s, 2),
                "projected_308d_42arm_wall_s": round(proj_308d_42arm_s, 2),
                "max_conservation_err_rmb": float(matrix_res["max_conservation_err_rmb"]),
                "max_side_reconciliation_err_rmb": max_side_err,
                "max_four_col_reconciliation_err_rmb": max_four_col_err,
            },
            "peak_rss_gib": round(rss_gib, 4),
            "max_conservation_err_rmb": max_err,
            "max_side_reconciliation_err_rmb": max_side_err,
            "max_four_col_reconciliation_err_rmb": max_four_col_err,
            "passed": passed,
        }
        _write_json_checked(args.out_dir / "speed_gate_receipt.json", receipt)
        write_sha256sums_and_audit_zero_codes(args.out_dir)
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), flush=True)
        if not passed:
            raise RuntimeError(
                f"轨 D v3 工程速度门未通过: passed={passed}, max_err={max_err}, "
                f"max_four_col_err={max_four_col_err}, proj_42arm={proj_308d_42arm_s:.2f}s"
            )
        return 0

    if args.command == "scan-warmup-curves":
        book_doc = json.loads(args.book_json.read_text(encoding="utf-8"))
        book_model = BookSliceImpactModel(book_doc)
        ack_info = _resolve_ack_lag(args.events_json, args.clock_json, args.use_clock_fallback)
        ack_ns = int(ack_info["effective_ack_lag_ns"])
        inp = _load_race_inputs(
            signal_parquet=args.signal_parquet,
            book_model=book_model,
            n_synthetic_days=args.n_synthetic_days,
            target_ticket_rmb=args.target_ticket_rmb,
        )
        curves = scan_warmup_capital_curves(
            dates=inp["dates"],
            universe=inp["universe"],
            slice_weights=inp["slice_weights"],
            signals=inp["signals"],
            daily_close_marks=inp["daily_close_marks"],
            daily_limit_ups=inp["daily_limit_ups"],
            daily_limit_downs=inp["daily_limit_downs"],
            daily_futures_marks=inp["daily_futures_marks"],
            daily_spot_index_marks=inp["daily_spot_index_marks"],
            slices=MANDATORY_PORTFOLIO_SLICES,
            curve_b_spot_ratio=args.curve_b_spot_ratio,
            ack_lag_ns=ack_ns,
            target_ticket_rmb=args.target_ticket_rmb,
        )
        curves["data_source"] = inp["data_source"]
        curves["database_queries"] = 0
        curves["ack_lag_estimation"] = ack_info
        out_path = args.out_dir / "warmup_capital_curves_receipt.json"
        _write_json_checked(out_path, curves)
        sums = write_sha256sums_and_audit_zero_codes(args.out_dir)
        print(json.dumps({
            "command": "scan-warmup-curves",
            "status": "ok",
            "out_file": str(out_path),
            "max_date": curves["max_date"],
            "oof_days_touched": curves["oof_days_touched"],
            "max_conservation_err_rmb": curves["max_conservation_err_rmb"],
            "max_four_col_reconciliation_err_rmb": curves["max_four_col_reconciliation_err_rmb"],
            "sha256sums": str(sums),
        }, ensure_ascii=False), flush=True)
        return 0

    if args.command == "run-formal-matrix" or (args.command == "run-race" and args.formal_matrix):
        book_doc = json.loads(args.book_json.read_text(encoding="utf-8"))
        book_model = BookSliceImpactModel(book_doc)
        ack_info = _resolve_ack_lag(args.events_json, args.clock_json, args.use_clock_fallback)
        ack_ns = int(ack_info["effective_ack_lag_ns"])
        inp = _load_race_inputs(
            signal_parquet=args.signal_parquet,
            book_model=book_model,
            n_synthetic_days=args.n_synthetic_days,
            target_ticket_rmb=args.target_ticket_rmb,
        )
        warmup_doc = (
            json.loads(args.warmup_curves_json.read_text(encoding="utf-8"))
            if args.warmup_curves_json is not None and args.warmup_curves_json.is_file()
            else None
        )
        matrix = run_formal_oof_evaluation_matrix(
            dates=inp["dates"],
            universe=inp["universe"],
            slice_weights=inp["slice_weights"],
            signals=inp["signals"],
            daily_close_marks=inp["daily_close_marks"],
            daily_limit_ups=inp["daily_limit_ups"],
            daily_limit_downs=inp["daily_limit_downs"],
            daily_futures_marks=inp["daily_futures_marks"],
            daily_spot_index_marks=inp["daily_spot_index_marks"],
            intraday_futures_marks=inp["intraday_futures_marks"],
            warmup_curves_receipt=warmup_doc,
            slices=MANDATORY_PORTFOLIO_SLICES,
            include_100_0_diagnostic=args.include_100_0_diagnostic,
            ack_lag_ns=ack_ns,
            target_ticket_rmb=args.target_ticket_rmb,
            min_notional_mode=args.min_notional_mode,
            book_model=book_model,
        )
        matrix["data_source"] = inp["data_source"]
        matrix["database_queries"] = 0
        matrix["trial_budget_consumed"] = 0
        matrix["ack_lag_estimation"] = ack_info
        matrix["custom_basket_meta"] = inp["custom_basket_meta"]
        matrix["stress_day"] = inp["stress_day"]
        out_name = "formal_matrix_receipt.json" if args.signal_parquet is not None else "synthetic_formal_matrix_receipt.json"
        _write_json_checked(args.out_dir / out_name, matrix)
        sums = write_sha256sums_and_audit_zero_codes(args.out_dir)
        print(json.dumps({
            "command": "run-formal-matrix",
            "status": "ok",
            "out_file": str(args.out_dir / out_name),
            "total_arms": matrix["total_arms"],
            "n_days": matrix["n_days"],
            "oof_days_touched": matrix["oof_days_touched"],
            "max_conservation_err_rmb": matrix["max_conservation_err_rmb"],
            "max_four_col_reconciliation_err_rmb": matrix["max_four_col_reconciliation_err_rmb"],
            "sha256sums": str(sums),
        }, ensure_ascii=False), flush=True)
        return 0

    if args.command == "run-race":
        book_doc = json.loads(args.book_json.read_text(encoding="utf-8"))
        book_model = BookSliceImpactModel(book_doc)
        ack_info = _resolve_ack_lag(args.events_json, args.clock_json, args.use_clock_fallback)
        ack_ns = int(ack_info["effective_ack_lag_ns"])
        inp = _load_race_inputs(
            signal_parquet=args.signal_parquet,
            book_model=book_model,
            n_synthetic_days=args.n_synthetic_days,
            target_ticket_rmb=args.target_ticket_rmb,
        )
        out_name = "race_receipt.json" if args.signal_parquet is not None else "synthetic_race_receipt.json"
        race = run_fair_portfolio_race(
            dates=inp["dates"],
            universe=inp["universe"],
            slice_weights=inp["slice_weights"],
            signals=inp["signals"],
            daily_close_marks=inp["daily_close_marks"],
            daily_limit_ups=inp["daily_limit_ups"],
            daily_limit_downs=inp["daily_limit_downs"],
            daily_futures_marks=inp["daily_futures_marks"],
            daily_spot_index_marks=inp["daily_spot_index_marks"],
            slices=MANDATORY_PORTFOLIO_SLICES,
            include_100_0_diagnostic=args.include_100_0_diagnostic,
            ack_lag_ns=ack_ns,
            target_ticket_rmb=args.target_ticket_rmb,
            min_notional_mode=args.min_notional_mode,
        )
        race["data_source"] = inp["data_source"]
        race["database_queries"] = 0
        race["trial_budget_consumed"] = 0
        race["ack_lag_estimation"] = ack_info
        race["custom_basket_meta"] = inp["custom_basket_meta"]
        race["stress_day"] = inp["stress_day"]
        _write_json_checked(args.out_dir / out_name, race)
        sums = write_sha256sums_and_audit_zero_codes(args.out_dir)
        print(json.dumps({
            "command": "run-race",
            "status": "ok",
            "out_file": str(args.out_dir / out_name),
            "total_arms": race["total_arms"],
            "n_days": race["n_days"],
            "oof_days_touched": race["oof_days_touched"],
            "max_conservation_err_rmb": race["max_conservation_err_rmb"],
            "max_four_col_reconciliation_err_rmb": race["max_four_col_reconciliation_err_rmb"],
            "sha256sums": str(sums),
        }, ensure_ascii=False), flush=True)
        return 0

    raise ValueError(f"未知子命令: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
