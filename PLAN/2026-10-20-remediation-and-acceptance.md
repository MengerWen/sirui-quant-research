# 剩余整改与统一验收 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 修正已确认的身份、审计覆盖、生命周期与测试合同问题，完成本地统一验收和版本分发记录。

**Architecture:** 沿用 snapshot 原生回放、algobench 正式执行阶段、公共 IO 与科学身份合同。修复现有能力及其调用方，不降低输入校验、不改历史产物身份；服务器只读排查。

**Tech Stack:** Python 3.12、pytest、pandas、NumPy、PyArrow、Numba、Git。

## 起点与保护范围

- 研究仓库起点：`74e7c3f73e350363bb53b419a28c0f2261d9084c`，本地与 GitHub main 一致。
- 在主目录 main 修改。27 个已跟踪修改、6963 个未跟踪材料已登记在本机 `C:/Users/19927/Documents/Codex/2026-10-20/sirui-remediation/initial.json`，保护原有 open5m/ML 成果。相关会话没有活动中的整改任务。
- 每个完整目的检查、独立提交并推送，核对真实远端。统一验收使用干净的已提交版本；必要的 detached 检出只用于隔离既有工作区修改。
- 不同步服务器，不发 SQL，不启动真实数据计算、训练或重算；不修改存储布局、挂载、环境部署或服务。
- 本机证据包含日志、JUnit、失败归因、文件哈希和版本记录，预计小于 100 MiB；不新建公司数据副本。只保留必要测试证据，临时检出验收后清理。

## 函数级复用决定

| 职责 | 现有实现、调用链与检查 | 决定 |
| --- | --- | --- |
| 快照科学源码身份 | `snapshot.snapshot_code_identity`，快照生成及 `read_snapshot_for_resume`；已有回放身份参数化测试 | 保留文件集合、相对名称和 SHA-256 顺序，来源改为实际执行模块所在包；环境变量仅承担既有数据/配置职责 |
| 时间/事件合同清单 | `audit_sse_distance_contracts.inventory` 和 `Inventory` AST visitor | 复用 visitor，递归覆盖迁移后的正式子包，显式保留既有顶层前缀范围 |
| 单股生命周期 | `_StockDayExecution.run` 的 `finally`，既有真实引擎及合成输入辅助函数 | 通过公开单股入口核对正常、静态跳过、空结果、异常和连续调用；禁用循环 GC 并保留返回结果验证 |
| 回放及正式合同失败 | 原始 JUnit 中的 233 个失败；原生状态机、分类、校验与各测试输入 | 按实际调用链区分实现错误、合成输入错误、依赖缺口及平台限制；不通过全局 monkeypatch、跳过或切换宽松模式掩盖问题 |
| 服务器启动 | 已观察到默认 venv 启动的 FUSE 等待，基础 `-I -S` 可启动 | 有界只读检查实际启动阶段、安装钩子、进程状态及已有热副本入口；不改服务器文件和部署 |
| 外层版本记录 | 外层 Git 子仓库指针，研究 main 的精确已发布 SHA | 研究验收完成后只更新研究指针及必要记录，保留 dashboard 和其他任务修改 |
| 定标单文件读取 | `read_stage_a_fragment`、`_open_parquet_file`、Stage A/B 回读测试 | 复用已有最多 16 个文件句柄的入口，按物理文件读取；不推断父目录分区列、不增加表缓存，保留原 schema、行数和物理哈希检查 |
| 可空序号向量评分 | `_hybrid_kernel_values.integer_positions`、标量 `_hybrid_kernel` 及距离合同测试 | 保留整数端点相减和原核公式；有效性掩码显式转为布尔数组，缺失值为无效，不改变扫描次数或增加数据副本层 |
| Q2 历史依赖准入 | `required_historical_baseline_kinds` 按活跃且受支持的 scorer 推导；评分注册与研究配置测试 | 复用实际依赖推导，历史依赖只能为空或 activity，仍拒绝 lifetime、cancel_intensity 等范围外输入；不修改冻结研究定义或触发历史计算 |
| 训练阶段历史观测 | `_StockDayExecution._assemble_result`、已有 `build_hist_observation_primitives`、当前评分清单与引擎回归 | 仅在有实际历史消费者时构建观测；空需求不进入要求非空的构建入口，继续保留所有使用中的历史数据校验 |
| 原版本前态与异常账本 | `ReplayOptions` 的 original 合同、`build_event_prestate`、带调用方前态的生命周期入口及原生拒绝测试 | 原版本兼容测试显式绑定其版本；异常账本按既有外部前态入口测试诊断。默认原生入口仍须拒绝未知引用和未分类输入，不改变生产选择或回放校验 |

## 实施与验收

- 开发数据集回收复用 `formal_worker_memory.reclaim_worker_memory`：既有入口已处理平台、GC、Arrow 空闲页和 glibc 分配器，取消 `DevelopmentDataset.release_cached_arrays` 内重复的无平台保护调用；保留缓存关闭顺序和回收计数，Windows 不加载不存在的进程 libc。

1. 为身份错误与审计遗漏建立失败检查，修正并分别执行相关回归、提交、推送。
2. 补齐单股执行生命周期检查，必要时修复实际生命周期问题，独立交付。
3. 逐类复现测试失败，阅读原函数、调用方、合同及现有测试；每个共同原因构成一个完整提交。对受保护文件有依赖的修复保留原修改，不夹带提交。
4. 完成只读服务器启动诊断，核对探针退出，不把默认环境检查扩大为所有生产启动器结论。
5. 在干净已提交版本运行 algobench、scripts、snapshot 完整测试；逐节点核对基线，记录失败、跳过和未授权的公司环境验收范围。
6. 保存交付报告和必要证据，检查无独有成果后清理本任务验证检出；更新外层研究指针，分别提交、推送并验证远端。
