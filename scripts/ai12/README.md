# AI-12 庭审检索、实时提示和许可隔离

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V13 评测](../../law-firm-agent-ai-evaluation.md) · [庭审许可](../../law-firm-agent-ai-governance.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 怎样使用

1. 在已立案案件打开“庭审回放”，建立庭次，逐项确认设备、输入、分析、临时处理、留存、入卷、回传及其依据。仅用合成文字演练。音频入口关闭，没有接入真实法庭、麦克风或自动转写。
2. 选择材料和实际页码，加入本庭材料包。开始回放后，律师可独立检索原文，也可从已获准发言得到一条核对提示。第一条原文直接显示。展开依据可查看其余候选、版本、页码及核对方向。助理可接收核对队列，不能调用律师检索。命中只表示文字相关，不能据此认定自认、授权或履行。
3. 禁回传时没有发言连接、发言提交、当庭检索或笔录上传。获准手记只在本窗口本庭次暂存。仍有正常工作台连接和庭次权限检查。禁分析时不运行检索或自动提示。正式笔录须另行上传、审核后才入卷。
4. 核对结束及时清空检索、休庭或闭庭。切庭、应用锁屏、连接中断、撤权或重新登录后重新核对状态。休庭会清理当庭内容，复庭前须重新确认。其他获准连接仍在时，一人正常离开不会结束共同庭次，最后一条连接关闭后丢弃共享临时内容。授权留存的工作记录遵照原有规则单独保存。

## 服务边界

- [庭审服务](../../apps/practice/hearing.py)和[桌面](../../desktop/src/hearing.tsx)使用[接口契约](../../contracts/api-v1.json)。独立检索只接受 POST，带当前庭次版本、临时会话标识和问题。问题不写发言、工作记录、业务审计、向量库或任务。发言和手记提交前桌面重新读取许可，服务端核对设备、案内权限和庭次，交付前再次检查。[R7](../r7/README.md) 起，发言和手记也必须携带 `record_version` 和 `epoch`，缺失或过期时拒绝写入，旧端须同步升级。
- [检索](../../apps/practice/hearing_search.py)复用本地关键词排序，限定本庭、同案、已准入、当前版本、提取成功的页。明确编号、批次和数字须匹配，区分含否定字样的候选。每次最多展示 4 条原文。超过 200 页或 50 万字时提示缩小范围，缺依据时转人工。本轮未调用生成或嵌入模型。
- [临时状态](../../apps/practice/hearing_live.py)在单 ASGI 进程内，发言、手记和队列分别保留最近 100 条。未建立连接的 HTTP 临时会话从首条写入起 60 秒清理。桌面独立检索结果 30 秒后清空。连接每 5 秒复核，通知不带正文。新旧会话、同时提交及断线期间的迟到结果须按当前状态处理。升级与回退见[部署手册](../../deploy/README.md)。

## V13 本机数据

基于 main 的 b1dc94e 和既有工作区修改。Windows、i5-14600KF、32 GiB、RTX 5060 Ti，Python 3.13.18、Node.js 26.13.1。使用本机回环 ASGI、独立 PostgreSQL 测试库、Tauri WebView2 调试窗口。单窗口单路串行，无后台模型、OCR 或索引争用，没有异步任务排队和模型生成阶段。

[桌面计时](../../tests/e2e/ai12_desktop.py)使用 53 份虚构单页材料，包含交付、付款、授权、验收及发票五类句式和不同编号。预热 3 条后测 50 条。以点击提交作为文字发言结束，每条都核对实际材料号、版本、页码和整句，要求出处进入可视区域且经过两次绘制回调。按升序取第 48 个值作 P95。近似编号和无匹配另测，不占 50 条分母。

| 最终轮，毫秒 | P50 | P95 | 最大 |
| --- | ---: | ---: | ---: |
| 提交至出处可见 | 184.20 | 213.60 | 235.50 |
| 服务端首次检索及核验 | 9.27 | 10.57 | 12.60 |
| 提交至发言 POST 响应结束，含许可预查和上述检索 | 112.30 | 129.20 | 133.50 |
| 响应结束至可见，含后续重读与显示 | 74.30 | 98.60 | 109.50 |

首轮和最终轮各 50/50 有效，P95 分别为 217.90 和 213.60 毫秒，均低于 3 秒。各列分位数不可相加。单独检索、相近编号拒答、实际断开 WebSocket、重开无旧内容、锁屏及另一会话撤权均通过。最终两项桌面测试各自扫描临时配置和缓存 245、226 个文件，未检出所测标记及摘要。数据库恢复检查包含可留文字的阳性对照。

本轮只覆盖合成文字和本机工程路径，没有测量真实语音、弱网、多机并发、模型生成或专业判断准确率。已有用户配置、系统交换区、崩溃转储和外部代理不在临时目录扫描范围。未处理历史案卷或删除旧资料。

## 验收记录

| 检查 | 结果及日志 |
| --- | --- |
| [庭审及备份原路径](../../tests/integration/test_m4_hearing.py) | 31 项通过，含测试模块引入的材料用例。见 `m4.log` |
| [AI-12 专项](../../tests/integration/test_ai12_hearing.py) | 首轮 13 项通过。增加重新登录及审计期间断线后，相关复验 29 项、最终全量 332 项全部通过，均含本阶段 15 项。各组有重叠。见 `focus.log`、`focus-final.log` 和 `regression.log` |
| 配置与桌面构建 | Django 检查通过，无迁移差异。前端 33 项及 TypeScript、Vite 构建通过。见 `checks.log`、`web-final-tests.log` 和 `web-final-build.log` |
| [禁回传](../../tests/e2e/m4_desktop.py)与可见速度 | 两轮各 2 项通过。见 `desktop.log`、`desktop-final.log`、`latency.csv` 和 `latency-summary.csv`。编号 −2 到 0 为预热，1 到 50 为正式样本 |

## 复验

运行日志在 `logs/ai/ai-12/`，归档在 `reports/2026-12-23-b1dc94e/ai-12/`。按顺序运行各组 Django 测试，避免共享库名冲突。桌面实测需要项目调试版程序。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai12_hearing tests.integration.test_m4_hearing.HearingPromptTests tests.integration.test_m4_hearing.M4HearingTests tests.integration.test_m4_hearing.M4HearingSocketTests tests.integration.test_m7_ops.M7PrivacyTests tests.integration.test_m1_access.M1AccessTests.test_disabling_a_device_and_locking_end_the_session --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI12_LIVE='1'
$env:LAW_M4_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai12_desktop tests.e2e.m4_desktop --settings=config.settings_test
```
