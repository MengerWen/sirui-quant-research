# Open5m 选定日期精确合并提速

本次优化针对已发布日包的跨日合并。200 个原始日包保持原位，不重新计算股票日，不扩大日期清单，不改变九参数的采样、归一化、ties 合并、精确分位数或分组回退定义。

业务测试版本为 `e18dbf8e76fb1bc04960dd715d263a452b387b88`，比较基线为 `e99a0acad4aaf46a3e9ae7c38d1654891465bdd6`。服务器部署目录为 `/home/wenjie/src/sirui-quant-research-merge-handles`。

`_SupportSpool.append` 使用同一 Python 缓冲流连续写入两个 float64 文件，最后统一关闭。NumPy `tofile` 对每次追加执行文件描述符操作，在服务器的 `s3fs` 挂载上造成不断增长的文件重复同步。连续写入使用 `memoryview`，不额外复制完整支持集，也不增加驻留日数或 worker 数。

外部合并每次处理 100,000 个不同值，限制重复值贡献字典和索引数组的大小。每个值的全部日期贡献均在同一块内，继续按原顺序归一化，再以 `math.fsum(sorted(contributions))` 求和，保留逐字节结果。分块粒度不是直方图或分位数近似。

批处理新增 `--merge-scratch-root`，将本次专用的 `/tmp` 合并目录与持久日包分开。所有 tmpfs 页仍由原 100G cgroup 约束；分块汇总降低额外内存，未增加 guard 上限。POSIX 临时文件通过打开的句柄和映射保留生命期，最终释放后由系统回收。最终 day pack、receipt、bundle 的发布和校验路径没有变化。

## 真实 8 日对照

采用权威清单中的前 8 日，覆盖 2024-01-03 至 2024-02-05，重读同一批已发布日包，测量 `lambda42.best_R`。两次都使用 `heavy_task`、100G 内存上限和 600 秒 watchdog。基线使用原 s3fs 暂存目录，优化版本使用 `/tmp/sirui-open5m-speed-e18dbf8-8`；这里测量的是代码与暂存配置共同带来的改善。

| 指标 | 基线 | 优化版本 |
| --- | ---: | ---: |
| 读取并追加 8 日支持集 | 20.874 秒 | 1.586 秒 |
| 包含关闭文件、构造日级映射的准备阶段 | 22.377 秒 | 1.661 秒 |
| 准备和精确合并合计 | 63.271 秒 | 9.681 秒 |
| 再计入结果哈希、五个分位数与清理 | 67.595 秒 | 14.182 秒 |
| cgroup 峰值内存 | 4,390,899,712 字节 | 2,203,635,712 字节 |

精确合并阶段合计提速约 6.54 倍；包含核验和清理的总耗时提速约 4.77 倍，峰值内存约减半。单次计时受对象存储、缓存和系统负载影响，不能直接外推 200 日、九组、两轮合并的总耗时。

两版的输入文件哈希、22,518 个有效股票日、49,051,621 个观测、28,362,648 个不同支持点、覆盖统计和全部五个分位数一致。完整 values/weights 字节哈希一致：

`e7837e4394f997418e6ea38e34a4a02d50c5bac5cb344d90d4736d6d9d9b22ed`

两次 guard 均以 0 退出，watchdog 未触发，OOM/OOM kill 为 0。

## 完整 200 日规模验证

在同一业务版本、`heavy_task` 和 100G guard 下，使用 `/tmp/sirui-open5m-speed-e18dbf8-200`，从现有全部 200 个日包合并 `lambda42.best_R`。日期和输入文件哈希与累计 manifest 逐项一致，没有清单外日期。

| 指标 | 实测结果 |
| --- | ---: |
| 读取并追加全部日支持集 | 54.978 秒 |
| 准备阶段合计 | 57.559 秒 |
| 准备、精确合并与 spool 释放 | 518.363 秒，约 8 分 38 秒 |
| 再计入结果哈希、五个分位数与清理 | 595.971 秒，约 9 分 56 秒 |
| 有效股票日 | 566,337 |
| 缺失股票日 | 5,927 |
| 纳入的观测 | 2,046,166,808 |
| 不同支持点 | 510,917,717 |
| cgroup 峰值内存 | 56,633,556,992 字节，约 52.7 GiB |

完整支持集哈希为 `1b39dab9c63b34d288ad30b6255253d0a290dc532086a031cc6bf5c346c2acf7`。guard 退出码为 0，watchdog 未触发，OOM/OOM kill 为 0。基准结束后，专用 tmpfs 目录已移除，原持久 scratch 为空。

上述计时从支持集读取开始，包含结果哈希核验，不包含前置日包文件 SHA-256 检查和 Python 启动。完整 200 日结果是性能规模验证；原版没有完成相同 200 日基准，因此不据此声称一个全量提速倍率。原版与新版的逐字节数值对照来自前述相同 8 日测试。

## 验证和证据

Windows 相关测试 78 项通过，1 项 POSIX 专用测试跳过；服务器上业务版本的相关测试 27 项全部通过。验证覆盖完整九组 bundle 的小规模集成测试、跨日等权、ties 边界、跨分块的外部合并字节一致性、连续追加、多分组偏移、句柄映射生命周期、输出目录保护和暂存清理。

证据目录为 `/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01`。8 日对照结果见 `speed-comparison.json`，完整基线和优化日志为 `speed-baseline.log`、`speed-bounded.log`，guard 指针为 `speed-baseline-guard.json`、`speed-bounded-guard.json`。

200 日基准结果为 `speed-200-result.json`，日志为 `speed-bounded200.log`，guard 指针为 `speed-bounded200-guard.json`。`SHA256SUMS-speed-optimization` 覆盖结果、日志、guard 指针及其报告和续跑启动器。

仓库新增 `scripts/benchmark_open5m_selected_support_merge.py`：只读取 manifest 内已发布日包，验证文件哈希，复用生产精确合并入口，记录日期、输入哈希、支持集哈希、分位数和阶段耗时；不生成正式九参数 bundle。

## 正式续跑

正式九参数、两轮合并仍保持暂停；本次完成的是代码优化和性能验证。200 个已发布日包全部保留，最终九参数 bundle 尚未生成。

已准备并检查 `launcher-optimized-e18dbf8.sh`，位于上述证据目录，尚未执行。它核对服务器 revision 和干净状态，使用 `/tmp/sirui-open5m-selected200-e18dbf8` 作为专用合并暂存，保留原持久 scratch、100G guard、重任务锁与 watchdog，强制 `--required-reuse-count 200`。任何日包复用校验失败都会在重新计算日期前退出。原日期清单、九参数定义及 worker 配置不变。

启动命令：

```bash
ssh sirui-server 'nohup bash /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/launcher-optimized-e18dbf8.sh > /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/calibration-nine-l1regime200-d4ab0ca-r01/launcher-optimized-e18dbf8.log 2>&1 < /dev/null &'
```

正式运行后仍须完成九组业务正确性、两轮确定性比较及最终证据检查；单支持集性能基准不代替这些验收。
