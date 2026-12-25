# 协同分析的重新核对与个人复验

[队列与人工关口](../r5/README.md) · [受控记忆](../ai9/README.md) · [复验记录](../../law-firm-agent-ai-evaluation.md) · [待核事项](../../law-firm-agent-open-items.md)

## 从异议回到原句

多角色分析汇总后，点击“异议汇总”中的编号，桌面将焦点移到对应的原句和处理意见。编号只在这一轮有效，先列原文异议，再列反方问题。一个原句可能同时引出多种问题，按核对项计数。主分析未覆盖的异议另列为“反对直接采信”，仍保留人工选择，不重复计入总数。建议补证需另行跟进。候选上的待核提示单独计数。

[服务端](../../apps/practice/analysis.py)在同一轮内收齐所有前置结果，校验交接记录和人工核对后才生成汇总。新汇总的 `summary.review` 提供从 1 开始的编号。每项恰好属于 `pending`、`retain`、`supplement` 之一，`opposed` 单独标记反对直接采信的原文异议。旧客户端省略选择则全部待核。[桌面](../../desktop/src/JointAnalysis.tsx)仍能逐项查看旧报告，不补写历史汇总。

若争点、证据、材料或本案核对目标变化，刷新进度后核对材料版本和页码，再发起新一轮。旧任务迟到的交卷及旧审批均不能写入新轮次。选页、全部时间线批次、原文及争点复核重新执行，需再次人工核对。已知输入改变时采用整轮重算。只有输入和交接仍有效时，才允许重试未完成的步骤。

## 个人复验怎样计数

在“本案记忆与纠错”中选择本轮需要追踪的核对项。后续同案分析须在人工核对前收到该版提示，并已完成汇总。点击“复验轮次”可查看、更正或清除本人对历史轮次的评价。当前版本没有明确回答时显示“暂无明确评价”。

| 本人选择 | 接口值 | 计入自报复发率 |
| --- | --- | --- |
| 问题仍出现 | `repeated` | 分子和分母 |
| 问题未再出现 | `not_repeated` | 仅分母 |
| 有帮助 | `helped` | 单列。提示可能有帮助，问题仍然存在 |
| 本轮不适用 | `irrelevant` | 单列 |
| 未评价或清除评价 | 空串 | 单列 |

自报复发率为“问题仍出现”的轮次除以明确回答是否再出现的轮次。按本人、本案、单条纠错记录及版本分别计算。同一轮可用多条不同提示，不将这些比例相加或作为模型正确率。标记轮数仅表示记录过几次该类纠错。历史“有帮助”保留原义。

[记忆服务](../../apps/practice/review_memory.py)复验来源和每个后续轮次的权限、材料、交接与人工意见。只在同一次持锁读取中复用相邻相同输入的原页快照。不同焦点、模式、会话或新请求会重新读取。旧轮次失效时保留历史展示关联，但从可评价列表和统计中剔除。停用、撤回、过期、模板改变或失去访问权后，重新读取即停止应用。恢复启用按新版本计算。其他设备已打开的内容需刷新。

接口沿用 `assess`。提交本人选择时带上对应轮次的 `run_revision` 和该次评价的 `outcome_revision`。冲突后刷新，不能覆盖他人或旧版本的记录。服务按需计算 `recurrence` 计数，仅本人可见。没有新增数据表。偏好和评价只用于阅读与复验，不触发自动训练、授权或事实确认。

## 复跑

按[首页](../../README.md)准备专用测试库和既有依赖。以下测试均使用虚构材料，各 Django 套件串行运行。若已选备用端口，在同一终端保留设置。

```powershell
$env:PYTHONUTF8='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_r12_collaboration tests.integration.test_r5_review tests.integration.test_ai2_analysis tests.integration.test_ai8_team tests.integration.test_ai9_memory --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test scripts.r12.history --settings=config.settings_test
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI8_LIVE='1'
$env:LAW_AI9_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai9_desktop tests.e2e.ai8_desktop --settings=config.settings_test
```

[历史复验](./history.py)生成 32 轮基础分析和两种提示，按固定模式填写测试答案，记录三次列表读取的耗时和查询次数，再使其中一轮汇总失效并撤回两条提示。时间只作本机对照。[窗口测试](../../tests/e2e/ai8_desktop.py)需要 Tauri 调试程序、WebView2、Playwright 和本机 Ollama 测试模型。[个人复验窗口](../../tests/e2e/ai9_desktop.py)使用模拟模型。
