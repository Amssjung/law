# AI-10 情境推演、主动质疑与人工复验

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V09、V11](../../law-firm-agent-ai-evaluation.md) · [治理规则](../../law-firm-agent-ai-governance.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 怎样使用

在已立案案件的“建议与决定”里打开“首轮阅卷”，或从多角色分析选择“重新阅卷并查看推演与追问”。新入口重新读取当前案卷，不将旧分析中的模型意见当成证据。即使关闭模型也可以阅卷与追问。

1. 先读材料、关联和专业核对三层。第四层只在有对应线索时提供，手动展开查看推测、其他解释、缺失条件和核实途径。第五层显示影响、应向谁询问和待核问题。没有线索时不编造疑点。
2. 严重的相反付款表述优先提示“反对直接采信”。不要据此直接认定结清或执行抵扣。主体、金额、数量与日期差异保留争议和原文。无效日期提示立即核实，不能自行推算期限。重复标点可暂缓。提示限阅卷范围，不能据此认定所有业务入口都已联动拦截。
3. “转述此推测并保留来源”由服务端引用原假设和上一条转述，无论多少次都保留推测标识。转述客户说法和其他线索分别保存为待核记录。回复属于本案，有权限的成员可见，单条最多 600 字。涉及资金或委托时补问凭证、有效期等。离开窗口、切换线索或阅卷超时会清除未提交内容。
4. 取得凭证后，通过既有材料和事实流程登记、核实完整原句。重新阅卷后，有权限的律师选择复验依据，核对原件、主体、交易和证明范围并写明意见。程序仅核对可追溯条件。律师仍需判断证据是否可信、是否真正支持意见。
5. 界面列出改变的核对意见及保持不变的事项。后续回复或依据变化会使原意见回到待核。原始推测不会被更名为事实，正式事实、余额、期限、决定、记忆和文书不自动更新。

例如，两份材料分别记载“尚未付款”和“已到账”。系统保留付款矛盾，也保留原来的追问。若客户称付款人资金紧张，先追问该说法的来源，核对付款条件、回单和其他解释。即便确认有一笔资金到账，也不能据此证实或否定资金压力。

## 实现和交接

- [阅卷服务](../../apps/practice/volume_review.py)在本所权限和材料版本检查后生成[追问](../../apps/practice/inquiries.py)。[桌面](../../desktop/src/Inquiries.tsx)只显示当前返回的依据。按付款矛盾、优先核实、争议意见、轻微提示排序。最多显示 100 项，另列未展开数量。
- [接口](../../contracts/api-v1.json)的 volume-review 返回 inquiries。POST 至同案 inquiries 时需提交服务器生成的 key、basis、当前 revision 和 kind。client、lead 使用 body，relay 引用本问题的 parent（0 表示原假设），verify 提交 fact、fact_version 与 body，defer 仅适用轻微提示。工作流不接受客户端指定假设内容或确认状态。提交后按当前材料重新生成报告，法源查询需重新核验。
- [迁移 0024](../../apps/practice/migrations/0024_ai10_inquiry_event.py)按案件、问题及顺序保存人工事件。提交在案件锁内检查版本、归档、权限、来源和已有回复。过期请求返回 409，交付前权限或原文变化时回滚。审计摘要不含回复正文。备份含敏感人工回复，按[部署手册](../../deploy/README.md)隔离恢复、复核和回退。
- 复验筛选限扫描完整的当前材料、不同材料中的不同原句、相同且唯一的显式交易类编号、已人工确认的观察记录，以及一致的确认版本和正文。排除客户陈述、部分引文和显式推测。筛选不能证明两份文件相互独立。原始线索换版或差异组合改变时，历史事件不自动附着到新问题。复杂语义、无编号交易、多端历史和专业盲测见 AI10-01、AI10-02。

## 本地验证

基于 main 的 b1dc94e 和既有工作区改动，使用虚构材料和独立测试库。仅测试环境应用 0024。未进行外部联调、真实案件处理或模型训练。运行记录在 `logs/ai/ai-10/`，归档和哈希清单在 `reports/2026-12-23-b1dc94e/ai-10/`。

| 检查 | 结果及日志 |
| --- | --- |
| [专项](../../tests/integration/test_ai10_inquiries.py) | 首轮 10 项有两项未通过。新凭证导致原追问被隐藏，另一个测试重复上传相同材料。修正后 10 项通过。保留 `focus.log`、`focus-fixed.log` |
| 后端回归 | 当时全量 292 项通过，见 `regression.log`。补充同批次日期、重复引文、跨题转述、复验后新信息和提交中依据变化后另做专项复验 |
| 前端与配置 | Django 检查及迁移差异检查通过，前端 33 项、TypeScript 和 Vite 构建通过。见 `checks-final.log`、`web-recheck-tests.log`、`web-recheck-build.log` |
| [真实桌面](../../tests/e2e/ai10_desktop.py) | 首轮四项通过。AI-10 关闭模型，AI-8 用本机模型联测跳转。首轮日志有模型关闭时 React 组件标识重复和一次本机 Broken pipe，另有 AI-6 故意损坏的 PDF 样本警告。已分开记忆和检索组件标识。见 `desktop.log` |
| 最终复验 | `focus-final.log` 相关后端 50 项全部通过，其中 AI-10 为 15 项。`desktop-recheck.log` 四项通过，未再出现重复标识警告。两轮均有一次本机 Broken pipe，未影响断言，原因未定位。AI-6 损坏样本仍有预期的 PDF 解析警告 |

## 复验命令

在项目根目录使用既有测试配置、调试版 Tauri、浏览器及本机模型。Django 测试共用独立测试库，依次运行。补充五个用例后再次运行全量时，总数会与首轮不同。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0024 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai10_inquiries tests.integration.test_ai6_volume tests.integration.test_ai7_legal tests.integration.test_ai8_team --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI10_LIVE='1'
$env:LAW_AI6_LIVE='1'
$env:LAW_AI7_LIVE='1'
$env:LAW_AI8_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai10_desktop tests.e2e.ai6_desktop tests.e2e.ai7_desktop tests.e2e.ai8_desktop --settings=config.settings_test
```
