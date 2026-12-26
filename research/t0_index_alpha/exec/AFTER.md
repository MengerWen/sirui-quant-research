# 深市固定申请的实收与事件时钟对照

研究用途，无查询、训练或真实交易资格。只核 2024-12-16、17、20、25 四个交易日的原 209 个键，
共 381 条分臂申请。T、D、B 互斥，不能合并成账户。原件归属 wangly，本机只复核匿名签收和合成反例。

## 复用与边界

以北京时间日内纳秒计。两端 D 分别为 09:35:05 和 11:20:00，A 为 D 加三秒。
事前事件在 [D−6s,D)，实收不晚于 D。退出参考在退出时取用，不能用该参考选择开仓。
事后事件源页在 [D,D+6s)，保留 D<E<R、A≤R≤D+6s 的原规则。
original 包括 E=A，exit_after 只把退出限定为 E>A，both_after 两端都限定为 E>A。
按实收取首个候选，保留同一实收整批，冲突、无效深度、无量或越限均不改取有利帧。
无时钟阻断该腿，无后帧保留未知。这些时点不证明历史因子已完成、真实回报或实际先后。

- after_pages.library 按 Git 原始字节校验白名单，仅加载归档中原函数定义和必要常量。
  复用 prior_limits.stamp/latest/order、range_limits.intent/books、depth_probe.decode/invoke 的 offline 模式、
  原版 depth_page、prior_limits.replay/leg、relay_probe.match、close_audit.sweep、
  prior_limits.collect 和 range_limits.additional。隔离生产模块顶层、行情网关和可写断点。
- after_pages.freeze 以签收的三个 summary 文件摘要为根，验 gate、lock、prior、页签和名单。
  原 8 键按 W26 事前及 W25 事后各 16 页原文读取，后者按已签单股页身份加回代码。
  新 201 键只读 W27 的 36 份目标行归档，无须恢复非目标行。整批先重建两端限价与申请并核 prior，
  再解事后页。原始个股、结果行均留机。首帧或原单任一不符即中止。
- after_compare.run 在每个键上读取两端全部留存帧，各臂复用同一盘口、独立扫档。
  原生价格为分，数量为股，费用为 10⁻⁷ 元。买入按 0.9 bp，卖出按 5.9 bp。
  保持原 50ms 回报假设、可平整百取整和两端限价。原规则逐行与已签 details 复核。
  匿名输出按日及臂分列。clocks 按行情键与输入行统计，filled_by_event 按实际配对或买入股数分列。
  pending_shares 沿用原未配对口径，含 unknown_exit_shares，known_pending_shares 已扣除该未知部分。
  未平成本按开仓均价含费分摊。缺失退出证据的成本也在待估值项中，不能把待估成本当损失。
  common_vs_original 只比较双方已知的相同意图，包含已证零成交。取两边配对股数最小值乘
  双端含费配对均价差，余量按各自均价计，二者之和等于配对净额差。按有理数核守恒，展示为元。
  缺后帧时只可在同键同窗补独立原始事件、实收、来源与十档全量序列及完整性证明。
  窗内确无后帧则维持未知。缺终值、交收、独立时钟，不报整户净额。
- 原机私有接口为 `report, rows = after_compare.run(after_pages.library(archive, binary))`。
  rows 仅供同机事后联验，以 (day,code,arm) 唯一，含 order、逐场景 clocks 与 results。
  原始回放的 filled=None、未尝试的腿和已知零不可互换。用 seal.fingerprint(rows)
  对 report.details_sha256。不得将此表输入申报。命令行只打印 report，重复运行不写输入。
  匿名结果按固定顺序序列化，可比对整行 SHA256。

## 复验步骤

在仓库根目录创建空的本机临时目录 .local-output/t0ia-exec/w23/tmp/archive。
归档采用 LF。参数 A 为该目录，原机另用获批独立目录，仅需两个 Python 子目录。
本机合成构建才需要原生源和第三方头文件。

```bash
git -c core.autocrlf=false archive f9f55f3650d2b913fb3010be91a137f00cdbba44 research/t0_index_alpha/model | tar -xf - -C "$A"
git -c core.autocrlf=false archive b70d3966419b0d2cc2e10767ee3c52f6fbd443b8 research/t0_index_alpha/exec lv2_snapshot_workspace/native third_party/nlohmann-json | tar -xf - -C "$A"
```

Windows 用 git archive --output 指定独立 tar 文件后用 tar -xf 解包。先留口径再核签收。
TASK 指向已签任务目录，OUT 为本机忽略目录 .local-output/t0ia-exec/w23。
第二条重复时加 --receipt-sha 指定第一次回执摘要。

```powershell
& $py -B -m research.t0_index_alpha.exec.after_check $TASK $OUT
& $py -B -m research.t0_index_alpha.exec.after_check $TASK $OUT --plan-sha $PIN
& $py -B scripts/run_windows_pytest.py --log "$OUT/check.log" --timeout 120 -- research/t0_index_alpha/exec/test_after.py -p no:cacheprovider --basetemp "$OUT/tmp/win"
wsl -d sirui-dev-debian12 -- bash research/t0_index_alpha/exec/after_fixture.sh
wsl -d sirui-dev-debian12 -- python3 -B -m unittest -v research.t0_index_alpha.exec.test_after
```

以下为另获机位、同版复核通过后的原机只读命令。须处于项目单锁 guard 内，
固定 W25 二进制和 W25 至 W27 原机路径，归档参数为目录。无需连接数据源。

```bash
python -B -m research.t0_index_alpha.exec.after_compare "$A"
```
