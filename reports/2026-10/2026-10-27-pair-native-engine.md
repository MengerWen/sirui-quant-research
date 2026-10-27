# 两市场共用配对 C++ 引擎

本任务执行 [结构提速计划](../../PLAN/2026-10-27-factor-speedup.md) E0–E5。离散结果精确比较，结构改写的浮点值按第 2 节比较；同版本确定性仍逐位验收。Python 路径保留，原生开关在验收前默认关闭。本任务只跑合成数据和单股，不运行整日、速度门或正式计算。

## 版本、隔离与资源

- 起点：`a9fe7e5322bc25cf0681e7fc00ed2786488fac05`，GitHub `MengerWen/sirui-quant-research` 的 `main` 已核对。
- 本机 detached worktree：`D:\MG\pair-native-engine-20261027`，用于隔离三条线的修改与测试；完整改动逐项进入共享 `main`、推送后再继续。
- 服务器 worktree：尚未创建。计划分别使用 `/tmp/wenjie-pair-engine-20261027`、`/tmp/wangly-pair-engine-20261027`，先核对容量、账户和 CPU 指令集，再稀疏检出。不更新两市场线的运行目录。
- 重计算和构建通过 `heavy_task` 串行；100 GiB scope、16 核账户总预算。输入只驻留公司服务器内存；持久结果只留有界派生比较、身份、计数、资源与编译凭证。
- 模型配置及当前 `turn_context` 已核对为 `gpt-6.1-sol / xhigh`。本任务没有译文请求。

## E1：共用容差比较器

### 开发前复用评核

| 现有入口 | 契约与证据 | 决定 |
|---|---|---|
| `scripts/compare_production_pair_stock.py::table_bit_comparison` | Arrow schema、行数、null mask、嵌套 ID 列精确检查；`scripts/tests/test_factor_speed_gate.py` 覆盖分块、字典、股内行序和精度 | 保留原逐位入口。新增包内比较器复用 schema 与分块读取方式，加入浮点容差及完整差异列表。 |
| `formal_exactness.py::canonical_table_frame` | 保留 pandas metadata 声明的 dtype；`test_formal_exactness.py` 覆盖 nullable 整数、分类、字符串和嵌套数组 | 直接复用 Arrow → pandas 规范读取；另保留 Arrow null 与有效 NaN 的区别。 |
| `formal_exactness.py::frame_exactness_identity` / `_canonical_cell` | 值、dtype、缺失身份；嵌套 ID、超 2^53 整数、正负零可辨 | 复用离散列身份与递归精确值编码，不以浮点哈希作为跨版本容差门。 |

比较器默认保留行序；只有调用者明确声明行序无契约、提供完整唯一行键时才按键对齐。浮点存储的计数、判定和选择列由调用者列入 `discrete_columns`，行键始终精确比较。`m` 使用两侧该列有限非零绝对值合并后的中位数，保证比较左右对称；这一定义随比较报告记录。浮点计算按比例缩放后做差，避免极大有限值减法溢出。

边界证据必须给出两侧决定量、边界量或次优量、量级中位数和并列比较键。比较器核对两侧距边界均满足容差，列出该行全部下游变化。边界翻转保留 `passed=false`、`status=review_required`，交用户审；缺失状态、dtype 和行集合变化不归为边界翻转。

### 里程碑状态

比较器实现位于 `因子/algobench/src/algobench/formal_tolerance.py`。包内入口为 `frame_tolerance_comparison`、`table_tolerance_comparison` 和 `DecisionBoundary`；文件入口为 `scripts/compare_factor_tolerance.py`，支持 Parquet、Arrow IPC file/stream。CLI 返回码：通过为 0、缺陷为 1、边界待审为 2；输出使用新文件，不覆盖旧比较凭证。

Windows 隔离测试通过 23 项，覆盖比较器、文件入口和现行速度门比较行为，测试本身 5.13 秒；控制器 6.46 秒、退出码 0。合成 100,000 行、4 列同值比较，原逐位入口 CPU 0.015625 秒 / 墙钟 0.006704 秒，共用容差入口 CPU 0.671875 秒 / 墙钟 0.815597 秒。这是单次冷入口诊断，包含身份构建开销，不是配对引擎性能结论；两者均通过。证据见 [合成比较计时](2026-10-27-pair-native-engine-evidence/e1-synthetic.json)。真实单股尚未验证；当前没有真实数据的边界翻转记录。合成边界用例正确返回待审，不自动放行。

调用示例：

```python
from algobench.formal_tolerance import frame_tolerance_comparison
result = frame_tolerance_comparison(reference, candidate,
    key_columns=("order_id",), discrete_columns=("selected",))
assert result["passed"]  # review_required 同样不会通过此门
```

本机实现已通过检查，准备提交。GitHub 推送、服务器同步与 Linux 验证尚未执行；实现 SHA 在提交后补记。服务器 worktree 均未创建。

## E0、E2–E5 状态

配对生产者、消费者和配置盘点进行中；原生设计、实现及真实单股验收尚未完成。两市场全日函数剖析由市场线提供，E0–E2 不等待剖析。
