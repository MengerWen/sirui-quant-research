# 公司服务器使用、代码分发与存储清理

Codex、Claude Code 及其他 agents 在公司服务器上运行计算、查询 Doris，或处理代码位置、服务器更新、结果保存、归档或清理时，必须执行本文件。`AGENTS.md` 指向本文件，`CLAUDE.md` 导入本文件；新增 agent 的入口也应指向同一正文。

## 公司服务器与 Doris 使用规则

以下规则来自「思瑞-算力服务器沟通群」里公司 IT 负责人吴凡和负责 L2 数据的洪玮对所有人及其 AI 的要求，括号内是提出日期（2026 年）。服务器、数据库和带宽多人共用，违反时会被点名叫停。

### 交易时段

- 这项限制只在 A 股交易日生效。交易日北京时间 09:00–09:30，公司的策略和实盘交易要使用投研算力服务器和 Doris，这段时间不跑复杂计算，也不发 SQL（09-29；10-09 因此被叫停）。执行时按 08:50–09:35 留出余量。周六、周日和沪深交易所公告的休市日不受限制；不能确认当天是否开市时，按交易日处理。
- `run_guarded.py` 默认自动预约交易日 08:50 冻结 guard scope、09:35 解冻，长任务从原处继续。窗口内提交的命令等到 09:35 才启动。冻结期间不占 CPU，内存和显存仍保留。做法见 [通用计算效率规约](docs/agents/compute-efficiency.md) 第 8 条。
- 定时器使用 hdd-store 外的基础 Python 加 `-I` 启动 helper；guard 对缺失/卡住的冻结和缺失的解冻作线程兜底，失败会记录并重试。手动解冻新版 scope 应使用 helper，保留计时事件：从运行仓库执行 `/usr/bin/python3.14 -I scripts/_trading_window.py thaw --unit <unit> --log /run/user/<uid>/sirui-trading-events/<unit>.jsonl`。设置了 `SIRUI_GUARD_RUNTIME_ROOT` 时，日志改为 `<SIRUI_GUARD_RUNTIME_ROOT>/trading-events/<unit>.jsonl`；以 manifest 的 `helper_event_log` 为准。直接 `systemctl --user thaw` 时，存活 guard 会读请求状态补记 `thaw_observed`；guard 已退出时，未结束的扣时区间由上限恢复计时，上限不负责实际解冻。
- 只有在 `run_guarded.py` 的 scope 里运行的任务能这样冻结。其他进程要在 08:50 前结束，或保存进度后停止、09:35 后续跑。
- guard 和 Doris 网关共用 `lv2_snapshot_workspace/src/trading_holidays.json` 的年度日历。周末及公告休市日不等待、不冻结；没有官方日历数据的年份，所有工作日按交易日处理并警告。年度公告发布后补录官方 URL 和休市日期，核对后提交、推送并同步服务器。日历覆盖的是执行当天和未来日期，不取决于被研究数据的历史日期。

### Doris 查询

- 每条查询都带单日条件 `date = 'YYYY-MM-DD'`，不做日期范围查询（07-15、09-29）。所有表按日期索引，每张表十几亿行。
- 必须分页取数：一天的数据有几十万到上百万行，曾有几条 SQL 一次返回 9G（09-29）。本项目把单条查询的结果控制在约一百万行以内，按 `code` 区间等排序键分页；`LIMIT … OFFSET` 每一页都要重新排序、重新扫描，不要用。
- SQL 只负责取数，过滤、排序、聚合和类型转换拉回本地用 Python 做（09-29、10-09）。股票池用 `code` 范围表达，不写成大 `IN` 列表：超过 `max_pushdown_conditions_per_column`（1024）个值的 `IN` 用不上索引，曾被点名效率低（10-09）。
- `order` 是保留字，表名要写成 `` `order` ``（07-15）。官方快照统一从 `l2.snapshot` 读取（09-29）。
- 后续 L2 任务通过 `QueryPlan.for_research(…, tables=…)` 和 `snapshot.io` 网关读取；范围页采用账户共享 SQL 并发上限（实测默认 2，全部任务合计）、行数/字节预算、超预算二分、4 线程整页解析与本地稳定分组。共享配置通过 `snapshot.account_sql.configure_account_sql` 修改，不能按任务另设锁或独立配额；旧版独占锁仍与新版互斥。单表任务也按页调度。新建或续跑计算任务时，必须先执行 [通用计算效率规约](docs/agents/compute-efficiency.md)，核对取数入口与配置。
- 深市日内负载预检的 C++ 入口使用 `doris::ResearchGateway`，沿用原生单表 SELECT 构造、账户共享 gate 和工位、交易日历、1,000,000 行／64 MiB 页预算与超限二分。此入口仅提供已登记的预检窄投影，仍通过项目 guard 运行业务。
- 历史 `QueryPlan.create` 的排序流、手写 mysql 和 `scripts/_doris_daily_bar.py` 的市场聚合尚需按入口迁移；不能据文件名推断其已符合上述规则。L1 等不同数据族须保留自己的字段、退市证券和稀疏历史语义，遵循同一查询、资源和恢复规约。

### 资源

- 每个账户限 16 核、128G 内存，超出会被系统强杀（07-15、07-20）。并发和内存按这个配额设计，guard 上限设为 100G；资源上限以此为准，不用再执行命令去探测整机的核数和内存（07-15）。
- 临时需要更大的计算量时，先找吴凡申请加大 CPU 和内存（09-04）。
- 每台机器有一张 A6000，由所有人共享，使用时间要错开（07-13）。

### 存储与 IO

- `hdd-store` 是 HDD 上的分布式存储（S3FS），IO 瓶颈大。计算要用的数据，先拉到本地缓存（约 10G 配额）或内存（每人 128G）里再算（09-29）。存进 `hdd-store` 的数据按读取和恢复单位拆成可并行读取的有界分片（07-21）；分片大小与并发通过实测确定，避免每股重复写公共元数据或制造海量细碎文件。
- 存储占用过高会被要求清理（09-09）。那次占用高，是因为任务失败后从头重算、没有复用已有结果；重跑时先复用已经验收的结果。

### 写入、保留与到期

在 `wenjie` 或 `wangly` 编写 PLAN、修改文件保存逻辑、新建或续跑会写文件的任务、保留材料或实施清理前，必须执行 [服务器写入与产物生命周期准则](docs/agents/storage-lifecycle.md)。

- **先决定是否需要生成。** 每类结果须有明确的后续读取方或验收用途；只使用冻结参数的任务，通常无需长期保存定参原料、加工缓存和逐股成功诊断。扩展统计只按实际研究问题生成。
- **在 PLAN 中算完整任务的空间。** 写清最终保留量、临时与迁移峰值、同账户其他任务的预计新增量，以及清理时点；分别核对系统盘、S3 和热暂存。小任务可直接记在任务说明中，沿用已有记录，避免重复建账。
- **代码只保存必要内容。** 复用已验收结果和唯一来源，共享定义只写一次，选择合适的列式格式、压缩、分片和有界诊断；保存逻辑的评审同时检查全期增长。
- **验收和清理一起收尾。** 完整单日或阶段验收后，及时处理已无消费者和恢复义务的自有中间文件；保留必要身份、结论、异常和删除凭证。交付时核对实际保留量与未清事项。

这些要求由 agent 在计划、实现、执行和验收中逐项落实。容量估计不足或写入异常时先调整任务，不继续堆积输出。历史事故及逐批证据见 [双账户存储复盘](reports/2026-10/2026-10-16-server-storage-retrospective.md)。

### 网络与安全

- 服务器对外带宽只有 10M：尽量使用服务器上已有的资源和文件，不做大规模下载或上传（07-14）。盘中下载要限速（07-17，原话没有给出数值）。本项目按下面的数值执行。这些数值由用户在 10-29 确定，不是群里的原话：
  - 交易日 08:50–09:35 不下载。
  - 交易日 09:35–15:00，wenjie 和 wangly 的全部下载合计不超过 5 Mbit/s（约 610 KiB/s），约占出口的一半。10-29 夜间下载米筐分钟线时，单连接串行、不限速，平均约 4.2 Mbit/s（见[信号周期测量](reports/2026-10/2026-10-29-signal-horizon-decay.md)），所以这类下载一般达不到这个上限。
  - 收盘后和非交易日不限速。下载量仍按 07-14 的要求控制，先复用已有数据。
  - 不另加更严的下载时段或速率。确实需要更严时，写明依据，交用户决定。
- 数据不往外发，服务器出口有监控（07-14）。
- SSH 只用密钥登录（08-10）。不开反向代理，不把密钥放到其他服务器上；两台服务器之间传结果时，经本机中转（09-04）。

### 被要求停止时

群里有人要求停止计算时，先 SIGKILL 服务器上产生负载的计算进程组（包括 guard scope），同时停止这些 scope 对应的 `trading-*.timer` 和 helper service；确认已经停干净，再停本机控制器、写暂停记录。冻结中的 scope 可用 `cgroup.kill` 或 `systemctl --user stop <unit>` 停止，不能只杀 scope 外的 guard 后等待解冻。只操作被要求停止的任务，不批量停止其他任务的定时器。

## 正式计算启动与续跑

以下为项目执行要求，与上述公司 IT 规则共同执行。启动、续跑或接管长期定参、因子生产、训练和批处理前，必须按 [计算效率规约](docs/agents/compute-efficiency.md#正式运行前验收) 完成科学正确性、执行身份、全期规模、连续稳定性、恢复与工期的逐项验收；内存、异常监控及累计成本按该规约执行，容量与对象状态按 [存储规约](docs/agents/storage-lifecycle.md#容量核对与断点状态) 执行。适用缺口、用户已接受的例外和停止条件如实记录，不将外推、能力已提供或最后一轮成功当成完整验收。

复用已验收证据，补做检查限于任务授权的有界范围；为满足文档或准备验收，不擅自启动全历史计算、训练或部署。规则的事故依据见 [正式定参超时复盘](reports/2026-10/2026-10-31-sse-calibration-overrun-retrospective.md)；具体阈值与专用恢复方案仍按当前任务实测，不照搬历史值。

## 固定位置与用途

| 对象 | 规范位置 | 操作要求 |
| --- | --- | --- |
| 本地开发副本 | `D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\sirui-quant-research` | 主目录维护 `main` 稳定基线；跨平台验证或并行任务在 D 盘独立 worktree 的短命分支开展，验收后合入 `main` |
| 正式代码历史 | 本地仓库 `origin` 对应的 GitHub 仓库 | 已推送 commit 是服务器分发依据；先核对仓库身份 |
| wenjie 运行副本 | `sirui-server-wenjie:/home/wenjie/src/sirui-quant-research` | ext4 上唯一的常规研究运行检出；`sirui-server` 是 wenjie 的别名 |
| wangly 运行副本 | `sirui-server-wangly:/home/wangly/src/sirui-quant-research` | ext4 上唯一的常规研究运行检出 |
| 持久结果与运行证据 | `/home/<账户>/hdd-store/outputs/sirui/<唯一运行目录>` | 日志、配置、指标、模型、恢复材料随结果保存；记录账户及代码 SHA |
| 正式结果索引 | `/home/<账户>/hdd-store/outputs/sirui/formal-results` | 只放指向实际结果目录的链接 |
| 持久中间数据 | `/home/<账户>/hdd-store/scratch/sirui/<唯一任务目录>` | 记录所属任务、恢复用途、保留条件；验收后按授权清理 |
| 历史代码归档 | `/home/<账户>/hdd-store/outputs/sirui/code-archives/<YYYY-MM-DD>/` | 保存源码快照、Git bundle、文件哈希和恢复说明；归档不可覆盖 |
| 系统盘研究材料归档 | `/home/<账户>/hdd-store/outputs/sirui/system-disk-archive/<YYYY-MM-DD>/` | 保存旧运行日志、研究缓存、输入证据及完整性清单 |
| 默认 Python 环境 | 由 `scripts/server-env.sh` 选择当前锁文件对应的本地 venv | 启动、部署或排障时执行[默认环境说明](docs/agents/server-environment.md)，记录实际解释器及验收凭证 |
| Python 持久来源 | `/home/<账户>/hdd-store/.venvs/sirui` | 保留作为包来源和历史审计材料，不随源码或热缓存清理 |
| 必需的本地运行组件 | `/home/<账户>/src` 下已部署的 LightGBM、NCCL 等；明确登记的运行时目录 | 核对动态库路径和调用关系后维护；目录名或 `.cache` 标签不能作为删除依据 |
| 短期计算暂存 | 经检查可用的 `/tmp/<账户>-<任务标识>` 或已授权的本地 scratch | 启动前检查容量、内存限制、属主与其他任务；设置空间上限，恢复点持久化到 S3 |

`hdd-store` 是 S3FS 挂载。GitHub 保存正式源码历史，S3 保存历史源码归档和计算材料，ext4 保存少量正在使用的运行副本。S3FS 的目录操作和文件锁语义与本地磁盘不同；Git 检出、SQLite/WAL、频繁小文件操作不作为其常规运行用途。不得把运行仓库整体放到 S3FS 后直接开展新计算。

两台服务器是不同账户。必须分别核对挂载、权限、配额和文件内容；不能根据相同的目录名称推断数据相同，不能为了整齐复制一整套结果。

## 本地到 GitHub

1. 检查本地仓库、分支、远端、暂存区、工作区及与 `origin/main` 的关系，保留其他任务的已有修改。按 `AGENTS.md` 分流：低风险且本地可完整验通的单点改动直接在 `main` 推进；需上 Linux 服务器编译/实测或并行开发的任务，在 D 盘临时 worktree 的短命分支（如 `wip/<任务>`、`t3/<任务>`）推进。
2. 完成一个最小完整改动集合，执行与改动相称的检查，只暂存本项文件或片段。提交前核对暂存 diff；推送前核对全部待推送 commit。
3. 推送与核对：
   - **预验证阶段（短命分支）**：推送临时分支到 `origin/<分支>`，供服务器在独立临时目录拉取编译/实测；不将未通过目标环境验证的改动直接推入 `origin/main`。
   - **正式交付（`main`）**：验收通过后将干净的最终 commit 合入 `main` 并推送到 `origin/main`，通过 `git ls-remote origin refs/heads/main` 核对 GitHub 已包含目标 SHA（出现后续提交时核对目标为其祖先），再清理临时分支与 worktree。
4. 记录仓库远端、分支、目标完整 SHA、检查结果及本地提交/GitHub 推送状态。每个独立仓库分别验收。根仓库提交不得夹带其他任务尚未授权的子模块指针变化。

禁止把未提交源码通过 SCP、共享目录或 S3 当成正式版本分发。远端认证失败时先诊断认证或网络，保留本地成果。

## 更新服务器运行副本

本项目维护 wenjie、wangly 两个运行副本。用户要求“两台都使用最新 main”，或要求同步服务器而未限定账户时，默认检查并同步两台，使其指向同一个已发布的目标 SHA。明确只更新某账户时按指定范围执行，同时核对并报告另一账户的版本及是否落后。GitHub 推送不会自动更新服务器；每次分发都须分别验收两台状态。

仍有计算依赖旧检出时保留其运行版本，报告未同步的账户、SHA 和原因，待任务完成后再同步。源码同步不授权训练、全历史计算、服务重启或部署。

短命分支需在服务器编译或实测时，不得切换或污染上述 `main` 正式运行副本：在独立临时目录（如 `/tmp/<账户>-<任务标识>` 或已登记任务目录）拉取 `origin/<临时分支>` 完成构建与验收，结束后按清理规则移除临时检出；只有合入 `origin/main` 的目标 SHA 才可快进同步到正式运行副本。

1. 使用对应 SSH 别名，核对 `id -un`、`$HOME`、运行目录、Git 远端身份、分支、完整 SHA，以及 `git status --porcelain=v1 --untracked-files=all`。检查 ignored 文件、外部 worktree、子模块及需要保留的运行材料。
2. 检查该账户的进程、子进程、工作目录、命令参数、映射和打开文件，确认没有任务依赖即将变化的检出。读取失败须解释并核对；不得以一次进程名称筛选代替引用检查。已有计算继续保留。
3. 清洁、无运行依赖、在 `main` 且可以快进的检出，执行 `git fetch origin main`，核对目标 SHA 已在 GitHub main 中，然后 `git merge --ff-only <目标完整SHA>`。禁止 `reset --hard`、`clean`、强制切换或 stash 隐藏未保存成果。
4. 历史 detached HEAD 或分叉检出不能快进时，采用下面的“历史检出迁移”流程；发现脏文件或正在运行的任务时，先保存成果或等待任务完成，再更新。
5. 验收 `main`、`HEAD == 目标SHA`、远端正确、工作区清洁；核对 `AGENT.md`、`AGENTS.md`、`CLAUDE.md` 与目标 commit 一致。只做必要的版本、语法、环境检查，不启动业务计算。
6. 分别报告本地提交、GitHub 推送、服务器同步、业务运行四项状态。同步完成时，业务运行记为“未启动”，直至得到任务范围内的运行授权并实际执行。

### 历史检出迁移

1. 核对无运行引用，记录原路径、HEAD、分支、全部 refs、common Git 目录、worktree 列表、工作区及 ignored 文件。保留独有提交，即使它们不属于当前 main。
2. 将源码及必要未提交/ignored 成果打包到 S3 归档。Git 历史使用同时包含 `--all` 和显式 `HEAD` 的独立 bundle；detached HEAD 不能只依赖 `--all`。共享 Git 目录的各历史 HEAD 都要进入 bundle。
3. 对每个原文件记录 SHA-256、大小、相对路径；记录符号链接目标。重新读取 S3 包，核对整个包哈希及每个成员的内容哈希；执行 `git bundle verify`、核对 bundle refs，并实际恢复检出核对 SHA 和源码。Git bundle 不包含工作区、ignored 文件、仓库配置或凭据，源码包负责需要保留的文件。
4. 归档验收后，将旧检出改名为本任务的临时保留路径，保持属主和权限。读取原仓库的 `core.sshCommand`、`pull.ff`、`fetch.prune` 等连接与同步配置。服务器使用专用 GitHub transport 时，新建检出必须沿用已验证可用的 transport；其配置引用现有认证入口，密钥和凭据留在原有受保护位置。使用已核对的 origin URL 新建规范路径上的 `main` 检出，再执行服务器验收。更新失败则保留旧目录并报告恢复位置；不覆盖旧成果。
5. 新运行副本验收通过后，按已授权范围清除临时旧目录。历史 worktree 使用所属仓库的 `git worktree remove`，不得强制删除 dirty worktree。共享 Git 目录只有在没有剩余 worktree、独有 refs 已归档且恢复验证通过时才可清理。
6. 历史路径仍被配置引用时，为旧路径保留归档说明，注明 S3 包、SHA、恢复方法；新任务引用规范运行目录。需要历史代码或数据时，先恢复到独立、资源受控的任务目录，按该任务另行验收，不在 S3 归档内运行。

已有专用 transport 时，新建检出的命令形式如下。执行前将 `retained_repo`、`runtime_repo` 设置为已核对的绝对路径；目标目录必须不存在。没有 `core.sshCommand` 时使用已验证的默认认证方式，不凭空设置 transport。

```bash
origin_url=$(git -C "$retained_repo" remote get-url origin)
transport=$(git -C "$retained_repo" config --local --get core.sshCommand)
git -c core.sshCommand="$transport" clone \
  --config core.sshCommand="$transport" \
  --config pull.ff=only --config fetch.prune=true \
  --branch main --single-branch "$origin_url" "$runtime_repo"
git -C "$runtime_repo" config --get core.sshCommand
git -C "$runtime_repo" ls-remote origin refs/heads/main
```

clone 完成后仍须核对精确目标 SHA、清洁状态及指令文件。专用 transport 的入口在 `/home/<账户>/.config/sirui-github-deploy/git-transport`，以原仓库实际配置为准；全局 SSH 的连接结果不能替代该入口的验收。

网络较慢时，可以将已归档、已核对的旧检出作为 Git 对象缓存：使用 `git clone --local --no-hardlinks --branch main <旧保留检出> <新运行路径>`，将新检出的 origin 设置回已核对的 GitHub URL，保存原有 transport 配置，再执行 `git fetch origin main`、目标 SHA 核对和 `git merge --ff-only <目标SHA>`。只复用已提交的 Git 对象；旧目录的 untracked/ignored 成果保存在归档中。新检出必须有独立 Git 目录，不能依赖旧目录的 alternates 或硬链接；满足完整验收条件后才清理旧目录。

## 清理顺序与删除条件

系统盘每个账户配额约 9.54 GiB，以当次 `quota -w` 为准。个人余量和任务待写峰值按 [生命周期准则第 2 节](docs/agents/storage-lifecycle.md#2-三类存储分别做预算) 核对，准入入口复用 `scripts/_system_storage_policy.py` 的统一余量。S3 容量、共享 `/tmp` 容量和个人系统盘配额分别记录。

1. 先做只读清单：逐项记录路径、文件系统、属主、实际分配字节、最后变动时间、运行引用和用途。不递归统计整个 S3 桶；对指定任务目录分批检查，并对超时的本任务辅助进程做退出确认。
2. 已停用的 IDE 旧版本、已完成安装的下载缓存、已标记 obsolete 且有完整替代版本的旧扩展，可以在授权范围内清理。保留当前版本及需要的回退版本、正在使用的 CLI、全部用户状态和配置。执行前重查进程、映射、打开文件和文件是否增长。
3. 旧研究材料先归档、从 S3 回读校验，再移除系统盘副本。文件名含 cache、log、tmp 不能证明可删；结果、恢复输入、实际数据样本和研究证据都按成果处理。
4. 旧源码检出按“历史检出迁移”保存提交与文件后清理。当前运行副本、Python/编译环境、动态库、SSH 密钥、凭据、IDE 会话/状态数据库、正在使用的恢复材料均受保护。
5. 每次删除使用已经核对的绝对路径白名单。重查路径未被符号链接替换、仍属当前账户、文件系统与内容清单未变，拒绝跨文件系统递归删除。记录逐项结果；不使用通配符、整个 `.cache` 或整个 `src` 作为删除目标。
6. 清理后复查配额、被删路径、保留项、运行副本和归档可读性，记录实际释放空间及遗留原因。权限拒绝、内容不明或仍被使用的材料继续保留，不能报告其已清理。

归档包是自包含的审计材料，应附 `manifest.json`、校验值和 `RESTORE.md`。恢复时先校验包，再解包到新目录；核对链接目标后使用。原路径留下的小型说明只指向归档，不伪装成仍可执行的历史源码目录。

## 依据

- 公司服务器与 Doris 使用规则：「思瑞-算力服务器沟通群」2026-07-13 至 2026-10-09 的通知和讨论。
- [Codex 的 AGENTS.md 发现规则](https://developers.openai.com/codex/guides/agents-md)：通过标准 `AGENTS.md` 入口要求读取本文件。
- [Claude Code 的指令导入](https://code.claude.com/docs/en/memory)：通过 `CLAUDE.md` 的 `@AGENT.md` 导入。
- [S3FS 限制](https://github.com/s3fs-fuse/s3fs-fuse#limitations)及 [SQLite WAL 文件系统要求](https://www.sqlite.org/wal.html)：运行目录和持久归档承担不同用途。
- [Git bundle](https://git-scm.com/docs/git-bundle)：归档 Git 历史，并另存工作区文件。
