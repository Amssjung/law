# AI-6 首轮阅卷与差异核对

2026-12-23 · [实施顺序](../../law-firm-agent-ai-implementation-plan.md) · [验收矩阵](../../law-firm-agent-ai-evaluation.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 使用范围

在已获授权的立案事项中打开「建议与决定 → 首轮阅卷 → 开始阅卷」。本轮提供材料清单与关联线索两层内容。采用本地规则，不依赖向量排名或生成模型。报告仅供人工复核，不提供第三层法源分析，不会登记事实、代为确认归属、改动期限或批准方案。

1. 先核对「逐页清单」中的文件名、材料编号、版本、应有页数、缺页、长行、疑似模板和续表。页码相同也要分别回查对应材料。解析失败、未核 OCR、缺单位的页及页数不明的 PDF 不参与提取。尚无页码的材料只列在文件清单里，未完成页数无法涵盖未知总量。
2. 查看「差异待核」的不同说法及核对问题，再查「主体线索」「时间线」和「全部摘录」。明确日期按日排序，年份未注明及无效日期放在末尾。每条摘录带材料编号、版本、页码和页内起点。对照原件核实上下文、授权和实际交易。不得只按名称、日期或金额合并不同主体与事件。
3. 「账款记录」分列客户陈述、收入归属、有效核算、和解及剩余待核款。未明确归属不抵扣。材料更新、事实修订或撤权后重新阅卷，旧结果在重新请求时先清空。关闭、窗口失焦、隐藏或一分钟后清除。跨端已展示内容即时撤回尚待验证。
4. 遇到未处理材料先看解析进度，有缺口时按 [AI-3](../ai3/README.md) 补算。若来源在分析期间发生变化，整份报告作废。没有发现差异不能证明不存在反证。

## 本机验证

基于 main 的 `b1dc94e` 和既有工作区改动。使用虚构材料、独立 PostgreSQL 测试库及临时桌面配置。初轮 9 项中，测试夹具两次上传完全相同的 PDF，触发已有去重，第二次返回 200。跨卷用例改用独立的已解析页样本，保留真实 PDF 导入和修复测试。修正后 9 项通过，后端全量回归 241 项通过。随后加强长句、模板和叙述式主体识别，新增 2 项反例。最终复跑 AI-3 至 AI-6 共 41 项通过，其中本阶段 11 项。前端 33 项、TypeScript 和 Vite 构建通过。Django 检查通过，无迁移差异。

| 场景 | 观察结果 |
| --- | --- |
| V05 虚构 PDF 100 页 | 第 17 页损坏、第 41 页扫描待核、第 66 页跨页表格缺单位。扫描 97 页，修复换版后复用 97 页解析结果，重新扫描 100 页。另测缺页和未知页数。日志中的 `Page contents are not a stream or an array: 42` 来自故意损坏的测试页 |
| AI-0 两卷共 100 页 | 1 页撤权不进入规则评测，99 页可见，97 页可扫描。第一版找到送达日期、付款、收货数量 3 组差异，包含乙卷末页反证。换版后付款差异消失，其余 2 组保留。两版各 6 条引文按原文和偏移核对。另有接口样本将 3 页都设为待核，单独验证排除待核页 |
| 主体、时间及币种 | 同一合同编号的签约方、收款方与开票方名称不同，提出委托收款等核实问题。不同编号分开。仅列原文和待核线索，不认定关联关系。比较不同币种，不折算。无效日期和缺年份不自动补齐 |
| V06 归属变化 | 客户称 80 万，10 万收入未归属时无核算余额，确认并核算后显示 70 万。撤回后不再显示该余额，60 万和解与 30 万剩余待核款保留 |
| 权限与版本 | 未授权、停用设备、分析中撤权均不返回摘录。处理中换页返回 409。撤回材料不参与清单。恢复复用 AI-5 的待复核限制 |
| 独立 Tauri 1/1 | 关闭模型后用 3 份材料、102 页实测分页、待核过滤、主体、付款差异、时间线、关闭清空及撤权重查 404。未测试实际等待一分钟或跨端即时撤回 |
| 5000 页合成文本 | 固定题首尾相反表述被并列。纯规则扫描约 1322 毫秒。两版小卷约 3.43、2.80 毫秒。均未计数据库、权限复核、解析、传输及渲染开销 |

开发样本已用于调试。结果不能推算新案件准确率。未调用云服务，未接入真实案卷，未更新开发库或生产环境。日志在 `logs/ai/ai-6/`，受控副本在 `reports/2026-12-23-b1dc94e/ai-6/`。

## 工程边界与回退

- [只读接口](../../apps/practice/volume_review.py)为设备认证的 `GET /api/v1/matters/{id}/volume-review/`。从当前持有且未被新版替代的材料出发，按页读取，交付前复查人员、会话、案件、材料版本、页内容和状态。响应禁止缓存。规则扫描期间不持有数据库事务。报告在请求内重建，不保存副本。原有核算记录须有可用的当前依据才能纳入报告。
- [规则](../../apps/practice/reading_rules.py)核对显式编号、主体称谓、付款措辞、日期、数量和金额。差异按不同表述各取一个示例，全部提取结果另列。未明确编号的角色仅提示关联范围待核。超过 600 字的连续长句按 120 字重叠保留待核摘录，不从断点推算金额、日期或主体。疑问、模板和长句不参与差异判断。缺少上下文时可能漏检或误报。
- 单次上限 10000 页及 400 万字符，超限返回 422。最多 2000 条摘录，达到上限后标出无法继续收录的页。批次读取和桌面分页不等于模型逐页理解。暂无跨请求断点续算、人工已核标签或复杂表格还原。历史、别名、隐含关系、跨句否定和专业盲测见 AI6-01 至 AI6-03。
- 沿用 0021，不引入新依赖或持久索引。停用时停止请求，按[部署手册](../../deploy/README.md)配套回退服务和桌面。恢复时仍须隔离并重放权限变更。

## 复跑

项目根目录，使用 PowerShell 7、已有虚拟环境和桌面依赖。先核对 .env.test 为本机 law_eval、端口 55433。Django 各组串行。桌面专项还需已有 Tauri 调试程序、WebView2 和 Playwright。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync python -B -m scripts.ai6.evaluate
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai6_volume tests.integration.test_ai3_coverage tests.integration.test_ai4_provenance tests.integration.test_ai5_retrieval --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI6_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai6_desktop --settings=config.settings_test
```
