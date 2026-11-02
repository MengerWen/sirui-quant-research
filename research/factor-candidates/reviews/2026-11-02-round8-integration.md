# 2026-11-02 第8轮整合结果

A–D已完成，停在审核点。不算1c-2，不进模型。README、第7轮审核开头用户决定和冻结预注册未改，1a和1c r01保留；其他会话改动与生产检出未动。

A：按第7轮已确认决定给LISTINGAGE-02、RULESET-04、FLOAT-06/07加dropped_reason，ID和既有值保留。FLOAT、TICK、LISTINGAGE转computed；B、C各自验收后，RULESET、REOPEN也转computed，均链接冻结1c预注册并登记round7/Claude/pass及审核commit。第1、2个commit分别只提交PLAN/审核两文件、交易规则用语一文件。

目录64族，A部分完成时computed11/reviewed41/in_model8/rejected1/parked1/idea2；最终computed13/reviewed39/in_model8/rejected1/parked1/idea2，维度72。

B：[RULESET-06验收](2026-11-02-batch1c-ruleset06-acceptance.md)。3,928,502股票日，仅1,397个上市第1–5交易日从未知改为无涨跌幅限制，其余3,927,105逐值相同，非未知例外0。沪3.3.13第1项、6.6第1项/深3.3.15第1项；正式期切换前5%类72,672个（风险警示72,044），切换后79个（风险警示0），只描述，不固定ST比例。

C：[REOPEN验收](2026-11-02-batch1c-reopen-acceptance.md)。Doris两表没有显式停牌字段，按授权单连接取得全期状态，4,144,565存续股票日完整签收、10个真实样本一致，wenjie→wangly合同及_IMPORT_VERIFIED通过。四列覆盖原池3,928,502股票日，4×10独立复算及10组T字段扰动通过；8,873个T日全天停牌股票日不给值。01/02相关0.017301，没有绝对值超过0.95的数值对。观察起点前未知、不曾有复牌事件和左截停牌段按定义保留null/未知；不签收实盘09:35状态。

D：[数据核对](2026-11-02-round8-checks.md)。688041/2026-07-03与600000/2026-07-07，严格两次单日单证券15:00–15:35逐笔查询，15:05–15:30均零记录；同日240根分钟线与日线数量差0。TPLUSONE暂不补入、不改计算；结论只限两个股票日。

业务scope台账（服务器记录换算北京时间；metadata只读核对和内网传输另见核对JSON）：

| 账户 | 阶段 | 开始 | 结束 | SHA | 退出 |
|---|---|---|---|---|---|
| wangly | B RULESET-06 | 2026-11-02 18:41:12.213+08:00 | 2026-11-02 18:41:27.297+08:00 | 4ceeae8a40902828d51ead170e88e685ba5a2786 | 0 |
| wangly | C 范围导出 | 2026-11-02 18:52:10.971+08:00 | 2026-11-02 18:52:56.483+08:00 | 8cfcc3d06010fbeaa7be1762ee4d3e3e27a8a176 | 0 |
| wenjie | C 停牌取数r01 | 2026-11-02 18:54:13.478+08:00 | 2026-11-02 18:55:19.168+08:00 | 8cfcc3d06010fbeaa7be1762ee4d3e3e27a8a176 | 1 |
| wenjie | C 停牌取数r02 | 2026-11-02 18:57:54.142+08:00 | 2026-11-02 18:59:06.636+08:00 | a45084c9570249516143a022d6d60ea593037ea9 | 0 |
| wangly | C REOPEN | 2026-11-02 19:01:38.204+08:00 | 2026-11-02 19:05:08.784+08:00 | a45084c9570249516143a022d6d60ea593037ea9 | 0 |
| wangly | C Doris字段检查 | 2026-11-02 18:41:43.048+08:00 | 2026-11-02 18:41:46.932+08:00 | 4ceeae8a40902828d51ead170e88e685ba5a2786 | 0 |
| wangly | D 两次逐笔 | 2026-11-02 18:42:06.496+08:00 | 2026-11-02 18:42:10.034+08:00 | 4ceeae8a40902828d51ead170e88e685ba5a2786 | 0 |

输出与保留量（原生对象有界前缀盘点，含控制/合同）：

| 账户 | 根目录 | 对象 | 字节 |
|---|---|---|---|
| wangly | /home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1c/fc-batch1c-ruleset06-20261102-r02 | 19 | 2015116 |
| wangly | /home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1c/fc-batch1c-reopen-20261102-r02 | 19 | 3487296 |
| wangly | /home/wangly/hdd-store/outputs/sirui/factor-candidates/round8/fc-round8-checks-20261102-r01 | 16 | 30140 |
| wangly | /home/wangly/hdd-store/outputs/sirui/published/factor-candidates-reference/fc-round8-scope-20261102-r01 | 4 | 544093 |
| wangly | /home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-round8-suspensions-20261102-r01 | 28 | 1778956 |
| wenjie | /home/wenjie/hdd-store/outputs/sirui/published/factor-candidates-reference/fc-round8-suspensions-20261102-r01 | 27 | 1778647 |
| wenjie | /home/wenjie/hdd-store/outputs/sirui/imported/wangly/factor-candidates-reference/fc-round8-scope-20261102-r01 | 5 | 544396 |
| wenjie | /home/wenjie/hdd-store/outputs/sirui/factor-candidates/round8/fc-round8-suspensions-20261102-r01 | 11 | 20917 |

新值Parquet分别RULESET-06 1,681,825字节、REOPEN 2,500,415字节；停牌源载荷1,775,393字节。SHA、原生回读、完整容量公式和传输身份在两份验收JSON与核对JSON。父级16核/128GiB；wangly计算scope16核/100GiB，wenjie下载1核/8GiB、nice19/ionice3且仅一连接；全部在收盘后，未进入保护窗口。

最终本机228项通过（11.81秒），每次pytest前单独检查没有其他pytest，使用run_windows_pytest.py；目录校验/总览核对通过。取数r01的沪市代码转换缺陷已修复并推送，r02复用11片已签收缓存后完成，真实失败与两轮累计资源保留在C验收台账。无业务受阻项。

两台本任务detached检出和/tmp运行目录已移除，复查路径不存在；移除检出逻辑字节1,201,990,203，未把它称作实测物理内存释放。本机840个测试文件、397,980逻辑字节已删除，保留约0.8MiB控制回执/无凭据编排源供审核。引用检查仅系统会话进程的cwd/maps/fd受内核权限限制，已核可读业务子进程/映射/打开文件无本任务引用，未停止系统或其他业务进程。持久源、签收副本、新数值与证据保留，2026-11-03复查；没有需继续运行的本任务进程。

提交（本报告的交付提交以其Git所在commit为准）：

| 用途 | SHA |
|---|---|
| A1 PLAN与第7轮审核 | 6bbc82033fd0901a8e00ba7022b805ffa474e477 |
| A2 交易规则用语 | 8ee7c355e68c75aeb06297ce516061da449d0ad2 |
| A其余 四变体dropped_reason与三族computed | 3b45777da9d5054ac62e31aa595f4ade68101fa0 |
| B与小查询入口 | 4ceeae8a40902828d51ead170e88e685ba5a2786 |
| B验收与RULESET computed | bd1a74b817ee7e1b4f68d0b7bce264fc99634b43 |
| D核对与TPLUSONE note | 07411b2ce13967fe8e9b17c5eedd9b60602e6cdf |
| C状态与REOPEN代码 | 8cfcc3d06010fbeaa7be1762ee4d3e3e27a8a176 |
| C沪深代码及恢复和十样本核对 | a45084c9570249516143a022d6d60ea593037ea9 |
