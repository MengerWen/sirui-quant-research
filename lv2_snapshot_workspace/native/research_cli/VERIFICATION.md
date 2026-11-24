# C3 本地核验记录

冻结 Python 参考提交为 `f9a2335dadce1fccc28468ba7ad60ab28b92233a`。在 Windows x64 使用 MSVC 19.29.30159、Arrow C++ 24.0 和 yaml-cpp。冻结参考在独立 Python 3 环境读取同一输入。原生进程在另设的 PATH 下启动，包含 Windows System32 与三处 C++ DLL 目录。`where.exe python python3 py` 退出码为 1，标准输出为空。

## 编译命令

```powershell
cmake -S lv2_snapshot_workspace/native/research_cli -B .local-build/research -G 'Visual Studio 16 2019' -A x64 -DSIRUI_ARROW_ROOT=D:/miniconda/Lib/site-packages/pyarrow
cmake -S 因子/factor_lab/native -B .local-build/factor -G 'Visual Studio 16 2019' -A x64 -DSIRUI_ARROW_ROOT=D:/miniconda/Lib/site-packages/pyarrow -DCMAKE_PREFIX_PATH=D:/MG/anaconda3/Library
cmake --build .local-build/research --config Release --parallel 2
cmake --build .local-build/factor --config Release --parallel 2
```

两个构建命令分别生成下表的五个研究二进制和两个因子二进制。构建和测试的 `TMP`、`TEMP` 均位于本 worktree 的 `.local-build/` 中。

## 二进制依赖

`dumpbin /nologo /dependents` 从每个 EXE 查到的非系统运行库如下。进一步检查了表内全部 Arrow、Parquet、YAML DLL 及 Arrow 发行包的两份 VC 运行库，两层检查均没有任何 `python*.dll` 或 `libpython`。

| 二进制 | 除 Windows 与 VC 运行库外的直接依赖 |
| --- | --- |
| `factor-lab.exe` | `yaml-cpp.dll`、`parquet.dll`、`arrow_compute.dll`、`arrow.dll` |
| `factor_lab_ofi.exe` | `parquet.dll`、`arrow_compute.dll`、`arrow.dll` |
| `lowlat.exe` | `parquet.dll`、`arrow_compute.dll`、`arrow.dll` |
| `clusterlob.exe` | `parquet.dll`、`arrow.dll` |
| `snapshot.exe` | 无 |
| `snapshot_grid.exe` | 无 |
| `indicative_auction.exe` | 无 |

## 合同和代表负载

原生计时包含进程启动、输入读取、计算、适用的写入及内部读回、进程退出。Python 对照计时从已导入模块后开始，报告里的两种计时用于确认本地负载量级。无 Python PATH 证据覆盖下列实际执行。

| 命令 | 输入、实际产出和冻结对照 | C++ 墙钟 |
| --- | --- | ---: |
| `factor_lab_ofi 000001 1 3 … --label-base-shift …` | 000001 的 2024-01-02 原始快照 150,003 行。14,221 行、因子与价格十列精确对齐，0/5/30 秒中间价与微观价标签通过浮点容差。重复写入失败，已发布文件哈希保持一致。 | 0.254 秒 |
| `factor-lab run --tables-only` | 000001 的 2024-01-02、01-16、02-06，共六个面板、170,658 行及 144 条指标。面板缺失位置、离散字段、预处理与浮点值均通过对照。12 股合成篮子另核对两组面板 7,200 行和 36 条截面、池化、时序指标。 | 历史样本 2.363 秒；合成篮子 0.440 秒 |
| `lowlat diagnose --save` | 350,000 条带乱序、重复时间和多种时间间隔的合成事件。总表、1,000 个亚秒直方图区间和 8 个时间差区间逐值精确一致。 | 0.225 秒 |
| `lowlat stability --save` | 读取 2024-01-02、01-03、01-04 的 18 份真实派生表，另输入一个缺日。逐日 4 行、稳定性 9 行均通过对照。 | 0.210 秒 |
| `clusterlob audit-types` | 300,000 条合成委托，含二进制类型、空值和无效价格。JSON 与 Python 字段和值一致，零价比例 40%，错误股票身份被拒。 | 0.490 秒 |
| `snapshot report-range` | 真实 26 日总结及事件对照输入。5,679 字节 Markdown 完全一致，重跑可覆盖并保持输出内容。 | 0.030–0.138 秒 |
| `snapshot grid`、`snapshot_grid` | 100/333/3000 毫秒三组，分别 150,003、45,048、5,003 个时间点，与冻结 `iter_time_grid` 完全一致。独立 `snapshot_grid` 拒绝零步长。 | 0.022–0.085 秒 |
| `indicative_auction` | 沪深政策各 1,250 个合成盘口，价、量、不平衡三字段与纯 Python 竞价函数精确一致。 | 0.108 秒 |

面板对照浮点容差为相对 `2e-9`、绝对 `2e-12`，CSV 指标相对 `1e-7`、绝对 `5e-10`。OFI 代表快照 SHA-256 为 `b0e3b2028c451ec27410bee93fe0a39841aa34786f524f1536f4e01a5b5ee91d`，26 日 CSV 为 `2f304b7aa72f75489266f391834a6bc027ed7ad71b96d21002c4cddbb849528f`。工作区保留 `.local-build/receipt-all.json`、逐进程退出码与时间、两份编译日志及固定种子校验脚本。无新 Python 源码进入提交。

额外核对 `test_snapshot_executable_reads_normalizes_samples_and_publishes`，覆盖纳秒、微秒和 `Asia/Shanghai` 时区时钟、Unicode 路径及重复发布，1 项通过。空事件及全部日期缺失的低延迟产物可正常回读。检查日志分别保存为 `.local-build/pytest-ofi-existing.log` 和 `.local-build/edge-tests.log`。

Linux 专用 `collect_szse_intraday_workload` 和 `szse_intraday_counts` 保留独立构建目标。Windows 本地未验证这两个目标的编译、`ldd`、Doris 读取及全池核秒与内存。四包其余命令的交付边界见同目录 README。
