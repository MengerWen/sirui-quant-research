# 第 2 批候选因子计算

执行范围为 `factor_preregister_candidates_batch2_v1.yaml` 的记录；第 12 轮 C 的精确前缀结果决定最终收录列，不计算第 3、4 批，不进入模型。正式期 2024-01-02 至 2026-10-30，683 日（用户 2026-11-03 确认正式期行数），沿用 1a 深沪逐日股票池的 3,517,578 个股票日。分钟线只有从 2024-01-02 起的历史，不补热身数据；历史不足保留缺失。

## 1. 函数级复用评核

|入口|决定|合同、测试和实测依据|
|---|---|---|
|run_factor_candidates_batch1a.load_inputs / lifecycle_grid / read_checked / write_frame|直接复用签收月片、股票池、完整 Parquet 回读|1a/1c 正式验收；深市上市、退市区间端点含，沪市另核当天 instrument 成员；不得以分钟线覆盖代替池|
|run_factor_candidates_batch1c.load_inputs / compute / run|沿用先首月、再全期、按市场和年份输出的组织方式；不直接调用固定的 1c 科学计算|旧入口固定 1c 列及取数阶段；本批不发新 L1 查询、不重算 1c|
|run_factor_candidates_batch1c2.run / audit|复用 market 单表、按日广播和独立标量核对的合同|第 11 轮已签收 13 列；旧期指代码只处理日线和到期日，不适用 P01/P02 分钟配对|
|verify_factor_candidates_batch1c.equal / describe / scalar_oracle|复用精度、逐年市场缺失和独立前缀思路；本批适配全部两两相关及 market/stock 混合|已有 rtol=1e-6、atol=1e-8；不能复用固定 1c 公式冒充本批独立复算|
|check_factor_candidates_round11.batch2_metadata；check_factor_candidates_round12.SignedMinutes；prepare_szse344_model_inputs.SealedImport|直接复用四根签收身份、coverage_index 定位和旧深市源；每片原生 SHA 核对后在本任务热目录读取|第 11 轮签收报告与本轮 C；旧 SealedImport.frame 固定模型 HOT，使用本轮隔离热目录适配|
|factor_candidates_batch1a.history_z / industry_relative|直接复用 60/40、样本标准差、剔除本股精确中位数；本批补至少 5 个其他有效成员|已有 1a/1c 测试，行业映射严格 snapshot_date < D−1|
|factor_candidates_round10_support.identity / scopes / require_admission|复用账户、代码、交易窗口和 scope 复核；E 使用本批完整包络作专用准入|旧 preflight 的 464 MiB 仅适合 C，不用于本批容量假设|
|ObjectPublication.stage_verified / durable_json / native_readback|直接复用有界暂存、原子控制和持久完整回读|原始逐笔不落盘；分钟源仅保留唯一签收源，不另做全量副本|
|prepare_szse344_model_inputs.capacity / measure_szse344_search_design.CAPACITY_SNAPSHOT|复用已发布完整清单的 own_snapshot 路径，快照 SHA 及当前账户、516 个退役对象缺失重新核对；本任务热根保存容量收据|保留模型线原 10 GiB 包络和其他待写、故障预留，再加本任务 2 GiB 加 64 MiB；不改模型线控制文件，不以较低账户摘要重置生产基数|

CPU 重阶段按日独立，采用有界进程池；每个进程原生线程、Arrow 解码和压缩线程均为 1。父进程汇总与 worker 不同时占满 16 核；实际 guard CPU 秒、有效墙钟、平均有效核、峰值内存和吞吐入报告。先复用既有性能证据，预计剩余正式计算不超过 30 分钟时不另做速度门；实测首月超过此包络时按正式运行前验收补齐，不能凭短样本声称全期稳定。

## 2. 输入和身份

所有数据只读已有签收源，不新下载米筐数据。各实际消费分片逐一绑定 SHA-256，manifest 保存实际读过的列和路径；外部根的传输清单及导入标记先核验。

|输入|wangly 根与签收身份|字段、用途|
|---|---|---|
|股票、指数、主力期指分钟线|imported/wenjie/rqdata-1m/rq1m-full-20261031-r01；manifest `213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed`，传输 `1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f`|rq_code、timestamp、open、close、volume、total_turnover；coverage_index 指向本根或旧深市源|
|旧深市分钟线|imported/wenjie/rqdata-1m/rq1m-szse-signal-20261029-r01；传输 `51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2`|仅消费 coverage_index 的 prior 记录，不重复拼接股票日|
|具体合约分钟和属性|imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01；manifest `8b23e7892546ad62f3165021b028853dbb578188cfd461598abed91406a3ac7d`，传输 `121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee`|核对来源身份；P01 使用主分钟根的逐日主力，不用近月替代主力|
|指数成分|imported/wenjie/rqdata-index-components/rq-components-202312-202610-r01；manifest `a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d`，传输 `c939bf4d07b17cdb3b996dc4ef7f2ca521a7bc612a205cfae7b1b954be3f13a2`|仅核身份；本批行业不能用指数成分替代|
|历史行业及参考|imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01；manifest `1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db`，传输 `eb361c5b593d7d32b6855c194a6e83222098d5244edc12b436d06b4443cf58cb`|39 个月末申万一级；code、industry、snapshot_date；严格早于 D−1|
|1a 日线、股本、公司行动和池|factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs；manifest `ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a`|date、code、listed_date、de_listed_date、prev_close、close、volume、limit_up、limit_down、circulation_a、ex_cum_factor；完整日字段最多用 T−1，T 日仅事前已生效参考|
|1c 池、状态与 1a 对照|factor-candidates/batch1c/fc-batch1c-20261102-r01 及已签收修正根；签收身份复用既有 acceptance|1a/1c 不改、不覆盖；停牌历史只用于历史有效日和验收样本，不以 T 日全天结果判定 09:35 状态|

相对根均在 `/home/wangly/hdd-store/outputs/sirui/` 下。来源字段不存在、身份不符或无法满足定义时停在对应列，不增加输入范围，不把全缺失占位当作计算完成。TPLUSONE 的原事件时刻距截止不超过 60 秒必须有源字段证据；分钟标签自身不等于最后成交事件时刻，不自行放宽。

## 3. 时间因果和交易条款

T 日行情只用标为 09:31–09:35 的线；09:36 及以后不参与。只用 T−1 及以前的列从历史日原料计算，决策日不读取 T 日分钟字段。T−1 主量的基准止于 T−2；当日主量的历史基准止于 T−1。行业和规模分组在事前冻结，不用当天收盘市值、全日成交或未来行业映射。

股票七族的阶段依据沪 2.4.2、3.3.1，深 2.3.2、3.3.1：开盘集合竞价、连续竞价、收盘集合竞价；没有命名的时段按时间写。PREV-CLOSE 另见沪 4.1.3、深 4.2.3，CLOSE 与 TPLUSONE 的全天分母见摘要第 5、9 节；TPLUSONE 的 T+1 见沪 3.1.4、深 3.1.4。FUTLEAD 用摘要第 11 节及 IC/IM 合约交易细则第十一条，P01/P02 固定按用户确认值。

## 4. 准入、阶段和资源

只在 wangly，wenjie 不访问。模型线独占测量结束后才运行。按账户全部 scope 的 CPU 配额与当前/后续需求合计，最多 16 核、128 GiB，业务 guard memory.max=100G、swap=0。交易日 08:50–09:35 不查询、不计算，使用 guard 默认 freeze。E 不发 Doris 查询。

服务器仅用已推送 SHA，在本会话唯一 `/tmp/wangly-fc-round12-a-01a1a09a` detached 检出运行，不修改正在被模型线使用的常规 main。解释器复用锁 SHA 对应、具 COMPLETE.json 的本地环境；启动时记录实际路径、锁和包身份，不临时安装。

启动前逐项登记：科学正确性、执行身份、全期规模、连续稳定性、恢复与容量、工期。整体身份、CPU、内存或容量未过不启动；列级科学依赖未过则该列不运行。首月以前未执行的稳定性与工期保留“未验证”，先核静态规模及代表输入，再进入相应阶段。

先计算 2024-03，一个月通过列数、池键、逐列缺失核对后，运行全期。输出 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch2/fc-batch2-20261103-r01/`；股票层按市场、年份分片，market 层按年份各一份，按日广播，不复制成股票列。manifest 记录预注册、代码、来源逐片 SHA、池键、缺失、阶段资源和恢复状态；未签收载荷不算已完成，不覆盖已签收输出。

## 5. 存储与收尾

|材料|消费者与唯一来源|新增包络、峰值及到期|
|---|---|---|
|最终面板与 manifest|本批审核、因子评测；上述唯一 batch2 根|1 GiB，股票层最多 14 列 × 3,517,578 行，market 最多 16 列 × 683 行；实际压缩按首月核对|
|有界阶段原料|全期历史变换与恢复；本任务 scratch|512 MiB，最多日级充分统计，不存逐笔、不复制分钟线全量；全期回读及验收后删除|
|首月和失败在途输出|首月对照、恢复|额外 512 MiB，完整签收后释放重复首月；必要异常摘要保留|
|控制与验收|审核及故障复核|64 MiB；不保留逐股成功展开诊断|
|检出与热暂存|当前执行|检出 1 GiB、每 worker 分片 64 MiB 加解码数组，热文件包络 2 GiB；tmpfs 同时计内存，最后运行后释放|

启动时以 wangly 原生账户摘要及实际配额核对现有量、其他活动任务待写量、本任务额外峰值和故障余量；个人 ext4 至少留 1 GiB，另计控制峰值；S3FS 的 df 不用于 S3 容量。其他任务待写预算无可靠依据则不以猜测准入。净释放按实际删除缺失及全部新增对账，不将 tmpfs 删除称为 ext4 释放。

本机目录 `D:/MG/_TaskRuntime/sirui/factor-candidates-round12-a-20261103-01a1a09a/`，预算 64 MiB、3000 文件；只保留中金所官方原件、身份和紧凑测试/运行凭证，2026-11-04 复查。本机 pytest 每批前检查其他 pytest，使用 run_windows_pytest.py 和唯一 basetemp；测试载荷最后消费者退出后按白名单普通删除。已发布源代码和报告由 Git 保留。

## 6. 验收与停止

每列 10 个独立前缀复算，股票样本含已证明全天停牌、新上市、涨跌停各至少 1 个；market 样本含窗口第一个有效日和节后首日。离散精确，浮点 rtol=1e-6、atol=1e-8。缺失逐年、逐市场列分母；market 缺失以日期为分母，广播后的股票权重另列。

扰动 T 日 09:36 及以后和全部未来数据，所有列不变；只用历史的列，扰动 T 日全部分钟也不变。批内全部两两 Pearson 均记录有效 n；另对照 BREADTH-ONESIDED-03 与 1a MARKET-GAP、FUTLEAD 相关系数与 VAR 列。只列 |r|>0.95，不自行删列；模型算法因子的相关留给评测线。market 同日全市场同值必须实际核对。

非预期缺失或报错停当前阶段，保留已有输出；自写代码缺陷修好后继续，不扩大计算或取数。单列验收失败不签收，族状态保持 reviewed，其余继续；未覆盖的参数冲突留待审核，不改已定规则。完整回读后更新通过的族及 OVERVIEW，清理本任务检出、热原料和重复首月。运行期间约每分钟检查阶段、退出、CPU/内存、guard、容量；守到验收和整合报告均提交、推送且远端包含目标 commit，随后停下等审核。
