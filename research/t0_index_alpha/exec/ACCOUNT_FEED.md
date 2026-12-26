# 上午账户诊断的快照输入

## 函数级复用评核

- 复用 prior_session_reference.universe 绑定前日全名单和外部摘要。只接受四个工程日。
- 复用 reader.hpp 的 load_with_intervals、read_snapshot 和 ResearchGateway，保留从开盘起的事件前缀和原始实收。按事件时间截取决策附近数秒会漏掉迟到前序。
- 复用 Tape、assumed.signal 和 candidate。先检验每行时钟，再按同一实收时刻归批。首个合格时钟批次优先于盘口可用性检查。
- 对照 join 的 active.Book.wire 和 active.cpp，传原始整分与整股十档，由账户端执行限价、共享余量和结算。
- 复用 seal.digest、fingerprint 和 assumed.sign。分表绑定事前、事后输入，异常与取数统计单列。
- 双表联验复用 _signed、prior_session_reference.universe 和 _audit。主控锁定生成端版本、二进制和源码清单，读者版本由 reader_revision 单独核算。申报前只校验签收和名单，行情内容在 read_pre、read_post 各自消费时验签。

## 契约与时钟

实验 `agreement_flow_account_am_v1` 只允许 2024-09-25、26、27、30。以同机独立核准的前日名单文件为输入，五字段、文件名及日期映射遵循 PRIOR.md。前日可知为研究假设。采集身份、全流覆盖、计算完成、历史可用、停牌、交割和可卖状态均未证明。official 只描述交易所事件时刻的来源字段。真实交易资格始终关闭。

一次查询流程只投影单日 l2.snapshot，逐页取事件时刻 E 在北京时间 [09:30:00,11:20:06) 的原始快照。对两个决策 D，合法收包均须 E<R≤D+6 秒，所以上界可开区间。恰在 11:20:06 收到且 E 早 1 纳秒的帧必须保留。前序的 E 可以早到开盘，不能只截取最后 15 秒。原始异常数只代表所读前缀。合成模式同时跑全输入和前缀，逐行比对。

每个 D 的 C=D−1 秒。事前参考取截至 C 的最后一个合格时钟批次。09:35:05 由 (C−15 秒,C] 和前序计算，双向十档金额偏向与 15 秒方向流同向时取较小绝对值，买正卖负。neutral 为零，缺证时 strength 和 window_sha256 为 None。11:20:00 只提取参考盘口，两个信号字段始终为 None。缺方向仍可保留合法参考盘口。

缺钟、跨段、R≤E 在同 R 归批之前隔离，audit 单独统计。严格证据保留原始计数和时钟拒绝记录。事后取第一个 R 在 [D+3 秒,D+6 秒] 且 D<E<R 的批次。批内多条满足时钟条件的输入一律 same_r，包括完全重复。首批不合法时返回明确原因及空列表，不向后找价。无总量、非整数单位、超范围量价、总量不足及档位逆序不能构成合法盘口。合法空档 [0,0] 保留，账户扫单不得穿越空档。使用 e7e23092c85a52e4324b31413f9e05bdeb5a7e25 复核原有独立探针日片，本入口使用独立根目录。

## 读取和验签

每个 ROOT/YYYY-MM-DD 下保存原名单副本、request.json、pre 和 post 各自的 jsonl.gz 与清单、audit.json 及 summary.json。主控在导出时独立保存输出的 pre_sha256、post_sha256、audit_sha256 和 summary_sha256。消费者仅使用外部核准的清单 SHA。清单分别绑定版本、二进制、源码、名单、行数、原生流和压缩字节。每日两表都是按 decision_ns、code 升序的完整名册，唯一键为 date、exchange、code、decision_ns。完整重入逐表校验，不再取数。签收中断只允许同版本同输入接续，已有表字节漂移即停止。

联合账户从主控外部签收件读取 expected，解析 JSON 时用 prior_session_reference.unique 拒绝重复字段。八个必填字段为 summary、pre、post、roster、git、binary、sources、mode。前四项分别为总清单、事前清单、事后清单、整份原名册的 SHA256。binary 为生成程序摘要，sources 为生成时的十二文件名到摘要的映射。snapshot 的 git 为完整生成提交，synthetic 的 git 为 null。历史四日快照生成提交为 98100f04a04cf82f8f4f01ae9d3cea4c501a68d9。

初次进入和复用账户断点前都调用 verify_pair。将返回的 reader_sha256 及外部 expected 绑定到账户断点。生成端和读取端版本分别核算。核验只读签收元数据、名册及压缩文件长度，内容摘要在各自迭代器首次消费时核对。单独调用读表函数无法证明账户模式或外部来源。证券日期合法性及持仓覆盖由账户端在排名前另验。

```python
from itertools import islice
from research.t0_index_alpha.exec.account_feed import DECISIONS, read_pre, read_post, verify_pair

expected = approved_days[day]
if expected["mode"] != ("synthetic" if synthetic else "snapshot") or expected["roster"] != account_roster_sha:
    raise ValueError("账户输入身份不一致")
receipt = verify_pair(root, day, expected)
pre = read_pre(root, day, expected["pre"])
post = None
for d in DECISIONS:
    block = list(islice(pre, roster_count))
    assert len(block) == roster_count and all(x["decision_ns"] == d for x in block)
    frozen = freeze(d, block)
    if post is None:
        post = read_post(root, day, expected["post"])
    replies = list(islice(post, roster_count))
    assert len(replies) == roster_count and all(x["decision_ns"] == d for x in replies)
    execute(frozen, replies)
assert next(pre, None) is None and next(post, None) is None
```

roster_count 来自独立签收名册。freeze 和 execute 为账户端回调。每次仅交付本时点的一块，禁止提前读后时点或按事后结果删股。事前行含 reason、strength、window_sha256、book，事后行含 reason、books（零或一帧）。盘口可用 `Book(row["date"], row["exchange"], row["code"], **book)` 接到 join。时钟为北京日内整数纳秒，asks 和 bids 各十档，每档为整数价分和股数，ask_total 与 bid_total 为股数。

## 复验

Linux 合成验证在独立树根目录运行。TMPDIR 指向该树专属空目录。若另有以 join@d6c58de1d 的 active.cpp 和本树 exec 头文件编译的可执行文件，将绝对路径赋给 JOIN_ACTIVE_BINARY 可追加原生接口联验。

```bash
src=research/t0_index_alpha/exec
bash "$src/build_feed.sh" "$TMPDIR"
python3 -B "$src/test_pair.py"
python3 -B "$src/test_account_feed.py"
python3 -B "$src/test_account_feed.py" --capacity
```

后续机位另行获准后，在同机固定版本 guard 内执行单日入口。ROOT 用专属新目录，PIN 来自外部名册签收，禁止在输入文件上自算自签。

```bash
python -B "$src/account_feed.py" --day "$DAY" --roster "$ROSTER" \
  --roster-sha256 "$PIN" --root "$ROOT" --binary "$WORK/account_feed"
```

单路网关，四线程解析，单页上限 64 MiB 或 100 万行，每股至多 32000 帧，每日最多 8192 股。每表最多 16384 行，每行含换行至多 2048 字节，未压缩上限 32 MiB。内存按单日证券数线性增长，正式测量以原机 guard 为准。
