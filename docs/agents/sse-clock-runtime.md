# 沪市每日时钟

正式沪市评分采用 `sse-reconstructed-seq-equity-v1`（Q_equity）。使用 `sse_channel_sequence.build_channel_index(..., clock=EQUITY_CLOCK)`，从截止前的整条通道沪市 A 股三表构造：观测消息位置加逻辑入场槽、减已合并余量 A 槽。股票内不能单独估计全通道时钟。输入分片须逐片验证 SHA-256；索引身份绑定日期、通道、截止、输入哈希、数组哈希和科学代码版本。

`run_open5m_raw_bank.py --exchange XSHG --date YYYY-MM-DD --sse-channel-index-root <目录>` 读取 `equity-YYYY-MM-DD-channel-1.npz` 至 `channel-6.npz`。正式输入由原生沪市 `sse-native-resting-v2` 回放，直接构造公开事实和 v5 FactorInput；纯成交入场位于首笔执行映射位置减 1。旧 `sse_to_szse_tables / sse-visible-v2` 保留为历史入口，正式路径不再调用。κ 不启用，`descriptive_kappa` 仅作描述。

正式运行仍要求独立沪市结构参数、核参数、XSHG L1 股票池和报价凭据，缺少时在取数前停止。2026-06-30 单日非生产冒烟获准临时使用深市冻结参数，结果进入独立验收目录；这一授权不改变正式参数准入。

以下 v2“映射到深市”时钟及 `--clock-only` 的现有默认均为**描述性对照**，不能作为 Q_equity 正式评分索引。`clock-only` 不做原生适配器验收；正式 Q_equity 必须显式提供上面的已验证索引目录。该标注保留历史调用可复现性。

默认目标为完整沪市三表在 09:30–09:35 内的消息条数，Python 按通道、按秒计数；参考为深市各通道的序号曲线中位数。参考股票按当日严格早于 09:30 的三表消息条数排名，每通道取 3 只，同量按代码升序。估计严格排除 09:35 及以后数据，段宽默认 1 秒，使用 `--clock-bucket-seconds` 配置。`--clock-rate-basis sequence` 保留按序号增量估计目标通道的配置方式；两种口径分别写入身份。

消息段边界按整数纳秒归桶，支持能够整除五分钟的分数秒段宽。0.1 秒配置中，恰好 0.3 秒、0.7 秒的消息属于相应新段，09:35 的消息始终排除。

完整沪市输入通过研究分页入口读取一次，暂存到运行自有本地目录；时钟完成后，正式 scheduler 消费这份完整输入及原查询回执。暂存目录随运行清理。诊断单股仍需要完整沪市股票池才能使用消息条数时钟。股票池必须来自已经接受的 XSHG L1 缓存，不能把取数发现的代码直接当作评分资格。

深市额外取数分为 09:30 前的完整股票池排名页和选中股票的 09:35 前观测页；两次均只读 seq、channel_no、code、data_time。SQL 单日、code 区间、有界分页，不做聚合。行数、字节、失败重读、SQL 次数和阶段耗时记录在输出凭据中。

输出为 `<output-root>/sse-clock/<date>/clock.json`、`clock.identity.json`、`stage.json`、两市观测 parquet，以及 `target-message-rates.json`。原始与逐股票观测只留在公司服务器。缓存绑定日期、股票池规则、分段宽度、计数口径、代码版本、时钟消费的四字段归并观测哈希、消息流速哈希和时钟文件哈希。`--resume` 核对所有身份和缓存输入；日期、规则、宽度、版本、输入或时钟文件不一致时拒绝复用。评分续跑还核对新读取的沪市输入；只生成时钟的续跑不再查询 Doris。

`--clock-only --exchange XSHG --date YYYY-MM-DD` 只生成时钟，不做结构绑定、评分或标签计算。此模式可在沪市 L1 股票池缺失时使用普通 A 股代码区间发现有消息的股票，生成时仍读取完整范围。真实时钟验收和口径差异见 `reports/2026-10/2026-10-10-sse-clock-estimate-validation.md`。
