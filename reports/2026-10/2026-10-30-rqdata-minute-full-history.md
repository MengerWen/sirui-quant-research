# 米筐分钟全历史取数与封存

执行依据为 `PLAN/2026-10-30-rqdata-minute-full-history.md`。PLAN 第 0 节保持原样。范围仅为米筐取数、K1–K5、封存及通过容量准入后的内网传输。

## 当前状态

PLAN 已提交并推送，commit 为 `b63a5946a10801fa41a40b48912b97550a3c66a1`。取数实现 `16cdaebf9de6016af2fc8a76de51f964c5cb0e1c` 已推送，54 项 Windows 检查通过。服务器已从 GitHub 拉取该 SHA，在独立 detached HEAD 检出中初始化米筐并开始首日阶段。

截止日初步确定为 **2026-10-30**：000300.XSHG、399006.XSHE 当天均为 240 根，采用分钟结束时间戳。逐日股票池正在生成，深沪首日全股票样本、全期取数和 K1–K5 尚未全部验收；当前不能交付为完整标签数据。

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

12:13 的复核见同名证据目录中的 `wenjie-preflight.json`、`wangly-preflight.json`。wenjie 摘要仍为 351,376,637,392 B，系统盘使用 6,516,312 KiB；wangly 摘要为 296,566,544,977 B，系统盘使用 6,129,624 KiB。`/tmp` 是 tmpfs，个人 quota 查询明确返回“无配额启用或无法统计”，不能引用整机空余作为个人额度；本任务临时检出限 1 GiB，实际初始 392,093,484 B，计入账户内存。共享环境保持原位，不新建或安装环境。

wenjie 其他任务按 200 GB 的保守待写上界预留：包含 H5 60 GB、补算再留完整 60 GB、H4 额外 2 GiB、1a 最终面板及参考输入约 3 GiB、临时/在途峰值与未解释增长；H4 旧入口另行核对 `A + 110 GB + 2 GiB + 8 GiB + 64 GB`。本任务输出峰值先留 12 GB，故障余量沿用 wenjie 64 GB。整体峰值为 **627,376,637,392 B < 644,245,094,400 B**。H4 自身公式在加本任务 12 GB 后也仍通过。逐日重新读取账户摘要，容量用启动/恢复时实际盘点及本轮载荷累计、每日日侧车 1 MiB 上界核对；账内字节不重复追加。

wangly 生产控制原件的固定准入基数为 **410,773,425,621 B**。深市原批次与补算合计沿用 60 GB 成果包络，临时 8 GB、故障余量 20 GB；再加本任务 12 GB 及未来 1a 3 GiB，保守峰值为 **513,994,651,093 B > 500,000,000,000 B**。因此当前 **D8 不通过，不向 wangly 写入本任务副本**。这不改变其正在运行的生产准入或基数；全期封存后仍须用最终实际字节及当时原件重新核对。没有为腾空间删除文件。

本任务临时检出为 `/tmp/wenjie-rq1m-full-01a1901c`，初始 SHA 为 `16cdaebf…`，origin 为 `git@github.com:MengerWen/sirui-quant-research.git`，属主 uid 1005，检出清洁、无分支；正式运行副本未由本任务修改。环境解释器为 `/tmp/wenjie-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`，rqdatac 3.5.3.1。

| 账户、阶段 | 起止时间（北京时间） | 已核对状态 |
|---|---|---|
| wenjie，初始化 | 2026-10-31 12:17:22.725–12:17:25.998 | systemd guard 退出 0；额度 8,551,731 / 10,737,418,240 B，TRIAL；socket 收 174 B、发 435 B，非交易日未限速 |
| wenjie，首日及股票池发现 | 2026-10-31 12:18 起，运行中 | 源码 SHA `16cdaebf…`；真实业务进程 nice=19、IO class=3；8 GiB、100% CPU guard，独立锁，不进 heavy_task |
| wangly | 本任务未运行 | 仅读配额、当前生产准入和进度，未同步代码或传输数据 |

取数启动时，wenjie 现场运行的是沪市 H4 重股验收，未观察到 H5 601 日正式生产。并发快照见 `pilot-start.json`、`concurrent-cpu-r01.json`：沪市 scope CPU 继续增长，无 OOM/max 事件；取数发现阶段内存约 476 MB、累计 CPU 3.39 秒。仍需后续窗口比较，不能据此声称已经验证与“16 核满载正式生产”并行无影响。

## 验收和未完成项

本机 54 项相关检查通过，包括按日上市/退市边界、沪深代码、D3 精确去重与覆盖来源、IF/IH/IC/IM、默认市场列表、额度等待、已签收批复用、篡改拒绝、manifest 身份、D5 三时段及周末、SSH stdin 授权。见 `unit.txt`、`unit.json`。阶段入口进一步覆盖后台启动收据、额度等待后恢复和完成后封存；只将实际测试通过的范围记入验收。

首日样本、规模实测、全期取数、K1–K4、封存仍在执行；K5 当前受 D8 容量核对限制。每项最终结果与起止时间继续在本报告更新。
