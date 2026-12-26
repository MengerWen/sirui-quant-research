# 前日证券名册原机验收

## 函数级复用评核

- capacity 的 close_pages.CONTRACTS 覆盖行情和复权表，未提供 instrument_daily。已有签收件不能证明完整证券名册。仅补取 2024-09-24、25、26、27 两市的 instrument_daily 单日分区。
- 复用 reference.freeze、fetch_master、reference 和 frozen。前两者调用 algobench.anchors.l1_io 的 fetch_l1_day 和 read_l1_day_page，每次单市场单日、串行范围分页、最多四解析线程。上市区间决定是否纳入，状态不筛选。名册保持原五字段，来源含同批提取时间。回读再从来源重新构造并核对。
- reference.main 与 reference_day.sh 绑定 wangly，保持不变。wenjie 独立入口限指定账户、检出、日期和租期，使用相同 run_guarded.py 默认重任务锁和 16 核、100G、零交换配额，单次限时 160 秒。只调用名册路径。复用 gate.publish 和 ledger.sha 封存小型 JSON 回执，无需重算内核。
- 核验入口只读已签收批次，先校验外部固定的回执摘要，再校验来源与名单。对原有序代码数组直接按 UTF-8 紧凑 JSON 计算 SHA-256，无换行、不重排。与主控 base-w6-verified.json 的分板计数相减，差异只报告。计数一致不能证明成员相同。盘前已知仅作研究假设。

## 复验

在授权租期内，加载正式检出的 scripts/server-env.sh，进入 /tmp/wenjie-t0ia-base-w7/repo，使用唯一守护标识。

```bash
entry=research/t0_index_alpha/base/wenjie_roster.sh
rev=$(git rev-parse HEAD)
bash "$entry" build "$rev" a
# 用首次签收输出的 receipt_sha256 固定 receipt_pin
bash "$entry" verify "$rev" a "$receipt_pin"
```

原机工作区的 reference-加提交前十二位目录包含 receipt.json、roster.json、universe/ 和 anchors/raw/reference/。仅回传匿名汇总及摘要。正式资格始终关闭，严禁以回执代替独立历史盘前凭证。
