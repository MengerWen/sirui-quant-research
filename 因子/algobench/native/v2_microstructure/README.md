# 沪深通用微结构探针

`v2_microstructure` 是独立的 C++20 库。每股每天创建一个 `Probe`，由现有沪深账本在因果位置调用 `push(event, after)`，最后用 `finish(cutoff)` 声明排他观察截止点。已有内存事件带可经 `replay(span, sink, begin, before, cutoff)` 走同一套计算。`Sink` 收到已闭合的桶、半程恢复与退出窗口。跨股调用可并发，每股仍按顺序推送，调用方持有并归并各股的输出。处理非法输入或回调异常后，调用方应丢弃该次回放和未签收输出。

## 标准化事件

CLI 接受一股一日的纯文本输入。空格和制表符均可作分隔符，支持空行和以 `#` 开头的注释。行情价使用全程一致的整数刻度，数量使用整数股，时间使用北京时间从午夜起算的毫秒。排序键为严格递增的 `(wall_ms, seq)`，`seq` 在同毫秒内来自适配器的因果顺序。两条事件不可共用同一键。

```text
START wall_ms bid_levels ask_levels
KIND wall_ms seq side maker_order_id price qty depth_before bid_levels ask_levels
STOP wall_ms
```

- `START` 的盘口是第一条事件之前的已知状态。之后每行附该事件的即时后态。`-` 表示已知空侧，各侧最多五档，买价降序、卖价升序，例如 `101:100,103:100`。同一股日的盘口投影档数应事先冻结。传入一个档位时，厚度就是 L1 深度。
- `T` 是已确认有方向且真实消耗可见挂单的主动成交。`B`／`S` 指被消耗挂单的一侧，主动方取反。`depth_before` 是成交前整档深度，即使该档已在五档视图之外也需要。逐笔输出使用该 maker 腿，成交股数按真实扣减传入。
- `A` 是真实进入公开账簿的残余订单，`D` 是同一原订单的实际撤销量。两者的 `depth_before` 均写 `0`。适配器须将同股日不同原订单映射为不同的正整数 ID，保持原始方向、价位与生命周期。
- `Q` 用于只更新已知报价状态，`side` 写 `-`，ID、价、量、`depth_before` 均写 `0`。它不归属任何新增挂单。生产适配器仍应分别推送可确认的 `A/D/T`，并以账本证明前后态及未见事件的覆盖。
- 连续事件使用 `[09:30, 11:30)` 和 `[13:00, 15:00)`。午休水位折叠至上午末，`STOP` 可在午休或收盘。`STOP` 声明此前输入完整，必定在最后一条事件之后。成交与日末状态正好位于边界时，适配器按其连续交易阶段和上述排他约定规范化。

```text
START 34200000 99:200 101:100,103:100
T 34200001 1 S 10 101 100 100 99:200 103:100
A 34200501 2 S 11 101 60 0 99:200 101:60,103:100
STOP 34210001
```

## 输出口径

每次确认成交创建一个同价、同侧的 cohort，并捕获成交前两侧可见档及被击档完整深度。新增挂单按最早仍有容量的 cohort 顺序归属。成交从原订单头部扣减，撤单从尾部扣减，先消耗同一笔订单的未归属尾部。撤单释放对应 cohort 的容量供未来新增使用，已承接股数持续占用原归属。订单已分给较早 cohort 的股数即使到期，也不会被计为年轻 cohort 的成交。内核只保存活跃 cohort、被归属的在手订单及当前窗口，无股日级订单缓存。

默认 1/3/5/10 秒桶从触发消息之后计起，末端排他。桶在截止时已闭合才输出 `alive/filled` 和三项 `R`，未闭合用 `censor=cutoff` 和 `recovery=null`。`t50_ms` 是首次过半的事件时间，可以为 `0`。到最大桶仍未过半为 `horizon`，提前结束为 `cutoff`。`best_entries`、`best_exits` 与 `best_returns` 单独记录报价变化。最初处于非最优档的第一次进入是初次到达。`quote_only_return` 表示曾重新回到最优档且该桶此前没有归属过真实新增。

退出使用同宽相邻的已闭合 `[开始, 结束)` 窗口，默认 30/60/300 秒，从 09:30 起按交易时钟对齐。每个方向的 `F` 累计真实主动成交即时带来的正向 `2 × 中间价` 变化。`D` 取窗口末端已知的对侧可见深度，按输入的可见档求和。`a_mid2` 为 `F` 之差。`b` 仅在前窗深度为正时提供，任一窗有该方向成交且缺有效双边中间价时，`a_mid2` 缺失。`interaction` 和 `control` 需要 `a_mid2` 与 `b` 同时有效。`control` 表示买流未衰竭或对侧未增厚，`refill_filled` 提供当前窗中仍在跟踪的实际补单承接量。冲击保留同时输出前窗开头至前窗末端、前窗开头至当前窗末端的方向化价格位移，前者为正时给出保留比例。卖侧用完全对称定义。

## 构建与冒烟

从仓库根目录在 WSL 运行，选一个独占的 ext4 目录。

```bash
source /opt/sirui-dev/env.sh
src="$PWD/因子/algobench/native/v2_microstructure"
build=/srv/builds/stage2c-replay
cmake -S "$src" -B "$build" -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_COMPILER="$SIRUI_GCC12_CXX" -DCMAKE_CXX_COMPILER_LAUNCHER=
cmake --build "$build" --parallel 4
env -i PATH= /usr/bin/ctest --test-dir "$build" --output-on-failure

# 沪深镜像合成流
/usr/bin/cmake -DPROBE_PATH="$build/stage2c_probe" -P "$src/smoke.cmake"

# 替换为已授权、已标准化的一股一日事件带
/usr/bin/cmake -DPROBE_PATH="$build/stage2c_probe" \
  -DSSE_TAPE=/path/to/sse.events -DSZSE_TAPE=/path/to/szse.events -P "$src/smoke.cmake"

# 需要完整事件级核对时，按行输出 JSONL
"$build/stage2c_probe" --replay sse /path/to/sse.events
```

代表日冒烟只读各市场的输入，验证解析与结果行数关系，输出有界摘要。完整 CLI 可使用 `-` 读标准输入。只在退出码为零且收到最后的 `summary` 行后签收输出。
