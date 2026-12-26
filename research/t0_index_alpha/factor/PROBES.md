# 前日名册主动探针的独立工程复算

## 唯一主比较

固定 receipt_flow_assumed_1s_exit1120_v1。使用前一交易日全市场名册，假设盘前已知，未验证实际接收。仅以 09:35:05 决策前一秒截断的 15 秒盘口方向为依据。强度严格大于零的一侧为同向，另一侧为同股同刻反向，互斥模拟。全量申请保持原定股数，11:20 单次主动反向退出。不变更阈值、时点或主矩阵。按完整名册报告覆盖。仅两侧都有开仓且分别全部平仓的配对报告条件净额差，明确标为成交后条件选样。没有账户、容量或盈利判优含义。

## 函数复用评核

| 环节 | 采用方式与核查 |
| --- | --- |
| 输入与冻结 | 复用 adapter.dev、GRID、abi.OPEN5M_TIMELY_CUTOFF_NS、run_window.digest、run_adapter.sign 和 file_sha256。参考执行线 e7e23092c 的 assumed.table 与 prior_session_reference.universe。独立按顺序核对 19 时点、双市场四板、双向全键和各层签收。不调用会提前打开成交表的 recover。 |
| 信号 | 按 adapter._concordance 的同向取小规则标量核算，核对双向镜像和摘要。与需要逐帧证明的 standalone.freeze 分开，既有时钟假设不取得正式资格。 |
| 成交 | 参照 prior.hpp 的 prior_entry、reverse 及 prior_session_reference.check_exit。以整数逐档核验价分、股数、费用、冲击和确认，独立联验 11:20 对手方向。accounting.compare 要求整户净值，单股互斥场景不接入。 |
| 资源 | 单线程顺序解压、逐行限长，仅缓存每股两个关键时点；内存随名册线性增长。按日单写者原子签收，本机合成回执放 factor/.verify。覆盖跨日、未来投毒、量价时钟守恒、未平和重入。 |

## 输入、执行与重入

执行侧参考提交 e7e23092c85a52e4324b31413f9e05bdeb5a7e25，两个 Python 驱动的摘要写在 prior_probes.py。工程日只允许 2024-09-25、26、27、30。调用方独立核定名册与日签收的文件摘要。输入根目录下沿用 prior_session_reference/receipt_flow_assumed_1s_exit1120_v1/模式/日期。模式为 snapshot 或 synthetic。仅打开本机已有日片，不取数。

```sh
export PYTHONPATH="$PWD:$PWD/因子/algobench/src:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python -B -m research.t0_index_alpha.factor.prior_probes \
  --day "$DAY" --roster "$ROSTER" --roster-sha256 "$ROSTER_SHA" \
  --input "$EXEC_OUT" --summary-sha256 "$SUMMARY_SHA" --exec-git "$EXEC_SHA" --out "$AUDIT"
```

合成回放把 --exec-git 及其值换成 --synthetic。实源必须另核执行提交和原始时区。一个输出目录只放一个版本的同批日片。日目录在 AUDIT/模式/日期。

1. 先核名册原件、日签收、signals 清单、压缩字节和解压流摘要。三表都核身份、顺序、总行数与逐键覆盖。买卖方向必须使用同一份输入证据。frozen.json 只锁决策前证据，directions_sha256 绑定名册每只证券的 buy、sell、missing 或 neutral，anchors_sha256 绑定锚点原行。无逐帧原文，无法从汇总信号独立证明因子计算完成时刻。
2. 冻结文件回读后才开 probes，最后开 exit1120。按各自决策后 3 至 6 秒实收、事件时刻晚于决策且早于实收、回报延迟 50 毫秒核验。11:20 已提交退出须与同股同刻反向主动探针逐项吻合。普通股 100 股、科创板 200 股，开仓不足整手不提交退出，已开余量计未平。重入重新核原件、冻结文件及复算结果，内容有差异即拒收。
3. audit.json 的 coverage 为唯一名册分母。groups 按市场、板块和实际买卖先分组，同一板块的两个方向各带完整分母，不能相加。all_probes 覆盖所有探针，aligned 和 opposite 分列该方向分别担任同向或反向的样本。paired 以同向开仓方向分组，用同一只股票另一侧作对照。仅 paired.conditional 有净额，无完整闭合配对时为空。不能按是否成交或闭合改变冻结名单。
4. 股数单位为股，金额后缀 cents 表示分，1e7 表示千万分之一元。一分等于 100000 个费用单位。逐档买费为成交分乘 9，卖费乘 59。毛差始终按卖出金额减买入金额。部分退出按开仓先后顺序匹配，pending_entry_cents 是未平部分的开仓原金额，未估值。冲击已含在实际成交金额中，仅作归因。未成原因、逐笔数、两端费用和剩余风险均独立保留。

## 本地合成复验

沿用 WINDOWS.md 的 Python 环境。独立工作树设置 FACTOR_EXEC_PARENT 为执行参照树下 research/t0_index_alpha 的绝对路径，FACTOR_JOIN 指向 join 参照树的相同层级。执行侧 Python 签收函数只在测试目录处理合成字节，不启动原生程序。四个 test_exec_compatibility 均须通过。产物位于 tmp/test_exec_compatibility*/audit/synthetic/日期/，同目录的上游合成分片可供 CLI 复跑。

```powershell
$f='research/t0_index_alpha/factor'
$v="$f/.verify/$([guid]::NewGuid())"
python -B scripts/run_windows_pytest.py --log "$v/test.log" --timeout 150 -- "$f/test_prior_probes.py" "$f/test_standalone.py" "$f/test_window.py" "$f/test_factor.py" "$f/test_adapter.py" -p no:cacheprovider -v --tb=short --basetemp "$v/tmp"
```
