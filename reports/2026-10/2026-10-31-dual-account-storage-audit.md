# 双账户存储盘点与清理候选

本页记录执行前的盘点现场。已批准清单的删除结果、保留能力和遗留项见[双账户清理验收](2026-10-31-large-s3-cleanup.md)。

S3FS 大型材料的处理优先级见[大型材料盘点与清理准备](2026-10-31-s3fs-large-artifact-review.md)：首批候选正文约 82.09 GB。本页保留首轮系统盘、热暂存及有限 S3 盘点结果；后续清理按大项报告的范围和验收条件安排。

本页确认了 **8 个小额清理准备项**：wenjie 两个无效 Git 临时 pack，分配量 **6.03 MB**；wangly 五个无效 Git 临时 pack，分配量 **23.82 MB**；wangly 一个不完整的 VS Code 安装包，占 **68.64 MB tmpfs**。另有 **756.19 MB S3 正文**可进一步核验去重或转摘要，但尚不具备直接删除条件。三类存储分别计量，不合并成同一配额的释放量。

**本次没有删除文件、停止业务、更新服务器源码或修改配额与清理策略。** 清单用于审阅和后续清理前复查，不是可直接执行的删除计划。现场窗口为北京时间 2026-10-31 **10:25–10:37**。

## 当前占用和运行保护

MB、GB 使用十进制；个人配额按 `quota -w` 的 KiB 换算。下表的个人配额来自 10:37 末次现场，S3 摘要来自 10:27；后台摘要没有内容扫描水位，因此不据此承诺实时剩余容量或可写状态。

| 账户 | 个人系统盘已用 | 配额上限 | 个人系统盘余量 | S3 后台摘要与硬限 |
| --- | ---: | ---: | ---: | --- |
| wenjie | 6,566,973,440 字节 | 10,240,000,000 字节 | **3,673,026,560 字节，约 3.67 GB** | 摘要 351.38 GB；硬限 644.25 GB |
| wangly | 6,189,154,304 字节 | 10,240,000,000 字节 | **4,050,845,696 字节，约 4.05 GB** | 摘要 296.57 GB；硬限 500.00 GB |

两个账户的 ext4 余量均高于项目日常至少 1 GiB 的要求。`quota` 对两个 tmpfs 挂载有无法统计的提示，ext4 配额行正常返回；没有取得 tmpfs 个人配额，不能将共享挂载总量当作个人额度。S3FS 的合成 `df` 容量未用于预算，本次也未进行写入或删除探针。

wenjie 末次现场没有活动业务 guard，规范 main 为 `97e47f5fa1e9a1d3f530de583f6928d349bf92c7`。wangly 的 `guard-szse-v6-production-run-r11-8e0e0660.scope` 始终保持活动，执行 `afb6f96dd0d422c5104b38d131f4e38143d90050` 的深市 corrected344 v3 正式生产。其源码、环境、热目录、控制根及实际输入均保护。

证据：[wenjie 文件系统现场](2026-10-31-dual-account-storage-audit-evidence/filesystem-wenjie.json)、[wangly 文件系统现场](2026-10-31-dual-account-storage-audit-evidence/filesystem-wangly.json)、[两个账户的候选及分类](2026-10-31-dual-account-storage-audit-evidence/candidate-assessment.json)。

## 系统盘和热暂存清理准备项

以下均取得了绝对路径、属主、设备、单链接文件身份、完整 SHA-256、大小和修改时间。读取前后身份稳定，公共 `no_references` 对命令参数、cwd、exe、maps 和打开文件的检查未发现引用。执行清理前仍须重查，尤其要确认没有新的 Git fetch 或安装过程使用目标。

| 账户与文件 | 分配字节 | 判断依据 |
| --- | ---: | --- |
| wenjie：`/home/wenjie/src/sirui-quant-research/.git/objects/pack/tmp_pack_xcmgoM` | 1,622,016 | Git 报告为 garbage；PACK 尾部校验不符 |
| wenjie：`/home/wenjie/src/sirui-quant-research/.git/objects/pack/tmp_pack_jY2ikr` | 4,407,296 | 同上 |
| wangly：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_8vBdZV` | 2,949,120 | Git 报告为 garbage；PACK 尾部校验不符 |
| wangly：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_gtu7Qv` | 3,948,544 | 同上 |
| wangly：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_jYI8nn` | 6,447,104 | 同上 |
| wangly：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_43QQbA` | 3,481,600 | 同上 |
| wangly：`/home/wangly/src/sirui-quant-research/.git/objects/pack/tmp_pack_oSkLgA` | 6,995,968 | 同上 |
| wangly：`/tmp/.tmptNd3zC/vscode-server-linux-x64.tar.gz` | 68,644,864 | gzip/tar 读取报流结束标记缺失；身份稳定且无引用 |

七个临时 pack 的 PACK 头存在，但文件尾 SHA-1 与前部完整内容的计算值不符，不是有效的完整 pack。这里只选这些已核对的无效临时文件，正常 pack、idx、refs、reflog、工作区和 Git 历史均保留。两个运行检出的已跟踪工作区在盘点时均清洁。

VS Code 安装包的逻辑长度为 68,643,984 字节，SHA-256 为 `8843ebdda62371935e038fd68d8a4c85fd90d98584b80299cf5d83a7e36966cc`。wangly 已安装 1.144.0 与 1.143.1 两版 Server；本候选只处理损坏下载包，不处理当前版、回退版、用户配置或 CLI。

这些是目标自身的分配量，尚未发生释放；实际清理后须分别复查个人 ext4 配额、tmpfs 及目标不存在状态，不能将本表当成已释放空间。完整文件身份和待执行条件保存在[候选清单](2026-10-31-dual-account-storage-audit-evidence/candidate-assessment.json)。

## S3 需要进一步核验的正文

原生客户端完整盘点了下列三个具体前缀，共 535 个文件、1,453,673,782 逻辑字节。这里的 535 个文件是本次三个前缀的现存内容，和 10 月 30 日旧清理候选的 535 个对象不是同一份清单。

| 账户与前缀，相对 `outputs/sirui/` | 当前文件数 | 当前逻辑字节 |
| --- | ---: | ---: |
| wenjie：`sse-calibration-speed-20261025/` | 135 | 591,064,400 |
| wangly：`published/szse-model328-factor-bank/szse-z3-speed-20261027/speed-baseline-r02/` | 207 | 546,680,846 |
| wangly：`published/szse-model328-factor-bank/full-601d-20261012T1345Z/` | 193 | 315,928,536 |

证据：[wenjie S3 元数据](2026-10-31-dual-account-storage-audit-evidence/s3-wenjie.json)、[wangly S3 元数据及当前生产依赖](2026-10-31-dual-account-storage-audit-evidence/s3-wangly.json)。以下候选范围互不重叠：

| 候选正文 | 逻辑字节 | 清理前必须完成的工作 |
| --- | ---: | --- |
| wenjie：`sse-calibration-speed-20261025/p75-r20/` 的 `f40-facts.tar.zst` 与 `supports.npz` | **248,321,577** | 分别与 `p75-r19/` 同名对象大小、ETag 相同；仍须完整 SHA-256 比较，核对保留源、研究用途和旧键恢复映射 |
| wangly：`speed-baseline-r02/old256/runs/` 下 2024-03-20、2026-03-19、2026-06-15 三份 `date=日期.telemetry.json.gz` | **344,077,237** | 原基线复验及保留义务明确结束；先生成并完整回读科学、查询、资源、慢股与异常摘要，再验收历史读取入口 |
| wangly：旧 `full-601d-20261012T1345Z/qualification/factor-bank/old256/runs/2026-04-22/qualification-r01/panel_win0930_0935/shards/date=2026-04-22.telemetry.json.gz` | **163,791,694** | 核对运行终态、异常及恢复义务；必要原文保留，适合摘要的正文先完成读取迁移 |
| 合计正文上界 | **756,190,508，约 0.756 GB** | 不是可立即释放量；净收益还要扣新增摘要和凭证 |

大小和 ETag 相同仅支持“重复候选”，本次没有完整读取两组大对象，不能称为已经完成 SHA 去重。旧基线三份遥测曾被前次清理明确保留，本次仍未解除该保留条件。旧资格运行中另有约 **103.89 MB 的 manifest**，不在候选范围内，不能跟随遥测一并删除。

10 月 30 日已执行的 22.34 GB 净 S3 清理不重复计入本次收益。当前 `speed-baseline-r02/` 只剩约 0.547 GB，和前次按逐订单派生 Parquet 统计的候选规模不同，后续只能依据新清单处理。[前次清理回执与读取验收](2026-10-30-wangly-storage-cleanup.md)

## 看似缓存但应保留的材料

| 范围 | 当前观察与保留理由 |
| --- | --- |
| wenjie：`/home/wenjie/.cache/sirui-f40/python-runtime-cp314-20260911-r02` | 分配量 1,005,555,712 字节；`pyvenv.cfg` 确认是 CPython 3.14.4 环境。没有停用与替代恢复验收，不能按 cache 名称删除 |
| wenjie：`/home/wenjie/.codex/.tmp/plugins` | 约 107.19 MB，实际是带 `.git` 的插件源码及资源；未证明安装/恢复消费者已结束 |
| wenjie：`/home/wenjie/.vscode-server/data/agent-host/sdk-cache` | 约 320.03 MB，实际含 Claude SDK；没有停用证据，保留 |
| 两账户的当前与回退 VS Code Server、Cursor、用户状态及扩展 | 各有 1.144.0 与 1.143.1 两版 VS Code Server。obsolete 注册条目不能证明同名目录仍存在，本次不把旧标记当成新增可释放量 |
| wenjie：`/tmp/wenjie-sse-h2-h3-speed-20261027` | 分配量约 626.45 MB，混有剖析、原生构建、来源和试验材料；需要按原任务逐项核对后续消费者及唯一证据，不整根处理 |
| wenjie：`/tmp/wenjie-sse-formal-17e9a303-20261029-01a18845` | 约 26.94 MB，是仍登记的 detached worktree；不能仅凭无活动进程删除，需核对独有源码、ignored 材料及所属任务 |
| wangly：`/home/wangly/.local/state/sirui/accepted-detail-summaries` | 约 1.043 GB，承担历史签收和恢复读取；没有当前打开文件也不能当缓存 |
| wangly：`/home/wangly/.local/state/sirui/trial-retirements` | 约 429.27 MB，是退役载荷的权威摘要与注册表；S3 副本不自动使本地权威源到期 |
| wangly：`/home/wangly/.local/state/sirui/order-audit-releases` | 约 148.71 MB，处置及历史读取凭证保留 |
| wangly：`/home/wangly/.local/state/sirui/preproduction-cleanup-20261029` | 约 71.87 MB，可能存在归档副本，但尚未逐文件对账和验收恢复；不整根删除 |
| wangly：`/tmp/wangly-szse-z3-speed-20261027` | 约 497.70 MB，混有原生构建、正式前核验和旧剖析；需按子任务划分用途 |

wangly 当前生产的 input preflight 实际引用了 v7 日支持清单、v8 冻结参数、L1 reference manifest、报价验证根、正式 D 样本以及当前热 Python 环境。参数路径和哈希、13 个直接路径引用已保存在证据中；这些来源及当前 r11 输出、控制和热目录均不进入候选。r05 旧生产仍有 Z5 对照条件，也不因新生产已经开始就提前退役。

wenjie 新完成的正式定参根为 `/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a`。本次重新读取了 COMPLETE 与最终容量凭证，正式参数对象 HEAD 仍存在。约 **188.72 GB** 是任务完成及收尾时的保留账，不是本次完整盘点的新总量；必要支持与恢复材料沿用原约定，于 2026-11-01 复核用途。日期到来不自动授权删除，不能因参数文件已交付就直接清掉全部日包与 F40 支持。

## 未完成的 S3 范围

S3 采用账户摘要、浅层发现和指定任务前缀的有界列表，没有递归统计整桶。平面 API 在多个前缀超时，改用原生客户端后完成了上面的三个目录；较大目录仍有 25 秒截止，结果如下。

| 范围 | 本次实际取得的结果 |
| --- | --- |
| wenjie：`sse-original-v2-20261013/`、`sse-public340-calibration-20261026/`、`sse-h2-h3-speed-20261027/` | 平面盘点超时，不能据返回的零对象认定为空或估算整体可释放量 |
| wenjie：新正式定参根 | 原生列表取得 999 个文件、约 28.30 GB 后超时；只是部分材料，不替代 601 日完整清单或历史保留账 |
| wangly：`perf-continuation-20261016/`、整个 `szse-z3-speed-20261027/` | 原生平面列表超时，未取得完整目录规模 |
| wenjie：`outputs/sirui/` 总浅层发现 | 本轮有界翻页保留了 4 页及续查令牌，尚未结束；另取得了 SSE 与配对引擎前缀的完整浅层发现 |

这些大目录的下一步应复用已有签收/容量清单，对拟退役的具体对象并行做有界原生 HEAD 和消费者核对，再逐个形成完整清理范围；不扩大成无期限整桶遍历。超时列表调用均已返回退出状态，10:40 再查两个账户均无遗留的递归 `mc ls` 进程，未把部分和写成完整总量。

## 后续清理顺序与交付状态

1. 优先按[大型材料报告](2026-10-31-s3fs-large-artifact-review.md)准备约 82.09 GB S3 正文的分批处置，先完成摘要、恢复合同和旧读取验收，再形成删除白名单。
2. 需要处理本页 8 个小项时，重新核对身份、引用和精确删除范围；Git 正常对象、工作区及安装的当前/回退版本保留。
3. 核对 248.32 MB 元数据重复候选的完整内容及保留源；通过后再准备旧键映射和读取验收。
4. 对 507.87 MB 旧遥测核对基线、终态及异常义务，只在摘要与旧读取入口验收后退役正文。正式生产、唯一科学证据、权威摘要和仍有恢复义务的材料保留。

本次文件系统扫描使用 `du -x` 避开 S3 挂载，热目录只遍历属主匹配的本账户顶层；详细引用检查复用公共 `no_references`，S3 复用 `cleanup_s3_retired_trials.client`、`Objects.account/page/head/request` 和已有 `mc ls --json --recursive` 的指定任务读取方式。没有另写生产清理器或运行 apply/prepare 删除入口。

报告与六份有界元数据文件是本任务唯一新增产物，合计预算 2 MiB，保留于仓库 main，供清理审阅及执行前复查；未下载公司原始数据，未创建服务器盘点目录、临时检出或测试载荷。本次释放量为 **零**，不新增自动清理任务。服务器维持原运行版本，业务未重启；本地文档提交与 GitHub 发布单独验收。
