# 2026-09-14 历史因子存储审计证据索引

业务结果均只读。此目录保存本地审计证据，不含连接凭据或原始逐笔行情。

| 文件 | 用途 |
|---|---|
| `wenjie-combined-objects.jsonl.gz` | 去重后的完整对象清单：54,536 个对象，115,688,939,137 字节 |
| `wenjie-combined-objects-summary.json` | 按前缀、运行、文件类型汇总；大对象与同大小/ETag 候选 |
| `wenjie-live-objects.jsonl.gz` | 首轮清单、正式入口软链接和初始范围 |
| `wenjie-recovery-objects.jsonl.gz` | 对超时分区及额外 ML scratch 前缀的补查，结束状态 complete |
| `live-manifests.jsonl.gz` | 50 个结果、区间合同及校验清单的读取结果和 SHA-256 |
| `live-dependency-manifests.jsonl.gz` | 17 个派生研究、ML 共享数据与校准结果的读取结果 |
| `live-panel-schemas.jsonl` | 495/165 样本宽表 schema、列数据页体积 |
| `live-panel-redundancy.jsonl` | 三日空诊断检查、单日 495 全分块一致性、单日 165 重复向量检查 |
| `live-telemetry-sample.jsonl` | 原遥测字节与无损压缩大小、字段归因和哈希 |
| `live-source-links.jsonl` | 3m 全历史样本面板及遥测的实际软链接目标 |
| `live-local-runtimes.jsonl` | 正式入口引用的 7 个服务器本地目录体积 |
| `wangly-live-scope.json` | wangly 一级入口与只读工作区状态 |
| `windows-local-output-inventory.json` | Windows 工作输出入口的独立统计 |
| `measured-totals.json` | 报告中关键容量的精确字节数 |
| `retention-review-candidates.json` | 913 个逐对象整理候选及额外 ETag 去重候选；不是删除清单 |
| `historical-source-excerpts.txt` | `f80a443` 原归档/引擎/调度代码片段 |
| `evidence-compression-receipt.json` | 本地清单原字节数、压缩字节数及两者 SHA-256；压缩后已逐字节还原核验 |

两份 `*-prior-index.json` 来自 9 月 11 日清单，仅用于定位旧目录，不作为当前容量依据。当前总量必须使用 `wenjie-combined-objects-summary.json`。

合并清单可用以下本地命令重新汇总：

```powershell
python reports/2026-09/2026-09-14-historical-factor-storage-evidence/summarize_inventory.py reports/2026-09/2026-09-14-historical-factor-storage-evidence/wenjie-combined-objects.jsonl.gz
```

服务端只读探针也保存在本目录。`read_manifest_probe.py` 和 `recover_inventory_readonly.py` 分别由调用端注入 `TARGET_KEYS`、`PREFIXES` 列表；列表保存在对应的 `*-targets.json`、`recovery-prefixes.json` 中。不要把探针当作业务计算启动器。

`live-telemetry-sample.jsonl` 中记录系统 Python 不含 PyArrow 的限制；面板核验已由项目 Python 环境完成，完整结果见 `live-panel-schemas.jsonl` 和 `live-panel-redundancy.jsonl`。单日、三日样本不代表全历史数值一致性验收。
