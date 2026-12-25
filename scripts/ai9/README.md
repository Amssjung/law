# AI-9 受控记忆与纠错

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V10](../../law-firm-agent-ai-evaluation.md) · [治理规则](../../law-firm-agent-ai-governance.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 怎样使用

登录桌面后打开“阅读偏好与共享清单”。在已立案案件的“建议与决定”内打开“本案记忆与纠错”。设置只影响本人有权读取的联合分析展示，适用于基础和多角色模式。候选、异议、核对关口和正式决定保持原样。

| 范围 | 谁可以提交与使用 | 适用依据 |
| --- | --- | --- |
| 个人 | 本人明确选择“原文在前”或“候选在前”。停用或撤回恢复默认。支持删除 | 每人一项生效偏好，不会根据一次改稿自行推断 |
| 私人纠错 | 本人在本案已汇总轮次选择问题类型，仅本人可查看、纠正和取消 | 每轮同类只计一次。[个人复验](../r12/README.md)将标记轮数与本人明确报告的问题复发情况分开显示 |
| 案件 | 有办案权限的律师选择已登记争点及版本，当前有权成员阅读 | 争点换版停止使用，案件锁定后禁止变更案件项。仍有案内权限时可以撤回或删除私人反馈 |
| 团队 | 团队成员提出，另一位本团队指定审核人批准 | 仅本所该团队成员处理本团队案件时应用 |
| 机构 | 律所管理员提出，另一位指定审核人批准 | 仅本所使用，审核权限不授予阅卷权 |

核对项目限签收与验收、付款归属、日期与批次、授权范围。设置有效期为 1–365 天。共享申请不能带正文、案例标识或私人偏好。审核时请核对内容、适用范围和到期时间。生效共享项修改后需要重新批准。停用期间纠正仍保持停用，重新启用共享项也须重新审核。撤回不可直接恢复。

## 数据与交接

- [记忆服务](../../apps/practice/review_memory.py)与[桌面设置](../../desktop/src/ReviewMemory.tsx)使用[设备接口](../../contracts/api-v1.json)中的 `/api/v1/memory/` 和 `/api/v1/matters/{id}/memory/`。GET 列出当前可见记录、选项和允许操作。POST 按范围校验字段，变更需提交记录编号及版本。冲突后重新读取。
- [联合分析](../../apps/practice/analysis.py)通过原有授权和结果检查后，再按当前成员、角色、状态和期限重新筛选。给当前收件人附加提示和阅读顺序，不把私人偏好混入模型输入、持久化报告或其他人的汇总。首次交付某条记忆的某一版本时记录轮次关联。设置内可查本人仍有权访问的关联轮次，重复拉取不重复计数。
- 个人和私人反馈审计不带身份、对象编号或文本。临时改稿只存在当前桌面控件，关闭或刷新可能丢失。应用不保存改稿，不自动修改代码、业务规则、权限或模型权重。
- [迁移 0023](../../apps/practice/migrations/0023_ai9_review_memory.py)新增记忆和展示关联表。按[部署手册](../../deploy/README.md)先做隔离升级演练。恢复待复核期间禁止读取记忆。核对备份之后的权限、撤回与删除后，确认命令仍会停用恢复的生效及待审项。必须由本人重新启用，共享项需重新审批。历史备份须依留存制度另行处理。

## 验证记录

使用 main 的 b1dc94e 加既有工作区改动、虚构案件、独立 PostgreSQL 与模拟模型。日志位于 `logs/ai/ai-9/`，归档位于 `reports/2026-12-23-b1dc94e/ai-9/`。未迁移开发或生产库，未开展真实案卷试点、模型训练或外部联调。

| 检查 | 结果及日志 |
| --- | --- |
| 后端 | [初轮专项](../../tests/integration/test_ai9_memory.py) 10 项通过，当时全量 277 项通过。见 `focus.log`、`regression.log` |
| 最终复验 | 补充跨案、停用后纠正、归档撤回、申请人离队和独立恢复后，相关 49 项通过，含 AI-9 的 15 项。与全量回归有重叠。见 `focus-final.log` |
| 前端与配置 | Django 检查及迁移差异检查通过，前端 33 项、TypeScript 及 Vite 构建通过。见 `checks-final.log`、`web-final-tests.log`、`web-final-build.log` |
| 实际桌面 | [记忆与反馈](../../tests/e2e/ai9_desktop.py)、[草稿与归属撤回](../../tests/e2e/ai4_desktop.py)共 2 项通过。验证引用顺序确实变化，私人纠错可撤回，临时改写未发起 POST，来源撤回后编辑区清除。见 `desktop.log` |

上述结果覆盖明确标记和有限选项。不能据此推断专业准确率提高。复杂模板、独立反例、跨端即时撤回、人员退出和大规模长期记录见 AI9-01、AI9-02。

## 复跑

使用已有项目环境和本机 Tauri 调试程序。以下 Django 测试按顺序运行。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0023 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai9_memory tests.integration.test_ai5_retrieval.RecoveryTests tests.integration.test_ai7_legal.RestoreTest tests.integration.test_ai8_team tests.integration.test_ai2_analysis --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI9_LIVE='1'
$env:LAW_AI4_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai9_desktop tests.e2e.ai4_desktop --settings=config.settings_test
```
