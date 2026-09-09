# 撤单相位 buy/sell 全历史计算与汇报 Implementation Plan

**Goal:** 在现有 total 24 列基础上完成 buy、sell 各 24 列的 601 日计算和同口径评价，并补充 2026-09-06.show.html。

**Architecture:** 共用只读行情提取和一次股票日生命周期；按原订单方向选取事件，调用现有相位核心。单侧订单分母使用对应侧全部合格新订单数。各侧使用独立面板、清单和评价目录，复用原收益标签；total 使用封存产物。

**Tech Stack:** Python、NumPy、pandas、Parquet、现有 Doris 查询及运行保护器、HTML/JavaScript/Matplotlib。

## 任务 1：分侧核心
- 修改 `因子/algobench/src/algobench/cancel_phase_factors.py` 和 `cancel_phase_panel.py`，保留默认 total 接口。
- 新增方向参数，按生命周期原订单方向过滤；禁止未知方向混入单侧。
- 验证单侧独立计算一致、未撤订单分母、重复消息、无事件及窗口边界；原 total 测试通过。

## 任务 2：601 日运行与评价
- 新增 `scripts/run_open5m_cancel_phase_directions.py`，复用原 source、日分片校验和评价函数。
- 日期与股票池取自原已接受面板合同。一次读取并计算两个方向；支持逐日校验恢复。
- 先计算 2026-06-30 全股票，复算 total 与封存面板比较；再完成全部 601 日。
- 两侧单独记录方向合同及支持度；复用已验收标签并生成 45 个分期的全部现有评价。
- 代码在本地 main 提交并推送；服务器只部署已推送的精确 revision，通过现有资源保护器运行。

## 任务 3：汇报
- 扩展 `BUILD/汇报/tools/build_cancel_phase_report_20260906.py`、`cancel_phase_dispersion.py` 与 `tools/templates/cancel-phase-20260906.html`。
- 24 个因子保留原编号，方向选择 total/buy/sell，默认 total；数值、图表、下载与口径同步切换。
- 生成 `content/daily/2026-09-06.show.html` 和配套离线 HTML；方向结果、输入哈希与图片使用独立资源。
- 浏览器检查三个方向、六个详情页签、区间选择、图表与下载；逐侧核对页面数据与评价文件。

## 验收
- 601 个日期，股票日期集合与原合同一致，两侧各 24 列；缺失值保留。
- total 公式、列名及封存产物不变；单日复算有限值在 1e-12 容差内一致且 NaN 一致。
- 所有真实计算退出成功，方向与输入来源可核验；不以部分日结果替代全历史。
- 页面默认 total，buy/sell 的所有现有视图均有真实计算结果。
