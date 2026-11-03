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

## E：临时检出保留与引用限制

最终保留下列3个目标。可读进程未发现cwd、argv、fd或maps引用；但仍有同账户存活进程无法读取cwd、fd、maps，按PLAN E.3及storage-lifecycle.md“仍存活的不可读进程阻止删除”保留，不计净释放。复查日期2026-11-04；不结束系统或登录进程，不修改权限，不强删。

|目标|HEAD|文件数|逻辑字节|原分配字节|
|---|---|---:|---:|---:|
|`/tmp/wangly-fc-round9-01a19d0e`|69248baf06cf9a3d1a085624cb829d886f1b760b|11877|778279457|806031360|
|`/tmp/wangly-fc-round10-01a19d0e`|2d737d681cd16a89e718c18a88296eaa89d7fd3e|11922|779779866|807657472|
|`/tmp/wangly-fc-round10-runtime-01a19d0e`|空锁及目录|1|0|0|

两个检出均为已发布main可达的detached HEAD，无工作区改动、独有提交或符号链接。原轮3份ignored guard已在持久目录保存且完整SHA一致；运行目录只有零字节锁。

|PID|UID|角色|读不到的引用|
|---|---:|---|---|
|531847|1007|systemd --user，PPid1，init.scope|cwd、fd、maps，PermissionError|
|531849|1007|sd-pam，init.scope|cwd、fd、maps，PermissionError|
|3383222|1007|sshd-session: wangly@notty|cwd、fd、maps，PermissionError|

现有cleanup_calibration_storage.no_references的系统角色例外不足以满足本任务保留要求，最终检查不豁免上述PID。操作审计保留两次普通worktree移除收据，以及按原发布SHA恢复、回填原字节guard后的最终留存收据；目录、工作树身份和原文件计数已复核，最终净释放为0。持久结果和既有RUN_ID未删除、未覆盖。最终凭证为核对输出根下`cleanup-retained-final.json`，其SHA及完整PID/status/cgroup见[JSON](2026-11-03-round10-checks.json)的E_final；先前complete收据只表示当时的删除操作。

本地3个pytest basetemp均为0文件、1个空子目录。运行测试的进程已退出，可读当前用户进程无引用；24个用户进程的cwd/open_files检查返回AccessDenied，目录保留，复查2026-11-04。官方原文、定义原文、测试日志和原始签收收据是本轮审核唯一字节来源，保留在任务目录，预算64MiB/3000文件，不进入Git；本轮没有额外归档包。完整本地产物清单见JSON，最终整合报告给出实际计数和字节。
