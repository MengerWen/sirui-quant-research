# wangly 到 wenjie 结果同步 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在两个完全独立、且不允许服务器间 SSH 的账户之间，将 `wangly` 已完成的计算结果快速、可证明完整地单向汇入 `wenjie`。

**Architecture:** `wangly` 先对不可变运行目录生成全量文件与目录清单，最后写入发布 marker；本地同时建立两个独立堡垒机会话，在 `wangly` 启动一次性内网 HTTPS 端点，再触发 `wenjie` 通过内网直接下载 tar 流。连接用临时证书 SPKI 指纹和一次性 token 双重校验，本地不经过结果字节。目标端再以清单和 SHA-256 做独立的闭环校验，成功前不产生导入 marker。

**Tech Stack:** OpenSSH、HTTPS/TLS、curl、OpenSSL、tar、Python 3 标准库、SHA-256、s3fs 持久目录。

---

## Task 1: 实现发布和校验契约

- 新建 `scripts/result_transfer_contract.py`。
- 覆盖嵌套目录、空目录、空文件、Unicode/空格文件名和大文件。
- 拒绝符号链接和特殊文件；对缺失、多出、内容篡改和来源不符失败关闭。

## Task 2: 实现一次性内网 HTTPS 传输

- 新建 `scripts/serve_wangly_result.py`、`scripts/start_wangly_result_server.sh` 和 `scripts/transfer_wangly_result.py`。
- 固定两个堡垒机别名、源端发布根目录和目标端导入根目录。
- 端点只绑定 `192.168.209.22`、只接受 `192.168.209.21`，使用临时证书、SPKI pin 和 256 位随机 token，一次授权传输后自动退出。
- 使用单条内网长连接流式传输 tar，记录字节数、墙钟和有效吞吐，传输结果不经过本地数据通道。
- 已存在的未验证目录默认拒绝覆盖；只在显式 `--restart-partial` 时替换该精确目录。

## Task 3: 真实 s3fs 端到端验收

- 在 `wangly` 发布 canary，由 `wenjie` 通过内网直接下载并生成导入 marker。
- 对源和目标文件集合及 SHA-256 做全量对比，分别记录大文件吞吐和小文件元数据开销。
- 主动篡改目标副本，确认校验失败且不产生成功 marker。

## Task 4: 提交、推送和部署

- 只提交本计划相关文件，不纳入现有未提交工作。
- 推送 `main`，确认 `wenjie` 运行检出可快进到该 revision。
- `wangly` 当前无 GitHub 读权限，因此只安装从已推送 revision 导出且通过 Git blob hash 比对的发布契约脚本；待其正式运行检出建立后改为 GitHub 部署。
