# 固定 16 路生产计算 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 固定 16 核、16 个计算进程、每进程 1 个原生线程；日期首批和异步回调期间均允许 16 路。

**Architecture:** 将异步日终回调开关与 CPU 预留分开。生产入口显式配置首批 16、预留 0、异步回调。保留 110 GB、swap 0、内存派发保护和已完成日期复用。

**Tech Stack:** Python、pytest、ProcessPoolExecutor、systemd cgroup v2、现有 raw-bank 日提交及校验回执。

---

### Task 1: 固定生产入口

- 修改 `因子/algobench/tests/test_resume_open5m_raw_bank.py`，断言固定首批 16、回调预留 0、异步回调开关和解析线程 1；先运行该节点确认失败。
- 修改 `scripts/resume_open5m_raw_bank.py`，保持资源锁、CPU 配额、内存上限和 swap 设置。
- 使用 `python scripts/run_windows_pytest.py --log reports/2026-09/2026-09-15-fixed16-entry.log --timeout 300 -- 因子/algobench/tests/test_resume_open5m_raw_bank.py -v --tb=short` 验证。

### Task 2: 分离回调与预留并验证并发

- 修改 `lv2_snapshot_workspace/tests/test_scheduler.py`，用消费者屏障验证两个日期的首批 16 路，并验证首日回调与下一日 16 路计算重叠。
- 修改 `lv2_snapshot_workspace/src/snapshot/scheduler.py`、`scripts/run_open5m_raw_bank.py`、`因子/algobench/src/algobench/formal_raw_bank_startup.py`，贯通独立回调开关；原有非零预留配置兼容。
- 保留内存高水位暂停派发及恢复测试。Windows 测试只通过隔离入口串行运行。

### Task 3: 恢复身份与已完成日期复用

- 修改 `因子/algobench/src/algobench/formal_audit_retention.py` 的工程配置兼容检查，只允许既定生产资源配置，不放宽因子、日期或冻结参数身份。
- 使用现有正式生产恢复入口测试，验证完成日期不产生新计算任务，面板校验和保持不变。
- 对命名文件执行回归测试和 diff 检查，单独提交并推送，不包含工作区其他修改。

### Task 4: 日期边界接续与在线验证

- 核对服务器 revision、工作树、guard、账户锁、业务子进程和 cgroup。
- 等当前计算日期完整提交、校验、发布和释放；记录完成日期与面板 SHA256，保留全部正式结果和控制证据。
- 在安全日期边界结束旧 guard，确认子进程退出和锁释放；服务器仅 fast-forward 到已验证提交，再通过现有 resume 入口启动。
- 核对 CPU 16 核、池 16、线程 1、首批及回调期间派发 16、110 GB 与 swap 0；复核完成日期复用。
- 写日期命名验收报告。保持本会话每小时检查；不创建定时任务，不启动标签、评估或模型工作。
