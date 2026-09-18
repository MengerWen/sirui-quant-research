# 2026-09-14 wenjie 大文件留存审阅证据

对象清单来自 MinIO `wenjie` 桶的直接递归列举，完成于北京时间 2026-09-14 17:13:06。共 157,841 个非目录对象，321,602,074,401 字节，无列举错误。目录占位对象不计入文件数；容量按十进制字节汇总。

本目录保存审阅数据，不代表执行了删除。`cleanup-candidates.jsonl.gz` 是带处理条件的候选清单，禁止脱离 `candidate-summary.json` 和审阅报告把整张表作为立即删除清单。

- `objects.jsonl.gz`：全桶对象键、大小、ETag、修改时间。
- `summary.json`：全桶及 1—7 层目录汇总、最大文件。
- `detailed-categories.json`：两个旧校准目录及当前生产目录的文件类型归因。
- `candidate-summary.json`：不交叉的候选分类、字节数及前提。
- `cleanup-candidates.jsonl.gz`：逐对象候选；可选 GPU 环境单独标注。
- `runtime-source-independence.json`：在禁止打开两个旧校准目录文件的条件下，冻结参数校验、参数加载和三个股票尺度查询通过。该检查不等于完整生产或重新校准验收。
- `benchmark-acceptance.json`：两份基准的既有业务验收与比较记录摘录。
- `process-and-local-evidence.json`：候选路径进程引用、本地配额及临时进度日志。
- `evidence-sha256.json`：证据文件 SHA-256。

ETag 用于枚举身份记录，不作为所有对象已做内容 SHA-256 验证的声明。列举期间并非原子快照；未测桶硬配额或物理集群余量。
