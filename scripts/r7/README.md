# R7 可靠性与交付演练

2026-12-24 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [遗留清单](../../law-firm-agent-open-items.md) · [接管手册](../ai14/handover.md)

测试限本机隔离数据库、虚构案件和本机模型。禁用真实法庭输入、真实案卷、在线模型和外部业务系统。独立接收人、现场机器、专业盲测和签字验收单列。

## 升级和恢复

- 庭审发言和手记必须携带最近一次读取的 `record_version` 和 `epoch`。桌面端已发送两项。旧客户端收到 409 后须重新打开并人工核对，禁止补填版本自动重试。材料包发生变化时，下一次检查撤下上一轮提示和队列。已依法留存的历史记录另按原权限管理。
- 文书核对比较显式金额、币种及出现次数，识别中英文前后缀和万、亿。金额拆分、额外金额、单位矛盾或币种未明须人工核对。分期数识别常见两位中文数字，不把“第十二期”当作分期总数。规则不能确认签约权。
- R8 解析版本为 `ai3-page-3`，仅新解析和主动重试生效。旧卷须在授权后另行重核。OCR 单页最多 5 万字符，独立助手每批最多返回 200 万字符。非法响应或超限页保持待核。主进程的 1200 万字节校验在接收后执行，仍需部署侧限制进程资源。
- 灾备仅对已核验的暂存库执行登录失效，原库和备份保持原样。恢复前停服务、工作进程并隔离网络，按[部署说明](../../deploy/README.md)重放备份后的账号、设备、授权、密码、撤回和删除变化。核对前勿向终端开放。恢复后管理端和桌面端均须重新登录，绑定旧登录的分析重新发起。未结束庭次重新核对许可，原在庭状态恢复为休庭。重新确认检索权限不恢复旧凭据。

## 连接异常对照

- Django 的 WSGI 测试服务不能处理这个实时路由。OCR 和文书窗口现默认使用与庭审相同的项目 ASGI 应用，并断言收到工作台 `ready` 帧。本机复验时两窗均完成握手，没有记录 `Broken pipe`。对照脚本保留 WSGI 路径和原异常处理。未修改生产端日志级别或异常处理。其他仍使用 WSGI 的窗口、反向代理和外部终端需另验。

- R8 复测还观察到 Windows `WinError 10054`。两次重置都紧随测试桌面进程强制退出，协议为工作台 WebSocket。调整[桌面测试服务](../../tests/e2e/desk_server.py)的退出顺序，先停止 ASGI、确认连接关闭，再结束桌面进程。三轮各两个窗口均按序关闭，未再观察到重置。文书写入回执保持 200、200、409，复核与审计逐项一致。生产端连接管理未改动。

## 复跑

按[接管手册](../ai14/handover.md)先核对包外清单摘要，使用空白副本、离线锁定依赖、专用测试配置和临时 PostgreSQL。以下命令复用手册中的函数和变量。真实窗口另需已构建的 Tauri 程序、WebView2、Playwright、本机独立 OCR 解释器和已缓存的本机模型。数据库套件逐组串行执行。

```powershell
Invoke-LawRehearsal test tests.integration.test_r7_reliability tests.integration.test_m7_ops -v 2
$env:LAW_OCR_PYTHON = (Resolve-Path -LiteralPath (Read-Host '独立 OCR Python 路径')).Path
$env:LAW_TEST_FONT = 'C:\Windows\Fonts\msyh.ttc'
uv run --offline --no-sync --env-file $cfg python -B -m scripts.r7.ocr_probe
$env:LAW_AI3_LIVE='1'
$env:LAW_AI11_LIVE='1'
$env:LAW_AI12_LIVE='1'
$env:LAW_AI14_LOAD='1'
Invoke-LawRehearsal test tests.e2e.ai3_desktop tests.e2e.ai11_desktop tests.e2e.ai12_desktop tests.e2e.ai14_load -v 2
```

文书连接诊断在上述窗口退出后单独运行。使用 `uv run --offline --no-sync --env-file $cfg python -B scripts/ai14/trace_disconnects.py --document`。复现连续窗口对照时改用 `--ocr-document` 并配置 OCR 环境。只在隔离测试服务器给文书写回执附加临时编号，记录状态和异常阶段，客户端核对回执顺序并独立核对复核记录和审计。生产响应不附加此头。

完整套件按手册在新终端运行，避免继承专项变量。仅停止自己启动的测试服务，保留卷。
