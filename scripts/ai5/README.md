# AI-5 本案与脱敏案例卡检索

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V02、V07](../../law-firm-agent-ai-evaluation.md) · [复验清单](../../law-firm-agent-open-items.md)

## 本机验收记录

以 `main` 的 `b1dc94e` 加已有工作区修改为基础。Django 系统检查通过，无迁移差异。后端全量回归 232 项通过。随后加强数值边界、读取后授权复核和测试断言，复跑相关专项 7 项通过，含管理端独立启用和禁止扩大留存。前端 33 项及 TypeScript、Vite 构建通过。独立 [Tauri 测试](../../tests/e2e/ai5_desktop.py)使用本地真实向量模型，两轮各 1 项通过。首轮测试服务记录两次回环连接 `Broken pipe`，原因未确定。加上检索响应断言后复跑无此警告，混合检索、无命中、精确查找“尾款”和撤权后重查分别返回 200、200、200、404。失焦清除通过模拟窗口失焦事件验证，未实测等待一分钟。

日志保存在 `logs/ai/ai-5/`，本机验收副本见 `reports/2026-12-23-b1dc94e/ai-5/`。源码摘要对应本轮相关文件。未接入外部模型或真实案卷，未迁移开发库或部署环境。

## 使用和判断

在已获授权的立案事项中打开「建议与决定 → 检索线索」。先用混合检索查看同一问题的几种表述，再用精确模式查金额或编号。逐项核对材料编号、版本、页码、原文和上下文。否定标记只是措辞提示，不能据此判定事实、证据效力或法律结论。待核、缺页及 OCR 候选另查材料覆盖清单。未命中不能证明没有其他证据。

切换到「获准复用的脱敏案例卡」会清空搜索框，检索仅覆盖获准公开的标题、争点、背景、事实与证据、处理结果和不可照搬事项。此处的编号和位置属于卡片，不能回溯旧案原件，也不进入本案事实。页面不自动采纳、不发送、不写回材料。改动条件即撤下旧结果，失焦、隐藏或结果显示一分钟后清除。已被其他人撤权时须重新查询，已看过的摘录无法收回。

## 对照结果

同一虚构百页卷排除一页撤权材料和两页不可读材料，剩余 97 页。三道有答案问题各标注两条依据，另有一道无关问题。按每题前 3 条统计。下表来自本机第二轮 `evaluation-final.log`，各模式在无关问题均无命中。

| 方式 | 目标命中 | 反证或冲突记录 | 额外候选 | 平均毫秒 |
| --- | --- | --- | --- | --- |
| 精确 | 1/6 | 0/3 | 8 | 1.95 |
| 中文关键词 | 1/6 | 0/3 | 8 | 1.66 |
| 纯向量 | 5/6 | 2/3 | 4 | 1394.13 |
| 混合 | 6/6 | 3/3 | 3 | 1394.15 |

- 付款问题中纯向量漏掉乙卷末页。混合在全部片段中独立查找相关主题及否定措辞，甲 17、乙 50 并列。两份送达日期分别位于甲 1、乙 1。数量差异来自甲 30、乙 32。三组都排在前两位。第三位分别混入送达、付款和模板。额外自拟授权、验收及押金问题中混合命中 4/4，含 2 条额外候选，押金无命中。两组均为工程样本，不能外推到真实案件。
- [对照脚本](./evaluate.py)每题重新嵌入问题和全部片段，两种向量模式共享同一批结果并分别计入生成时间。时间仅含排序和相关推理，不含数据库、权限复核、网络到客户端和渲染。第一轮混合平均 2539.17 毫秒，首题约 6.1 秒。未做并发或冷启动保证。
- [集成测试](../../tests/integration/test_ai5_retrieval.py)覆盖权限与版本变化、停用设备或用途、跨团队同名内容、撤卡、旧链接、恢复隔离、仅计数、异常向量及超限回退。恢复测试在独立库重放备份后的撤权，授权人可检索，已撤权人仍返回 404。金额精确匹配另测切段和小数边界。

## 实现与运行边界

- [入口](../../apps/practice/retrieval.py)为设备认证的 `POST /api/v1/matters/{id}/retrieve/`，使用 JSON 字段 `query`（1–128 字）、`scope`（默认 matter 或 cards）、`mode`（默认 hybrid 或 exact、keyword、vector）、`limit`（2–20，默认 6）。查询不放 URL，响应禁止缓存，不触发工作台写入通知。检索只读当前获准页面或 M6 可复用卡片。模型各批调用前后和最终交付前重查会话、授权、来源和用途，失效则丢弃结果。
- [分段及排序](../../apps/practice/ranking.py)按 600 字、重叠 160 字截取原文。匹配统一全半角、大小写、空白和数字千分位，关键词按相邻双字覆盖排序。向量采用归一化余弦相似度，阈值 0.45。混合加权精确、关键词、主题、主体片段和向量，降低模板优先级，尽量保留不同措辞。返回的是片段起点，页内偏移从 0 起算，桌面从 1 起显示。没有跨页主体识别或法律推理。
- [本地网关](../../apps/practice/model_gateway.py)仅在 Ollama 后端且管理端已单独启用时使用本地 `qwen3-embedding:0.6b`，默认关闭。1024 维，每批最多 16 个输入，单次最多 128 个材料片段和一个问题，整次推理预算 60 秒。禁用、超限或模型失败时混合模式标注文字回退，纯向量有可检索片段时返回 503。每类最多 2000 条记录，正文合计最多 200 万字符，超限整次拒绝。跳过页数只计实际存在且未纳入的页，缺失页另由覆盖状态提示。
- 沿用 PostgreSQL 现有表和 0021，不安装 pgvector。向量只保留在请求内，应用数据库只记机构、用途、版本、运行时间与状态等运行信息，不写入检索词、向量、摘录、材料或调用人。模型服务、代理及系统缓存另行现场核验。停用向量不影响文字检索。恢复标记仅限制 AI-5 检索，操作员须先按[部署手册](../../deploy/README.md)隔离并复核变更。旧程序不具备该限制。

## 复跑

项目根目录，PowerShell 7。核实 .env.test 指向本机独立 law_eval 测试库及 55433 端口。Django 测试串行运行。对照脚本和独立桌面测试需本机已安装对应权重，桌面还需已有 Tauri 调试程序、WebView2、Playwright 和前端依赖。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai5_retrieval --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B -m scripts.ai5.evaluate
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI5_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai5_desktop --settings=config.settings_test
```
