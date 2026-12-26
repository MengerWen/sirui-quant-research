# 冻结前日清单的分阶段离线验收

## 边界与复用

入口只处理合成页。基线为 a15424634f511672acf2e5fef90bdb3a518eb6a0，原八个 SDK 日期和 execution_authorized=false 均保持不变。没有实取开关，不能把模拟许可、模拟配额或合成签收用于放行取数或判定可卖。

- stage_check.freeze 按 successor42 和 W20 验签件追到原件，重用 gap_days.local、make_plan 和 projection.document。对照 W17、W18、W32、W8、W16 及固定版本的 join、model。日期全集 308，区间来源 104，模型口径 109，四版并集 114，各自的日期摘要独立保存。仍缺 194 日，其中急涨期缺 7/11。不得用版本并集填充任一单源。
- stage_priors.preflight 只接受 MockPermit 和 MockClient。W8 的 _native_day 和 RQSource 原样保留。其 _prepare、_remaining 和 _checked_sdk 涉及真实环境或网络，本入口只模拟它们的前置条件。_page 从已锁定的队列取日期，复用 day_source._guard、_response_date、_space、_verify、encode、commit_bytes。专用解码按 rq_slice 的 reset_index 列校验日期并原样保留空值。
- 单连接按计划先四日，再排余下急涨缺日和其他缺日。每页仅一个 932000.INDX，start_date 与 end_date 都等于前交易日。限 194 次，字节上限取模拟可用量和 64 MiB 的较小者，每次先预留 2 MiB，以 625000 B/s 或更低速度累计虚拟等待。第一份 receipt.json 保存首日实测合成响应字节及余量推算。模拟计量不反映供应商限额、真实流量或用时。
- 请求前用独占创建和 fsync 写 weights.request，成功后校验响应、摘要文件及逐页回执。缓存先验签，遇到占位未结、其他版本、错期、空响应、超额、超时、额度不明或验签失败即停，不重试。跨阶段复查 gate.json 与 gate-verified.json 并逐页回读。零行拒签，缺股、空权重、零权重与缺日分别保留。
- stage_check.consume 用 gap_archive.load_for_join、for_model、lookup 对照 join.relay_days.weights.table 和 model.exposure.state。按前日转换交易所原码，保留沪深以外记录。fraction 是项目假设，历史发布、盘前实收、可卖和未平终值均未证明。

## 本机复算

从仓库根目录执行。先按同目录 2026-12-27-prior-gaps.md 的本机复算段准备独立临时目录和固定 Git 依赖，执行至设置 PYTHONPATH 为止。下列命令只读签收件，写入本次专用的空目录。

```powershell
$mod='research.t0_index_alpha.capacity.stage_check'
$check=Join-Path $out 'final'
& $py -B -m $mod freeze --task "$r" --output "$check"
if ($LASTEXITCODE) {throw 'freeze'}
& $py -B -m $mod inspect --output "$check"
if ($LASTEXITCODE) {throw 'inspect'}
foreach ($phase in 'gate','gate','rest','rest') {
  $extra=@()
  if ($phase -eq 'rest') {
    $extra=@('--gate-sha','2b26cce75f54561f0fd779854d85ee3197e03491b5568acdfac61e1e797e7fc4')
  }
  & $py -B -m $mod $phase --output "$check" @extra
  if ($LASTEXITCODE) {throw $phase}
}
& $py -B scripts/run_windows_pytest.py --log "$out/suite.log" --timeout 300 -- "$p" -p no:cacheprovider -q --tb=short --basetemp "$out/suite-temp"
```

新模拟调用依次应为 4、0、190、0。重入须同摘要。比对 registration.json、gate-verified.json、rest-verified.json 中的版本、样本、输入页和消费者摘要。synthetic 子目录只存测试材料。原权重覆盖率与正式可用日数不变。

## 原机只读预检与重开条件

仅在后续独立获租且原机已有同一 plan.json 时，按项目 guard 运行以下只读命令。它复核计划并列出待查事实，不打开配置或初始化 SDK。

```bash
python -B -m research.t0_index_alpha.capacity.stage_check inspect --output "$approved_plan_directory"
```

真实取数仍需另行授权和独立审阅。须在 wenjie 本人账户验证配置为本人所有的普通文件、权限 0600，复核 SDK 源码与连接库签名、初始化和单日公开接口的全部依赖、保护窗口、同机缓存及占位。额度与剩余日限须在准许的入口逐页前后确认。任一未知即停止。先核 2024-07-01、09-23、09-30 和 2025-03-31，实测首日后重估，实际过四日门及同版审核后才可考虑余项。
