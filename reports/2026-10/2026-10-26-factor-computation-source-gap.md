# 2026-10-26 正式因子已登记源缺口实施记录

## 函数级复用评核

D4 仅适用于 2026-06-30/302132 的既有登记。`registered_source_candidate` 先按日期和代码定位；`build_event_stream`、`canonicalize_event_block`、`ReplayPlan.from_events` 和 `validate_replay_plan` 复现原生输入合同；`classify_source_failure` 核对原始输入身份与实际错误。以上能力已用于结构定参，正式生产复用相同判定，不把任意异常或单纯缺文件当作源缺口。额外回放只针对登记中的一个股票日；其他股票继续现有计算路径。共享频道若影响其他股票，其他股票的异常仍会停止任务。

`FormalFactorEngine._static_skipped_stock_day_result` 可保留所有正式列并输出 NaN，配以明确的跳过原因。撤单与深度来源复用现有列清单、诊断结构及逐日汇总；缺口行的统计量记为未知，不以零冒充无事件。四来源签收和最终合并须核对同一缺口凭证、全 NaN 与 `registered_source_gap` 原因，其他行继续原有守恒与数值校验。

缺口凭证随既有日清单与四来源验收保存，不新增原始逐笔文件或逐订单载荷，纳入 Z4 原有预算。实现与合成测试不替代 601 日真实生产；真实验收尚未完成。

## 实现与验证

`formal_production_source_gaps.py` 在内存中重现登记的原错误。旧因子消费器保留 272 列 NaN 和跳过原因；买、卖撤单及深度各保留 24 列 NaN。缺口诊断的分母与计数保持未知，不能写成零。最终合并按 scope v3 的登记顺序输出 344 列，四来源凭证必须一致，并与运行包的缺口覆盖一致。日清单、独立验收与订单审计身份均绑定同一凭证。

Windows 定向验证 125 项通过、1 项因缺少 numba 跳过，见 `2026-10-26-factor-computation-evidence/source-gap-unit-r03.log` 及其执行侧车：覆盖合成原料错误复现、旧因子消费器、四来源持久签收及回读、原料身份变化拒绝、NaN 被零替换拒绝、凭证不一致或全部漏记拒绝、正常股票数值及诊断保持。

代码 `3f370ef08f58bbe182028bc14ac55c2c76d948d5` 已在本机 main 提交、推送并核对 GitHub。wenjie 通过清洁状态、无运行引用和配额检查后同步该版本，Linux 完整验证 179 项全部通过，包含撤单、深度实际编译路径及日面板恢复检查。pytest 10.76 秒，guard 业务墙钟 11.424 秒、CPU 11.368 秒、平均 0.986 核、内存峰值 317,358,080 字节、swap 0，guard 和 sentinel 退出码均为 0。测试任务以串行小样本为主，不作为正式 16 核吞吐证据。原始预检、同步、命令与 guard 见 `source-gap-linux-preflight.json`、`source-gap-linux-launch.json`、`source-gap-linux-result.json`。没有 SQL 或真实因子生产；wangly 正在运行 Z2 r03，保留 `8fef5cad` 检出。
