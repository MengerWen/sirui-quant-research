# 米筐分钟全历史取数与封存

执行依据为 `PLAN/2026-10-30-rqdata-minute-full-history.md`。PLAN 第 0 节保持原样。范围仅为米筐取数、K1–K5、封存及通过容量准入后的内网传输。

## 当前状态

PLAN 已提交并推送，commit 为 `b63a5946a10801fa41a40b48912b97550a3c66a1`。本机代码正在扩展，尚未启动服务器业务取数；截止日、数据身份和 K1–K5 尚未验收。

本轮主会话配置与原始 `turn_context` 均为 `gpt-6.1-sol / xhigh`，未调用子代理或其他模型。

## 函数级复用评核

| 已有入口 | 契约、证据与限制 | 决定 |
|---|---|---|
| `MinuteDataset.request`、`quota_remaining`、`QuotaWait` | 每请求查额度并留 before/after；10-29 原始数据为 176 日、576 文件、1,533,513,218 B；默认保守预估 128 B/行 | 复用额度和审计逻辑，元数据与价格使用同一入口 |
| `MinuteDataset.__init__`、`stock_day` | 原调用由信号面板给全期统一代码；已有合成测试固定身份、回读、批大小和缓存篡改拒绝 | 新增逐日股票池构造和市场分片；原构造及默认行为不变 |
| `fetch_minute_prices`、`BatchManifest.run` | 单日请求 256 股、zstd、主键与范围检查、完整哈希回读；原异常统一转为失败记录 | 保留默认行为，支持指定等待异常原样传播；新数据按请求批签收，额度等待后只补缺口 |
| `market_minutes`、`normalize_index_future_instruments` | 原默认 IC/IM、000905/000852；保留 maturity/de_listed 一致约束 | 扩展可配置指数和 IF/IH，默认列表不变 |
| `rqdata_network.assert_download_window`、`session_rate_applies`、`SocketBudget`、`load_paced_client` | 已支持三时段和非交易日；现有测试覆盖北京时间边界、socket 字节节奏及缓冲区 | 直接复用；下载进程单连接，交易日合计带宽另核对活动下载 |
| `audit_minute_bars`、`minute_price_diagnostics` | 已实现根数、时间网格、单位及逐时点 VWAP 越界诊断；10-29 使用分钟结束时间戳 | 复用数据质量核心，新入口不调用标签或研究计算 |
| `run_wenjie_with_rqdata.remote_command`、`run_guarded.py`、`server-env.sh` | SSH stdin 传授权，不落盘；guard、冻结、默认环境及单线程已有入口 | 直接复用，独立临时检出、最低 CPU/IO 优先级、8 GiB；不进 heavy_task |
| `result_transfer_contract.py`、`transfer_wangly_result.py` | 既有 wenjie→wangly 发布和目标 `_IMPORT_VERIFIED` 合同 | 直接复用，容量通过后执行，不经本机中继数据 |

本任务主要等待网络及额度，单进程是 D5 和第 5 节约束；解析、压缩和回读线程限制为 1，不开展 4/8/16 核性能矩阵，不与生产抢核。无速度门，首日实测用于更新全期字节和工期。

## 产物与保留

- 本地临时目录：`D:/MG/_TaskRuntime/sirui/rq1m-full-01a1901c/`；用于本次测试及操作收据，预算 128 MiB，验收后释放无引用载荷，必要摘要随报告保存，复查 2026-11-02。
- 报告和同名 `-evidence/` 为长期保留源，合计约 5 MiB 以内。源码以已推送 main 为唯一正式分发源。
- 服务器分钟数据、逐日池、合约信息和索引保留位置及 2026-12-31 复查沿用 PLAN D7。临时检出只承担本任务执行，结束核对无未保存成果和运行引用后清理。
- 未新建本地 worktree；未修改任一生产检出、scope、输出、队列或资源配置；未查 Doris，未构建标签、训练或计算因子。

## 容量与服务器执行

2026-10-31 12:03 北京时间的原生账户摘要：wenjie 351,376,637,392 B / 644,245,094,400 B；wangly 296,566,544,977 B / 500,000,000,000 B。摘要没有实时扫描水位，不能以差值宣称实时可用空间。ext4 配额均为 10,000,000 KiB；wenjie 使用约 6,507,796 KiB，wangly 约 6,123,232 KiB；`quota` 提示 tmpfs 统计不可用，`/tmp` 实际为 tmpfs，其个人限制尚待核对。

该时点 wenjie 运行存储核验，未观察到沪市生产进程；wangly 深市生产仍在运行。生产和排队任务的待写预算及容量公式尚未完成复核，当前不据此准入业务写入或传输。

## 验收和未完成项

本机代码、测试、服务器正式执行身份、首日样本、截止日、全期取数、K1–K5、封存和传输依次验收。每项最终结果与实际起止时间在本报告更新，不将能力已提供记作实际通过。
