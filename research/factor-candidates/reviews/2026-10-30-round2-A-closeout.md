# 因子候选第 2 轮 A 部分验收

执行日期：2026-10-30。范围为 PLAN 的 A 部分，B 部分未开始。README 及第 1 轮审核意见里的用户决定保持原文；不新增族、不登记变体、不计算因子或训练模型。核对明细与完整性凭证见 [数据核对](2026-10-30-round2-data-checks.md)、[数据 JSON](2026-10-30-round2-data-checks.json) 和 [材料校验 JSON](2026-10-30-round2-inputs-validation.json)。

## 提交与文件

| 提交 | 完整改动 |
|---|---|
| `60c0d006521b361e10e1fcfe0cc50ec7eb010745` | 本轮 PLAN、GPT prompt、第 1 轮审核意见 |
| `66a43a02217873d84eeabe6a76419d1b3b3fb7a6` | dimensions.yaml 的用户优先级决定与自动生成 OVERVIEW.md |
| `cc018ef11f818d1a2d7d4517798ae198b17ce84b` | 测试保留 Q4 成员、P0 和用户原理由的合同 |
| `9bc492c78cc4321731314a6849771279b612e130` | 单日单证券数据核对、JSON 和对应数据状态 |
| `bab9f69ea69ccf989b45ca9ca897b195c60f0a1e` | 米筐官方接口的日内切分说明与任务产物预算 |

材料与本验收说明属于同一项完整交付；所属 commit 用 `git log -- research/factor-candidates/reviews/2026-10-30-round2-A-closeout.md` 定位。每项只暂存本任务路径并使用 `git commit -- <路径>`，未改动其他会话的未提交文件。GitHub 远端为 `https://github.com/MengerWen/sirui-quant-research.git`；以上五项已经逐次推送并核对远端 main，材料提交的远端核对在交付时完成。

## 校验与测试

- 72 个维度、9 个族通过校验；P0/P1/P2 为 15/41/16，DIM-MKT-CROWD 为 parked。
- DIM-FUT-BASIS 的优先级、原理由、机制及 routes 与首个提交时一致；其余维度的用户决定和报告建议分开保留。OVERVIEW.md 由原生成器生成，`--check` 通过。
- `scripts/tests/test_factor_candidates.py` 经 Windows 隔离入口运行，最终 208 项全部通过，pytest 7.60 秒，入口墙钟 9.610 秒、exit_code=0、无超时。测试日志 SHA-256 为 `6cac73de7d1d1d510002b116ef6e0b2194ced98cbd582e5d363db485fb722627`。
- 15 个 P0 的机制、原问题及优先级理由逐项与登记比对；45 段引文均与当前原件文本一致；两市 684 列与正式 scope 和参照族逐列全等、无遗漏或重复，158 个基础因子各附现有文字或公式出处。
- 当前方法绑定从正式入口核对，深市引用 raw_bank_v7，沪市构造从当前 scope 的 registrations 按 source_column 关联；公共字段名相同不视为构造相同。
- 本会话运行记录为 `gpt-6.1-sol / xhigh`；没有额外模型、子代理或实际译文请求。

## GPT 输入材料

三份材料共四个 Markdown 文件：现有因子材料按参照族拆出沪市旧族附录。**上传时四个都要带上**；没有截断。每个文件都注明生成依据 commit，最大文件 191201 字节。

| 文件 | 字节 |
|---|---:|
| [existing-factors-FAM-REF-SSE-OLD-001.md](2026-10-30-round2-inputs/existing-factors-FAM-REF-SSE-OLD-001.md) | 191201 |
| [existing-factors.md](2026-10-30-round2-inputs/existing-factors.md) | 104659 |
| [p0-dimensions.md](2026-10-30-round2-inputs/p0-dimensions.md) | 85880 |
| [p0-report-leads.md](2026-10-30-round2-inputs/p0-report-leads.md) | 109314 |

各文件 SHA-256、依据文件身份、完整性断言和引文定位在材料校验 JSON。sources 原件未修改。

## 数据结论与受阻项

- 深市 `2026-06-30/000001` 的 09:25 窄窗竞价成交 235 笔、241600 股、价格 10.22，与日线 open 一致。
- 沪市 `2026-06-30/600000` 同一窄窗无成交行；未扩大样本或窗口，不宣称没有竞价成交，保持 to_check。
- 不改网关即可读两市 l2.snapshot 竞价字段，路径 verified。通用回放支持完整竞价事件及撮合后全簿残量，但本轮未跑回放；虚拟价、最终价、匹配量、未匹配量方向的业务语义未全部签收。
- 分钟价格更支持结束标签，OHLC 为18/24字段一致，开始标签为2/20；量额未逐分钟全等，精确端点和首次到达保持 to_check。若已完成且已收到，理论最晚用09:35结束标签；09:36不能作为09:35特征。
- 查询未遇到权限拒绝，快照入口不需修改。未核实的语义按 PLAN 逐项保留 to_check，其余工作已完成；没有修改 README 或用户决定。

## 产物与服务器状态

正式保留源是本仓库 GitHub main 上的登记、数据凭证和输入文件。任务运行资料位于 `D:/MG/_TaskRuntime/sirui/factor-candidates-round2-20261030/`，消费者是验收复核与待核数据的后续检查，复查日期 2026-11-06；不自动长期保留或删除。

两个测试 fixture 目录已按绝对路径核对边界、链接、用途和运行引用后普通删除，共 836 文件、395664 逻辑字节；磁盘实际分配差额未测。剩余运行资料 10 文件、354443 字节，为有界日志、脚本、查询凭证和清理清单；无临时 worktree 或分支，无待清理测试载荷。正式输入文件不是临时副本，是下轮 GPT 研究的交付物。

本地提交与 GitHub 推送分别核对；wenjie 只读使用已部署的 f70803d2990bbb8acc8d33bae3eaa95df1bff23f 网关，未同步服务器、未创建持久输出或启动业务计算。wangly 未访问；其他会话正在运行的任务、检出、输出及队列未改动。A 部分在此结束，收到用户另行安排前不开始 B 部分。
