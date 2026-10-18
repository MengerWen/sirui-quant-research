# 深市因子库原生对象封存验收计划

> **执行者：** 使用已安装的 `executing-plans`，按任务顺序实施；公司服务器操作遵守根目录 `AGENT.md`。本地在主工作目录 `main` 修改、检查、提交和推送。

**Goal：** 将已经完成全期验收的 601 日因子库封存并发布正式入口，保持全部文件、目录、身份和全量内容校验。

**Architecture：** 复用已有逐层对象清单与恢复状态，在 wangly 的单个任务前缀内发现完整对象树。以四路有界读取核对普通文件、目录标记和完整 SHA-256，生成既有 v1 传输清单；独立回读及树一致性检查通过后提交 `_SUCCESS`，最后发布正式链接。

**Tech Stack：** Python 标准库、现有 `VersioningObjects`、`ObjectPublication` 和 `result_transfer_contract`。

## 现有结果与边界

601/601 日已通过最终验收，四来源均覆盖 1,719,612 个股票日，合并列数为 328，无 L2 事实股票日为 4,999。最终验收文件 SHA-256 为 `fc0f323dca7c222f0ec6dbe44e472447b2e4139aee76c67318d42a71c64bbd83`，因子业务执行版本仍为 `89228db0b10e90900808ce6388a7c35acbcb7d3a`。本阶段不重新计算因子、不取行情、不训练模型。

操作根目录固定为 `/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/factor-bank`，正式入口固定为 `/home/wangly/hdd-store/outputs/sirui/formal-results/szse-model328-factor-bank-grouped-v1`。所有控制状态放在同一运行的 `continuation-20261016/` 和经核对的任务热目录，不能写入其他任务。

## 函数级复用评核

| 现有函数 | 合同、测试和现场证据 | 采用方式 |
| --- | --- | --- |
| `result_transfer_contract._scan_tree`、`_parallel_hashes` | 保留目录集合、普通文件、完整哈希和前后元数据一致性；挂载遍历曾因隐式目录权限失败，补齐标记后仍在历史 `source_states` 读取中停止推进，两个独立封存 guard 以 124 退出 | 保留原文件系统入口；本次读取对象命名空间，不调用挂载递归扫描 |
| `cleanup_wangly_s3.tree_inventory` | 已有逐层分页、目录队列、页持久化、超时目录隔离和续查 token；测试覆盖断点、重复/越界目录及超时恢复 | 直接复用，按根目录一级子树分成互不重叠的任务，最多四路读取；拒绝不完整清单 |
| `VersioningObjects.page`、`head`、`hash` | 单账户签名请求；完整 GET 前后核对对象身份；大页列举现场会超时，同一目录 3 项页实测约 4 秒，单日目录 16 项页约 1.2 秒 | 使用有界页、显式请求超时及既有恢复状态；只访问 wangly 的上述任务前缀，不调用账户或管理员接口 |
| `result_transfer_contract._manifest_inventory`、`_canonical_json` | 既有 v1 schema、规范相对路径、唯一且有序的文件/目录、字节数与 SHA-256 合同 | 直接复用清单编码和验证，测试新入口产物可由原本地 verifier 读取 |
| `ObjectPublication`、`publish_file` | 普通文件属主元数据、完整对象回读及哈希；当前生产一直使用这些入口 | 用于清单、完成标记和控制证据发布；完成标记最后提交，失败不得切换正式入口 |
| 原 `seal` 的正式链接操作 | 只允许符号链接，原子替换后解析到实际根目录并回读结果文件 | 原函数与挂载扫描耦合，不能整体调用；沿用相同的标准库链接、替换及回读检查 |

原清单 schema 包括空目录。对象模式必须保留显式空目录标记，拒绝符号链接、特殊文件、外账户元数据、路径冲突和树变更。目录元数据修复已保存独立凭证，因子及最终验收内容哈希保持一致。

## 实施与验收

1. 新增原生对象封存入口及相关回归，复用上述函数。先验证分页恢复、不完整清单拒绝、跨前缀/重复键/符号链接拒绝、完整哈希不符和树变更失败，再验证正常封存及原格式兼容。
2. 清单、哈希与独立回读分别保留阶段状态。恢复只能复用已绑定完整内容哈希及原对象身份的记录；不得用 ETag 或等长代替完整哈希证明。正式结果标记和链接要能在已封存状态下幂等核验，不覆盖已发布历史。
3. 通过必要本地检查后只提交本项文件，推送并确认 GitHub 已包含目标 SHA。服务器采用已发布精确版本；若原 main 仍有运行引用，使用独立短期 detached 检出隔离封存入口，记录所属任务，结束后清理。
4. 服务器在资源 guard 中验收。元数据与完整 GET 为 IO 阶段，最多四路对象读取，guard 上限 16 核、100 GiB；每个真实页或完整文件完成后更新进度。保存实际 CPU、内存、吞吐与端到端耗时，继续在本会话每 30 分钟查看，不设置监控自动化。
5. 验证四来源和全期结果身份、完整清单、对象哈希、`_SUCCESS` 及正式链接；保留原失败 guard 和后续成功凭证。仅在完整成果与保留证据持久回读成功且没有运行引用后清理自有热暂存和临时检出。

## 存储与技能核对

复用现有结果与共享依赖，不复制全期因子或行情。两轮目录页、清单和哈希恢复状态合计预留 512 MiB 热暂存，S3 最终清单预留 64 MiB，控制证据预留 32 MiB；正式清单是唯一最终全量索引。到期页、哈希暂存及本任务测试文件在完成后释放。分别记录个人系统盘、S3 逻辑字节和 tmpfs 实际分配，不把热暂存释放计为系统盘或 S3 释放。

本地验收：`python -m pytest scripts/tests/test_seal_model328_objects.py scripts/tests/test_cleanup_wangly_s3.py 因子/algobench/tests/test_result_transfer_contract.py -q`，67 项通过、2 项平台相关检查跳过；覆盖两次独立内容回读、原 v1 verifier 兼容、空目录、身份与树变更拒绝、失败断点恢复及已封存结果幂等检查。服务器在精确发布版本上补充 Linux 检查。

已按实际全局、项目及插件目录核对并逐一读取已知设计技能，另读取当前新增的 `improve-codebase-architecture`、三个 `artifact-template-*` 设计模板、`sites-remix`、`excel-live-control`、`microfrontends`、视频编辑与取帧技能。Google Slides 实际插件版本为 0.1.22。模块方案采用 `architecture-designer`、`codebase-design`、`brainstorming` 与 `writing-plans` 中适用的复用、范围、失败处理及验证要求；领域词义沿用 `CONTEXT.md`。本次不创建视觉界面或设计模板，相关视觉、素材与三方向初稿流程不适用。用户已授权接续至全部完成，继续在当前会话实施。`docs/agents/domain.md` 当前不存在，领域布局遵循项目给定的单一 `CONTEXT.md` 与根 `decisions/` 规则。
