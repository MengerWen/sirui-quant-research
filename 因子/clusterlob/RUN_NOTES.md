# ClusterLOB C1 Run Notes

> 数据访问说明（2026-07-16）：本文件保留历史研究结果。当前 `mvp` 以交易日为调度单位，
> 同日三表各读取一次并在内存按 code 分发；standardized rows、event records、midpoints 等
> raw-like 对象始终只驻留内存。历史命令不构成真实 Doris 重跑授权。

Scope: ClusterLOB-style detection/attribution only. This package intentionally does not implement PnL, SR, Sortino, Calmar, hit-rate, PPT, strategy selection, or any backtest logic.

## Engineering Decisions

- Full-depth book source: `lv2_snapshot_workspace/src/snapshot/OrderBook` is reused directly. Features are computed before each order is applied to the book.
- Sorting key: unified event stream sorted by `(channel_no, seq)` through the existing snapshot event builder.
- Time key: `data_time` converted to Asia/Shanghai by the snapshot event builder. `received_time` is not used for replay.
- Cluster universe: `L` and `U` orders only. `M` orders do not enter the 6-feature clustering path.
- Standardization: causal rolling z-score, default `window=100`, `min_window=100`, `include_current=true`; zero standard deviation maps to zero.
- K-means: sklearn is used when available; the package also includes a deterministic K-means++ fallback for environments without sklearn.
- MVP train/test CLI: `clusterlob ... mvp --save` reads `train_dates` and `test_dates` from config, writes aggregated parquet, centroids, heatmaps, lifecycle/event composition figures, cluster health, and `REPORT.md`.
- Cluster degeneration: every assigned code-date emits a health table with `ok/small/empty` status at the 1% threshold so a 2-cluster outcome is not silent.
- Run isolation: mvp artifacts write to `outputs/<run_name>/`; `mvp_smoke` and `phase_a_000001` no longer overwrite each other.
- Prepared-day raw-like cache has been disabled: standardized order rows, event records, and midpoint streams remain in memory only; resumability is tracked through derived-artifact and scheduler manifests.

## Initial Ord-Type Audit

Sample: `000001`, `2024-01-02`, raw order table.

- `n_orders`: 90789
- `ord_type_counts`: `L=90700`, `M=88`, `U=1`
- `mean(price == 0)`: 0.0009142076683298638

This supports the MVP default that `L` dominates, `U` is rare but allowed, and `M` is excluded from 6-feature clustering.

## MVP Smoke Run

Command:

```bash
export PYTHONPATH=src
python -m clusterlob.cli --config configs/mvp_smoke.yaml mvp --save
```

Inputs:

- reference/universe: `000001`
- train date: `2024-01-02`
- test date: `2024-01-03`
- centroid hash: `c08aec8366b30f18`
- sklearn available: `False` (numpy K-means++ fallback used)

Observed outputs:

- train clustered orders: 84682
- test clustered orders: 64894
- train/test correlation rows: 18 / 18
- cluster health rows: 6, all `ok`
- synthetic recovery: `synthetic_twap_buy_join_best` recovered 60/60 into cluster `0`
- output directory: `outputs/mvp_smoke`
- figures written: train/test correlation heatmaps, feature mean/median heatmaps, event composition, PCA scatter, OFI decomposition, stability entropy/max-affiliation, lifecycle/cancel boxplot, sample order replay, synthetic recovery confusion.

Smoke-run cluster shares:

| split | date | cluster 0 | cluster 1 | cluster 2 |
|---|---:|---:|---:|---:|
| train | 2024-01-02 | 0.803288 | 0.117652 | 0.079060 |
| test | 2024-01-03 | 0.817518 | 0.098653 | 0.083829 |

## Phase A Config

`configs/phase_a_000001.yaml` defines the planned single-stock Phase A run:

- stock: `000001`
- train dates: first 15 trading days from `2024-01-02` through `2024-01-22`
- test dates: next 5 trading days from `2024-01-23` through `2024-01-29`
- output directory: `outputs/phase_a_000001`
- prepared cache: enabled

## Phase A Completed Run

Command:

```bash
export PYTHONPATH=src
python -m clusterlob.cli --config configs/phase_a_000001.yaml mvp --save
```

Observed outputs:

- centroid hash: `902b4ed93b75c019`
- train clustered orders: 1,153,163
- test clustered orders: 534,334
- train/test correlation rows: 18 / 18
- cluster health rows: 60, all `ok`
- synthetic recovery: `synthetic_twap_buy_join_best` recovered 33/60 into cluster `0` (`recovery_rate=0.55`)
- evidence summary: `outputs/phase_a_000001/EVIDENCE_SUMMARY.md`

## FIX1 修订记录

Command:

```bash
export PYTHONPATH=src
python -m clusterlob.cli --config configs/phase_a_000001.yaml mvp --save
```

Implemented from `CODEX_PLAN_C1_FIX1_2026-07-03.md`:

- P1: `standardize.py` now applies configurable `log1p` before rolling z-score on `V/Tm/T1/Tprev/SBS/OBS`; raw feature columns remain unchanged. Configs default to `transform: log1p`, and prepared cache flavor now includes `log1p_tmv2` to avoid stale-cache contamination.
- P2: `naming.py` now emits structured names with `basis`, profile/correlation suggestions, `naming_agreement`, `corr_value`, and `mechanical_flag`. Correlation naming uses `min_abs_corr=0.10`; total-OFI mechanical clusters are not used as directional evidence and can remain `indistinguishable`.
- P3: synthetic recovery now reports `base_rate` and `lift`, adds `null_agent_same_side_real_L`, and uses three synthetic prototypes (`twap`, `vwap`, `pov`) with `n=200` each.
- P4: `returns.py` computes FREB to the full-day last bucket, while CONR/FRNB remain session-local.
- P5: `book_state.py` updates mid-change state after every applied order/trade/cancel event, so `Tm` reflects trade/cancel-induced mid moves before the next order.
- P6: stability figure output is renamed to `cluster_stability_entropy.png`; ARI wording is removed.
- P7: added optional sklearn parity test for the numpy K-means fallback; rq still reports `used_sklearn=False`.

FIX1 Phase A observed outputs:

- centroid hash: `04673e224cba813f` (old: `902b4ed93b75c019`)
- train clustered orders: `1,153,163`; test clustered orders: `534,334`
- train shares: cluster0 `0.441470`, cluster1 `0.247696`, cluster2 `0.310834`
- test shares: cluster0 `0.412025`, cluster1 `0.253254`, cluster2 `0.334721`
- old degeneracy `0.73 / 0.19 / 0.08` is resolved; max train share is below `0.6`
- train naming:
  - cluster0: `opportunistic`, basis `correlation`, corr `0.282736`, mechanical `False`
  - cluster1: `market_making`, basis `profile`, correlation side-note `directional`, mechanical `False`
  - cluster2: `indistinguishable`, basis `none`, mechanical `True`
- synthetic recovery:
  - null same-side real L: lift `0.967624` (`uninformative`)
  - TWAP join best: lift `1.564830` (`enriched`)
  - VWAP passive 1 tick: lift `1.780278` (`enriched`)
  - POV cross 1 tick: lift `3.298982` (`enriched`)
- REPORT and EVIDENCE_SUMMARY were rewritten with the FIX1 conclusion gate: max cluster share < `0.6`, explicit naming basis, and synthetic lift above null.

Verification:

- Historical verification: `python -m pytest` produced `24 passed, 1 skipped`.

## FIX2 sklearn 正典重跑与 fallback 对拍记录

Environment update:

- The historical research environment used `umap-learn 0.5.12` and `pynndescent 0.6.0`; install equivalent dependencies in the server virtual environment before reproducing that run.
- Runtime versions recorded in REPORT: Python `3.14.6`, numpy `2.4.6`, pandas `2.3.3`, scipy `1.18.0`, scikit-learn `1.9.0`, pyarrow `24.0.0`.
- Added `--require-sklearn`; canonical Phase A runs now fail fast if sklearn is unavailable. Non-canonical runs still warn and use the deterministic numpy fallback.

Command:

```bash
export PYTHONPATH=src
python -m clusterlob.cli --config configs/phase_a_000001.yaml mvp --save --require-sklearn
```

Notes:

- The old `log1p_tmv2` prepared cache flavor was not present on disk, so this run rebuilt and wrote the current prepared cache before fitting. The rerun stayed within `000001` Phase A.
- `outputs/phase_a_000001/centroids_reference_fallback_FIX1.npy` preserves the FIX1 fallback centroids before overwrite.
- `cluster_stability_ari_entropy.png` was physically absent after the run; REPORT figures list only `cluster_stability_entropy.png`.
- `cluster_umap.png` is now produced.

Sklearn canonical outputs:

- centroid hash: `800d4fa624ebbb7f`
- `used_sklearn`: `True`
- train shares: cluster0 `0.247317`, cluster1 `0.310976`, cluster2 `0.441707`
- test shares: cluster0 `0.252913`, cluster1 `0.334809`, cluster2 `0.412278`
- train naming:
  - cluster0: `market_making`, basis `profile`, correlation side-note `directional`, mechanical `False`
  - cluster1: `directional`, basis `profile`, correlation `indistinguishable`, mechanical `True`
  - cluster2: `opportunistic`, basis `correlation`, corr `0.283105`, mechanical `False`

Fallback vs sklearn parity:

- fallback centroid hash: `04673e224cba813f`
- sklearn centroid hash: `800d4fa624ebbb7f`
- nearest centroid pairs: fallback `0 -> 2` distance `0.004938`; fallback `1 -> 0` distance `0.003637`; fallback `2 -> 1` distance `0.004535`
- mean nearest centroid distance: `0.004370`; max nearest centroid distance: `0.004938`
- train-label ARI on the same eligible train orders: `0.997663`
- decision: ARI is above `0.95`, so fallback and sklearn are substantively equivalent; historical FIX1 results remain valid, with this run serving as the sklearn canonical artifact.

Synthetic recovery, old fallback vs new sklearn:

| agent | old best cluster | old lift | new best cluster | new lift | interpretation |
|---|---:|---:|---:|---:|---|
| null_agent_same_side_real_L | 0 | 0.967624 | 2 | 0.967595 | uninformative |
| synthetic_twap_buy_join_best | 0 | 1.564830 | 2 | 1.530766 | enriched |
| synthetic_vwap_buy_passive_1tick | 0 | 1.780278 | 2 | 1.780224 | enriched |
| synthetic_pov_buy_cross_1tick | 2 | 3.298982 | 1 | 3.295799 | enriched |

Cluster-image update:

- Label permutation maps old fallback cluster `2` to sklearn cluster `1`.
- Sklearn cluster `1` has `at_best_share=0.997738`, median `Tm=210 ms`, median `fill_ratio=1.0`, and trade-dominant event mix (`event_trade_share=0.679867`), so the FIX2 aggressive/directional profile rule is supported.
- The same cluster remains `mechanical_flag=True`; therefore directional naming is profile-based and not claimed from return correlation.

Verification:

- Historical verification: `python -m pytest` produced `26 passed`.
