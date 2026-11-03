# 第10轮核对：未股改特别安排、风险警示来源与清理

## B：600182的规则依据

已核实。上交所《关于对未股改股票实施差异化交易监管的通知》（上证发〔2014〕3号，2014-01-07发布并施行）第1项规定未股改股票简称冠S、涨跌幅±5%；第4项废止的是2006年旧通知。它是交易规则正文以外的独立业务通知，官网当前显示现行有效。[官方原文](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/reform/c/c_20250520_10779478.shtml)。

2026交易规则的发布通知上证发〔2026〕41号第1项废止2023交易规则，没有列出废止上述2014通知；结合其当前效力状态，本研究在2023版、2026版期间均保留该特别安排。[2026官方发布通知](https://www.sse.com.cn/lawandrules/sselawsrules2025/trade/universal/c/c_20260424_10816492.shtml)。

公司身份由上交所披露的佳通轮胎《关于本公司股改进展的风险提示公告》（临2025-038，2025-11-29）核对：代码600182、简称S佳通，尚无确定股改方案。该公司公告用于身份核对，比例规则来自上交所业务通知。[公告原件](https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2025-11-29/600182_20251129_9FL7.pdf)。

在1a原股票池按正式期全部683日核对：仅600182满足每个交易日均为主板、实际限制价类别5%、is_st=0；没有短存续区间全为5%的其他候选。沪深其余股票不满足全期条件。600182的03普通和06的5%保留。

docs/trading-rules.md只修改第3节表格的一行和第9节版本说明；没有改其他章节。

|代码|市场|正式期日期|股票日|全期5%且is_st=0|
|---|---|---|---:|---:|
|600182|沪|2024-01-02至2026-10-30|683|683|

原文仅存本机任务目录，不入Git：

|文件|字节|SHA-256|
|---|---:|---|
|sse-2014-3.html|30575|6cdd31c2a7072101967611727c8ec98230777359c38c7a17ac6ef1d3a38f2088|
|sse-2026-41.html|33580|197acbfbc0781bb37e8a95c5c20e91bb6b79b2c3fa11adb197f6f02f53b39471|
|600182-2025-11-29.pdf|89702|d0f48879cf4b300fb04bb1884f134e550c90ff915175447afe8d9732902c1754|

本机保留源为`D:/MG/_TaskRuntime/sirui/factor-candidates-round10-20261103-01a19d0e/`，用于审核原文；2026-11-04复查。源文件与原始核对回执的完整身份见[同名JSON](2026-11-03-round10-checks.json)。

B/C共同数据核对在wangly执行，SHA1118acae24f2c994e1a6110ad79916c594d42718；成功预检后启动，业务13.629秒，零新增Doris查询、零米筐下载。输出根`/home/wangly/hdd-store/outputs/sirui/factor-candidates/round10/fc-round10-checks-20261103-r01/`，当次206,887逻辑字节；guard、准入和北京时间起止在JSON中。

## C：日期滞后核实

没有核实为一天滞后，按停止条件不重算。24例的T至T+5 is_st均为0，比例为5%、随后5日均10%；反向514例中，下一日变0为0、仍1为488、不可用26。开始/撤销修正均0。完整144行前向轨迹、514行反向清单和字段分类见[RULESET-03状态报告](2026-11-03-batch1c-ruleset03-acceptance.md)及其JSON；不把这些候选当作已确认撤销日。

## E：第9轮遗留检出

已于2026-11-03 08:12:42北京时间确认移除`/tmp/wangly-fc-round9-01a19d0e`，使用所属仓库的普通`git worktree remove`，未加force。HEAD为69248baf06cf9a3d1a085624cb829d886f1b760b，工作区干净，无GitHub main之外的独有提交。3份ignored guard正文先与持久控制目录逐字节SHA核对；另一个ignored文件是无运行引用的零字节任务锁。

移除11,877个文件，逻辑778,279,457字节，目标文件原分配806,031,360字节，位于tmpfs；目录及worktree登记均已确认不存在。S3原结果和guard保留源未删除、未复制新归档，保留SHA再次一致。全局tmpfs可用量受并发任务影响，不据全局差值宣称本任务净释放。

引用扫描复用cleanup_calibration_storage.no_references既有合同，没有添加忽略规则。PID531847为UID1007的systemd --user（PPid1、init.scope），531849为同账户sd-pam，另一个同账户sshd-session为本次登录进程；maps不可读是宿主机nondumpable权限限制。其cmd/status/cgroup经既有精确角色分支核对，其他可读进程的cwd、argv、fd和maps无本目录引用。PID、UID、cmd、完整status/cgroup和不可读原因保存在JSON。

本轮第10轮检出仍是排队/运行REOPEN的必要来源，最后消费者结束后再检查和处理，不把它算作已清理；它的预算及复查日期见复用记录。
