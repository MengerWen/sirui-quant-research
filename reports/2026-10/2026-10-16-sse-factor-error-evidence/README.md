# 误差审计证据

本目录只含派生数值、聚合计数、身份、日志与资源收据，不含原始三表或可逆逐笔事件。完整结论和停止范围见[核对报告](../2026-10-16-sse-factor-contract-audit-v2.md)。

- `source-files.json`绑定wenjie原路径、原字节SHA-256、保存字节SHA-256和体积。`cached-input-certified.json.gz`是原JSON的无损gzip；解压字节必须等于source SHA，其他复制收据保留原字节。
- `reuse-probe-cache.*`为三股原始/合并逐位认证；`cached-input-certified.*`为2889股输入和事件身份认证；`Z-factor-certified.*`明确记录17股完成、002407未完成；`Z-existing-summary.*`仅汇总已有结果。
- `Z-stock-day-counts.csv`给出全部已认证有输入股票日的N、Z、买卖与类型计数；`Z-covered-factor-errors.csv`只覆盖2888股日，不能称为完整市场误差。8列全缺失的分位数留空。
- `factor-decisions-v2-draft.csv`是356列未决草表。4个dm03/dm04方向列沿用停用，其余没有最终准入结论。R/P及合并量级留空；静态来源不代替实测。
- `static-dependencies-validation.json`核对356列、正式列集合及27个源码文件。源码原SHA对应Windows读取字节，Git对象身份用于跨平台验证；静态CSV保留其原始BOM与换行。
- `model-verification.json`保存主会话与两个研究子代理实际turn_context的模型/强度。它只覆盖明确控制的调用，不证明应用内部不可见辅助请求受全局白名单强制约束。
- `closeout-state.json`记录没有继续R/P或跨日、无本任务活动scope、自有空临时根移除及存储读数。既有缓存和他人材料保留。

`SHA256SUMS`覆盖本目录除清单本身之外的每个文件。原始pytest日志与独立Windows入口收据共同保存；三份入口共用测试，不能把通过数量相加充当不同测试数。
