# AI-13 主动跟进、个人待办与机构风险汇总

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V07 与 V14](../../law-firm-agent-ai-evaluation.md) · [人工验收](../../deploy/acceptance-checklist.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 在工作台查看

登录后先看“个人待办与协作提醒”。一案只列一次，同一案可以同时出现逾期、今日到期、七日内到期和期限待核。按案件编号打开原卷，核对实际日期、原始依据、办理状态、签收记录和凭证。未核日期只提示尽快核实。提醒不会登记正式期限、改责任人、签收移交、修改客户承诺或审批。

| 看到的提示 | 触发条件 | 人工核查 |
| --- | --- | --- |
| 本人承办 | 当前用户是有效承办人，案件已立案、未关闭且有待跟进事项 | 先核对逾期与今日到期，再看七日内到期、待核期限、履行和类案问题。既有四栏继续提供各条明细和审核入口 |
| 责任缺口 | 仍有移交未签收，或当前承办人缺位、离所、失去律师角色、团队资格、案件成员身份或有效办案授权 | 由仍有阅卷权的人核对接手人和责任范围。填写接收人姓名或变更承办人均不能代替签收，签收也不能代替授权 |
| 类案复核 | 本案存在未完成的类案复核任务 | 采用团队复核已引用的依据。优先显示复核提示，隐藏原追问提示。提醒不含原问题、来源案号或旧卷内容 |
| 机构风险汇总 | 当前有管理员角色 | 责任缺口、期限跟进、类案复核和履行待核分别只数本人获准查看的在办案件。各类独立去重，不能相加或用来评价人员 |

机构汇总采用暂定分档。零至两件统一显示“不显示”，其余仅显示 3–9 件或 10+ 件。不提供分组筛选、明细跳转、人员排名或全所总数。无权案件不会影响分档。若唯一获权成员离所，须按律所交接程序另行核实并授权。管理员不能据此打开原卷，也不能从“不显示”推断没有风险。

## 实现和回退

- [跟进计算](../../apps/practice/followups.py)在现有 `GET /api/v1/workbench/` 增加 `followups`。其中 `items` 仅含本案编号、是否本人承办及固定原因码。普通用户的 `risks` 为 `null`，管理员只得到四个区间值。案情明细沿用原工作台权限，禁止缓存响应。接口返回前重查可见范围、角色、风险状态、会话和设备。恢复待复核时工作台返回 503，实时连接在检查时关闭。
- [实时检查](../../apps/realtime/desk.py)复用原有提交后信号和在线心跳。状态变化只发送通用消息。重复检查同一状态不重复触发。桌面原生通知不传业务内容，当前登录会话在后台最多每 30 秒提醒一次。断线和状态变化时清除本栏，重连后重读。失去案件权限时现有连接要求重新登录。
- [工作台](../../desktop/src/App.tsx)和[跟进界面](../../desktop/src/Followups.tsx)从当前记录重新生成候选待办。没有第二份持久化任务、后台定时发送、模型调用或外部消息。客户端不在线时由人继续履行原来的期限核查和移交职责。
- 沿用 `practice.0025_ai11_draft_review`。无新增迁移、包或服务。出现异常按[运维说明](../../deploy/README.md)配套回退服务及桌面。回退后按原四栏逐案复查，保留已有业务记录，恢复环境仍要隔离。

## 本机验证

基于 main 的 b1dc94e 和此前未提交的改动。使用测试库、合成案卷和临时 WebView2 配置。运行日志在 `logs/ai/ai-13/`，校验副本在 `reports/2026-12-23-b1dc94e/ai-13/`。各轮有重叠，不累计计数。

| 检查 | 覆盖内容与记录 |
| --- | --- |
| [专项](../../tests/integration/test_ai13_followups.py)、[跨团队撤卡](../../tests/integration/test_m6_cards.py)、[实时隔离](../../tests/integration/test_m7_desk.py) | 两轮各 9 项通过，含本阶段 7 项。复测同案多期限、重复事件、移交、离所、变更负责人、角色与授权变化、同名未授权案件、汇总中途停用设备及恢复标记。见 `focus.log`、`focus-final.log` |
| 后端回归与[分档单测](../../tests/unit/test_ai13_bands.py) | 回归 339 项通过，包含上述 9 项。随后新增的 2 项单测独立通过，覆盖 0、1、2、3、9、10 件的分界、不同风险交叠和优先级。当前源码全量命令包含两项新测试。见 `regression.log` 和 `bands.log` |
| 配置和构建 | Django 检查通过，无迁移差异。前端 33 项及 TypeScript、Vite 构建通过。见 `checks.log`、`web-final-tests.log` 和 `web-final-build.log` |
| [真实桌面](../../tests/e2e/ai13_desktop.py) | 首轮 3 项通过。验证助理会话登记移交、律师端无须手动刷新、跳转原卷、签收消退及双角色撤权。另复验 [M7 对照窗口](../../tests/e2e/m7_desktop.py)和 [AI-11 迟到审批](../../tests/e2e/ai11_desktop.py)。最终轮增加关闭实际工作台连接、清除提醒及重连后只显示一条，3 项再次通过。见 `desktop.log` 和 `desktop-final.log` |

本机验证覆盖同一台机器上的不同会话。负责人变更、离所和部分权限变化由测试夹具设置，未实现自动转派。没有测量两台独立设备、弱网下的撤权时延、全所并发负载或离线提醒送达。恢复标记专项仅覆盖工作台。其他业务入口、已打开页面、代理和终端残留须单独核查。

## 复验命令

在项目根目录依次运行。同一时间只运行一组使用该测试库的 Django 测试。真实窗口需要现有桌面调试程序和可用的 1420 端口。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit.test_ai13_bands --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai13_followups tests.integration.test_m6_cards.M6CardTests.test_withdraw_and_old_case_change_stop_reuse_without_leaking tests.integration.test_m7_desk.DeskTests.test_invalidation_is_generic_and_only_for_current_readers --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI13_LIVE='1'
$env:LAW_M7_LIVE='1'
$env:LAW_AI11_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai13_desktop tests.e2e.m7_desktop tests.e2e.ai11_desktop --settings=config.settings_test
```
