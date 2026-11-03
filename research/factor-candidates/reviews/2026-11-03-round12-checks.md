# 第 12 轮核对

## B：1c 收尾

RULESET 的 computed_forms_note 已按第 11 轮审核第 2.4 节加入用户确认的完整备注，增加 round: 11、verdict: pass 的记录；RULESET-03 不重算，r01 保留，不修订冻结预注册。1c 批结束。

交易规则摘要第 6 节仅增加一条风险警示停复牌说明，区分沪市 9.3.5 的实施流程及撤销条款，不将实施统一概括为停牌一天。7 份原件沿用第 11 轮本机副本，完整 SHA-256 均一致，未重新下载。沪市 2023 年 8 月版原文缺口保留，适用期 2024-01-02 至 2024-04-29，不再查找。

|原件|SHA-256|官方来源|
|---|---|---|
|sse-main-2024|258f8d39ef06ff4c0881a071cb7b36458116f40329fd2d9e42776553868926d7|[原件](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/10785259/files/50bc3d26529d44679cc3e8c94118db0e.docx)|
|sse-main-2025|0cae84ac62ac72c1f935f0ba3c4b23a3f763d444f5706dfb59c37765576e0155|[原件](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/10816590/files/4c610ded661a4f0aa5d29ccf614a0d82.docx)|
|sse-main-2026|988941c6c98214908aa9438e3ea359881022d192fc3b48aa49fff95523dce627|[原件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/mainipo/c/10816589/files/3bd33cd0e271469e9fc311c81f1b02d8.docx)|
|szse-main-2023|b858a84f8897bb25087062c0f464ee2bf7e47da4d3cfa54b4f0d13cec8274d1d|[原件](https://docs.static.szse.cn/www/lawrules/rule/repeal/rules/W020230804625303228188.pdf)|
|szse-main-2024|df0ea12983df0d577fd1f0154d3bf1a1aea2378b0631d6ef2d4c04b0a96bfeea|[原件](https://docs.static.szse.cn/www/lawrules/rule/repeal/rules/W020240430677262007864.pdf)|
|szse-main-2025|3914b18a7fc4b27979571c7ff3fee3a8aa859596c8d3cab76551d5b4113faac7|[原件](https://docs.static.szse.cn/www/lawrules/rule/repeal/rules/W020250425730780478873.pdf)|
|szse-main-2026|958a07598a1919fe7fed7695c9e778dd029d72a38cf48faeba54cfefdb7c581c|[原件](https://docs.static.szse.cn/www/lawrules/rule/stock/W020260424747613955674.pdf)|

完整路径、字节及原签收身份见[同名 JSON](2026-11-03-round12-checks.json)。本机任务目录预算 64 MiB、3000 文件，供本轮审核和测试，2026-11-04 复查；原件唯一保留源仍为第 11 轮已核对目录。

## C：开发前复用评核

|入口|决定与合同|已有证据与限制|
|---|---|---|
|check_factor_candidates_round11.signed_sample_minutes / check_boundaries|复用签收、240 根键检查、研究网关和共享 SQL；前缀检验新增独立纯函数|第 11 轮 5 样本业务 3.505 秒；旧方法比较快照区间，不能用于本轮精确前缀|
|prepare_szse344_model_inputs.SealedImport / unwrap|直接复用封存身份及逐对象记录；子类只改本任务热暂存和列过滤|旧 frame 写入模型线 HOT，不能直接调用；本任务不读写其热目录|
|QueryPlan.for_research / load_table_code_range / StreamMetrics|直接复用单日、单股、有界页和账户共享名额|单股超预算立即停；不改变网关预算、不持久保存逐笔|
|factor_candidates_round10_support.preflight / require_admission|C 直接复用身份、窗口、账户合计 CPU、存储及 guard 准入|C 预算小于现有 464 MiB 上界；模型线独占 scope 存在时等待|
|run_factor_candidates_round8.native_readback / durable_json|直接复用持久结果原生完整回读|只保存判定和失败边界明细|

C 样本固定为 20 个股票日，只发全天逐笔成交查询约 20 条。单股逐个消费，Arrow 4 线程，预留 4 核，驻留上界 2 GiB，结果及控制总预算 64 MiB；不缓存逐笔。服务器临时检出只用本会话一份，待最后运行及持久回读结束后删除。
