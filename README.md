# 律所办案 Agent

面向律所内部的案件协作系统。工作人员在 Windows 桌面端整理材料、查看原页、核对事实和准备文书，管理员在所内服务上维护账号、权限和资料版本。模型生成的分析、反方意见和草稿供人审核，系统不会代替律师确认事实、批准签约或对外发送。

**当前阶段为开发验证。** 现有结果来自虚构案件、工程题和公开资料。专业盲评、现场验收及外部系统联调仍待完成。请使用独立测试库和虚构材料体验。

## 一笔付款怎样得到核对

客户指示“甲方向乙方支付本金壹万元整”。草稿改写为“甲方向乙方支付本金 10,000 元”时，金额可以对应。若改为“乙方向甲方支付本金 10,000 元”，即使总额相同，文书复核也会指出付款方向不一致。

1. [材料解析](./apps/practice/parse.py)保留页序，[覆盖检查](./apps/practice/coverage.py)标出缺页、扫描候选和单位不明的表格。
2. [检索与分批阅卷](./scripts/r4/README.md)在当前案件内保留来源和进度。[证据核验](./apps/practice/evidence_review.py)回查候选引用的原句。
3. [本案关系](./scripts/r9/README.md)单独保存本案的核对目标和律师勾选的付款线索。同一企业在另一案件中的角色不会自动沿用。
4. [协同分析](./scripts/r5/README.md)核对上游版本和人工意见。[异议汇总与个人复验](./scripts/r12/README.md)可跳回原句，并按本人明确评价追踪问题是否再次出现。[付款核对](./scripts/r8/README.md)逐笔比较指示与草稿，签约用途还要单独检查授权凭证。

这些规则只识别部分明确表达。材料有歧义或关系复杂时，审核人须回到原件核实。

## 在 Windows 上运行回归

后端使用 Python、Django 和 PostgreSQL，桌面端使用 React、TypeScript 和 Tauri。准备 Python 3.13.18、uv、Node.js 和 npm、Rust MSVC、C++ 构建工具、Windows SDK、WebView2 以及支持 Linux 容器的 Docker Compose。版本与依赖见[兼容性说明](./deploy/compatibility.md)和[离线复建手册](./scripts/ai14/handover.md)。

在项目根目录打开 PowerShell。首次运行先准备[测试配置](./.env.test.example)。

```powershell
if (-not (Test-Path -LiteralPath .env.test)) {
    Copy-Item -LiteralPath .env.test.example -Destination .env.test
}
```

在本地填写空白密钥及测试密码。`POSTGRES_PASSWORD` 和 `LAW_TEST_POSTGRES_PASSWORD` 须相同。保留 `APP_ENV=test`、`MODEL_BACKEND=fixture` 和回环地址，确认端口 55433 可用。首次需要拉取镜像并安装锁定依赖。

若 Windows 保留了 55433，可在运行下列命令前设置 `$env:LAW_TEST_PORT='45433'`，确保该端口空闲。在同一终端完成测试，保留 `.env.test` 中的 `DB_PORT=55433`。备用端口仅用于测试服务和测试设置。

```powershell
docker compose --env-file .env.test -f compose.test.yaml -p law-test pull db
if ($LASTEXITCODE) { throw '测试镜像未就绪' }
.\scripts\verify.ps1
```

[验证脚本](./scripts/verify.ps1)安装依赖、测试并构建桌面前端、运行 Rust 测试、启动专用数据库、检查迁移和运行后端套件。使用真实窗口、OCR 和本地模型的专项另按[复验说明](./scripts/r7/README.md)执行。若测试库由本次启动，结束后可用 `docker compose --env-file .env.test -f compose.test.yaml -p law-test stop db` 停止并保留数据卷。

## 按任务查阅

| 任务 | 入口 |
| --- | --- |
| 了解功能和开发环境 | [实施计划与启动步骤](./law-firm-agent-implementation-plan.md) · [AI 实施计划](./law-firm-agent-ai-implementation-plan.md) |
| 修改服务或桌面端 | [业务模块](./apps/practice/) · [接口契约](./contracts/api-v1.json) · [桌面源码](./desktop/src/) |
| 评估模型及资料 | [工程题与证据核验](./scripts/r1/README.md) · [模型对照与配置](./scripts/r3/README.md) · [结构化证据评测](./scripts/r10/README.md) · [双模型配对复验](./scripts/r14/README.md) · [并列事实核对](./scripts/r14a/README.md) · [动作与对象核验](./scripts/r14b/README.md) · [分级核验](./scripts/r14c/README.md) · [三角色对照](./scripts/r14d/README.md) · [单次与按需复核](./scripts/r14e/README.md) · [独立核对与修正](./scripts/r14f/README.md) · [分项与跨段关联](./scripts/r14g/README.md) · [按需核验](./scripts/r14h/README.md) · [主体归属与复核策略](./scripts/r14i/README.md) · [证据适用性](./scripts/r14j/README.md) · [逐项出处](./scripts/r14k/README.md) · [局部事实与更正](./scripts/r14l/README.md) · [跨段更正与案内身份](./scripts/r14m/README.md) · [身份补问与局部复核](./scripts/r14n/README.md) · [连续更正与版本追溯](./scripts/r14o/README.md) · [复杂材料复验](./scripts/r14p/README.md) · [法源复核](./scripts/r6/README.md) · [法源版本对照](./scripts/r11/README.md) |
| 判断能否交付 | [评测结果](./law-firm-agent-ai-evaluation.md) · [未关闭事项](./law-firm-agent-open-items.md) · [验收清单](./deploy/acceptance-checklist.md) |
| 部署及接管 | [安装、升级和恢复](./deploy/README.md) · [独立复建](./scripts/ai14/handover.md) · [并发与断连复验](./scripts/r13/README.md) |

本地配置、账号凭据、原始案卷、模型权重、运行日志和备份请留在受控环境。
