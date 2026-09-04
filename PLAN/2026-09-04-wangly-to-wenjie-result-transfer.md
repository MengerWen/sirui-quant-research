# wangly 到 wenjie 结果同步 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在两个完全独立的服务器账户之间，将 `wangly` 已完成的计算结果快速、可续传、可证明完整地单向汇入 `wenjie`。

**Architecture:** `wangly` 先对不可变运行目录生成全量文件与目录清单，最后写入发布 marker；`wenjie` 使用受限的内网只读 `rrsync` 通道拉取，支持断点续传，再以清单和 SHA-256 做独立的闭环校验。校验成功前不产生导入成功 marker。

**Tech Stack:** OpenSSH、`rrsync`、`rsync`、Bash、Python 3 标准库、SHA-256、s3fs 持久目录。

---

## Task 1: 实现发布和校验契约

- 新建 `scripts/result_transfer_contract.py`。
- 覆盖嵌套目录、空目录、空文件、Unicode/空格文件名和大文件。
- 拒绝符号链接和特殊文件；对缺失、多出、内容篡改和来源不符失败关闭。

## Task 2: 实现单向拉取入口

- 新建 `scripts/pull_wangly_result.sh`。
- 固定源端发布边界和目标端导入根目录。
- 启用 partial、append-verify、严格 host key 校验和单目录互斥锁；禁用 delete。

## Task 3: 配置受限的服务器间通道

- 在 `wenjie` 生成专用 Ed25519 密钥。
- 独立比对 `dataserver-2` 主机密钥指纹后写入专用 known-hosts。
- 在 `wangly` 将公钥限制为源 IP + 只读 `rrsync` + 无 shell/无转发。

## Task 4: 真实 s3fs 端到端验收

- 在 `wangly` 发布 canary，在 `wenjie` 拉取并生成导入 marker。
- 对源和目标文件集合及 SHA-256 做全量对比，记录耗时和有效吞吐。
- 验证中断后续传，并确认 shell、反向写入、越界路径全部被拒绝。

## Task 5: 提交、推送和部署

- 只提交本计划相关文件，不纳入现有未提交工作。
- 推送 `main`，确认 `wenjie` 运行检出可快进到该 revision。
- 记录验收证据与日常使用命令。
