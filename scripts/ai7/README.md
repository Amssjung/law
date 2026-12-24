# AI-7 本地法源库与案内核验

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V08](../../law-firm-agent-ai-evaluation.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 交付范围

[首轮阅卷](../ai6/README.md)保留材料清单、原文定位、日期、主体和差异。第三层增加登记案由、争点、当前材料上已登记的证据方向和局限、法源版本、适用前提、待核原因及后续核对提示。证据登记为“不支持”不必然构成反证。未登记争点、仅有单侧证据或材料覆盖不全时，应先补查。

本机使用虚构资料验收。程序不附带真实法源，不联网抓取，不调用模型，不向正式记录写入法律判断。录入法源的授权范围、权威性、完整性、译文准确性及适用性必须由有权人员核实。不能据此认定裁判结果或专业试点已获准。

[公开原页离线整理](../ai14/reliability.md)另提供待核阅读副本与测试格式包。2026-12-24 [R6](../r6/README.md) 已扩充类别、容量、换版对照与原文定位。原页及导出内容不随代码发布，不会自动导入或替换本所版本。

## 维护和回退

1. 先按[部署手册](../../deploy/README.md)备份、隔离演练并应用 [0022](../../apps/practice/migrations/0022_ai7_legal_edition.py)。新表默认空库，按律所隔离。管理端维护角色不获得办案权限。
2. 管理员访问 `/manage/legal/`，提交完整的 UTF-8 JSON 文件。每所批次名唯一，每批 1–5000 条，最多 800 万字节。保留需要查阅的旧版本，不能只提交变动项。仅导入经授权维护的公开或获准所内使用的资料，禁止混入案卷正文、个人信息或保密材料。
3. 另一位指定审核人直接访问同一地址，登录后展开原文，独立对照权威资料并核对适用时期、历史版本、例外、译文和拟替换范围。逐页核实变化，若修改、移除或覆盖日回退须额外确认。批准后原启用版同时停用。过期页面或内容发生变化时重新核查。包摘要用于检测存储变化，不能代替权威来源证明。
4. 管理员或指定审核人可以撤回。已撤回包保留在维护端，不自动回退或重新启用。需要恢复时把复核过的完整内容用新批次名称重新提交并独立批准。备份按版本恢复，切换流量前先核对并重放备份之后的审批和撤回。反向迁移会删除整个法源表。

### 文件约定

[示例文件](./sample.json)全部为虚构资料，`TEST-` 批次仅测试配置允许导入。名称前缀只是防止误用，不能鉴别文本真伪。不得改名充当真实法源。所有字段均需提供，重复键、非法日期、未知字段和同一批内重复的法域、标识、位置、版本、语言及译文标记组合将拒绝。

| 字段 | 含义 |
| --- | --- |
| label / through / entries | 批次名、资料覆盖截止日、条目数组 |
| jurisdiction / authority / kind | 法域、发布机关、类别（法律、行政法规、地方性法规、规章、司法解释、裁判或旧版法规） |
| identifier / locator / version | 资料标识、具体原文位置、版本。标识应足以区分同名文件 |
| source / language / translation | 权威原文定位说明、语种、是否译文的布尔值。系统不访问来源地址 |
| effective / expires | 首个生效日、首个失效日。失效日当天已不包含在版本内，未列明用 null |
| verified_on | 来源核验日期，不早于资料覆盖截止日，不晚于本地当天。全部日期用 YYYY-MM-DD |
| conditions / transition / text | 适用前提、过渡条款、原文。过渡条款未列明时用空串，须另核。正文最多 12000 字 |

## 案内使用

在「建议与决定 → 首轮阅卷 → 开始阅卷」查看第三层。选择目录项或手工输入法源标识及位置，明确法域和争议日期。止日留空按单日查询。多个法域用顿号分隔，可指定版本或粘贴待核引文。修改输入即隐藏旧核验结果。关闭、失焦、隐藏或一分钟后清除。撤权及法源撤回后重查不会交付旧内容，跨端即时清除仍待验证。

- [核验规则](../../apps/practice/legal_sources.py)精确匹配法域、标识、位置。对争议起止日均作包含处理。多法域、版本重叠或跨版、原文不覆盖时段、超出离线截止日、译文、过渡条款、版本不符或引文不符均转待核。查无原文不补造条款。
- 引文只检查指定原文中的连续文字，桌面先去掉两端空白。多处命中时显示首处并转人工补核。没有提交引文时只核版本。未证明论点受到原文支持，也未判断合同、交易或当事人是否满足条件。须复核上下文、相反材料及例外。
- [案内接口](../../apps/practice/volume_review.py)沿用设备认证的 `/api/v1/matters/{id}/volume-review/`。GET 返回当次报告和启用目录。POST 接收 edition、jurisdictions、start、end、identifier、locator、version、quote。最后两项未指定传空串。请求体不写入 URL。核验会重新生成前三层报告。过期目录返回 409，不交付旧结果。恢复隔离期间返回 503。管理端只维护法源，案件权限仍由案内接口独立核查。
- 当前只比较手动指定的一个标识和位置。没有自动跨条检索、法源关系推理、条件满足判断或历史报告追溯。后续专业验证、数据许可和容量问题见 AI7-01 至 AI7-03。

## 复验记录

基于 main 的 `b1dc94e` 加此前工作区改动。首次 11 项中 9 项因创建批次未显式写入所属律所而失败，数据库拒绝写入。修正为绑定登录管理员的律所后 11 项通过。后端全量回归 254 项通过。整理引文判断、管理端查询及单日切换后，AI-6 和 AI-7 最终相关复验 22 项通过。Django 检查通过，无迁移差异。仅在独立测试库应用 0022。

- [后端专项](../../tests/integration/test_ai7_legal.py)覆盖历史版本交界日、跨期、重叠、译文、过渡、跨域、不存在的条目、错误引文、损坏法源包、复核分离、撤回、跨所、分析中变化以及隔离库恢复。
- 前端 33 项、类型检查和构建通过。[管理网页及独立 Tauri](../../tests/e2e/ai7_desktop.py)联测 1 项通过，验证两个账号提交和批准、旧文匹配、新版拒绝旧引文、跨域待核及撤回。原有 AI-6 桌面回归 1 项通过。PDF 内容流警告来自故意损坏的第 17 页。
- 本机日志在 `logs/ai/ai-7/`，验收副本在 `reports/2026-12-23-b1dc94e/ai-7/`。首次失败日志含虚构条目片段，禁止用真实资料复跑这些测试。

## 复跑命令

项目根目录使用 PowerShell 7、现有虚拟环境、Tauri 调试程序、Playwright 和 WebView2。核对 .env.test 指向本机独立 law_eval 及端口 55433。测试组串行执行。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0022 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai7_legal tests.integration.test_ai6_volume --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI7_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai7_desktop --settings=config.settings_test
$env:LAW_AI6_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai6_desktop --settings=config.settings_test
```
