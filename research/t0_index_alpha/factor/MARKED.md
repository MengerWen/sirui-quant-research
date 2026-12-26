# 固定压力差的四日全申请核验

## 函数级复用

- 保持 structure.registration、structure.board_ranks、structure_feed.project 原样，重用同一试验签名、排序和 2%/5% 规则。prior_probes.roster_codes 与 exec.account_feed.verify_pair、read_pre、read_post 分别验原名册、外部双表与两块全键。用 capacity.usable_codes(date, codes) 先过滤换码，禁止代码映射。旧 structure_audit 的 prior 跨次成交源不能证明同源，本入口只用双表中配对的 post。
- exec@39844517b 的 account_feed.cpp、assumed.hpp、prior.hpp 和 replay.hpp 定义首帧、十档前缀及固定一手。join.active 的共享账户有现金约束，独立探针不借用账户成交。合成和窄日片用整数十档遍历，调用 probe_costs.leg、check_book、reconcile 逐笔复核，遇空档停止。按日有界，最多 8192 股，单进程单线程。只留签收、冻结名单和匿名汇总。
- 直接调用 model@0bdf59a34 的 marked.mark 计算买先。卖先以相反的货款方向和实际费率计算，两侧独立验证现金恒等式。capacity.close_pages.read_partition 只读外钉原价，inventory._number、_tick 校验分价。valuation.load_end 的行受初始组合约束，不能充当全市场价格表。

## 时点与一次取证

只接受 2024-09-25、26、27、30 四个开发日。原始父名册逐日按 date、prior_date、scope、source_sha256、严格递增 codes 独立验签。用原码核两表各两个时点的全部键，先验 pre 全键，过滤后冻结四天，再验 post 全键。四天均保留 300114，排除 302132。仅有失效码而缺当日码时拒绝，不移动分数、成交或收盘价。注入的 usable_codes 仅能返回合法原序子集。

- 上午源为同一版 account_feed 的 l2.snapshot，读取区间 [09:30:00,11:20:06)。只消费机内已签收表。exec-w10-cross 的每个 day 取 summary、pre、post、roster，外加 identity 中 mode、git、binary、sources 构成 pair。以 exec-w10-verified 的 codes_sha256 复核有序代码数组，join-w8-source-proof 的四日 summary 摘要固化于 pair_run.SUMMARIES。verify_pair 只核元数据，压缩流逐表耗尽后才算签收。不得混入另一轮 prior 探针。
- 两个决策点为 09:35:05 和 11:20:00，均只认交易日内北京纳秒。pre 要求 09:30:00 ≤ E < R ≤ 决策减 1 秒。新压力差只使用早盘最后一帧官方双边十档的整数分和股数、双侧总量、E/R。原信号由 assumed.signal 在 (09:34:49,09:35:04] 与前驱帧计算，沿用有符号 strength、reason、window_sha256。旧窗有值时末帧必须落在窗内。源表未提供完整逐帧路径、生产计算完成时刻或采集端时区证明，不能把末帧 R 当成实际可用时刻。若需独立复算旧窗，补同源前驱及窗内各帧的 E/R、同 R 批标志、累计额量、最优档和末帧十档、窗口路径与生产完成时刻。单帧缺档不向历史回找。
- post 的独立键为 date、exchange、code、decision_ns、reason、books。仅同一次签收的首个候选可成交，要求决策 < E < R 且 R 落在 [决策+3秒,决策+6秒]，核同股前后时点单调性。无新帧、无报价及同 R 冲突不补帧。每次成交按 R+50ms 确认。原始源含异常 R≤E，保留剔除证据，不能宣称全源时钟已证实。
- 每日每市场独立绑定 capacity.close_pages 原价缓存分片 SHA256。前三日为 close，末日为 end_close，目录根分别指向相应原价缓存和 end_close 的父目录。可从已签收 end.json 的 close_sources[市场].sha256 提取，须先核 end 文件外部摘要。保留原始批次、页覆盖、字段、日期、市场及摘要，最低价格投影为 order_book_id、date、close。按原码读取，不用前收、复权价或其他证券价格补缺。传入 reader(day, market, kind, expected_sha256) 时由适配器按外钉摘要读单日分片。内置 reader 永不传取数回调。

## 对照与输出

- 每日 frozen.json 保留全父名册摘要、合法代码、早盘签收投影、原排名和各申请名单。full_pool 为当日板合法名册，common_pool 为新旧信号均有值的事前交集。两者均包含未开和未平。共同池内分别按原有有符号全排名截取等人数 2% 和 5% 做同方向比较。structure 与 flow_positive 保留各自原始覆盖诊断。所有分母均在查验 post 内容以前确定。两个开仓方向互斥。
- marked.json 对每侧按实际成交分计算开平货款和千万分之一元费用。买先为卖出货款加余股收盘市值减买入货款，卖先为卖出货款减回补货款减欠股收盘市值，再扣已发生的费用。未开净额为零，只有余股要求收盘原价。缺价时保留数量和已实现部分，净额及相关差值为空。无虚拟成交、虚拟费用和重复冲击。
- yuan_per_request 分母为全部申请，net_bp 分母为实际单边毛开仓额，开仓额为零则后者为空。delta_pool 与所属同方向池比较，delta_flow 仅比较相同交集、相同侧、相同分位。独立探针均为诊断，不推账户收益。summary.json 最后签收四天冻结与估值摘要。只保留本实验签名，不新增试验或改写已有账本。

## 本机复验

独立树的 PYTHONPATH 包含仓根、因子/algobench/src、scripts、本树及 model、capacity、exec 各自的 research/t0_index_alpha。模型源码按 0bdf59a34 的 marked.py 和 cached.py 规范换行摘要验签。测试环境另按 STRUCTURE.md 补入 join 依赖。plan.json 顶层为四个日期，各日仅包含 pair、codes_sha256、close，close 为 XSHE 和 XSHG 分片摘要。命令行要求外部 plan 文件摘要。合成入口 test_signed_cache_cli 的临时目录提供 feed、cache、plan.json，两个收盘路径均传其 cache。

```powershell
python -B scripts/run_windows_pytest.py --log "$v/test.log" --timeout 150 -- research/t0_index_alpha/factor/test_pair_mark.py -p no:cacheprovider -v --tb=short --basetemp "$v/tmp"
python -B -m research.t0_index_alpha.factor.pair_run --feed "$feed" --plan "$plan" --plan-sha256 "$pin" --close "$close" --end-close "$end" --out "$out"
```

调用 pair_run.run_four(root, plan, out, close_reader, usable_codes=...) 可注入同契约的本地签收读取器和代码过滤器。四日不缺不增，重复运行只认相同内容。原件与派生物分目录，冻结件不得出机。
