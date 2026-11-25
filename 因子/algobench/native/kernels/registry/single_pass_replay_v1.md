# 深市开盘单遍盘口回放 v1

冻结对照为 `e703e65997c93d6840df466c9d79a8c1146893cf`。切片覆盖每股深市开盘因子计算。日级生产耗时和真实股票规模由后续外环测量。

## 接入与复用

| 入口 | 复用方式 |
| --- | --- |
| `make_replay_plan`、`OpeningReplay::apply_next` | 保留订单分类、释放顺序、交易校验与有序消息契约。计划分类和正式可观察盘口仍各做各自的因果扫描。 |
| `prepare_opening_prestate` | 从一次正式回放记录两侧最佳价和数量列。下标 (i) 是消息 (i) 前，(i+1) 是消息 (i) 后。保留既有可观察冲击轴及成交方向。按需记录非成交腿 FIFO 和可观察委托前五档。 |
| `opening_scored_orders`、`encode_scored_orders` | 独立评分内部创建盘口记录。四来源页创建一份，交给撤单生命周期、候选准备、冲击、BBO、模板、主动单、F40、上下文、窗口状态和深度。单独调用原入口可省略共享参数。 |
| 深度与 FIFO | 买档降序、卖档升序，零数量删除档位。头两档、前五档和两侧总量沿用原口径。FIFO 沿用两级 Fenwick 树。新增委托的前方数量等于更优档与本档存量，合并为一次前缀查询。 |

盘口档位保存在紧凑有序数组中。查询在多数档位走二分，增删会平移后续档位。真实重股的档位宽度和长尾资源占用仍待外环核对。

原有五个节点哈希容器均已移除。`load_orders` 以开地址表保存订单 ID 到稠密 slot 的索引，并继续拒绝重复和未知 ID。链的 `owner` 复用该索引并核对入样状态，`chains` 通过组件根的数组位置定位。逐单评分和用途请求各以 slot 到输出行的数组替换 `by_id`。订单 ID 可以稀疏且相对消息序号乱序。

## 本地验收

基线和新版分别构建为符号隔离的共享库，在一个进程中逐字段比较。五组合成股票日共 62,752 条消息、31,552 笔委托、31,200 条逐单评分记录。累计比较 33,208,266 个字段，10,098,454 个浮点字段逐 64 位位型一致，包含 NaN 和符号零。验证覆盖多档扫单、限价/市价/本方最优、即时撤单、部分成交后撤单、FIFO、重复与未知 ID 拒绝、2,400 条手工链路径、4,800 条 F40 匹配、3,106 条 BBO 匹配和 826,812 条模板分配。另核对深度、窗口状态、冲击及四来源入口使用的归约结果。一组启用并行 F40。计时字段只用于测速。

GCC 14.2.0 在 `SiruiGuardA3Local` 上编译，使用 `-O3 -std=c++20 -fno-fast-math -ffp-contract=off`，启用 `SZSE344_OPENING_CANDIDATES`、`SZSE344_F40_MATCHING`、`SZSE344_DEPTH_SVML` 和 `SZSE344_OPENING_PHASE`。现有 Arrow、OpenBLAS 为 glibc 构建，因此使用本地 glibc 头和 Debian 链接环境，产物在 Alpine WSL 下通过工作树内的 glibc 加载器复跑。GCC 12 头文件副本只调整两处模板约束的等价表达式，链接补足 GCC 14 的异常终止入口。SVML、LSAP、OpenBLAS 参与两版实质计算。程序在 `PATH=/nonexistent` 下运行，依赖检查无 `libpython`。完整 `page_core` 链接通过，四来源读回 7 张子表，Arrow IPC 为 36,312 字节。

## 同进程测速

非匹配回放链从 `make_replay_plan` 计起，包含生命周期、候选准备、前态、主动单、深度、窗口状态和链归约。完整评分单独计入 `opening_scored_orders`，其输入计划已建。首轮用 GCC 12 测得非匹配回放链在两档负载分别缩短 27.1% 和 27.0%。第二轮分列保存最佳价和数量、将 FIFO 合为单前缀查询，并按已知订单数预留候选和评分数组。

第二轮用 GCC 14 产物在 WSL 单核绑核。同一进程按旧、新、新、旧执行九组，每版每档取 18 次中位数。单位为毫秒。

| 合成股票日 | 非匹配回放链 | 完整逐单评分 |
| --- | --- | --- |
| 6,726 条消息 | 3.039 → 1.921（缩短 36.8%） | 12.813 → 11.809（缩短 7.8%） |
| 41,676 条消息 | 23.480 → 16.980（缩短 27.7%） | 124.374 → 120.871（缩短 2.8%） |

两档的非匹配回放链均通过 25% 硬门，距 45% 目标还有 8.2 和 17.3 个百分点。完整逐单评分仍包含 F40、BBO、重报和模板匹配。两档分别计时，日级全池时限留待实测。

## 复测

测试驱动和合成输入生成器位于 [szse344_cpp/tests](../../../experiments/szse344_cpp/tests)。从工作树根生成基线源码包，复用 `.local-build/frozen-deps` 的 SVML、LSAP、Arrow、PocketFFT、OpenBLAS 和 OpenSSL 开发头。计时需在独立 CPU 核上运行。

```powershell
git archive --format=tar --output=.local-build/s2a-baseline.tar e703e6599 因子/algobench/experiments/szse344_cpp 因子/algobench/native
wsl -d SiruiGuardA3Local -- /bin/sh -c 'export S2A_PLATFORM=gcc14 S2A_PAGE_DIR=page-gcc14 S2A_COMPILE_ONLY=1 S2A_CXX=./.local-build/s2a-gcc14.sh; /bin/sh .local-build/s2a-build.sh old new && /bin/sh .local-build/s2a-page.sh'
wsl -d SiruiGuardA3Systemd -- /bin/sh -c 'export S2A_PLATFORM=gcc14 S2A_PAGE_DIR=page-gcc14 OPENBLAS_NUM_THREADS=1; /bin/sh .local-build/s2a-build.sh old new && /bin/sh .local-build/s2a-page.sh && /bin/sh .local-build/s2a-run.sh gcc14 9'
wsl -d SiruiGuardA3Local -- /bin/sh .local-build/s2a-run.sh gcc14 0
wsl -d SiruiGuardA3Local -- /bin/sh .local-build/s2a-page-alpine.sh
```

主任务交接保留 `.local-build/` 的编译脚本、冻结依赖、原始计时、位型对账和四来源运行日志。合入前复查该目录的引用和证据。源码及测试驱动以本提交为保留源。
