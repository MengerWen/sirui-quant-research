# 第 18 轮 1b 输入准备与停止记录

**C 停在投影开始前，D 未运行，1b 本轮没有签收。** 北京时间 2026-11-05 18:28:48，本机通过允许的 ssh、ls、cat 核对：`guard-sz344-b6-stage1-r02-6c665cd4.scope` 已不存在，但控制根 `progress.json` 只有 **35/182**，`complete.json` 不存在，也未见 `await_stage2_approval`。按[第 18 轮 PLAN 的停止条件](../../../PLAN/2026-11-05-factor-candidates-round18.md)，停在 C，等待用户转达总控意见。

## 已完成的准备

投影入口为 `scripts/project_factor_candidates_batch1b.py`，测试为 `scripts/tests/test_project_factor_candidates_batch1b.py`。初版提交 `7acf3453d51c868c5a4798c0c5a142ec37233f6c`，最终准备版本 `fb4f0f04598cb59a8be59437dc90276b41bb6020`，均已推送。六项合成测试通过，覆盖完整源 SHA、六列投影和主键、receipt 映射及重复主键拒绝、续跑完整性、双重窗口条件、第二段让路和截止时间。

入口复用结果集合、原生 S3 读取和签收分片解析。先校验整个源文件 SHA，再取 `date`、`code` 和 f54、f126、f133 各买卖两侧的六列。深市 `old__` 与原列名的对应从签收 receipt 解析，逐文件记录源身份、列映射、输出 SHA 和字节数；续跑仅跳过来源与输出 SHA 均一致的文件。

作业规格为 1 核、4 GiB、swap 0、墙钟不超过 30 分钟。进程进入实际 guard scope 后先写 ready，等待本机按真实 scope 名原子写入协调文件，再释放投影；运行中逐文件检查第二段 scope、停止信号和截止时间。以上是已测试的入口能力，**本轮未在 wangly 实际运行**。

## 投影与传输清单

|项目|清单与核对状态|文件载荷字节|
|---|---|---:|
|深市六列投影|683 个交易日、37 个 bank；601 日原集合加 82 日补齐；逐日 receipt 索引已准备，实际分片及六列映射尚未在窗口内解析|估算 134,217,728|
|已签收对照面板及股票集输入|102 个原样文件；用允许的 stat 核对当前大小全部一致，完整内容 SHA 留待窗口内核对|1,406,047,478|
|第 3a 批值及 clock map|B 已传 7 个文件，源、中转及 wenjie 原生 GET 完整 SHA 一致；后续 D 直接复用|434,834,747|
|预计合计|含 B 已传载荷；投影字节为估算，不能视为实际输出|1,975,099,953|

3 GiB 为 3,221,225,472 字节。本轮实际文件载荷只有 B 的 434,834,747 字节；经本机两段链路的载荷合计为 869,669,494 字节，控制信息和协议流量另计。C 新传输为 **0 文件、0 字节**。

深市集合：`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json`，签收清单 SHA `3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6`。683 日索引绑定各 bank 身份及验收记录。完整请求、102 个来源路径/字节/SHA 和逐日 receipt 索引保存在[同名 JSON](2026-11-05-batch1b-acceptance-r2.json)。实际投影源 SHA、最终列映射和输出 SHA 尚未产生。

对照清单覆盖第 1a、1c、2 批、TPLUSONE、第 3a、3b 批的已签收部分，包括第 1c 批后续补齐及第 1a 批补充。第 3a 批的六个分年值文件不重复传输。PIT 行业和日历使用 wenjie 原根 `/home/wenjie/hdd-store/outputs/sirui/published/factor-candidates-reference/fc-batch1a-rq-20261102-r01/`；本轮原生核对 manifest SHA `1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db`，不再从 wangly 复制其导入副本。

## 窗口核对与未验证范围

六次允许的查看起点依次为北京时间 17:20:14、17:31:14、17:48:37、18:00:03、18:12:33、18:28:48；相邻检查按上一条结束时间至少间隔 600 秒。B 的一次性原件读取包含在第二次查看中，源读取进程已退出。

18:00 的一次嵌套 S3FS stat 枚举在 90 秒后本机 SSH 超时；未取得完整物理分片清单，也没有远端 stat 退出确认。未重试该枚举，未用 Python 或其他程序替代。该缺口如实保留，不把 683 日 receipt 索引说成当前物理文件已全部核验。

窗口从未打开，因此没有投影起止时间、实际 guard scope、运行资源证据或 C 传输 SHA。没有创建 wangly 投影临时目录，也没有写入 `D:/MG/_TaskRuntime/sirui/coordination/fc-round18-wangly-window.json`。B6 退出原因未在本任务中调查。

## D 的状态与待定定义

冻结范围仍为 2024-01-02 至 2026-10-30、683 日、两市、16 列。C 输入未齐，未启动季度试跑、全期计算或签收；没有全期外推、实际耗时、逐列缺失率、结构性缺失统计、独立前缀复算、未来信息检查、相关性或 market 同日同值验收结果。五族状态与 OVERVIEW 不变，第 1 批计算 PLAN 尚未追加“已改用投影副本”的记录。

另有一项定义待确认：冻结预注册 `VAR-INDUSTRY-ALGOFLOW-001-01` 先写“同行剔除本股后的均值减行业外均值”，末尾又写“减去同行剔除本股后的同口径中位数”。是否再叠加末尾处理会影响数值；按 PLAN 停在该列，未自行取舍，预注册不改。该问题与本次窗口停止条件分别记录。

## 产物处置

wenjie 已完成的 B scope 不存在；无运行引用、无独有未提交成果的 `/tmp/wenjie-fc-round18-a-01a1aab7` 已用所属仓库的 `git worktree remove` 移除，并复查路径不存在。移除前有 13,073 个文件、逻辑字节 501,971,321、tmpfs 分配字节 532,791,296；这不是系统盘或 S3 的释放量。主检出及其他任务检出保留。

本机 7 个中转文件已普通删除，释放逻辑字节 434,834,747；三处测试临时目录的 15 个文件、287 逻辑字节已释放。两份未测试的 D 准备源码已按完整 SHA 保存并恢复核对到本机任务根 `paused-batch1b-source/`，随后移除工作区副本；它们没有进入运行或签收版本。

wenjie `hdd-store/scratch/sirui/factor-candidates/round18-a/` 的 7 个已校验输入保留，具体消费者是 D 的第 3a 批相关性对照；wangly 签收原件仍是保留源。B 正式诊断、查询意图及 guard 凭证留在其正式根。本机小型证据和暂停源码保留在 `D:/MG/_TaskRuntime/sirui/factor-candidates-round18-a-20261105-01a1aab7/`，预算 64 MiB，复查日期 2026-11-06。没有正在运行的本机中转或投影监控。
