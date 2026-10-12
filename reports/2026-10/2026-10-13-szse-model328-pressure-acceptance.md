# 深市 328 列因子压力日验收

2026-10-13 01:41（北京时间），5 个固定压力日全部通过四个来源及 328 列合并验收。压力日屏障已放行，其余 596 日按规范日期顺序继续计算。全期验收与封存尚未完成。

业务 revision 为 `023b2bb288030c18ffa63586d3e14539e5a927f7`，运行身份 SHA-256 为 `8175a4c6a964a93744c0437c5052ecc158dd2975d6e2d210b878e0f8238ea023`。正式结构参数、六核表、328 列映射和已验证的资源配置沿用[启动记录](2026-10-12-szse-model328-production-start.md)。

| 压力日执行顺序 | 完整 328 列耗时（秒） | 四个来源及合并 |
| --- | ---: | --- |
| 2026-01-13 | 780.58 | 全部 accepted |
| 2024-12-30 | 8009.13 | 全部 accepted |
| 2026-01-07 | 517.22 | 全部 accepted |
| 2026-01-08 | 879.94 | 全部 accepted |
| 2026-01-14 | 779.62 | 全部 accepted |

计时从第一个来源开始工作，到完整日持久 COMMIT 经核验为止；这 5 日均为同一尝试的新计算，`complete_business_timing=true`。日期分类在运行前固定，压力日按 `record_only` 保存实际耗时。

2024-12-30 的主要长尾来自 001391：单股计算 7802.676 秒，其中共享计算 7413.762 秒、评分 362.502 秒、汇总 16.057 秒。这是完整因子运行的实测，不能用结构定参阶段的计时代替；共享阶段的汇总计时也不分别归因到 F40 或 BBO。

截至压力日阶段结束，生产 scope 峰值为 `81,895,346,176` 字节（76.3 GiB），低于 100 GiB 上限及起始 90 GiB 余量目标。各来源回执的内存事件 `max/oom/oom_kill=0`、swap 为零，资源验收通过。日期槽 1、混合阶段 parser 4 线程与计算 12 个进程、提取结束后最多 16 个计算进程、热暂存上限 8 GiB 保持固定。

25 个来源/合并结果的 receipt、COMMIT，以及 5 个完整日计时文件均已从对象存储回读核对 SHA-256。汇总发布至：

```text
/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z/factor-bank/heavy_dates_acceptance.json
```

该对象 SHA-256 为 `a9ccdaa098ac8600cf1335ee3bf832414ea4c44311f960775efec89c1d841fae`。[本地汇总证据](2026-10-13-szse-model328-pressure-acceptance-evidence/accepted-pressure-days.json)记录引用路径、哈希、计时和 scope 资源观测，明确 `full_period_accepted=false`。全部 601 日、1,719,612 个股票日的最终覆盖、合法缺失、失败处理、封存和正式入口发布，继续由全期流程验收。
