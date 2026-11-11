# 两市冻结基准的底仓做 T 评价

按 [底仓口径 B1–B6](../decisions/2026-11-11-base-position.md) 重算两市冻结基准的组合收益，成交沿用 [F1–F9](../decisions/2026-11-11-fill-rules.md)。不重训，不改冻结预测、标签和 F1–F9 成交规则。

## 1. 要回答的问题

旧口径每天把全部资金平分给入选股票，收益率不能实现。本轮回答：在中证 2000 成分股上配底仓、入选股票每天只动底仓的 10% 时，冻结基准相对全部资金每天能增强多少。两种底仓权重、两种两市合并方式分别回答。

## 2. 计算口径

记号：交易日 t，成分股 i，配置 c = 权重（指数 / 等权）× 合并方式（合并排序 / 分市场）× 周期（11:30 / 收盘）× 组合（L / A）× q（1%、5%、10%、20%）。

1. **成分与可选范围。** 当日有效的中证 2000 成分股，按当日之前已公布的名单。在成分股里先按 F2 剔除，再取前 q。A 的两腿各取 q/2，与 F1 相同。没有冻结分数的成分股（例如北交所股票，如果成分里有）只放在底仓里，不参与排序，单独报告它们占底仓的比例。
2. **底仓。** 在第一个评价日之前的最近一个调整日建仓：指数权重按该日已公布的中证 2000 成分权重，等权按成分股等金额。之后股数不变，底仓市值随复权价格漂移；只在成分名单变动的日期（若有新权重同时公布，一并采用）按当时的目标权重重新换算。复权采用复权价格比，分红视同再投入该股，不单独记现金。调整的成本不计。
3. **每只入选股票的金额。** V_i,t = 股票 i 在 t 日前一收盘的底仓市值。多头买入 0.1·V_i,t、当日卖出同量；空头先卖出 0.1·V_i,t、再买回。空头腿用的是已有底仓，不需要融券。
4. **单笔收益。** r_i,t 直接取 F1–F9 的计划资金收益：进场没成交的部分记 0，顺延部分按 F5/F6 记在进场日。在原全市场选股里没算过、这次新入选且需要顺延的股票，用原入口补算（第 4 节）。
5. **现金与分母。** 现金 K_t = 当天多头腿买入总额 Σ_{i∈多头} 0.1·V_i,t。全部资金 = 底仓市值 V_t + K_t。
6. **每日增强。** e_t = [Σ_{多头} 0.1·V_i,t·r^L_i,t + Σ_{空头} 0.1·V_j,t·r^S_j,t] / (V_t + K_t)。
7. **分解。** 同时报告两个因子：当日交易占比 = 入选股票底仓市值之和 / V_t；底仓加权单笔收益 = 以 V_i,t 为权的 r 均值。二者乘以 0.1 后约等于 e_t（差别只来自分母里的 K_t）。

## 3. 产物

逐配置、逐样本段（开发 OOF、已看、未看）报告：

- e_t 的日均 bp、按现有统计入口年化的 % 与 Sharpe、t、有效日数。
- 分解的两个因子（日均）。
- 同一成分范围内的旧 1/N 单笔均值，用来对照旧口径。
- 合并排序配置：逐日入选股票中沪深的只数占比和底仓市值占比（均值、P5、P95）。
- 入选股票的底仓市值占比与只数占比之比，用来看权重方式对小票的偏向。
- 底仓本身的日收益。指数权重底仓另与中证 2000 指数日收益对照：日差均值、标准差、相关系数。

结果写成一份报告，并把主视图换成本口径写入页面（第 5 节）。

## 4. 阶段

### P0 数据核查（只读，结果不满足就停下汇报）

1. 中证 2000 历史成分：先查已签收的 `rqdata-index-components` 和 11-09 页面成分池（`scripts/baseline_fill_membership.py` 读的 `extra['members']`）有没有中证 2000、是否逐日准确。只有月度快照、不能确定变动日期时，用米筐按日取成分补齐。
2. 中证 2000 成分权重：用米筐 `index_weights` 探测指数代码和可取日期。逐个调整日各取一次，加上第一次建仓日。
3. 指数日收益：米筐取中证 2000 指数日线一次，只用于第 2 节的对照。
4. 复权价格：优先复用已签收的价格和复权因子来源，缺的再补取。
5. 成分里有没有北交所股票，以及每个评价日成分股中有冻结分数的比例。

停止条件：取不到评价期内的成分权重，或成分名单无法确定到日。停下后报告缺什么、能用的替代，等用户决定。米筐调用合计不超过 50 次。

### P1 选股与补算顺延

1. 用冻结预测、F2 剔除标记和成分名单，生成全部配置的逐日入选名单。合并排序用两市冻结模型的原始预测值。
2. 与 F1–F9 已签收逐股结果对齐：已有的 r 直接用；重叠的股票日应逐值一致，作为复用核对。
3. 需要补算顺延的股票日，在所属市场账户上用原入口（`exact_carry_gateway`、`resolve_carry` 等）只取这些股票和窗口。补算的股票日、SQL 条数和字节写进报告。

### P2 汇总

逐日计算 e_t 及分解，写报告和页面数据。

### P3 页面

页面主视图换成本口径：可切换权重、合并方式、周期、L/A、q、样本段，展示 e_t 的累计曲线和第 3 节的表。原 F1–F9 单笔收益保留为次级视图，标明“单笔收益，不是资金收益”。按页面仓库的发布流程推送并部署，核对线上已更新。

## 5. 函数级复用

开工前按 [代码复用与计算效率规约](../docs/agents/compute-efficiency.md) 列出复用清单，至少覆盖：

| 已有实现 | 用途 |
| --- | --- |
| `baseline_fill_inputs`、`baseline_fill_replay`、`baseline_fill_evaluation`、`run_baseline_fill_rules` | 冻结预测、F2 标记、逐股 r、顺延补算 |
| `baseline_fill_membership.load_membership`、`szse344_data.index_members` | 成分名单读取与日期对齐 |
| `open5m_330_evaluation.select_quantile_group` | 过滤后取前 q，沿用向上取整和并列规则 |
| `szse344_evaluation.accumulator`、`metrics` | 日均、年化、Sharpe、t，沿用现有约定 |
| `rqdata_fetch.fetch_index_components`、`download_factor_candidates_batch3b` 的 `index_weights` 审计调用 | 成分和权重补取 |
| `ObjectPublication`、`run_guarded.py` | 签收、回读、交易时段冻结 |

## 6. 资源与验收

- 两市逐股数据分别在 wangly（深市）和 wenjie（沪市）。合并排序需要两市数据放在一起：只导出成分股范围内的紧凑逐日表（日期、代码、分数、F2 标记、各周期各腿 r），经本机中转到一个账户汇总。两台服务器之间不直接传输。
- 预计每市补算顺延 1 小时以内，汇总 30 分钟以内。业务墙钟超过 4 小时停下汇报。不设速度门。
- 每市热暂存不超过 1 GiB，持久结果不超过 200 MiB。验收后释放热暂存，保留逐日 e_t、入选名单摘要和报告证据。
- Windows 测试按 `scripts/run_windows_pytest.py` 运行。合成用例至少覆盖：股数固定时的权重漂移、调整日重新换算、K_t 进入分母、空头腿用底仓、无分数成分股不参与排序、两种合并方式的选股结果。
- 交易日 08:50–09:35 不发 SQL、不跑计算。

## 7. 授权范围

用户把本 PLAN 交给 Codex 即授权 P0–P3：只读核查、米筐小量补取、Doris 稀疏补算顺延、离线汇总、页面更新和部署。不授权重训、改冻结对象或扩大成交规则。P0 触发停止条件时，后续阶段等用户决定。

## 8. 执行前复用评核（2026-11-11）

评价日为 2024-07-01 至 2026-10-30：开发 OOF 308 日、已看 176 日、未看 82 日，共 566 日；建仓日另向前定位。P0 只读来源和小量米筐响应，不启动 SQL、训练或组合回放。以下决定以本地 `362939a8` 的实际函数、调用链及测试为依据。

| 函数与调用链 | 契约、测试和实测依据 | 本轮决定与限制 |
| --- | --- | --- |
| `replay_baseline_d2e_fills.Inputs.__init__/predictions/read_frame` → `FillInputs` | 登记 JSON 与对象哈希绑定；OOF 对 25 份 float32 预测取 float64 均值，Test 直接读冻结 ensemble；核对日期与有效分数。F1–F9 报告已记录两市原登记 96 格逐值一致 | 复用输入身份和分数读取。不能为合并排序按市场另做标准化；P0 核分数覆盖时只需键列，避免重复读取 25 份相同键 |
| `FillInputs.reference_month`、`security_state`、`recover_windows`；`baseline_fill_evaluation.eligible/executions` | F2a/b/c/e 静态状态与计划资金毛收益；`test_baseline_fill_replay` 覆盖 09:35 截止、缺侧及无有效出场价。reference 当前只选 close/prev_close 等字段 | 复用 F2 状态和毛收益；不能把 `net` 费用收益带入本轮。复权须另查原始签收 schema，不能把未复权 close 当复权价 |
| `baseline_fill_replay.make_positions/replay_carry/mark_remaining`、`run_baseline_fill_rules.carry_result_rows`、`exact_carry_gateway` | 已签收 carry-results 保存各出场切片、收益与终态。`make_positions` 遍历整个冻结预测池中需要顺延的股票，并非仅旧入选股。F1–F9 正式回放记录：wangly 344.97 秒、wenjie 792.61 秒；含读取和回放的阶段，不能当新增任务工期 | 先核签收逐股结果覆盖，再决定是否确有补算；有缺口才调用原有稀疏单日、时间窗和账户 SQL 网关。F2d 需按新配置重新维护，不能直接复制旧组合的占用标记 |
| `baseline_fill_membership.load_membership` → `szse344_data.index_members` | 页面 gzip 和组件 manifest 校验哈希；页面使用 D−1 之前的月度快照，`index_members` 明确采用前月月末。已签收组件 manifest 含 70 个成分分片、52,500 行，代码只构建 CSI500/1000 | 仅复用来源定位和哈希核查。不能把月末快照直接当作逐日有效名单，也不能用沪深过滤后的结果判断北交所是否存在 |
| `rqdata_fetch.fetch_index_components/normalize_index_components` | 已有范围请求 `index_components(start_date, end_date, return_create_tm=True)`；标准化仅保留深市及可选沪市；`build_index_component_events` 明示 create time 仅为供应商时点代理 | 复用范围请求形式，先检查原始日期键、完整证券代码及 create time；不直接调用会滤掉北交所的标准化函数。逐日有效性与公告时点分别核实 |
| `download_factor_candidates_batch3b.download_weights/weight_frame`、`Downloads.request/existing/store` | `test_download_factor_candidates_batch3b` 覆盖非负有限权重、唯一代码、已签收复用、已派发未签收拒绝自动重试及完整回读。`weight_frame` 只允许沪深代码 | 复用 `index_weights(index, day)` 调用和响应校验思路；不运行原 ETF 循环、不复用其固定 ETF 契约。P0 保留原始代码，按全任务最多 50 次计数，失败也计入 |
| `open5m_330_evaluation.select_quantile_group`、`baseline_fill_rules.LegState.selection/register`、`leg_specs` | 向上取整、边界同分全纳入；先筛 F2 再取分位；A 每腿 q/2，按配置保存未平仓状态；既有相关测试和 F1–F9 正式回放 | P1 直接复用分位和持仓状态；在完整成分池中排除无分数者。两种合并方式分别维护状态 |
| `szse344_evaluation.accumulator/metrics` | 有限值累计、样本标准差 ddof=1、Sharpe 乘 sqrt(252)、t 乘 sqrt(n)；该函数不返回年化收益 | P2 复用日均/Sharpe/t，先单独要求逐日 e_t 全覆盖。年化收益按既有报告约定另核，不能声称当前 metrics 已提供 |
| `ObjectPublication.for_path/read_json/readback_sha256/object_size`；`run_guarded.py` | 当前两账户 JSON 控制对象用原生对象接口，绑定字节哈希；guard 记录 CPU/内存/IO，交易窗冻结。相关测试位于 `test_formal_object_publication` 和 guard 测试 | P0 复用只读原生对象入口。P1–P2 若进入正式计算再做容量、依赖和 guard 准入；不得把目录不可读当对象不存在 |

P0 为小量 IO 核查，串行供应商调用以控制 50 次上限；不为小响应启动 16 核任务。两市来源各自核验。P1–P2 的并行和全期准入仅在 P0 通过后补全，以上既有耗时不代替本轮实测。

本地 P0 证据唯一保留在 `reports/2026-11/2026-11-11-baseline-base-position-p0/`，预计不超过 8 个文本/JSON 文件、2 MiB，用于复核停止条件与后续承接；不保存原始公司行情。操作暂存如需要，使用 `D:/MG/_TaskRuntime/sirui/base-position-p0-20261111-01a1c9ef/`，不超过 16 MiB；阶段验收后清理可重建载荷，保留必要运行回执，复查日期 2026-11-18。P0 不新增服务器持久结果或后台任务。

## 9. P0 执行状态

2026-11-11：**因首次建仓权重不匹配而停止，P1–P3 未启动。** 米筐逐日成分覆盖全部 566 个评价日，首次建仓对应 2024-06-17 的调整；该日 `index_weights('932000.INDX')` 仍返回调整前成分的权重，新纳入的 200 只缺权重、已调出的 200 只仍有权重。共调用 2 次数据接口、2 次初始化，Doris 查询为 0；未采用替代权重或继续取数。完整证据、尚未核实的 P0 项及后续选择见 [P0 核查报告](../reports/2026-11/2026-11-11-baseline-base-position-p0.md)。

证据目录最终保留 6 个文件、114,054 字节，其中成分 JSON 无损 xz 为 13,204 字节。原始展开 JSON 与过渡 gzip 已完整回读后普通删除，共 2 个文件、30,992,545 逻辑字节；实际分配变化未测。短时载荷峰值 31,005,749 字节超过原定预算，最终保留量已回到预算内。没有创建本任务 runtime、worktree 或服务器业务结果。
