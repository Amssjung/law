# AI-1 本地模型网关与 V03 验证

2026-12-22 · [实施计划](../../law-firm-agent-ai-implementation-plan.md) · [治理边界](../../law-firm-agent-ai-governance.md) · [部署与回退](../../deploy/README.md)

本轮覆盖事实提取、证据分析、时间线、策略复评和对外草稿。服务端把这五类业务输入统一视为受限案情。客户端、材料内容和模型输出都不能指定转发地址、提高权限或批准正式操作。对外草稿只能在系统内交人审核，不会发送给任何外部对象。

## 验收结果

**V03 在本机应用层通过。** 2026-12-22 以 Python 3.13.18、Django 5.2.20、隔离 PostgreSQL 测试库及本机 `qwen3:8b` 运行。桌面使用既有 M7-C 工作区的调试程序。未连接线上模型或真实案件。

| 核验项 | 实际结果 | 日志 |
| --- | --- | --- |
| Django 回归与 AI-0 离线测试 | 183/183 通过，系统和迁移一致性检查通过 | `regression.log`、`check.log`、`migrations.log` |
| 网关和断连复验 | 13 个 AI-1 用例与 1 个断连用例通过，已包含在 183 项中 | `v03-final.log` |
| 未知目的、嵌入及重排、外网地址、云端模型名、停用、超限 | 被拒请求未创建 HTTP 连接。疑似远程别名仅探测本机元数据，未发送正文 | `v03-final.log` |
| 模型返回工具请求、材料要求上传、回环服务重定向 | 不执行工具，不跟随重定向。测试监听器只收到模型探测和本地生成 | `v03-final.log` |
| 元数据探测时停用用途、推理时停用设备或替换材料 | 分别阻止发出正文或丢弃未交付结果。旧版建议不能重新采纳 | `v03-final.log` |
| 引文正确但结论相反、将未来承诺当已履行 | 两类反例均不能采纳。人工录入路径保留 | `v03-final.log` |
| 真实模型固定题 | 5 个样本连续三轮 5/5。另一次虚构草稿返回合格结构及预期要点 | `model.log`、`draft.log` |
| Tauri 独立桌面测试 | 1/1 通过。四项技能、双来源冲突、审核、草稿隔离、断连及停用后人工录入均覆盖 | `desktop.log` |

桌面测试启动时临时服务出现一次回环连接 `Broken pipe`，未查明具体连接关闭原因。所有预期业务请求及断言完成，进程退出码 0。上述出站检查依据连接拦截断言和本机监听器记录，仅代表所测的应用路径。

日志目录为 `logs/ai/ai-1/`。归档目录为 `reports/2026-12-22-b1dc94e/ai-1/`。两处均不进入版本库。历史 `v03.log` 是扩充用例前的 11 项记录，最终以 `v03-final.log` 为准。

## 接管入口

| 入口 | 责任 |
| --- | --- |
| [网关](../../apps/practice/model_gateway.py) | 统一请求、返回状态、回环连接、模型元数据检查、请求预算和用量字段 |
| [业务授权](../../apps/practice/model_access.py) | 案件身份、设备会话、模型、用途、留存和材料版本复查 |
| [响应校验](../../apps/practice/model_output.py) | 必需字段、类型、长度、日期和金额范围。拒绝多余字段和不安全字符串 |
| [技能](../../apps/practice/skills.py) | 引文、支持关系、来源、金额与方向复核，采纳时再次校验，事实仍为待核状态 |
| [草稿](../../apps/practice/decisions.py) | 仅使用已批准正文及客户指示，重查批准状态、版本和原文，拦截已知内部意见原文 |
| [专项测试](../../tests/integration/test_ai1_gateway.py) | V03 故障模拟、回环服务器和业务回归 |
| [固定题](../../apps/practice/management/commands/evaluate_agent.py) | 仅在独立测试配置、指定评测库和显式选择真实模型时运行 |

### 请求和返回

1. 业务后端只有 `ollama` 可以处理真实推理请求。`off` 保留人工操作，`fixture` 是标记为模拟的独立路径。独立测试命令使用 `synthetic`，业务请求使用 `case`。网关拒绝未知分类、未知用途、未知留存、嵌入、重排及外部路由。
2. `ModelRequest` 固定用途、分类、留存、模型、正文和操作类型。识别到外部地址、云端名称或不合格配置时不建立连接。获取本机模型元数据时只传模型名。缺少本地权重信息、缺少生成能力或存在远程模型标记时停止，不发送正文。每次只允许一次生成，无自动切换或重试。
3. 业务层在取数前检查权限。元数据探测后、正文发出前，模型返回后以及落库或交付前重新核对。模型调用期间不持有业务写锁。材料换版时保留旧原件，排除旧版推理输入和旧建议。撤权、停用设备或版本变化时丢弃未交付结果。未实现对已发出的本地推理强制取消，跨任务失效和崩溃恢复留至 AI-2。
4. `ModelResult` 返回 `blocked`、`unavailable`、`invalid` 或 `candidate`。输入输出 token 数可能为空，本机外部费用为零。预算字段仅供内存使用。现有业务 API 保留原有状态协议，拒绝或失败时给出转人工原因。系统只解析已登记结构，不注册模型工具。不接收截断、工具请求、附带额外字段或结构错误的回答。
5. 只计数时不保存建议正文、案件、调用者、材料和页码，草稿审计也不关联人员或方案。权限中途收紧立即生效，放宽不追溯本次调用。建议留存模式可以保留引文和建议，应用不保存整份输入提示词。本机模型进程的缓存、日志和网络出口需要另作部署核验。

### 预算和已知限制

- 单次生成使用 4096 tokens 上下文，输出至多 1024 tokens。暂定整个提示词最多 2800 个 UTF-8 字节，含规则和来源标识。这是保守的输入保护，不是精确的分词计数。超限直接转人工，不裁切材料。元数据请求和生成的套接字超时分别为 2 秒和 60 秒，响应体上限 1 MiB。大卷分批及覆盖报告尚未上线。
- 引文存在无法证明结论成立。当前规则能拦截部分肯定否定冲突、计划或有条件承诺被写成已履行的情况。无法排除改写后的内部信息、复杂语义误判或遗漏。对外草稿仍须逐句审阅。AI-0 的 45/90 基准未被新的固定题复验取代。
- 网络检查以应用进程为边界。回环接口和经核准的 Docker 宿主机须受信任。部署时必须另外检查推理服务的云端配置、代理、模型供应链、出站防火墙和日志。未对宿主机全部进程抓包，也未在生产环境上线。
- 没有新增数据库迁移、第三方依赖或模型权重。保留既有 M7-C 工作区。基线提交为 `b1dc94e`，单独检出该提交不含本次改动。

## 复跑

从项目根目录执行。确认 `.env.test` 中的 `APP_ENV=test`、`POSTGRES_DB=law_eval`、`DB_HOST=127.0.0.1`、`DB_PORT=55433`。运行前确认该测试库未被另一轮测试使用。真实模型测评要求本机 Ollama 已安装 `qwen3:8b`。桌面实测还需要现有 Windows 调试程序、Vite、WebView2 和 Playwright。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai1_gateway scripts.ai0.test_offline --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py evaluate_agent --settings=config.settings_test --backend ollama --suite synthetic_v2 --repeat 3 --strict
$env:LAW_M3_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.m3_desktop.DesktopAcceptance.test_real_agent_and_review --settings=config.settings_test
```
