# R5 协同、反方复核与受控学习

2026-12-24 · [实施计划](../../law-firm-agent-ai-implementation-plan.md) · [评测矩阵](../../law-firm-agent-ai-evaluation.md) · [遗留清单](../../law-firm-agent-open-items.md)

## 在桌面端核对

1. 选择已获授权的案件、材料和页码，发起多角色分析。在独立任务交齐前只能看进度。对照完成后，先核对原始引文和各批覆盖范围，再查看第三层的异议和反方问题。
2. 每条可选择“待核”“保留分歧”或“建议补证”。选择随“已核对候选和异议，请汇总”一并提交。未选默认待核。提交前的选择只在当前窗口暂存。汇总后仍能看到原文、异议、假设和每项选择。建议补证不会直接生成对外请求或更改案件事实。
3. 在“本案记忆与纠错”中选择本轮要追踪的问题和有效期。后续同案新一轮分析中，如果服务在人工核对前已返回同版提示，汇总后可在原记录选择“问题仍出现”“问题未再出现”“有帮助”“本轮不适用”，也可清除评价。只统计人工明确选择。服务有展示记录不能证明人已阅读。
4. 可查看本人用过的版本与轮次。停用或撤回后再次读取即停止应用。删除私人记录会同时删除其展示关联和复验。清除单次评价保留展示关联和版本。其他设备已打开的画面仍需刷新。旧备份与恢复后的撤销核对另行处理。
5. “阅读偏好与共享清单”展示预置核对项的场景、反例和例外。团队及全所发布须由另一位有资格的人员审核。个人复验不会自动转为共享清单、法律依据、技能或训练样本。

## 如何保证交接

[工作队列](../../apps/practice/analysis.py)允许互不依赖的角色并行阅读同一版输入。已提交结果才进入交接摘要。领取、取输入、交卷、人工核对和重读时，在案件及轮次锁下核对来源、配置和授权，并校验请求号、轮次、发起人、会话、修订号、状态、完整快照及各已完成角色的名称、尝试号及结果。快照包含焦点页、所有原页摘要、争点上下文和反方规则版本。人工选择和核对时间也参与后续校验。校验用于发现版本或内容不一致，不能防御有权同时改写数据与校验值的数据库管理员。

多角色对照须收齐所选页事实、全部时间线批次、原文复核以及存在争点时的证据复核。基础两路同样核验交接。人工通过前不能领取汇总。正在运行时发现已交结果缺失会失败，内容、来源或版本不一致会失效。两者都清除候选。汇总完成后重读仍校验最终结果。发生变化时整轮重开，不跨轮拼接。

[原文复核](../../apps/practice/team_analysis.py)独立读取原页，不依赖主分析答复。[四张预设核对卡](../../apps/practice/review_cards.py)分别针对收货和质量验收、支付和结算归属、同批次动作日期差异、谈判和签约权限。原文异议和反方问题分列，均保留材料编号、版本、页码、字符位置和原句。假设仅供人考虑。每类列表各限 128 条，超限停止，不截断后宣称完成。词句规则不能穷尽专业反证。

[接口](../../contracts/api-v1.json)中，分析的 `review` 可提交 `positions`，顺序为 `report.objections` 后接 `report.counterpoints`，每项只能是 `pending`、`retain`、`supplement`。显式提交需逐项对应，旧客户端省略时全部待核。重发同一版本不能改写意见。汇总以 `summary.positions` 回显。

## 怎样约束经验

[受控记忆](../../apps/practice/review_memory.py)仅影响展示。来源轮次即使从未再次打开，应用提示前仍要只读核对原轮次、授权和原页。共享清单复验提交人与独立审核人的当前资格。核对项绑定包含场景、问题、例外和核查步骤的模板摘要。无摘要或模板不符即停止使用。个人阅读顺序不涉及核对模板。

案内记忆的 `assess` 仅接收本人反馈的 `id`、`revision`、后续轮次 `run`、`run_revision`、`outcome_revision` 和 `outcome`。评价可选 `helped`、`repeated`、`not_repeated`、`irrelevant` 或空串。服务检查真实展示关联、时间顺序、两轮有效性和版本。结果只保存在本人该次展示关联中，过期版本拒绝。复验不接收自由文本。撤回不清除备份。[R12](../r12/README.md) 增加历史轮次改评和清除、异议编号跳转与自报复发率。

## 升级与复跑

[迁移 0027](../../apps/practice/migrations/0027_r5_review.py)增加交接摘要、模板摘要和复验字段。升级前排空在途任务并备份。旧版已完成报告按旧规则重验，不追补历史摘要。旧版未封存的在途分析须重开。旧的非偏好核对记录需撤回并重提，恢复、升级与回退操作见[部署说明](../../deploy/README.md)。

使用已有项目虚拟环境、专用测试库及虚构材料。各 Django 套件串行执行。真实窗口需要本机调试程序、已安装依赖、Ollama 及测试权重。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_r5_review tests.integration.test_ai8_team tests.integration.test_ai9_memory --settings=config.settings_test
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
$env:LAW_R4_LIVE='1'
$env:LAW_AI8_LIVE='1'
$env:LAW_AI9_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.r4_local tests.e2e.ai8_desktop tests.e2e.ai9_desktop --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B scripts/ai14/trace_disconnects.py --review
```

全量回归用[项目验证脚本](../verify.ps1)末尾的测试清单，在独立终端执行。若测试数据库原先未运行，验证后仅停止该服务，保留卷。
