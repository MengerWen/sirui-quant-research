# 深市开盘逐笔来源工程核验

## 函数复用和取数前评核

- 本入口仅核 2024 年 9 月 25、26、27、30 日。任务区没有三表已签收日包。旧 `export_szse344_dev425_sealed._export_one_day` 仅交因子值，`SZPAGES3` 的紧凑投影去掉实收。两者不能证明逐笔可见性。保留只读覆盖结论，旧预测和快照不进入本入口。
- 直接使用 `snapshot.query_plan.QueryPlan.for_research/code_range_spec`、`snapshot.io.load_table_code_range` 和 `snapshot.page_density.density_width`。参照 `check_factor_candidates_batch4_clock.census` 的不重叠候选号段，换为深市主板和创业板。每段从 80 个代码起，按最大三表密度调整，上限 512。账户共享 SQL 工位配额 2，本入口串行占 1。逐日 [09:15,09:35) 只投影原表字段，范围网关 100 万行、64 MiB 超限二分。复用 `process_code_range_payload` 的四线程 Arrow 整页解析、按股稳定分组与计时。原验收见 `lv2_snapshot_workspace` 的有界页测试。只读内网，无新增付费来源。
- `snapshot.events._to_exchange_local_naive` 与 `snapshot.page_processing.arrow_column_types` 约定 Doris 裸时间即北京，Arrow 时间为 ns。保留真实 received_time，按日核零、逆序、迟到和复制时钟。复用 `cutoff_l2.cpp::extract_stock_l2_windows` 的纯限价条件及频道与订单联合键。原 75 秒订单回溯不含完整竞价，max(E,R) 允许负延迟，不能用作五分钟金额。用 Arrow/NumPy 原生列算子核验，Python 只做四日探针、逐股编排和验收，无 Python 逐笔循环。撮合、因子训练与账户不在此入口。
- `base.gate.private_panel/publish` 保证分段原子写入和回读。按页签收，仅留原机派生金额、时钟、依赖摘要与匿名回执，不缓存 Doris 行。每次最多一组三表页和工作向量，按 512 只最坏合并页设置日传输止损和 guard，四线程解析与单线程归约，重任务独占 16 核、100G、禁 swap。tmpfs 任务区初值 861 MiB，可用 254 GiB。新增持久物估计四日低于 100 MiB。分段结果由主控验收，保留至签收按任务生命周期处置。等待与解析由网关逐页计时，算法、落盘与 guard 端到端另计。四日仅作工程检查。

## 复验与限制

在已激活服务器环境的专用干净检出中执行 `bash research/t0_index_alpha/base/flow_day.sh YYYY-MM-DD FULL_SHA ATTEMPT`。ATTEMPT 是该次 guard 的唯一小写字母数字编号。检查当前租约截止时间，单日单 guard，页间计时到 128 秒暂停，160 秒硬超时。到达时间预算的日使用同一版本同一日和新编号从已验页继续。退出 65 表示没有覆盖两板三表的独立正延迟及时记录，应停止。单日累计网关上限按每组三表完成后核对 1200 次 / 24 GiB。只验源与因子工程，正式全期不在入口允许范围内。

- 数据为 l2.order、trade、cancel。price 单位元转万分之一元，qty 为股。按频道和原单号找回限价 L 原委托，撤单按原价和原方向计算。有方向冲突、找不到原单、重复频道序号、成交加撤单超原量时拒绝该股。仅开盘前 5 分钟内三路均有正延迟及时记录才计算。竞价仅作状态初始化。买向的委托、撤单各为买卖金额差除以总额，净额按委托差减撤单差除以两类总额，卖向取反。分母零留空，不填补。
- 只用事件 E 严格早于 09:35 且 E < R ≤ 09:35:05 的行。迟到、负延迟、复制时钟、异日分开诊断。完整输入统计不能成为筛股条件。每股分源记录实际最大 E、R、用量和可见输入摘要。无实盘计算完成时钟，探针耗时不充当当时的可用时刻。观察到正延迟仅排除整列复制，不能证明采集端身份。所有结果 trading_eligible=false，不继承 344。
- 证据目录为 `/tmp/wangly-t0ia-base/flow-<12位SHA>/<日>/`。audit.json 汇总两板的竞价与开盘计数，late_fraction 分母为该窗口源行数。正延迟直方图 lag1 从 0 至 1 毫秒，lag2 从 1 至 5 毫秒，依次按 lag_ms_lower_bounds 左闭右开。板块分母为各表在相应时段有记录的股票，未核停牌或事前名单，不据此宣称全名单覆盖。分段 parquet 和中间审计文件不得传出。账户既有存量不属于本探针。
- 本机设置 PYTHONPATH 包含仓根和 lv2_snapshot_workspace/src，用项目 run_windows_pytest.py 测试同目录 test_flow.py。合成输入从真实范围页解析器经原价关联、双向金额、迟到投毒到崩溃重入和坏回执拒收，不访问 Doris。
