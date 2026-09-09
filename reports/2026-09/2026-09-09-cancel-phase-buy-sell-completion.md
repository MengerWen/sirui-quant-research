# 2026-09-09 机械性撤单因子 Buy / Sell 完成与验收

Buy、Sell 各 24 列已完成 2024-01-02 至 2026-06-30 的全部 601 日计算与评价，并补入 `D:\MG\！Internship\BUILD\汇报\content\daily\2026-09-06.show.html`。页面默认 Total，方向切换同步更新排名、45 个统计区间、逐因子图表、分组诊断、OLS 和下载内容。单文件离线版 `2026-09-06.html` 同步生成。

每侧覆盖 1,719,612 个股票日，共用 1,710,977 个有效收益标签；每侧有 14,424 条日度评价和 1,080 条分期结果。各因子的成对有效样本另行计算，页面展示缺失与覆盖率。

## 业务口径与结果

Buy / Sell 指合格新订单的原始 B / S 方向。先按原订单方向筛选生命周期，再复用相同的 24 个公式；事件数、周期数、订单数及分母均在所选方向内统计。全委托分母包括该侧未撤单的合格新订单。单侧样本不足保留空值。Total 的原有结果保留，未生成 Buy−Sell 等额外因子。

日期、股票池、09:30—09:35 因子窗口、年龄范围、周期和核参数沿用原合同。收益标签使用**同日** 09:35 前最后价至 09:44—09:45 VWAP；字段名中的 `d1` 不表示隔日。原始数据只提取一次，每个股票日只建立一次生命周期，然后计算两侧。

下表分别在每个方向的 24 列中取全区间绝对值最大者，保留原始符号。两列极值可能属于不同因子。

| 方向 | 最大绝对值对应的日均 Rank IC | 该因子的 NW t | 最大绝对值对应的 NW t |
| --- | ---: | ---: | ---: |
| Total | F22：+0.004559804 | +1.604425 | F23：+1.681357 |
| Buy | F03：+0.009312700 | +3.576244 | F18：+3.704225 |
| Sell | F15：−0.006535376 | −1.689810 | F24：−2.683925 |

这是同一历史区间、各侧自身有效样本上的观察性比较。表中极值经过方向内筛选，NW 统计量未做多重比较校正；不能据此认定某侧具有稳定的样本外优势，也不能作因果 A/B 解释。全部列的结果保存在页面及 `comparison.json`。

## 版本与执行

| 项目 | revision / 状态 |
| --- | --- |
| 业务运行 revision | `63e21702470e4d088f44ec6e774bd3210b016744` |
| wangly 验收时 HEAD | `63e21702470e4d088f44ec6e774bd3210b016744`，checkout clean |
| 本地业务代码提交 | `63e21702470e4d088f44ec6e774bd3210b016744`，已推送 main |
| 本地最终交付提交 | 本文件所属提交，包含验收记录和证据；晚于业务提交，不部署到 wangly |
| 汇报仓库页面提交 | `22b6ecdb6ac8eab9f2c749318ea03af4aed993a2` |
| 运行环境 | Python 3.14.4；`pip check` 与只读数据库探针通过 |
| 运行资源 | `memory-max=100G`，账户 `memory.high=120 GiB`，`heavy_task` 锁 |

代码在本地原仓库修改、测试、commit、push；wangly 通过 Git fetch / fast-forward 部署精确 revision。服务器未修改业务代码，未复制其他账户凭据。未创建额外 worktree。本地原有无关修改保持原状。

## 正确性证据

- 全部 601 日原始输入身份与已验收 Total 一致；逐日重验两侧分片哈希、方向、revision、日期与股票键集合。
- 全部 601 日逐股票核对：Buy＋Sell 的合格订单数、撤单消息数、撤单订单数均精确等于 Total。
- 2026-06-30 的 2,894 股票 × 24 列 Total 真实数据复算，最大绝对误差为 **0**，NaN 位置完全相同。其余日期复用已封存 Total，没有宣称全历史 Total 重算。
- 两侧标签各 601 日，无缺键、无重复键；各 1,710,977 个有效标签。
- 页面独立复算每侧 14,424 个日期×因子：十分组端点收益差最大绝对误差均为 **0**；Buy / Sell 的 IC 最大误差均为 `1.6653345369377348e-16`，Rank IC 最大误差分别为 `5.551115123125783e-17` / `1.1102230246251565e-16`。
- Total 页面因子数据规范化 SHA-256 保持 `569938b96484d2a434709be2819888c2bbd8d753c87d8cc68c6132529cc3296d`。
- 本地研究代码相关测试 **89 passed**，服务器方向相关测试 **12 passed**；页面数据测试 **11 passed**，Playwright **5 passed**，包括三方向切换、区间与因子保留、下载方向标识、离线版、深链接和移动端。
- guard / sentinel exit 均为 **0**，watchdog 未触发，scope 与账户层的 high / max / OOM / OOM kill 增量均为 **0**，swap 峰值为 **0**。launcher、业务进程均已退出，scope 已退出，scratch 为空。
- 发布合同逐文件重验 **6,063 个文件、1,211 个目录、1,056,964,262 字节**。`TRANSFER_MANIFEST.json` SHA-256：`171dec318a8bff5e406bd0910069f39c6319c5ce086ce42af16b167f2dd1b83a`。SHA-256 只证明文件一致，业务正确性由以上检查支持。

## 实测性能与默认值

| 指标 | 实测值 |
| --- | ---: |
| 共享因子计算阶段 | 9,281.475 秒 |
| Buy 完整评价 | 131.675 秒 |
| Sell 完整评价 | 106.176 秒 |
| 业务程序总 wall | 9,519.644 秒 |
| guard 总 wall | 9,523.492 秒（约 2 小时 39 分钟） |
| scope 内存峰值 | 4,806,270,976 字节（约 4.48 GiB） |
| CPU 累计时间 | 71,125.415 秒 |
| 平均有效 CPU 核数 | 7.468 |

以上是同一次 Buy / Sell 共享计算的实测值，不拆成两次独立运行的性能，也不外推其他日期、服务器或并发配置。I/O 计数由 guard 保留原始观测口径，不把数据库远端读取量等同于本机物理读取量。

未逐项经人工指定的运行默认值为：14 个 worker、单 worker 内部线程数 1、待处理队列上限 28、watchdog 无进展阈值 900 秒及其内部检查间隔 30 秒。100G 上限由用户指定。人工进度检查按用户要求改为约 10 分钟一次；未创建 Codex 定时监控任务。内部 watchdog 属于本次运行的资源保护，不是 Codex 定时任务。因子参数与标签沿用原合同，没有根据本次收益表现调参或翻转符号。

## 结果、证据与封存

服务器 `RUN_ROOT` / output：

```text
/home/wangly/hdd-store/outputs/sirui/published/open5m-cancel-phase-directions/cancel-phase-bs-63e21702470e-20260909T033315Z
```

scratch：

```text
/home/wangly/hdd-store/scratch/sirui/open5m-cancel-phase-directions/cancel-phase-bs-63e21702470e-20260909T033315Z
```

正式结果入口是指向 RUN_ROOT 的符号链接：

```text
/home/wangly/hdd-store/outputs/sirui/formal-results/cancel-phase-buy-sell-2024-2026q2-63e21702470e
```

RUN_ROOT 内主要路径：

| 内容 | 相对路径 |
| --- | --- |
| 两侧因子、诊断与日分片证明 | `buy/panel/days/`、`sell/panel/days/` |
| 完整评价 | `buy/evaluation/`、`sell/evaluation/` |
| 业务结果与观察性对比 | `DIRECTION_RESULT.json`、`comparison.json`、`total_comparison.json` |
| 启动与日志 | `launcher.sh`、`launcher.pid`、`launcher.log`、`formal.log` |
| guard 入口与完整记录 | `guard_manifest.json`、`evidence/guard.json` |
| 业务验收与哈希 | `evidence/acceptance.json`、`evidence/SHA256SUMS` |
| 封存与全量清单 | `RUN_SEAL.json`、`TRANSFER_MANIFEST.json`、`_SUCCESS` |

本地证据副本及下载校验清单位于本报告旁的 `evidence/2026-09-09-cancel-phase-buy-sell/`。其中 `report-validation.json` 记录页面文件哈希、三方向独立复算误差与测试结果。原始股票日因子和评价输入位于汇报仓库的 `data/cancel-phase-2026-09-06/raw/buy/`、`raw/sell/`；每侧 611 个文件经哈希核验，共用原 Total 的 601 个标签分片。页面数据与全部 378 张图表位于 `content/assets/cancel-phase-2026-09-06/`。

结果已封存，封存后未修改。**尚待同步到 wenjie，本任务未执行跨账户同步。** 输出、scratch、launcher、日志、guard、结果 JSON 和哈希证据均保留。未执行独立样本外确认、成本后策略回测、执行价格验证或因果机制识别；原 24 份 Total notebook 未逐本执行，未另行生成 Buy / Sell notebook。
