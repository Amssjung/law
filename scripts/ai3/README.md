# AI-3 材料覆盖检查与 V05 复跑

2026-12-23 · [实施顺序](../../law-firm-agent-ai-implementation-plan.md) · [验收矩阵](../../law-firm-agent-ai-evaluation.md) · [部署手册](../../deploy/README.md)

## 本机实测

在 `main` 的 `b1dc94e` 和原有本地改动上使用虚构材料。Django 检查通过，无遗漏迁移。仅对独立测试库 `law_eval` 应用 0020，反向迁移仅检查计划。后端 213/213 通过（388.042 秒），其中 V05 专项 11/11。前端 33 项通过，TypeScript 和 Vite 构建成功。真实 Tauri 窗口专项 1/1 通过（7.635 秒），已核对清单、筛选、OCR 候选、续表、原件第 66 页定位参数、补算及末页。未自动验证 WebView 内置 PDF 阅读器最终显示的页码。未改系统 Python、项目依赖和锁文件。

| 试验 | 结果 |
| --- | --- |
| 100 页原卷 | 1 到 100 页均列出。第 17 页损坏，第 41 页扫描，第 65 页有 USD 表头，第 66 页续表缺单位。97 页已提取，3 页待核。末页文字仍可读，取回原件与上传字节一致。 |
| 修复后换版 | 前一版保留 3 个待核页。新版复用 97 页，实际调用文本提取 3 次，重核后 100 页均有提取文本。 |
| 同版补算 | 模拟第 2 页记录丢失，清单标缺页。全案时间线和联合分析均拒绝运行。补算 1 页，保留其余 3 页，重复排队遭拒。 |
| 本地中文 OCR | 同一虚构收据在模糊半径 0、6、8 时读出日期和货款金额。半径 9 时将“货款金额”错读为“贷款全额”，最低行分 0.82867。半径 10 时漏读且最低行分 0.67002。两次均标低置信。半径 12 时无文字。所有结果均待核。 |
| 查看原件 | Poppler 在损坏页报错，未能渲染本卷。使用 PDFium 检查了清晰与重度模糊的第 41 页、表格第 65、66 页及末页。阅读器对损坏 PDF 的兼容性有差异。 |

日志中 `ocr-install.log` 是初次慢速下载，改用官方 PyPI 核验安装包后停止了重复下载。独立环境安装见 `wheels.log` 和 `offline-ocr.log`。实际识别结果见 `ocr-sweep.log`。样本只验证处理路径，不代表真实材料准确率。

## 如何核对材料

1. 在「案件材料」打开指定版本，查看原件页数、已提取页数、待核页数及复用页数。切换「只看待核页」查看缺口，点击相应页的原件按钮定位 PDF。不同阅读器处理页码参数的方式可能不同，请核对原件显示的页码。
2. 遇到扫描、模糊、表格单位不明或解析失败，先查原件。OCR 候选始终待核，分数是本页已识别行的最低识别分，无法衡量漏行。低于 0.90 单独提示。不得凭分数确认内容。不能识别的页面保留页码。
3. 原件未变且需要重新处理时，点击「补算缺口」，工作进程运行后「刷新清单」。原件有误或损坏时导入更正版本，选择被替换的版本。重复补算无法恢复损坏的原件，也不能自动核准 OCR。需要正式使用时请由办案人员查原件后通过原有人工流程记录。
4. 清单只描述提取状态。联合分析和全案时间线遇到缺页或未核页会停止，选定页技能不能使用待核页。缺口消除后仍须重新发起分析。全量语义阅卷留到 AI-6。

## 实现与交接

- [材料工作进程](../../apps/practice/worker.py)验证原件摘要、任务领取时间、尝试号和租约。材料状态在提交前重查。新任务的解析器版本为 `ai3-page-1`。更改提取逻辑时须更新版本，避免沿用不兼容的文本。
- [解析器](../../apps/practice/parse.py)按 PDF 页序处理。对比页树声明数和解析器枚举数。两者不同则按较大范围逐页标出位置不确定，禁止顺延引用。无法枚举或超过 5000 页会按任务失败重试，三次失败后显示错误。纯文本延用单页及原文单一页码标记。没有标记的文本按一页处理。
- 同份原件补算、同案前一版本换版时，只考虑页码相同、页内容及资源摘要匹配、提取文本摘要匹配、原状态为已提取的页。仍逐页计算摘要并重新检查表格衔接和总量。仅跳过符合条件的文本提取，资源变化可能增加重算范围。新版按新材料编号保存，不修改旧版。
- [覆盖计算](../../apps/practice/coverage.py)按应有页数补列缺失记录。表格仅识别竖线、制表符和连续空格分栏，提供提取文本行号及列数。相邻页同列数只提示疑似续表。金额表单位缺失时标为待核。尚不能可靠还原任意版式、合并单元格、图像表格或印章。即使页数一致，也无法单凭 PDF 检出装订前已遗失的纸页。
- [本机 OCR](../../apps/practice/ocr_local.py)仅在工作进程配置 `LAW_OCR_PYTHON` 绝对路径时启用。图文混排、注释和绘图对象保守转待核。独立解释器用标准输入接收本份 PDF，限定待处理页码，最长 600 秒。OCR 以本地 CPU 推理，候选保存在页检查字段，与原文分开，不驱动期限或事实入库。数据库和备份同样含敏感内容。独立进程并不提供操作系统级安全隔离。生产应限制网络、资源及进程权限并验证镜像。
- [材料接口](../../apps/practice/api.py)延用设备认证和原案件权限。`GET /api/v1/materials/{id}/` 返回 `coverage` 与 `pages`。同一路径 POST 提交 `{"action":"retry_coverage"}`，已排队返回 202，已有任务或无缺口返回 409。未获授权返回 404。补算留审计记录。
- [迁移 0020](../../apps/practice/migrations/0020_ai3_coverage.py)增加材料应有页数和页检查信息。升级前停写并备份，先在独立副本演练，再同步更新服务、工作进程和桌面。旧 PDF 未自动重读，须按需补算。反迁移会丢弃新字段和 OCR 候选，旧程序写入也可能不兼容新字段。回退优先在独立库恢复升级前备份，核对增量和授权后再切换。

## 复跑

项目根目录、PowerShell 7、现有 uv 环境和桌面依赖。核对 `.env.test` 仅指向 `APP_ENV=test`、独立的 `law_eval` 和 `127.0.0.1:55433`，各组 Django 测试串行。测试专用字体和 OCR 路径只在当前进程设置。

```powershell
$env:PYTHONUTF8='1'
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --offline --no-sync --env-file .env.test python -B manage.py check --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py migrate practice 0020 --plan --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_ai3_coverage --settings=config.settings_test -v 2
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab --settings=config.settings_test -v 2
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
```

可选 OCR 在 Windows x64、Python 3.13.18 实测。首次安装用独立目录和[实测版本清单](./requirements-win.txt)，已安装的环境直接从设置变量开始。Windows 的固定版本未在 Linux 生产镜像验证。桌面测试需要现有 Tauri 调试程序、WebView2 和 Playwright。

```powershell
uv venv --python .venv/Scripts/python.exe var/ai3-ocr
uv pip install --python var/ai3-ocr/Scripts/python.exe --only-binary :all: -r scripts/ai3/requirements-win.txt
$env:LAW_OCR_PYTHON=(Resolve-Path var/ai3-ocr/Scripts/python.exe).Path
$env:LAW_TEST_FONT='C:\Windows\Fonts\msyh.ttc'
uv run --offline --no-sync --env-file .env.test python -B -m scripts.ai3.check_ocr
$env:LAW_AI3_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.e2e.ai3_desktop --settings=config.settings_test
```

[虚构卷与专项](../../tests/integration/test_ai3_coverage.py)第 17 页故意写入错误的内容对象，解析器会报告该页结构异常。[扫描实测](./check_ocr.py)仅输出虚构样本及分数。不要替换成真实案卷。[桌面专项](../../tests/e2e/ai3_desktop.py)使用临时窗口。日志与受控归档分别位于 `logs/ai/ai-3/` 和 `reports/2026-12-23-b1dc94e/ai-3/`，不纳入 Git。
