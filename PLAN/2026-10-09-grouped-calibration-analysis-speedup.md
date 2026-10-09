# 深市分组校准分析提速 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在保持科学定义和既有计算进度的条件下，减少分组校准分析耗时，并恢复 wangly 的 601 日计算。

**Architecture:** 分析按阶段保存可验证恢复点。求解器、并发和重复预处理作为受控执行选项，差分核对后再用于续跑；L2、米筐和面板复用已验收结果。历史进程只有内存中的分析成果受服务器访问权限限制，无法导出时按已授权范围从分析阶段重新执行。

**Tech Stack:** Python、pandas、PyArrow、SciPy HiGHS、ProcessPoolExecutor、项目 guard 和 GitHub 版本分发。

---

### Task 1: 阶段保存与恢复

**Files:**
- Create: `scripts/_grouped_calibration_checkpoints.py`
- Modify: `scripts/run_grouped_calibration_precheck_analysis.py`
- Test: `因子/algobench/tests/test_grouped_calibration_analysis_checkpoints.py`

实现并核对阶段序列、输入/配置/源码身份、输出哈希和恢复拒绝条件。已完成阶段在回执发布前保存，恢复时跳过已验收阶段并还原选定预测列。

### Task 2: 回归执行与重复计算提速

**Files:**
- Modify: `scripts/run_grouped_calibration_precheck_analysis.py`
- Modify: `因子/algobench/src/algobench/grouped_calibration_precheck.py`
- Test: `因子/algobench/tests/test_grouped_calibration_precheck.py`
- Create: `scripts/benchmark_grouped_calibration_analysis.py`

比较同样本 highs/highs-ipm 的目标值、系数、预测、原子值和惩罚项。独立价格段并行，输入列投影、共享市场标签及分界预处理保持有效样本和权重一致。必要检查通过后，形成独立 commit 并推送。

### Task 3: 分析阶段续跑与版本证据

**Files:**
- Modify: `scripts/continue_grouped_calibration_precheck.py`
- Modify: `scripts/_grouped_calibration_execution.py`
- Test: `因子/algobench/tests/test_grouped_calibration_precheck_controller.py`
- Test: `因子/algobench/tests/test_grouped_calibration_precheck_resume.py`

增加从已验收面板和检查点接续分析的入口，明确记录源科学版本、执行优化版本和兼容性证据；不得放宽为任意源码变化。保存当前日志后停止旧 scope/进程组，确认停止后处理本机控制器，再同步已发布目标 commit。guard 100G、heavy_task 锁、watchdog 和早盘静默规则继续有效。

### Task 4: 实际验证与交付

Windows 通过 `scripts/run_windows_pytest.py` 运行明确测试节点；服务器执行已发布的小样本差分与性能比较，比较范围和资源受 guard 控制。601 日续跑检查复用回执、实际启动命令、版本、进度和资源；报告本地提交、GitHub 推送、wangly 同步和实际运行四项状态。wenjie 不在本次运行和同步范围内。

## 验收条件

- 六个 kernel、候选资格、层次中位数、股票等权、fold、seed、样本上限、penalty、方案及 K 保持不变。
- 检查点损坏、身份不一致、guard/OOM 和数据计数失败时停止并保存证据。
- 优先保留可读取的已完成成果；无法导出历史进程的分析内存时，只重新执行未验收的分析阶段。不以减样本或重跑全流程作为提速。
- 独立改动各自检查、提交、推送，不夹带现有其他任务的修改。
