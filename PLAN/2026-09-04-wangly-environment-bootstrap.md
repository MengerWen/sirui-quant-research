# wangly 计算环境引导 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让 `wangly` 使用与 `wenjie` 相同的仓库 revision、Python 依赖闭包和运行合同，同时保持账户、凭据与持久化结果彼此隔离。

**Architecture:** 本地仓库仍是唯一修改入口；两个服务器 checkout 都只从 GitHub 拉取。`wangly` 使用仓库级只读 deploy key 获取私有仓库，使用账户自己的 `${HOME}/hdd-store` 创建共享 venv、output 和 scratch。环境由仓库内固定 requirements 和清华镜像重建，并以审计 JSON、freeze、pip check 和 SHA-256 验收。计算结果按既有单向发布协议从 `wangly` 汇入 `wenjie`。

**Tech Stack:** Git、GitHub deploy key、OpenSSH、Bash、uv、CPython 3.14、PyPI 清华镜像、pytest。

---

## Task 1: 让服务器环境合同支持两个独立账户

- 把 `scripts/server-env.sh` 的 output/scratch 默认值改为 `${HOME}` 相对路径。
- 增加静态合同测试，证明默认值不再写死账户，同时保留显式环境变量覆盖能力。
- 在本地运行针对性测试。

## Task 2: 建立 wangly 的只读代码同步

- 创建专用于本仓库的 GitHub deploy key，只授予读取权限。
- 在 `wangly` 独立保存该 key 和 GitHub 官方 host key，不复制任何现有登录密钥或密码。
- 从 GitHub 克隆到 `/home/wangly/src/sirui-quant-research`，拉取并验证本次精确 revision、clean worktree 和 `main`。

## Task 3: 重建并验收 wangly 的共享 Python 环境

- 通过 `scripts/install-server-environment.sh` 创建 `/home/wangly/hdd-store/.venvs/sirui`。
- 所有包只从 `https://pypi.tuna.tsinghua.edu.cn/simple` 下载，五个仓库子项目 editable 指向 `wangly` 当前 checkout。
- 核对 Python 版本、requirements 哈希、`pip check`、必需模块导入、editable 路径和环境审计状态。
- 将 `wangly` 与 `wenjie` 的非 editable freeze 做精确比较；账户私有数据凭据只检查可用性，不复制。

## Task 4: 提交、推送并同步两个服务器 checkout

- 只提交本计划相关修改，不纳入本地已有修改和未跟踪文件。
- 推送 `main`，记录精确 revision。
- 两个服务器均 `fetch`、`pull --ff-only`，验证 exact revision 与 clean worktree。
- 在最终 revision 上重新运行环境审计，保存证据。

## Task 5: 固化双账户操作提示词

- 编写可直接复用的 `wangly` 计算任务 prompt。
- 编写可直接复用的 `wangly` 到 `wenjie` 结果同步 prompt。
- 明确 revision、路径、不可变发布、完整性验证、失败关闭和汇报字段。
