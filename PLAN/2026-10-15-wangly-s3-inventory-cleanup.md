# wangly S3 分批盘点与清理

范围为 wangly 账户的 hdd-store 对象命名空间。逐任务前缀盘点，记录用途、空间、运行依赖、恢复关系和处置结论；只删除已确认无保留用途的终止运行产物与完整内容相同的冗余副本。交易日 08:50–09:35 不执行批量扫描、完整哈希或删除。

函数级复用决定：

| 已有入口 | 实现、验证及限制 | 决定 |
| --- | --- | --- |
| cleanup_calibration_storage.no_references | 检查同 UID 的 cmdline、cwd、exe、fd、maps，区分已知 nondumpable 登录与用户管理进程；已有 Linux 打开文件阻止删除测试 | 删除前直接复用 |
| prescreen_runtime.write_json | 临时文件与 os.replace 原子保存 JSON；只依赖标准库 | 保存进度、计划与回执时直接复用 |
| cleanup_wangly_model328_storage.Objects | 对象身份、完整 SHA-256、IfMatch 删除及删除后 HEAD；已有越界、来源不同、保护基线测试；范围固定为四个 10 月 14 日运行，且依赖 boto3 | 保持原策略；新工具沿用相同核验顺序，使用标准库对象传输以适配当前未安装 boto3 的基础解释器 |
| cleanup_wangly_model328_storage.dedup_apply | 删除前保存恢复映射，再核对保留来源、条件删除、复查来源 | 新工具保留这一不变量；支持经评核的显式目标清单 |
| prescreen_runtime.ObjectPublication | 既有 mc 完整回读与上传；不提供有界分页枚举、条件删除 | 继续用于研究发布；不扩展其研究调用链 |

2026-10-14 实测的对象去重计划、删除及保留来源回读分别约 231、58 秒；平均有效核数低于 0.04 和 0.28，主要等待对象 IO。此次扫描使用小量并发、每页最多 1000 项、有限超时、可续查收据，不用 16 路并发增加共享 HDD 负担；没有 CPU 重计算或 Doris 查询。

2026-10-15 对 old-factor-binding-regression 前缀的有界测量中，1000 项请求在 20 秒内没有返回，100 项请求在 2.684 秒返回首批。入口支持调整分页大小，保持同一续查令牌与键序边界；该首批对照不代表全目录吞吐最优。

执行顺序：

1. 核对 quota -s、账户、规范 main 检出、工作区、现有进程及正式索引；记录当前桶摘要。
2. 新建标准库传输与分批清理入口，覆盖命名空间、分页断点、来源哈希、保护前缀、条件删除及失败保留测试；单独提交、推送并按精确版本更新服务器。
3. 09:35 后通过 guard 启动扫描。先浅层发现命名空间，再按明确任务前缀保存完整对象清单、分页覆盖、逻辑字节、最大对象、文件类型及运行分组；超时前缀保留断点，按更细子前缀继续。
4. 根据配置、结果、正式索引、源码引用、已有报告与恢复映射确定保留集合。正式参数和来源、暂停生产成果、准备输入、恢复包、环境、当前基线与必要诊断继续保留。
5. 为每批候选固定目标键、UID、mode、etag、大小、mtime、完整 SHA、判定依据及保留来源；先保存清单与恢复记录。重复内容须完整回读比对；用途不明或仍有引用则保留。
6. 删除前重查进程引用及对象身份，只按显式目标逐项条件删除；写持久回执、确认对象不存在、核对来源不变。每批完成后保存报告并提交、推送。
7. 复核扫描覆盖、保护对象、剩余原因、桶摘要和小对象写入—回读—删除。对象逻辑字节、MinIO 记账和系统盘配额分别报告；不把删除计划或账面变化当作写入恢复。

固定保护范围：

- outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/
- outputs/sirui/published/szse-model328-factor-bank/model328-preparation-20261012T0328Z/
- outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/
- outputs/sirui/published/structural-calibration-grouped-v1/full-601d-remaining-20261011T0927Z/calibration/
- outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration/
- outputs/sirui/published/grouped-kernel-parameter-table/
- outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/
- outputs/sirui/formal-results/、outputs/sirui/cleanup-archives/、outputs/sirui/code-archives/、outputs/sirui/environment/
- .venvs/；以及现场发现的正式入口、暂停输入、恢复依赖与保留基线。

不修改配额、scanner、服务或底层 MinIO 文件；不切换账户或桶规避限制；不续算、训练或改变科学合同。不处理本地其他任务的修改。

## 大目录逐层盘点

现场平面分页在部分任务返回 200 项后超时；相同任务的浅层目录发现可完成。`tree_inventory` 复用 `Objects.page(delimiter="/")`、原有签名、原子清单与统计归约，逐层列出任务内部文件和子目录，保存待查目录队列和各目录续查令牌。每个文件只能属于一个直接父目录，越界或重复子目录停止本段盘点。此模式仍按已登记任务分批执行，不递归扫描桶根；保留平面清单，两个模式的对象键去重后才可合并统计。测试覆盖目录队列恢复、跨页计数和越界、重复子目录拒绝。两线程限制存储请求；不启动业务计算。

网络请求超时或连接失败时，`tree_inventory` 将该节点的令牌、最后对象键、错误和累计失败次数单独持久保存，继续其他待查目录；每次调用对同一失败节点只尝试一次。下次调用从原令牌重查，所有失败节点和待查队列都完成后才标为完整。复用既有分页和原子写入，无第二套扫描器；旧目录队列断点可直接续查。权限拒绝、服务端错误、协议越界、重复和排序校验仍停止当前任务段。测试先复现“一个超时节点阻断其他目录”，再验证隔离、跨页恢复、重复超时有界、响应体超时归类和权限拒绝停止。现场故障节点曾挡住 620 个待查目录；并发仍为两连接，不增加服务请求并发。

大任务可按已登记断点分为互不重叠的待查子树，复用同一 `batch` 和 `tree_inventory` 入口。切分前核对当前无未完成分页令牌、失败节点或待恢复令牌；各已访问目录的最后一页完整，且 `discovered - visited == pending`。保存原断点与已消费分页 SHA-256，并验证待查前缀无祖孙重叠。带未完成令牌的任务保持原范围，复制完整断点后直接续查。合并时使用闭合父节点记录和全部子树清单，按对象键核对覆盖与身份；所有子树完成前，不将父任务记为完整。并发仍限两条存储请求。

## 原生客户端复查

对直接 API 列举失败的具体任务段，可使用服务器已有 `mc ls --json --recursive` 复查。该操作只针对登记的小前缀，不递归列举桶根。现场 `mc` 已完整返回先前失败日期的 313 项；直接 API 与原生客户端的另两次读取也可成功，因此不将请求格式认定为超时根因。

函数级复用：沿用 `ObjectPublication.target` 的挂载到对象键映射、其标准客户端与 stderr 丢弃约定；沿用 `task_prefix`、`Objects.head`、`write_json` 和 `summarize_inventory`。现有发布器提供单对象传输与 SHA 回读，没有原生列表 JSON 的目录标记、相对键、时间和 ETag 归约，故新增这一只读适配。列表必须成功退出、所有行成功、对象键唯一且在任务内，才保存完整清单。空 ETag 的目录须以 HEAD 复核；超时或错误不能当作空目录。每段受时间、元数据体积和对象数预算限制，失败段整体重查，完成段复用已保存结果；删除仍统一通过原有完整哈希和条件删除执行器。
