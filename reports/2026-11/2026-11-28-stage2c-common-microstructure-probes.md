# Stage 2-C 沪深通用微结构探针工程验收

基于 `3f10d92d9e3533fbeeae603e73af2171f50e5f74`，在独立目录实现盘口补单韧性和主动退出探针。交付分支为 `origin/t3/stage2c-common-microstructure-probes`。两个定义均已完成本地离线工程验收。真实行情覆盖、候选入池和账户回放仍待验收。Windows 的测试入口调用 WSL 原生二进制。服务器同步与业务运行未启动。

## 接口与复用

| 入口或文件 | 合同 |
| --- | --- |
| `probes.hpp`、`probes.cpp` | 每股日 `Probe::push` 与 `replay(span)` 共用状态机。适配器提供盘口前缀状态、每事件后态、被动订单身份与整档成交前深度。两组探针共享交易时钟，使用同一整数事件口径。 |
| `CMakeLists.txt`、`cli.cpp` | 自有 CMake 构建共享库和原生 `stage2c_probe`。CLI 逐行读取标准化事件带，输出 JSONL 或常量大小的摘要。 |
| `smoke.cmake`、`README.md` | 双市镜像合成冒烟与代表日标准事件带入口，记录文件格式、边界和部署调用方式。 |
| `fixture.hpp`、`probes_test.cpp`、`benchmark.cpp`、`test_smoke.py` | 合成参考、原生正确性测试、无 I/O 的单遍基准及 Windows 黑盒轻测试。 |

- 沪市 `sse_order_ledger.cpp` 的 `Book::checkpoint` 与 `top_depth` 已提供公开账本的可见档和深度，`fifo_prestate` 使用已归一的订单身份。深市 `OpeningReplay::apply_next` 和 `depth` 提供有序回放后的盘口，`visit_opening_impacts` 使用同一事件轴。接入时由两边的账本提供这些事实，公共探针只消费规范事件，因此库能独立编译。
- 现有 `causal_window_v1` 为已物化范围提供时间、序号双截断，既有冲击模块消费完整窗口磁带并计算多路强度。这里复用因果边界与账本口径，用固定期限队列和短窗累积在线输出，避免为每次冲击回扫。新增代码集中在独立模块，`.cpp/.hpp` 净增 1,335 行，`.py` 净增 86 行。Python 仅供用户指定的 Windows pytest 桥接与原生 CLI 断言。
- 补单以成交从被动侧实际扣减为起点，记录该档整数深度及前状态的双方最多五档。补单份额按同价队列分给最早有容量的 cohort；同一股只归属一次。撤单释放对应容量，较早归属即使到期也不会把旧订单头部股数记到较晚 cohort。报价回归独立计数。收录 1/3/5/10 秒桶和事件级首次过半时间，区分观察截止和完整期限。
- 退出窗口 30/60/300 秒，使用已闭合的相邻等长窗。F 累计该方向主动成交造成的即时正向双倍中间价变化，D 取窗口末端的对侧固定档可见深度。两侧均保留 A、B、退出交互、对照标记、实际补单成交及此前冲击保留。午休不增加交易时间，恰落在窗口末端的事件归入后窗。

## 最终离线检查

WSL `SiruiGuardA3Systemd`，共享 `/opt/sirui-dev/env.sh`，独占 ext4 热区。Release 使用 `-O3 -march=x86-64 -mtune=generic -fno-fast-math -ffp-contract=off`，关闭 IPO、LTO、PGO。CTest 使用 `env -i PATH= /usr/bin/ctest`。

| 检查 | GCC 12.2.0 | GCC 15.2.0 |
| --- | ---: | ---: |
| 空 `PATH` CTest | 10/10 | 10/10 |
| `ldd -r` 检查 ELF 数 | 4 | 4 |
| `libpython`／缺库／未解析符号 | 0 / 0 / 0 | 0 / 0 / 0 |
| `objdump` 对象／反汇编符号 | 4 / 107 | 4 / 107 |
| `zmm`／FMA/FMS 指令命中 | 0 / 0 | 0 / 0 |
| 100 万事件墙钟中位数，3 次 | 0.404074 秒 | 0.369832 秒 |
| 100 万事件 CPU 中位数，3 次 | 0.404036 秒 | 0.369772 秒 |
| 单核吞吐中位数 | 247.48 万事件/秒 | 270.39 万事件/秒 |
| 进程峰值 RSS | 5,376 KiB | 5,376 KiB |

原生合同覆盖价格镜像的买卖对称、同价多 cohort 的 FIFO、取消释放容量、旧归属到期后的成交、报价回归、零成交、缺失中间价、同钟顺序、截止点右删失、午休衔接及未来扰动。48 股串行批量与 4 线程增量推送顺序、离散值和双精度位模式一致。沪深各市场合成 CLI 输出在两编译器间逐字节一致。按代表日文件入口回放合成标准化带，两编译器上沪深各返回 5 事件、3 批次、12 桶和 1 退出行。

Windows `scripts/run_windows_pytest.py` 实际启动独立控制台，4/4 通过，退出码为 0，无超时。测试覆盖沪深标准带与内部合成输出相等、摘要模式、顺序拒绝和零成交。日志与原生验收原始数据位于 `D:/MG/_TaskRuntime/sirui/active/stage2c-common-probes/`，分别为 `pytest.log`、`pytest.log.json`、`native-acceptance.txt`。

微基准从进程内生成 100 万条有序事件，同时推送并归约输出，含 `finish`。每轮创建 50 万 cohort、输出 200 万桶和 49 退出行，两编译器摘要指纹均为 `10950612401991953856`。场景主要压同价 FIFO，峰值 5,000 个活跃 cohort、1 个跟踪订单和 2 段归属。耗时包含事件生成和状态归约，研究全池、真实订单并发尾部和行情读取的成本本次没有测量。两套工具链热区共 1,492 KiB，验收数据回读后已删除并核对目录消失。

## 双市冒烟

按 [模块入口说明](../../因子/algobench/native/v2_microstructure/README.md) 重建独立目标。

```bash
src="$PWD/因子/algobench/native/v2_microstructure"
build=/srv/builds/stage2c-replay
/usr/bin/cmake -DPROBE_PATH="$build/stage2c_probe" -P "$src/smoke.cmake"
/usr/bin/cmake -DPROBE_PATH="$build/stage2c_probe" \
  -DSSE_TAPE=/path/to/sse.events -DSZSE_TAPE=/path/to/szse.events -P "$src/smoke.cmake"
```

第二条命令接收已授权、已规范化的一股一日事件带。要核对回放详情，可使用 `stage2c_probe --replay sse /path/to/sse.events`，深市提供 `szse`。收据以退出码为零和末行 `summary` 为准。
