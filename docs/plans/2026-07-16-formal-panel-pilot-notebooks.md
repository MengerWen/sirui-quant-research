# Formal Panel、Pilot 与 Notebook 实施计划

> **执行约束：** 本计划在现有 `sirui-quant-research` 子模块工作区内执行；不创建 worktree，不执行 commit/push，不改上层仓库。

**目标：** 在不新增 Doris 网关、不改变日级抽取红线的前提下，补齐正式因子全样本 runner、跨轻重年份 pilot、YAML 驱动 notebook 生成执行器、服务器 RUNBOOK 与离线测试。

**架构：** 新增 `algobench.formal_panel` 作为可测试的编排层，复用 RQData instruments attention universe、`QueryPlan`、`DailyScheduler`、`events_from_tables` 与 `FormalFactorEngine`。生产脚本只做参数解析。Pilot 将正式因子消费者与现有正式标签价格消费者注册到同一个日计划，之后用锁定的 RQData 价格批次组装九标签；notebook 生成器直接读取预注册 YAML，不复制因子清单。

**技术栈：** Python 3.10+、pandas、PyArrow、PyYAML、nbformat/nbclient、pytest。

---

### Task 1：runner 合约测试

**Files:**

- Create: `因子/algobench/tests/test_formal_panel_runner.py`
- Create: `因子/algobench/src/algobench/formal_panel.py`
- Create: `scripts/run_formal_panel.py`

1. 用 mock scheduler 写失败测试：每天仅一个显式 codes 计划、完整 shard/telemetry 写入、第二次 `resume=True` 日粒度跳过。
2. 写列契约失败测试：payload 缺任一 engine/YAML formal column 时拒绝落盘。
3. 写深市双保险测试：universe 和抽回三表任一出现非 `0/3` 前缀即失败。
4. 实现最小编排层与 CLI；输出保持在 `$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030`。
5. 运行：`python -m pytest tests/test_formal_panel_runner.py -q`，预期全部通过。

### Task 2：pilot 全链路

**Files:**

- Create: `scripts/run_pilot.py`
- Modify: `因子/algobench/research/factor_lab.py`

1. 从缓存交易日选取 2020、2023、2026 各 5 日，从三段共同可用深市 universe 等距选约 10 股票。
2. 同一 `DailyScheduler` 日计划同时运行 formal factor 与 `FormalLabelPriceConsumer`。
3. 用锁定 RQData price batch 组装 pilot 九标签并写入隔离根 `$SIRUI_OUTPUT_ROOT/pilot_win0930_1030/algobench`。
4. 生成 notebook smoke artifact；若 frozen theta 已存在且有非 NaN 因子则执行代表 notebook，否则明确记录 pending-calibration 延后执行。
5. 打印每个正式列非 NaN 覆盖率、engine/YAML 列库存对账、按年份单股票日耗时。

### Task 3：YAML notebook 生成执行器

**Files:**

- Create: `scripts/build_formal_notebooks.py`
- Create: `因子/algobench/tests/test_build_formal_notebooks.py`
- Generate: `因子/algobench/research/新factors/<层级>/<短别名>.ipynb`

1. 写两层合成 registry 测试，断言 rejected/blocked 被排除、layer 目录正确。
2. 断言每本 notebook 为 1 markdown + 4 code cells，且评价调用固定 `labels="formal9"`。
3. 实现 `--only-layer` 与 `--execute`；执行失败汇总后返回非零。
4. 对正式 YAML 运行生成器但不执行，核对生成数量等于非 rejected/blocked 列数。

### Task 4：服务器 RUNBOOK 与状态证据

**Files:**

- Create: `PLAN/RUNBOOK_服务器执行顺序.md`
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. 按 pilot、2026 重负载单日、训练期 theta、全量一期、历史/二期、标签、notebook 的顺序写命令。
2. 每步写预期产物、验收、resume 方法；标签价格余量明确覆盖到 2026-07-10。
3. 以 1.5TB 全表和 2026 月分区 23–42GB 给出情景预算，并要求用 pilot/重日实测放大比更新预算后再放行。
4. 状态只写“代码与离线验证完成、服务器实跑待完成”，附测试路径和实测数字。

### Task 5：回归验证

1. 运行新增焦点测试。
2. 运行 formal engine、attention universe、label pipeline、factor_lab、preregister 相关回归。
3. 运行 AlgoBench 全量离线测试、`compileall`、预注册 validator 和 `git diff --check`。
4. 确认 `snapshot.io/query_plan/scheduler`、`research/旧factors` 与历史 attention 产物无改动；不执行 commit/push。
