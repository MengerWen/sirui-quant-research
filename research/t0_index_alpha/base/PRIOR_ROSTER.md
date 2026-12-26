# 沪深前日名册工程验证

## 函数级复用评核

| 已有实现 | 本入口的边界 |
| --- | --- |
| capacity.projection.DAYS、PREV，scripts.t0_stage0_contracts.calendar_check | 直接使用 55b8ce2739 的签收 308 日历和首日前日 2024-06-28。对接 425 日历时先核 425 日，再逐项核对最后 309 日。禁止按自然日递减推算。 |
| wenjie_roster.run、reference.frozen、reference.reference | w7 保留原账户、目录和四日约束。验签后只读原件。抽出单日名册的纯计算，复用挂牌区间、四板和唯一键检查。status 不筛选，不按有无报价补删。 |
| l1_io.fetch_l1_day、read_l1_day_page、sql_l1_day_page | 延用 reference.MASTER 和 RANGES。逐市场、逐日串行，单页先登记预算再读，核完整区间、行数和 SQL 摘要后签收。新来源只限交接三日，跨重启共 32 页。 |
| capacity.usable_codes、roster.codes_digest、roster.derive | derive 只接受四日。扩展接口保留原始名册、剔除错期原码、另记截至决策日已过退市日的剔除数，不迁移身份。缺有效别名、缺板、中断后父件漂移均拒收。 |
| factor.day_intents.inputs、gate.publish | 逐日保存五键名册草案，来源只支持前日诊断。发布时钟、sigma、停牌及 ST 证明缺失，保留空值并阻断正式使用。原子签收，先日后批，校验模式只读。 |

单进程逐日释放数据，原生计算单线程，网关最多四解析线程。主要成本为单日 L1 串行往返、JSON 验签和落盘。只用七日做工程门，以新增三日端到端耗时外推冷启动，按最大日落盘估算容量。禁止据此做统计判断。

## 入口与凭证

本地合成测试将仓根、scripts、lv2_snapshot_workspace/src、因子/algobench/src 以及 capacity@55b8ce2739 和 factor@bb6446e37 各自的 research/t0_index_alpha 加入 PYTHONPATH。各依赖检出只读。使用独立日志与空测试目录。

```powershell
python -B -X utf8 scripts/run_windows_pytest.py --log $log --timeout 145 -- research/t0_index_alpha/base/test_prior_roster.py -p no:cacheprovider -q --tb=short --basetemp $tmp
```

在有效中央租约和空闲机位上，加载正式环境，进入 /tmp/wenjie-t0ia-base-w14/repo，核对独立的同级 capacity 检出。启动时传已验签的分支提交。首次构建返回 batch_sha256，复验用独立确认的摘要，守护标识不能重复。

```bash
entry=research/t0_index_alpha/base/prior_roster.sh
bash "$entry" build "$rev" a
bash "$entry" verify "$rev" b "$batch_sha256"
```

roster-加提交前十二位目录含 batch.json、raw/ 和七个决策日目录。每个日期的 receipt.json 指向原始日片和父名册，并分别登记原有序代码、有效代码、日期与父件绑定摘要及文件摘要。codes_sha256 按有序数组紧凑 JSON 计算，dated_sha256 在同一编码下绑定 schema、决策日、前日、父文件摘要及有序代码。退市日当日仍保留，早于决策日才剔除。单日读回使用 prior_roster.read_day(day, parent, parent_sha256, source, source_sha256, calendar=None)，传入两个 Path 和外部签收摘要，返回有效原码及分板统计。传入完整日历时复用 425 日合同。读取器支持 308 个决策日，取数入口固定七日工程门。

dated.json 保留父件及代码空间身份。roster.json 是缺证草案，scope 为 prior_session_reference，available_ns 为空，sigma_bp 逐码为空。无可证正式分母，覆盖率不定义。不得把提取时刻、退市状态或名单存在当作历史发布、停牌或交易资格。
