# 通用 Doris 取数效率 Implementation Plan

本计划按最小完整改动集合执行、提交、分发并验收。

**Goal:** 用公司服务器上的有界实测，确定后续任务共同采用的取数、解析、分组和资源方案，保持公司 IT 约束与科学数据契约。

**Architecture:** 单日与 code 区间分页，Doris 查询并发保持 1；客户端处理以保留逐股行序、类型和完整性的公共组件实现。真实输入只在 wenjie 内存里保存，读取一次后比较各客户端方案，实际结果决定默认路径。

**Tech Stack:** mysql CLI --quick、PyArrow、Pandas、现有 snapshot 网关、run_guarded、GitHub main。

---

## Task 1: 建立可复现的性能验收

**Files:**
- Create: `lv2_snapshot_workspace/src/snapshot/page_processing.py`
- Create: `lv2_snapshot_workspace/tests/test_page_processing.py`
- Create: `scripts/benchmark_doris_page_processing.py`

1. 公共组件比较增量 Arrow + 哈希分组、有界整页 Arrow + 哈希分组；以原生产 reader 作基线。
2. 核对无序股票、重复事件、组内顺序、dtype、NULL、空页、股票池过滤与超预算失败；本地通过隔离的 pytest 入口验证。
3. 服务器用 2024-12-30、2026-06-30，两日深市主板、创业板、沪市各一段 80 个代码，原 09:30–09:35 窗口，三张表各一条简单 SQL，共 18 条。
4. 每条最多 64 MiB TSV、1,000,000 行、120 秒；失败立即停止，不自动重试；不发旧 IN/ORDER BY，不做 COUNT、EXPLAIN 或共享配置修改。
5. 每个输入只查一次；在内存里交替顺序重复三轮，比较增量与 buffered 的 1/2/4/8 线程设置，逐股数据精确核对。
6. 用现有 build_event_stream 核对实际事件标准化输出，另测同一输入的解析、分组、规范化与合计时间；区分实测和外推。
7. 检查后只提交本项文件，及时 push，确认 GitHub main 包含目标 SHA。

## Task 2: 在 wenjie 验证

1. 核对账户、main、HEAD、origin、工作区、worktree、ignored 内容、进程 cwd/maps/fd 引用、quota 和指定 tmp 容量。
2. 无运行依赖且清洁后，fetch 并快进到已推送目标 SHA；核对 HEAD、指令文件和环境。wangly 不同步、不运行本任务。
3. 用 100G guard、16 核上限、heavy_task 锁、watchdog 运行验收；热字节码在本任务 /tmp，配置、统计、哈希和回执持久化到 wenjie 输出目录。
4. 保存逐页和逐方案实测；原始公司数据不写入本机，也不写入 GitHub；异常保留证据并停止。
5. 完整读取调用对三个代码段轮换顺序各重复三轮，最多 27 条 SQL；固定与自适应页宽按同一 256 代码范围、三张表完成配对遍历，并复测，核对原始行与规范化事件的多重集。

## Task 3: 根据实测确定通用默认

1. 只有数据与实际事件标准化精确一致、速度和资源通过的候选才能作为默认。
2. 将胜出方案纳入共享 code-range reader，并执行相关 IO、QueryPlan、scheduler 回归；说明不同页大小和数据类型的适用边界。
3. 规范后续任务共同入口：分页目标、单查询、全路径遥测、总内存与 CPU 预算、早盘避让、恢复验收和本地热处理。
4. 审计旧入口，标明仍需迁移的手写 SQL、数据库聚合或依赖排序流的路径；不得声称历史代码已全部改造。
5. 对完整改动逐项提交、推送，同步仅 wenjie；完成后保存 ISO 日期报告，分别记录本地、GitHub、服务器同步和实测状态。

本任务不运行全历史、训练、L2 与米筐阶段重叠，不中断 wangly 现有计算，不清除共享数据库缓存。
