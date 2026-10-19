# 回放依赖与正式执行阶段重构

目标：将原生回放收进 snapshot 的单向依赖层，并将正式编排及单股计算的四个长入口拆成明确阶段。

## 范围和约束

- 起点：`7a2c3bb90049d6c1e375318ff26045640aa294bb`。在主目录 main 修改，逐项检查、提交、推送。
- 开工时核对工作区、远端和相关会话。现有 23 个有内容差异的文件属于 open5m/ML 链路，不修改、不暂存；按原始字节持续核对。已结束的回放正确性任务成果完整保留。
- 沿用本地 → GitHub → 服务器的代码分发、S3FS 持久化和已有有界任务缓存。本轮不访问公司服务器、不发 SQL、不启动业务计算或重算。
- 数值算法、时序、订单身份、异常、未知状态、产物协议及续跑检查不变；新版本源码身份如实改变，不签收旧身份产物。

## 函数级复用决定

| 原入口 | 复用方式 | 约束和依据 |
| --- | --- | --- |
| `szse_replay.ReplayPlan`、`ChannelClosureEvidence`、`SZSEReplayBook`、`replay_source_identity` | 原实现迁入 `snapshot.replay.szse` | 保留初始块、原生消息后态、闭合证据、实际成交价和守恒检查；已有三日核验见原生回放迁移和生产多日复核报告 |
| `visible_order_flow` | 迁入 `snapshot.replay.visible` | 不合并有不同语义的参考和加速路径；原分类、异常和截止约束保持 |
| `replay_options` | 迁入 `snapshot.replay.options` | 原生沪市识别直接复用 snapshot 的同一语义函数，去除对研究包的反向依赖 |
| `replay_context`、`original_accelerator_frame` | 保留在 algobench | 它们操作研究消费者和数值加速实现，不属于原生状态机的职责 |
| `snapshot._native_snapshot_book` | 直接调用同包回放 | 不再动态插入 algobench 路径；源码指纹覆盖真实实现及其依赖 |
| `formal.panel.run_panel`、`run_windows` | 复用原检查、scheduler、恢复和发布函数，分为私有执行阶段 | 不新增调度器、不改变资源预算、消费者顺序和冻结研究合同；兼容旧函数入口 |
| `formal_engine.build_shared_artifacts`、`FormalFactorEngine.run_stock_day` | 复用惰性 ArtifactGraph、scorer workspace、分块 pairing 和现有归约，拆分生命周期阶段 | 不增加扫描、复制或全期结果；内核、异常传播、工作进程及旧调用入口保持 |

已有真实性和性能证据来自 `reports/2026-10/2026-10-19-native-replay-entry-migration.md`、
`reports/2026-10/2026-10-18-szse-replay-production-multiday.md`。本轮仅验证结构重构的等价性，
不将本机测试耗时表述为服务器 16 核吞吐，也不复用历史核验宣称新版已通过公司数据验收。

## 实施与验收

1. 在独立 detached 检出冻结起点测试和有界合成输入，避免其他任务的工作区影响验收。
2. 单向整理回放，实现旧模块、对象类型、pickle 和按文件启动的兼容；测试 snapshot 独立导入以及异常、前后态和恢复身份。
3. 拆分共享产物构建、单股单日执行、单窗口面板和多窗口编排；阶段内部保持运算和副作用顺序，覆盖惰性构建、缓存、流式路径、关闭与异常清理。
4. 每个完整目的通过相应检查后单独提交和推送，核对真实远端 main。结束后对统一交付版本运行 algobench、scripts、snapshot 完整矩阵，与同代码起点的既有矩阵或独立基线逐节点比较。
5. 记录实际通过、失败、跳过及环境限制；保存差异和复跑证据，不把失败数相同当成失败集合相同。清理本任务验证检出，保留必要证据。
