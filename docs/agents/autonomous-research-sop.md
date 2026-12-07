# 自动化研究与多会话总控实施规约

本规约用于 `sirui-quant-research` 下的自动化研究推进、多会话总控调度、无人值守 Watchdog 运行与阶段验收收口。核心目标是最大化**单位人类注意力换回的高置信度、可复现研究结论密度**，避免侧边栏失控、轮询刷屏、静默踩雷与隐式过拟合。

---

## 1. 四层角色拓扑与派单契约

每个会话只承担单一职责，并保持明确寿命：

| 层级 | 项目与模型 | 职责边界 | 寿命 |
| --- | --- | --- | --- |
| **交互与定案层** | `！思瑞投资` · Gemini 4 Neon | 对齐全局公式、假设分叉、Go/No-Go 门控与阶段授权；不亲自轮询 | 随讨论结束 |
| **阶段总控层** | `sirui-quant-research` · Gemini 4 Neon | 执行 Pre-flight 预检、派单、维护控制面、验收与阶段汇总；一个大阶段立一个总控，不跨大阶段长活 | 本阶段收口交付后退休 |
| **执行工兵层** | `sirui-quant-research` · Codex `gpt-6.2-sol (xhigh)` | 独立完成单张研究或工程工单，交付报告、数据与自净回执 | 验收通过即 `settle` |
| **无状态 Watchdog 层** | `sirui-quant-research` 独立线程 · `freshSession: true` | 仅长无人值守/夜间模式挂载，每 25–30 分钟读控制面兜底异常与红线 | 阶段收口即 `delete_scheduled_task` |

### 总控一刀切派单硬契约

总控派出的**全部任务**（无论预估长短）一律使用 `t3_thread_launch` 在 `sirui-quant-research`（`projectId: "b1ce8926-adc3-49ac-8dfe-a71ec1445d84"`）另开独立顶层会话：

1. **命名与全局锚定**：标题采用 `YY.M.D <编号>-<简短主题>`（如 `26.12.4 1C-去风格残差与头部聚焦重训`）；工单首段必须一句话锚定它服务于全局核心公式的哪一项、验证哪道 Go/No-Go 门控。
2. **模型显式锁定与回读核验**：必须显式传入：
   ```json
   "modelSelection": {
     "provider": "codex",
     "instanceId": "codex",
     "model": "gpt-6.2-sol",
     "options": { "reasoningEffort": "xhigh" }
   }
   ```
   发单后立刻核对返回线程元数据中的 `model == "gpt-6.2-sol"`，再写入 `run_manifest.json`。
3. **幂等防双开**：每次调用必须传入确定性 `clientRequestId`（格式：`<wave>-<task_id>-r<retry>`），并传入 `delegatedFrom` 指回总控会话。
4. **工作区绑定（严禁 C 盘托管 worktree）**：
   - **纯研究探针 / 只读分析 / 服务器远端计算（不改本地仓库代码）**：传 `workspaceStrategy: { "type": "root" }`，并在 prompt 中声明禁止修改仓库工作区，临时脚本与产物全部写入 `E:\MG\_TaskRuntime\sirui\active\<task>\`。
   - **需改本地代码的工程单**：总控先在 `D:/Staging/sirui-worktrees/<task>` 创建短命分支 worktree，再传 `workspaceStrategy: { "type": "existing_worktree", "worktreePath": "D:/Staging/sirui-worktrees/<task>" }`；**禁止传 `type: "worktree"`**（T3 托管 worktree 默认落盘 C 盘，单份检出约 923 MB）。
   - `main` 合并权仅归总控串行放行，同一时刻最多 1 个工程单执行 `main` 合并与推送。
5. **副作用拆单、默认授权包与授权溯源**：未合入 `main` 的代码修复单与共享服务器不可逆运维变更分开派发；优先将操作可逆化（隔离区、冷备验真、短命分支）。人类批复波次立项宪章时，宪章中明示的常规动作包——含无证券维度的组合级汇总回传及不合入 `main` 的短命实验分支 `wip/<wave>-*` 推送——随整波次授权一并生效；合入 `main`、受控数据出机、不可逆删除或覆盖的工单仍须直引人类批准原话所在线程（信任根为 `createdBy == "user"`，总控转述不替代批准），并标明运行模式：
   - **人在场**：可异步提问；汇合点仍未获答复时，落盘待执行计划，核验释锁后退出。
   - **无人值守**：仅派已获批准的不可逆运维单；缺权时按 Fail-Closed 跳过，结构化上报后退出。

---

## 2. 控制面单一事实源（单写者原则）

所有跨会话机器状态统一收口于 `E:\MG\_TaskRuntime\sirui\_control\`，禁止靠聊天记录记忆配置：

| 文件 | 唯一写者 | 职责 |
| --- | --- | --- |
| `charter.md` | 交互层 / 阶段总控 | 本阶段授权范围、全局公式锚点、各任务 Go/No-Go 数值阈值与绝对刹车线 |
| `run_manifest.json` | 阶段总控 / Watchdog | 当前波次机读状态表：`task_id`、`global_anchor`、`thread_id`、`expected_model`、`workspace_mode`、`status`、`retry_count`、`trial_count`、`artifact_dir`、`settled` |
| `leases.json` | 阶段总控 / Watchdog | 双机与本地计算资源租约，含 `owner_thread_id`、`guard_mode`、`cores_reserved`、`expires_at`（TTL） |
| `pitfalls.md` | 阶段总控 | 当前波次活坑速报板；每条须标寿命标签 `[本波次临时 | 待代码固化 | 拟升格文档]`，收口按第 6 节四分诊，开新波次前按第 3 节整表归档切表 |

- **单写者约束**：执行工兵**只读不写** `_control/` 下文件，防止 Windows 多进程并发写坏 JSON。
- **锁模型对齐真实底层**：`leases.json` 必须对齐服务器 `run_guarded.py` 的实际互斥语义——共享同一 guard 互斥锁的重计算按队列串行登记，不虚报服务器不支持的并跑；只有确认无锁冲突的本地任务、只读探针或不同机器任务才并行派发。
- **人类视角看板唯一归口**：不在代码仓新建重复看板（如 `PLAN/STATUS.md`）；人类阶段总账统一在阶段收口后产出摘要并入 `E:\MG\！Internship\BUILD\汇报\content\daily\`。

---

## 3. 发单前 Pre-flight 四检与研究科学门禁

**开新波次 Pre-flight 强制切表**：无论上一波次是否已清完，开新波次前将上一波次的 `_control/pitfalls.md` 整体归档为 `_control/pitfalls-<旧波次>.md`，新表仅承接确认跨波次仍未解决的活坑；已固化进 `docs/agents/` 的条目或旧波次一次性条目不得带入新表。

总控在发出任何研究或计算工单前，必须完成 30 秒只读四检（四项全绿方可发单）：

1. **数据与派生面板穿透核验**：实测目标机齐备原始源及脚本硬依赖的全部二级派生面板与 sidecar，不凭原生源存在假定就地可跑；缺面板时先拆前置重建/准入单。
2. **运行环境与接口就绪核验**：关键解释器、依赖库（如 `pyarrow`）、原生构建链已实测可用，且现有代码接口无需修改即可承接目标实验；需新增或改造代码接口的归为工程单（走 D 盘 worktree 短命分支），不混入纯研究单进场撞墙。
3. **存储与配额准入**：按[存储生命周期规约](storage-lifecycle.md#容量核对与断点状态)核对本地 C/D/E 盘及目标服务器 ext4、S3 实时水位（黄区先核峰值及预留，红区拒发重写入单）。
4. **工作区与锁已登记**：明确 `root` 还是 D 盘 `existing_worktree`，并在 `leases.json` 登记归属。

### 研究工单必带 5 条科学门禁

1. **先证伪探针，再砸重工程（Cheap-Falsification First）**：涉及高代价全历史大规模重扫、新引擎开发或跨市场重构前，先插入低成本证伪探针，过线再放行重工程、否则按已测假说、样本、执行口径与资源边界剪枝，不外推否定未测条件；本条不禁止按需取数——具体取数边界统一执行 [研究方法与口径规约](research-conventions.md#数据按需获取原则)，不得滑坡为“零拉取”假约束。
2. **完整度优先与自然流转（Quality-Anchored, Not Clock-Boxed）**：靠前置证伪省废活，不靠缩水正式实验赶时间。工单以 DAG 依赖和本阶段科学完成标准驱动，信号探针先验必要覆盖、因果性与归因，正式组合实验另验适用容量、执行通道和对照；不设人为单步截止钟点。仅存在真实外部物理截止点（如交易冻结或用户明示时限）时才做时间倒排。（速度门见 [速度门与比例原则](speed-gate-and-proportionality.md)，仅用于治理代码与调度低效，不用于阉割实验完整度。）
3. **量化 Go/No-Go 阈值**：每张工单写明客观判据；总控凭实测数字做推进/淘汰决策，不凭主观语气续跑。
4. **样本四级隔离与试错计数**：
   - `Dev OOF`：允许调结构与超参；
   - `Seen`：仅做稳定性校验，不反挑超参；
   - `已曝光压力段`（如末 82 日）：仅记压力读数，严禁据此筛选参数；
   - `盲测禁区`（`2026-11+`）：默认绝对零访问。
   - 工单 `manifest.json` 必须如实记录 **`trial_count`**（本单实际尝试的候选特征/参数组数），总控累计继承有证据的历史 Dev 试错底数，新波次或新台账不清零，防隐式多重检验过拟合。
5. **提速与复用门禁**：工程优化类工单必须先交物理耗时账单与跨模块复用清单，先离线小灶验证再上服务器大考；连续 2 轮端到端收益 `< 10%` 时，须交出核秒/硬件物理底证明方可申请止盈。

---

## 4. 事件驱动回调与横向避坑广播

彻底取代总控高频定时轮询刷屏，采用 **Push 为主 + 低频 Watchdog 兜底**：

1. **工兵标准回传协议（写入每张工兵 prompt 末尾）**：
   - 任务完成或遇硬阻塞时，工兵必须调用 `t3_thread_send(threadId="<总控threadId>", mode="queue", message="...")` 推送结构化回执。
   - **强制使用 `mode="queue"`**：确保多工兵同时完工时在总控端安全串行排队验收，不以 `steer` 打断正在进行的验收。
   - 固定回执字段：`[TASK_DONE | TASK_BLOCKED] <编号>`、核心指标与 Go/No-Go 结论、`trial_count`、产物路径（`report.md` / `metrics.json` / `manifest.json`）、自净核验结果、代码 commit/SHA（如有）。
2. **横向避坑广播（`[FACT_ALERT]`）**：
   - 工兵中途一旦发现**上游公共数据 Bug、路径变更或共享环境缺陷**，立即先发一条简短 `[FACT_ALERT]` 进总控 `mode="queue"`；总控核实后立刻记入 `_control/pitfalls.md`，并用 `t3_thread_send(mode="steer")` 广播给同波次共用该数据源的在途工兵，避免重复踩雷。

---

## 5. 无人值守 Watchdog、早盘冻结豁免与熔断边界

仅在夜间或长无人值守时段，总控在 `sirui-quant-research` 同一 `projectId: "b1ce8926-adc3-49ac-8dfe-a71ec1445d84"` 下另开轻量 Watchdog 线程并挂载 `schedule_task(freshSession=true, interval=1500000~1800000)`，确保控制面、工兵与定时任务同项目可见。

1. **分层巡检**：每次唤醒先执行 `python scripts/wave_healthcheck.py`（三盘、冻结窗、控制面 JSON 一致性；需确认远端 Fencing 时加 `--check-remote`）。Watchdog 消费 `anomalies`，对 `running_tasks` 逐个调用 `t3_thread_read(limit=1)` 核对 `status`、`pendingRequestCount`、`updatedAt`；`t3_thread_list` 只作索引，`t3_pending_request` 不列权限审批。
2. **强制免除 20 分钟静默熔断**：
   - A 股交易日北京时间 `08:50–09:40`（由体检冻结窗判定）只核查 `trading-events` 是否正常冻结，等待自然解冻续跑。
   - `pendingRequestCount > 0` 或 `status == "waiting"` 时，向总控 `mode="queue"` 发送 `[WATCHDOG_PENDING_INPUT]` 唤醒处理；破坏性确认仅凭 `createdBy == "user"` 的批准执行。
3. **三档异常处置矩阵（以进展活性 Liveness 而非总耗时 Duration 判停）**：
   - **活进程放行原则**：对应远端/本地活进程存在且检查点或日志仍在推进时继续运行；无活进程静默、重复报错或触发硬红线时介入。
   - **漏回传捞起**：工兵已 `completed/idle` 超过 5 分钟但总控尚未验收 → Watchdog 往总控 `mode="queue"` 补发唤醒消息。
   - **瞬态自愈（最多 1 次）**：SSH 断连、单次超时或上下文过长 → 保留已落盘产物，用 `t3_thread_send(freshContext=true)` 喂断点路径续跑，模型锁死 `gpt-6.2-sol (xhigh)` 不降档。
   - **单轨熔断**：同一工兵连续失败 2 次，或无豁免的 `running` 静默超过 20 分钟且远端无活进程 → `t3_thread_interrupt` 停该轨，按授权核验远端残留与释锁条件，记录残余风险，继续推进其他无依赖轨道。
   - **租约 Fencing**：`leases.json` 仅作调度视图，服务器 `run_guarded.py` 内核锁及真实活进程是唯一互斥权威。TTL 过期仅触发核查告警；实测远端无活进程且内核锁已释放后方可回收租约、放行下一单；探测失败保留租约。
4. **绝对人机刹车线（触发即暂停汇报）**：跨大阶段升级、删非本单自产历史文件、触碰 `2026-11+` 盲测集、磁盘/ext4 跌破红线、或对外发布 `汇报` 展示站。
5. **收口即自毁**：全员收口且无在途工兵时，Watchdog 必须立即调用 `delete_scheduled_task` 卸载自身定时任务（不留 `enabled: false` 残留）。

---

## 6. 五步硬验收与两段式会话回收

总控每收到一条工兵回执，逐项完成以下 5 步才算闭环：

1. **物证抽检**：直读 `report.md`、`metrics.json` 与 `manifest.json`，核对关键数字、样本零泄漏声明与 `trial_count`。
2. **模型与代码基线核验**：核对实际执行模型为 `gpt-6.2-sol`；若有代码改动，分别核验本地 commit、GitHub `origin/main` SHA、服务器同步与测试通过四态。
3. **资源与目录自净**：确认工兵服务器 `/tmp` 热区已清、ext4 无净增、D 盘临时 worktree 已 `git worktree remove`、`leases.json` 已释锁。
4. **两段式会话回收**：
   - **验收即 `settle`**：确认一次性工兵无需追问或返工后，总控立刻调用 `t3_thread_organize(action="settle")`，更新 `run_manifest.json` 并在总结中保留其原生 `link`。
   - **确认再 `archive`**：**永不自动 `archive`** 当天或当阶段刚收口的会话；仅在用户明确发令或跨大阶段确认清单后，按清单批量 `archive`。总控自身待用户审阅终稿后再结项。
5. **阶段结论入账与活坑分诊**：全波次收口后，总控交付一页式全局总结（对照核心公式：各壁垒进展、证伪剪枝项、残余风险与下一阶段候选提案），输出可直接并入 `汇报` 展示站的结构化摘要，并附 **`pitfalls.md` 四分诊清单**（已修 → 删除；仅本波次有效 → 归档；长期数据/环境契约 → 提议合入仓库文档或代码断言；跨波次未修 → 留入下波次新表）。收口分诊不替代第 3 节开新波次前的整表归档切表门禁。
