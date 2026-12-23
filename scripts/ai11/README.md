# AI-11 文书草稿、引用校验与独立复核

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V06、V12](../../law-firm-agent-ai-evaluation.md) · [授权边界](../../law-firm-agent-ai-governance.md) · [遗留事项](../../law-firm-agent-open-items.md)

## 使用流程

1. 在本案“建议与决定”里记录客户指示和方案。涉及当前欠款时先关联核算。只有“可以谈”时请补充指示，签约还需承办律师单独核准有效凭证。不要把推测或内部意见写入拟对外的方案。
2. “生成对外草稿”沿用已有模型用途。模型措辞超出确认原文时，明确提示并只显示方案原文。检测到核算错误等严重问题时停止交付。“临时改写草稿”仍是本地编辑，不会自动进入送审记录。
3. 在同一方案下打开“文书草稿与独立复核”。送审稿预览把称呼、条款和可选引文逐段列出，分别标识依据。客户指示、内部意见和授权凭证不自动拼入正文。它可以在模型关闭时按确认原文组稿，需开启草稿用途并允许按案留存。选协商说明或签约前条款核对，确认本案客户或相对方。可附一条当前获准库中的引文，填写法域、标识、位置、版本、起止日期和原文片段。
4. 选择“核对并提交新版本”。明确送审会取代前次结论。正文与已确认方案不一致时拒绝该稿，旧复核暂停，界面恢复方案原文。要改变金额、分期或违约条款，回到“条款有变，重新审核”，重新取得指示和必要授权。输入不完整、权限失败或版本冲突不会覆盖其他人刚提交的记录。
5. 另一位有本案权限的律师重读文书，核对原句、核算、授权范围、拟接收方及法源适用条件，确认后通过本版或退回。提交人或案内律师可以撤回。内部复核只在服务器当地当日内有效。切换窗口或闲置 60 秒会清空未提交编辑。任何状态都不会触发签约、发送、导出、写账或自动修改原决定。

## 验证边界与维护

- [独立核对](../../apps/practice/draft_checks.py)按原始事实和流水编号逐笔回查当前材料版本、页、收入方向、币种和金额，重新计算陈述扣减确认收入的条件余额。示例中陈述 80 万、确认收入 10 万，对应 70 万。另行协商 60 万列为分歧供复核，不将它当成新余额。核算外新确认的收入触发归属复核，不擅自抵扣。
- [服务](../../apps/practice/documents.py)与[桌面](../../desktop/src/DocumentReview.tsx)使用[同一接口](../../contracts/api-v1.json)。GET 读取当前案内版本，POST 携带 action、revision、basis。submit 另需 purpose、recipient、text、legal。approve、return、withdraw 只操作指定版本。动作与审计同事务。未授权、已失效或过期状态不能沿用。只计数策略不提供定向送审记录。
- [迁移 0025](../../apps/practice/migrations/0025_ai11_draft_review.py)记录操作人、动作、送审关联、依据摘要、用途、接收方角色、日期及核验过的法源查询。正文从方案重建。未通过的自由改写、模型回复和错误引文不保存到复核表。最近 20 条历史动作只用于追溯。隔离恢复复核时停用旧送审和批准，见[部署与回退](../../deploy/README.md)。
- 本轮范围限已确认的方案条款和可选法源段。按编号复算和逐字核对有助于发现冲突，无法证明事实真实性、签约权限的实质范围或法律观点成立。多段自由文书、专业盲测及多端即时失效仍见 AI11-01 和 AI11-02。

## 本地验证

基于 main 的 b1dc94e 和既有工作区修改。仅用虚构材料与独立测试库，未对开发库或生产库应用迁移。日志位于 `logs/ai/ai-11/`，复验归档位于 `reports/2026-12-23-b1dc94e/ai-11/`。

| 项目 | 结果及日志 |
| --- | --- |
| Django | 首轮 16 项通过，见 `focus.log`。模型迁移检查及计划通过，见 `checks-final.log` |
| 首轮回归 | `regression.log` 中 313 项有 3 项恢复用例报错。测试进程已加载旧模型，运行期间恢复命令新增了对 restored_at 的引用。须重建独立测试库并在新进程运行 |
| 恢复隔离 | `focus-final.log` 中文书、法源和记忆恢复通过，检索恢复在首次撤权断言得到 503。M7 备份测试共用的材料目录遗留了待复核标记。改为每个用例独立目录，保留权限拦截 |
| 相关复验 | `focus-recheck.log` 原顺序 46 项通过，含 AI-11 的 20 项。撤回后恢复当天较早的备份，旧批准仍失效。AI-5、AI-7、AI-9 的恢复复核一并通过 |
| 桌面 | `desktop.log` 首轮 AI-11、M3 通过。AI-4 把无参数的关闭对照窗口 IPC 误计为保存。核对本机命令后仅排除这一个空请求，监测 POST、PUT、PATCH 和 DELETE。见 `desktop-recheck.log`，最终 3 项通过。复验中本机报告一次 Broken pipe，未影响断言，原因未定位 |
| 最终全量 | `regression-final.log` 中 317 项全部通过，含 AI-11 的 20 项和先前异常的恢复用例。与专项及相关复验存在重叠，不累加 |
| 前端 | `web-preview-tests.log` 中 33 项通过，`web-preview-build.log` 中 TypeScript 和 Vite 构建通过 |

## 复验命令

从项目根目录运行。使用已经配置的测试环境、本机 Ollama、Tauri 调试程序和虚构材料。Django 各组依次执行，均使用同一隔离测试库名。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0025 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai11_documents tests.integration.test_ai4_provenance tests.integration.test_ai7_legal.RestoreTest tests.integration.test_ai9_memory.RestoreMemoryTests tests.integration.test_m7_ops.M7BackupTests tests.integration.test_ai1_gateway.BusinessTests.test_draft_metrics_only_is_anonymous_and_excludes_notes tests.integration.test_m3_agent.M3AgentTests.test_negotiation_does_not_authorize_signing_and_a_change_needs_review tests.integration.test_m3_delivery.DeliveryTests.test_draft_rechecks_approval_and_excludes_internal_notes tests.integration.test_ai5_retrieval.RecoveryTests --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI11_LIVE='1'
$env:LAW_AI4_LIVE='1'
$env:LAW_M3_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai11_desktop tests.e2e.ai4_desktop tests.e2e.m3_desktop --settings=config.settings_test
```
