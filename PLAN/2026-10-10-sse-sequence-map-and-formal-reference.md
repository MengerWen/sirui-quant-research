# 沪市序号映射与正式参考数据实施清单

**目标：** 用每秒序号边界积分形成可验收的沪市时钟，并建立独立 XSHG 点时点股票池及报价合同。

**架构：** 时钟保存通道原生序号边界及累计深市等效消息数，适配器计算端点映射差。正式参考使用独立 XSHG 目录、版本和 manifest；所有新 Doris 入口按单日代码区间分页取原字段，在 Python 排序、合并和聚合。

**技术：** Python、NumPy、pandas、Arrow、Doris 网关、RQData、systemd guard。

## 1. 时钟合同和测试

- 修改 `因子/algobench/src/algobench/sse_order_flow.py`、`sse_clock.py`、`sse_clock_runtime.py` 和 `scripts/run_open5m_raw_bank.py`。
- 配置和缓存版本升级；messages 显式失败；默认 sequence。
- 用逐秒守恒、跨秒和长间隔积分、边界外推、唯一性、因果截断及缓存身份测试验证。
- Windows 通过 `scripts/run_windows_pytest.py` 执行时钟、适配器、正式集成测试。检查暂存区，逐项提交和推送；wenjie 无运行依赖时快进至该提交，再用正式环境和 guard 跑相关测试。

## 2. 已存数据复验与封存

- 修改 `sse_clock_audit.py` 并提供只读已有三表与深市 top3 的审计入口。
- 对时间戳相邻对报告新旧映射全窗口、同秒、1–10 秒、10 秒以上及开盘头 10 秒加权比值和分位数。
- 硬阈值 2%；开盘 3% 是期望值。未达标则停止切换和封存，继续正式参考工作。
- 达标后在 2026-06-30 执行无新 SQL 的 clock-only，记录配置 SHA256、guard 耗时和峰值，更正三份已有报告。
- R9 仅在距离验收通过后评估启动，先报告约 15 分钟估计；临时恢复材料独立保存并在完成后核对清理。

## 3. XSHG 参考取数与构建

- 阅读 `anchors/l1_fetch.py`、`l1_io.py`、`rqdata_fetch.py`、`sse_instruments.py`、`build.py` 和 `formal_reference.py`，迁移新任务入口需要的 XSHE 写死、日期范围及 SQL 排序。
- 建独立参考 schema 和 manifest，保存原始来源、NULL、上市退市、ST、停牌、股本、价格和限制价字段。
- 标准输入传入现有米筐授权；先测几个日期，记录调用、SQL、行字节和阶段耗时，再构建 2024-01-02 至 2026-06-30 点时点参考，成员与可交易性分开。
- 对照 2026-06-30 的 2,297 只 L2 发现；双向差异列原因，抽查上市、退市整理首日、ST 和 CDR。

## 4. 报价合同与接入

- 使用官方历史适用规则，建立 XSHG 规则目录、价格单位和报价元数据身份。
- 代表日期覆盖 2024H1、2024-07-08 前后、科创新股上市日，先小样本再扩大，复用查询产出核对成员及网格。
- 接入 `formal_price_units`、`formal_quote_tick_cache`、面板 `quote_tick_contract`；XSHG loader 只读独立验收参考。
- 时钟完整股票池改读正式成员；代码区间发现只作对照。
- XSHE 参考和下游抽样前后 SHA256 核对，说明样本范围；Windows、wenjie 测试后提交、推送和同步。

## 5. 交付证据

记录所有本地完整提交 SHA 和标题、GitHub ls-remote、wenjie HEAD、业务运行目录/耗时/峰值及未启动项目。wangly 不访问。保留沪市原始三表至时钟与参考验收可独立复现；结构、核标定、真实评分和全历史因子均未启动。
