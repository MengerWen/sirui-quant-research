# 沪深日内增量因子日切入口

## 函数复用与字段依据

- 复用 t0_wave3_joint_oof.data_loader 的 LargeObjectNativeS3 与 LocalMirrorNativeS3，以及 t0_track_b.snap_v4_l2_v3_runner 的四个固定前缀。load_market_panel_compact 会读取退出、收益和成交代理，名单入口只投影允许的事前字段。t0_index_alpha/exec/gate.load 提供按日、交易所、代码、纳秒、槽和触发类型配对的参考。复用 DevSealedCatalog.read_parquet_bytes 并在解码前额外核对日期统计和 ABI。
- 复用 t0_track_b.panel_v4_schema 的两套二进制转换与无损编码构造合成输入。test_snap_v4_l2_v3.py 覆盖 112 列快照、12 列逐笔、空槽及 302 代码段。沿用 panel.hpp 的 18 格和向后槽号，完整保留动态事件。
- lv2_snapshot_workspace/native/t0_stage0/panel.cpp 的 extract_stock_panel_impl 按 max(E,R) 收集快照，保留事前十档买卖金额与 15 秒方向流量。state_flags 只取有效盘口、ST 和停牌三位。cutoff_l2.cpp 的 extract_stock_l2_windows 过滤迟到、缺实收的记录。深市按秒、价格、方向聚合限价委托，沪市从成交重构主动母单。沪市附加 300 毫秒无法证明独立实收。
- 两种最大可用时间都是实收上界。快照的上界还可能包含竞价与 ETF。缺逐帧股数或分源历史，无法直接使用 sources.features 的三点恢复或行业 ETF 映射。以单独名字计算事前十档金额偏向与短时方向流量的共振，深市另报与大单净买比的共振。缺证保留空值。旧预测仅供独立诊断。
- 用 algobench.ml.artifacts.atomic_write_bytes 按日先发布分片再发布签收。单进程单分区，NumPy 列运算与 Arrow 原生编解码，内存随单日行数及压缩包大小变化，速度和内存待同参上机。机内临时分片供模型读取，逐日记录字节数，签收后按主控保留期复核。

## 启动与复现

在研究仓根目录使用项目 Python 环境。以下为受监控任务内的业务命令。门样本固定为 2024-10-08、2025-05-19、2025-09-30，两市逐日处理。工作目录和执行回执目录由主控指定。日切输出限留机内。

```sh
export PYTHONPATH="$PWD:$PWD/因子/algobench/src:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python -B -m research.t0_index_alpha.factor.run_adapter --out "$work" --exec-root "$exec_root"
```

- wenjie 入口固定核验原三日六片 summary.json、逐片签收及 CSV 哈希。--calendar 和无凭证运行仅用于本机镜像测试。
- --exec-root 指向 exec/gate.py 的 engineering 分区目录。每个 YYYY-MM-DD-交易所.csv 及同名 JSON 绑定当天双源 SHA、日期、市场、规格和文件摘要。只解析事前列，不读模拟成交字段。缺少某日签收时严格模式报错。额外锚点及 14:55 后的执行事件不属于 v4 面板，不外推信号。
- 同目录同参重入会核对源、代码、实收凭证和分片哈希。无签收的分片可重算。默认输出按交易日和交易所划分 Parquet、同名 JSON 及 summary.json。逐日分板块和方向报告覆盖。缺证计数按双向行分别计，原因可重叠。输入代码全集由已签收面板提供，检查每只股票 18 个固定槽和动态事件双源同键，无法发现两源同时漏掉的整只股票。
- Windows 在 README.md 的测试命令中加入 "$f/test_adapter.py"。随后用下列合成镜像运行，原生数据库与 S3 均不参与。

```powershell
$i = "$v/tmp/test_verified_execution_gate0"
& $py -B -m research.t0_index_alpha.factor.run_adapter --mirror "$i/mirror" --exec-root "$i/execution" --out "$v/cli"
```

## 字段与下游

1. adapter.candidates 返回原面板全部事件的 buy、sell 双向记录。保留代码、板块、触发类型和槽。09:35 格用 open，其他时点用 v4_槽号_触发位，配合 decision_ns 唯一定位。
2. depth_bias 为事前十档买卖金额差除以总额。x_depth_flow 与 snap_flow_signed_15s 同向时取两者绝对值较小者并保留方向，反向时为零。任一缺失均置空。strength 买先取原值，卖先取相反数。candidate 只要求强度为正，强弱按连续值交给下游比较，不在小样本挑阈值。
3. observed_received_ns 仅记录执行侧当时所见盘口实收。clock_match 要求同事件、同连续时段、双端一档价一致、事件早于实收、实收等于面板最大可用时刻，且已观察记录无同 R 冲突。clock_status 区分缺帧、同 R 异帧、时钟不一致、价格不一致和匹配。单帧无法证明全部输入，source_received_ns 留空，timely_proven 和 request 为假。分片用于诊断。
4. x_depth_parent 用相同算法对照深市大单净买比，仅供诊断。沪市原值仅进 l2_diagnostic。parent_available_ns 为组合可用上界，l2_available_upper_ns 仅对逐笔源。两者都不能充当逐笔独立实收。缺失的原始股数恢复、撤单存活和行业传导不推断为零。
5. adapter.model_view(frame, w1=None) 返回模型需要的键、板块、实收、可用时钟和 x_depth_flow。无逐输入实收时该列置空。可选按同键拼接首轮 features 结果，得到 x_recovery 和 x_sector_bp。对全部输入取最晚可用与实收。模型侧另按同键附加事前 sigma_bp、其时钟、成熟标签和折记录。无需旧 B0、D4b。主控以正式源哈希与尝试身份调用 record 登记统计试验，工程测试不新增研究计数。

## 三日工程签收

- run_adapter.load 复用 LargeObjectNativeS3 的签名请求和重连、LocalMirrorNativeS3 的路径检查。原 get_large 无法在下载前确认页尾。原生请求通过 If-Match 绑定 HEAD 的 ETag，在读取响应体前核对 206、Content-Range、长度及 ETag。镜像用固定版本检查与 seek。两源均先读末 8 字节和精确元数据区间，核对单日行组、市场、ABI、身份及版本，再读数据。用 DevSealedCatalog 二次核对。
- exec/gate.py 的签收摘要绑定六个对象对和 CSV。核对全文件哈希时只做字节校验。解析仅投影同一决策之前的时间和一档价格。exec/main.cpp 只输出每个决策所见的一帧，不能证明同一 R 下帧唯一或全部流量输入的独立时钟。匹配只供工程诊断。
- 三日目标覆盖两个市场、18 个固定时刻和全部面板动态事件。热区按单分区处理，预留 2 GiB 分片和临时输出，守卫上限 100 GiB，包含热区按 85 GiB 准入。原件和输出均留在 wenjie，供模型及执行线审计。签收后按波次 14 日复核。缺签名、数据变化、越界、重复键或守卫异常停止。
