# 中证 2000 四个前日的权重取证

## 适用范围

只验 2024-07-02、09-24、10-08 和 2025-04-01。对应的前一交易日为 2024-07-01、09-23、09-30 和 2025-03-31。指数固定为 932000.INDX。W20 的完整计划和 W21 模拟入口都保持禁止执行。此次单独许可仅覆盖 wenjie 本人、约定目录和四个前日。程序提前三分钟停止接收新页。原始异常、额度余额、日片和逐股记录均留在原机。

## 函数和版本

- native_priors.frozen 调用 gap_days.make_plan，复核全计划 SHA256 和四对日期。原 W8 白名单未扩大。W21 的模拟响应和虚拟等待不能进入本次读取。
- sdk_check 先验源码与连接库，随后复用 day_source.RQSource._prepare、_checked_sdk、_remaining 和 _outside_session。沿用同版 3.5.3.1 的公开懒初始化、禁插件、quota_remaining、交易保护及单次 2 MiB 预留。仅用 index_weights_ex 双端同日前日路径，接口依赖见本目录 README。配额差可滞后，每页始终按 2 MiB 计入上限，四页共 8 MiB。response_bytes 是规范化响应 JSON 字节数，archive_bytes 另含归档元数据，均不能替代网络计费。
- historic 仅检查同账户已有 capacity 缓存的四个日期。遇旧签收、异版或未结占位即停待核。audit_page 独占落盘后才能请求，每页前后核额度。空响应单列并停，异常不自动重试。首日通过后才继续，保存首日耗时和字节估算。
- consume 使用 gap_archive.load_for_join、for_model、lookup，核对 join.relay_days.weights.table 和 model.exposure.state。保留空值、零、其他市场和无行，禁止混版和归一。历史发布、订正、实收、可售和终值均未证明。fraction 仍是单位假设。
- 主代码基线 338292903b2907267139d952159d0fa87ae287fd。独立 Git 依赖按 2026-12-27-prior-gaps.md 的本机复算段准备。原机使用同版 join、exec、factor 71e336c9e5cbd002295648813cd1fb5219733bbf，model 6204e8b5e715e55b8f26ae29dfa0acc6d0f4a73a，ledger 4e34b251b09293ea5e705cd3180b6405ee27a2f1。

## 验收命令

本机使用前述文档的独立依赖和 Windows 测试入口，目标为整个 capacity 目录。原机只在有效许可和单重锁内按顺序执行，项目 guard 名称前缀 t0ia-cap22，1600% CPU、100G、swap 0。工作目录为 /tmp/wenjie-t0ia-capacity-w22/repo，依赖加入 PYTHONPATH。以下为 guard 内业务参数。预检无需加载账户。实取前另验该机原生配置所属、普通文件与 0600 权限，仅在受控子进程加载。两个 pin 依次为 registration.json、anonymous.json 的外部验签 SHA256。

```bash
mod=research.t0_index_alpha.capacity.native_priors
sig=5213fb7af42c73333e5db3d1a248742452fba7116eab1146bcdef9fbc9275290
python -B -m "$mod" precheck --dispatch "$sig" --revision "$rev"
python -B -m "$mod" gate --dispatch "$sig" --revision "$rev" --expected "$registration_pin"
python -B -m "$mod" replay --dispatch "$sig" --revision "$rev" --expected "$anonymous_pin"
```

独立复验在原机已有授权的只读环境先调用 projection.document(root / "anonymous.json", anonymous_pin)，再以 native_priors.run_gate(root, registration_pin) 回读并逐页核对。省略 source 时没有请求能力。remaining.json 仅冻结待审计划，后续 190 日必须另行授权、验额度与同版本审阅。
