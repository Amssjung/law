# AI-14 独立复建与接管演练

[评测结论](./README.md) · [41 项复盘](./review.md) · [运维手册](../../deploy/README.md) · [现场清单](../../deploy/acceptance-checklist.md) · [验收口径](../../law-firm-agent-ai-evaluation.md)

## 1. 先核对边界

本轮只制作本地源码候选包。在测试副本演练，禁用外部连接。交接范围不含生产数据库、私有材料、旧账号、密钥、模型权重、运行缓存、第三方安装介质、正式签名或云训练权限。正式交付须单独核对授权、来源、分发条件和安装介质。不能用旧 M7-C 镜像标签推定已包含本轮代码。

维护方先核对基础提交和文件差异，再核对源码包。由打包方在获准的 Git 工作区检查待纳入文件，执行 `python -B scripts/ai14/snapshot.py handoff1`。目录必须全新，脚本按项目范围复制源码和未提交开发文件，不能替代发包前人工审查。输出在 `logs/ai/ai-14/handoff1/`。将 `source.json` 的 SHA-256 经独立可信渠道提供接收方。摘要校验不能认证发布者身份。

接收方先用可信的 Get-FileHash 对照清单，再对照清单中的 archive 值检查压缩包。核对后解压到同目录的空白 src 子目录，构建前从该目录运行以下命令。不得将包内附带的摘要本身作为信任依据。正式发布应另行验证签名。

```powershell
$expected = Read-Host '输入经独立渠道核对的清单 SHA-256'
python -B scripts/ai14/verify_source.py .. --sha256 $expected
if ($LASTEXITCODE) { throw '源码校验失败' }
```

## 2. Windows 开发副本复建

参考 [版本清单](../../deploy/compatibility.md) 和 [Python 依赖](../../pyproject.toml)。本机已有 Python 3.13.18、uv 0.13.16、Node 26.13.1、Rust、MSVC、Docker、WebView2 和离线依赖缓存。以下命令在副本根目录执行。缺缓存时先记录缺件，通过获准渠道准备依赖，不能用自动升级绕过锁。测试配置另行生成，按 [.env.test.example](../../.env.test.example) 配置新的隔离凭据，不能借用开发库。此处按项目测试环境使用本机回环、55433 端口和 law_eval。

```powershell
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:LAW_TEST_ENV_FILE = (Resolve-Path -LiteralPath (Read-Host '包外测试配置路径')).Path.Replace('\','/')
$cfg = $env:LAW_TEST_ENV_FILE
uv sync --locked --offline --link-mode copy
if ($LASTEXITCODE) { throw 'Python 依赖不全' }
npm.cmd --prefix desktop ci --offline --no-audit --no-fund
if ($LASTEXITCODE) { throw '桌面依赖不全' }
npm.cmd --prefix desktop test
if ($LASTEXITCODE) { throw '桌面单测失败' }
npm.cmd --prefix desktop run build
if ($LASTEXITCODE) { throw '桌面构建失败' }
Push-Location desktop
try {
  foreach ($action in @('test','build')) {
    cargo $action --offline --locked --jobs 4 --manifest-path src-tauri/Cargo.toml
    if ($LASTEXITCODE) { throw "Rust $action 失败" }
  }
} finally { Pop-Location }
docker compose --env-file $cfg -f compose.test.yaml -p law-test up -d --wait --pull never db
if ($LASTEXITCODE) { throw '隔离 PostgreSQL 未就绪' }
function Invoke-LawRehearsal {
  uv run --offline --no-sync --env-file $cfg python -B manage.py @args --settings=config.settings_test
  if ($LASTEXITCODE) { throw '保留当前失败项，核对后重跑' }
}
Invoke-LawRehearsal check
Invoke-LawRehearsal makemigrations --check --dry-run
Invoke-LawRehearsal test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab scripts.ai14.test_score scripts.ai14.test_source scripts.ai14.test_reliability scripts.r1.test_benchmark -v 2
```

同一测试库一次只跑一组。测试会建立临时库并应用迁移，在隔离副本验证备份、恢复和回退。不要手改数据推进验收。若从仓库根目录使用常规 [verify.ps1](../verify.ps1)，其默认流程还会同步依赖、执行 npm ci 和迁移测试库，须核对同目录 .env.test。包外测试配置只影响测试模式中的备份和恢复工具，未设置时使用原来的 .env.test。回退时解除环境变量并恢复原版本配置。

恢复演练按 [R7](../r7/README.md) 核对。恢复前停止副本服务和工作进程，隔离网络。暂存库验证通过后撤销备份中的设备登录、清除管理端会话，未闭庭的许可须重核。先重放备份后的撤权、停用、删除、密码变更与版本变更，再按部署手册确认检索权限。重新登录后重新发起绑定旧登录的分析，禁止直接续批原候选。运行中的庭次恢复为休庭，核对版本并重新确认许可后方可复庭。

## 3. 复测真实模型、桌面及争用

需先准备已有的本地模型、[独立 OCR 环境](../ai3/README.md)、中文字体、WebView2 及空闲 1420 端口。Ollama 限本机 127.0.0.1:11434。运行前核对模型摘要和运行参数，记录在载状态。仅使用项目合成样本。模型不可达、没有 GPU 采样工具或无法启动桌面时分别标记未验证。

```powershell
Invoke-LawRehearsal evaluate_agent --backend ollama --suite synthetic_v2 --repeat 3 --strict
$env:LAW_OCR_PYTHON = (Resolve-Path -LiteralPath (Read-Host '独立 OCR Python 路径')).Path
$env:LAW_TEST_FONT = 'C:\Windows\Fonts\msyh.ttc'
$dir = New-Item -ItemType Directory -Path logs/ai/ai-14 -Force
foreach ($module in @('ai0.model','ai0.retrieval','ai0.longrun','ai3.check_ocr','ai5.evaluate','ai6.evaluate','ai8.probe')) {
  $stem = $module.Replace('ai0.','')
  uv run --offline --no-sync --env-file $cfg python -B -m "scripts.$module" 2>&1 | Tee-Object "$dir/$stem.log"
  if ($LASTEXITCODE) { throw $module }
}
.venv/Scripts/python.exe -B -m scripts.ai14.score
if ($LASTEXITCODE) { throw '评分分母或来源不符' }
$parts = @(3..7 | ForEach-Object { "m$_" }) + @(2..14 | ForEach-Object { "ai$_" })
$labels = foreach ($part in $parts) {
  Set-Item -Path "Env:LAW_$($part.ToUpperInvariant())_LIVE" -Value '1'
  "tests.e2e.${part}_desktop"
}
Invoke-LawRehearsal test @labels -v 2
$env:LAW_AI14_LOAD='1'
Invoke-LawRehearsal test tests.e2e.ai14_load -v 2
```

为避免覆盖历史证据，请在新的副本中复跑。评测目录按轮次独立保留，先检查日志中是否有敏感标记、认证信息或失败时的界面快照。禁止对真实案卷运行本演练。模拟评分和真实生成分开，应用门禁拒绝与模型本身的判断错误分开。

## 4. 交接方独立完成的操作

| 工作 | 核查和回退 |
| --- | --- |
| 初始化及升级 | 在新隔离环境按[部署步骤](../../deploy/README.md)建立空库、空材料卷和新管理员。核对数据库版本、迁移至 0028、[用途模型与手动恢复](../r3/README.md)、服务与桌面兼容、凭据分离。演练备份切换失败后原服务仍可用 |
| 更换模型、提示词或技能 | 从 [网关](../../apps/practice/model_gateway.py)、[提示词](../../apps/practice/skills.py)、[输出检查](../../apps/practice/model_output.py)逐项追溯。只改变一个变量，冻结版本和用途，执行固定、长卷及拒绝用例。保留原权重摘要和配置，失败时停用该用途并恢复已核准版本 |
| 法源和团队经验 | 用[虚构样例](../ai7/sample.json)演练替换、撤回和失效。按 [R6](../r6/README.md) 核查批次差异、风险确认、错误引文拦截和旧目录停用。参照[记忆审核](../ai9/README.md)核对独立审批、撤销及恢复后停用。按 [R5](../r5/README.md) 抽查旧清单失效、反方原句、异议保留、本人复验和删除。禁止把样例当作正式法源，新增模板需审核及反例验证 |
| 案内关系 | 按 [R9](../r9/README.md) 用同一对当事人的两案核对相反收付角色。更换材料、撤回勾选和停用权限后，核查旧线索与汇总不可继续使用 |
| 文书与付款 | 用 [R8 虚构交易](../r8/README.md)核对付款方向、同额多笔、条件和签约凭证。分别测试等值改写、方向颠倒和超限。旧表格须重新核对单位，阻断后确认没有生成可发送的文书 |
| 恢复与回退 | 按运维手册停写、校验、恢复到空库和空卷。比对原件、人员、设备、审计、撤回卡、核销和队列。从独立变更记录重放备份后的撤权和删除。复核签字前持续隔离，禁止直接改标记或跳过人工确认 |
| 监控与处置 | 检查健康状态、工作进程、队列超时、会话撤销、日志与备份状态。出现越权、禁留落盘、虚构依据或错误核销时立即暂停相关能力，保留脱敏证据，定位受影响版本并重验两案 |
| 权限与许可 | 技术维护、业务阅卷、数据交付、模型分发与训练分别授权。禁止交接开发者账号、已有真实案卷或密钥。登记依赖、模型、运行时和法源各自的许可、责任人和更新渠道 |

## 5. 现场记录

以下留给实际验收者。每项登记版本、机器、参与人、开始结束时间、失败步骤、复跑证据、残余风险与处置决定。未执行栏留空，不能视作默认同意。

| 独立结论 | 责任方 | 结论、证据编号、签字及日期 |
| --- | --- | --- |
| 两案业务流程与权限边界 | 未参与开发的承办律师、助理及审核人 | |
| 全新环境部署、维护与回退 | 接收方技术团队 | |
| 法源与真实模型专业盲评 | 专业审核人 | |
| 受控试点范围 | 律所负责人及权限审核人 | |
| 外部接收方、用途、留存和回退 | 单独授权的项目负责人 | |
| 正式移交 | 交付与接收双方 | |
