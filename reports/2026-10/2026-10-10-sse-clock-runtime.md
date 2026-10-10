# 2026-10-10 沪市每日时钟入口与验收状态

时钟入口默认采用 v2 原生 sequence 秒边界映射，六日 R1s 主参照验收通过并封存。硬门槛及已知限制见 [v2 时钟合同](2026-10-10-sse-v2-clock-contract.md)；v3 只保留显式选项。

## 当前入口

`run_open5m_raw_bank.py --clock-only --exchange XSHG --date YYYY-MM-DD` 只准备时钟，不绑定结构参数，不进入评分和标签。指定 `--clock-existing-raw` 与 `--clock-existing-reference` 可从公司服务器已存三表和 top3 参考生成时钟，完全不调用取数 reader。06-30 已从保留输入完成正式 clock-only，新增查询为 0。

默认 `--clock-rate-basis sequence`；messages 在读取输入前报错，原因是其单位与适配器原生序号不一致。段宽默认 1 秒，可配置。连续竞价的通道序号先检查单调性、同时间戳取最大值，再求每秒边界序号和累计参考等效消息数。适配器按端点 E 差映射，补位、整数唯一性和 09:35 因果截断保持原合同。

正常自动阶段按已接受的 XSHG 点时点普通 A 股池读取沪市输入一次，运行内暂存交给正式 scheduler；已有三表入口同样先按正式成员筛选。代码区间发现仅作对照。深市保持每通道严格早于 09:30 最活跃 3 只。[正式股票池和报价合同](2026-10-10-sse-formal-reference-and-quote-contract.md) 已独立验收；正式评分仍要求通过验收的时钟及独立 XSHG 结构和核参数。现有结构预检继续拒绝借用深市参数。

## 身份与检查

配置 schema `sse-sequence-gap-clock-v3`，映射 `v2`；当前股票池规则 `sse-formal-pit-szse-pre0930-top3-per-channel-v3`。身份包含日期、正式股票池 manifest SHA256、段宽、sequence 单位、执行代码 SHA、排他截止、输入字段及因果观测哈希。配置保存原生边界、累计等效边界和窗口平均外推系数。旧配置和旧身份拒绝复用，resume 核对身份及配置字节哈希。

最终完整检查覆盖时钟、适配器、正式入口、点时点参考、有界取数、报价合同与 BBO 依赖，共 24 个测试文件。Windows wrapper 411 passed、1 skipped（pytest 32.43 秒，wrapper 35.625 秒）；wenjie 正式环境 412 passed（pytest 60.67 秒，scope 63.960 秒，峰值 0.679 GiB）。工程覆盖每秒守恒、跨秒、长间隔、外推、缓存隔离、因果性、补位和正式集成。完整日志及 guard 见 [最终凭据](2026-10-10-sse-formal-reference-evidence/)。

正式 sequence 配置 SHA256：`dd754f532fba25e7474c783479c75b7ac12c08a5b71700ab5c8ae79ebbcd6f75`。clock-only 业务阶段 33.475 秒、scope 143.877 秒、峰值 3.167 GiB。R9 结果见 [往返报告](2026-10-08-sse-adapter-roundtrip.md)。结构标定、核标定、真实评分和全历史因子未启动。仅 wenjie；wangly 未访问、未同步。
