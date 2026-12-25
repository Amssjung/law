# R13 并发写入、断连与重启复验

提交后没有收到回执时，先刷新核对案件、版本和审核记录。材料可按原请求号和原文件重试。分析启动沿用原请求号，人工核对沿用原轮次、修订号及意见。遇到冲突先核对已保存的结果，其他写请求不自动重发。

## 写入规则

- 同所材料导入在案件锁内按固定顺序取得请求号、原件摘要对应的 PostgreSQL 事务锁。等待结束后复查案件成员、账号和设备会话，再判断版本与重复提交。锁仅用于排序，业务比较使用完整字段。
- 普通材料首次创建返回 201。重发相同请求返回 200，复用原记录、解析任务与审计。同案同类型同内容的普通新材料也可返回已有回执，回执带首次入库的请求号。不同案件各有独立记录和任务，同所可共用原件。显式修订须指定有效旧版。
- 已入库的请求号不能改用其他案件、内容、文件类型或修订目标。冲突返回 409，修订编号格式错误返回 400。撤权后不能用旧请求取回执。正式笔录只首次登记待审核事项并记审计，重投不会提前进入解析。
- 桌面核对材料编号、版本、请求号和本地文件 SHA-256。笔录单独核对入卷记录、材料编号和状态。无法确认时保留待核提示，切换案件后忽略旧请求的迟到回执。

## 如何判断断连

| 试验 | 通过条件 |
| --- | --- |
| [并发请求和回滚](../../tests/integration/test_r13_reliability.py) | 独立数据库连接同时提交。同一份材料只创建一次，冲突意见只采纳一份，失败事务不留业务记录和成功审计 |
| [受控断连](./disconnect.py) | 在收到完整 201 后、或服务端写回执时关闭测试连接。两种情况都核对数据库、重试结果和审计 |
| [进程重启](./restart.py) | [临时服务](./loopback.py)在分析启动或人工核对提交后、发出响应前退出。新进程找回同一轮次，后台等待人工意见，汇总后拒绝改写 |
| [桌面窗口](../../tests/e2e/desk_server.py) | 通过项目 ASGI 路由核对工作台就绪帧和关闭。M3 另测发送前中断与入库后丢失回执，M4 独立验证庭审实时连接 |
| [WSGI 对照](../ai14/trace_disconnects.py) | 单独运行 `--review`，给分析和个人复验写响应附加临时编号，核对 14 个客户端回执的顺序、状态和关键审计。生产接口不加此头 |

仅凭 `Broken pipe` 不能判定写入失败或成功。需结合异常所处阶段、客户端是否收到回执、持久化状态和审计。受控断连只关闭本测试创建的回环连接，进程退出只发生在专用子进程。重启和断连试验用模拟模型，不涉及真实案卷。

## 本地复跑

按[首页](../../README.md)准备专用 PostgreSQL 测试库与依赖。保留所选测试端口，在项目根目录串行执行。子进程专项仅使用测试运行器创建的 `test_law_eval`。

```powershell
$env:PYTHONUTF8='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_r13_reliability scripts.r13.restart scripts.r13.disconnect --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
```

窗口专项另需 Windows、Tauri 调试程序、WebView2、Playwright 和本机 Ollama 测试模型。M3 会操作测试窗口的文件选择器。WSGI 对照中的实时连接握手可能返回 404，功能验收使用 ASGI。

```powershell
uv run --offline --no-sync --env-file .env.test python -B scripts/ai14/trace_disconnects.py --review
$parts = 'm3','m4','ai4','ai5','ai6','ai7','ai8','ai9','ai10'
foreach ($part in $parts) { Set-Item -Path "Env:LAW_$($part.ToUpperInvariant())_LIVE" -Value '1' }
$env:LAW_M3_PICKER='1'
$labels = $parts | ForEach-Object { "tests.e2e.$($_)_desktop" }
uv run --offline --no-sync --env-file .env.test python -B manage.py test @labels --settings=config.settings_test -v 2
```

[评测结果](../../law-firm-agent-ai-evaluation.md)和[未关闭事项](../../law-firm-agent-open-items.md)分别记录复验范围、现场网络和文件恢复的限制。
