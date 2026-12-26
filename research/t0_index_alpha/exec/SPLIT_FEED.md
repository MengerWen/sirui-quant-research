# 上午双表的独立信号与盘口资格

`split_feed` 是可选的 `am-reference-v2` 读写接口。原 `account_feed` 仍按原格式生成、验签和读取。只用于四个工程日的历史诊断。采集覆盖、计算完成时间、停牌状态和可卖库存仍未获证，交易资格关闭。

## 复用与来源边界

- `account_feed.verify_pair` 先核外部八字段签收、请求、名册及两个表的元数据。真实模式只接受 `98100f04a04cf82f8f4f01ae9d3cea4c501a68d9`、核准的原机二进制和十二文件指纹。合成模式独立核对源文件指纹。单独一个非空字典、来源未核的流和其他生成实现均不能证明同刻唯一性。
- 该生成版的 `Tape::Receipt::status(0)` 对同一实收时刻的多条合格事件一律拒绝，包括完全重复。`reference` 只看截至 C 的最后合格时钟批次，拒绝事件时间倒退、不合法总量和交叉报价，不回退。只有独立投影成功才写非空 book。`project` 随后可能用窗口错误覆盖 reason，但保留已写的 book。
- 因此，已核版本的非空 book 能无损恢复最后批次的盘口资格和原有十档。不能由此还原冲突发生位置或丢失的输入。唯一性限于同连续时段且 E < R 的合格事件，原始异常时钟仍见签收审计。早盘空 book 一律 `unproven`，不从窗口错误猜测盘口拒因。11:20 只取参考盘口，空时沿用原拒因。
- `account_feed.read_pre` 与 `_validate_book` 复核时钟、整分整股、十档顺序、总量、交叉和官方来源标记。保留合法空档，下游扫单不得越过空档。`read_post` 直接引用原签收及原首批候选。新增事前流与原流逐行对读，沿用 `assumed.sign` 最后发布摘要，重入不重取。单日两时点、每股一行，常驻内存随单日压缩字节和名册增长。

## 联验顺序

调用者独立核准 `expected`、模式、名册和 `max_age_ns`。年龄从 D 起算，必须是大于一秒的整数纳秒，无默认阈值。两个时钟都须在 [D−max_age_ns, C] 内，C=D−1秒且 E<R。合成测试用三秒检验边界，未标定实证参数。

```python
from research.t0_index_alpha.exec import split_feed as split

args = source_root, day, expected, separate_root
policy = dict(mode=mode, max_age_ns=max_age_ns)
written = split.export_day(*args, **policy)
# 主控独立核签并保存 written["summary_sha256"]，读者只用外部锁定值。
signed = (*args, approved_summary_sha256)
split.verify_pair(*signed, **policy)
pre = split.read_pre(*signed, **policy)
post = split.read_post(*signed, **policy)
```

输出目录独立于原件。新版清单绑定原外部凭证、读者与投影源码、年龄策略、新事前压缩字节及原事后清单。只在事后迭代时验证事后载荷。两流均按原始全名单逐时点消费并耗尽。每一时点先验齐原键，再按日期有效码筛选，冻结申请后再推进对应事后块。

- 事前行移除混用的 `reason`。开仓排名只接受 `signal_reason == "ok"`，仍需核方向、对应侧盘口及账户约束。中性和异常均不开放信号。11:20 为 `not_applicable`。
- 修复或退出只按实际委托方向核 `book_reason` 和 `buy_book_reason`（卖一）或 `sell_book_reason`（买一），两项均为 `ok` 才可交账户进一步判定。单侧无报价仅拒绝该侧。两侧都为空、过期或不可证时清空 book。不能把信号错误传回盘口过滤器。
- 后续在原机按日期、市场、代码、决策时刻和持仓腿对照原修复未申请项。保留原资金、可卖、手数和限价规则，分开记录窗口拒因、盘口拒因、可修复股数及实际申请。未申请总股数不能直接归为误拒。

## 本机复验

在独立树根目录的 Linux 环境运行。测试夹具直接包含原投影实现，使用合成收包，不调用行情网关。

```bash
src=research/t0_index_alpha/exec
export TMPDIR="$PWD/.exec-test/split-local" PYTHONPATH="$PWD/$src"
mkdir -p "$TMPDIR"
g++ -O2 -std=c++20 -pthread -Ilv2_snapshot_workspace/native -DACCOUNT_FIXTURE "$src/account_feed.cpp" -l:libcrypto.so.3 -o "$TMPDIR/feed_fixture"
g++ -O2 -std=c++20 -pthread -Ilv2_snapshot_workspace/native "$src/test_split.cpp" -l:libcrypto.so.3 -o "$TMPDIR/test_split"
python3 -B -m unittest -v test_split_feed test_pair
```
