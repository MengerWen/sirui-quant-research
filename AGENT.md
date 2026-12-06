# 公司服务器使用与代码分发

Codex、Claude Code 及其他 agents 在公司服务器上运行计算、查询 Doris，或处理代码位置、服务器更新、结果保存、归档或清理时，必须执行本文件。`AGENTS.md` 指向本文件，`CLAUDE.md` 导入本文件；新增 agent 的入口也应指向同一正文。

## 公司服务器与 Doris 使用规则

以下规则来自「思瑞-算力服务器沟通群」里公司 IT 负责人吴凡和负责 L2 数据的洪玮对所有人及其 AI 的要求，括号内是提出日期（2026 年）。服务器、数据库和带宽多人共用，违反时会被点名叫停。

### 交易时段

- 这项限制只在 A 股交易日生效。交易日北京时间 09:00–09:30，公司的策略和实盘交易要使用投研算力服务器和 Doris，这段时间不跑复杂计算，也不发 SQL（09-29；10-09 因此被叫停）。执行时按 08:50–09:35 留出余量。周六、周日和沪深交易所公告的休市日不受限制；不能确认当天是否开市时，按交易日处理。
- `run_guarded.py` 默认自动预约交易日 08:50 冻结 guard scope、09:35 解冻，长任务从原处继续。窗口内提交的命令等到 09:35 才启动。冻结期间不占 CPU，内存和显存仍保留。做法见 [开发前评核与 Doris 共同方式](docs/agents/compute-preflight-and-doris.md) 的交易保护窗口条款。
- 定时器使用 hdd-store 外的基础 Python 加 `-I` 启动 helper；guard 对缺失/卡住的冻结和缺失的解冻作线程兜底，失败会记录并重试。手动解冻新版 scope 应使用 helper，保留计时事件：从运行仓库执行 `/usr/bin/python3.14 -I scripts/_trading_window.py thaw --unit <unit> --log /run/user/<uid>/sirui-trading-events/<unit>.jsonl`。设置了 `SIRUI_GUARD_RUNTIME_ROOT` 时，日志改为 `<SIRUI_GUARD_RUNTIME_ROOT>/trading-events/<unit>.jsonl`；以 manifest 的 `helper_event_log` 为准。直接 `systemctl --user thaw` 时，存活 guard 会读请求状态补记 `thaw_observed`；guard 已退出时，未结束的扣时区间由上限恢复计时，上限不负责实际解冻。
- 只有在 `run_guarded.py` 的 scope 里运行的任务能这样冻结。其他进程要在 08:50 前结束，或保存进度后停止、09:35 后续跑。
- guard 和 Doris 网关共用 `lv2_snapshot_workspace/src/trading_holidays.json` 的年度日历。周末及公告休市日不等待、不冻结；没有官方日历数据的年份，所有工作日按交易日处理并警告。年度公告发布后补录官方 URL 和休市日期，核对后提交、推送并同步服务器。日历覆盖的是执行当天和未来日期，不取决于被研究数据的历史日期。

### Doris 查询

- 每条查询都带单日条件 `date = 'YYYY-MM-DD'`，不做日期范围查询（07-15、09-29）。所有表按日期索引，每张表十几亿行。
- 必须分页取数：一天的数据有几十万到上百万行，曾有几条 SQL 一次返回 9G（09-29）。本项目把单条查询的结果控制在约一百万行以内，按 `code` 区间等排序键分页；`LIMIT … OFFSET` 每一页都要重新排序、重新扫描，不要用。
- SQL 只负责取数，过滤、排序、聚合和类型转换拉回本地用 Python 做（09-29、10-09）。股票池用 `code` 范围表达，不写成大 `IN` 列表：超过 `max_pushdown_conditions_per_column`（1024）个值的 `IN` 用不上索引，曾被点名效率低（10-09）。
- `order` 是保留字，表名要写成 `` `order` ``（07-15）。官方快照统一从 `l2.snapshot` 读取（09-29）。
- 后续 L2 任务通过 `QueryPlan.for_research(…, tables=…)` 和 `snapshot.io` 网关读取；范围页采用账户共享 SQL 并发上限（实测默认 2，全部任务合计）、行数/字节预算、超预算二分、4 线程整页解析与本地稳定分组。共享配置通过 `snapshot.account_sql.configure_account_sql` 修改，不能按任务另设锁或独立配额；旧版独占锁仍与新版互斥。单表任务也按页调度。新建或续跑计算任务时，必须先执行 [开发前评核与 Doris 共同方式](docs/agents/compute-preflight-and-doris.md)，核对取数入口与配置。
- 深市日内负载预检的 C++ 入口使用 `doris::ResearchGateway`，沿用原生单表 SELECT 构造、账户共享 gate 和工位、交易日历、1,000,000 行／64 MiB 页预算与超限二分。此入口仅提供已登记的预检窄投影，仍通过项目 guard 运行业务。
- 历史 `QueryPlan.create` 的排序流、手写 mysql 和 `scripts/_doris_daily_bar.py` 的市场聚合尚需按入口迁移；不能据文件名推断其已符合上述规则。L1 等不同数据族须保留自己的字段、退市证券和稀疏历史语义，遵循同一查询、资源和恢复规约。

### 资源

- 每个账户限 16 核、128G 内存，超出会被系统强杀（07-15、07-20）。并发和内存按这个配额设计，guard 上限设为 100G；资源上限以此为准，不用再执行命令去探测整机的核数和内存（07-15）。
- 临时需要更大的计算量时，先找吴凡申请加大 CPU 和内存（09-04）。
- 每台机器有一张 A6000，由所有人共享，使用时间要错开（07-13）。冻结 scope 只暂停计算，不释放 GPU 显存；GPU 任务不得跨入交易日 08:50–09:35，须在 08:50 前完成或保存进度并停止、释放显存，09:35 后按授权续跑。

### 存储与 IO

公司机械盘存储按明确路径读取，计算工作集先放入获准的本地热区或内存。分片大小及并发按读取、恢复单位和实测决定。

编写存储计划、设计保存逻辑、启动或恢复写入、验收或清理前，执行 [存储生命周期规约](docs/agents/storage-lifecycle.md)。

### 网络与安全

- 服务器对外带宽只有 10M：尽量使用服务器上已有的资源和文件，不做大规模下载或上传（07-14）。盘中下载要限速（07-17，原话没有给出数值）。本项目按下面的数值执行。这些数值由用户在 10-29 确定，不是群里的原话：
  - 交易日 08:50–09:35 不下载。
  - 交易日 09:35–15:00，wenjie 和 wangly 的全部下载合计不超过 5 Mbit/s（约 610 KiB/s），约占出口的一半。10-29 夜间下载米筐分钟线时，单连接串行、不限速，平均约 4.2 Mbit/s（见[信号周期测量](reports/2026-10/2026-10-29-signal-horizon-decay.md)），所以这类下载一般达不到这个上限。
  - 收盘后和非交易日不限速。下载量仍按 07-14 的要求控制，先复用已有数据。
  - 不另加更严的下载时段或速率。确实需要更严时，写明依据，交用户决定。
- 数据不往外发，服务器出口有监控（07-14）。
- SSH 只用密钥登录（08-10）。不开反向代理，不把密钥放到其他服务器上。已批准的两台公司服务器之间的封存结果采用[内网直传合同](docs/prompts/wangly-to-wenjie-result-sync.md)，本机只协调、不接收结果字节；一次性 token 经 stdin 传递，不进命令行、日志或配置持久件。服务器向本机或外部传出结果按信息敏感度分级：含证券代码、原始行情/因子、逐股预测/持仓或缓存等受控数据须另行审批并服从出口监控（内网直传授权不等于出机授权）；不含任何证券维度的组合级标量汇总（如 `metrics.json`）与工程验收回执（SHA/配额/guard/清理校验）随已批准研究波次默认放行回传，无需逐单重复审批。

### 被要求停止时

群里有人要求停止计算时，立即停止目标任务的全部负载：对 guard scope 执行 `cgroup.kill`（必要时以 `systemctl --user stop <unit>` 等价完成整个 cgroup 的清场），同时停止目标 scope 对应的 `trading-*.timer`、helper service 和外部 guard/启动器，核对 cgroup 无存活进程、定时器及 helper 均不再活动，再停本机控制器、写暂停记录。冻结中的 scope 也要完成同一清场，不能只杀 scope 外的 guard 后等待解冻。只操作被要求停止的任务，不批量停止其他任务的定时器。

## 正式计算启动与续跑

以下为项目执行要求，与上述公司 IT 规则共同执行。启动、续跑或接管长期定参、因子生产、训练和批处理前，必须按 [正式运行前验收、内存准入与断点恢复](docs/agents/long-run-memory-recovery.md#正式运行前验收) 完成科学正确性、执行身份、全期规模、连续稳定性、恢复与工期的逐项验收；内存、异常监控及累计成本按该规约执行，容量与对象状态按 [存储规约](docs/agents/storage-lifecycle.md#容量核对与断点状态) 执行。适用缺口、用户已接受的例外和停止条件如实记录，不将外推、能力已提供或最后一轮成功当成完整验收。

复用已验收证据，补做检查限于任务授权的有界范围；为满足文档或准备验收，不擅自启动全历史计算、训练或部署。规则的事故依据见 [正式定参超时复盘](reports/2026-10/2026-10-31-sse-calibration-overrun-retrospective.md)；具体阈值与专用恢复方案仍按当前任务实测，不照搬历史值。

## 固定位置与用途

| 对象 | 规范位置 | 操作要求 |
| --- | --- | --- |
| 本地开发副本 | [Q2 主仓](docs/agents/storage-lifecycle.md#local-storage) | 主目录维护 `main` 稳定基线；跨平台验证或并行任务按 [worktree 规则](AGENTS.md#分支与-worktree-规则) 开展，验收后合入 `main` |
| 正式代码历史 | 本地仓库 `origin` 对应的 GitHub 仓库 | 已推送 commit 是服务器分发依据；先核对仓库身份 |
| wenjie 运行副本 | `sirui-server-wenjie:/home/wenjie/src/sirui-quant-research` | ext4 上唯一的常规研究运行检出；`sirui-server` 是 wenjie 的别名 |
| wangly 运行副本 | `sirui-server-wangly:/home/wangly/src/sirui-quant-research` | ext4 上唯一的常规研究运行检出 |
| 必需的本地运行组件 | `/home/<账户>/src` 下已部署的 LightGBM、NCCL 等；明确登记的运行时目录 | 核对动态库路径和调用关系后维护；目录名或 `.cache` 标签不能作为删除依据 |

产物、环境、正式索引及热区位置见 [存储生命周期规约](docs/agents/storage-lifecycle.md)。

两台服务器是不同账户。必须分别核对挂载、权限、配额和文件内容；不能根据相同的目录名称推断数据相同，不能为了整齐复制一整套结果。

## 本地到 GitHub

1. 检查本地仓库、分支、远端、暂存区、工作区及与 `origin/main` 的关系，保留其他任务的已有修改。按 `AGENTS.md` 分流：低风险且本地可完整验通的单点改动直接在 `main` 推进；需上 Linux 服务器编译/实测或并行开发的任务，按 `AGENTS.md` 的临时 worktree 落位推进短命分支。
2. 完成一个最小完整改动集合，执行与改动相称的检查，只暂存本项文件或片段。提交前核对暂存 diff 并运行 `python scripts/check_report_artifacts.py`，防止机器转储进入 reports；推送前核对全部待推送 commit。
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

## 依据

- 公司服务器与 Doris 使用规则：「思瑞-算力服务器沟通群」2026-07-13 至 2026-10-09 的通知和讨论。
- [Codex 的 AGENTS.md 发现规则](https://developers.openai.com/codex/guides/agents-md)：通过标准 `AGENTS.md` 入口要求读取本文件。
- [Claude Code 的指令导入](https://code.claude.com/docs/en/memory)：通过 `CLAUDE.md` 的 `@AGENT.md` 导入。
- [S3FS 限制](https://github.com/s3fs-fuse/s3fs-fuse#limitations)及 [SQLite WAL 文件系统要求](https://www.sqlite.org/wal.html)：运行目录和持久归档承担不同用途。
- [Git bundle](https://git-scm.com/docs/git-bundle)：归档 Git 历史，并另存工作区文件。
