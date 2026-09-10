# 汇报标签与在线归类 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 实施汇报标签、筛选、在线批量维护、备份和离线快照，验证后提交推送 main。

**Architecture:** 现有原生 JS 页面继续使用。标签状态和纯函数独立成模块；Cloudflare Worker + SQLite Durable Object 统一存储，校验 Access JWT 与编辑者邮箱，使用版本号防止覆盖。浏览器保留失败草稿，导入导出显式操作。

**Tech Stack:** Python 构建、原生 JavaScript/CSS、Cloudflare Workers/Durable Objects、Node test、Playwright。

---

### Task 1: 数据与保存
- 新增 site/js/tag-model.js：校验标签/关联，增删改、合并、批量归类、组合筛选、关键词建议。
- 新增 worker/index.js：Access JWT 校验、只读/编辑角色、状态 GET/PUT、版本冲突、大小限制。
- 修改 wrangler.jsonc 与 package.json：绑定和 SQLite migration，固定依赖。
- 测试：node --test tests/tag-model.test.cjs tests/tag-api.test.mjs；拒绝非法标签、未授权写入、旧版本写入。

### Task 2: 网页交互
- 新增 site/js/report-tags.js 与 site/css/report-tags.css；修改 daily.js/index.html/router.js。
- 完成汇报一览显隐、标签横向滚动、搜索、单选/组合筛选、未标记、主题链接、导航联动。
- 完成管理弹窗、标签 CRUD/排序/合并、批量归类、摘要、单篇快捷编辑、建议采纳、撤销、自动保存和失败重试。
- 验证：本地 Worker 浏览器操作覆盖所有按钮和窄屏，切换筛选不重载正文。

### Task 3: 备份与离线
- 新增 content/report-tags.json 初始标签；build.py 把快照写入 manifest，支持指定导出快照。
- 管理器导入导出，未保存草稿导出，标签状态与文章正文独立。
- 测试 build.py --offline 和正常构建，file:// 使用不依赖在线 API。

### Task 4: 验证与交付
- 运行已有 Python 测试与新增 JS 测试、API 集成测试、桌面/移动端浏览器测试。
- 补充 README.md/DEPLOY.md：编辑者配置、Access 校验、保存失败/冲突、快照备份。
- git diff --check，审查只包含本任务文件，commit/push main；检查远端部署状态。

## 验证记录

- 2026-09-07：全部功能已实施，用户补充所有通过当前 Access 验证的邮箱都可以编辑。
- Python 测试 35 项、Node 数据/接口测试 11 项、浏览器端到端测试 8 项全部通过。
- 正常版与离线版构建成功；Cloudflare Worker dry-run 成功，SQLite Durable Object 绑定有效。
- 桌面与 390px 手机截图已检查；浏览器测试包含失败草稿恢复、响应丢失重试、并发冲突、保存中继续编辑与 API 断连恢复。
- 已提交并推送 main：7896f7d9782ce572cdb13f867733be9c6bd3b75d。正在确认 Cloudflare Workers Builds 结果。
`n- Cloudflare 最新检查已成功：2026-09-07 15:17:33（上海），版本 1b26c324-9d5d-48ac-89a2-9394421379d1。完成发布。
