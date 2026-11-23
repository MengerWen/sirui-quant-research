# 项目 Python 入口与调用关系

清单按所属仓库列出 3,659 个文件。根仓库只计思瑞投资子目录。清单直接读取研究仓库 `c389dc0e4`、根仓库 `b99730757` 和 dashboard `74122915` 的 Git 对象。27,756 个函数、异步函数和类记录了限定名称、源码行号及 notebook 代码单元序号，其中根仓库 1,414 个、研究仓库 25,615 个、dashboard 727 个。[逐文件迁移清单](2026-11-22-project-python-migration-inventory.csv) · [逐符号索引（CSV，gzip）](2026-11-22-project-python-symbols.csv.gz)

2026-11-23 20:16 停机保存了沪市极端日的频道时钟和三个 BBO 侧断点。11 月 24 日恢复有界试算时，独立读取时钟清单、三份侧收据及其匹配表和支持数组，SHA-256 均与原签收一致。本侧卖仍需要完成整个侧入口。停机 guard 和同版恢复参数见[暂停记录](2026-11-23-project-python-migration-pause.md)。

| 仓库 | 跟踪的 Python 文件 | 有代码单元的 notebook |
| --- | ---: | ---: |
| 根仓库的思瑞项目目录 | 160 | 42 |
| sirui-quant-research | 2,531 | 761 |
| dashboard | 117 | 48 |

清单记录了 886 个带 `__main__` 的入口、1,036 个测试文件、851 个 notebook 和 886 个其余 Python 文件。源码解析得到 11,376 条仓库内导入关系和 1,591 条无歧义的 Python 文件名引用。CSV 给出计数和最多四个调用方示例。文件名引用也可能来自注释或说明。61 份文件、75 个符号已有明确迁移状态，其余条目仍需查看运行调用或核实来源。10 份米筐示例保留来源待定，历史报告中的程序和 notebook 也保留在清单中。研究仓库未跟踪的 `reports/2026-11/2026-11-09-tradingagents-research-evidence/probe_overseas.py` 归属待核。

## 已核对的运行调用

dashboard 的 `74c70649` 将固定审阅快照的来源登记生成接入 `npm run journal:register`。用完整的 2026-10-21 快照运行，101 个有证据日期、645 份登记材料和 267 份缺独立写入时间的材料与 Python 参考一致。登记 JSON 字段及 102 份 Markdown 正文一致。Windows 无 Python 的 `PATH` 下，原生入口用时 1.409 秒，原入口用时 0.834 秒。验证只生成本机对照产物。[实际快照与正常入口验收](2026-11-24-dashboard-journal-register-evidence.json)

`2207cc1aa` 在 2025-07-16 的 600930 本侧卖读取首批 998,642 条有序候选中的前 100,000 条。97,874 条通过报价窗前置条件，归入 51,902 个替换单键、83,462 个同替换单同动作键。每个同动作键保留一条后还剩 14,412 条候选，最大同替换单组为四条。该计数给出深市同替换动作覆盖证明在这一前缀中的机会数，后续仍须验证实际报价窗、幅度和同分顺序。试算复用频道时钟，guard 为 201.366 秒。本轮只计有序候选重合，未执行图更新和指派。[极端股候选、入口、时钟及 guard 回读](2026-11-24-sse-600930-bbo-replacement-overlap-evidence.json)

`8fce281af` 在沪市固定上游 P75 的六核与结构阶段共用同一个已冻结 Doris 预处理客户端，两阶段各完成 2,266 股。日输入身份、六核、八组参数和 F40 四阶段支持及逐股匹配审计与 `11894d4b4` 一致，运行包 `f29e8e77…` 及源文件通过独立回读。与同盘口版本的 `c0b7ad069` 相比，两遍取数合计 41.551→26.279 秒，guard 为 292.104→370.703 秒。候选消耗 1,186.87 核秒，峰值 13.34 GB、零 swap。取数节省未转化为整链提速，最快已签 guard 仍为 178.896 秒。`2207cc1aa` 的正式因子入口实际读取 `f29e8e77…`，600000、601318 的参考和候选各 340 列均通过逐位及审计对账，分别有 20 个缺失值。消费轮复用频道时钟，guard 为 14.536 秒。[六核、结构、F40、参数回读和正式因子消费](2026-11-24-sse-p75-fixed-prepared-transport-evidence.json)

`0ad98c42f` 提取深市 `opening_cancel_phase` 已用的 Fourier 归约接口。沪市沿用公开生命周期与买卖方向的滞后表，将 10 毫秒网格、连续订单索引和合格订单数传给同一个归约器。2024-10-29 的 600000、600839、601318 共六个方向，144 个值、计数、有效撤单订单数均与原实现一致。600839 的买侧归约由 8.261 降到 3.829 毫秒，卖侧由 5.360 降到 2.390 毫秒。两侧滞后表制备合计约 415 毫秒。`9552c8eca` 在沪市正式股票入口绑定同一二进制，600000 和 601318 的 340 列与逐股审计通过回读。两轮复用频道时钟，guard 为 16.039→9.529 秒，核秒为 9.604→9.239，整轮差值包含服务波动。本项签收覆盖归约与正常逐股输出。[六方向配对、正常股票入口和 guard 回读](2026-11-24-sse-cancel-phase-shared-evidence.json)

`cc3ae9234` 在 2024-10-29 冷启动重建沪市频道时钟，并完成正式全池、五个面板、逐股和逐日方法审计。2,266 股 340 列的值位型与缺失位置、15,189,853 行评分输入的已签股票身份，以及六个频道的原始来源摘要和时钟载荷均与 `11894d4b4` 一致。业务用时 447.760 秒，guard 为 471.165 秒、3,538.172 核秒、峰值 45.82 GB、零 swap。历史同口径最快签收仍为 293.264 秒。除 600839 外的工位消耗 2,884.518 核秒，历史轮为 2,736.376 核秒。频道时钟用时 55.696 秒，取数工位跨度 215.984 秒，三张表各自记录的读取和分组合计为 11.091、8.044、4.125 秒。取数跨度包含工位背压和等待。[五个面板、时钟、分阶段及 guard 回读](2026-11-24-sse-p75-cold-post-quotes-evidence.json)

`b2f6cda64` 的正常股票入口对 600000、601318 配对使用文本客户端和预处理客户端。两轮复用上述时钟，均通过 340 列位型及逐股审计。预处理的委托、成交、撤单页分别用时 0.058、0.051、0.044 秒，文本为 0.063、0.056、0.047 秒。整轮 guard 为 12.532→13.533 秒，候选客户端路径与哈希写入预检。两股配对已验证正常入口的读取、评分和回读。[股票入口配对签收](2026-11-24-sse-stock-prepared-transport-evidence.json)

`8d0c83149` 让沪市股票入口按需保留后态报价列，前态仍保留完整支持。600000 和 601318 的同输入 340 列及逐股审计一致。两股的前后态制备由 0.037→0.020 秒和 0.059→0.043 秒，公共因子输入制备由 0.092→0.071 秒和 0.166→0.133 秒。600839 同样通过逐股对账和四侧 BBO 回读，guard 为 227.409 秒、峰值 16.16 GB、零 swap。重股轮复用已签频道时钟，重算所有 BBO 侧，保留 3 GiB F40 候选缓冲。[普通股配对、重股分阶段和独立回读](2026-11-24-sse-post-quotes-and-prepared-transport-evidence.json)

Doris 的预处理客户端沿用现有 SQL 生成、账户门控和股票页解码。`601225215` 对沪深各三股的实际行情分别完成文本、预处理、预处理、文本四读，有序表身份一致。沪市两次文本读取分别为 1.234、1.036 秒，预处理读取为 0.877、1.212 秒。深市相同顺序为 0.751、0.058、0.065、0.077 秒，首读变动较大。两次配对均未持久化原始行情。该轮签收覆盖取数与解码。`b2f6cda64` 随后将预处理客户端的路径和哈希接入沪市股票入口预检。[二进制身份和真实输入回读](2026-11-24-sse-post-quotes-and-prepared-transport-evidence.json)

11 月 24 日的同输入盘口对照使用 `c90a9d9fa`。600000、600839、601318 均实际命中 C++，所有消息的两档盘口、原生订单字段和回放诊断与历史源状态机一致。三股从已规范化事件开始的回放中位耗时分别为 53.408→36.757 毫秒、5.054→2.188 秒和 161.331→69.575 毫秒。取数、已签频道时钟查验、结果验证和持久回读另计。[执行和对象收据](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)

同日用 `fa3a7b8a2` 对照 2025-07-16 的 600930 本侧卖首批，读取 1,501,909 行有序行情，比较 998,642 条重报候选经过 BBO 响应得到的 113,982,626 条唯一图边。参考与范围索引的图边整数列、得分位型、获胜来源序号和支持结果一致。构图分别用 293.681 和 247.268 秒。113,995,178 次原遍历进入范围索引分支，但实际评分 121,820,259 次、访问索引节点 135,180,149 次，该分支没有减少评分次数。整轮 guard 用 694.664 秒、633.205 核秒，峰值 48,978,984,960 B，零 swap。证据覆盖首批构图和回读，完整侧精确指派和整日尚待核对。[首批和 guard 回读](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)

`c0b7ad069` 对同一重股本侧卖取首批前 100,000 条已评分重报候选。两种构图均遍历 12,851,324 次响应乘积，9,493,602 条图边的整数列、浮点位型、获胜来源及响应支持一致。候选把 14 个稀疏组件交给共用 F40 指派，4,750 条入选边逐行一致。构图从 6.219 降到 3.771 秒，含组装的匹配从 7.777 降到 2.324 秒。含取数、制备、对照和发布的 guard 为 248.891 秒、187.887 核秒，峰值 26,623,897,600 B，零 swap。该次通过的是前缀的图与匹配，不代表整侧的访问次数已降低。[前缀图与匹配签收](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)


`6285ea292` 在 P75 的 600839 上启用完整侧共用稀疏指派。四侧都实际执行了共用 C++ 求解器，处理 36,254,717 条图边，选中 18,195 条边。340 列及逐股审计与已签基准一致，四份侧收据及八份支持与匹配文件均独立读回。评分工位用时 267.735 秒，guard 用时 275.528 秒、峰值 17.38 GB、零 swap。处理图边之前的候选遍历成本仍在，本轮单股用时高于历史完整侧试算的 172.077 秒。[完整侧及评分收据](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)


`0d4277640` 在 600839 的本侧买 BBO 首批同序 100,000 条评分行上，让现有 C++ 图更新器处理已选区间布局。5,069,281 次候选乘积、3,714,817 条唯一边和 3,379 条入选边的科学字段一致，逐边分数位型、获胜来源及同分顺序均通过对照。构图 5.229→3.673 秒，匹配 4.043→7.252 秒。两路访问候选数相同，guard 69.644 秒、零 swap。该轮只对照一个方向和一个候选前缀。[区间构图及完整图比对](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)


`0d4277640` 的区间更新器随后通过 600839 完整单股正常入口。四侧均绑定实际 C++ 图构建，36,254,717 条唯一边对应的 18,195 条入选边、响应支持和遍历计数与 `6285ea292` 一致，八份匹配和支持载荷均独立回读。340 列及逐股审计同样通过已签基线。评分工位 215.355 秒，guard 222.375 秒、327.373 核秒、峰值 17.53 GB、零 swap。前一同布局轮的 guard 为 275.528 秒，其间 F40 等阶段也有波动。本轮未刷新已签 600839 单股 172.077 秒的历史用时。[完整侧、位型、阶段和资源回读](2026-11-24-sse-ledger-and-bbo-first-batch-evidence.json)


`bfbd8b73c` 在 600839 的同版评分中比较 F40 的 1 GiB 和 3 GiB 候选缓冲。两轮复用同四份 BBO 断点并独立读回 340 列，对账一致。3 GiB 轮保留较重一侧的 2,326,005,472 B、实际重放 145,375,342 条有权边；1 GiB 轮该侧重新枚举。另一侧两轮均复用 43,636,569 条。F40 匹配与缓存阶段由 29.402 降至 23.299 秒。guard 为 143.750→125.207 秒，含其他评分与读回波动，峰值分别为 15.30、15.05 GB，零 swap。两轮均复用频道时钟和 BBO 签收，单独登记续用范围。[缓冲、重放及逐股回读](2026-11-24-sse-f40-reserved-replay-evidence.json)

沪市固定上游 P75 在 `c0b7ad069` 完成 2024-10-29 全池 2,266 股。两遍各读 15,196,719 行，输入身份、六核、八组结构参数、F40 四阶段支持和逐股匹配审计与 `11894d4b4` 一致，已独立读取参数及源文件。两轮 guard 用时分别为 178.896 和 292.104 秒，业务命令分别为 178.423 和 291.884 秒。配对收据未控制 Doris 和对象服务状态。新轮平均使用 4.47 核、峰值 12.94 GiB、零 swap，参数包运行身份绑定了实际盘口库。[独立回读和阶段计时](2026-11-24-sse-p75-fixed-order-ledger-calibration-evidence.json)

新轮六核阶段从 48.370 升至 71.901 秒，结构阶段从 63.622 升至 96.607 秒，F40 四阶段从 56.508 升至 72.897 秒。结构取数与频道时钟分别多用 10.025 和 7.399 秒。F40 最后匹配阶段由 37.579 降至 30.449 秒，episode 与 anchor 合计多用 19.527 秒。列明的阶段及冻结与运行包回读只解释部分增长，协调器其余时间增加约 36 秒。`11894d4b4` 继续作为最快签收基线。新轮尚未达到速度门槛，耗时差不能归因于盘口扫描。[两轮阶段和 guard 原始对象摘要](2026-11-24-sse-p75-fixed-order-ledger-calibration-evidence.json)


`35699e6a1` 的固定上游 P75 全池只读一遍 15,196,719 行。2,250 股共用候选流，复用缓冲峰值 536,084,484 B，剩余股票按内存准入重新枚举。六核、八组参数、两阶段有序输入、F40 四阶段支持和逐股审计与 `11894d4b4` 一致。guard 用时 382.830 秒、1,255.624 核秒、峰值 13.87 GB、零 swap。和分两遍的 `c0b7ad069` 相比，减少了 49.237 核秒，但合并的逐股工位跨度 67.184 秒，高于原两遍合计的 63.490 秒。F40 四阶段合计 129.274 秒，上轮为 72.897 秒。两轮处于不同服务时段，未控制发布等待。该路径保留为显式有界试算，当前速度基线仍采用 `11894d4b4`。[全池独立回读与阶段用时](2026-11-24-sse-p75-fixed-order-ledger-calibration-evidence.json)

用 `05b2053b3` 的正式因子入口读取上述运行包 `589d1697…`，逐项校验固定上游与完成凭证。600000、601318 的 340 列输出及审计通过同输入对照，各有 20 列缺失。逐股收据已独立读回，guard 用时 28.060 秒、零 swap，本轮复用了同一已验真行情频道时钟。[下游消费和读回凭证](2026-11-24-sse-p75-fixed-order-ledger-calibration-evidence.json)

同版的逐股制备试验在相同有序行情下共用结构投影、盘口状态和候选流。两股六核观测、市场性支持、结构支持、响应计数和 F40 事实文件哈希与两次独立制备一致。去掉第一轮后，600000 的中位耗时从 0.246 降至 0.167 秒，601318 从 0.454 降至 0.284 秒。计时覆盖两遍单股计算，不含 Doris、区间归约和发布。[同输入四轮交错对照](2026-11-24-sse-p75-fixed-order-ledger-calibration-evidence.json)

### 跨任务复用交接

各使用方按[全项目 C++ 迁移与跨任务复用规约](../../docs/agents/cpp-migration.md)更新下表。提交号标明提供证据的版本；使用方完成试算后，在自己的行内补充实际运行提交、同口径整链耗时和回读凭证。

| 已有实现与来源 | 使用方 | 当前证据与待核事项 |
| --- | --- | --- |
| 深市 N02 有序候选剪枝，`1e202ef4a`，[真实行情对照](2026-11-22-szse344-n02-p1-quote-sweep.md) | 沪市正式因子 | 待验证。用沪市频道时钟重建后的真实输入，分别检查 600839 的 F40 和 600930 的 BBO 能否提前排除候选，核对入选边、同分选择和诊断计数。 |
| 同一深市候选筛选实现 | 沪市、深市定参（分别验收） | `10630d9fa` 的通用 C++ 逐股游标已复用前缀剪枝，仅对提交序号单调的区间启用，保留扫描及基本拒绝计数。深市 P75 两组部分重估全池回读一致，整链 40.570→39.547 秒。沪市选择性六核配对通过全池参数及 F40 对账，同版 221.486→202.951 秒；沪市通用原生配对路径尚有科学差异。两市的整链差异均含服务或阶段波动，未将收益归因给剪枝。[Windows 候选级对照](2026-11-23-sse-july-calibration-evidence/shared-candidate-prefix-windows.json) · [深市配对收据](2026-11-23-sse-july-calibration-evidence/szse-z2-p75-native-paired-prefix.json) · [沪市配对收据](2026-11-23-sse-july-calibration-evidence/sse-p75-fixed-kernel-dispatch-paired-readback.json) |
| [F40 已选边的身份核验](../../因子/algobench/src/algobench/formal_f40_cache.py)，[沪市极端日收据](2026-11-23-sse-extreme-cpp-factor-production.md) | 沪市定参交付给沪市正式因子 | `11894d4b4` 的 600930 从头试算未命中缓存。七月三日重估产生的 F40 匹配输入与 600930 正式评分的搜索窗、价差、匹配罚项、墙钟尺度及事件尺度不同，不能共用已选边。601 日正式定参的匹配参数与评分对齐，现行缓存全参身份仍因 BBO 尺度和市价可成交性尺度不同而不相同。正式定参的当日准备包已无可读对象，有序订单和事件的跨入口核验还需同版重建。[三个持久来源的实际参数与身份](2026-11-23-sse-july-calibration-evidence/sse-f40-cache-identity-readback.json) |
| 深市定参按撤单窗候选数分配工作，实测版本 `8b31ccd84`，[三日收据](2026-11-22-native-calibration-stock-support-evidence/szse-dec-weighted-interval.json) | 沪市定参 | 待验证。先核对耗时阶段能否独立分片，再用沪市真实负载测最慢股和连续日墙钟；超大连通分量的精确指派单独计量。 |

`1d1cd6819` 将严格沪市订单账本迁入 C++，`fa3a7b8a2` 复用同次扫描生成两档盘口和订单首次出现前的盘口。入口在有序整数行情通过原资格检查后使用同源构建，保留源状态机报错及有外部凭证、检查点回调时的推演。深市 `make_replay_plan` 按深市委托和可见剩余量定义回放，沪市继续按原生残单、主动腿及 FIFO 合同构造账本。Windows 的 30 万事件纯账本配对逐项一致，中位耗时为 Numba 10.698 毫秒、C++ 7.824 毫秒。带两档盘口的构建通过 Windows 96 项、Linux 140 项相关回归。

沪市正式入口在 wenjie 的固定检出运行 `fa3a7b8a2`，复用 P75 已签频道时钟，重新读取 2024-10-29 的 600000、600839、601318 共 602,578 行。三股均完成 340 列和逐股审计对账，独立对象读取与本机控制收据一致。三个评分工位分别用 20.594、208.430、1.944 秒。600000 首股制备用 9.965 秒，600839 的共享中间结果构建用 125.355 秒。三股入口从启动到退出为 243.635 秒，guard 用 559.188 核秒，峰值 28,628,373,504 B，零 swap。本轮使用 16 核、100 GiB 上限，按单股探针顺序执行。取数的首字节、传输、解析、分组与工位锁等待已随收据分列。全池及冷启动时钟用时另行验收。[三股对账、原生构建与 guard](2026-11-24-sse-p75-stock-profile-evidence.json)

沪市 2025-07-15 至 17 的原版续跑已完成。三日 6,845 个股日、六核和八组结构值、12 份 F40 支撑与逐股科学审计均已回读，与历史从头结果一致。[独立恢复与回读记录](2026-11-23-sse-july-calibration-resume.md)

同一三日的 `fb7f74ae8` 从头定参试算全量对账通过。从取数到持久回读用时 1,901.753 秒，平均 633.918 秒／日，较历史同区间少 78.258 秒。600930 最大分量的精确指派用时 1,063.192 秒。[候选运行及对账](2026-11-23-sse-july-calibration-cpp-trial.md)

固定正式上游的沪市 P75 在 `11894d4b4` 从取数到持久回读的 guard 为 178.896 秒，四阶段与历史正式上游对照逐项一致，保护墙钟较历史原生路径缩短 13.75%。[P75 从头重算及回读凭证](2026-11-23-sse-p75-calibration-cpp.md)

同一固定上游、2024-10-29 全池 2,266 股，`10630d9fa` 只启用原生 F40 指派时通过六核、八组结构值和 F40 四阶段独立回读，guard 为 237.986 秒。启用通用原生配对后，有序剪枝前的 `d8c4fd242` 和加入剪枝的 `10630d9fa` 分别为 250.582、258.071 秒，两轮同配置，六核、两遍行情身份、八组结构值和 F40 阶段结果彼此一致。两轮的 λ42 较已签基准差一个浮点末位，F40 cost 支持和 match_1 逐股科学审计的哈希也与已签基准不同。该差异在加入剪枝前已存在，通用原生配对未通过本入口验收。四轮均在 wenjie 以 16 核、100 GiB、零 swap 运行；服务时段不同。当前最快通过对账的版本仍为 `11894d4b4`。[四轮持久回读与资源收据](2026-11-23-sse-july-calibration-evidence/sse-p75-fixed-pair-and-assignment-readback.json)

同版固定上游全池按已有 8,000 万候选估计量门槛，仅在六核阶段对 600839 和 601162 使用单流原生配对，结构阶段和 F40 沿用已签配置。同提交、相同资源的前后两轮，未启用分流时用时 221.486 秒，启用后用时 202.951 秒。两轮的六核、八组结构值、日输入、F40 四阶段支撑和审计均通过独立回读。六核采集分别为 51.860、44.538 秒；整链观测差 18.535 秒，包含阶段与服务波动。通用原生配对的 F40 cost 支撑从 2,134,479 条变为 2,134,475 条，1,531 股匹配哈希发生变化，进一步确认它与已签路径有科学差异。当前分流没有刷新 178.896 秒的最快正确全池记录。[精确分流、配对控制与差异诊断](2026-11-23-sse-july-calibration-evidence/sse-p75-fixed-kernel-dispatch-paired-readback.json)

`4f1bc6a5a` 固定上游的 P75 对照在两阶段间共用 15,196,719 行内存行情、频道时钟和逐股输入身份。两轮各覆盖 2,266 股，其中常规计算 2,257 股；两遍日支持 Arrow 文件逐字节一致，六核、八组结构值及 F40 四阶段也与已签基准一致。共享后结构阶段少执行 53 条查询，取数由 11.780 秒、时钟由 2.662 秒降至零。结构日支持从取数到签收用时 72.262→54.828 秒；全链 guard 为 203.981→230.465 秒，CPU 为 1,205.030→1,177.623 核秒，零 swap。共享路径通过数值与对象回读，首对整链未提速。独立取数路径继续作为默认。[固定上游对照与逐日全量回读](2026-11-23-sse-july-calibration-evidence/sse-p75-fixed-shared-input-paired-readback.json)

同一提交的沪市 P75 正式生产完成 2,266 股 × 340 列，完整日墙钟 293.264 秒。独立回读核对五个面板、逐股科学审计和月内方法审计。[正式 P75 生产凭证](2026-11-23-sse-p75-cpp-factor-production.md)

同一提交重算极端日 2025-07-16 的 600930。四侧 BBO 共生成 560,019,004 条图边。每侧的匹配文件和支持值均独立读回并与历史同侧签收件逐字节一致。本侧卖侧有 229,888,453 条图边，候选响应计算 6,109.787 秒，匹配 392.361 秒，该侧墙钟 6,565.332 秒。两侧可并行，整日耗时按全池收据计量。[四侧签收与历史对象哈希](2026-11-23-sse-july-calibration-evidence/sse-extreme-four-bbo-sides-11894d4b4.json)

极端日 2,276 只有行情股票的逐股行数、有序输入哈希及 09:35 排除边界都与历史时钟一致。600930 的 1,501,909 行核对通过。[整日时钟清单及基准哈希](2026-11-23-sse-july-calibration-evidence/sse-extreme-clock-identities.json)

`11894d4b4` 的 2025-07-16 全池 2,282 股 × 340 列已完成，从行情到审计及持久回读用时 12,384.374 秒。四来源面板与历史字节一致，合并面板逐位对账通过，逐股与月内方法审计一致。[极端日完整账单与连续断点](2026-11-23-sse-extreme-cpp-factor-production.md)

同版沿用 2025-02-10 的已签频道时钟，从行情重新计算 2025-02-10、11 的 4,554 个股日。到两日签收的业务跨度为 390.853 秒，guard 为 398.182 秒，平均 12.18 核。首日时钟的 39.564 秒首次制备成本此前已发生。独立留出 2024-10-31 从行情到完成日审计及持久回读为 262.599 秒，共 2,266 只股票，guard 为 271.758 秒。三天均独立回读四来源、合并面板、逐股及月份方法审计，340 列和有序行情与历史对账通过。两轮峰值内存为 36.02、38.84 GB，零 swap。[逐日对账、完整收据及持久时钟](2026-11-23-sse-july-calibration-evidence/sse-resumed-continuous-and-held-out-11894d4b4.json)

`d8c4fd242` 用全新输出目录冷启动同一连续区间。两天均重新从行情制备时钟，完成签收的业务跨度为 414.973 秒，平均 207.487 秒／日，guard 为 419.680 秒。P75 和独立留出日业务墙钟分别为 327.373、248.306 秒，guard 分别为 337.366、252.202 秒。四个交易日的 9,086 个股日均通过四来源、合并面板、审计和有序行情的独立回读对账，零 swap。P75 较 `11894d4b4` 多用 34.109 秒，累积评分 worker CPU 为 2,988.36 核秒，旧轮为 2,993.89 核秒。两轮都用原全池业务入口，尚无法按阶段归因全部墙钟差异。P75 速度基线保留 293.264 秒的已签收版本，`d8c4fd242` 的全池极端日尚未测量。[连续冷启动、P75 和留出全池回读](2026-11-23-sse-july-calibration-evidence/sse-cold-continuous-p75-held-out-d8c4fd242.json)

沪市 P75 的 600839 在 `10630d9fa` 的两轮单股试算使用同一已签频道时钟，340 列及审计一致。完整规格与买卖侧分片用时 172.077 秒，默认分片为 183.754 秒。用 3.8 亿候选估计量门槛将完整侧分片放进同版冷启动全池后，仅 600839 命中。2,266 股的有序行情、五个面板、逐股审计和月内方法审计与 `11894d4b4` 一致。全日业务用时 398.035 秒，guard 为 408.608 秒，平均 8.32 核，峰值 35.96 GB，零 swap。600839 全池工位耗时 247.612 秒，入场仅等待 1.165 秒；本轮时钟为 29.224 秒，取数阶段墙钟为 225.393 秒，最快已签轮分别为 20.927 和 173.578 秒。取数和评分阶段存在重叠，单股收益未转化为全池收益。[全池签收与五个面板](2026-11-23-sse-july-calibration-evidence/sse-p75-complete-side-pool-readback.json) · [三轮有序行情与单股对照](2026-11-23-sse-july-calibration-evidence/sse-p75-complete-side-pool-and-probe-clocks.json)

沪市时钟在 `40212f082` 复用已按消息序号严格递增的来源行。12 股、1,856,547 行试算的来源哈希一致，5 次轮换对照的身份计算合计由 3.842 秒降至 2.957 秒。Windows 和 wenjie Linux 的时钟与成交方向恢复测试各 31 项通过。P75 冷启动默认缓冲为 256 MiB，全池业务为 325.174 秒；同版改用 2 GiB 后，取数阶段墙钟由 191.370 秒降为 7.797 秒，整日由 325.174 秒增至 442.112 秒。父进程原始数据峰值分别为 268.44 MB、1.04 GB，guard 峰值分别为 45.29、52.16 GB，零 swap。两轮时钟墙钟分别为 35.084、66.862 秒，阶段 CPU 为 74.548、72.392 核秒，两轮的系统条件存在波动。该缓冲配置未通过整链速度对照。两轮均通过 2,266 股、340 列、方法审计及有序行情持久回读。[默认缓冲回读](2026-11-23-sse-july-calibration-evidence/sse-p75-strict-clock-pool-readback.json) · [2 GiB 回读](2026-11-23-sse-july-calibration-evidence/sse-p75-buffer2g-pool-readback.json) · [取数与时钟对照](2026-11-23-sse-july-calibration-evidence/sse-p75-strict-clock-and-buffer-clocks.json)

原生 BBO 完整侧的候选边界在 C++ 中按原浮点乘积比较，保留严格正值、惩罚边界和下溢时的取舍。Windows 上每组 25 万次查询、三种幅度组宽度和四个惩罚值下，正值数、拒绝数和两端索引与原 Numba 路径完全相同。包含 Python 绑定调用的分项中位数快 1.19–3.92 倍。376 项相关回归通过，9 项跳过。该测量覆盖候选边界，沪市极端日的整链计时仍以实际运行提交和回读为准。[不同组宽和门限的原始计时](2026-11-23-sse-july-calibration-evidence/bbo-product-ranges-windows.json)

原生 BBO 完整侧直接从边表识别连通分量，只为节点分配标记数组。后续仍按原分量顺序、目标权重和求解器完成精确匹配。Windows 上三个含 100 万至 650 万边的合成图中，分量数量和标签与 SciPy 完全一致，分项中位数快 10.58–35.44 倍。连通、分离、并列、孤立节点和空图均通过核对。377 项相关回归通过，9 项跳过。[分量标签、相同匹配和分项计时](2026-11-23-sse-july-calibration-evidence/bbo-connected-components-windows.json)

`c389dc0e4` 在原生 BBO 侧按源顺序筛选严格正边，并对原节点编号做保序压缩，再交共用求解器。Windows 上 100 万至 650 万条输入边的三类合成图，两个节点映射、两列压缩索引和调整后分数逐位一致。候选正边占比约 3%、65% 和 98%，此阶段中位数分别快 2.06、13.27 和 10.50 倍。378 项相关回归通过，9 项跳过。[节点映射、边界和分项计时](2026-11-23-sse-july-calibration-evidence/bbo-positive-axes-windows.json)

沪市完整 BBO 单侧匹配直接在原生代码中生成事件和新单的节点顺序，匹配器可以读取原分数列，省去单侧边位置向量和分数副本。Windows 上 100 万、650 万条边的节点准备中位耗时从 0.0469、0.2521 秒降到 0.0272、0.2048 秒，两个节点轴完全一致。Windows 回归通过 288 项、跳过 9 项，wenjie 回归通过 350 项。[节点轴、计时和构建哈希](2026-11-23-sse-july-calibration-evidence/bbo-single-side-node-windows.json)

`d8c4fd242` 在 wenjie 用 600930 的 1,501,909 行同日行情，对本侧 BBO 的买卖分别取首个评分批次。候选构图与原路径的 141,065,168 条边、分数位型、获胜顺序和响应支持一致，两侧合计 32,987 条入选边完全相同。买、卖构图分别从 70.546、35.864 秒降到 44.035、32.301 秒，匹配从 107.746、46.749 秒降到 39.609、17.580 秒。匹配计时包含已验证的 C++ 节点排序、正边压缩与连通分量实现。独立读回诊断收据，整轮 guard 用时 559.887 秒，峰值 49.21 GB，零 swap。首批结果覆盖本侧买卖，整日 340 列速度仍待验证。[真行情批次、逐边对照及 Linux guard](2026-11-23-sse-july-calibration-evidence/sse-bbo-single-side-first-batch-d8c4fd242.json)

沪市 `4f1bc6a5a` 的 2025-07-16 极端日已签收 600930 对侧 BBO 的买、卖断点。两侧分别有 88,175,616、172,807,108 条图边，S3 持久回读的匹配表和支持向量均与 `11894d4b4` 逐字节相同。买侧响应与匹配分别用时 866.704、164.816 秒，旧版为 822.288、119.178 秒。卖侧响应与匹配分别用时 3,314.399、171.345 秒，旧版为 3,613.789、229.833 秒。卖侧从启动到断点用时 3,549.828 秒，旧版为 3,908.915 秒。全池交付仍以整日面板及方法审计的签收为准。[买侧回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-first-bbo-side-4f1bc6a5a.json) · [卖侧回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-opposite-sell-4f1bc6a5a.json)

同一极端日的 600930 本侧 BBO 买侧也已签收。69,147,827 条图边的匹配结果为 17,349 条，S3 上的匹配表和支持向量均与 `11894d4b4` 逐字节相同。新版从计算到断点用时 537.553 秒，旧版为 441.933 秒。[本侧买侧持久回读](2026-11-23-sse-july-calibration-evidence/sse-extreme-own-buy-4f1bc6a5a.json)

`e82b28bde` 的 C++ 完整侧图复用 `BboEdgeAccumulator._reserve`、现有哈希混合和线性探测。槽只存图内位置，能表示时用 32 位整数，超出时沿用 64 位。订单编号、来源次序、分数及同分规则保留原表示。8,388,608 条合成候选的两种宽度得到相同的 4,166,556 条唯一边、表内位置、来源和分数位型，哈希槽由 134.2 MB 降至 67.1 MB。Windows 更新中位耗时由 1.198 秒降至 1.097 秒。wangly Linux 两臂中位为 7.421、7.388 秒，重复测量波动较大。Linux 全组 579 项通过。真行情整链收益待测。[Windows 分项](2026-11-23-sse-july-calibration-evidence/bbo-compact-slots-windows.json) · [Linux 分项、回归与 guard](2026-11-23-sse-july-calibration-evidence/bbo-compact-slots-wangly.json)

在 Windows 清除子进程 PATH 上的 Python 路径后，直接运行六个 C++ 入口。Doris SQL 生成覆盖 36 份条件组合，集合竞价覆盖沪深各一例，并发日志完整写入 12 条记录，P75 选日在五日样本中与旧规则逐字节相同。三只沪市股票的冻结结构参数与原解析器相同，OFI 的十列和浮点位型与已归档样本相同。OFI 加载独立的 Arrow、Arrow Compute 和 Parquet 动态库。六个程序及三个 Arrow 库均无 Python DLL 导入。完整业务仍需验证取数连接、调度、账户资源保护、发布和恢复各自的运行入口。[可执行文件与结果哈希](2026-11-23-sse-july-calibration-evidence/native-entries-windows.json)

在子进程 PATH 找不到 Python 的条件下，也直接运行了两项 Arrow C++ 工具。六核估计器读取深市 2026-04-21 至 23 的 8,666 条已签股日摘要，逐日中位数和最终六核与冻结对照完全一致，三轮耗时 0.058–0.064 秒。四来源合并器读取沪市 2024-10-29 四份历史面板并生成 2,266 股 × 340 列，用时 0.119–0.128 秒。深市 2026-03-19 的 2,884 股 × 344 列用时 0.157–0.270 秒。两市合并结果的股日和列序、缺失位置、有效浮点位型与历史面板一致。计时包含启动、读取现有文件和生成结果，行情采集和持久发布由上游入口负责。[逐源校验、可执行文件及结果](2026-11-23-sse-july-calibration-evidence/standalone-arrow-windows.json)

- 根项目和研究仓库分别声明 `lowlat → lowlat.cli:main`、`clusterlob → clusterlob.cli:main` 和 `factor-lab → factor_lab.cli:main`。wenjie 持久环境下的三个命令脚本均调用对应 Python 模块。研究仓库的默认环境构建会从本仓库安装这三个包，并按包入口元数据生成命令。三个入口的导入目标取决于安装的仓库版本。七月试算使用任务专用环境和显式脚本路径。[环境构建入口](../../scripts/prepare_server_environment.py)
- 根项目的 factor_lab 计算 OFI 时，经 `_research_adapter` 动态加载研究子模块的 Python 绑定。根仓库 `0158b52f` 固定研究子模块为 `879e76a29`。独立 Parquet 入口自研究仓库 `84e22a1f6` 提供，使用该能力需要对应版本的研究仓库与原生构建。根项目的综合研究入口当前仍使用 Python。[根项目绑定](../../../因子/factor_lab/src/factor_lab/native_ofi.py) · [研究仓库绑定](../../因子/factor_lab/src/factor_lab/native_ofi.py)
- `snapshot.io.build_select_sql`、`bounded_page_io` 和 `page_processing` 分别接入原生 SQL 生成、读管道和按股票分组。Doris 客户端启动、账户共享 SQL 工位、页预算、失败二分和调度仍沿用 Python。沪市 `sse_channel_sequence` 和两个正式入口共同使用同一原生时钟。深市正式 `DepthConsumer` 及 N02 试算共用开盘深度的 C++ 计算，调用入口仍负责 Python 的数据整理。[SQL 入口](../../lv2_snapshot_workspace/src/snapshot/io.py) · [沪市时钟](../../因子/algobench/src/algobench/sse_channel_sequence.py) · [深市深度入口](../../scripts/run_open5m_depth_match_panel.py)
- `0d0459661` 提取了 `doris::ResearchGateway` 的交易日历和静默时段判断，由原生 Doris 网关、`sirui_trading_window` 的正常调用入口和独立 `trading_window` 命令共用。保留查询超时预算、微秒边界、未知年度工作日规则与临时调整的解冻窗口。Windows 和 wangly Linux 每轮 734 天、5,872 项判断全部一致，分别有 53 和 54 项回归通过。子进程 PATH 为空时独立命令通过。连续调用的中位耗时在 Windows 由 13.17 毫秒变为 15.81 毫秒，Linux 由 7.65 毫秒变为 9.63 毫秒。系统资源限制、冻结和恢复的外层 guard 仍使用 Python。[Windows 回读](2026-11-23-sse-july-calibration-evidence/trading-window-windows.json) · [Linux guard 回读](2026-11-23-sse-july-calibration-evidence/trading-window-wangly.json)
- `0f4500eac` 将沪市开盘五分钟股票准入、阶段缺失和停牌判定迁到 C++。沪市定参、340 列生产及快照阶段采集共用该归约，两份已签收全池阶段表合计 445,569 行，逐股状态及来源哈希一致。Windows 处理 2024-10-29 P75 样本用时由 55.895 毫秒降至 47.769 毫秒，2024-10-08 由 56.589 毫秒降至 47.434 毫秒，计入数据契约校验及阶段目录核验。Windows 102 项和 wangly Linux 104 项原生回归通过。Linux 独立 `sse_phase_status` 在 PATH 为空时通过，guard 已从 S3 回读。阶段取数和外层业务编排仍依赖 Python。[真实阶段表及原生验证](2026-11-23-sse-july-calibration-evidence/sse-opening-phase-status-native.json)
- `7f4d163be`、`0c30541cf` 和 `f47f99ff3` 让 `external_gateway` 复用 C++ 的 Doris 查询生成器，覆盖当前快照、官方历史快照和按已知来源时间校正的当前快照。保留单日股票区间、投影、分离时间段和未经核验来源的审计读入。Windows 与 wangly Linux 各通过 125 项测试，包括跨闰月日期边界及冻结 SQL 对照。两种实现均实际读取 2025-07-16 的 600007、600008，09:30–09:35 的 198 条官方历史阶段记录完全一致。已登记批次的当前快照样本在实库中均返回空集，非空校正数据仍待验收。[构建与测试](2026-11-23-sse-july-calibration-evidence/sse-batch-identity-and-snapshot-sql-wangly.json) · [Doris 真实回读](2026-11-23-sse-july-calibration-evidence/doris-native-snapshot-live-wangly.json)
- 沪市定参 `batch_stock_row_identities` 自 `2f88d0a07` 使用现有 C++ 时钟序号检查。已按股连续分组且各股序号递增的来源直接归约，其他来源保留原排序。`f47f99ff3` 在 wangly 实际读取 2024-10-29 的 12 股、1,856,547 条委托、成交与撤单源行。34 个来源段中 33 个通过直接归约条件，覆盖 1,849,146 行。所有行数、字段顺序和逐股有序身份哈希与独立逐股参考相同。六轮交错比较的归约中位耗时由 0.843 降至 0.623 秒。整个分项 guard 含取数、对照和报告输出，用时 16.043 秒，峰值 845 MB，零 swap。Windows 的 96 股合成对照由 0.572 降至 0.261 秒。整日定参用时仍待同版比较。[真行情逐股证据](2026-11-23-sse-july-calibration-evidence/sse-batch-identity-and-snapshot-sql-wangly.json) · [Windows 分项](2026-11-23-sse-july-calibration-evidence/sse-batch-identity-windows.json)
- `b6803c9d3` 在同一有序来源上将连续股段交给现有 `frame_exactness_identities`，以切片读取列哈希和空值掩码。重新读取相同 12 股的 1,856,547 行后，旧版索引路径、新版切片路径和独立逐股参考的签名一致。八轮交错对照的身份归约中位墙钟为 0.584、0.571 秒，CPU 中位为 0.584、0.570 核秒。Windows 235 项、Linux 237 项相关回归通过。[取数、计时及 guard 回读](2026-11-23-sse-july-calibration-evidence/sse-contiguous-identity-real-wangly.json)
- 沪市定参的 F40 路径在装有原生库时，按已有候选顺序执行 CSR 计数、填充和精确稀疏求解。日级阶段编排、NumPy 权重、Numba 候选枚举及稠密图的 SciPy 路径仍会使用 Python 环境。`0bf18cd0d` 的首行分块剪枝已有 Windows 编译及同分测试，真实行情结论以 Linux 试算收据为准。[F40 调用](../../因子/algobench/src/algobench/formal_f40_streaming.py) · [同分测试](../../因子/algobench/tests/native_assignment_bounds.cpp)
- dashboard 的 `build.py` 从两处调用 `scripts.page_renderer.render_page`，分别生成 Pagefind 索引页和日报下载页。独立 C++ renderer 可以直接执行这两个操作，`npm run deploy` 的发布入口仍以 Python 加载内容、构造清单和发布目录。
- dashboard `74122915` 的本地子进程 PATH 上找不到 Python。两条 Node 命令入口调用 C++ 后，工作区审计和 12 份已登记导航页检查通过。独立 C++ renderer 对 178 份索引页、47 份下载页和两份边界输入的输出与冻结 Python 逐字节相同。[工作区、导航与 renderer 运行凭证](2026-11-23-sse-july-calibration-evidence/dashboard-entries-windows.json)

- dashboard `99cdfcdb` 的 `npm run journal:sources` 用 C++ 核验固定 Git 引用。Windows 上 PATH 无 Python 时完成 104 项，引用顺序、固定版本、来源范围和通过状态与冻结参考一致。一次代表负载的入口耗时为 9.254 秒，Python 为 16.718 秒。入口仍使用 Git 和已有 Node 启动脚本，C++ 构建复用同级研究仓库的 JSON 头文件。[本地入口和比对收据](2026-11-23-sse-july-calibration-evidence/dashboard-journal-sources-windows.json)

- dashboard `22a4b04b` 的日报构建和独立报告脚本共用 C++ 展示文件路径解析。独立 `page_renderer validate-daily-source DIRECTORY RELATIVE_HTML` 在无 Python 的 Windows 子进程中通过。22 条实际路径的结果与原实现一致；每轮 352 次调用，C++ 和 Python 中位时间分别为 0.070572、0.140623 秒。工作区审计、12 份导航页和日报发布缓存测试通过。日报构建和整站发布仍依赖 Python。[Windows 路径对照](2026-11-23-sse-july-calibration-evidence/dashboard-daily-source-windows.json)
- dashboard `6ba132bf` 将日报 Markdown 展示页分节交给 C++。正常日报入口和独立 `page_renderer daily-scenes` 对三份实际报告输出逐字节一致，独立命令和六种边界输入在无 Python 的 Windows 子进程中通过。完整 Markdown 分节入口每轮处理 12 份，C++ 和 Python 中位时间分别为 0.065260、0.064342 秒，输出一致。构建原生程序的三项测试及九项日报相关测试通过。Markdown 解析和发布编排仍依赖 Python。[正常入口和独立命令的回读](2026-11-23-sse-july-calibration-evidence/dashboard-daily-scenes-windows.json)
- dashboard `8087ccdc` 将缺省日报标题的 Markdown 提取迁到 C++。54 份已跟踪日报的原始标题一致。移除显式标题后的回放仍逐份一致，其中 51 份提取一级标题，另三份使用文件名。处理中位数为 1.718→1.241 毫秒。独立 `page_renderer markdown-title` 在 PATH 为空时通过 14 项边界样本。三项 CTest、12 份已登记导航检查通过，原生和原实现各通过 35 项测试，另均复现既有导航或研究日志覆盖失败。工作区盘点记录的临时输出为 3,239.94 MiB。日报构建和发布依赖 Python。[标题回放、独立入口与检查记录](2026-11-23-sse-july-calibration-evidence/dashboard-markdown-title-windows.json)
- 深市快照的正常 `snapshot.sessions.trading_grid` 入口已接入 `cab3c5f87` 的 C++ 网格生成器。根仓库 `af11626` 固定到该实现，经旧包导入入口验证。Windows 和 wenjie Linux 各逐点核对 28 组日期及步长。100 毫秒的 150,003 个时间点可用独立命令生成，子进程 PATH 无 Python。Linux 正常入口中位时间由 0.016594 秒降至 0.003450 秒，Windows 由 0.026246 秒降至 0.007172 秒；这些时间只计生成网格和包装日期索引。整条快照流水线仍依赖 Python。[Windows 对照](2026-11-23-sse-july-calibration-evidence/snapshot-grid-windows.json) · [Linux 对照与 guard](2026-11-23-sse-july-calibration-evidence/snapshot-grid-linux.json)
- 日内训练的 `native_cpu` AdaBoost.R2 在现有 C++ 拟合库上增加弱树训练预测。新版冻结库直接计算每轮预测，旧版冻结库由原 NumPy 入口计算。163,840 行 × 344 列的合成样本中，一层和两层预测中位数分别快 2.33、2.51 倍。300 行、16 轮的合成适配器试验中，两种基准库得到的弱树、误差、权重及最终预测完全一致。Python 仍负责抽样、权重更新、检查点和正式训练编排。[同输入位型与局部计时](2026-11-23-sse-july-calibration-evidence/adaboost-tree-prediction-windows.json)

| 业务 | 已查到的实际入口与消费者 | 迁移状态 |
| --- | --- | --- |
| 取数与调度 | 两市使用 `snapshot.query_plan.QueryPlan.for_research`、`snapshot.io` 和按账户共享的 SQL 工位。正式运行还用 `scripts/run_guarded.py` 及交易窗口 helper。 | 两市有界行情页直接读入 C++ 接收缓冲区，按输入行序为每股分组。快照生成器已接入[集合竞价 C++ 内核和独立 CLI](2026-11-22-native-indicative-auction.md)。调度进度、恢复清单和交易窗口日志共用 `append_jsonl` 的文件锁与追加协议。`snapshot.io.build_select_sql` 优先调用 C++ 查询生成器，两市原有取数入口沿用 `DorisQuerySpec` 和 `QueryPlan` 的日期、股票、区间与行序合同。`doris_select` 可单独从标准输入逐行读取查询规格，输出 JSON 字符串形式的 SQL。Windows 上 1,500 份合成请求的 SQL 与历史实现逐字节一致，六轮各用时 0.038–0.041 秒，Python 路径为 0.044–0.047 秒。两轮相关测试各通过 116 项、跳过 1 项。此计时只覆盖生成 SQL。启动数据库客户端、预算和交易窗口调度、交付数据帧及 guard 启停仍依赖 Python。[查询合同实测](2026-11-22-native-calibration-stock-support-evidence/doris-query-sql-renderer.json) |
| 沪市定参 | `run_sse_public340_calibration.py` 依次采集六核、冻结、采集结构支持、运行四阶段 F40、生成参数并校验 resolver。正式 D8 凭证按 601 个首遍收据的三表留存行数选出第 451 位，日期为 2024-10-29，共 15,196,719 行。 | 逐股统计、逐日和跨日分布归并、六核估计、频道时钟及稀疏 F40 指派已接入 C++。取行情、F40 调度、运行包交付与恢复仍依赖 Python。固定全部上游后，P75 阶段合计 202.795 秒，对照为 205.270 秒。含 600930 极端股的七月三日全池在 `3f0ba2621` 用时 1,980.011 秒，平均 660.004 秒／日。前两版分别为 2,662.582、3,381.965 秒。6,845 个股日的覆盖、六核与八组结构值相同，12 份 F40 支持文件的持久字节一致。[三日全图匹配及回读](2026-11-22-native-calibration-stock-support-evidence/sse-july-whole-graph.json)。正式因子程序已读取七月三日重估的运行包 `9e1471f1…`，在 2025-07-15 对 600000、601318 分别计算 340 列，两条路径逐位相同。该次两股票试算 guard 为 45.568 秒。[下游实测](2026-11-22-native-calibration-stock-support-evidence/sse-july-graph-factor-consumer.json)历史 11 轮 guard 合计 79,489.567 秒，自然墙钟 98,475.339 秒，包含全期恢复，不作新旧对照分母。 |
| 深市定参 | 六核入口 `run_open5m_kernel_calibration_szse_history.py`、结构入口 `run_open5m_real_data_calibration.py`、分阶段 `calibrate_open5m_f40_stages.py`。六核 601 日五指标 P75 为 2026-04-22。Z2 单独重估 f31 和 λ42，使用其他冻结参数。 | 六核能直接用 C++ 校验并读取逐日 Parquet。含 P75 的三个连续日期共 8,666 条股日摘要，六核及各日中位数与原件一致。P75 日重新取数、计算并冻结六核为 30.189 秒，外层 guard 为 43.102 秒。`232636f83` 同提交、同资源对照的六核业务墙钟为 27.947 秒，启用 C++ 配对后为 28.971 秒。2,889 个股日的科学收据、逐股摘要和日中位数完全一致。对应 guard 为 31.58、32.59 秒。`e1d8c7340` 用上述六核包重新计算并冻结八组结构参数，业务墙钟 83.306 秒，guard 85.713 秒，平均使用 10.32 核，峰值 13.63 GiB，零 swap。校验器持久回读运行包 `cc9d31ad…`，覆盖 2,889 只已知股票、未见股票的回退值和 69 项评分规范。六核与结构分两次运行。两组单独重估仍待同口径实测。`9d7ce6d3f` 的 C++ 区间入口另在同日从头估计六核和结构参数，直到再次下载并校验完整运行包，实测 127.484 秒，guard 为 127.825 秒，平均使用 10.19 核，峰值 13.29 GiB，零 swap。该次结构阶段采用当天估计的六核，最后一份 F40 日期收据至运行包可读相隔 3 秒。`8e694b895` 的正式因子消费者另用 `cc9d31ad…` 对 000001、000002 重算，参考与矩阵评分输入行序一致，各自 344 列全部有效，持久面板逐位相等。[整链定参](2026-11-22-native-calibration-stock-support-evidence/szse-april-interval-complete.json)、[正式消费者两股回读](2026-11-22-native-calibration-stock-support-evidence/szse-april-interval-factor-consumer.json)。[结构交付凭证](2026-11-22-native-calibration-stock-support-evidence/szse-p75-structural-delivery.json)、[六核运行凭证](2026-11-22-native-calibration-stock-support-evidence/szse-p75-kernel-native-pair.json) |
| 沪市因子生产 | `run_sse_public340_factor_production.py` 绑定沪市 340 源列、沪市行情时钟、已签参数和日级恢复。 | P75 日 `5565e4869` 从首项来源工作至持久 COMMIT 为 323.735 秒，含日收尾为 324.477 秒，guard 为 327.319 秒，峰值 43.98 GiB，零 swap。独立回读 2,266 股 × 340 列，四个来源 Parquet 原字节一致，合并 Parquet 的编码不同，逐值、符号零、缺失位置及逐股科学审计均一致。该轮单日墙钟未含月内方法审计。`e1d8c7340` 在同日从行情重算，计入规定的月内方法审计和持久回读，日级总墙钟为 298.420 秒，平均使用 9.96 核，峰值 43.75 GiB，零 swap。另一次独立读取核对四来源、340 列面板、逐股诊断和月内审计。[含月内审计的完整日凭证](2026-11-22-native-calibration-stock-support-evidence/sse-p75-production-audited.json)。前一 `63dbe0a29` 的 guard 为 327.770 秒。[沪市日收据及独立对账](2026-11-22-native-calibration-stock-support-evidence/sse-p75-native-pipe.json) |
| 深市因子生产 | 正式 `run_corrected344_factor_production.sh` 调用 Python。N02-p1 的 `run_szse344_cpp_aux_day.py` 用原生 stock stream 计算，仍负责取数、拼接、对账和调用 `publish_experiment_panels`。 | `1e202ef4a` 同版 P75 为 23.100、23.122 秒，极端日 140.895 秒。十日样本中重负载留出日为 92.20 秒，683 日点估计 4.76 小时，保守外推 5.77 小时。[同版验收与外推依据](2026-11-22-szse344-n02-p1-quote-sweep.md)。开盘五分钟合并结果及持久读取按原凭证核对。公共四来源合并已接入 C++，取数、调度、日签收仍有 Python。683 日为外推。 |
| 深市日内负载预检 | `make -C 因子/algobench/native szse-intraday-preflight` 构建 C++ 采集与归约程序。采集复用共享 SQL 工位、MySQL 登录配置、单日范围页和原生计数库。外层 `run_guarded.py` 负责公司资源控制与冻结。 | `e8f61b6dd` 在 wangly 以两条共享 SQL 工位完成六日全池，四日配对采集 415 → 218 秒，逐股结果一致。后段两日的采集子进程均使用无 Python 的 PATH。按实测较慢吞吐外推 227 日约 5 小时 20 分钟。[全池工期、配对与持久回读](2026-11-23-szse-intraday-preflight-227d-runtime.md) · [96 股日的有界性能与归约](2026-11-23-szse-intraday-preflight-speed.md) |
| 研究、训练、回测 | `run_intraday_ml_open5m_330_study.py` 调用 Python 开发、排序训练、月度重拟合、选择和审计。正式日内全流程另由 `run_intraday_ml_full_lifecycle_controller.py` 调度。N04 的 `run_intraday_n04_ledger.py` 可重新取数或从签收的行情对象离线回放，经 `intraday_n04_ledger.Ledger` 结算，交由 `verify_intraday_n04_ledger.verify` 审计。 | 已核对 AdaBoost 弱树拟合与训练预测的 C++ 路径。330 列 LightGBM 的数据构造及 Python 拟合适配器、训练并发调度、检查点管理、N04 台账和独立审计仍使用 Python。 |
| dashboard 发布与维护 | `npm run deploy` 经 `publish-site.ps1` 运行 `build.py --release`。`npm run workspace:audit` 运行已安装的 C++ 盘点程序。 | 文件盘点、导航后处理、搜索页和下载页均有独立 C++ 入口。dashboard `74122915` 的 `page_renderer daily TITLE` 与 `page_renderer index TITLE REDIRECT [KEY VALUE ...]` 从标准输入读正文。178 份现有搜索页、47 份下载页及两份边界输入与冻结 Python 相同。Windows 上五轮渲染合计 227 份时，原函数每轮 2.15–2.34 毫秒，Python 调 C++ 每轮 8.12–14.18 毫秒。12 份已登记页面的 24 种渲染输入与旧版字节相同。旧版的覆盖测试另报 5 份页面未登记，迁移保留原清单。发布构建仍需 Python。新闻日志与证据工具逐项见 CSV。 |

两市定参分别需要 P75、连续区间平均同时满足 8 秒和 15 倍。正式因子分别需要同版 P75 ≤10 秒、极端日 ≤60 秒。逐股票、日级归约、已签对象回放及旧版本外推只用于定位耗时。当前清单未将这些结果计为整链达标。

N02-p1 后续候选 `136d7b93f` 的 P75 两轮为 24.165、24.172 秒，极端日为 142.876 秒。三份持久日收据的 SHA-256 已在 wangly 重新读取核对。同版排除有序输入未签收的尾部样本后，683 日保守外推为 5.75 小时。`40ce5c029` 的十日批次用 326.827 秒，10 日通过适用历史对照，独立持久发布覆盖 P75，683 日保守外推为 5.56 小时。[N02-p1 同版比较](2026-11-22-szse344-n02-p1-candidate-reduction.md) · [收据及外推](2026-11-22-szse344-n02-p1-candidate-reduction-evidence.json)

N02-p1 的 `0afdfc7c4` 在 `OpeningBboWindow::prepare` 直接读取已证明合格的连续报价区间和缓存权重。深市 001391 的同行情 BBO 选边由 94.371 秒降至 91.684 秒，61,733 条独立签收的匹配身份、同分选择和分数浮点位一致。保留路径的 `51f8d7122` 已完成指定两日的全池 344 列对账及持久读回。两日和全期速度门仍待达成。沪市是否有同样的报价区间收益待对应入口实测。[本轮对照和回读](2026-11-24-szse344-n02-p1-bbo-and-scheduling.md)

原始记录见[沪市 601 日累计收据](../2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/cumulative-run-timing.json)、[深市六核 P75](../2026-10/2026-10-21-kernel-p75-60s.md)、[沪市正式因子三日](../2026-10/2026-10-31-sse-factor-production.md)、[深市 344 列五日对账](2026-11-20-szse344-cpp-rewrite-results.md)、[深市 N02-p1 接续证据](2026-11-22-szse344-n02-p1-continuation-evidence.json)。

本轮逐阶段收据见[沪市固定上游 P75](2026-11-22-sse-fixed-stage-calibration.md)、[沪市连续定参与下游](2026-11-22-sse-interval-calibration-and-factor-readback.md)、[沪深原生四来源合并](2026-11-22-native-factor-panel-merge.md)、[沪市含极端日的定参与深市 P75 六核](2026-11-22-sse-july-extreme-and-xshe-p75-calibration.md)和[深市 N02-p1 候选的实测与连续吞吐](2026-11-22-szse344-n02-p1-candidate-reduction.md)。

深市试算入口在 `cd66e84c3` 支持连续一至五个正式交易日，逐日核验全池收据后独立冻结六核。结构采集只能对指定试算目录中 SHA-256 相符的包使用这些参数，且计算日期须在包内。新入口通过 97 项回归。两地 F40 共用的求解器在 `b3fac2a8a` 支持沪市原有的分离索引和权重数组，也保留深市 packed 接口。Windows 上的 200 张随机图与 SciPy 及两个原生实现的匹配列完全一致，另有 4 张 209.7 万至 3,276.8 万条边的压力图与两个原生实现一致。[匹配证据](2026-11-22-native-calibration-stock-support-evidence/sse-shared-f40-assignment-synthetic.json)。

研究仓库从根目录运行 `make -C 因子/algobench/native` 构建负载选日、六核估计和市场内核，`make -C 因子/algobench/native parquet` 另需 Arrow、Parquet、OpenSSL 的 C++ 开发库。可执行文件在 `.local-output/native/bin`。深市有界定参在 wenjie 已配置的 16 核、100 GiB、零 swap guard 中运行 `.local-output/native/bin/calibrate_szse_interval REVISION RUN_ID SQL_LIMIT DATE [DATE ...]`。传入已同步的完整提交、一至五个连续正式交易日和账户当前 SQL 并发数。`--resume` 校验相同输入和收据。该 C++ 程序调度两遍行情、阶段衔接及运行包回读，六核和结构采集仍调用 Python。四来源合并器从标准输入接收带文件哈希、股票和列清单的 JSON，六核估计器使用 `fit_open5m_kernel_parquet --parquet-manifest -` 接收逐日摘要清单。dashboard 在根目录运行 `npm run workspace:build` 后，`npm run workspace:audit` 检查工作区，`npm run nav:check` 检查登记页面，`npm run nav:apply` 执行导航后处理。集合竞价可在研究仓库运行 `.local-output/native/bin/indicative_auction`，从标准输入逐行接收 JSON。调度日志用 `.local-output/native/bin/append_jsonl FILE` 从标准输入接收已编码记录，同历史恢复器共用旁路锁文件。在 Windows 本地，120 条混合进程与线程写入无缺失或重叠，另有 2,358,000 字节含零字节的长记录完整回读。每千条顺序追加的三轮耗时为 0.544、0.557、0.552 秒，冻结 Python 对照为 0.573、0.579、0.582 秒。

深市连续区间在 `9d7ce6d3f` 从头重估 2024-12-27、12-30、12-31。三日共 8,543 个股日，分两遍取数，冻结六核后重算八组结构参数，最终参数包经对象存储回读。业务墙钟 1,692.929 秒，平均 **564.310 秒／日**。相邻日期最终匹配收据间隔 217、8 秒，末日收据到参数可用 6 秒。外层 guard 为 1,693.265 秒，平均 2.63 核，峰值 22.69 GiB，零 swap。结构观测单日最长 1,228.883 秒，F40 四阶段合计 271.219 秒。结果覆盖已知极端日，未达到 8 秒／日，旧实现同条件整链加速比待测。服务端缓存未清空。[逐日输入、对象哈希与 guard](2026-11-22-native-calibration-stock-support-evidence/szse-dec-interval-complete.json)

## 深市正式深度因子入口

`3f0ba2621` 在 wenjie 用同一批内存行情，分别调用正式 `DepthConsumer` 的原路径和 N02 的 C++ 开盘五分钟深度内核。P75 日 2026-03-19 的 000001，原路径 0.704 秒，C++ 两轮为 0.078、0.016 秒。极端日 2024-12-30 的 001391 分别为 5.476 秒和 1.179、1.101 秒。独立日期 2025-02-10 的 002085 分别为 0.149 秒和 0.081、0.020 秒。三个股票日期的价格与时间顺序、输入哈希、各自 24 列、缺失位置和逐项稀疏审计通过参考对账。真实取数单独记录，以上墙钟从已取行情进入消费者计起。此次构建的 Arrow 动态库和冻结的数学源文件位于任务专用目录。在 Linux 上构建可搬移的深度程序时，运行 `python scripts/probe_szse344_cpp_pages.py build --build DIR --svml-source NUMPY_SVML_DIR --bundle-depth`。`DIR` 同时保存 Arrow 运行库、许可、冻结的数学源文件和可执行文件；`SIRUI_SZSE_OPENING_BUILD` 指向该构建目录。完整 344 列全池计时见上表。[三个股日原始签收](2026-11-22-native-calibration-stock-support-evidence/szse-formal-depth-stocks.json)

在 `8b31ccd84` 上，wenjie 构建自带 Arrow 25.0.0 和冻结 SVML 源文件的可执行包用时 8.245 秒。动态加载器从包目录解析 `libarrow.so.2500`。三股日重新从 Doris 读取 16,340、1,252,879、25,992 行，各自与上轮和同轮参考的输入、24 列面板及逐项审计一致。本轮 C++ 消费者两次耗时分别为 0.108／0.015、1.208／1.128、0.116／0.022 秒，各自同轮 Python 参考为 0.109、5.393、0.158 秒。[构建、输入和逐股读回](2026-11-22-native-calibration-stock-support-evidence/szse-bundled-formal-depth.json)

## 深市含极端日的同版计算对照

`2aa47a382` 在 2024-12-27、12-30、12-31 从头重估并持久回读。两轮使用同一 C++ 区间入口、同一 16 核配额和分片参数、独立空输出目录。共享 Doris 服务缓存未清空。分片版 C++ 计算路径为 981.306 秒，平均 327.102 秒／日，Python 计算路径为 1,008.108 秒，平均 336.036 秒／日，观测比 1.027 倍。两轮外层 guard 分别为 981.350 和 1,008.318 秒，平均 4.60 和 4.41 核，峰值内存 22.53 和 22.56 GiB，零 swap。C++ 路径相邻交易日最终匹配交付间隔为 218、9 秒，末日至参数可用为 6 秒。此前单分片路径用时 1,692.929 秒。

三轮均覆盖 8,543 个股日。独立回读核对了每日股票池、行数、输入合同、六核日中位数、观测数组及权重的哈希与合格数，另核对 12 份 F40 支持文件、每股匹配审计、最终六核与八组参数。三轮科学字段一致。极端股 001391 在 C++ 分片运行时实际使用 4 个工位，归一化和回放用时 490.745 秒。该股票在单分片运行时同项为 1,215.258 秒。[C++ 三日收据](2026-11-22-native-calibration-stock-support-evidence/szse-dec-partitioned-interval.json)、[Python 计算收据](2026-11-22-native-calibration-stock-support-evidence/szse-dec-partitioned-reference.json)、[逐日逐阶段对照](2026-11-22-native-calibration-stock-support-evidence/szse-dec-partitioned-parity.json)

在相同三日、全池、取数和最终参数回读范围上，`8b31ccd84` 按撤单时间窗内的候选数划分股票工作量。业务墙钟 **774.578 秒，平均 258.193 秒／日**，外层 guard 774.884 秒，平均占用 5.98 核、峰值 22.78 GiB、零 swap。对照分母为上述 1,008.108 秒的 Python 计算路径，共用 C++ 调度器，两次测量相距不同服务时段，观测比 1.301 倍。六核交付用时 156.087 秒，结构采集中最慢一日 248.447 秒，随后 F40 四阶段共 280.952 秒。相邻日期匹配交付相隔 219、8 秒，末日交付到运行包回读为 6 秒。独立读取全体 8,543 个股日的股票池、逐日行情输入、数值与权重、F40 支持和匹配审计、最终六核和八组参数，科学字段与参考一致。[完整收据](2026-11-22-native-calibration-stock-support-evidence/szse-dec-weighted-interval.json)、[冻结版本逐项比较](2026-11-22-native-calibration-stock-support-evidence/szse-dec-weighted-parity.json)

## 深市固定正式上游的 P75 与恢复

`f0fde45cb` 在 2026-04-22 的六核和结构阶段使用同一已冻结 Doris 预处理客户端。全池 2,889 股的六核、八组结构参数、输入身份、5,470,058 行支持值与权重、F40 源对象及四阶段逐股审计和 `ed1b11860` 一致。候选 `3dff3a4a…` 已独立回读，业务用时 480.693 秒，guard 为 480.944 秒、1,437.591 核秒、峰值 14.78 GB、零 swap。前一轮 `870d60c11` 的 guard 为 631.482 秒，六核业务用时 77.422→49.610 秒，结构用时 264.133→222.843 秒，F40 四阶段用时 140.830→121.473 秒。两轮服务时段及等待不同，历史最快业务记录仍为 113.475 秒。同版来源的 `000001`、`000002` 已由正式因子入口读取新参数，参考和矩阵路径各 344 列均有效，持久面板逐字节一致。[固定上游整链、独立回读及正式因子消费](2026-11-24-szse-p75-prepared-transport-evidence.json)

部分重估沿用 Z2 已签收的 F31 与 λ42 业务。两份运行包从 wangly 持久目录读回，六核仍绑定 `3a34afb0…`。f16、f85、λRV、p03、F40 匹配门槛和 λ40 六组完整内容均沿用 v7 冻结包。2024-10-08、2024-10-30、2026-03-19 的两组历史单日试算共覆盖 8,538 个股日，业务命令分别用时 57.974、49.934、47.155 秒，支持与日锚点通过当时的全组参考对账。[参数来源及单日收据哈希](2026-11-23-szse-z2-source-readback.json) · [Z2 正式归约](../2026-10/2026-10-26-factor-computation-z2-closeout.md)

`d8c4fd242` 在 wenjie 使用同一冻结六核，从 2026-04-22 全池行情重估 F31 与 λ42。2,889 只股票、各表行数、两组观测值和权重哈希、覆盖计数均与 wangly 已签收的 Z2 当日支持一致。从取数到两组参数冻结和持久回读用时 53.861 秒，guard 60.661 秒，平均 8.09 核、峰值 13.55 GB、零 swap。历史同日的采集用时 54.855 秒，其计时范围止于日包，且运行账户不同。试算交付的是两组参数，正式 344 列完整运行包及其消费者尚待验收。[深市 P75 部分重估与双账户日包对账](2026-11-23-sse-july-calibration-evidence/szse-z2-p75-partial-d8c4fd242.json)

同一日期与冻结六核上，启用原生候选游标的 `d8c4fd242` 和加入有序剪枝的 `10630d9fa` 分别用时 40.570、39.547 秒，guard 为 47.634、47.138 秒。两轮的 2,889 只股票、行情行数、两组观测、覆盖、估计参数和持久回读完全一致，亦与已签 Z2 日包逐项对齐。新轮使用 10.49 核，峰值 13.28 GB，零 swap。两轮的采集加调度用时 33.412、34.118 秒，日内归并加持久写入用时 5.418、1.440 秒。约 1 秒的整链改善包含交付波动，尚不能归因到剪枝本身。Linux 的两套原生回归共 290 项通过。[同配置原生配对、已签日包和 Linux 回归](2026-11-23-sse-july-calibration-evidence/szse-z2-p75-native-paired-prefix.json)

2026-04-22 全池试算采用 601 日正式六核文件 `3a34afb0…` 和 F40 阶段文件 `554196d6…` 作为各遍的上游。试算同时从该日行情估计六核，单日新估值与正式上游独立保存。三轮代码均为 `ed1b11860`，各用全新输出目录和 16 核、100 GiB、零 swap，Doris 服务缓存未清空。默认结构路径从取数到持久回读 **113.475 秒**，Python 计算路径 117.093 秒，同轮观测比为 1.032 倍。默认路径 guard 113.773 秒，平均 10.87 核，峰值 14.05 GiB。六核、八组参数、全部日级观测数组及权重、四阶段 F40 支持文件、匹配与逐股审计的科学字段均一致。两轮均由同一个 C++ 入口调度；基于这次对照，15 倍对应 7.806 秒。[默认路径](2026-11-22-native-calibration-stock-support-evidence/szse-fixed-p75.json)、[Python 计算对照](2026-11-22-native-calibration-stock-support-evidence/szse-fixed-p75-reference.json)、[逐项校验](2026-11-22-native-calibration-stock-support-evidence/szse-fixed-p75-parity.json)

启用逐股融合的诊断轮为 113.096 秒，F31 与 λ42 归并观测的位级哈希不同。λ42 的合格观测数均为 2,108,841，参考与诊断分别得到 2,107,887 与 2,107,879 个归并值，这轮未通过正确性验收。[融合诊断](2026-11-22-native-calibration-stock-support-evidence/szse-fixed-p75-fused.json)

`9d7ce6d3f` 在同一日完成结构日包后退出，第一段 guard 52.138 秒。重新启动后，程序验证并复用了 2026-04-22 的已签日包，用 34.094 秒完成剩余阶段和运行包回读。六核及八组参数和收齐日包后连续执行的结果一致。[断点、复用日期和两段 guard](2026-11-22-native-calibration-stock-support-evidence/szse-april-structural-resume.json)


`870d60c11` 在 wenjie 完成深市 2026-04-22 固定上游全池，两遍的逐股六核摘要、日中位数、八组参数、有序行情、结构观测的值及权重、F40 来源和四阶段科学审计均与 `ed1b11860` 一致。持久运行包 `563ee475…` 已独立读回，结构采集覆盖 2,889 股、25,851,605 行。业务墙钟 631.216 秒，guard 631.482 秒，1,935.535 核秒、峰值 13.65 GB、零 swap。六核内部耗时 77.422 秒，结构业务内部 264.133 秒，其中 F40 140.830 秒。两阶段各自完成历史及任务对象盘点，六核内部计时之前还花了约 141 秒。原已签基线为 113.475 秒。不同服务时段及入口外层开销单列，本轮未改善整链速度。[固定上游、四阶段及容量回读](2026-11-24-szse-p75-fixed-capacity-and-calibration-evidence.json)


用 `0d4277640` 的正式股票评分消费者照单读取 `563ee475…`。深市 000001 与 000002 的 344 列均有效，原序行情与已签输入一致，每股参考和矩阵路径的持久 Parquet 字节相同。四次股票评分及持久发布 guard 合计 105.689 秒，零 swap。[正式消费者参数与面板读回](2026-11-24-szse-p75-fixed-capacity-and-calibration-evidence.json)

`2aa47a382` 的 C++ 结构计算按生产批次使用冻结的 float64 数学运算，在 P75 日重算后，F31、λ42 全部观测值、权重和各自合格数均与 Python 参考相同。六核、八组参数、逐股 F40 科学审计和四阶段匹配也已核对。业务墙钟 132.666 秒，超过默认结构路径的 113.475 秒。[定参收据](2026-11-22-native-calibration-stock-support-evidence/szse-production-score-p75.json)、[与 Python 参考逐项对照](2026-11-22-native-calibration-stock-support-evidence/szse-production-score-parity.json)

`2a7e589ea` 新增 `stock_structural_scales --binding FILE`。在标准输入按行传入 `[["600000","2025-07-16"]]` 等请求，程序从冻结包读取该交易日适用的股票信息、深度参数及回退层级。传入 `{"date":"2025-07-16","codes":["600000"]}` 可批量检查覆盖。深市参数冻结及沪市正式入口的全池验收调用此程序。Windows 上对沪市 6,931 个、深市 5,782 个股票日期请求与旧实现逐值核对，通过 50 项合同检查。该样本批量取值墙钟含 JSON 边界，沪市 86–108 毫秒，深市 56–99 毫秒；相同样本的旧函数分别为 19、10 毫秒。

## 历史快照的一档委托流失衡（OFI_L1）

研究仓库 `84e22a1f6` 的 `.local-output/native/bin/factor_lab_ofi 000001 1 3 panel.parquet snapshots.parquet` 从原始 Parquet 读取连续竞价快照，按交易时段、股票和报价有效性筛选，计算一档 OFI、中间价和微观价格，写出十列面板并回读核对。最后以硬链接发布到新路径，重复运行保留原文件。运行需要 Arrow、Arrow Compute、Parquet 的 C++ 动态库。编译入口为 `make -C 因子/algobench/native parquet`。可以一次传入多个输入文件。旧的 `factor_lab run` 综合研究入口仍使用 Python。

在 Windows 已存的 000001 三个股日（2024-01-02、01-16、02-06）上逐日从 150,003 行原始快照开始，约束筛选各保留 142,201 行。三日分别验证 1 秒采样／3 秒窗、3 秒采样／10 秒窗、1 秒采样／30 秒窗。C++ 进程启动到独立持久回读的九次墙钟范围为 0.090–0.130 秒，冻结 pandas 路径读取完整快照、归一化、计算、写出及回读为 1.046–1.249 秒。两者在同一台 Windows 机器先后运行，共享文件缓存。日期、股票、时序、分段、缺失位置和三个浮点字段的有效位型全部一致。单股结果单独计量，不计入沪深正式全池测速。[原始快照哈希、逐窗结果与墙钟](2026-11-22-native-calibration-stock-support-evidence/factor-lab-ofi-parquet.json)
