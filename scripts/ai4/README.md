# AI-4 来源与影响追踪

2026-12-23 · [阶段计划](../../law-firm-agent-ai-implementation-plan.md) · [V06 验收](../../law-firm-agent-ai-evaluation.md) · [遗留问题与最终复验](../../law-firm-agent-open-items.md)

## 本机验证记录

2026-12-23，以 `main` 的 `b1dc94e` 加已有工作区改动为基础。Django 检查通过，无遗漏迁移。在独立测试库 `law_eval` 应用 0021，反向仅查看计划。未变更开发库和生产库。未新增模型或依赖。

| 项目 | 实测与证据 |
| --- | --- |
| V06 | 客户称欠 80 万元，10 万元到账归属未定时拒绝抵扣。确认后核算为 70 万元，单独登记和解 60 万元，首期核销后剩余 30 万元待核。撤回归属后履行概览的核算余额为空，另外三个金额和历史决定保留。 |
| 依赖和隔离 | 两笔抵扣的输入记录分别保留，撤回一笔后仅按有效交易重算。原数字重新出现也不会激活旧方案。生成中撤回、匿名留存、非本案引用、归档后变更、重复请求及失败回滚均有反例。 |
| 后端 | 初验 10 项，追加归档和回滚后专项共 12 项，包含在 225/225 回归中，用时 409.704 秒。见 `v06.log`、`regression.log`。 |
| 前端 | 33/33 及 TypeScript、Vite 构建通过。见 `web-tests.log`、`web-build.log`。 |
| 桌面 | Tauri 临时窗口 1/1 通过（5.455 秒）。选择核算、保存、审批、生成模拟草稿、撤回归属后，窗口移除旧草稿，提示复核，禁用再次生成，履行概览同步变化。见 `desktop.log`。 |

## 如何使用

1. 在「案件材料」记录客户陈述和收入，或先采纳候选再核实。确认收入、流水身份、方向、币种和本案归属，选择对应陈述与到账记录进行核算。未确定归属时不抵扣。
2. 在「建议与决定」的「来源与影响」查看案件当事人，展开陈述、候选及争点证据。事实编号和版本对应核算输入。同一页上的两项内容没有自动证明关系。
3. 方案确实使用该核算时，在保存前选择对应的核算编号。未选择时，新方案不绑定余额。改版沿用原有依据，只有显式选择有效的新核算才能替换。引用失效后如需另立独立方案，须人工判断、另行建立及审批。
4. 收入归属存疑时选择「撤回归属，转待核」。原核算保留为历史，相关方案与可定位的草稿回执提示复核。不得继续依赖旧核算批准、授予签约权限、生成草稿或登记执行。原有授权仍可另行撤销。系统不解除合同、不改写已批准的条款，也不把原客户陈述当成重新确认的余额。
5. 其他设备有改动时先「刷新来源」并「刷新履行记录」。未关联的自由文本、匿名留存草稿及外部副本须人工核查。不得把没有回执解释为没有生成过草稿。

## 技术与数据边界

- [来源接口](../../apps/practice/provenance.py)通过设备认证的 `GET /api/v1/matters/{id}/provenance/` 查看已立案且本人获授权的案件。仅沿明确的事实、交易、候选及方案关联展示。当前主体按客户、对方和关联方原始登记展示，不跨案合并同名人。
- [核算与决策](../../apps/practice/decisions.py)保存各版核算输入，记录陈述、到账事实、流水、材料、页码和版本。创建及修订方案可传 `basis_balance_id`。跨案或非余额记录不可引用。相同金额重新核算会获得不同编号，旧方案不会自动恢复。生成草稿前和交付前均检查原依据，草稿仍只使用获准对外文字。
- [陈述历史](../../apps/practice/materials.py)保留正文和归属变更前的版本。候选采纳保存原建议编号。归属可为 `this_matter`、`unrelated` 或 `unverified`。归属、审计与重算同事务提交。重复提交相同归属不生成新核算。保留其他有效收入时，按仍有效的交易重新计算。案件已归档时禁止变更。
- [履行与归档](../../apps/practice/fulfillment.py)只读取有效核算。和解金额、分期、核销及剩余待核款另按履行记录计算。已登记决定保留审批状态，是否能继续使用由 `needs_review` 另行标识。只计数模式下不通过时间、人员或正文反推草稿目标。
- [迁移 0021](../../apps/practice/migrations/0021_ai4_provenance.py)增加版本历史和三个可空关联或快照字段。旧记录没有直接证据时不自动绑定，历史余额不能作为新方案依据。升级前停写、备份并先在独立副本演练，服务、工作进程和桌面使用配套版本。反向迁移会删除新历史及关联，回退旧服务也会失去这些检查。应停止相关操作，先在隔离环境恢复并核对变动。详见[部署手册](../../deploy/README.md)。

## 复跑

在项目根目录运行 PowerShell 7，使用项目虚拟环境及现有桌面依赖。先核对 `.env.test` 指向 `APP_ENV=test`、独立 PostgreSQL `law_eval` 与 `127.0.0.1:55433`。各组 Django 测试串行。桌面专项还需现有 Tauri 调试程序、WebView2 和 Playwright。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0021 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai4_provenance --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_AI4_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai4_desktop --settings=config.settings_test
```

[业务专项](../../tests/integration/test_ai4_provenance.py)和[真实桌面窗口测试](../../tests/e2e/ai4_desktop.py)使用虚构材料和模拟模型。日志在 `logs/ai/ai-4/`，本机归档在 `reports/2026-12-23-b1dc94e/ai-4/`。当前阶段不评价专业法律准确率。
