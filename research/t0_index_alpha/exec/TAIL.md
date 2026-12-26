# 冻结卖先申请的四日工程取证

签名 577116a60fcc862b1b17b331dd56854f7f816c3866a968626ab1c5de6ee8ac4e。只读 factor W19
24a13d49701e148d0a68de60f0a44596a7312090 的 tail_plan.py 和 outputs/join 四个固定日件。
上游零请求状态原样保留。仅本入口经单独授权，在 wenjie 读取 pilot。
2024-08-07、2025-01-03、06-04、09-04。25 个卖先申请，原 300 万全额预留，
74 个单股单日合并窗口（深 38、沪 36）。不做收益排名或真实账户推断。

## 函数复用和范围

- tail_manifest.planner 摘要锁定并提取 factor.tail_plan.phase/pages，按原市场、板块和时段的首个
  有额度卖先请求重建索引，逐页对照。原预算、卖价、数量、备款和两种退出全在请求前封存。
  仅在原页上比较，两个时长与两种时钟为独立假设，合并页只读一次。
- tail_gateway.build 在校验 relay_page.cpp 后仅适配日期与单区间、离线决策和无查询构造。
  保留原 doris_select、ResearchGateway、账户配置、保护窗和 bounded_page_read。
  data_time 由网关直接映射 source_event_time，北京日内 ns，R 取 source_receive_time，
  官方标记另验，不推定计算就绪。每页 43 列，单股等界，E 在 [D−6s,D+6s)。
  4,194,303 B 或 50,000 行封顶，串行单工位，74 页最多 310,378,422 B 和 370 万行。
  原 relay_probe.once 的一次性标记扩展为每页不可重发的签名记录，失败页不补取。
- tail_book.quote 独立核 [D−6s,D) 内 E<R≤D 的最新批。首端保留原申请，不用新价替换。
  原回购限价空。只将原页决策前最后可证卖一作为条件上限，超原上限价则不评。
  另按提前 0/1/2 秒、三秒回看和严格后帧报告回购覆盖，不改开仓、不按股选时点。
  提前时点的六秒前窗不完整。原严格成交仍用六秒事前窗口。
- tail_book.observe 复用原生 project 与 Tape，对原口径 D<E<R 且 D+3s≤R≤D+6s、
  严格 D+3s<E<R≤D+6s 分别核首个有效实收整批，拒绝同批歧义，不挑后价。
  relay_probe.match、close_audit.sweep 完整十档，模拟回报加 50ms。普通股整百，
  科创 200+1，不够起买量单列。价格分、数量股。按成交分乘 59/9 得卖/买费（千万分之一元）。
  实际开仓量按原推算涨停价含买费锁定，单列整分向上取整与精确金额，真实价格带未核。
  matched_yuan 按已配对数量和均价计双端费用，双端一跳另扣每股 0.02 元。
  未证退出量、已知余量及备款分列。模拟收款不进可用现金。
- phase_run.commit 的不可变签收用于计划、报价、成交和重入。热区按订单、日件、原始页分开。
  每次只处理一个交易日，主要开销是网关等待。1 进程 1 线程，首日工程门保守按四倍常驻
  外推，600 秒目标，新增热区预算 1 GiB。原件只供获准的 join 和 ledger 原机复算。

## 调用顺序

在独立检出根目录调用 bash research/t0_index_alpha/exec/tail.sh STAGE REV [PINS...]。
先将固定 Git 对象的 tail_plan.py 导入独立热区。依次 build、register、precheck PLAN。
登记前复核日件、入口版本、交易保护、共享配置和资源，三步不查询。
gate PLAN 仅首日，check PLAN DAY0 只读复核。通过后 day1 至 day3 逐日传
PLAN ADMISSION 以及所有前日 DAY 摘要。verify PLAN DAY0 DAY1 DAY2 DAY3，
resume 在相同参数后追加 SUMMARY。均用文件 SHA256 外部锁定。

原机 plan.json 绑定 registration.json 和 YYYY-MM-DD.orders.json。每日目录 archive.json
绑定页签收，limits.json 只含独立事前字段，frames.json、receipts.json 只供申报冻结后读取。
以日期、原 idx、模式和 horizon 为键，limits.links 指回原索引与腿。daily.json 绑定上述四表。
未知终值、交收、库存及真实回款保留空。只外传无证券维度的 summary.json 和资源验收。
