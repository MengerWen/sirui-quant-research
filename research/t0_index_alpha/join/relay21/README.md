# 确认回款与日内库存

只复用签收的 104 个区间日（2024-08-07 至 2025-09-04，逐日清单见 plan.json）。工程门按原 2024-08-07、2025-01-03、2025-06-04、2025-09-04 四日，同一进程单线程、常驻同一份匿名汇总。固定原 q 上限，300 万与 255 万，单卖先与双向，段末退出。未覆盖的 204 日及 11 个急涨日不外推。输出均为条件代理或合成校验，当前无正式账户结论。

- 复用 join.after.launch 的固定 Git 读取与不可变落盘、join.reconcile.read 的外签和内签核对。按 W18 side_daily 联接 W19 series 与 diff，逐日核对第八轮已签金额。若双向卖先压力减免超过已配对损失，卖先压力差即可翻号。买先未平一侧须另证。
- 复用 factor.reserve.order、tail_plan.prepare、capacity._lot、ledger.events.SettlementQueue。原股数上限、次序与段末时点冻结。每次仅从本户已确认余额分配，日内老股不刷新。单独保留卖先全额备款及交易所实际可卖限制。合成案例通过同一适配入口。
- 运行前先由 stage 核版本与清单。独立树根目录执行 powershell -File research/t0_index_alpha/join/relay21/reproduce.ps1 -Task <任务目录> -Out <独立输出目录>。仅在获授权本机运行。

## 原机后续接线

本机计划输出 binding.json（仅协议、日期、情景及每日摘要）及其 SHA。后续取得 wenjie 机位、分发同一提交及 plan.pins 的 Git 对象后，在独立检出中按项目单锁 guard 依次执行以下子命令。B 为上述独立验签的文件，SHA 为 receipt.binding，G 为首步 pre-gate.json 外部摘要。四日 273 条通过同参资源门后再处理剩余日期，两个阶段均可用原参验重入。依赖同本机采用 Git 归档，需备齐 Python 依赖和固定对象，禁延迟联网拉取。原机未验。

~~~sh
J=research/t0_index_alpha/join/relay21
python -B -P "$J/launch.py" pre --out "$OUT" --binding "$B" --sha "$SHA"
python -B -P "$J/launch.py" pre --out "$OUT" --binding "$B" --sha "$SHA" --gate-sha "$G"
~~~

- adapter.frozen(root, pin, binding, day) 只读 /tmp/wenjie-t0ia-factor-w19/outputs 下 join 日片。逐日核外签、内签、协议和父链，再按 reserve.order 原序复验四臂。pre.json 仅含每日汇总。W19 原名单每股当日最多一次，同股再申请仅在合成测试中验证。
- adapter.run_day(doc, state, day, sellable, budget, mode, evidence, execute) 接上述日片、ledger.account 的独立状态和 Day、可卖交收字典、以分计的预算和两个回调。evidence(date,market,code,leg,side,ns) 由独立验签源提供 Evidence，包括当刻可见限价、实收、完成、成熟日与来源；缺证返回 None。execute(Intent) 必须按账户隔离，返回原生 Tape 或 None。未知回报不释放额度且不交付可续跑状态。回报前不得跨票动用冻结股款。未平腿交由后续有独立回补凭证的账簿处理，禁止跨不连续日递推。
- solo 和 both 只用原单获配量。isolated 和 relay 只以原 q 为上限，按确认库存与预算重分，前者不回流。后者仅回流已确认撤余、买先平仓净款、卖先买回后扣除损失的原备款，不额外动用卖先利润或买入改善价差。计划费逐单上取整到分，实际簿记按原生 1e-7 元。分组压力不能当作交收。真实输入缺口见 W19 contract。
- daily 中 solo、both 均为卖先，buy 为双向里的买先。outside、sweep_out 与 within 分开。entry_only 和 exit_only 表示仅对应一端缺证。无配对净额保留 null，求和只纳入已配对贡献。daily_identity 留空，signed_key_groups 只识别汇总层面的同键变化。买先正损失粗界仅适用于冻结限价含费、卖出净款非负的假设，取缺证当日全体买先支出的和，不能解释为真实止损。最小补件为每日限内缺证买先按原股数和限价含费买入、当日已证跌停价扣费卖出的双端分额及键数量摘要。实际估值仍需独立终值。