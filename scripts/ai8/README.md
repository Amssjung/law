# AI-8 多角色分析与独立复核

2026-12-23 · [实施计划](../../law-firm-agent-ai-implementation-plan.md) · [V04、V09](../../law-firm-agent-ai-evaluation.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 使用与边界

在已立案案件的“建议与决定”里选择材料和页码，点击“发起多角色分析”。基础入口“发起联合分析”仍按 [AI-2](../ai2/README.md) 执行。两种模式共用每人每案一轮在途任务限制。只在两项用途都允许保存候选、材料解析完整且权限有效时运行。不能用于自动认定事实、选择法律、核销、发布或发送。使用者仍需核实材料和模型输出。

[接口](../../contracts/api-v1.json)沿用案件 analysis 路径。POST 的 start 操作可选 mode，缺省 basic，新模式 team。相同请求号更改模式、材料或页码均拒绝。GET 只读本人最新一轮，进行中只显示进度。review 操作提交轮次和版本，表示已核对候选和异议并请求汇总。cancel 取消本轮。材料、争点或证据变化后先刷新，再发起新一轮。

## 为什么不会边写边汇总

1. [规划](../../apps/practice/team_analysis.py)由服务端按真实提示长度划分连续整页批次，固定参与角色。所选页事实和各时间线批次通过本地网关，独立原文复核仅接收原页。有已登记争点时增加证据复核，区分缺证、单侧记录、同范围意见不一和范围不同。登记为不支持不等于反证成立。
2. [工作队列](../../apps/practice/analysis.py)复用 AI-2 的轮次、租约、尝试号、有效会话和权限检查。模型推理在事务外，提交时按各批页号及版本核对逐字引文。每次只认当前有效领取。原文扫描不读取模型结论，复用 [AI-6](../ai6/README.md) 规则，另查明确否定及批次日期，记录页内偏移。
3. 分批结果、原文回查和本轮必要的争点复核全部提交后才开放对照。未被完整引用的风险句、已引用但有差异的原文分别提示，列明影响和问题。时间线未引用的页面另列。复核失败在对应角色显示原因，清空候选。不能将空批次或复核超限降级为完整报告。
4. [桌面](../../desktop/src/JointAnalysis.tsx)保留第一层页清单及事实候选、第二层时间线、第三层争点证据、局限与独立异议。核对后只对同轮候选汇总，重新核对材料、团队、用途、模型名、争点与证据版本和待核结果摘要。意见相同不会提高确认等级。缺法源或条件时提示在[首轮阅卷](../ai7/README.md)另行核验。未生成情境推演，未写入正式事实或决定。

## 本机结果

在 main 的 b1dc94e 加既有工作区变更上运行。仅使用虚构材料、独立 PostgreSQL 测试库和本机 qwen3:8b。没有新增迁移或生产依赖。运行日志在项目根目录下的 `logs/ai/ai-8/`，归档及哈希清单在 `reports/2026-12-23-b1dc94e/ai-8/`。

| 检查 | 实测和日志 |
| --- | --- |
| 依赖与复核 | 首轮 29 项和当时的后端全套 264 项通过。补充恢复限制、跨批日期及争点范围后，最终相关 32 项通过，含 AI-8 的 13 项、AI-2 的 19 项。两组有重叠。见 `focus.log`、`regression.log`、`focus-final.log` |
| 遗漏和错配 | [专项测试](../../tests/integration/test_ai8_team.py)令两路同时遗漏否定页，规则找回原句，核对后仍保留异议。还覆盖错批、租约过期、撤权、缺项、换版、改变待核内容和恢复未复核 |
| 真实模型 | [两页样本](./samples.py)加入目录后，首次事实提取返回空列表，网关拒绝。补充回看页首和正文的提示，并按完整提示重新计预算。原样本复验，事实请求 2368 字节，两批时间线各 1779 字节。两条日期、来源和原文均保留。见 `batch.log`、`diagnostic.log`、`diagnostic-reminder.log`、`batch-recheck.log` |
| 真实桌面 | [Tauri 测试](../../tests/e2e/ai8_desktop.py)首次将固定轮询次数当成已领任务数，有三次未领取，界面正确停在排队。测试改为有界等待成功领取，保留前置和内容断言。相同样本 1/1 通过，显示三层、两份异议原文，核对后仅汇总一次，争点换版后重读隐藏旧文。见 `desktop.log`、`desktop-recheck.log`。随后新旧模式联测 2/2 通过，`desktop-both.log` 有一次本机 Broken pipe 提示，未导致断言失败 |
| 工程检查 | Django 检查及迁移差异检查通过。仅查看迁移计划。前端 33 项、TypeScript 及 Vite 构建通过。见 `checks-final.log`、`web-issues-tests.log`、`web-issues-build.log` |

## 限制和回退

每次提示最多 2800 个 UTF-8 字节，最多 32 个时间线批次，每批 1–32 条候选。独立规则扫描沿用 2000 条摘录限制，连续长句超过 600 字或复核线索超过 128 条时停止。单页超限、没有事件或模型漏读均可能需要人工接手。规则可能误报或漏报，目录样本已参与调试。尚未验证独立专业盲题、超大卷、同名模型替换和跨端即时失效。仅对选定任务自动规划，不能自建工具、绕过审核或自行作法律决定。

按[部署手册](../../deploy/README.md)同步更新服务、工作进程和桌面。回退前先停止新任务，处理在途任务并备份。旧版本不识别新流程。恢复待复核期间保持隔离。

## 复跑

使用项目既有虚拟环境、测试配置、前端依赖、Tauri 调试程序和本机 Ollama。各组 Django 测试依次执行。模型探针只使用脚本内置虚构样本。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai8_team tests.integration.test_ai2_analysis --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
uv run --offline --no-sync --env-file .env.test python -B -m scripts.ai8.probe
$env:LAW_AI8_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai8_desktop --settings=config.settings_test
```
