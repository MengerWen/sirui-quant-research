# LV2 逐笔 → 100ms 快照重建：实施计划

> 这份文档是交给 Codex 执行的工程计划。它已经把"读数据阶段"得到的结论、
> 以及我在 `000001 / 2024-01-02` 上做的**关键假设验证**全部内化进来了。
> 数据源：Apache Doris 4.0.6（MySQL 协议，只读）；只允许单日、单股、明确字段查询。
> 工作区：由 `SIRUI_REPO_ROOT` 或当前仓库位置解析；服务器路径为 `/home/wenjie/hdd-store/sirui-quant-research`。
> Python：使用服务器当前激活的虚拟环境；`scripts/server-env.sh` 会自动激活 `$HOME/.venvs/sirui`（若存在）。

---

## 0. 已验证的数据事实（决定算法正确性的地基）

我在 `000001 / 2024-01-02` 上跑了验证脚本，以下结论**已被数据证实**，是整个重建逻辑的前提：

| # | 结论 | 证据 | 对实现的影响 |
|---|------|------|------------|
| 1 | **每只股票只属于一个 channel** | 000001 的 order/trade/cancel 都在 channel 2014 | 单票重建只需取该 code 全部事件，无需跨通道合并 |
| 2 | **`order_id == seq`（order 表）** | 全表 100% 相等 | 用 `order_id`（=seq）作订单主键 |
| 3 | **`seq` 是 channel 内跨三表统一、唯一、单调的序号** | 三表 seq 并集 172429 条全部唯一；按 seq 排序后 `data_time` 单调不减 | **按 `(channel_no, seq)` 合并三表 = 交易所真实事件顺序**。这是重建的命门，已确认成立 |
| 4 | **无悬挂引用** | trade.bid_id / trade.ask_id / cancel.order_id 缺失数均为 0；bid_id/ask_id 从不为 0 | 单票内部自洽，不需要跨票回查 |
| 5 | **数量守恒** | 不存在 `成交+撤单 > 原始委托量` 的订单（0 / 90789） | 可用此做对账校验 |
| 6 | **订单类型分布**（`ord_type`） | L 限价 90700；M 市价 88（其中 82 条 price=0）；U 本方最优 1（price=0） | M/U 仅占 ~0.1%，但 price 多为 0，**必须特殊处理**，否则会污染盘口（市价卖单 price=0 会变成最优卖一） |
| 7 | **市价单即时全成交** | 抽样的 M 单 filled==qty、cancelled==0 | M 单不挂簿，残量自动撤单（若有）走 cancel 表 |
| 8 | **集合竞价成交时间戳** | 开盘竞价成交全部盖 09:25:00；收盘竞价成交盖 15:00:00 | 连续竞价快照只要回放完竞价事件即可得到正确初始盘口 |

> 时间列 `data_time` 是交易所时间：当前服务器 Doris naive DATETIME 已是北京时间墙钟，原样解释；仅 tz-aware 输入转换到 `Asia/Shanghai` 后去时区；
> `received_time` 仅用于延迟分析，**不参与排序与建簿**。

---

## 1. 重建算法规格（核心，必须照此实现）

### 1.1 事件流构造
对单票：读三表 → 各加 `evtype ∈ {order, trade, cancel}` → 统一字段 → 按 `seq` 升序拼接。
统一 schema：
```
evtype, seq, code, ts(data_time), qty, price_i, side, order_id, ord_type, bid_id, ask_id
```
- `price_i = round(price * 10000)`，存 int64，全程用整数 tick 避免浮点误差。
- trade 行的 `side/order_id/ord_type` 为空；order/cancel 行的 `bid_id/ask_id` 为空。

### 1.2 维护的状态
```python
orders[order_id] = {side, price_i, remaining, resting}   # resting=是否真正挂在簿上
bid_book[price_i] = total_remaining   # 买方各价位聚合量（dict 或 SortedDict）
ask_book[price_i] = total_remaining   # 卖方各价位聚合量
```

### 1.3 三类事件处理规则
```
ON order(order_id, side, price_i, qty, ord_type):
    remaining = qty
    resting = (ord_type == 'L' and price_i > 0)      # 普通限价 → 挂簿
    if ord_type == 'U' or (ord_type != 'L' and price_i == 0):
        # 本方最优 / 缺价：把价定为本方最优价后挂簿（U 极罕见，但要正确）
        px = best_price(same_side); 若簿为空则不挂(resting=False) else price_i=px, resting=True
    if ord_type == 'M':
        resting = False                              # 市价单不挂簿，等成交/撤单扣减
    orders[order_id] = {side, price_i, remaining, resting}
    if resting: book[side][price_i] += qty

ON trade(bid_id, ask_id, qty):                       # 一笔撮合，同时扣买卖两边
    for oid in (bid_id, ask_id):
        o = orders[oid]; o.remaining -= qty
        if o.resting: book[o.side][o.price_i] -= qty; 若该价位归零则删除键

ON cancel(order_id, qty):
    o = orders[order_id]; o.remaining -= qty
    if o.resting: book[o.side][o.price_i] -= qty; 若归零则删除键
```
> **为什么"先把限价单整笔挂簿、再用 trade 扣减"是安全的**：可成交限价单（marketable limit）到达后会立刻产生同 `data_time` 的成交。快照在 100ms 网格点回放"所有 `data_time ≤ t` 的事件"，撮合是原子的（挂单与其成交同一时刻），所以网格点上永远看不到瞬时穿价。

### 1.4 100ms 快照生成（mentor：网格点取 `≤ t` 的最后状态）
- 网格（**集合竞价 + 连续竞价都要**，mentor 已确认；时段端点已用米筐实测核对，见 §6A）：
  - 开盘集合竞价 `09:15:00.000–09:24:59.900`（**竞价指示性阶段**，见 §1.6）
  - 开盘撮合后 `09:25:00.000`（已成交，盘口为撮合后正常簿）
  - 连续竞价上午 `09:30:00.000–11:30:00.000`
  - 连续竞价下午 `13:00:00.000–14:56:59.900`
  - 收盘集合竞价 `14:57:00.000–14:59:59.900`（**竞价指示性阶段**）
  - 收盘撮合后 `15:00:00.000`（已成交，正常簿）
  - 步长 100ms；`09:25:00.1–09:29:59.9`、`11:30:00.1–12:59:59.9` 为空档不取点。
- **阶段判定（精确边界，已用米筐实测确认）**：
  - `open_call`：`09:15:00 ≤ t < 09:25:00` → 指示性编码
  - `cont`：`t == 09:25:00`，`09:30:00 ≤ t < 14:57:00`，`t == 15:00:00` → 正常簿
  - `close_call`：`14:57:00 ≤ t < 15:00:00` → 指示性编码
- 算法：事件按 `seq` 顺序回放，双指针推进；到每个网格点 `t`，消费完所有 `ts ≤ t` 的事件后，快照 = 当前盘口（即 mentor 要的"≤ t 最后状态"）。`09:25:00` / `15:00:00` 因撮合成交盖在该时刻（已验证），"≤ t" 自动得到撮合后正常簿。
- **输出全部档位（mentor：每一档都要，有信息就全要）**：连续段买方按 price_i 降序、卖方升序输出所有 qty>0 的价位（全深度）。竞价段除全深度原始簿外，另算指示性编码用于对齐米筐（§1.6）。
  用 `sortedcontainers.SortedDict` 维护两侧，遍历得全深度为 O(levels)。
- 无事件的网格点 = 盘口不变 = 自动前向填充（沿用上一状态）。
- **对齐米筐的口径**：米筐历史快照是 **~3 秒 L1（5 档）** 节奏（见 §6A），不是 100ms。校验时按米筐每条快照的真实时间戳 `T`，取我们 `≤ T` 的 100ms 状态比对（边界含/不含在 Phase 2 用数据敲定，默认 `≤ T`）。我们产出 100ms 全深度，米筐只能校验前 5 档 + 竞价编码。

### 1.5 输出 schema（每行一个网格点）
全深度无损存储（变长 list 列，parquet 原生支持 `list<int>`）：
```
code, dt(Asia/Shanghai, 100ms), phase,        # phase ∈ open_call/cont/close_call
# —— 原始全深度盘口（我们真正重建出来的，连续段无交叉、竞价段为累积簿）——
bid_px[], bid_sz[],          # 全深度，best-first（买降序/卖升序），int tick
ask_px[], ask_sz[],
total_bid_sz, total_ask_sz,                    # 全簿总量
# —— 行情统计（由 trade 流累计，口径对齐米筐，见 §6A）——
last_px,        # 最近成交价；首笔成交前 = prev_close
open_px,        # 当日开盘价（开盘集合竞价撮合价）；撮合前 = 0
high_px, low_px,# 当日成交价 high/low；首笔成交前 = 0
cum_vol,        # 累计成交量（股）
cum_amt,        # 累计成交额（元）= Σ qty*price
n_trades,       # 累计成交笔数（= 处理过的 trade 行数）
# —— 集合竞价指示性编码（仅竞价段非空，用于对齐米筐 a1/b1 口径，见 §1.6）——
indic_px, indic_matched_vol, indic_imbalance  # 撮合价、可成交量、剩余不平衡量(>0买方剩余/<0卖方剩余)
```
- 价格统一存 `int tick`（`price_scale=10000`）；另存 `price_scale`、`prev_close`、`limit_up`、`limit_down` 到文件/分区元信息（这三者非逐笔可得，Phase 0A 从米筐/rqdatac 取，见 §6A）。展示时价 /10000。
- 另产一份**便于校验/查看的扁平宽表**：连续段 `bid_px_1..5 / bid_sz_1..5 / ask_*`（K=5，对齐米筐档数）由全深度裁出；竞价段按米筐编码填 `a1=b1=indic_px、a1_v=b1_v=indic_matched_vol、imbalance→a2_v或b2_v`（§1.6）。全深度列是主产物、不丢信息；宽表是和米筐逐档对比的视图。

### 1.6 集合竞价处理（mentor：竞价段也要）—— 指示性撮合是**必做**项（已被米筐实测确认）
重建分两层：①引擎照常回放 order/cancel 得到**累积簿**（竞价段只有 order/cancel、无 trade，已验证成交盖在 09:25:00 / 15:00:00）；②竞价段必须对累积簿做**集合竞价撮合**算出指示性价/量，并按米筐编码填宽表——否则对不上米筐（米筐竞价段 a1/b1 给的是撮合价，不是原始簿）。

**A. 集合竞价撮合算法（每个竞价网格点对当前累积簿求解）**
- 候选价集合 = 簿上所有买/卖价位。对每个候选价 `p`：
  `demand(p)=Σ 买单量(price≥p)`，`supply(p)=Σ 卖单量(price≤p)`，`matched(p)=min(demand,supply)`。
- 选 `indic_px = p*`：①使 `matched(p)` 最大；②并列时使 `|demand-supply|` 最小；③再并列时（SZSE 规则）取最接近参考价者（开盘参考 `prev_close`，盘中/收盘参考最近成交价）；④仍并列取较高价。
- `indic_matched_vol = matched(p*)`；`indic_imbalance = demand(p*) - supply(p*)`（>0 买方有剩余，<0 卖方有剩余）。
- 市价单(M)在竞价段并入对应方向、视为以最优可成交价参与（极少，但要计入 demand/supply）。

**B. 米筐竞价段编码（宽表对齐口径，已实测确认）**
- `a1 = b1 = indic_px`；`a1_v = b1_v = indic_matched_vol`。
- 剩余不平衡量放在**剩余方的第 2 档量**、价位填 0：`imbalance>0` → `b2_v = imbalance`（买方剩余）；`imbalance<0` → `a2_v = -imbalance`（卖方剩余）。
- 其余档（a2..a5 价、a3_v..a5_v、对侧 b/a 等）全部为 0。
- 竞价段：`open_px=0`（撮合前）、`high=low=0`、`cum_vol=cum_amt=n_trades=0`（无成交）、`last_px=prev_close`。
  （实测：09:15:00 → indic_px=9.80, matched=246000, ask 剩余 9600，记入 a2_v；09:24:57 → 9.39/626765，买方剩余 408035 记入 b2_v；收盘段同理。这些是 Phase 1 的已知答案单测用例。）

**C. 校验注意**
- 竞价段允许 `bid1 ≥ ask1`（原始累积簿交叉是正常的），§5 的"不穿价"检查只对连续竞价段生效。
- 开盘 09:15–09:20 可撤单、09:20–09:25 不可撤；引擎不必区分（cancel 表有就处理）。
- 与米筐对齐时，竞价段比 `indic_px / a1_v / 剩余量编码`；连续段比前 5 档 + last/open/high/low/cum_vol/cum_amt/n_trades。

---

## 2. 目标工程结构

```
lv2_snapshot_workspace/
  notebooks/
    01_read_data_stage.ipynb          # = 现有 lv2_read_data_stage.ipynb（移动并改名）
    02_single_stock_snapshot_demo.ipynb
    03_validation_report.ipynb
  src/snapshot/
    __init__.py
    io.py            # 读 parquet、过滤单票/单日、字段标准化、price→tick
    events.py        # 三表 → 统一事件流（按 seq 合并、加 evtype）
    orderbook.py     # OrderBook 引擎：order/trade/cancel 状态机 + 全深度（§1 规格）
    auction.py       # 集合竞价虚拟成交价/量（最大成交量撮合，§1.6，按需）
    snapshot.py      # 100ms 网格生成、全深度 + 衍生宽表输出
    sessions.py      # 交易时段/网格定义（开盘竞价/连续/收盘竞价四段）
    rqref.py         # 米筐 ground truth：rqdatac 取 000001 快照、标准化到可对比 schema
    validate.py      # §5 全部校验（含与米筐逐档对齐）
    cli.py           # 命令行：单日单票 / 多日单票 / 单日全票 / 多日批
  configs/
    default.yaml     # 路径、grid_ms、top_n、session 范围、日期/代码范围、price_scale
  tests/
    test_orderbook.py   # 合成微型事件流的单元测试（已知答案）
  outputs/            # parquet 产物（.gitignore）
  README.md
  PLAN.md             # 本文件
  .gitignore          # outputs/、__pycache__/、*.ipynb_checkpoints、大文件
```

---

## 3. 分阶段路线（每阶段有明确验收）

> 交付主线（mentor）：**先把 000001 跑通、跑对（对齐米筐），再做别的股票**。
> 因此 Phase 3 是“000001 经审核后明确列出的日期”，其他股票放到最后的 Phase 5；任何阶段都不做全市场查询。

**Phase 0 — 脚手架**
- 建目录、`.gitignore`、`configs/default.yaml`、`README.md`。
- 把现有 `lv2_read_data_stage.ipynb` 移到 `notebooks/01_read_data_stage.ipynb`。
- 验收：`python -m snapshot.cli --help` 可运行。

**Phase 0A — 封装米筐 ground truth（schema 已实测，见 §6A）**
- 米筐快照 schema/单位/竞价编码/节奏已在 §6A 用 `000001/2024-01-02` 实测确认，**无需再逆向**；本阶段只做工程封装：
  - 在 `rqref.py` 封 `init` + `get_price(frequency='tick')` 取数、标准化（rename 到内部统一 schema、价格→tick、datetime 处理），缓存到 `outputs/ref/`。
  - 把 `000001/2024-01-02` 这份 tick 落地为回归基准（后续单测/对齐都用它）。
- 验收：`rqref.load_ref('000001','2024-01-02')` 返回标准化对齐表；基准文件已存盘。
- 注意 license 时效（约 42 天后到期，见 §6A），尽早把要用的参照数据缓存到本地。

**Phase 1 — 单票引擎 + 单元测试（最重要）**
- 实现 `io/events/orderbook/snapshot/sessions/auction`。
- `tests/test_orderbook.py`：手写微型场景（纯限价挂撤、可成交限价穿价、市价单全成交、本方最优 U、部分成交后撤单、集合竞价累积+在 09:25 撮合清簿），断言盘口/全深度等于手算结果；若需 `indic_px`，加一个已知答案的竞价撮合用例。
- 验收：`pytest` 全绿；引擎在合成数据上 100% 正确。

**Phase 2 — 000001/2024-01-02 demo + 对齐米筐（核心验收）**
- `notebooks/02_single_stock_snapshot_demo.ipynb`：调用引擎生成全天 100ms 全深度快照（含竞价段），画盘口/价格图，展示若干时点全档。
- 跑 §5 全部校验，**重点是与米筐逐档对齐**：把我们的 100ms 快照按米筐时间戳口径对齐（取 ≤ 米筐戳的最后状态），逐档比对买卖价/量、last、累计量，输出匹配率与最大绝对误差、列出所有不一致点并归因。
- 验收：**与米筐在每个对齐点上买卖各档完全相符**（允许的差异需有明确解释，如米筐档数截断、竞价口径）。产出 `outputs/sample/000001_2024-01-02.parquet`。这是给 mentor 看的第一个"做对了"的证据。

**Phase 3 — 000001 显式日期清单（交付里程碑）**
- `cli.py` 支持明确日期列表：日期之间独立调度，同日需要的股票按有上限的 `code IN (...)` 批量查询，逐日与米筐对齐校验、断点续跑（已存在且校验过的快照分区跳过）。禁止在 SQL 中使用日期范围，也禁止退化成逐股票 SQL 往返。
- 注意跨日差异：涨跌停价、停牌日（无数据或半天）、除权日参考价变化——校验脚本要能识别并标注这些日子，不要误判为 bug。
- 验收：000001 全历史 100ms 快照产出完成，附一份**逐日对齐米筐的汇总报告**（每日匹配率、异常日清单）。产物按 `outputs/snapshots/code=000001/date=YYYY-MM-DD/` 分区。

**Phase 4 — 汇总验证报告（000001）**
- `notebooks/03_validation_report.ipynb`：000001 跨日校验汇总、异常案例、对齐米筐结果，形成可向 mentor 汇报的报告。
- 验收：一份能讲清"000001 全历史已做对"的报告。**此处与 mentor 确认后再进入 Phase 5。**

**Phase 5 — 扩展到明确给定的更多股票（000001 通过后才做）**
- 引擎已与 code 无关；扩展时由调用者明确给出股票与交易日，程序逐个 `(date, code)` 直接查询 Doris 并逐票建簿。禁止全市场查询、整库导出或原始事件缓存。
- 性能：纯 Python 状态机对全市场偏慢；先保证正确，再视情况用 Numba/数组化加速热循环（不要过早优化）；可按 code 多进程并行。
- 验收：抽样多票同样对齐米筐通过；可复现地产出多票数据集，有运行日志与耗时统计。

---

## 4. 关键工程约束（务必遵守）
- Doris 数据源**只读**；登录配置为 `SIRUI_DB_LOGIN_PATH=l2`、数据库为 `SIRUI_DB_NAME=l2`。所有中间产物写入 `SIRUI_OUTPUT_ROOT`（gitignore）。
- 全程整数 tick（`price_scale=10000`）；时间统一 `data_time` 转 `Asia/Shanghai`。
- 引擎与 IO 解耦：`orderbook.py` 只吃标准化事件、不直接访问数据库，便于单测与复用。
- Notebook 不承载重计算，只调用 `src` 产物做展示/校验。
- 性能优先级：**正确性 > 可测试性 > 速度**。Phase 1–2 不优化。

---

## 5. 校验清单（实现于 `validate.py`，报告于 nb）
**0. 与米筐对齐（PRIMARY，mentor 指定的验收标准）**：
- 取数：`rqdatac.get_price(code, start_date=d, end_date=d, frequency='tick')`（见 §6A）。对每条米筐快照时间戳 `T`，取我们 `≤ T` 的 100ms 状态对齐。
- **连续段（phase=cont）逐字段比对**：`a1..a5 / b1..b5`（价，按 0.01 比对）、`a1_v..a5_v / b1_v..b5_v`（量，股，精确相等）、`last/open/high/low`（0.01）、`cum_vol`（精确）、`total_turnover`（≈，浮点容差）、`num_trades`（精确）。
- **竞价段（phase=open_call/close_call）比对**：`indic_px==a1==b1`、`indic_matched_vol==a1_v==b1_v`、剩余量编码（a2_v 或 b2_v）；`cum_vol==0`、`last==prev_close`。
- 报告：整体匹配率、各字段最大绝对误差、**逐条列出并归因每一处不一致**（含/不含边界、米筐 5 档截断、竞价口径等）。
- **判定标准**：连续段前 5 档与统计量在每个对齐点完全相符；竞价段指示性编码相符。差异必须能解释。第 6 档及以上无米筐数据，仅靠内部校验 1–6。
1. **非负**：所有档位量、`orders[*].remaining` ≥ 0。
2. **不穿价**：连续竞价段每个网格点 `bid_px_1 < ask_px_1`（集合竞价段可穿，单独标注、不报错）。
3. **无悬挂引用**：trade/cancel 引用不到 order 的计数（预期 0，已验证）。
4. **数量守恒**：随机抽 order_id，核对 `原始量 == 成交 + 撤单 + 期末挂簿剩余`。
5. **成交对账**：snapshot 的 `last_px / cum_vol` 与 trade 流独立累计一致。
6. **生命周期追踪**：抽几个 order_id，打印 order→trade/cancel→remaining 全过程。

---

## 6. mentor 决策（已确认，作为硬约束）
1. **时段**：集合竞价 + 连续竞价都要 → 网格覆盖 09:15–09:25 / 09:30–11:30 / 13:00–14:57 / 14:57–15:00（§1.4、§1.6）。
2. **Ground truth = 米筐快照**：最终结果必须与服务器虚拟环境中的 RQData 结果相符才算正确（§5.0、Phase 0A）。
3. **档位**：每一档都要，有信息就全要 → 输出全深度，不截断（§1.5）。
4. **对齐口径**：网格点取 `≤ t` 的最后状态（§1.4）。
5. **交付顺序**：先 000001 全部日期，跑通跑对后再做别的股票（Phase 3 → Phase 5）。

## 6A. 米筐 ground truth：实测 schema（已用 `000001 / 2024-01-02` 跑通确认）

**取数方式（历史上已验证可用）**：服务器从仓库外、权限为 `600` 的配置文件载入 `RQDATAC_CONF`；凭据、服务地址和有效期均不写入仓库。
```python
import rqdatac; rqdatac.init()
df = rqdatac.get_price('000001.XSHE', start_date='2024-01-02', end_date='2024-01-02', frequency='tick')
```
代码后缀：深市 `.XSHE`、沪市 `.XSHG`。`get_ticks` 只给当日 L1、不能取历史；历史快照只能用 `get_price(frequency='tick')`。**无 10 档历史 L2 接口，本账号只给 5 档。**

**返回结构（实测）**：index = `(order_book_id, datetime)`；32 列：
`trading_date, open, last, high, low, prev_close, volume, total_turnover, limit_up, limit_down, a1..a5, b1..b5, a1_v..a5_v, b1_v..b5_v, change_rate, num_trades`。无 NaN（空档位填 0）。

**节奏与时段（实测，4828 行/天）**：
- 节奏 **~3 秒**（相邻差大多 3.0s，偶有 9s/18s 缺点）；**不是 100ms**。
- 覆盖：`09:15:00–09:25:00`（开盘竞价，3s）→ 空 300s → `09:30:00–11:30:00` → 空 5400s（午休）→ `13:00:00–15:00:00`（含收盘竞价，无断点）。即 14:57–15:00 收盘竞价是连续 3s 接上的。
- 快照时间戳为"截至 T 的状态"，与我们"≤ t"口径一致。`datetime` 为北京时间、tz-naive。

**单位（实测核对）**：价格=元（保留 2 位小数，主板 tick 0.01）；`volume`/`a*_v`/`b*_v`=**股**（非手）；`total_turnover`=元；`num_trades`=累计成交笔数。
> 自洽性已交叉验证：米筐当日 `num_trades` 末值 = 58131 = 我方 trade 表行数；收盘 +699 = 我方 15:00:00 成交数；`a1_v@09:15:00=246000` = 源数据 seq886 那笔 246000 股买单。**说明源逐笔数据完整、与米筐同源。**

**字段语义（实测）**：
- `last`：最近成交价；开盘首笔成交前 = `prev_close`（=9.39）。`open`：开盘集合竞价撮合价（9.39），撮合前 = 0。`high/low`：当日成交价极值，首笔成交前 = 0。
- `volume/total_turnover/num_trades`：当日累计，竞价累积阶段保持冻结（无成交），撮合时刻（09:25:00 / 15:00:00）跳变。
- `change_rate = last/prev_close - 1`。`prev_close/limit_up/limit_down`：静态参考，逐笔不可得，需从米筐这份数据或 `rqdatac.instruments`/日线带出。

**集合竞价编码（实测，§1.6 必须复刻）**：竞价累积阶段 `a1=b1=`撮合价、`a1_v=b1_v=`可成交量、剩余不平衡量记入剩余方第 2 档量（卖方剩余→`a2_v`，买方剩余→`b2_v`，价位填 0），其余档为 0。撮合时刻（09:25:00 / 15:00:00）切回正常 5 档簿。

**对实现的硬约束**：
1. 我方仍按 mentor 要求产 100ms 全深度；但**米筐只能校验前 5 档 + 竞价编码 + 统计量**，第 6 档起只能内部自检。这是数据源限制。
2. 竞价段 §1.6 的指示性撮合是**必做**，否则竞价段对不上米筐。
3. 校验对齐到米筐 3s 时间戳，不是固定 3s 网格（有缺点）；边界含/不含在 Phase 2 用数据敲定。
4. Phase 0A 把上述取数与标准化封进 `rqref.py`，并把 `000001/2024-01-02` 这份 tick 落到 `outputs/ref/` 作回归基准。

---

## 7. 给 Codex 的执行顺序
1. Phase 0 脚手架 → **Phase 0A 先摸清米筐 ground truth 与其 schema**（这决定输出口径，必须先做）。
2. Phase 1 引擎+单测（**先写 `tests/test_orderbook.py`，再让它通过**）。
3. Phase 2：产出 `000001/2024-01-02` 全深度快照并**逐档对齐米筐**，给 mentor 看第一个"做对了"的证据。
4. Phase 3：000001 按经审核的明确日期清单逐日查询、逐日对齐米筐，出汇总报告。
5. Phase 4 报告 → 与 mentor 确认后，才进 Phase 5 扩展到别的股票。
> 不要一上来就跑全市场/多日。顺序是：先对齐米筐的口径 → 引擎可单测正确 → 000001 单日对上 → 按审核后的明确日期清单逐日扩大 → 才扩展其他票。判定“对”的唯一标准是与米筐相符。
