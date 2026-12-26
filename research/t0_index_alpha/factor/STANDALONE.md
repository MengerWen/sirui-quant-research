# 逐帧盘口方向的独立工程入口

## 函数级复用决定

| 环节 | 复用、边界和验证 |
| --- | --- |
| 输入 | window_join.read 只负责回读已签收的双市日片，复用 run_window 与 window_signal.verify 的逐帧复算、严格时钟和 raw-r-v1 证明。无需加载旧预测。用无 T 的合成日片和无序号反例验证。 |
| 冻结 | 沿用 adapter.KEY、GRID、_concordance 和 window_signal.NAME。重核方向与时点，按同日同刻、市场、板块和方向分别排序。同键同证据合一，冲突拒收。针对单股及跨股未来入场报价投毒复核名单。 |
| 分配 | join.selector.rank 与 allocate 已有事前排序、资金和整数股约束。只在分配边界接收调用方提供的真实分期元数据，联测以合成账户核对传递。独立规则不调用 attach、不读模型分数、不进入主矩阵。 |
| 持久化 | 复用 run_window.digest、sign、atomic_write_bytes 和 file_sha256。日片常驻内存，向量化投影与排序，单写者按日签收。用崩溃重入、分片篡改与同参复跑核验。工程测试仅保存于 factor/.verify。 |

## 复现

在仓库根目录，按 WINDOWS.md 生成逐帧因子日片。输入为该目录和从独立验收记录取得的因子 summary.json 的 SHA256。沿用原三日工程门和 raw-r-v1 契约。以下命令连续执行两次，核对输出总回执摘要相同。

```sh
export PYTHONPATH="$PWD:$PWD/因子/algobench/src:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python -B -m research.t0_index_alpha.factor.standalone \
  --input "$factor_out" --summary-sha256 "$factor_summary_sha" --out "$independent"
```

三张日表均为 Parquet，每个交易日单独签收。只消费已验签的同日全市场窗口。身份、来源和窗口由签收链追溯，上游文件摘要不参与排名和意图编号。

| 文件后缀 | 含义 |
| --- | --- |
| events | 全部事前双向事件。date、exchange、code、decision_ns、event_id、side 为唯一键。含 board、trigger、group、rule_id、intent_id、direction、alignment、strength、timely_proven、eligible、reason、rank。pre_event_ns、source_received_ns、feature_available_ns 为北京时间日内纳秒，evidence_sha256、window_sha256 分别指向事前证据和逐帧窗口。缺证不填时钟和强度。 |
| candidates | 固定网格和独立锚点中严格及时且强度为正的所有意图。买先为 +1，卖先为 −1。alignment 为共振原值，strength 为乘方向后的原始强度。零强度与反向分别记 neutral 和 opposite。按日、时刻、市场、板块及方向分池，强度降序，同分按证券代码和事件键升序，排名从一开始。保留所有顺位，账户决定实际数量。 |
| diagnostics | 未获资格的缺证窗口，单独保留可复算强度、来源与拒绝原因。动态和旧证据不回流。 |

## 账户衔接

独立规则标识 standalone_receipt_book_flow_15s_v1。read_candidates 核对独立入口总回执及指定开发日文件。allocation_batch 只接收已核定候选和分配方独立提供的分期证明，不提供默认折号和日期。没有分期证明时仅交候选表。合成联测按现有 selector 接口将规则标识传作 model_id，arm 为 standalone，不注册到主矩阵。按同市场同板块调用 rank，ids 取 None 沿用代码顺序。排名冻结后才把账户和时点报价传给 allocate。下例的 split 必须来自已核定的账户分期配置。

```python
from research.t0_index_alpha.factor import standalone
from research.t0_index_alpha.join.selector import HeadFirst, rank

day_rows = standalone.read_candidates(root, day, independent_summary_sha)
items = standalone.allocation_batch(day_rows, decision_ns, **split)
pool = [i for i in items if (i.exchange, i.board) == (market, board)]
ranking = rank(HeadFirst(), pool, None)
```

本地测试使用 WINDOWS.md 的 Python 路径与独立树 FACTOR_JOIN 配置。运行后核对 test_account_allocation_without_tree 和 test_join_selection 均通过。前者落盘 allocation.json。合成测试验证时点、排名、资金分配入口和重入，不进行统计判优。

```powershell
$f='research/t0_index_alpha/factor'
$v="$f/.verify/$([guid]::NewGuid())"
python -B scripts/run_windows_pytest.py --log "$v/test.log" --timeout 150 -- "$f/test_standalone.py" "$f/test_window.py" "$f/test_factor.py" "$f/test_adapter.py" -p no:cacheprovider -v --tb=short --basetemp "$v/tmp"
```
