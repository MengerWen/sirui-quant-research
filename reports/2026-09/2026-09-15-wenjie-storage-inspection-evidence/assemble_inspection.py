"""Validate completed read-only storage receipts and assemble the local report."""
import csv
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
GIB = 1024**3


def rows(name):
    return [json.loads(line) for line in (HERE / name).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def completed_range(name, kind):
    records = rows(name)
    final = next(r for r in reversed(records) if r.get("type") == kind + "_complete")
    pages = [r for r in records if r.get("type") == kind + "_page"]
    assert [r["page"] for r in pages] == list(range(1, len(pages) + 1))
    assert sum(r["objects"] for r in pages) == final["objects"]
    assert sum(r["bytes"] for r in pages) == final["bytes"]
    for previous, current in zip(pages, pages[1:]):
        if current["objects"]:
            assert current["first"] > previous["last"]
    assert sum(v["bytes"] for v in final["groups"].values()) == final["bytes"]
    assert sum(v["objects"] for v in final["groups"].values()) == final["objects"]
    return final, records[0]["time"]


def table(items, total, prefix=""):
    lines = ["| 目录 | 对象数 | GiB | 占桶对象字节数 |", "|---|---:|---:|---:|"]
    for item in items:
        name = item["prefix"].removeprefix(prefix)
        lines.append(f'| `{name}` | {item["objects"]:,} | {item["bytes"]/GIB:.4f} | {item["bytes"]/total*100:.4f}% |')
    return "\n".join(lines)


def main():
    initial = rows("current-object-list-summary.jsonl")[-1]
    early, early_start = completed_range("outputs-early-range.jsonl", "early")
    remainder, remainder_start = completed_range("outputs-resume.jsonl", "resume")
    assert early["end_inclusive"] == remainder["start_after"]
    validation = rows("final-storage-validation.jsonl")[-1]
    roots = validation["root_namespace"]
    assert not roots["truncated"] and not roots["root_objects"]
    assert validation["outputs_end_check"] == {"objects":0,"truncated":False}
    assert roots["prefixes"] == initial["root_prefixes_before"] == initial["root_prefixes_after"]
    finished = [r for r in initial["results"] if r["complete"]]
    assert len(finished) == 11 and all(r["duplicate_keys"] == 0 for r in finished)
    outputs_bytes = early["bytes"] + remainder["bytes"]
    outputs_objects = early["objects"] + remainder["objects"]
    top = [{"prefix":r["prefix"],"bytes":r["bytes"],"objects":r["objects"]} for r in finished]
    top.append({"prefix":"outputs/","bytes":outputs_bytes,"objects":outputs_objects})
    top.sort(key=lambda r:r["bytes"], reverse=True)
    total = sum(r["bytes"] for r in top)
    count = sum(r["objects"] for r in top)
    output_groups = {}
    for part in (early, remainder):
        for key, value in part["groups"].items():
            entry = output_groups.setdefault(key.rstrip("/") + "/", {"bytes":0,"objects":0})
            entry["bytes"] += value["bytes"]
            entry["objects"] += value["objects"]
    groups = sorted([{"prefix":k,**v} for k,v in output_groups.items()],key=lambda r:r["bytes"],reverse=True)
    assert sum(r["bytes"] for r in groups) == outputs_bytes
    assert sum(r["objects"] for r in groups) == outputs_objects
    account = validation["account"]
    quota = account["details"]["quota"]["quota"]
    assert sum(account["prefixUsage"].values()) == account["size"]
    for directory in top:
        if directory["prefix"] != "outputs/":
            assert account["prefixUsage"].get(directory["prefix"].rstrip("/"),0) == directory["bytes"]
    difference = account["size"] - total
    end = max(early["time"], remainder["time"], max(r["end"] for r in finished))
    receipt = {"coverage_complete":True,"atomic_snapshot":False,"bucket":"wenjie","scan_start":initial["scan_start"] if "scan_start" in initial else "2026-09-15T16:29:21.529191+08:00","scan_end":end,"early_range_start":early_start,"remainder_range_start":remainder_start,"logical_bytes":total,"objects_including_zero_byte_directory_markers":count,"top_directories":top,"outputs_directories":groups,"account_read_time":validation["time"],"account_bytes":account["size"],"account_objects":account["objects"],"hard_quota_bytes":quota,"root_namespace":roots,"checks":{"range_boundary_matches":True,"page_sums_match":True,"directory_sums_match":True,"top_namespaces_unchanged":True,"completed_prefix_duplicate_keys":0},"source_sha256":{name:hashlib.sha256((HERE/name).read_bytes()).hexdigest() for name in ("current-object-list-summary.jsonl","outputs-early-range.jsonl","outputs-resume.jsonl","final-storage-validation.jsonl")}}
    receipt["account_minus_listed_bytes"] = difference
    receipt["account_minus_listed_objects"] = account["objects"] - count
    receipt["difference_prefix"] = "outputs/"
    receipt["difference_cause_verified"] = False
    (HERE/"complete-object-accounting.json").write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    for name, items in (("top-directory-usage.csv",top),("outputs-directory-usage.csv",groups)):
        with (HERE/name).open("w",encoding="utf-8-sig",newline="") as stream:
            writer=csv.DictWriter(stream,fieldnames=["prefix","objects","logical_bytes","GiB","percent_of_bucket"])
            writer.writeheader()
            for item in items:writer.writerow({"prefix":item["prefix"],"objects":item["objects"],"logical_bytes":item["bytes"],"GiB":f'{item["bytes"]/GIB:.9f}',"percent_of_bucket":f'{item["bytes"]/total*100:.9f}'})
    report = f'''wenjie 存储检查，2026-09-15

完整 S3 对象遍历累计 **{total/GIB:.4f} GiB（{total:,} 字节）、{count:,} 个对象**。其中包含零字节目录标记。遍历覆盖桶根的全部 12 个顶层目录；范围断点相接，分页和目录汇总均校验通过。扫描区间为 2026-09-15 16:29:21 至 {end}，期间生产任务持续运行，所以这是完整遍历累计值，不能当作同一时刻的原子快照。

挂载 `/home/wenjie/hdd-store` 为 `fuse.s3fs`，对应 MinIO 的 `wenjie` 桶。`df` 返回约 64 PiB、已用 0 的虚拟容量，不能用来判断桶用量或配额。桶未启用版本控制，本次统计当前对象，不含未完成分片上传的占用、历史已删除对象的物理残留或纠删码开销。

账户接口于 **{validation["time"]}** 返回后台记账 **{account["size"]/GIB:.4f} GiB、{account["objects"]:,} 个对象**，硬配额为 **{quota/GIB:.0f} GiB**，账面余量为 **{(quota-account["size"])/GIB:.4f} GiB**。接口没有提供统计更新时间；账面余量不能作为后续写入成功的保证。

同一接口此前于 16:37:42 返回 149,412,153,243 字节、171,785 个对象，16:51:40 返回 96,102,502,957 字节、169,850 个对象。读数下降不能单独证明期间实际删除了相应字节数，缓存更新与真实数据变化尚未区分。完整遍历值与后台记账值按各自时间及口径分别保留。

最新后台记账比本次遍历累计多 **{difference/GIB:.4f} GiB（{difference:,} 字节）、{account["objects"]-count:,} 个对象**。字节差额全部出现在 `outputs/` 前缀：后台为 {account["prefixUsage"]["outputs"]/GIB:.4f} GiB，遍历为 {outputs_bytes/GIB:.4f} GiB，其余 11 个顶层目录的字节数完全一致。桶根目录在扫描前后及最终复核均保持相同，末尾对象之后再查一次也返回空列表。已验证遍历范围完整，但差额成因仍未证实；不能把遍历累计值直接替代后台配额记账。

顶层目录的占比如下，分母为本次完整遍历累计对象字节数：

{table(top,total)}

`outputs/sirui/` 内用量最大的目录如下；占比仍以整个桶为分母。全部内部目录见 `outputs-directory-usage.csv`。

{table(groups[:15],total,"outputs/sirui/")}

本机磁盘与个人配额单独核算。16:51:40，ext4 `/dev/sdi2` 总容量 437.509 GiB，整盘已用 107.372 GiB，可用 307.843 GiB，使用率 26%。`wenjie` 的个人硬配额为 10,000,000 KiB（9.537 GiB），已用 7,037,368 KiB（6.711 GiB），个人剩余 **2.825 GiB**。整盘可用容量不能替代个人配额余量。

16:09 的 `du -x` 显示 `/home/wenjie` 占用约 6.706 GiB，其中 `.vscode-server` 约 2.953 GiB，`src` 约 1.973 GiB，`.cache` 约 1.084 GiB，`sirui-fixed-history-runs` 约 0.392 GiB。`-x` 不跨入 s3fs 挂载；目录字节数与个人 quota 的口径和采样时刻不同。

`/tmp` 为共享 tmpfs。16:51:40，整机总容量 375.565 GiB，已用 16.100 GiB，可用 359.465 GiB。16:09 对可见 uid=1005 文件的扫描累计逻辑字节 16,923,758,287、分配字节 16,993,226,752，33,190 个文件；扫描有 10 个权限错误，且任务在写入，因此不能代表完整个人占用。`quota` 对 tmpfs 报错，未取得 `/tmp` 个人配额。

本机 `/minio-data1` 至 `/minio-data8` 均为 XFS，每块约 14.551 TiB，总体各自使用约 27%，每块剩余约 10.669 TiB。本机物理盘包含其他桶以及纠删码等开销，不能换算为 `wenjie` 的个人空间，也不能代替整个 MinIO 集群统计。

16:51:40 至 16:51:42 的 2 秒采样中，8 块 MinIO 数据盘繁忙度 94.1%–98.2%，平均 I/O 时间 25.14–117.23 ms；I/O PSI 的 full avg10=23.95、some avg10=25.51。该短时样本显示明显 I/O 等待，但生产和本次列表检查同时运行，未证明等待由某一任务或 s3fs 自身导致。此前 16:17 的样本也观察到较高磁盘繁忙度。

已确认生产对象曾于 16:07:22 成功上传（1,049,806 字节），s3fs 的 `progress.json` 可读取。该文件仍处于 `raw_bank_start`，不能据此推断生产完成日期；16:09 业务日志尾部 250,000 字节未发现存储配额或空间错误，这不代表整个运行日志没有错误。本次未执行写探针。

本机解出的 69.866 GiB、85,489 对象缓存更新时间为 12:32:16，但只覆盖本机一个存储组；它不代表整个桶，目录占比也不能作为全桶占比。MinIO 的全桶统计需要汇总全部 pool/set 缓存，代码可见 [MinIO 跨组汇总逻辑](https://github.com/minio/minio/blob/master/cmd/erasure-server-pool.go)。账户接口读取后台 usage 并支持前缀用量，代码可见 [AccountInfoHandler](https://github.com/minio/minio/blob/master/cmd/admin-handlers-users.go)。这些源码用于核对接口和统计口径，未证明服务器二进制与当前源码版本完全一致。

本次只读取服务器状态、S3 对象元数据及账户记账信息，没有删除数据、修改配额、调整挂载或暂停生产。ext4 个人额度、共享 tmpfs、本机物理盘、桶逻辑字节和后台配额记账是不同范围，不相加为个人存储总量。

复核文件位于 `2026-09-15-wenjie-storage-inspection-evidence/`：`complete-object-accounting.json` 保存完整覆盖与汇总校验；两个 CSV 保存目录统计；原始 JSONL 保存采样与分页时间、范围断点和字节数。关键源文件的 SHA-256 已写入汇总 JSON。
'''
    target=HERE.parent/"2026-09-15-wenjie-storage-inspection.md"
    assert not target.exists(), f"Refusing to overwrite {target}"
    target.write_text(report,encoding="utf-8")
    print(json.dumps({"report":str(target),"bytes":total,"GiB":total/GIB,"objects":count,"top":top[:3],"outputs_top":groups[:5],"account_GiB":account["size"]/GIB,"quota_GiB":quota/GIB,"account_headroom_GiB":(quota-account["size"])/GIB},ensure_ascii=True))


if __name__ == "__main__":
    main()
