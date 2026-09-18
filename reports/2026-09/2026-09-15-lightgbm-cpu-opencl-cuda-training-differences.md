# LightGBM 在 CPU、OpenCL GPU 与 CUDA 上训练为何会不同

> 资料核验日期：2026-09-15
> 范围：解释训练后端差异，解读本项目已经观察到的结果，并设计后续诊断。本文没有启动计算、修改模型或重新定标。

## 先回答问题

这是真的。把同一份数据、同一组超参数交给 LightGBM 的 CPU 和 CUDA 后端，不能预期得到逐位相同的模型，也不能只凭 `seed` 相同就认为两边应该完全一致。

原因分三层：

1. CPU、`device_type="gpu"` 和 `device_type="cuda"` 走的不是同一套训练实现。OpenCL GPU 只把直方图计算放到 GPU，CUDA 则把整个训练过程放到 GPU；CUDA 是单独实现的后端。[LightGBM 安装文档](https://lightgbm.readthedocs.io/en/latest/Installation-Guide.html#build-cuda-version)
2. 树在每个节点都要比较很多候选切分。并行求和顺序、浮点舍入或梯度量化只要让两个非常接近的候选交换先后，树就可能从这一层开始走向不同结构。后续每棵树又建立在前面模型的残差上，差异会继续传递。LightGBM 维护者也把 CPU/CUDA 差异解释为不同并行程度下的浮点误差累积，并认为这种现象本身是预期的。[维护者说明](https://github.com/lightgbm-org/LightGBM/issues/6055#issuecomment-1685575205)
3. 本项目还启用了 `use_quantized_grad=true`。这会再把梯度和 Hessian 离散成整数档位，训练不再是普通的全精度路径。[参数文档](https://lightgbm.readthedocs.io/en/latest/Parameters.html#use_quantized_grad)

所以，“GPU 会不会有问题”要拆成两个问题：

- **正常差异**：后端实现、并行归约顺序和数值精度不同，模型不逐位相同。
- **实现缺陷或配置风险**：某个版本的 CUDA/量化路径确实可能有 bug。LightGBM 官方仓库截至本文日期仍有相关未合并修复，必须核对本项目的版本、提交和触发条件，不能把所有差异都归为正常误差。

## 本项目目前知道了什么

下面三项来自上游任务已经复核的项目实测；本文没有重新跑模型：

| 项目观察 | 数值 |
|---|---:|
| 正式 CUDA 结果的 RankIC | `0.006065` |
| 事后 CPU 结果的 RankIC | `0.012216` |
| 两套预测的最大绝对差 | `1.3908131887` |

正式配置可在[项目配置](../../因子/algobench/configs/intraday_ml_numerical_algorithms_v2_no_rf.json)中看到：`device_type="cuda"`、`use_quantized_grad=true`、`num_grad_quant_bins=256`、`stochastic_rounding=false`、`quant_train_renew_leaf=false`。事后 CPU 路径则是 `device_type="cpu"`、`use_quantized_grad=false`。因此，现有结果至少同时改变了训练后端和梯度量化开关，并不是只改 `device_type` 的纯后端对照。项目计划还要求 CUDA 同 seed 逐位重复门，并明确不同后端不得直接宣称完全可复现，见[实施计划](../../PLAN/2026-08-04-51个count因子机器学习与结构诊断实施计划.md)。本任务另给出 `max_bin=255`。

这些观察能确认两件事：

- CPU 与 CUDA 在本项目里没有产生等价预测；差异已经传到了业务指标。
- CPU RankIC 的点估计比 CUDA 高 `0.006151`，约为 CUDA 的 `2.01` 倍。

它们还不能确认：

- 不能确认 CPU 模型就是“正确答案”。它是事后对照，而且相对正式模型同时改变了后端和梯度量化开关。
- 不能只用最大绝对差 `1.3908131887` 判断差异是否普遍。它可能来自一个极端样本，也可能掩盖大量排序互换；至少还要看绝对差的均值、P95/P99、CPU/CUDA 预测的 Spearman 相关、每日头尾组合重合度和逐日 RankIC 差。
- 不能确认差异由 CUDA 后端、梯度量化、数据/特征对齐或版本差异中的哪一个单独造成。现有比较已知同时改变了后端和梯度量化，还可能改变了执行环境。
- 不能因为事后 CPU 结果更高，就用已经看过的正式评价期选择 CPU。这会把正式评价期变成新的调参集。当前差异适合作为完整性诊断信号，不宜直接变成模型选择证据。

## LightGBM 到底在哪一步容易分叉

LightGBM 训练一棵树时，可以把流程想成下面这样：

1. 先把每个连续特征切成有限个桶。`max_bin=255` 表示每个特征最多使用约 255 个离散桶；LightGBM 的直方图算法随后按桶统计，而不是反复扫描所有原始连续值。[算法说明](https://lightgbm.readthedocs.io/en/latest/Features.html#optimization-in-speed-and-memory-usage)
2. 当前模型对每条样本算出误差，再得到梯度和 Hessian。它们分别表示“下一步往哪边修”和“修多大更合适”。
3. 对每个特征、每个桶，把落入这里的样本梯度和 Hessian 加起来，形成直方图。
4. 枚举候选切分，比较增益，选出最好的一个。
5. 样本被分到左右叶子，算出叶子输出，再继续长树；下一棵树会基于已经改变的预测重新计算梯度。

假设某个节点有两个候选切分，增益分别是 `0.5000001` 和 `0.5000002`。CPU 先按线程 A、B、C 的顺序归约，CUDA 同时让大量线程分块求和。浮点加法不满足严格的结合律，最后几位可能不同。如果第二个候选在 CUDA 上被算成略小，第一个候选就会胜出。切分一换，进入左右叶子的样本就变了，后面的差异不再只是“小数点最后一位”。

这也是为什么排序指标会很敏感。RankIC 不关心预测值本身差多少，只关心横截面顺序。大量股票的分数靠得很近时，数值变化很小也可能交换很多名次；反过来，一个离群点造成很大的最大绝对差，也不一定明显改变全体排序。

## 三种后端不是一回事

| 后端 | 实际做法 | 数值与复现特点 | 与梯度量化的关系 |
|---|---|---|---|
| `cpu` | 全流程在 CPU；功能覆盖最完整 | `deterministic=true` 只对 CPU 提供稳定性合同；文档还要求配合固定 `force_col_wise` 或 `force_row_wise` | 支持 `use_quantized_grad` |
| `gpu` | 传统 OpenCL 实现；只在 GPU 上算直方图，其余训练仍在 CPU | 默认使用 32 位浮点累加；`gpu_use_dp=true` 可改为 64 位，但会变慢 | 不支持 `use_quantized_grad` |
| `cuda` | 单独实现；整个训练过程放在 NVIDIA CUDA GPU 上 | 当前全精度路径只支持双精度；`gpu_use_dp` 对它不起作用。`deterministic=true` 不受支持，运行时会警告 GPU 结果仍可能不确定 | 支持 `use_quantized_grad`，但走专门的 CUDA 量化实现 |

来源：[核心参数](https://lightgbm.readthedocs.io/en/latest/Parameters.html#core-parameters)、[GPU 参数](https://lightgbm.readthedocs.io/en/latest/Parameters.html#gpu-parameters)、[CUDA 构建说明](https://lightgbm.readthedocs.io/en/latest/Installation-Guide.html#build-cuda-version)。

这里有两个容易混淆的参数：

- `max_bin=255` 切的是**特征值**，决定“股价、成交量、因子值分别落到哪个特征桶”。
- `num_grad_quant_bins=256` 切的是**梯度和 Hessian**，决定“每条样本当前的修正信号落到哪个梯度档位”。

两个数字很接近，但控制的是两件事。官方文档说，梯度档位越多，量化训练通常越接近全精度训练；这不等于 `256` 必然安全，也不等于它会与 CPU 全精度模型一致。[梯度量化参数](https://lightgbm.readthedocs.io/en/latest/Parameters.html#num_grad_quant_bins)

项目的 `stochastic_rounding=false` 关闭了量化时的随机舍入，确实减少了一个随机来源；它没有给 CUDA 加上确定性保证。项目的 `quant_train_renew_leaf=false` 表示量化训练后不再用原始梯度重算叶子值。官方只明确说，这个重算对 **ranking objective** 的量化精度很有帮助；本项目用连续回归平方损失、再用 RankIC 评价，不能因为评价指标叫 RankIC，就把这条说明直接当作必须开启的结论。[叶子重算参数](https://lightgbm.readthedocs.io/en/latest/Parameters.html#quant_train_renew_leaf)

## 哪些差异属于正常现象

### 1. 同参数不代表同运算顺序

GPU 并行度更高，直方图和其他统计量的归约顺序不同。LightGBM 维护者明确说，CPU/CUDA 的小数值差异可能来自数值精度以及更高并行度，并建议先保证除 `device` 外的代码完全一致，再判断差异是否大到超出正常数值误差。[对照实验建议](https://github.com/lightgbm-org/LightGBM/issues/6055#issuecomment-1685489672)、[并行度说明](https://github.com/lightgbm-org/LightGBM/issues/6055#issuecomment-1685516501)

### 2. CUDA 没有 CPU 的确定性合同

当前参数文档把 `deterministic=true` 标为仅适用于 CPU。即使 CUDA 日志接受这个参数，也会提醒 GPU 结果可能仍不确定。[参数文档](https://lightgbm.readthedocs.io/en/latest/Parameters.html#deterministic) 官方 FAQ 也把 GPU 多次运行不能完全复现列为正常现象。[FAQ](https://lightgbm.readthedocs.io/en/latest/FAQ.html#when-using-lightgbm-gpu-i-cannot-reproduce-results-over-several-runs)

FAQ 里提到的 `gpu_use_dp=true` 主要针对 OpenCL `gpu` 后端；CUDA 当前全精度实现本来只支持双精度，不能照搬这条建议去修 CUDA 量化问题。[`gpu_use_dp` 文档](https://lightgbm.readthedocs.io/en/latest/Parameters.html#gpu_use_dp)

### 3. 树会放大临界点附近的小差异

LightGBM 逐叶选择当前增益最大的切分。[树生长说明](https://lightgbm.readthedocs.io/en/latest/Features.html#leaf-wise-best-first-tree-growth) 两个候选非常接近时，最后几位变化可能改写赢家；一旦树结构不同，后续差异可能明显大于最初的浮点误差。这是算法机制上的合理推断，不是对本项目原因的直接证明。

### 4. GPU 不保证一定更快

GPU 更适合大而稠密的数据；数据太小会被传输和调度成本抵消。官方还建议为速度使用较小的 `max_bin`，例如 `63`，而项目当前为 `255`。[GPU 调优文档](https://lightgbm.readthedocs.io/en/latest/GPU-Performance.html#how-to-achieve-good-speedup-on-gpu) 这条是性能建议，不代表 `max_bin=255` 会算错，也不构成修改已冻结模型配置的依据。

## 当前官方仓库里确实有相关风险信号

截至 2026-09-15，以下内容都在 LightGBM 官方 GitHub 仓库中，但状态仍是开放或待审。它们能说明相关代码路径正在修正，不能单独证明本项目命中了具体 bug。

### 1. CUDA 梯度量化器修复，而且 `256` 正好卡在边界外

[PR #7374](https://github.com/lightgbm-org/LightGBM/pull/7374) 提出修复 CUDA 梯度离散器的缓冲区越界和 Hessian 最小值归约笔误。作者在进一步测试中说明，当前 CUDA 直方图构造按 8 位数据解析；`num_grad_quant_bins > 255` 需要另一条 16 位路径，而尝试实现时又发现累加器溢出问题，因此把完整的高分辨率方案暂缓。该 PR 的正文与后续讨论记录了这条边界。

本项目设为 `num_grad_quant_bins=256`，恰好满足 `>255`。项目仓库已经用[本地补丁](../../third_party/lightgbm/patches/0001-fix-cuda-quantized-gradient-buffer-size.patch)把缓冲区从每行 2 字节扩到 4 字节；这个补丁只处理分配不足，并没有包含 PR #7374 后续指出的 Hessian 最小值归约笔误和 `>255` 时下游仍按 8 位读取的问题。因此，这是目前最值得优先核对的正确性风险。仍需用正式二进制、真实输入和模型结构对照确认影响范围，不能仅凭开放 PR 宣布它已经造成 RankIC 差异。

### 2. CUDA 与 CPU 训练不一致的多项修复仍在审查

[PR #7401](https://github.com/lightgbm-org/LightGBM/pull/7401) 汇总了多项在比较 CUDA 与 CPU、特别是梯度量化路径时发现的错误，包括量化直方图步长、量化数据读取宽度、同步、缺失值桶和最频繁桶恢复等。维护者要求补回归测试，并说明 CUDA 还有其他进行中的修复；截至本文日期该 PR 尚未合并。

这提高了“正式 CUDA 量化路径需要单独验收”的优先级，但仍不是对本项目因果的判定。

### 3. CPU 量化路径也不能自动当作真值

[PR #7397](https://github.com/lightgbm-org/LightGBM/pull/7397) 报告并修复 CPU 量化训练的两个条件性问题：量化与 bagging 同时使用时可能对错行求和；在 `feature_fraction<1` 且小叶子进入 8 位内部直方图路径时，可能读取陈旧缓冲区。作者称这些问题在 4.6.0 和 4.7.0 的 Linux x86_64 PyPI wheel 上可复现，但该 PR 截至本文日期仍未合并。

这些缺陷说明 CPU 量化也不能自动当作真值，但它们不直接解释本项目这条事后 CPU 结果，因为该路径记录为 `use_quantized_grad=false`。事后 CPU RankIC 更高仍然不能让 CPU 自动成为业务真值：它是已经打开正式评价期之后的对照结果，且与正式 CUDA 同时改变了后端和量化开关。

### 4. 官方维护者承认 CUDA 与 CPU 存在实现差别

在 [Issue #6203](https://github.com/lightgbm-org/LightGBM/issues/6203#issuecomment-1864734156) 中，CUDA 维护者明确说两种实现存在细微差别，通常不应造成很大的性能指标差异，并计划继续提高一致性。另一个用户报告排序受 CPU/CUDA 差异影响时，维护者的处理建议是回到留出集或线上评价，判断这种差异对具体业务是否重要，而不是要求两边模型逐位相同。[Issue #6055](https://github.com/lightgbm-org/LightGBM/issues/6055#issuecomment-1685594254)

## 怎么判断本项目是哪一类问题

后续若获准诊断，建议把一次“CPU 对 CUDA”的比较拆成四格。这里固定数据、样本权重、特征顺序、特征桶、候选参数、迭代轮数和所有 seed，只改变两项：训练后端与是否启用梯度量化。

| 组别 | 后端 | `use_quantized_grad` | 用途 |
|---|---|---:|---|
| A | CPU | `false` | 最容易复现的全精度参考，不等于业务真值 |
| B | CPU | `true`，先保持 `256` | 量化本身和 CPU 量化路径的影响 |
| C | CUDA | `false` | CUDA 后端差异，避开量化实现 |
| D | CUDA | `true`，保持正式 `256` | 精确复现正式 CUDA 量化配置 |

这不是重新定标。四组都不重新搜索超参数，也不按已打开的正式评价期挑赢家；目的是定位差异来自哪里。

每组至少做同环境、同 seed 的重复运行。CPU A/B 使用 `deterministic=true` 并固定 `force_row_wise` 或 `force_col_wise`；CUDA C/D 记录重复之间的波动，但不把 `deterministic=true` 当作保证。还要冻结并记录：

- 原始训练/评价行键与顺序、特征名与顺序、缺失值分布、sample weight；
- LightGBM 版本、Git commit、Python 包来源、`lib_lightgbm` 哈希、编译器和编译选项；
- GPU 型号、驱动、CUDA runtime/toolkit、CPU 型号、操作系统、线程数；
- 完整参数 dump，而不是只保存手写的几个主参数；
- Dataset 二进制或等价的特征桶边界指纹，确认四组使用相同的特征离散结果。

### 比较不能只看一个最大绝对差

每对模型至少保存下面这些量：

- 预测差：均值、MAE、RMSE、P50/P95/P99、最大绝对差；
- 排序差：全样本及逐日 Spearman、名次绝对差分位数、头尾 1%/5%/10% 的重合率；
- 业务差：逐日 RankIC 配对差、均值与置信区间、正负号一致率、组合换手变化；
- 模型结构差：每棵树叶子数、切分特征、切分阈值、叶子输出，并定位第一棵、第一处结构分叉；
- 同一模型文件在同一输入上的预测哈希，用来把“训练不同”与“预测数据或特征顺序不同”分开。

### 四格结果怎么读

- A 与 B 已经明显不同：量化近似或 CPU 量化实现需要先解释，不能把 B 当作 CUDA 的无条件标准答案。
- A 与 C 明显不同，而各自重复稳定：重点查后端实现与并行数值路径。
- C 与 D 明显不同：CUDA 梯度量化是主要排查方向；本项目的 `256` 边界应优先核验。
- D 自己重复多次就明显波动：先处理 CUDA 运行内不确定性，再谈 CPU/CUDA 差异。
- 四组模型结构相同、叶子输出略有差异：更像数值累积问题；若很早就换了切分特征或阈值，则要继续查量化、桶边界、缺失值、bagging/feature sampling 和版本缺陷。
- 同一个序列化模型在相同输入上仍给出不同预测：先查输入行/列顺序、预处理、LightGBM 版本和预测环境，不要继续把问题归到训练后端。

## 对当前项目的判断与建议

1. **MT 的提醒有事实依据。** CPU、OpenCL GPU 和 CUDA 不是同一训练实现；CUDA 也没有 CPU 的确定性合同。
2. **本项目差异已经大到需要诊断。** RankIC 从 `0.006065` 到 `0.012216` 对当前研究结论有实质影响，不能只写成“正常小数误差”后略过。
3. **`num_grad_quant_bins=256` 是第一优先级。** 它与当前官方 CUDA 量化 PR 讨论的 `>255` 边界直接重合。先核对正式二进制的版本、提交和执行路径，再做 C/D 对照；在证据补齐前，不宜把正式 CUDA 量化结果当作已通过跨后端一致性验收。
4. **CPU 结果也不是天然真值。** 本项目事后 CPU 路径是全精度，因此 PR #7397 的 CPU 量化缺陷不直接解释它；但这条结果已经看过正式评价期，只能作为受控诊断对照，不能拿来事后选择后端。
5. **不要用正式评价期重新选后端。** 这次结果可以触发完整性调查。最终后端若要变更，应按预先冻结的开发/验证数据和验收门决定；已经看过的正式期只用于说明事故影响，不能给新选择背书。
6. **若必须保留 GPU 速度，优先评估 CUDA 全精度 C。** CUDA 全精度当前使用双精度，能避开 `use_quantized_grad` 的专门路径；它是否满足耗时和 RankIC 合同仍需实测，本文不预判结果。传统 OpenCL `gpu` 默认单精度且只加速直方图，通常不是解决 CUDA 量化疑点的直接替代方案。

## 资料边界

- 官方文档描述的是通用行为，不足以证明本项目某个具体版本命中了 bug。
- PR #7374、#7397、#7401 截至 2026-09-15 尚未合并，里面的复现与原因主要来自贡献者并处于审查中；本文把它们作为高优先级风险线索，而不是已发布版本的最终结论。
- 本项目三个实测数字来自上游任务提供的已复核事实；本文没有重新读取远端产物、逐日明细或模型文件，因此没有对统计显著性、影响范围和具体根因作确认。
