# T5 现货账本

目标是接续签收的 1A 及 W1 原账，分开验证方向报价门、补卖、入场窗对齐及事前成交额上限。日期固定为 2024-07-01 至 2026-10-30 的 566 个签收交易日。

## 复用与容量

| 已验入口 | 复用方式 |
| --- | --- |
| 1A `read_day` / `prepare_t0` / `prepare_baskets` | 使用原 52 字段投影、两条已签到期窗、滞后高流动池和指数有效日成分。扩展带 SHA-256 的正量、空边及同窗分钟数据。 |
| 1A `Book::fill` / `rebalance` / `signal` / `exit_due` / `same_day_exit` / `mark` | 通过明确的模式位扩展原生路径，继续使用现金、T+1 旧股、公司行动、手续费、限量、持仓估值和日损益对账。 |
| 1A `prepare_w1_exits.py` / `prepare_baskets.py` | 前者的原 Arrow 读取仅增加必要列与窗，单次验证并读取分钟输入。后者原样执行。成交、滚动中位数、收益、置信区间在 C++ 计算。 |
| W1 固定网格、1A 签收日账 | W1 固定网格比较逐日和分段 CSV SHA-256，1A 网格逐字节比较未压缩日账。 |

1A 78 户在八工位的完整原生入口曾实测 19.44 秒、峰值约 865 MiB。此次同一数据在内存共享，每账户逐日串行，账户间最多 16 工位。Arrow 输入逐日解码，单日写入原窗口以及小侧车，临时预算 2 GiB，最终只保留摘要、报告和回执。

## 本机复现

在签收材料可读的工作树运行，工作目录选用 D 盘尚不存在的临时目录。

    $entry = '因子/algobench/native/t5_clean_ledger/run.ps1'
    & $entry -Work 'D:/DevCache/tmp/sirui/t5-20261204'

输出包括原生计算的 `clean.json`、逐日账 `clean.csv`、回归 `parity.json` 和限额计时 `*.resource`。
生成的 WSL2 ELF 文件是 `<Work>/t5-ledger`，由已签 1A 源码、仓库内补丁与头文件重建。
原生程序限制交易日历和证券键，交易额回放使用 566 日签收本机缓存。Arrow 适配、旧账验签和报告格式化使用本机 Python。

执行模式是四个独立位的全因子组合。位 1 为方向门，2 为签收窗补卖，4 为入场容量与 09:35–09:36 报价窗对齐，8 为截至 T−1 的同窗 20 日中位数和未到账卖款隔离。掩码 0 的 95/5 零利率用于原账回归，掩码 15 为全纠偏。满仓指数和 95/5 被动作为每一组的同日比较口径。

## 接入新预测

每个变体分别提供上午、收盘两个 Parquet，必填 `date,code,score`。代码是六位深市代码，日期必须覆盖全部 566 日，日股键唯一。Null 分数留缺，既有沪市预测保持冻结。也可直接传递 `-Scores`，读取无标题的文本行 `YYYY-MM-DD 000001 morning|close score`。两个通道每天至少有一个有限分数。输入由调用方验签，入口核对日期及键。

    & $entry -Work 'D:/DevCache/tmp/sirui/t5-t2-raw' -MorningParquet <raw-morning> -CloseParquet <raw-close>

用另外两个独立工作目录分别传残差、残差加推理中性化分数。每次只运行全纠偏下的 16 个主动组合及同利率被动参照。取各临时目录的 `clean.json` 与冻结 G2 的同名账户和区间配对。报告格式入口可接受这三份结果：

    python -I -B -X utf8 '因子/algobench/native/t5_clean_ledger/report.py' <G2-Work> <报告目录> <Runtime> raw=<clean.json> residual=<clean.json> neutral=<clean.json>
