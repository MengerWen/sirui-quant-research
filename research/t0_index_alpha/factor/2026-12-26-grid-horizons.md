# 冻结冲击意图的期限和限价证据

## 事前口径与函数复用

只读 W15 已签收的 104 个前日映射、5944 条首意图及名义分配。逐日核对原档摘要、交易所、时段、固定网格、侧向、分价、可见时刻及 grid220.cash 的逐笔分与单日资金恒等式。禁止调用 freeze、allocate、settle 或重新读取五分钟标签。历史试验链延用 W15，期限为同一批意图的互斥观察，试验增量为零。其余 204 天未知，含 11 个急涨日。

- 复用 grid_run.catalog、partition、run_adapter.read_range 与 r6_shock.verify_modules。签收开发期清单和每个分日对象的日期统计、页尾、版本与整片摘要。按日单市场一次取字节，所有期限共用。复用 ledger.run.publish 和 join.reconcile.read 做单写、按日原子提交及重入校验。
- 固定执行端 b7c0ceddecc4d7ae31f392f02f9ede1fc7718c7c 的 horizons.reduce_day。按其板块编码能覆盖的子集调用原入口。其余前缀只走并列兼容诊断，使用原码、capacity._board 与生产 market_board 交叉验证。另一投影在同一内存字节上仅取 W22 非五分钟列，用 _clock、_cost、timing、_liquidity 核出逐笔交集和原分配金额。固定入口覆盖的每格须与逐笔归约一致。
- 五分钟仅引用逐日、交易所、方向、早午、板块同层的 W15 汇总。核入场证据及越限数恒等，以有入场证据者为全集求五分钟配对数与各子集的交集下上界。不把不可定位的退出摊到个股。
- 冻结限价为买一侧原卖一、卖一侧原买一。沿用原对手价越限容差 0.00001 元。扫档使用原侧十万元冲击，按分价还原基价以免浮点误差。可见不代表可成交，限价内也不授予成交。分别保留现金不足、未获分配、对手越限、扫档越限、缺报价、缺扫档及退出缺证和交集。真实未平、终值、逐腿完成与双钟未知。
- 经济分解沿用 W22 两腿 next 中价、价差、冲击和费用，基准为决策中价。另报决策中价变化。金额元按原股数，只计有金额且证据成对者。正负均按原方向，绝不累加不同期限。共同键要求五个非五分钟期限均有代理对。别名包含与五分钟共用端点，明确截短和跨午。按日集中度为首意图数和原冻结名义金额的最大日占比及 HHI。
- 卖先急拉以原方向和残差锁定。仅同段原格的十五分钟后可观察方向流减弱与卖侧可见深度上升，四格和不可识别组同时保留。买先另列。该观察包含未来信息，不得用于事前筛选、回填、重分配或代替逐笔恢复证明。

## 运行与交接

在签收的 wenjie 独立检出，以 W15 原 capacity、ledger、join 依赖和本次固定 execution 路径运行。工程门与后续阶段均常驻全部 5944 条冻结记录，按单市场日加载面板。guard 单重锁，单进程一线程，resident_linear 两端均为 5944，150 秒墙钟目标，先检查父级含 tmpfs 峰值与零交换。运行前自动登记 trial_count_ledger.json，计划绑定代码、输入和冻结摘要。

    python -B -m research.t0_index_alpha.factor.grid_horizons gate
    python -B -m research.t0_index_alpha.factor.grid_horizons check --gate-sha GATE
    python -B -m research.t0_index_alpha.factor.grid_horizons audit --gate-sha GATE
    python -B -m research.t0_index_alpha.factor.grid_horizons resume --gate-sha GATE --previous-sha AUDIT

GATE 与 AUDIT 为原机 outputs 下对应 JSON 原字节 SHA256。中断后续用原命令，已完成日校验后跳过。验收重入禁止回读面板。原机 daily 按日期封存固定入口结果和明细。冻结文件摘要、市场、原行号三元组按 ledger.run.digest 生成关联 ID。联合账户只可使用 W15 的原决策、证券、方向、限价及需求，按交收老股、现金、卖先回补准备金及至少 50ms 回执重新核准。后验期限、恢复格、是否越限和是否配对均禁止回流。实际成交仍需两端完整双钟、十档逐价量、订单与回报、涨跌停和未平估值。明细只留原机。

匿名汇总每行含分组、期限、计数数组及量值数组，按 count_fields、amount_fields 对齐。计数中的五分钟边界仅适用于 all、side、market、session。其余切片不作该归因。零申请日列在 days。五分钟原摘要与 W22 的主动作价配对要求不同。proxy_pairs 为不筛资金和限价的诊断分母，nominal_pairs 另需原分配为正，inside_paired 再要求限价条件。entry_no_exit_qty 为在相应代理入场证据下缺失退出报价或冲击的原分配量，不能视作真实未平。

## 分层复算

归约入口的固定检出为 14b3cd77ede7b2a901bec019528e8e63be4423b9。另用含 horizon_rollup 的检出仅核原机已签匿名计量及交集，严禁更新原机归约检出。运行 python -B -m research.t0_index_alpha.factor.horizon_rollup，依序用 gate、check --expected SHA、audit、resume --expected SHA，校验时传各自前一步的 SHA。该步骤只读签收日文件，无面板访问。按原日历、双市板块、方向和早午填全零申请格，金额缺证为 null。单独报告完整双边报价的入场与退出缺失、交并及共同键。按先后顺序排列计数、原名义金额、共同配对名义金额，顺序见 rollup/protocol.json，流动性格不输出末四项五分钟边界。观察格成员与日期分解留原机，出机只取匿名汇总和摘要。
