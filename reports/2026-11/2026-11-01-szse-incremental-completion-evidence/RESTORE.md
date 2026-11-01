# 深市80日成果恢复说明

正式集合为上级目录的 result-collection-final.json，SHA-256 为 3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6。其37份验收凭证均在上级 acceptances/，面板继续位于原签收批次，无须复制。

control.zip 与 control-manifest.json 保存本轮36个控制根，共1269个文件。先按 receipt.json 的 SHA 校验，再使用已发布08e9d370版本 scripts/local_artifact_archive.py 的 verify、restore 入口恢复到新目录。取回包后，只在清单工作副本中将 archive 改为取回 ZIP 的绝对路径；payload 保持原样。原控制根为 /home/wangly/.local/state/sirui，相对路径和修改时间均已实际恢复核对。不要覆盖正在使用的目录。

包不含因子面板、安装包或原始L2。冻结参数、82日输入、原601日验收及原603日暂停包继续在既有持久位置保留；源码由GitHub的08e9d370bcebf7db8e9e7faa1eac774b1402dab3恢复。依赖缓存丢失时按锁文件重建并重新验收，不能只恢复身份清单就认定环境有效。

本轮结果已完成，无需重新计算历史日期。控制及有界缓存用于后续增量衔接、签收审计与恢复核对，复查日2026-11-09；日期到达不自动删除。
