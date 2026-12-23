# AI-2 联合分析与故障恢复

2026-12-22 · [实施计划](../../law-firm-agent-ai-implementation-plan.md) · [V04 验收口径](../../law-firm-agent-ai-evaluation.md) · [本地模型网关](../ai1/README.md)

## 本机验证记录

2026-12-22 在 `main` 的 `b1dc94e` 和已有本地改动上验证。以归档的 `source-hashes.csv` 标识本轮涉及文件。全部使用虚构材料。没有引入新的生产依赖，未进行专业盲测或真实案卷试点。

| 检查 | 实测结果 | 本机日志 |
| --- | --- | --- |
| 配置和数据库 | 系统检查通过，无遗漏迁移。在独立测试库 `law_eval` 应用 0019 成功。反向迁移仅检查计划，未执行删表。开发库和生产库未变更。 | `checks.log` |
| 后端回归 | 202/202 通过，用时 371.636 秒。其中 V04 为 19/19，涵盖半成品隔离、错误引用、换版、原地改页、撤权、租约过期、有限重试、取消和旧任务迟到。初跑的 14 项保留供对照。 | `regression.log`、`v04-final.log`、`v04.log` |
| 并发和中断 | 同一请求并发返回 201 和 200，只建一轮。争抢同一步只有一次领取，同一回执并发提交仅一次生效。审计写入异常时汇总随事务回滚。三个新进程分别在核对前、核对后及汇总后处理 0、1、0 个步骤。 | `regression.log` 中的 `RecoveryTests` |
| 备份恢复 | 从待核轮次备份恢复到隔离库，仍等待人工核对。确认后仅产生一次汇总审计，原测试库仍处于待核状态。 | `regression.log` 中的 `test_backup_restores_wait_without_publishing` |
| 前端 | Vitest 4 个文件共 33/33 通过，TypeScript 检查及 Vite 构建通过。 | `web-tests.log`、`web-build.log` |
| 桌面和本地模型 | Tauri 与 `qwen3:8b` 首次未通过。修正后同一组材料复验 1/1 通过，用时 10.287 秒。 | `desktop.log`、`diagnostic.log`、`diagnostic-event.log`、`desktop-recheck.log` |

首次桌面测试中，时间线提取了两条事件，事实分支只返回 9 个输出 token，结构无效，系统阻止了汇总。仅在联合分析的事实提示中明确可提取无金额的发货、交付和签收事件，保留原有结构和原文校验。复验沿用日期分别为 2026-03-02 和 2026-03-05 的两份虚构材料。第一路完成时界面没有展示引文，两路完成后展示 1 条事实候选和 2 条时间线候选。人工核对后仅产生一次汇总审计，未写入案件事实或单项建议。另起一轮取消后没有额外汇总。该样本验证流程，不能据此推断模型对其他案卷的准确率。

## 办案人员如何使用

1. 在已立案事项的「建议与决定」选择材料和页码，点击「发起联合分析」。事实提取只读取指定页，时间线读取本案当前版本的材料页。模拟模式会显示「模拟结果」。
2. 等两路均完成后，核对候选、材料版本、页码、引文及分歧。界面支持手工刷新。任何一路仍在运行时只能看到进度。程序关闭或重启不会代替用户作决定。
3. 来源无误且需要汇总时选择「已核对两路候选，请汇总」。这一步只表示发起人要求整理候选。结果保留两路记录及各自的待核意见，列出输入页数、候选数和待核提示数。不会采纳为案件事实、签署、核销或发送给他人。
4. 如果发现错误、来源待补或希望停止，选择「取消分析」。补正材料后重新发起。收到“状态已变化”或断连提示时先刷新，避免把上次操作结果猜成成功。原来的单项技能和手工办理仍可使用。

## 运行边界

[编排服务](../../apps/practice/analysis.py)使用固定流程，两个独立的必需节点分别为 `fact_extract` 和 `timeline`。只有两项均已完整提交并经人核对，`summary` 才可以领取。用户和模型不能指定任意依赖、工具、执行次数或外发动作。基础模式汇总同轮候选和分歧。[AI-8 多角色模式](../ai8/README.md)另提供按页分批、争点与原文复核。

| 保护 | 实现及回退 |
| --- | --- |
| 最小留存 | 两项用途都须允许保存建议。仅计数、禁用、归档锁定、未解析或需人工辨认时不建单。快照存来源和页摘要，不复制整份输入。分支会保存可供复核的候选和引文，数据库及备份须按案卷管理。 |
| 快照 | 轮次关联案件、发起人和原会话。固定律所、团队、焦点页、材料与页版本、摘要、用途配置、后端、模型名称、提示和技能版本。只使用材料，不读取既有事实、法源、沟通或决策。更换同名模型权重前应停工核对，名称不能识别权重变化。 |
| 并发 | 短事务按案件、轮次加锁。推理在事务外进行。单工作进程顺序执行，多个进程可分别领取两个独立分支。工作进程每轮先处理材料解析，再领取最多一个分析步骤。`run_worker --once` 只跑一轮。 |
| 租约与重试 | 每次领取的凭据包含轮次、步骤和递增尝试号。每次租约 2 分钟，每个步骤最多 3 次。模型暂不可用时分别等待 2 秒和 4 秒。过期结果即使来自同一进程也不能写回。无效候选、超限或缺少必要依据转人工。未完成的轮次自创建起最长 24 小时，超时不自动核准。 |
| 失效 | 领单、取数、发送、交付、恢复及读取时重查来源和授权。新增、换版、原地改页或撤权会使相关轮次失效，需重新分析。取消或判定失效后清除本轮候选。已发出的本机推理可能继续运算，回执会被拒收。检查按访问及调度触发，未实现跨系统即时擦除。 |
| 重复操作 | 每案每人最多一轮处于活动或待核状态。同一请求号与相同来源只建一次。汇总状态和审计同事务提交，写入失败一并回滚。重复确认、迟到回执或旧进程重放不会再次汇总。 |
| 产出限制 | 生成仍受 AI-1 单次上下文限制。基础模式不分批，不执行 OCR 或法律结论复核。输入页数不代表所有相关证据都已找到。失败时不拼接不完整结论。 |

## 接口和维护入口

[桌面组件](../../desktop/src/JointAnalysis.tsx)使用[设备认证接口](../../apps/practice/api.py)的 `/api/v1/matters/{id}/analysis/`。只允许查看和处理本人发起的轮次，不能通过案件成员身份读取同事的分析草稿。原会话失效后不能继续执行旧轮次。

| 方法 | 参数与响应 |
| --- | --- |
| GET | 返回本人最新一轮的 `run`，无记录时为 `null`。返回结果前重新校验，失效时关闭旧轮次。 |
| POST（发起） | `action=start`、`request_id`（UUID）、`material_id` 和 `page`。首次创建返回 201，重复请求返回已有记录。 |
| POST（核对） | `action=review`、`run_id` 和当前 `revision`。只允许待核版本进入汇总队列。 |
| POST（取消） | `action=cancel`、`run_id` 和当前 `revision`。终止活动或待核轮次，重新分析须用新 UUID。 |

## 升级、备份与恢复

[迁移 0019](../../apps/practice/migrations/0019_ai2_analysis.py)仅新增轮次、步骤两张表及相应约束和索引。未改已有业务记录。服务端、工作进程和桌面端应配套更新。旧服务没有联合分析接口。

1. 停止写入和工作进程，按[部署手册](../../deploy/README.md)备份数据库与原件，记录当前迁移号和镜像。先在独立副本演练恢复。
2. 在目标环境检查迁移计划，再将服务的 `practice` 应用迁移至 `0019_ai2_analysis`。未迁移时不要运行新版工作进程。先启服务，再启动同版本 `run_worker` 并核对两路候选。
3. 恢复时使用隔离空库、单独材料目录和同版本服务。启动工作进程前复核账号、设备、授权、材料版本及备份时点后的变动。备份中的旧授权不能代替当前许可。未处理的任务会重新验证，停在人工核对的任务仍需原发起人操作。
4. 回退时先停止新版任务和写入并备份，使用兼容的旧服务、工作进程及桌面版本。可暂留新增表供核查。反向迁移到 0018 会移除两张表及其全部轮次记录，不能当作无损回退。必要时按部署手册恢复升级前备份，在新库核对后再切换。

## 复跑

在项目根目录运行 PowerShell 7。使用已有虚拟环境和前端依赖。先确认 `.env.test` 指向 `APP_ENV=test`、`law_eval`、`127.0.0.1:55433` 的独立 PostgreSQL。各组 Django 测试顺序运行，避免同时创建同名测试库。桌面专项另需本机 Ollama 的 `qwen3:8b`、Tauri 调试程序、WebView2 及 Playwright。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0019 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai2_analysis --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI2_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai2_desktop --settings=config.settings_test
```

[并发和恢复测试](../../tests/integration/test_ai2_analysis.py)使用真实数据库事务、独立 Python 子进程和临时恢复库。[桌面专项](../../tests/e2e/ai2_desktop.py)使用单独的临时窗口和虚构材料。日志在 `logs/ai/ai-2/`，归档在 `reports/2026-12-22-b1dc94e/ai-2/`。二者均由 Git 忽略。
