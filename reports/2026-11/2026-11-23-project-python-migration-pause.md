# 思瑞投资 Python → C++ 迁移暂停记录

2026-11-23 20:16（北京时间）暂停本会话的迁移与试算。wenjie 的沪市极端日 scope 及两套冻结、解冻 timer 和 service 均已失活，cgroup 无进程。本机 F40 配对试算已退出，未生成结果。两边均未排队重启。wangly 核对时没有运行中的项目 guard。深市正式因子 N02-p1 及深市全天预检沿用各自会话的记录。

## 整链验收状态

| 入口 | 已独立回读的参考结果 | 剩余验收 |
| --- | --- | --- |
| 沪市定标定参 | 固定上游 P75 `11894d4b4` 为 178.896 秒，含极端日的 2025-07-15 至 17 全池 `fb7f74ae8` 为 633.918 秒／日。七月重估参数已由正式因子入口读取并核对两股各 340 列。 | 两项分别达到 ≤8 秒／日且相对同口径旧实现 ≥15 倍。P75 共享内存行情和时钟的 `4f1bc6a5a` 对照通过，首次完整配对为 203.981→230.465 秒。 |
| 深市定标定参 | 固定上游 P75 `ed1b11860` 为 113.475 秒，相同 C++ 调度入口的 Python 计算对照为 117.093 秒。含极端日的三日 `8b31ccd84` 为 258.193 秒／日，Python 计算对照为 336.036 秒／日。已有两股正式 344 列消费新参数和结构日包断点复用对账。 | 两项均未达到 ≤8 秒／日且 ≥15 倍。`10630d9fa` 的 P75 两组部分重估为 39.547 秒，另有 47.138 秒 guard 时间，完整运行包仍按全流程单列。 |
| 沪市正式 340 列因子 | `11894d4b4` 全池 P75 293.264 秒，极端日 12,384.374 秒，独立留出 262.599 秒。该版两日恢复的业务跨度为 390.853 秒。`d8c4fd242` 同样本冷启动两日为 414.973 秒，P75 327.373 秒，留出 248.306 秒。以上含必要审计及独立持久回读。 | 目标为同版本 P75 ≤10 秒、极端日 ≤60 秒，并完成连续多日与独立留出。`4f1bc6a5a` 极端日已有三个侧断点，整日及同版其他三组负载待完成。 |

两个市场的定参链、沪市正式因子链及 dashboard 站点发布仍有 Python 调用，尚未达到无 Python 的正常入口、交付和恢复验收。全部入口与已验收的 C++ 组件见[项目迁移总表](2026-11-22-project-python-migration.md)。

## 沪市 2025-07-16 暂停位置

wenjie 规范工作树 `main` 在 `4f1bc6a5a47718fe2874f68dab0dc8627fab58ed`，已核对无跟踪改动。业务入口是 `scripts/run_sse_public340_factor_production.py run`，16 核、100 GiB、零 swap，启用了月内方法审计和 BBO 买卖侧断点。最后记录显示 600930 本侧卖侧已处理 94,908,586 组配对、形成 213,546,166 条唯一图边。停止前 scope 峰值 77,630,722,048 B，swap 为零。本侧卖侧没有签收件，进程内图无法续接。全池无日级 `COMMIT` 或 `COMPLETE`，本轮不计速度验收。

持久输出根为 `outputs/sirui/sse-cpp-calibration-20261122/factor-days/extreme-20250716-audited-4f1bc6a5a/`。暂停后从 S3 独立读回了 `preflight.json`、`factor-bank/run_identity.json`、`clocks/2025-07-16/clock.json`，同目录六路时钟正文及索引在册。`clock.json` SHA-256 为 `f2257d20062c2f250907dbe5e53608181f6b91122f6737bfde566dd47b46719c`。

| 已签收侧 | `bbo-side-checkpoints/` 下的键 | 收据 |
| --- | --- | --- |
| 对侧买 | `cf56edeb4d4ad51b08d5d2727f35ba8f29c29713ec39f8f28532745f0166344a` | [买侧回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-first-bbo-side-4f1bc6a5a.json) |
| 对侧卖 | `1ab7e915386f24f0083e7958bb0fa1b5b8ad8750d20dd633180242e0512e9108` | [卖侧回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-opposite-sell-4f1bc6a5a.json) |
| 本侧买 | `bc7cf4f50249937d636006a170ee1a642e46ba8748b5857214d3ebaeabe137a4` | [本侧买回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-own-buy-4f1bc6a5a.json) |

三侧的 `receipt.json`、`matches.parquet` 和 `best.npy` 在停止后再次从 S3 读取，匹配及支持文件此前已与 `11894d4b4` 同侧基准逐字节核对。停机 guard `cpp-sse-extreme-20250716-audited-4f1bc6a5a-run_20261123T100724Z_b8470bdd6b3740a58dc3c517f04de552.json` 可独立回读，SHA-256 为 `74ffc12342fe1da1d419bcf49c89cda247e3e9daea452dcc18e9462388905fe2`。手动停 scope 时业务哨兵未写退出状态，guard 因此记为 `guard_infrastructure_error`，没有完整业务计时。停止和进程退出另由 `extreme-20250716-audited-4f1bc6a5a-user-pause-stop.txt` 核实。

## 已交付和保存的对照

- 研究仓库 `319ccb5a8` 为暂停前已核实的 GitHub main。此轮已交付沪市连续及留出全池回读、配对候选有序剪枝、BBO 单侧节点编码及 32 位哈希槽、频道时钟和逐股有序归约、Doris 部分快照 SQL、交易窗口与开盘股票准入的 C++ 组件。`e82b28bde` 的 BBO 槽压缩已有 Linux 579 项回归，整日收益待测。最新准入组件 `0f4500eac` 对两份真实阶段表共 445,569 行逐股一致，Windows 102 项、Linux 104 项通过。[准入凭证](2026-11-23-sse-july-calibration-evidence/sse-opening-phase-status-native.json)
- 根仓库 GitHub main 为 `af11626164f6152f2a2a8a47594b3fb565388e59`，固定深市快照网格 C++ 兼容入口。根目录里的研究子模块工作树已走到更新的研究版本，根项目只记录了其独立验收过的引用。[快照网格 Linux 对照](2026-11-23-sse-july-calibration-evidence/snapshot-grid-linux.json)
- Dashboard GitHub main 为 `8087ccdc26cf58ff2a7db943492d67dd930bfd90`，新增日报展示路径、正文分节和标题提取的独立原生命令。本轮最后一项核对了 54 份已跟踪日报。原生与原实现均复现既有导航和研究日志覆盖测试失败。站点未部署。[标题证据](2026-11-23-sse-july-calibration-evidence/dashboard-markdown-title-windows.json)
- F40 已保存 `2026-07-27/688825` 的已签制备输入，清单 SHA-256 为 `a67b71a854380778ed71d784eb043a1586709713c77abbde0d20aee9f95a1114`。已完成真实对照的最大分量为 31,436,310 条边，现有求解器用时 5.223 秒，未触发 32,000,000 边的待验证路径。扩大后的第三轮按要求停止，输出为空。候选实现仅在本地任务目录。
- BBO 事件内获胜记录的原型在四组可控数据中位型、同分处理和来源序号一致，高重复样本耗时 15.729→15.109 毫秒，较宽的重复样本为 115.996→119.685 毫秒。原生区间布局专项 4,194,304 个候选也逐边一致，热态为 74.449→88.851 毫秒。这两项试算均未接入正式路径。

## 保存位置和恢复条件

- 本机任务目录为 `D:/MG/_TaskRuntime/sirui/cpp-migration-20261122-01a200ec`。其中 `2026-11-23-wenjie-pause-readback.log`、`2026-11-23-wenjie-pause-inventory.log` 和 `2026-11-23-wenjie-pause-object-hashes.log` 保存停机读回、对象身份及原命令。`f40-direct-assignment-r01/` 和 `bbo-event-local-incumbent-r01/` 保存输入身份、原型和对照。wenjie 完整停机日志和 guard 指针保留在 `~/.local/state/sirui/cpp-migration-20261122-01a200ec`。
- 收到恢复授权后，先核对 wenjie 的规范工作树、预检身份、当前资源和对象完整性。用停机 guard 的 `.argv` 复原同版参数，在原输出、控制和热目录下用新 `--attempt` 运行，并为新 guard 使用独立日志和收据。继续复用符合依赖签名的三侧断点及已签时钟，本侧卖侧从完整侧入口重算。用 `2026-11-23-verify-sse-july-extreme-4f1bc6a5a.py` 核对有序输入、四侧、五个面板及月内方法审计。随后 `2026-11-23-wenjie-sse-same-version-4f1bc6a5a.sh` 可用于同候选的 P75、连续两日和独立留出。
- 原运行目录、制备输入、凭证以及在用的任务工作树均保留。暂停阶段没有清理恢复材料。全历史重算、正式训练和部署没有由本轮启动。
