# R6 法源容量、换版复核与官方原页比对

2026-12-24 · [原有维护说明](../ai7/README.md) · [评测矩阵](../../law-firm-agent-ai-evaluation.md) · [遗留事项](../../law-firm-agent-open-items.md)

**本轮只验证工程流程。** 公开条文仅在本机隔离测试库演练提交、独立账号批准、查询和撤回。全部保持待核。没有向开发库、正式库导入资料，没有向外部服务发送案件、引文、用户信息或查询词。测试账号之间的确认不能替代有资格的审核人签字。

## 供维护人员使用

- 批次仍按律所整库替换。每包 1–5000 条，原文件上限 8,000,000 字节。新增法律、行政法规、地方性法规、规章和司法解释，保留原有法规及裁判。类别是资料属性，系统不据此自动推定效力位阶或适用性。
- 在管理端“本地法源库”选择批次，按类别与变化类型筛选，每页 25 条，可输入页码跳转。待审批包与当时启用包按法域、标识、位置、版本、语言、译文标志比较，列出新增、保留、仅更新核验日、修改、移除。修改展示新旧原文与条件，移除显示旧记录。换条号或版本名显示为移除加新增，须核实对应关系。
- 审核人核查原件、完整性、有效期、沿革、例外、过渡规定、翻译和授权。若修改、移除旧条目或覆盖日期回退，另行确认风险。筛选只影响当前显示，批准范围始终是整批。批准时再次检查提交人的本所维护权限、另一人的审核权限、候选摘要、当前批次号及原启用版摘要。过期页面和损坏批次不能覆盖在用库。原库损坏时先停用并排查，核实备份后重新提交。
- 数据库保留旧批次和审批信息。差异视图在待复核期间按当前启用版计算，不保存每个页面的阅读证明。撤回后不自动启用任何历史包。保留需要的历史版本时，在新包中同时提供对应旧条目。恢复或回退见[部署手册](../../deploy/README.md)。

## 供办案人员使用

“建议与决定 → 首轮阅卷 → 第三层”中按类别、法域、名称或条号缩小目录，多个关键字用空格分隔。目录只显示前 100 项，筛选后重新选定原文位置，或填入准确标识。提交争议时点和引文后，系统在指定法域、版本、位置的原文上核验连续文字并突出显示命中处。变更条件后须重新核对。

[核验服务](../../apps/practice/legal_sources.py)向原目录增加按相同下标对应的 `kinds`，核验结果增加 `locations`。每个命中记录候选下标、起止偏移和是否重复。后端位置按 Unicode 码点从零计数，区间左闭右开。[桌面](../../desktop/src/LegalReview.tsx)从第 1 字显示。多处相同文字只标出首处并提示补充上下文，此时文书引用复核也不放行。过渡、跨版、跨域、译文、版本不符或未覆盖完整时段等仍需人工核查。文字位置与适用判断分别展示。

## 公开页面证据

| 最高人民法院网站原页 | 分类 | 提取条数 | 与前次副本比较 |
| --- | --- | ---: | --- |
| [中华人民共和国民法典](https://www.court.gov.cn/zixun/xiangqing/233181.html) | 法律 | 1260 | 原始 HTML 摘要和逐条记录一致 |
| [合同编通则司法解释](https://www.court.gov.cn/zixun/xiangqing/419382.html) | 司法解释 | 69 | 原始 HTML 摘要和逐条记录一致 |

前次副本采集于 2026-12-23，本轮于 2026-12-24 重新下载上述两个固定页面。一致性仅针对这两份发布页和本次保存的副本，不能推断无后续修改、废止、解释或过渡安排。

[整理程序](../ai7/prepare_public.py)默认保留历史 201 条试验口径。指定 `--full` 时检查标题、版次、顺序、数量和末条施行日期，整理成 1329 条完整测试包。每条附 `test_source_sha256`。该字段只允许在测试配置的 `TEST-` 批次中出现，即使仅改批次名也不能转入正式环境。采集日是本次测试的日期占位，未作有效性背书。不得删字段或改名作为正式资料。程序无法鉴别有意重新编造来源的文件。

[公开原页专项](./public_review.py)以另一条路径对 HTML 去标签、解实体并忽略排版空白，逐条顺序定位，再逐字比较提取文本与数据库回读。对每条使用开头最多 2000 字核对位置，另将首字换成错误字符。首尾条目还经过案内 HTTP 接口。该试验只测指定位置的字面核对，未测试断章取义、推理或裁判预测。

## 复跑

在项目根目录使用 PowerShell、项目虚拟环境和专用测试配置。按上表两个固定地址另存 UTF-8 原始 HTML 至 `logs/ai/r6/233181.html` 和 `logs/ai/r6/419382.html`，保留原始副本。下例重建本次快照，已有输出目录须先另存，整理程序拒绝覆盖。重新采集时使用实际采集日。若原页较旧副本变化，先逐项审查差异。

```powershell
$env:PYTHONUTF8='1'
.venv/Scripts/python.exe -B -m scripts.ai7.prepare_public logs/ai/r6 --full --collected 2026-12-24 --output logs/ai/r6/public
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_r6_legal tests.integration.test_ai7_legal tests.integration.test_ai6_volume tests.integration.test_ai11_documents scripts.ai14.test_reliability --settings=config.settings_test
$env:LAW_R6_PUBLIC='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test scripts.r6.public_review --settings=config.settings_test
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI7_LIVE='1'
$env:LAW_AI6_LIVE='1'
$env:LAW_AI11_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai7_desktop tests.e2e.ai6_desktop tests.e2e.ai11_desktop --settings=config.settings_test
```

真实窗口另需 Tauri 调试程序、WebView2 和 Playwright。逐组串行执行。原始网页和生成的测试包只保留在本地。
