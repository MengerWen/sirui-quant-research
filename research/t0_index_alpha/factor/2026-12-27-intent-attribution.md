# 原冻结申请的资金与期限归因

## 复用决定与预登记

- 仅在 wenjie 读取 W16 已签归约、逐日 details 和 W15 原冻结件。使用 horizon_rollup.FULL、TRIAL 与外部签收的冻结摘要链，沿用 join.reconcile.read、grid_run.commit 和 grid_horizons.checkpoint。先验证单日日期、上游脚本、冻结签名、五分钟引用与外部日摘要。无面板、对象或行情接口调用。旧五分钟仅引原交集边界，不反推每笔结果。
- horizon_cells.verify_plans、intent 和 compatible 保留原身份、时刻与分配。grid220.cash 复核分计价、单笔费用、卖先涨停含费备款及只抵本笔净卖款的现金需求。join 只使用冻结申请文件。未确认回款不释放，原股数只表示模拟占用。额外报告完全不抵卖款的资金需求，缺真实交收与委托证据，不能算实际仓位。
- 复用执行端 hz.timing 和 time_flags。段末、60、30、15、3 分钟用原发生方向和原分配量。交易分钟跨午、截短和共用端点单列。用 horizon_rollup.MONEY 在同键上分解下一帧中价毛差、开平两端价差、冲击、费用和净额，另列决策中价。单边缺失保持未知。按原时点、路径、方向、板块、时段和事后流动性四格分开。T+15 只对同段七个可观察起点成立，不进入申请。
- 两两比较固定后一时长减前一时长，段末排在最后一列，实际终点按生产日历核对。分别列各自独有、两端都缺、两端共有、五期全有。主拆分取原获配且入场代理未越限者，并保留全部获配、两种越限及零分配。沪主板午后卖先的混合日按同日既有限内也有越限定性，另核获配口径。资金和意图按全天分母记账，不按事后证据递补。
- 保留逐日空格。前后半按原日历各 52 天，月度按自然月。仅对有证据的条件金额报逐日中位数、最大日剔除及绝对净额集中度，空申请日与无可观测净额日单列。单跳按每股一分，出口不利一跳按实际费侧，另列双腿各不利一跳。无撮合或新定价。期限相互排斥，不加总、不排序。
- 新增部分为跨期同键差、逐日资金占用和匿名归因。日件只解码一次，依赖主耗时为 JSON 验签及固定列归约。单进程一线程，按原首意图数 resident_linear，四日 273 与 104 日 5944，固定工程门下标 0、34、69、103。逐日原子提交，重入验证已签件，无新增试验、阈值或外层校准。

## 复算与交接

在独立检出中使用已签 W16 执行器、原 W15 容量及账簿、W17 join 的代码依赖。下列入口在同参 guard 下运行，GATE 和 AUDIT 分别传对应 JSON 的原始文件 SHA256。

    python -B -m research.t0_index_alpha.factor.intent_attribution gate
    python -B -m research.t0_index_alpha.factor.intent_attribution check --gate-sha GATE
    python -B -m research.t0_index_alpha.factor.intent_attribution audit --gate-sha GATE
    python -B -m research.t0_index_alpha.factor.intent_attribution resume --gate-sha GATE --previous-sha AUDIT

先封存 outputs/protocol.json。逐日先写 outputs/join，再读后验、写 outputs/daily。重入核验不覆盖，异常中断沿用原命令。outputs/audit.json 的 chain 每日按冻结申请、归因结果顺序列 SHA256。join 使用独立签收的申请摘要打开前者，按日、交易所、原码、决策纳秒、方向和原关联 ID 关联。仅事前申请可进入账户，禁读归因文件作分配。available 沿用原输入可见证据，缺计算完成时刻；q、备款及可用余额为名义情景。实际执行尚需可用老股、双钟十档、成交回执、锁板与终值、至少 50ms 后的到账证据。

汇总由 schema 指定数组顺序。资金单位分，股数为股，金额分解为元。planned_minutes 是按计划交易分钟计算的分·分钟和股·分钟，非已确认的释放时刻。cash_curve 按日、按原网格记批次增量。entry_only 为入场双边报价单独缺失，exit_gap 包含两端都缺。七起点中 exit_vs_post 的负、零、正表示端点早于、等于、晚于观察时点，后验组不能解释为决策时已知。共同端点不能重复计作独立证据。费用与价差、冲击保留正成本，净差为中价毛差扣成本。相同端点不施加差异化跳价冲击。
