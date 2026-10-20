# Windows 递归删除的命令策略拒绝调查

核验日期：2026-10-20。对象：`D:\.sr-smoke`，并对照同项目另一个会话中的 `D:\.a9`、`D:\.r2`、`D:\.sr20` 拒绝记录。

**可以确认的根因层级是命令执行前的策略拦截。不能将它归因于 Windows 文件权限，也没有证据将它称为官方 Auto-review 审批模型的拒绝。具体命中的内部判定没有随错误公开，本轮没有编造规则名称或绕过拒绝。**

## 实际发生的事情

2026-10-20 13:08:13（北京时间），工具返回 `CreateProcess` / `Rejected`，末尾为 `rejected: blocked by policy`。没有 PowerShell 进程退出码，也没有 `Remove-Item` 的运行时异常。拒绝发生在创建命令进程之前。

原命令在同一个 PowerShell 调用中安排了路径解析、绝对路径相等检查、reparse point 检查、文件清单、准备回执、递归删除和缺失检查。整个调用被拒绝，因此这些命令内的检查和准备回执都没有执行。独立只读复查显示：目录仍存在，无 reparse point，494 个文件共 2,482,098 字节；`windows-cleanup-prepared.json` 不存在。材料是本任务的合成 pytest 夹具。

这也解释了一个容易误会的地方：写在删除前面的检查，可以保护实际执行；但执行前的检查层不能把尚未执行的代码当成已经取得的路径、属主和内容证据。该事实说明准备材料应单独产生，并不能证明本次拦截器究竟采用了哪条内部规则。

## 配置、规则与自动审批

| 检查 | 原始证据或实测结果 | 能说明什么 |
| --- | --- | --- |
| 拒绝前的实际会话设置 | `approval_policy=never`，`approvals_reviewer=user`，permission profile 为 disabled，活动 profile 为 `:danger-full-access` | 当时已经使用 Full Access；再次建议打开 Full Access 不能解释或解决这次问题 |
| 模型与强度 | `gpt-6.1-sol / xhigh` | 与项目要求一致；未为调查另启审批或审阅模型 |
| 可读配置层 | 用户 `config.toml`；当时命令所在目录及父目录未发现其他本地配置或规则文件 | 没有找到项目自行配置的删除禁令；不据此排除工具服务端不可见的策略 |
| 用户规则 | `default.rules` 中 16 条均为 allow，无 prompt / forbidden | 用户规则文件没有显式禁止此命令 |
| 原命令规则检查 | 使用完整原命令及相同 shell 参数执行 `codex execpolicy check`，退出 0，`matchedRules=[]` | 已排除该可读规则文件中的显式匹配；这是只读规则评估，没有执行删除 |
| 自动审批记录 | 原始 rollout 未发现审批或 Guardian review 事件 | 没有证据声称另一个审批模型给出了此次拒绝 |
| 另一个会话的对照 | 10:32 的 `.a9/.r2`、11:29 的 `.sr20` 均在相同 never/user 设置下返回同类执行前拒绝 | 属于共同的命令策略现象，不能用单个目录损坏解释 |

官方说明将 Full Access 定义为无沙箱限制与不弹审批，并说明标准 Auto-review 只处理可交互的审批请求；`never` 下没有这类审批可交给它审阅。因此，“工具返回 policy 拒绝”和“Auto-review 模型拒绝”需要区分。[沙箱设置](https://learn.chatgpt.com/docs/sandboxing#configure-defaults)、[Auto-review](https://learn.chatgpt.com/docs/sandboxing/auto-review)

命令规则还与文件系统沙箱分别起作用；显式 forbidden 可以直接拒绝命令。本次已读取的用户规则没有这种条目。规则检查器只核对给定规则，不能代替真实工具的完整执行判定。[命令规则](https://learn.chatgpt.com/docs/agent-configuration/rules)

## 哪些解释成立，哪些尚未证明

- **成立：** 真实拒绝来自执行工具的策略判定，发生在 shell 与文件系统操作之前。当前公开回执给出的原因只有 `blocked by policy`。
- **不成立：** 用这条错误证明 NTFS 权限不足、目录被进程占用、PowerShell 引号执行失败，或 pytest 无法清理。这些环节均未执行。
- **证据不足：** “因为位于 workspace 外”“因为名字以点开头”“因为使用变量”“所有递归删除均被禁止”。三个样本共享多项特征，现有日志不足以把原因唯一归到其中一项。
- **合理但未经证实的推测：** 递归强制删除、动态目标和复合 PowerShell 脚本触发了未展示的风险判定或保守回退。没有内部规则编号、判定来源或完整解释，不能把推测写成已经定位的代码缺陷。

原回执中的多重转义和截断是命令展示形式，不能反推 shell 已执行并发生语法错误。本机 CLI 二进制也含有同类通用拒绝文案；字符串存在只支持层级定位，不能用它认定实际执行工具与该 CLI 采用了完全相同的版本或策略。

## 处置与剩余证据边界

本轮只做只读调查和规则评估，没有重试删除、改换语言删除、修改审批策略或添加全局删除白名单。后续清理应先独立生成任务归属、绝对路径、链接、内容与运行引用清单，再通过正式工具提交同一受控操作；这有助于审查，但不承诺会解除当前拒绝。

若要进一步认定具体规则或产品误拦，需要执行工具提供此次拒绝的规则/风险判定来源与解释。当前可见设置、原始工具回执和桌面日志没有提供它。本轮已准备可复核材料，未擅自向外部支持发送会话或日志。

证据见 [配置与目录复查](2026-10-20-full-recompute-admission-evidence/windows-policy-findings.json)、[完整原命令的只读规则检查](2026-10-20-full-recompute-admission-evidence/windows-exact-rule-check.json)、[原始调用](2026-10-20-full-recompute-admission-evidence/windows-policy-source-call.json)、[原始拒绝](2026-10-20-full-recompute-admission-evidence/windows-policy-source-result.json)、[同项目两次拒绝](2026-10-20-full-recompute-admission-evidence/refactor-policy-denials.json)。原始 rollout 的行号及截至拒绝行的前缀 SHA 已保存，避免后续追加消息改变整文件哈希后失去定位。
