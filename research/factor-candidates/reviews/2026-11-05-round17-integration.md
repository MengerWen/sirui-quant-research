# 第 17 轮 A–D 整合说明

A、B、C 已完成。D 已核对两市 683 日签收集合和六列登记，因现有深市完整文件中转超过 3 GiB，按 PLAN 停在输入传输，未试跑、未计算、未签收。没有进入模型。

## A 与 B

PLAN 与已确认审核意见合为 `bf7568c2` 推送后，才具备会话二的开始条件。B 只给 CLOSEAUC-04、-06 新增 dropped_reason，分别记录 r=0.99999996 和 r=1.0，去列门槛 r≥0.9999；族仍为 computed。预注册及全部签收值未改。

## C：INSTABILITY 诊断

20 个单日单代码样本，实际查询 20 条，未追加时钟探针。缺失原因只在样本分解：两市各年 4/3/3 个，20 个均存在网格中间缺口 >15 秒，覆盖均达到 80%，尾段有效点均不少于 10；历史分母为 0/历史不足因原料已退役而无法确定，不记成零。全期缺失率仅复述原签收结果。

|市场|样本股票日|空档|前后字段完全相同|比例|
|---|---:|---:|---:|---:|
|沪市|10|67|54|80.60%|
|深市|10|121|3|2.48%|

选择本身以缺口缺失为条件，不能外推市场比例。端点相同不能证明中间一直没有变化，两市结果也不足以支持统一修改陈旧规则。本轮不改定义。原因表、差异字段和数值、全部样本及逐页资源见 [诊断报告](2026-11-05-batch3a-instability-diagnosis.md) 和 [JSON](2026-11-05-batch3a-instability-diagnosis.json)。

## D：输入已核，传输停止

沪市集合在 wenjie，SHA `cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158`；深市集合在 wangly，SHA `3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6`。均覆盖 2024-01-02 至 2026-10-30、683 日，f54/f126/f133 买卖侧齐全；深市集合列名带 old__，其 original_column 映射到原分片列名。

仅深市原 601 日 old256 面板就有 601 文件、4,372,861,295 字节，已超过 3 GiB，还不含新增 82 日、PIT 行业和全部已签收批次对照。现有签收集合引用完整 256 列分片，未提供独立六列投影入口；未在 wangly 做抽取，也未启动传输或试跑。五族保持 reviewed，全部 1b 数值验收未执行。完整位置、列名、传输下界及停止状态见 [1b 记录](2026-11-05-batch1b-acceptance.md) 和 [JSON](2026-11-05-batch1b-acceptance.json)。热身口径已追加进第 1 批计算 PLAN。

## 交模型线的高相关对

审核文字写“其余 8 对”，但其枚举只有 7 对；核对第 3a 批 9 对（去除涉及已 dropped 的 CLOSEAUC 三对）和第 3b 批的一对 PRESSURE，得到以下 7 对。第 8 对未指明，保留为待核对事项，不补造数值，也不改这些列。

|左列|右列|r|共同有效数|分母|
|---|---|---:|---:|---|
|VAR-AUCTION-IMBALANCE-001-01|VAR-AUCTION-IMBALANCE-001-05|0.997441350|3,470,187|stock|
|VAR-AUCTION-INSTABILITY-001-01|VAR-AUCTION-INSTABILITY-001-02|0.998058391|1,326,583|stock|
|VAR-AUCTION-REVISION-001-01|VAR-AUCTION-REVISION-001-02|0.990587590|2,946,967|stock|
|VAR-BREADTH-CONSTRAINT-001-03|VAR-BREADTH-CONSTRAINT-001-08|0.994924974|683|market|
|VAR-BREADTH-CONSTRAINT-001-04|VAR-BREADTH-CONSTRAINT-001-09|0.961921990|683|market|
|VAR-LIQUIDITY-COMMON-001-01|VAR-LIQUIDITY-COMMON-001-02|0.963621286|683|market|
|VAR-ETF-PRESSURE-001-01|VAR-ETF-PRESSURE-001-02|0.982000502|3,509,244|stock|

## 传输清单与结果

wangly 原件保持为签收源，先列清单，再一次读取下列五个文件，经本机中转至 `/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round17-a/`。每个文件的来源、落地和回读 SHA 全部一致。

|文件|字节|SHA-256|
|---|---:|---|
|2024-08-13-benchmark-r15-r01.parquet|267,399|`2f48a095761708fa0250310b31f78851111284e4d61d6718a0f26484fe6d0dd7`|
|2025-03-18-benchmark-r15-r01.parquet|322,724|`d2f6a570f66e598a6f8a23e6273f275d68e8f0fc941b8988c23cec98df112c90`|
|2025-08-26-benchmark-r15-r01.parquet|347,533|`a8c0d096951c2c5dc9f71b5803e61fcb160d49461d1249afe68c93ec25370238`|
|2026-01-14-benchmark-r15-r01.parquet|351,567|`75cd517177c53b2a4013753fad99918032e04db513a67cf61678ccd93df4d3eb`|
|clock-map.json|2,460,775|`c3a6769982316c6ea8b5326acf013beb2080de96712174a875afa6f5fe4258c7`|

前四个来源根为 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch3a/fc-batch3a-20261105-r01/regression/`；钟图来源为 `/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r02/coverage/clock-map.json`。完整逐项清单在 [整合 JSON](2026-11-05-round17-integration.json)。

本会话有效载荷 3,749,998 字节；加上会话二清单内 61,675,553 字节，唯一载荷共 65,425,551 字节，两跳裸载荷合计 130,851,102 字节。会话二另登记元数据 18,724,449 字节；C 的传输封装、原生凭证和一次未产生远端文件的有界上传请求另计，合计仍远低于 3 GiB。两会话的清单及上下行回执分别核对，不以源读取完成冒充目标落地。全部传输在 15:00 后，无盘中限速窗口。wangly 没有启动 scope 或计算，没有保留拷贝进程、find 或监控；本机初始空闲 SSH 客户端已退出。

## 运行、验证与清理

C 的两轮 guard 均在 wenjie，默认 freeze、1 核、2 GiB、swap 0。首轮 SQL 前退出，正式查询轮退出 0、20 条查询；累计 guard 24.157 秒、CPU 1.858817 秒。正式轮 20.736 秒，平均 0.053 核、内存峰值 115,552,256 字节；无 swap、OOM 或内存 max 事件。起止北京时间、真实代码 SHA、原生 guard 及资源见诊断报告。四项有针对性的本机测试通过；目录校验通过，pull 后重新生成 OVERVIEW，内容无变化。未安排浏览器、页面或模型验收。

正式保留根为 `/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch3a/fc-batch3a-instability-20261105-r17/`：10 个非空对象 814,622 字节；加两份公共 guard 原件 13,321 字节，保留共 **827,943 字节**。诊断、查询意图、预检、日志、释放准备和收据均已原生完整 GET 回读；原始快照从未落盘。

C 报告推送、原生结果回读并核对无运行引用后，移除 wenjie 中转 6 文件、3,752,580 逻辑字节，并由本账户原生 HEAD 确认对象缺失。唯一临时 detached 检出 `/tmp/wenjie-fc-round17-a-01a1aab7` 干净、无独有成果、提交均在已推送 main，已通过 git worktree remove 移除：13,020 文件、500,546,688 逻辑字节；/tmp 为 tmpfs，不将其算作个人系统盘释放。释放收据 SHA `7e843d26caf5c1d6a53e7a948ea14e6b0dc813718f3389dd771a30439417e8a9`，路径为上述正式根的 release-receipt.json；已回读，保留结果再次验证。

本机已普通删除过期中转 tar 1 文件、3,758,080 字节；三次 pytest 未留下 basetemp 目录。任务根保留 20 文件、1,939,086 字节的小型测试日志、来源清单与原生凭证，供本轮审核，2026-11-06 复查，64 MiB 预算内。没有待处理删除失败项。共享锁定 Python 环境及其他任务材料保留。上述是逻辑字节，不将并发磁盘空闲变化归因为本任务。

wenjie 主运行副本仍为 main / `154e2b8fa949deb7b25ce78373b2e8dfc1c05ce6`；本轮仅同步并运行指定的独立检出，未把报告 push 称为服务器主副本已更新。wangly 主副本和模型线任务未调整。系统盘收尾配额占用 8,381,356 KiB / 10,000,000 KiB，余量仍超过 1 GiB。

## 提交与待审核事项

下列提交逐个进入 GitHub main，最终整合说明提交 SHA 在会话收尾提供。

|目的|完整 SHA|
|---|---|
|A：PLAN 与确认后的审核意见|`bf7568c2e52f20ba6ed0e132ff44e1c63b7e0bc4`|
|B：CLOSEAUC 两处 dropped_reason|`54a98a52a5ab2cd33eb2c024b01e7f4670679c36`|
|C：有界诊断入口及测试|`c485b41a7961d2fc8c6e28df61530b98179c7e4b`|
|C：包含 09:25 端点的网关读取|`fe34d181d1a85fc4d439634e0c8df6f95e64caf9`|
|D：输入核对、683 日口径及传输门停止记录|`fc1170344ca7802413812def8c09cd04cbfc37ea`|
|C：诊断报告与原生证据|`71288c67dc887effef2e1a6f4facc9ff8c2f5f13`|

目录状态为 computed 34、reviewed 18、in_model 8、idea 2、parked 1、rejected 1，共 64 族。

待审核：D 的传输门已触发，后续输入交付方式尚待决定；高相关文字中的第 8 对未指明。C 的历史分母原因没有逐股凭证，按 PLAN 说明范围，未补算。没有进入模型或开展 E/F 之外的其他工作。配置与本会话 turn_context 均核对为 gpt-6.1-sol / xhigh，未调用子代理或其他模型。


## 执行边界

计算和 Doris 查询只在 wenjie；wangly 只读输入清单与原文件。原始快照只在内存，已签收因子值和预注册保持。

## 函数级复用评核

|入口|用途与证据|决定|
|---|---|---|
|`factor_candidates_batch3a.canonical`、`auction_valid`、`grid`|沿用已签收的同刻状态冲突拒绝、一档同价同量、严格前帧 5 秒网格及 15 秒鲜度；原测试 `test_factor_candidates_batch3a.py` 和 round15 四日逐位回归|直接复用，诊断只计缺失原因，不生成因子|
|`factor_candidates_batch3a.temporal`|历史分母是 20 个有效日的前置 variation 中位数；逐日原料已退役|不调用，不用四个保留日推造全期分母原因|
|`QueryPlan.for_research`、`external_gateway`、`load_table_code_range`|单日单代码页、账户共享 SQL 名额、已签收 clock rules；原 `run_factor_candidates_batch3a.acquire` 会遇未知身份补探针|复用底层入口，诊断不补探针，20 条 SQL 意图持久化后逐条执行；未知身份即停|
|`normalized_snapshots`|仅按已签收 source_time_basis/run_id 恢复时钟|直接复用；不按日期猜偏移|
|`cleanup_s3_retired_trials.client`、`Objects.page/request`|本账户已登记的原生 S3 读取和有界目录清单|只读核对已签收集合及指定前缀；S3FS 虚拟目录权限错误使用原生读取，不改权限|

C 的新入口只覆盖缺失原因和跨空档字段比较这一未有独立消费者的需求；不会调用 opening/temporal 重算值。CPU 负载为 20 个小单代码页，串行查询、Arrow 1 线程；不存在需要 16 核并行的重计算阶段。

## 产物预算

本机任务根 `D:/MG/_TaskRuntime/sirui/factor-candidates-round17-a-20261105-01a1aab7/`：上限 64 MiB、5000 文件，保存传输原字节、测试日志和原生小凭证；审核于 2026-11-06 复查。原字节保留源仍为 wangly，wenjie 中转副本在 C 报告持久化、SHA 核对且无运行引用后到期。本机测试 basetemp 随测试结束释放。正式诊断在 wenjie hdd-store 保留，预算 8 MiB；不保存原始快照。D 在完成传输准入之前不建全期输出。wenjie 系统盘只容纳有界检出和已有环境，保留至少 1 GiB；hdd-store 当前容量及其他活动任务预算按运行前证据核对。
