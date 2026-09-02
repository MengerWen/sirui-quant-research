# Cancel Phase Factor Library Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将开盘前五分钟撤单延时的七个相位效应量族落成 24 个可计算、可注册、可回放、可由现有 IC/Rank_IC 流程评价的股票日因子列，并从设计阶段保证计算路径共享、向量化和内存有界。

**Architecture:** 在现有 Open5m 因子库之上增加一个只包含正式相位因子的版本化 overlay；从共享 causal lifecycle 和原始撤单事件一次性生成扁平 NumPy 事件表，以唯一主口径批量生成 Fourier 充分统计。普通 heat-kernel 因子展开 `T×w`，锐度因子使用固定 20ms–50ms 差核且只展开 `T`；因子面板继续由现有 registry、64 列分块、原子提交和评价脚本消费。

**Tech Stack:** Python 3.11、NumPy `bincount/rfft/reduceat`、pandas/pyarrow（仅面板边界）、PyYAML、pytest、现有 `algobench` formal engine、Open5m factor-block/evaluation/result/notebook 流程、Git、SSH/Bash、`scripts/run_guarded.py`。

---

## 0. 本 PLAN 冻结的业务范围

### 0.1 唯一方法依据

统计定义以 `reports/2026-08/2026-08-26-arbitrary-multimodal-circular-phase-methods.md` 的当前版本为准，尤其是第 2、3、4、13、15、16 节。实现时若报告定义和本 PLAN 不一致，停止实施并先修订机器可读合同；不得在代码中默默选择一种解释。

### 0.2 本轮必须落成的七个正式因子族

| 编号 | 正式 family ID | 简称 | 作用与目的 | 展开列数 |
|---|---|---|---|---:|
| 1 | `cph01_cancel_phase_kernel_energy` | `CKE(T,w)` | 检测任意相位是否存在任意可分辨多峰结构。 | 4 |
| 2 | `cph02_cancel_phase_cross_cycle_coherence` | `CCC(T,w)` | 检测同一相位模板是否跨等待周期重复。 | 4 |
| 3 | `cph03_cancel_phase_cross_fitted_total_variation` | `CFTV(T,w)` | 估计跨周期复现的全部异常相位质量，降低多峰数量对二次能量的机械稀释。 | 4 |
| 4 | `cph04_cancel_phase_kernel_attention_energy` | `CKA(T,w)` | 将相位结构的二阶能量相对于全部有效新订单强度进行尺度化。 | 4 |
| 5 | `cph05_cancel_phase_cross_order_kernel_energy` | `CKE_cross_order(T,w)` | 只比较不同订单，防止单订单拆分消息自行制造相位集中。 | 4 |
| 6 | `cph06_cancel_phase_sharp_kernel_energy` | `CKE_sharp(T)` | 使用统一 Fourier 标度的 20ms–50ms 差核测量窄锐结构。 | 2 |
| 7 | `cph07_cancel_phase_cross_order_sharp_kernel_energy` | `CKE_sharp_cross_order(T)` | 在不同订单之间计算同一锐度差核，排除单订单拆包的锐度自贡献。 | 2 |

本组使用独立的撤单相位命名空间 `cph01`—`cph07`，不占用旧因子的 `f` 编号。后续新增同类因子应继续使用下一个可用的 `cph` 编号；实施前必须扫描所有 tracked/untracked registry、PLAN 和报告，发现冲突时停止并重新确认编号。

本 PLAN 的新增 inventory 精确等于上表七个正式族及其 24 个展开列。数学上分母不足时，正式因子值为 `NaN`；数据合同被破坏时任务 fail closed。是否具有 alpha 效力只由后续统一实测的 IC、Rank_IC 及现有稳定性输出判断，本 PLAN 不设置自动保留/淘汰阈值。

## 1. 完整因子矩阵与命名合同

### 1.1 唯一主口径

- 因子可得时点：`09:35:00`。
- 因子窗口：`[09:30:00,09:35:00)`，沿用 `open5m_v1 / win_0930_0935`。
- 事件固定为窗口内每一条合格撤单消息，不另做首次撤单版本。
- 权重固定为等权 count，每条消息权重为 1。
- 方向固定为买卖两侧合并后的 pooled total。
- 订单提交和撤单消息都必须在因子窗口内，不读取 `09:35:00` 及之后的事件。
- 订单年龄带固定为 `[1000ms,10000ms)`；下界包含、上界不含。
- 原始时间使用整数纳秒；`lag_ns = cancel_ts_ns - submit_ts_ns`，必须非负且可被 `10_000_000ns` 整除。
- 只消费现有 formal lifecycle 中通过 count eligibility、生命周期守恒和异常检查的订单；不得为相位因子另造更宽松的有效订单集合。
- 事件订单身份使用现有 canonical identity；若交易所/现有 replay 需要 `(channel_no, order_id)` 才唯一，必须使用复合键，不得只靠 `order_id` 猜测归属。

### 1.2 唯一展开轴

| 维度 | 冻结值 | 定义 |
|---|---|---|
| `age` | `1000_10000ms` | 只使用完整的 `[1s,10s)` 年龄带。 |
| `period` | `500ms`, `1000ms` | 分别对应 `B=50`、`B=100` 个 10ms 相位格。 |
| `kernel` | `heat_20ms`, `heat_50ms`, `sharp_20_50ms` | 前两项是 wrapped-Gaussian 标准差；sharp 是两者在同一 Fourier 标度下的差核。 |
| `window` | `win_0930_0935` | 现有 Open5m 正式窗口。 |

`cph01`—`cph05` 各展开 `2 period × 2 heat kernel = 4` 列；`cph06`—`cph07` 各展开 `2 period × 1 sharp kernel = 2` 列，合计 24 列。事件、权重、方向和年龄带都是冻结定义，不再作为因子轴。

### 1.3 正式列名

固定维度顺序：

```text
<family_id>
__age_1000_10000ms
__period_<500|1000>ms
__kernel_<heat_20ms|heat_50ms|sharp_20_50ms>
__den_<event_pairs|cross_cycle_pairs|cross_fit_cycles|all_orders_squared|cross_order_pairs>
__win_0930_0935
```

完整 24 列清单（不是示例，registry 展开结果必须逐项相等）：

```text
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
```

实现一个唯一 renderer/parser，严格拒绝维度缺失、乱序、大小写、未知 token 和 family/denominator 不匹配。registry 与计算代码不得各自拼字符串。

### 1.4 Registry 版本

新增 `PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml`，以当前 `factor_preregister_intraday_open5m_count_proxy_v3.yaml` 为 base registry，作为完整 Open5m 面板的唯一新入口。独立 overlay 名称是稳定合同，不覆盖或改写 v2/v3。

该 overlay 当前只具备研究 canary 身份。base v3 的 Scheme-B 校准声明为 `research_canary`，并带有 `unapproved_default: true`；因此只允许显式的一日、无标签、study-subset 运行。评价器、结果发布器和标准 launcher 拒绝 Q2 与 full-history 正式运行，Notebook、评价器和结果发布器也不提供该 registry 的隐式默认值。进入正式运行前必须人工选择并冻结以下一种身份：将相位 overlay 改以 v2 为 base（`514 formal + 5 diagnostics = 519`）、批准 v3 Scheme-B 后保留 520 列，或另建同时冻结两项变更的新 registry。该选择不得由运行脚本代替。

当 base v3 的合同保持当前 `491 formal + 5 diagnostics = 496` 时，新 overlay 合同必须为：

```text
legacy_formal_candidates: 491
cancel_phase_formal_candidates: 24
formal_candidates: 515
diagnostics: 5
total_columns: 520
block_columns: 64
```

Loader 必须从 base registry 实际展开数计算总数并同时核对上述冻结值；不得只相信 YAML 中手写计数。

## 2. 统计公式合同

### 2.1 公共 Fourier 规范

对周期 `T`、10ms 相位格数 `B=T/10ms`：

```text
phase_bin_e = (lag_ns / 10_000_000) mod B
cycle_e     = floor(lag_ms / T)
y_b         = count(events where phase_bin_e == b)
Z_h         = rfft(y)[h], h=1,...,B/2
m_h         = 2 for h < B/2, else 1
g_h,w       = exp(-2*pi^2*(h*w/T)^2)
G_w         = sum_h m_h*g_h,w
```

FFT 正负号不影响 `|Z_h|²`。等权 count 口径下 `W=n`、`S2=n`；`S2` 仍是原始事件对角项，不能用 `sum_b y_b²` 替代。有限样本负值必须保留，不截零、不取平方根。

### 2.2 `cph01 / CKE`

```text
W          = n
S2         = n
D_pair     = n*(n-1)
numerator  = sum_h m_h*g_h,w*(|Z_h|^2 - S2)
CKE(T,w)   = numerator / (D_pair * G_w)
```

当 `D_pair <= 0` 时输出 `NaN`。同相位的至少两个事件必须得到 1；相位 iid uniform 时重复模拟均值应接近 0。

### 2.3 `cph02 / CCC`

对年龄带中的完整周期构造 `Z_c,h` 和消息数 `n_c`：

```text
D_cycle    = n^2 - sum_c n_c^2
numerator  = sum_h m_h*g_h,w*(|sum_c Z_c,h|^2 - sum_c |Z_c,h|^2)
CCC(T,w)   = numerator / (D_cycle * G_w)
```

`T=500ms` 的完整 cycle 为 2..19，`T=1000ms` 为 1..9。只有一个非空周期或 `D_cycle <= 0` 时输出 `NaN`，不能置零。分子只能包含不同 cycle 的事件对。

### 2.4 `cph03 / CFTV`

完整 cycle 固定按奇偶分为 A/B，不使用逐日随机 hash。对每一半的相位计数归一化为概率向量，并用同一 heat kernel 作圆周平滑：

```text
p_A,w      = circular_heat_smooth(y_A / n_A, g_h,w)
p_B,w      = circular_heat_smooth(y_B / n_B, g_h,w)
u          = 1/B
s_A        = sign(p_A,w - u), with sign(0)=0
s_B        = sign(p_B,w - u), with sign(0)=0
L_A_to_B   = 0.5 * sum_b s_A[b] * (p_B,w[b] - u)
L_B_to_A   = 0.5 * sum_b s_B[b] * (p_A,w[b] - u)
CFTV(T,w)  = 0.5 * (L_A_to_B + L_B_to_A)
```

`n_A=0` 或 `n_B=0` 时输出 `NaN`。不取绝对值、不截零；A/B 互换必须数值不变。T=500ms 和 T=1000ms 均使用实际 cycle parity，不能按事件行号拆分。

### 2.5 `cph04 / CKA`

令 `D_all` 为 Open5m 窗口内现有 count 口径的全部有效去重新订单数，复用 CKE 的未除 pair denominator 的 heat-kernel 分子：

```text
numerator  = sum_h m_h*g_h,w*(|Z_h|^2 - n)
CKA(T,w)   = numerator / (D_all^2 * G_w)
           = CKE(T,w) * n*(n-1) / D_all^2
```

`D_all<=0` 或 `n<2` 时输出 `NaN`。不得开根号、截零或改用撤单消息数充当全部订单分母。

### 2.6 `cph05 / CKE_cross_order`

令每个订单的频谱与消息数为 `Z_o,h`、`n_o`：

```text
D_order    = n^2 - sum_o n_o^2
numerator  = sum_h m_h*g_h,w*(|Z_h|^2 - sum_o |Z_o,h|^2)
CKE_xord   = numerator / (D_order * G_w)
```

只有一个有消息的订单或 `D_order <= 0` 时输出 `NaN`。同一订单内无论有多少撤单消息，都不能为跨订单分子贡献事件对。

### 2.7 `cph06 / CKE_sharp`

固定差核系数与统一归一化：

```text
d_h            = g_h,20 - g_h,50
G_sharp        = sum_h m_h*d_h
numerator      = sum_h m_h*d_h*(|Z_h|^2 - n)
CKE_sharp(T)   = numerator / (n*(n-1)*G_sharp)
```

对全部合法频率必须有 `d_h>0`。`T=500ms` 的 `G_sharp=5.9841342020`，`T=1000ms` 的 `G_sharp=11.9682684051`。它必须满足：

```text
CKE_sharp = (G20*CKE_20 - G50*CKE_50) / (G20-G50)
```

不得实现为 `CKE_20-CKE_50`。同相位事件的 sharp 必须为 1；`n<2` 时为 `NaN`。

### 2.8 `cph07 / CKE_sharp_cross_order`

复用跨订单 self-spectrum 和同一个 sharp kernel：

```text
D_order          = n^2 - sum_o n_o^2
numerator        = sum_h m_h*d_h*(|Z_h|^2 - sum_o |Z_o,h|^2)
CKE_sharp_xord   = numerator / (D_order*G_sharp)
```

只有一个有消息的订单或 `D_order<=0` 时输出 `NaN`。普通 sharp 与跨订单 sharp 共享事件表、pooled spectrum、`d_h` 和 `G_sharp`。

## 3. 效率与资源设计合同

以下约束来自 `D:\MG\！Internship\BUILD\汇报\content\daily\2026-07-22.md`、`2026-07-29.md`、`2026-08-06.md` 中已经验证过的提速原则，本轮作为代码验收条件，而不是等测速后再补：

1. 每股票日只做一次 canonicalize、window split、prestate 和 lifecycle replay；相位因子必须消费共享产物。
2. 从 lifecycle/order arrays 与原始 cancel rows 一次生成扁平 NumPy 事件表；禁止按 24 个输出列重复遍历 pandas 行或嵌套 `cancel_events` Python object。
3. 使用整数 `int64` 纳秒和格点，禁止先转浮点秒再取模。
4. 每个 `T` 只构建一次 cycle-phase 直方图并做一次 `rfft`；20/50ms heat 与 sharp 只对共享频谱作不同 dot product。
5. CKE、CKA 与 sharp 共享 pooled spectrum 和去对角能量；CCC 直接复用 `sum_c Z_c,h`，不再做 pooled FFT。
6. CFTV 复用同一 cycle-phase 计数和缓存 heat filter，只增加两组固定 A/B 圆周平滑，不重新抽取事件。
7. kernel 表 `(m_h,g_h20,g_h50,d_h,G20,G50,Gsharp)` 按 T 进程级只读缓存，不能逐股票重复创建。
8. 跨订单 heat/sharp 共享同一 self-spectrum；按排序后的订单块累计，禁止分配 `全日订单数 × B` 的永久 dense tensor。
9. 中间产物只在内存中归约为 24 个标量，不落盘、不再读回；factor block 仍按现有 64 列发布。
10. 不新增逐因子 pandas DataFrame copy/sort/merge，不在内层循环创建 Python dict 列表。
11. worker 数、单 worker 内存和任务队列仍由现有正式流水线控制；相位模块不得自行启动嵌套多进程。
12. 正确性 oracle 可以使用小样本 `O(n²)` 代码，但 production path 严禁事件对枚举。

本次实现阶段不做单日速度实测，也不把合成 microbenchmark 当作真实性能证据。所有因子完成后，统一正式任务才记录 wall time、CPU、RSS 和吞吐；此前只通过结构测试保证没有明显的重复计算和无界分配。

## 4. Task 1：安全基线与 registry 编号门禁

**Files:**

- Read: `CONTEXT.md`
- Read: `reports/2026-08/2026-08-26-arbitrary-multimodal-circular-phase-methods.md`
- Read: `PLAN/factor_preregister_intraday_open5m_count_proxy_v3.yaml`
- Read: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Test: `因子/algobench/tests/test_open5m_proxy_registry.py`

**Step 1: 记录且保留本地状态**

```powershell
git rev-parse HEAD
git branch --show-current
git status --short
```

把输出记入实现日志。不得 reset、clean、stash、删除或覆盖既有修改；不得创建额外本地 worktree。

同时为每个计划修改文件记录 baseline clean/dirty。下文的整文件 `git add -- <path>` 只适用于 baseline clean 文件；baseline 已修改的文件必须用 `git add -p -- <path>` 只暂存本任务 hunk，并用 `git diff --cached` 与 `git diff` 分别核对。若本任务与既有修改落在同一不可安全拆分的 hunk，立即停止协调，不得把既有改动夹带进 commit。

**Step 2: 检查编号和 overlay 名称未冲突**

```powershell
rg -n "f1(3[6-9]|4[0-2])_" PLAN reports 因子 scripts
Test-Path -LiteralPath 'PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml'
```

预期：除本 PLAN 的设计说明外没有正式 registry 占用，目标 overlay 尚不存在。发现冲突立即停止并请求人工重新编号。

**Step 3: 写失败测试**

在 `test_open5m_proxy_registry.py` 增加：

- overlay 精确展开 24 个相位正式列；
- family 展开分别为 4/4/4/4/4/2/2；
- 总 inventory 为 515 formal + 5 diagnostics；
- 新增 inventory 与第 1.2 节的 24 列精确相等；
- full-name 全局唯一且顺序确定；
- base registry hash 参与 overlay hash；
- family 编号冲突、错误计数、错误 denominator fail closed。

**Step 4: 运行并确认失败**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_open5m_proxy_registry.py' -q
```

预期：因 overlay、phase schema/renderer 尚未实现而失败，而不是 import 或环境错误。

## 5. Task 2：实现机器可读 registry 与唯一命名器

**Files:**

- Create: `PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml`
- Create: `因子/algobench/src/algobench/cancel_phase_registry.py`
- Modify: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Modify: `因子/algobench/tests/test_open5m_proxy_registry.py`

**Step 1: 冻结 YAML axes**

YAML 只列 family、固定口径、`period/kernel` axes、正式状态、denominator 和 output contract；heat 家族展开两个 bandwidth，sharp 家族只展开固定差核，使用 loader 生成 24 列，禁止手写 24 行。`formal_preregister_loader.py` 保持 v2/v3 兼容，同时增加 overlay loader。

**Step 2: 实现 renderer/parser**

在 `cancel_phase_registry.py` 定义不可变 `CancelPhaseFactorSpec`、axis 常量、`render_cancel_phase_column`、`parse_cancel_phase_column` 和精确展开顺序。输出顺序固定为 family → age → period → kernel；renderer 必须拒绝 heat family 配 sharp kernel 或 sharp family 配 heat kernel。

**Step 3: 运行 registry 测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_open5m_proxy_registry.py' -q
```

预期：新增测试通过，原 v2/v3 合同测试不变。

**Step 4: 提交本任务**

仅在确认 staged diff 不含用户已有无关修改后：

```powershell
git add -- 'PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml' '因子/algobench/src/algobench/cancel_phase_registry.py' '因子/algobench/src/algobench/formal_preregister_loader.py' '因子/algobench/tests/test_open5m_proxy_registry.py'
git diff --cached --check
git diff --cached --name-only
git commit -m "feat: register open5m cancel phase factors"
```

## 6. Task 3：建立小样本参考 oracle 和已知答案测试

**Files:**

- Create: `因子/algobench/src/algobench/cancel_phase_factors.py`
- Create: `因子/algobench/tests/test_cancel_phase_factors.py`

**Step 1: 先写失败测试**

测试必须覆盖：

1. `T=500/1000` 的 B、频率重数、20/50ms heat kernel、差核及三个归一化常数；
2. FFT 版 CKE 与显式 `e != f` 的 `O(n²)` oracle 一致；
3. CCC 与显式 `cycle_e != cycle_f` oracle 一致；
4. CFTV 使用实际 cycle parity 拆 A/B，A/B 互换不变；A 侧独有峰不能在 B 侧兑现，A/B 共享峰为正，任一侧无支持时为 NaN；
5. CKA 精确满足 `CKE*n*(n-1)/D_all²`，其中 `D_all` 来自共享 Open5m 有效去重新订单集合；
6. cross-order CKE 与显式 `order_e != order_f` oracle 一致；
7. CKE_sharp 与差核 `O(n²)` oracle 及 `G20/G50` 换算恒等式一致，不能等于成品 `CKE_20-CKE_50`；
8. cross-order sharp 与显式 `order_e != order_f` 差核 oracle 一致；
9. 两个及以上事件全部同相位时 CKE、CKE_sharp 均为 1；
10. 所有七族在适用定义下满足相位循环平移不变；
11. 固定 seed 的 uniform 重复模拟中 CKE、CCC、CKA、CFTV 与两个 sharp 族的样本均值在预声明容差内接近 0；
12. 所有统计量的有限样本负值原样保留；
13. 单事件、单非空周期、单订单跨订单版及 CFTV 半样本为空时按各自合同返回 NaN；
14. 一周期爆发但其他周期不复现时 CKE 高而 CCC、CFTV 不高；
15. 多周期重复任意多峰模板时 CKE、CCC、CFTV 均为正；
16. 同订单拆成多消息能提高普通 CKE/sharp，但不会独自令两个 cross-order 家族有值；
17. 支持量相同的窄峰相对宽缓包络产生更高 CKE_sharp；
18. off-grid lag、错误周期/kernel、错误 family/kernel 组合抛出明确异常。

**Step 2: 运行并确认失败**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_cancel_phase_factors.py' -q
```

**Step 3: 实现最小纯 NumPy 核心**

生产 API 接受扁平 typed arrays，只返回按 spec 有序的 24 个 float64 因子值。测试 oracle 可以留在 test 文件中，production module 不暴露 `O(n²)` 路径。

**Step 4: 运行测试并提交**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_cancel_phase_factors.py' -q
git add -- '因子/algobench/src/algobench/cancel_phase_factors.py' '因子/algobench/tests/test_cancel_phase_factors.py'
git diff --cached --check
git commit -m "feat: compute cancel phase kernel statistics"
```

## 7. Task 4：一次性向量化事件抽取

**Files:**

- Modify: `因子/algobench/src/algobench/cancel_phase_factors.py`
- Modify: `因子/algobench/tests/test_cancel_phase_factors.py`
- Reference only: `因子/algobench/src/algobench/cancel_lag_distribution.py`
- Reference only: `因子/algobench/src/algobench/formal_lifecycle.py`

**Step 1: 写事件表失败测试**

合成 lifecycle + canonical cancel rows，逐项断言：

- 复合订单键正确归属；
- `[1s,10s)` 边界为左闭右开；
- `09:35` cutoff 严格；
- 每条合格撤单消息恰好生成一个等权事件；
- 生命周期异常或 count eligibility false 按既有合同剔除或 fail closed；
- 10ms off-grid 不被静默取整；
- 事件表的 phase/cycle/order 索引为连续 NumPy 数组，无 object dtype。

**Step 2: 实现 `CancelPhaseEventTable`**

优先从 canonical cancel rows 与共享 lifecycle/order columns 通过 sort/searchsorted/reduce 构建；`cancel_lag_distribution.reduce_cancel_lags_from_lifecycle` 只作为时间语义参考，不复用其逐行 Python hot path。

**Step 3: 运行测试并提交**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_cancel_phase_factors.py' -q
git add -- '因子/algobench/src/algobench/cancel_phase_factors.py' '因子/algobench/tests/test_cancel_phase_factors.py'
git diff --cached --check
git commit -m "feat: extract cancel phase events once"
```

## 8. Task 5：锁定共享计算和有界内存结构

**Files:**

- Modify: `因子/algobench/src/algobench/cancel_phase_factors.py`
- Modify: `因子/algobench/tests/test_cancel_phase_factors.py`

**Step 1: 写结构性效率测试**

不测 wall time；通过 spy/counter 和分配上界断言：

- 每个 T 最多一次 cycle-phase `rfft`；
- 20/50ms heat 与 sharp 复用同一频谱和 kernel cache；
- CKE、CKA、sharp 复用 pooled spectrum，CCC 复用 pooled cycle spectrum；
- CFTV 复用 cycle-phase 计数，A/B 的两个 heat 平滑不得重新抽取或排序事件；
- cross-order heat/sharp 共享 order self-spectrum，最大 dense 第一维不超过配置的 order block size；
- 24 列全部来自一次 `compute_cancel_phase_bank` 调用；
- 输入行数增加时临时 block 上界不随总订单数乘 B 永久增长。

**Step 2: 实现共享 kernel cache 和 batch reducer**

使用进程级不可变 kernel cache；cycle×phase 用组合整数 key + `np.bincount`；cross-order 按稳定排序的订单段分块累计 self-spectrum。默认 block size 只作为内存实现参数，不改变数值定义，并写入单元测试验证不同 block size bitwise/严格容差一致。

**Step 3: 完整数值回归**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_cancel_phase_factors.py' -q
```

预期：oracle、边界和结构性效率测试全部通过；不生成任何性能结论。

**Step 4: 提交**

```powershell
git add -- '因子/algobench/src/algobench/cancel_phase_factors.py' '因子/algobench/tests/test_cancel_phase_factors.py'
git diff --cached --check
git commit -m "perf: share cancel phase sufficient statistics"
```

## 9. Task 6：接入 formal engine 和现有 factor blocks

**Files:**

- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_proxy_bank.py`
- Modify: `因子/algobench/src/algobench/formal_preregister_loader.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`
- Modify: `因子/algobench/tests/test_formal_proxy_bank.py`
- Modify: `因子/algobench/tests/test_formal_proxy_panel.py`

这些文件在实施时可能已有其他任务修改。每次编辑前重新读取当前 diff，按当前实现合并；不得覆盖或回退用户/其他任务改动。

**Step 1: 写集成失败测试**

- engine 的 lifecycle/canonical event build count 仍为 1；
- phase bank 恰好调用 1 次且接收共享对象；
- registry 顺序、结果 dict、telemetry `formal_columns`、64 列 block manifest 完全一致；
- 总列数 520，正式列 515，诊断列仍为原 5 个；
- 任一 stock-day 输出缺列、多列、乱序或非 scalar 立即失败；
- phase NaN 可进入面板但 schema 保持 float64；
- 旧 v2/v3 registry 运行不要求 phase bank，保持兼容。

**Step 2: 接入共享工作区**

在 engine 的 stock-day workspace 中增加一个 `get_or_compute` phase artifact，输入现有 lifecycle、canonical window events、有效去重新订单数 `D_all` 和 overlay specs。phase factor values 在 proxy-bank 最终组装处按 registry manifest 顺序插入 formal candidates，原 5 个 diagnostics 仍位于末尾。

**Step 3: 保持发布合同**

复用现有 factor-block 原子提交、registry hash、component hash 和 64 列 block。不得新增中间 phase parquet、pickle 或 scratch dump。

**Step 4: 运行集成测试**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_formal_proxy_bank.py' '因子/algobench/tests/test_formal_proxy_panel.py' '因子/algobench/tests/test_formal_engine.py' -q
```

**Step 5: 提交**

```powershell
git add -- '因子/algobench/src/algobench/formal_engine.py' '因子/algobench/src/algobench/formal_proxy_bank.py' '因子/algobench/src/algobench/formal_preregister_loader.py' '因子/algobench/tests/test_formal_engine.py' '因子/algobench/tests/test_formal_proxy_bank.py' '因子/algobench/tests/test_formal_proxy_panel.py'
git diff --cached --check
git commit -m "feat: publish cancel phase factors in open5m bank"
```

## 10. Task 7：融合现有 IC/Rank_IC 评价体系

**Files:**

- Modify: `scripts/evaluate_open5m_count_proxy_bank.py`
- Modify: `因子/algobench/tests/test_evaluate_open5m_count_proxy_bank.py`
- Modify: `scripts/build_open5m_count_proxy_notebooks.py`
- Modify: `因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py`

**Step 1: 写评价失败测试**

测试构造至少 31 只股票、3 个交易日和包含 phase factor 的 synthetic block，断言：

- evaluator 从 overlay registry 自动得到 520 列，不手写 factor list；
- phase 正式列与旧正式列使用相同标签 `ret_intraday_vwap_0944_0945_from_d1_0935_last`；
- 输出每因子每日 Pearson IC 和 Spearman Rank_IC；
- summary 继续给出现有 mean IC、mean Rank_IC 和未年化 Rank_IC ICIR；
- 单日 canary 的 ICIR 仍为 NaN；
- NaN 因子按现有最小 30 名规则处理，不用 0 填充；
- evaluator 不按 IC/Rank_IC 自动修改 registry status，不应用研究阈值；
- registry hash、factor count、日期范围与 factor block manifest 不一致时 fail closed；
- notebook index 精确包含新增 24 个正式列。

**Step 2: 泛化 metadata，不复制评价逻辑**

保留现有 `daily_cross_sectional_ics` / `summarise_daily_ics` 作为唯一 IC 计算路径。metadata 从 overlay manifest 读取 family/period/kernel；不得为 phase 因子另写一套相关系数算法。

**Step 3: 保持人工结论**

Notebook 继续显示日度 IC、Rank_IC、累计诊断和 summary；人工判断留空。程序只报告结果，不写“有效/无效”。

**Step 4: 运行测试并提交**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_evaluate_open5m_count_proxy_bank.py' '因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py' -q
git add -- 'scripts/evaluate_open5m_count_proxy_bank.py' '因子/algobench/tests/test_evaluate_open5m_count_proxy_bank.py' 'scripts/build_open5m_count_proxy_notebooks.py' '因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py'
git diff --cached --check
git commit -m "feat: evaluate cancel phase factors with shared IC pipeline"
```

## 11. Task 8：更新正式 launcher 与结果验收合同

**Files:**

- Modify: `scripts/render_open5m_count_proxy_bank_launcher.py`
- Modify: `scripts/run_open5m_count_proxy_bank_server_task.sh`
- Modify: `scripts/run_open5m_count_proxy_bank_resume_server_task.sh`
- Modify: `scripts/build_open5m_count_proxy_bank_result.py`
- Modify: `因子/algobench/tests/test_open5m_count_proxy_server_task.py`
- Create or Modify: `因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py`

**Step 1: 写失败测试**

锁定：

- launcher 显式传入 phase overlay registry，不依赖旧 v2 默认值；
- panel、evaluation、result builder 使用同一 registry path/hash；
- result JSON 报告 515 formal、5 diagnostics、520 total；
- phase family 计数 4/4/4/4/4/2/2；
- 结果验收仍检查 exact revision、guard exit code、watchdog、100G、OOM、block inventory、日期、标签和 output 文件；
- 不创建 phase 中间落盘目录；
- formal-results 只创建易读符号链接。

**Step 2: 修改 launcher/result contract**

不要修改 guard 的 `memory-max 100G`。进度路径必须是真实日 shard/manifest，而不是远程 FUSE 临时文件。resume 只能复用 manifest 完整且 registry hash/revision 完全相同的日。

**Step 3: 运行测试并提交**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_open5m_count_proxy_server_task.py' '因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py' -q
git add -- 'scripts/render_open5m_count_proxy_bank_launcher.py' 'scripts/run_open5m_count_proxy_bank_server_task.sh' 'scripts/run_open5m_count_proxy_bank_resume_server_task.sh' 'scripts/build_open5m_count_proxy_bank_result.py' '因子/algobench/tests/test_open5m_count_proxy_server_task.py' '因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py'
git diff --cached --check
git commit -m "feat: bind phase registry to formal open5m runs"
```

## 12. Task 9：本地完整正确性回归、commit 和 push

**Step 1: 运行目标测试集**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests/test_cancel_phase_factors.py' '因子/algobench/tests/test_open5m_proxy_registry.py' '因子/algobench/tests/test_formal_proxy_bank.py' '因子/algobench/tests/test_formal_proxy_panel.py' '因子/algobench/tests/test_formal_engine.py' '因子/algobench/tests/test_evaluate_open5m_count_proxy_bank.py' '因子/algobench/tests/test_build_open5m_count_proxy_notebooks.py' '因子/algobench/tests/test_open5m_count_proxy_server_task.py' '因子/algobench/tests/test_build_open5m_count_proxy_bank_result.py' -q
```

**Step 2: 运行受影响包回归**

```powershell
& 'D:\miniconda\python.exe' -m pytest '因子/algobench/tests' -q
```

若全包测试耗时过长，可以分组执行，但最终必须有全部分组的退出码；不得把未执行写成通过。

**Step 3: 静态检查**

```powershell
git diff --check
git status --short
git log -1 --oneline
```

核对原有无关修改仍在，且任务文件没有遗漏未提交内容。

**Step 4: push 并冻结 revision**

```powershell
git push origin HEAD:main
$EXPECTED_REVISION = git rev-parse HEAD
$EXPECTED_REVISION
```

如果 push 因远端前进失败，先 `git fetch origin` 并审查差异；不得 force push、reset 或覆盖远端。记录业务运行 revision、当前本地 HEAD 和 branch。

## 13. Task 10：所有因子完成后统一服务器正式运行与性能实测

此任务明确延后到全部因子代码完成后执行。不得为本相位因子单独挑一天测速，也不得把本地合成测试速度写成实测性能。

本节以人工批准正式 registry 为前置条件。当前 research-canary overlay 只能运行一日无标签 canary；Q2、full-history、resume、评价和正式结果发布均保持关闭。

### 13.1 服务器部署前门禁

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git ls-remote --exit-code origin refs/heads/main
git status --short
'@
$remoteScript | ssh sirui-server bash -s
```

GitHub 认证失败或服务器 checkout 非 clean 立即停止；禁止用 scp、bundle、reset、clean、stash 或手工复制绕过。

### 13.2 部署精确 revision

把 `<EXPECTED_REVISION>` 替换为 Task 9 记录的 40 位 SHA：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
git fetch --prune origin
git switch main
git pull --ff-only origin main
test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
test -z "$(git status --porcelain=v1)"
pgrep -af 'run_guarded.py|run_formal_panel|open5m_count_proxy|cancel_phase' || true
'@
$remoteScript | ssh sirui-server bash -s
```

发现已有重任务时停止启动并记录进程；不得抢占 heavy_task lock。

### 13.3 正式根目录

使用唯一 RUN_ID，示例：

```text
RUN_ID=open5m-all-factors-full-history-<EXPECTED_REVISION前12位>-<UTC时间>
RUN_ROOT=/home/wenjie/hdd-store/outputs/sirui/<RUN_ID>
SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui/<RUN_ID>
```

`formal-results` 仅创建指向最终易读结果的符号链接，不直接承载计算输出。不得覆盖已有 output/scratch。

### 13.4 保存 launcher 并通过 guard 启动

launcher 必须保存为 `<RUN_ROOT>/launcher.sh`，内部 source `scripts/server-env.sh`，调用已经测试的 Open5m formal launcher，并显式传入：

- exact `EXPECTED_REVISION`；
- `PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml`；
- 与现有评价合同一致的 `full_history=2025-01-02..2026-06-30`；
- 同一 date/universe/label/resource 配置；
- output root 和 scratch root 分离；
- 真实 progress manifest 路径。

launcher 中每个重业务阶段必须保持以下 guard 合同；若受测 server-task 脚本已经内置完全相同的 guard，不得再套第二层相同 heavy-task lock：

```bash
python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "<TIMEOUT>" \
  --watchdog-check-interval 30 \
  --watchdog-path "<PROGRESS_PATH>" \
  --watchdog-cpu-progress \
  -- <BUSINESS_COMMAND>
```

使用：

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

立即返回 PID、RUN_ROOT、output、scratch、launcher/formal log、guard manifest、result JSON 和运行 revision。

### 13.5 监控

每 30—50 秒短 SSH 检查：

- launcher PID 与 guard/business 子进程；
- CPU、RSS；
- `formal.log` 尾部；
- guard manifest；
- 真实 day shard/factor-block/evaluation 进度路径。

日志短暂无新增不等于失败。只有 watchdog triggered、OOM、非零退出或长期 CPU/进度路径均无变化才判失败。发现失败后，只有 revision、registry hash 和 manifest 合同完全一致的已完成日可以复用。

### 13.6 完成验收

必须同时检查：

1. `FORMAL_STUDY_RESULT.json` 和 `EVALUATION_RESULT.json` status；
2. guard exit code=0、watchdog 未触发、OOM=0、memory max=100G；
3. 515 formal、5 diagnostics、520 total，phase family 4/4/4/4/4/2/2；
4. 每日 block registry hash、列顺序、64 列 component manifest；
5. 评价标签、日期、股票池与旧因子完全一致；
6. 每个新增因子均存在 daily IC、Rank_IC 和 period summary，允许因数学分母不足出现 NaN，但不能整族无输出而不报错；
7. output 文件完整且 scratch 无无法解释的 orphan；
8. launcher 和重任务均退出；
9. 服务器 checkout clean 且 HEAD 仍为业务 revision；
10. 本地任务改动已 commit/push，原有无关修改保持不变。

性能证据仅在这一统一全因子运行中报告：guard wall seconds、CPU time/利用率、peak RSS、完成 stock-days、stock-days/hour、factor columns/second。不得把总耗时简单按单日机械外推；如果报告外推，必须与实测分栏并写明假设。

### 13.7 证据哈希

只对实际存在且属于本次合同的文件写哈希：

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RESULT_JSON>"
)

mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

若存在正式 comparison JSON 或确实生成的 evidence tar，再显式加入数组；不得无条件写死不存在的 `single_day_benchmark_evidence.tar.gz`。SHA-256 只证明文件未改动，不替代数值和业务正确性验证。

## 14. 最终交付清单

实施完成后的汇报必须分开列出：

1. 业务运行 revision；
2. 当前服务器 HEAD；
3. 当前本地 HEAD；
4. 正确性证据：oracle、已知答案、集成测试、registry/block/result 合同；
5. 统一全因子任务的实测性能；
6. 未执行或证据不足项；
7. 任何机械外推及其假设；
8. 未经人工批准的默认值；
9. 所有 output、scratch、launcher、formal log、guard、result JSON、evaluation 和 SHA256SUMS 路径。

不得把 CKE/CCC 命名或解释为“算法单占比”或因果识别结果。最终只陈述它们分别测量任意相位结构、跨周期重复结构和跨订单结构；预测有效性由同口径 IC/Rank_IC 实测决定。
