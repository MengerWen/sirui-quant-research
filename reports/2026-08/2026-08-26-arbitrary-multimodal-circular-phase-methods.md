# 稀疏带权撤单相位中任意多峰结构的识别方法

日期：2026-08-26

## 结论先行

存在比固定 `h=1,2,3` 更完整的办法，但要把两个目标分开：

1. **检测层**：回答“相位分布是否存在任何可分辨的非均匀结构”，输出股票日单值因子；
2. **解释层**：回答“有几个峰、峰在哪里、是否跨尺度稳定”，输出诊断字段。

在时间戳分辨率固定后，“任意多峰”可以严格改写为：**对离散相位网格上任意非均匀分布都有检测能力**。这可以做到。有限的前三阶谐波做不到；覆盖离散网格全部非零频率的 Fourier/Sobolev 统计量、或等价的 characteristic-kernel MMD 可以做到。若数据只有 10ms 精度，则 `T=500ms` 只有 50 个相位格，`T=1000ms` 只有 100 个相位格；不存在需要识别的无限频率。

本报告的明确建议是：

- 保留锚定整数格点的 `F_hit`、`F_excess`，它们回答“是否贴近预设机械时钟”；
- 新增两个相位不锚定、零假设严格去偏的候选族：
  - **跨事件圆周核能量** `CKE(T,w)`：检测任意位置、任意数量的可分辨峰；
  - **跨周期圆周核相干度** `CCC(T,w)`：要求同一多峰模板在不同完整周期中重复，更贴近“机械规律”的定义；
- 将**跨周期交叉拟合总偏离** `CFTV(T,w)` 列为正式研究候选：它估计全部异常相位质量，避免 (L^2) 能量随信号被拆成更多峰而机械下降；
- `w` 仍只取已经决定的 `{20ms, 50ms}`；不需要把峰数或峰位加入参数轴；
- 以同一 wrapped-Gaussian Fourier 标度构造正式 `CKE_sharp` 差核因子，识别“20ms 下保留、50ms 下衰减”的窄结构；不得直接相减两个各自归一化的成品 CKE；
- 对“每条撤单消息”口径再输出**跨订单版本**，避免同一订单拆成多条撤单消息自行制造集中度；
- 用 Watson、Kuiper、Hermans–Rasson/Pycke 和移动窗口 scan 做 canary 对照，不建议全部扩张为正式宽因子轴；
- 圆周 KDE、mode tree、persistent modes 只用于解释聚合样本或高支持股票日，不作为全市场主因子；
- 每个股票日拟合未知成分数的 Bayesian mixture 不适合本项目的计算规模和稀疏度；
- 若未来允许风险集/背景强度建模，则周期性点过程 score test 是统计定义最干净的升级路径，但它改变当前“不做删失修正和个股日背景”的契约。

最重要的新判断是：**普通的相位集中度只证明“折叠后挤在一起”；跨周期核相干度才能证明“这个形状反复出现”。** 后者更接近本项目的机械定时器因果假设。

同时不能把 `CKE/CCC` 误称为“算法单占比”。它们是二阶结构能量：若相同的结构化质量平均分散到 (K) 个互不重叠峰，(L^2) 能量大致随 \(\sum_k p_k^2\) 变化，可能约按 (1/K) 下降。因而还需要一条更接近“一共偏离均匀多少质量”的 (L^1)/total-variation 轴。

## 1. 问题与可识别边界

对撤单事件 (e)，定义

\[
\phi_e=2\pi\frac{\operatorname{lag}_e\bmod T}{T},\qquad a_e\ge 0,
\]

其中 (a_e) 分别代表事件等权、撤销数量或撤销金额。记

\[
W=\sum_e a_e,\qquad S_2=\sum_e a_e^2,
\qquad Z_h=\sum_e a_e e^{ih\phi_e}.
\]

固定最高阶 (H) 的方法无法识别所有多峰结构。例如 (H+1) 个完全等距、等高的峰会令 (Z_1,\ldots,Z_H) 全部为零。因此前三阶谐波只能覆盖一部分结构，不能称为任意多峰检测。

但是数据是离散的。若 lag 时间戳精度为 Δ=10ms，令 (B=T/Δ)：

- `T=500ms` 时 (B=50)；
- `T=1000ms` 时 (B=100)。

离散 Fourier 基在这 (B) 个格点上是完备的。只要使用全部非零离散频率，任何非均匀格点概率向量都至少有一个非零 Fourier 系数。这里的“任意多峰”不是估计无限多的数学尖峰，而是识别**数据分辨率允许的任何相位形状**。

还存在第二个不可突破的边界：峰的数量、宽度和支持量共同受样本量限制。若两个峰间距小于时间戳精度或目标带宽，或每个峰只有极少事件，它们在观测上不可区分。任何声称能在这些条件下恢复准确峰数的方法都会把噪声当结构。

## 2. 推荐主方法一：零假设去偏的圆周核能量

### 2.1 定义

取旋转不变圆周核 (K_w(\delta))，满足圆周均值为零：

\[
\int_0^{2\pi}K_w(\delta)\,d\delta=0.
\]

定义加权 U-statistic：

\[
\operatorname{CKE}_{T,w}
=
\frac{\sum_{e\ne f}a_ea_f K_w(\phi_e-\phi_f)}
{W^2-S_2}.
\]

在给定权重、相位独立且均匀的零假设下，分子期望**严格等于零**。它没有 raw (R) 或 raw (P) 的 Rayleigh 正偏。分母只包含不同事件对，正好对应 U-statistic 的对角线去除。

若

\[
K_w(\delta)=
\frac{\sum_{h=1}^{H_T}\lambda_{h,w}\cos(h\delta)}
{\sum_{h=1}^{H_T}\lambda_{h,w}},\qquad \lambda_{h,w}>0,
\]

则

\[
\operatorname{CKE}_{T,w}
=
\frac{\sum_h\lambda_{h,w}(|Z_h|^2-S_2)}
{(W^2-S_2)\sum_h\lambda_{h,w}}.
\]

所以“kernel MMD/U-statistic”和“全频 Sobolev/Fourier 能量”不是两个彼此竞争的方案，而是同一个对象的相位域与频域写法。Beran、Giné 建立了 Sobolev uniformity test 的一般框架；Jupp 说明只有少数非零系数的 Sobolev test 简单但不完备，而全系数或数据驱动版本可以对所有非均匀替代保持一致性（[Beran 1968](https://doi.org/10.1017/S002190020003237X)，[Giné 1975](https://doi.org/10.1214/aos/1176343283)，[Jupp 2008](https://doi.org/10.1214/009053607000000541)）。characteristic kernel 对概率分布的嵌入具有单射性；紧群上平移不变 characteristic kernel 的 Fourier 条件见 [Fukumizu et al.](https://www.cs.cmu.edu/~arthurg/papers/FukSriGreSch09.pdf)。MMD 的一般 U-statistic、二次复杂度和线性近似见 [Gretton et al. 2012](https://www.jmlr.org/papers/v13/gretton12a.html)。

### 2.2 为什么能识别任意多峰

若离散网格上的所有非零频率都使用正权重，则总体量可写成

\[
\sum_{h\ne0}\lambda_{h,w}|\mu_h|^2,
\]

其中 \(\mu_h=E(e^{ih\phi})\)。它等于零当且仅当相位分布在该网格上均匀。峰可以：

- 一个或多个；
- 等距或不等距；
- 等高或不等高；
- 位于零相位或任意相位；
- 对称到使低阶谐波抵消。

只要结构在 10ms 网格和目标带宽上可分辨，全频核仍能捕捉到非零能量。

### 2.3 带宽与“机械窄峰”

单纯使用平滑 heat/von-Mises kernel 会同时响应宽缓包络和窄峰。为了更贴近机械时钟，使用两种互补输出：

1. `CKE_20`、`CKE_50`：分别在 20ms、50ms 尺度聚合全部非均匀能量；
2. `CKE_sharp`：只保留在 20ms 平滑下仍存在、但在 50ms 平滑下明显衰减的结构，相当于 difference-of-smoothing-kernels，在 Fourier 域抑制低频和极高频、强调两尺度之间的锐度。

`CKE_sharp` 不能直接实现为两个已经各自归一化的成品因子 `CKE_20-CKE_50`。例如所有事件都位于同一相位时，`CKE_20=CKE_50=1`，裸差等于 0；但这是最尖锐的相位结构，正确的 `CKE_sharp` 应等于 1。正式实现必须先令两核使用同一 Fourier 标度，在谱系数层相减，再对差核统一归一化。

#### 2.3.1 固定 wrapped-Gaussian/heat 核

本项目将带宽 (w) 明确定义为 wrapped Gaussian 的标准差，单位为 ms；它不是 `F_hit` 窗口的半宽，也不是 Gaussian 的 FWHM。若未来改变这一语义，必须登记新的 kernel version，不能沿用同名因子。

令时间戳格宽 (\Delta=10\mathrm{ms})，相位格数 (B=T/\Delta)。当前 (T\in\{500,1000\}\mathrm{ms}) 对应的 (B\in\{50,100\}) 都是偶数。使用实数 FFT 的非冗余频率

\[
h=1,\ldots,B/2,
\]

并显式保留全离散 Fourier 基的重数

\[
m_h=
\begin{cases}
2,&h<B/2,\\
1,&h=B/2,
\end{cases}
\]

其中最后一项是偶数格点下只出现一次的 Nyquist 频率。两个平滑尺度在同一 Fourier 规范下使用

\[
g_{h,w}
=
\exp\left[-2\pi^2\left(\frac{hw}{T}\right)^2\right],
\qquad w\in\{20,50\}\mathrm{ms}.
\]

定义锐度差核系数

\[
d_h=g_{h,20}-g_{h,50}.
\]

因为 (20<50)，对每个非零可观测频率都有 (d_h>0)。因此差核仍是正定 characteristic kernel；在有限离散网格上，任意非均匀分布至少会在一个正权频率上产生总体能量。差核的统一归一化常数为

\[
G_{\mathrm{sharp}}=\sum_{h=1}^{B/2}m_hd_h.
\]

#### 2.3.2 `CKE_sharp` 的正式统计量

必须从整数时间戳计算相位格，不能先转换成浮点秒再取模。对事件 (e)，定义

\[
b_e=
\left(
\frac{t_e^{\mathrm{cancel}}-t_e^{\mathrm{submit}}}{\Delta}
\right)\bmod B,
\qquad
y_b=\sum_{e:b_e=b}a_e.
\]

若原始 lag 不是 10ms 的整数倍，应输出 `off_grid_count` 并按预注册数据质量规则拒绝或量化，不能静默向下取整。对相位直方图做 FFT：

\[
Z_h=\sum_{b=0}^{B-1}y_b
\exp\left(2\pi i\frac{hb}{B}\right).
\]

FFT 的正负号约定不影响后续的 (|Z_h|^2)。仍令

\[
W=\sum_ea_e,
\qquad
S_2=\sum_ea_e^2,
\qquad
D_{\mathrm{pair}}=W^2-S_2.
\]

正式锐度统计量为

\[
\boxed{
\operatorname{CKE}_{\mathrm{sharp},T}
=
\frac{
\sum_{h=1}^{B/2}
m_hd_h\left(|Z_h|^2-S_2\right)
}
{
D_{\mathrm{pair}}G_{\mathrm{sharp}}
}
}.
\]

这里的 (S_2) 必须在**原始事件层**计算，不能替换成 (\sum_by_b^2)。后者会把落在同一相位格的不同事件也当成对角项删除，正好删掉需要检测的同相位碰撞。

该定义具有以下边界性质：

- 给定权重、相位 iid uniform 时，有限样本 U-statistic 的期望严格为 0；
- 所有正权重事件位于同一相位时，`CKE_sharp=1`；
- 权重整体乘任意正常数时，结果不变；
- 有限样本估计可以为负，不能截零或开根号；
- 当 (D_{\mathrm{pair}}\le0) 时没有不同事件对，应输出 NaN 和 `insufficient_pair_weight`，不能置零。

#### 2.3.3 与 `CKE_20`、`CKE_50` 的精确关系

分别定义

\[
G_w=\sum_hm_hg_{h,w},
\]

以及各自单位峰值归一化的

\[
\operatorname{CKE}_{T,w}
=
\frac{
\sum_hm_hg_{h,w}\left(|Z_h|^2-S_2\right)
}
{D_{\mathrm{pair}}G_w}.
\]

则差核统计量满足

\[
\boxed{
\operatorname{CKE}_{\mathrm{sharp},T}
=
\frac{
G_{20}\operatorname{CKE}_{T,20}
-G_{50}\operatorname{CKE}_{T,50}
}
{G_{20}-G_{50}}
}.
\]

因此可以复用 `CKE_20/50` 的 Fourier 充分统计，但不得直接相减两个最终输出。当前频率重数约定下，可用于实现回归测试的常数为：

| (T) | (B) | (G_{20}) | (G_{50}) | (G_{\mathrm{sharp}}) |
|---:|---:|---:|---:|---:|
| 500ms | 50 | 8.9735570060 | 2.9894228040 | 5.9841342020 |
| 1000ms | 100 | 18.9471140131 | 6.9788456080 | 11.9682684051 |

#### 2.3.4 股票日构建流程

对每个既有的事件定义×权重口径×方向×年龄段×周期 (T)，按以下顺序构建：

1. 沿用 `CKE_20/50` 完全相同的因果窗口、生命周期有效性和年龄段筛选，得到事件的 `submit_ts`、`cancel_ts`、`order_id` 与非负权重 (a_e)；
2. 使用整数 ns 差生成 `lag_ticks`，验证非负且可被 10ms 整除，再计算 `phase_bin=lag_ticks % B`；
3. 在原始事件层计算 (W)、(S_2)、(D_{\mathrm{pair}}) 与 (n_{\mathrm{eff}}=W^2/S_2)；零权重事件不参与统计，负权重或非有限权重直接拒绝；
4. 用带权 `bincount` 生成长度为 (B) 的 (y_b)，只做一次 real FFT，得到全部 (|Z_h|^2-S_2)；
5. 预先按 (T) 缓存 (m_h)、(g_{h,20})、(g_{h,50})、(d_h) 和三个归一化常数，同一次频谱计算同时输出 `cke_w20`、`cke_w50` 与 `cke_sharp`；
6. 伴随输出至少包括 `W`、`S2`、`pair_weight`、`n_eff`、事件数、非空相位格数、`off_grid_count` 和 kernel version；
7. 每条撤单消息口径还应构建第 4 节所述跨订单版本：把频率能量改为 (|Z_h|^2-\sum_o|Z_{o,h}|^2)，把分母改为 (W^2-\sum_oW_o^2)，其余差核权重与归一化完全不变。

每个股票日/参数组的复杂度为 (O(n+B\log B))，且 (B\le100)。不需要成对枚举，也不应为了省计算重新截断到前三阶谐波。

#### 2.3.5 实现验证契约

除第 16 节的总体合成验证外，`CKE_sharp` 本身必须通过以下已知答案测试：

1. 对所有合法 (h) 断言 (d_h>0)，并核对上表的三个归一化常数；
2. 所有事件同相位时，`CKE_20`、`CKE_50`、`CKE_sharp` 都精确接近 1，而非令 sharp 裸差为 0；
3. 对相位格做任意循环平移，三个输出不变；
4. 将全部权重乘同一常数，三个输出不变；
5. 小样本 FFT 结果与下面的 (O(n^2)) 成对 oracle 逐项一致：

\[
K_{\mathrm{sharp}}(r)
=
\frac{
\sum_hm_hd_h\cos(2\pi hr/B)
}
{G_{\mathrm{sharp}}};
\]

6. 直接差核结果与第 2.3.3 节的加权换算公式一致；
7. uniform 相位重复模拟的样本均值接近 0，但不要求某个确定性的均匀格点样本精确等于 0；
8. 单事件、只有一个正权重事件，以及跨订单版只有一个订单时输出 NaN 和明确 flag；
9. 在支持量相同的合成样本中，窄峰相对于宽缓包络产生更高的 `CKE_sharp`；
10. 保留零假设下出现的有限样本负值，测试不得通过 `max(score,0)` 隐式改变统计定义。

### 2.4 强度版本

`CKE` 是纯形状。若要表达“规律性质量占全部订单的强度”，不要对去偏平方能量开根号；开根号和截零会重新引入正偏。直接输出

\[
\operatorname{CKA}_{T,w}
=
\frac{\sum_{e\ne f}a_ea_fK_w(\phi_e-\phi_f)}{D^2},
\]

其中 (D) 是与权重口径量纲一致的新委托分母。它等价于 `CKE × (W²-S₂)/D²`，是零假设均值为零的**规律性注意力能量**。由于它是二阶强度，不应与 `F_excess` 的一阶质量比例混称为同一量纲。

### 2.5 计算

直接成对计算为 (O(n^2))，不适合全市场面板。可选实现：

- 对每个事件累计所有 (Z_h)：(O(nH))；
- 先聚合到 50/100 个 10ms 相位格，再 FFT：每个股票日/参数组约 (O(B\log B))；
- 若核只在 ±w 内非零，用环形滑窗：排序后 (O(n\log n))，若输入按 lag 有序可接近 (O(n))。

由于 (B\le100)，全离散频率并不昂贵。这里不应为了省计算再次截断到前三阶。

## 3. 推荐主方法二：跨周期圆周核相干度

### 3.1 动机

普通 `CKE` 仍有一个机制漏洞：一批事件只在某一个周期内偶然拥挤，也会形成强相位集中。机械定时器假说真正要求的是：**同一个相位模板跨多个周期重复。**

令年龄周期号

\[
c_e=\left\lfloor \frac{\operatorname{lag}_e}{T}\right\rfloor,
\qquad
Z_{c,h}=\sum_{e:c_e=c}a_e e^{ih\phi_e},
\qquad W_c=\sum_{e:c_e=c}a_e.
\]

定义

\[
\operatorname{CCC}_{T,w}
=
\frac{
\sum_h\lambda_{h,w}
\left(
\left|\sum_cZ_{c,h}\right|^2-
\sum_c|Z_{c,h}|^2
\right)
}
{
\left(W^2-\sum_cW_c^2\right)\sum_h\lambda_{h,w}
}.
\]

它只保留**来自不同年龄周期的事件对**。若每个周期内可以任意拥挤，但各周期相位图案彼此独立旋转，则零假设期望仍为零；只有跨周期在相近相位反复出现，统计量才持续为正。

### 3.2 它解决了什么

- 不预设峰数：每个周期可以重复任意多峰模板；
- 不预设峰位：只使用相位差；
- 抗单周期爆发：同周期事件对被明确删除；
- 抗年龄包络：每个周期总质量 (W_c) 只进入交叉周期归一化，单纯某些年龄周期撤单更多不会自动产生相位相干；
- 经济含义更直接：数值高意味着“撤单相位图案在不同等待轮次中重复”。

这可以看作 point-process 周期检测中的加权二次统计量在固定周期上的专门化。Bickel、Kleijn、Rice 针对事件/带标记事件的周期检测研究了由似然导出的加权二次统计量，并讨论了多频率搜索和计算问题（[Bickel et al. 2006](https://statistics.berkeley.edu/tech-reports/714)）。连续时间事件 periodogram 与非齐次 Poisson 周期强度最大似然的联系更早由 [Lewis 1970](https://doi.org/10.1016/0022-460X(70)90077-5) 阐述。

### 3.3 一个必要的边界条件

年龄段必须包含足够多完整周期。`[1s,10s)` 对 `T=1000ms` 有 9 个周期，对 `T=500ms` 有 18 个周期，可以计算；非常短的年龄段不适合 `CCC`。当只有一个非空周期时分母为零，应输出 NaN 和支持量 flag，而不是置零。

## 4. 多撤单消息的跨订单去偏

“每条撤单消息”口径中，同一订单可能在 10ms/20ms 内连续产生多条消息。这种结构本身有价值，但它会让同一订单自行贡献大量成对相似度，混淆“很多订单共享一个定时模板”和“一个订单拆包”。

令订单 (o) 的

\[
Z_{o,h}=\sum_{e\in o}a_e e^{ih\phi_e},\qquad W_o=\sum_{e\in o}a_e.
\]

将普通去对角项 (S_2) 替换为订单簇项：

\[
|Z_h|^2-\sum_o|Z_{o,h}|^2,
\qquad
W^2-\sum_oW_o^2.
\]

得到 `CKE_cross_order`。它只比较不同订单，允许同一订单内消息任意相关；在订单级独立随机相位零假设下期望为零。这一版本应与普通事件版并行：

- 普通事件版保留所有机器拆包痕迹；
- 跨订单版证明规律不是由少量 multi-cancel 订单独自制造；
- `msgs_per_cancelled_order`、`intra_order_cancel_gap` 继续单独描述拆包。

对“首次撤单”口径，每个订单至多一个事件，两种写法相同。

对这类相关圆周观测，按簇整体随机旋转并不是临时发明。Follmann 与 Proschan 提出的 permutation-type 方法允许同一 subject 内重复角度任意相关，在零假设模拟时给该 subject 的整组角度施加共同随机旋转（[Follmann & Proschan 1999](https://doi.org/10.1111/j.0006-341X.1999.00782.x)）。在本项目中可将 subject 替换为订单；若要更保守，也可替换为 channel×提交时间块。

## 5. 一个极简且可精确验算的版本：碰撞超额

将相位划为 (B=T/10ms) 个格，格内权重为 (y_b)。定义

\[
C_B=
\frac{
\sum_b y_b^2-S_2-(W^2-S_2)/B
}
{(1-1/B)(W^2-S_2)}.
\]

其中 Σb yb²−S₂ 是落在同一格的不同事件对权重；均匀零假设下，其期望是 `(W²−S₂)/B`。所以 (E_0[C_B]=0)，若全部事件落在同一格则 (C_B=1)。总体上它测量离散概率向量相对均匀分布的归一化 (L^2) 距离，能检测网格上的任意非均匀形状。

它是“same-bin kernel”的 CKE 特例，优点是公式透明、可作为单元测试 oracle；缺点是对 10ms 格边界敏感且方差较高。因此建议作为验证列或 canary，不替代 20/50ms 平滑核。

## 6. 第三个候选轴：交叉拟合总偏离质量

### 6.1 为什么需要 (L^1) 轴

`CKE/CCC` 是二阶 (L^2) 型量。它们特别适合检验“有无结构”和奖励稳定尖峰，但不是总结构化质量的线性代理。设结构化质量总和固定为 (m)：若它集中在一个峰，平方能量约为 (m^2)；若平均拆为 (K) 个彼此分离的峰，平方能量约为 (m^2/K)。峰越多不应自动解释为机构关注越少。

更接近总异常质量的是平滑分布相对均匀分布的 total variation：

\[
TV_w=\frac12\int
\left|\widehat f_w(\phi)-u(\phi)\right|d\phi
=\int[\widehat f_w(\phi)-u(\phi)]_+d\phi.
\]

它累加所有峰的正超额，而不是平方后相加。

### 6.2 直接 plug-in 的陷阱

绝对值和正部会产生严格正的小样本噪声底；直接计算 raw `TV` 会重演 raw (R/P) 的规模偏差。简单减去一个平均 null baseline 也未必消除条件偏差。

可采用本项目定制的**跨周期交叉拟合**：

1. 将完整年龄周期按奇偶或确定性 hash 分为 A、B 两组；
2. 用 A 组平滑残差轮廓决定符号模板
   \(s_A(\phi)=\operatorname{sign}(\widehat f_{A,w}(\phi)-u(\phi))\)；
3. 只在独立的 B 组评价线性对比
   \(L_{A\to B}=\frac12\int s_A(\phi)(\widehat f_{B,w}(\phi)-u(\phi))d\phi\)；
4. 交换 A、B 后平均，得到 `CFTV(T,w)`。

在 B 组均匀且与 A 组独立的条件零假设下，给定 A 后 (E[L_{A\to B}\mid A]=0)；因此选峰/取正部的正偏不会在同一份数据上兑现。稳定重复的任意多峰模板则会在另一半周期得到同号得分。它同时实现：未知峰数、未知峰位、跨周期重复、零假设去偏和更接近总偏离质量。

这是基于 sample splitting/U-statistic 原理针对本项目提出的构造，不是上述文献中已有的标准命名统计量。正式使用前必须通过合成数据和订单簇随机旋转验证；A/B 两半支持量不足时输出 NaN。建议它作为 `CCC` 之外最值得 canary 的新轴，而不是未经实测直接替换 `F_excess`。

## 7. 经典 omnibus 圆周均匀性检验

| 方法 | 任意多峰能力 | 未知相位 | 带权 | 小样本/离散时间戳 | 复杂度 | 本项目角色 |
|---|---|---|---|---|---:|---|
| Kuiper (V=D^++D^-) | 一致性意义下可检出任意固定替代，但只看最大累计偏差 | 旋转不变 | 可用加权 ECDF，零分布依赖权重 | ties 和加权后宜条件模拟 | 排序 (O(n\log n)) | canary；擅长局部累计偏差 |
| Watson (U^2) | omnibus；积分全部累计偏差，比 Kuiper 更“总量化” | 旋转不变 | 可加权，需条件模拟 | 离散/带权时不直接套经典表 | 排序 (O(n\log n)) | 很好的非参数基准单值 |
| Hodges–Ajne | 统计最佳半圆中的事件数 | 旋转不变 | 加权滑窗自然 | 可模拟 | (O(n\log n)) | 只擅长宽半圆不平衡，不适合多窄峰 |
| Hermans–Rasson | pairwise-distance/Sobolev，实测常优于 Rayleigh 的双峰替代 | 旋转不变 | 可改为加权事件对 | 加权/ties 后置换或模拟 | 原始 (O(n^2)) | 强 canary；不是“无限峰数恢复器” |
| Pycke | 专门强化 multimodal alternatives 的 pairwise/Sobolev 类 | 旋转不变 | 可加权事件对 | 需重标定 | 原始 (O(n^2)) | 多峰基准，核权固定、不如任务定制核直观 |
| Rao spacing | 对多种形状有能力 | 旋转不变 | 权重定义不自然 | 10ms ties 会直接破坏连续 spacing 假设 | 排序 (O(n\log n)) | 不推荐正式使用 |

Kuiper 原始论文是 [Kuiper 1960](https://core.ac.uk/download/pdf/82631793.pdf)；Watson 的圆周 Cramér–von Mises 修正见 [Watson 1961](https://doi.org/10.1093/biomet/48.1-2.109)；最大半圆检验及其精确/渐近零分布见 [Ajne 1968](https://doi.org/10.1093/biomet/55.2.343)；Hermans–Rasson 原始 Sobolev test 见 [Hermans & Rasson 1985](https://doi.org/10.1093/biomet/72.3.698)；针对多峰替代的新统计量见 [Pycke 2010](https://doi.org/10.1002/cjs.10048)。一项覆盖多种替代的模拟研究发现 Hermans–Rasson 对双峰明显优于 Rayleigh，但所有常用检验对两个以上复杂集中区域都可能需要显著更大样本（[Landler et al. 2019](https://doi.org/10.1186/s12898-019-0246-8)）。

经典检验的共同局限不是“不能拒绝均匀”，而是：

- 检验统计量通常为显著性设计，不天然是跨股票可比的经济强度；
- 原始临界值假设独立连续等权样本；本项目存在权重、10ms ties、同订单多消息；
- 它们不区分一次性拥挤和跨周期重复；
- 给出一个拒绝统计量，不直接给出峰数和位置。

因此它们很适合做 CKE/CCC 的对照，不适合直接取代任务定制的去偏量。

## 8. 数据驱动 Sobolev/Fourier 检验

固定少数谐波容易出现“对称峰抵消”。自然改进有两种：

1. 使用全部离散频率并按目标宽度预设平滑权重；
2. 由数据选择截断阶数，用惩罚避免过拟合。

Bogdan、Bogdan、Futschik 提出了旋转不变的数据驱动 smooth test，证明对所有非均匀替代一致，并在模拟中对多峰替代表现突出（[Bogdan et al. 2002](https://www.ism.ac.jp/editsec/aism/pdf/054_1_0029.pdf)）。Jupp 将数据驱动 Sobolev test 推广到紧 Riemannian 流形（[Jupp 2008](https://arxiv.org/abs/0806.2939)）。

本项目不建议让每个股票日自行选择 (H)：

- 选阶本身会在低支持样本中跳动，生成新的规模偏差；
- 不同股票日的统计量含义会变化；
- 预测评价会同时选择因子和内部复杂度，增加多重选择。

更稳健的办法是：利用只有 50/100 个格点这一事实，保留全部离散频率，但用固定的 20/50ms kernel 权重连续衰减。数据驱动选阶仅做研究对照。

另一个值得作为 canary 的自适应方案是天文学事件数据中的 H-test：它在一组累计谐波统计上减去阶数惩罚，再选择得分最大的截止阶数，目标正是稀疏事件、未知脉冲轮廓和未知复杂度。Kerr 给出了带概率权重的版本，并扩展了 H-test 对复杂光变曲线的渐近标定（[Kerr 2011](https://arxiv.org/abs/1103.2128)）。它比固定前三阶灵活，但仍有三个问题：逐股票日选阶会跳变；为了捕获孤立高阶信号会同时装入较低阶噪声；标准零分布不覆盖本项目的订单簇依赖。因此建议输出 weighted H-test 作为对照，不取代固定含义的 `CKE/CCC`。

## 9. 移动窗口与多尺度 scan statistics

对相位圆周上的任意中心 θ，定义窗口质量

\[
H_w(\theta)=\sum_ea_e\mathbf1\{d_\circ(\phi_e,\theta)\le2\pi w/T\}.
\]

最直接的未知峰位统计量是

\[
S_w=\max_\theta
\frac{H_w(\theta)-qW}{\sqrt{q(1-q)S_2}},
\qquad q\approx 2w/T.
\]

它天然带权、相位不固定，圆周排序后可用双指针计算。Ajne 的最大半圆统计量就是固定半圆宽度的早期例子（[Ajne 1968](https://doi.org/10.1093/biomet/55.2.343)）。连续 circular scan 的零分布是专门研究问题，并非简单正态；尤其最大化中心和宽度后必须校正搜索偏差。

scan 的优点是定位最强峰，缺点是只看最大窗口：十个中等峰可能不如一个孤立峰得分高。若把多个局部峰的正超额相加，又会引入峰选择正偏。因此建议输出：

- `scan_z_20`、`scan_z_50`：诊断最强未知相位峰；
- `scan_phase_*`：峰位置诊断；
- 不把多尺度最大值直接当无校正主因子；显著性通过固定权重条件 Monte Carlo 标定。

对于“少数很窄的异常相位格”这一稀疏替代，max/scan 或 Higher Criticism 理论上可能比全局二次能量更敏感；离散 uniformity testing 的研究也显示 dense alternatives 常由 chi-square 型统计占优，而 sparse alternatives 可能需要 maximum/HC 型统计（[Bhattacharya & Mukherjee](https://arxiv.org/abs/2109.10481)，[Donoho & Jin 2004](https://arxiv.org/abs/math/0410072)）。但本项目只有 50/100 格，且格计数相关、带权，HC 应仅作为后续 canary，而非当前首选。

## 10. KDE、mode tree 与 persistent modes

圆周 KDE 能直观恢复多峰密度。对一组带宽画出峰的位置、出生、合并和消失，可以构造：

- 峰数；
- 最大峰 persistence；
- 总 persistence；
- 峰质量、宽度与位置；
- 在 20/50ms 两尺度均存在的稳定峰数。

Silverman 用 KDE 临界带宽研究多峰显著性（[Silverman 1981](https://doi.org/10.1111/j.2517-6161.1981.tb01155.x)）；mode tree 将峰位置对带宽的变化画成树（[Minnotte & Scott 1993](https://doi.org/10.1080/10618600.1993.10474599)）。圆周 scale-space 还需要一个容易忽略的核选择约束：Huckemann 等证明，在其圆周因果性与半群公理下，wrapped Gaussian 是不会在增加平滑时人为创造新 mode 的核，并据此构造 circular SiZer/WiZer 和带错误控制的 mode persistence diagram（[Huckemann et al. 2016](https://doi.org/10.3150/15-BEJ722)）。因此解释层不能未经验证地把 von Mises kernel 当成与 wrapped Gaussian 完全等价的 scale-space。

持久同调提供更一般的多尺度“出生—死亡”摘要，并已有针对 torus/circular density modes、von-Mises KDE 和 bootstrap inference 的直接研究（[Yu, Jung & Kim 2023](https://doi.org/10.1002/sta4.636)）；bootstrap 区分持久结构和噪声的基础见 [Chazal et al.](https://arxiv.org/abs/1311.0376)。

它们能回答“几个峰、在哪里”，但不适合直接充当本轮全市场主因子：

- 峰数是离散且小样本跳变的；
- 总 persistence 有正噪声底，权重和 ties 后需专门 bootstrap；
- 带宽树或 persistence diagram 不是自然单值；压成单值会丢失解释优势；
- 每股票日 bootstrap 成本过高。

建议在市场聚合、训练期汇总、或高 `n_eff` 股票日生成解释图；若必须注册单值，只注册预设尺度下的 `max_persistence` 与 `total_persistence` 两项 canary，并保存 null-calibrated z-score，不能用 raw 值跨股票比较。

## 11. Bayesian、mixture、MDL 与自适应分段

### 11.1 未知成分数的圆周 mixture

von Mises/projection-normal mixture 可以显式给出成分数、峰位、集中参数和质量。RJMCMC 可以同时推断未知成分数，但原始研究也显示小中样本时成分数不确定，到较大样本才明显稳定（[Mulder, Jongsma & Klugkist 2020](https://doi.org/10.1080/00949655.2020.1740997)）。另有未知有限成分数的 projected-normal mixture（[Mastrantonio et al. 2020](https://doi.org/10.1016/j.csda.2019.106842)）。Bayesian circular uniformity test 也已有基于 kernel-density alternative 的 omnibus Bayes factor（[Mulder & Klugkist 2021](https://doi.org/10.1016/j.jspi.2020.06.002)）。

不推荐逐股票日正式运行，原因是：

- MCMC/变维推断远慢于 50/100 格 FFT；
- 低支持股票日的成分数高度受 prior 影响；
- mixture component 数不等于 density mode 数，邻近成分可能组成一个峰；
- label switching 和局部最优增加管线复杂度；
- 数量/金额权重不是标准 iid likelihood 中的自然观测重复数。

适合用途是离线解释：对 `CCC` 极高的样本拟合 mixture，判断多峰究竟是何种模板。

### 11.2 Bayesian Blocks / MDL

另一条有趣路线是不假设 von Mises 峰，而把圆周强度分割为未知数量的常数区间，用似然增益减复杂度惩罚作为单值。Bayesian Blocks 为事件数据、变暴露和圆周数据提供动态规划分段（[Scargle et al. 2013](https://arxiv.org/abs/1207.5578)）。它可识别任意数量、任意宽度的块状峰，并输出块数和非均匀模型相对均匀模型的 fitness gain。

但它更适合解释而不是首发主因子：分段惩罚决定峰数，带权 mark 需要重新定义 likelihood，逐股票日选择模型的方差较高。可在高支持 canary 中与 mode tree 并行。

## 12. 点过程周期性方法

相位折叠把所有年龄周期压在一起。更完整的模型是在原始 lag 轴上拟合条件强度：

\[
\lambda(t)=b(t)\exp\{g_T(t\bmod T)\},
\]

其中 (b(t)) 是平滑年龄包络，(g_T) 是任意周期形状，可用完整 Fourier、循环 spline 或分段强度表示。比较 (g_T=0) 与 (g_T\ne0) 的 score/deviance，即得到任意多峰周期性单值。若利用仍在风险集中的订单数作为 exposure，还能严谨处理“在年龄 t 仍可能撤单”的机会集。

事件 periodogram、加权二次似然统计和 marked point process 周期检测已有成熟理论（[Lewis 1970](https://doi.org/10.1016/0022-460X(70)90077-5)，[Bickel et al. 2006](https://statistics.berkeley.edu/sites/default/files/tech-reports/714.pdf)）。对漏报事件，phase wrapping 仍有一定稳健性；相关应用直接使用 (2\pi(t\bmod p)/p) 分类周期与非周期事件（[Price-Williams et al. 2020](https://doi.org/10.1007/s11222-020-09943-9)）。

这是统计定义最完整的路线，但与当前决议冲突：它显式引入年龄背景 (b(t)) 和/或风险集 exposure。因而本轮不建议实施，只记录为未来在当前相位因子有效后可复审的升级路径。

### 12.1 不估计平滑背景的条件轮廓模型

存在一个比完整点过程更接近当前契约的中间方案。把事件组织为“年龄周期 (c) × 相位格 (b)”矩阵 (Y_{cb})，在零假设下只允许每个周期有自己的总强度：

\[
E[Y_{cb}\mid N_c]=N_cq_{cb},
\]

其中 (N_c=\sum_bY_{cb})，(q_{cb}) 是由有效 10ms 格数量决定的已知几何暴露。在备择中加入跨周期共享的任意相位轮廓：

\[
\log E[Y_{cb}]=\alpha_c+g_b.
\]

αc 只吸收每个周期的总量，(g_b) 可以有任意数量峰；它不是 ±200ms 个股日滚动背景。对 (g_b=0) 的 score test 最终会化成暴露修正、跨周期共享的 Fourier/kernel 二次统计，与 `CCC` 紧密相关。该模型是解释 `CCC` 的生成式视角；若所有正式年龄段都由完整周期组成且 (q_{cb}=1/B)，无需实际拟合 αc 即可实现 `CCC`。

## 13. 零假设、小样本与依赖：不能省略的约束

### 13.1 权重固定条件下的精确去偏

对事件权重固定、相位 iid uniform，`|Z_h|²−S₂` 和 CKE 的 off-diagonal U-statistic 都是严格零均值。数量/金额权重不能继续减 (W)，必须减 (S_2)。伴随输出至少包括：

\[
n_{\mathrm{eff}}=\frac{W^2}{S_2},
\qquad W,\qquad S_2,\qquad W^2-S_2.
\]

当 `W²−S₂=0`（只有一个有效权重单位或全部质量集中到一个事件）时，成对统计没有定义，应为 NaN 并打 flag。

### 13.2 事件并不 iid

同订单多消息、同 channel 批处理、同一算法同时管理多订单都会破坏 iid。零均值因子仍可计算，但经典 p-value 不再可信。建议分层处理：

- 主事件版：保留全部经济行为；
- `cross_order`：删除同订单自配对；
- `cross_cycle`：删除同年龄周期自配对；
- 显著性 canary：按订单簇或更粗的 channel×提交时间块做随机相位旋转，而非逐事件打乱。

这里的随机化应保留每个簇内部的撤单消息间隔和权重，只对整簇加共同随机相位。这样能检验“不同簇共享相位模板”，而不会把簇内批处理当作独立证据。

### 13.3 不要把 p-value 当因子

p-value 强烈依赖支持量；同样的结构在高流动性股票上会更显著。正式候选应使用效应量 `CKE/CCC/CKA`，同时输出 null z-score 或 permutation p-value 作为质量/诊断字段，而不是将显著性直接注册为 alpha 因子。

## 14. 与 `F_hit` / `F_excess` 的互补关系

| 因子 | 峰位假设 | 统计阶数 | 回答的问题 |
|---|---|---:|---|
| `F_hit` | 锚定零相位格点 | 一阶质量 | 有多少撤单落入预设机械格点窗口 |
| `F_excess` | 锚定零相位格点，减几何覆盖 | 一阶质量 | 超出随机命中的规律性质量占订单比例 |
| `CKE` | 任意相位 | 二阶事件对 | 相位分布在 20/50ms 尺度是否形成任何结构 |
| `CKE_sharp` | 任意相位 | 二阶事件对、差核带通 | 结构是否在 20ms 平滑下保留而在 50ms 平滑下衰减 |
| `CCC` | 任意相位 | 二阶、仅跨周期事件对 | 任意多峰模板是否跨等待周期反复出现 |
| `CFTV` | 任意相位 | 跨周期交叉拟合的一阶对比 | 跨周期复现的全部异常相位质量有多少 |
| `scan_z` | 任意相位，只取最强窗口 | 极值 | 最强未知相位峰有多突出 |
| mode/persistence | 任意相位和多尺度 | 密度拓扑 | 峰有几个、在哪里、跨带宽是否稳定 |

`F_excess` 具备很强的经济可解释性，不能因引入 omnibus 因子而删除。相位不锚定统计会同时捕获撮合/报文批处理、时间戳量化或非整数相位的机制，可能有预测力，也可能偏离“整数定时器”故事。两者相关性和增量 IC 是需要实测的问题，不是数学上可提前合并的问题。

## 15. 最小正式注册集合

本轮正式注册使用统一的开盘前五分钟口径：每条合格撤单消息等权、买卖两侧合并、`[1s,10s)` 完整年龄带，并在 `T∈{500ms,1000ms}` 上展开。正式因子族固定为：

1. `CKE(T,w)`，`w∈{20ms,50ms}`；
2. `CCC(T,w)`，`w∈{20ms,50ms}`；
3. `CFTV(T,w)`，`w∈{20ms,50ms}`；
4. `CKA(T,w)`，`w∈{20ms,50ms}`；
5. `CKE_cross_order(T,w)`，`w∈{20ms,50ms}`；
6. `CKE_sharp(T)`，固定为 20ms–50ms 差核；
7. `CKE_sharp_cross_order(T)`，使用同一差核并去除同订单自配对。

前五族各展开 4 列，两个 sharp 族各展开 2 列，共 24 个正式因子列。它们共享同一事件表、Fourier 充分统计和 kernel cache；不扩展事件定义、权重、方向或年龄带轴。数学分母不足时输出 NaN，不以零填充；预测有效性只由统一 IC/Rank IC 评价判断。

只做诊断、不进入正式 24 列：

- `W`、`S2`、`n_eff`、非空周期数、A/B 周期支持量和 `cross_cycle_pair_weight`；
- Watson (U^2)、Kuiper、Hermans–Rasson/Pycke；
- weighted H-test；
- `scan_z_20/50` 和 `scan_phase_20/50`；
- same-bin collision excess；
- KDE mode tree / persistence；
- Bayesian mixture / Bayesian Blocks。

如果因子数量仍过大，优先级为：

\[
\boxed{\texttt{CCC} > \texttt{CKE}\approx\texttt{CFTV} > \texttt{scan} > \texttt{mode count/mixture}}
\]

这里 `CCC > CKE` 不是文献中的通用定理，而是根据本项目“机械规律必须跨周期重复”的经济定义作出的研究建议。

## 16. 必做合成验证

虽然本报告不运行服务器，实施前应以确定性合成数据验证：

1. uniform 相位：CKE、CCC、CKA 重复模拟均值接近零；
2. 1、2、3、5、7 个等距峰：前三阶谐波会在相应对称结构上失效，全频 CKE 保持正；
3. 任意不等距、不等高峰：CKE 保持响应；
4. 单一周期内爆发、其他周期均匀：CKE 可高，CCC 应接近零；
5. 多周期重复同一任意多峰模板：CKE 与 CCC 均为正；
6. 每周期模板随机整体旋转：CKE 可能因 pooled shape 变弱，CCC 应接近零；
7. 同一订单拆成多消息：普通 CKE 上升，cross-order CKE 不应被单订单主导；
8. 权重整体乘常数：CKE、CCC 不变，CKA 按与 (D) 一致的量纲保持不变；
9. 10ms 格点边界平移：平滑 20/50ms kernel 应比 same-bin collision 稳定；
10. 在支持量和总权重相同的窄峰、宽缓包络样本中，`CKE_sharp` 对窄峰响应更高，并满足第 2.3.3 节的同尺度换算恒等式；
11. 支持量退化：一个事件、一个非空周期、单一订单时正确输出 NaN/flag；
12. 固定总结构化质量、峰数从 1 增至 10：验证 CKE 的 (L^2) 稀释，同时检查 CFTV 是否近似保持总质量含义；
13. A 组有峰而 B 组没有、以及 A/B 共享峰：验证 CFTV 不在训练同一半上兑现选峰正偏。

真实 canary 应比较：

- 横截面分布与 `n_eff`、订单数、撤单率、流动性的关系；
- 与 `F_hit/F_excess` 的相关性和条件增量 IC；
- 同日 09:35 可得因子对既定 `[09:44,09:45)` VWAP 标签的 IC/Rank IC/分组收益；
- `CKE` 与 `CCC` 的差异：若 CKE 高而 CCC 低，信号更像单周期拥挤；
- raw event、cross-order、cross-cycle 三种去自配对口径的一致性；
- 20ms 与 50ms 的锐度—稳健性权衡。

## 17. 最终判断

“任意多峰”不是没有办法，真正的问题是过去把三个不同任务塞给了一个低阶 resultant：

- 低阶 (R_h) 适合回答特定对称模板；
- characteristic-kernel / 全离散 Fourier U-statistic 适合回答任意非均匀；
- 跨周期 kernel coherence 适合回答机械模板是否重复；
- 跨周期交叉拟合 total variation 适合回答全部重复异常质量，而不强烈惩罚峰数；
- mode tree / persistence / mixture 适合回答峰数和峰位。

本项目最值得新增的不是无限堆叠谐波列，而是一个预先固定带宽、严格去对角、覆盖全部可观测频率的 `CKE`，以及更符合因果链的 `CCC`。它们都能输出每股票日一个数、支持带权事件、未知峰位和任意可分辨峰数；同时保留 `F_excess`，便能把“贴着已知时钟格点的质量”和“任意相位模板的重复性”分开检验。
