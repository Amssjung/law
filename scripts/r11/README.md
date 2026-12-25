# R11 民事法源版本与原文复核

2026-12-25 · [维护流程](../ai7/README.md) · [整库换版与引文定位](../r6/README.md) · [遗留项](../../law-firm-agent-open-items.md)

**仅用于复验。** 11 份官方网页，13 个文件题名，16 份版本文本，共 2149 条或分项。不同版本按相同法域、题名和位置合并后有 2053 个目录位置。采集日只表示本轮取回页面的日期。尚未核尽后续修订、废止、特别规定和地域限制，不能据此出具法律意见。

## 本轮收录范围

| 官方发布或转载页面 | 本轮取用的文本 | 条或分项 |
| --- | --- | ---: |
| [中华人民共和国民法典](https://www.court.gov.cn/zixun/xiangqing/233181.html) | 2020 年通过文本，第一千二百六十条载明施行及废止事项 | 1260 |
| [中华人民共和国合同法](https://www.gjxfj.gov.cn/gjxfj/xxgk/fgwj/flfg/webinfo/2016/03/1460585589985426.htm) | 国家信访局转载的 1999 年文本。历史检索区间截至 2020-12-31，另核民法典时间效力规定 | 428 |
| [民法典时间效力规定](https://www.court.gov.cn/shenpan/xiangqing/282051.html) | 法释〔2020〕15号，注意跨期履行、保证及未审结案件 | 28 |
| [民法典总则编解释](https://www.court.gov.cn/fabu/xiangqing/347221.html) | 法释〔2022〕6号，第三十九条含过渡规定 | 39 |
| [合同编通则解释](https://www.court.gov.cn/zixun/xiangqing/419382.html) | 法释〔2023〕13号，第六十九条含过渡规定 | 69 |
| [担保制度解释](https://www.court.gov.cn/zixun/xiangqing/282721.html) | 法释〔2020〕28号，核对交易性质及适用范围 | 71 |
| [买卖合同解释原版](https://www.court.gov.cn/shenpan/xiangqing/4091.html) | 2012 年施行文本，保留修正前条号 | 46 |
| [民间借贷规定原版](https://www.court.gov.cn/fabu/xiangqing/15146.html) | 法释〔2015〕18号 | 33 |
| [民间借贷第一次修正](https://www.court.gov.cn/zixun/xiangqing/249031.html) | 法释〔2020〕6号所附修正全文，2020-08-20 起 | 32 |
| [民间借贷适用范围批复](https://www.court.gov.cn/zixun/xiangqing/285171.html) | 法释〔2020〕27号，保留原文的三个分项 | 3 |
| [二十七件民事类司法解释修改决定](https://www.court.gov.cn/zixun/xiangqing/282621.html) | 法释〔2020〕17号。取附件第 3、4、11、20、21、27 份修正全文，分别为买卖合同 33、融资租赁 15、诉讼时效 21、商品房买卖 24、城镇房屋租赁 16、民间借贷 31 | 140 |

## 版本核对方法

[页面清单](./pages.json)固定地址和所取原始字节摘要。[版次目录](./catalog.py)登记来源、施行标记、适用前提和复核提示。[离线整理](./prepare.py)检查摘要、题名、版次、附件范围、条号和数量。只要原始网页字节变化就停止，须人工确认变更范围和原因。摘要无法独立证明内容真实性。

[版本核验](../../apps/practice/legal_sources.py)的 `history` 仅返回当前所获准批次内对应法域、题名、原文位置的版本、语种和起止信息，不含译文或区间外正文。争议起止日均计入，首个失效日不计入。按版次区间与争议时段的关系标为 `earlier`、`later`、`partial`、`full`。[桌面端](../../desktop/src/LegalReview.tsx)提示覆盖范围，修改条件即清除旧结果。只有时段内的候选原文进入位置核对，不自动扩大引用范围。同号不保证同一规范，跨版、空档和过渡情形须人工复核。

三次修订按决定中的删除清单和顺序调整核对。买卖合同解释原 46 条删除 13 条，民间借贷规定原 33 条两次各删除 1 条。111 条旧位置中，15 条删除，剩余对应条文中 45 条正文一致、51 条正文变化。比较去掉条号及排版空白，保留标点。条号对应是复核线索，未判定实体权利义务是否等同。其他附件只收本次修正全文，修正版本起日取修改决定的施行日，原文中的首次施行日照录。

- 先在买卖合同解释旧版第二十四条找到文字，再切换到 2021-01-01。新版第二十四条不得沿用旧引文。根据修改决定第三项，另查新版第十八条。
- 民间借贷规定需区分借贷行为、合同成立、一审受理、诉讼及计息时点。第一次修正第三十二条在第二次修正后对应第三十一条。第一次修正第十三条中跨段的合同法条号保留在原段落内。
- 时间效力和过渡规则可能要求另核争议时段以外的文本。请按历史时点另查原页并核实案件条件。未列失效日不能推出目前有效。

## 离线复跑

按[首页](../../README.md)准备环境和测试库。把清单中 11 页的原始 UTF-8 HTML 按键名存为 `logs/ai/r11/raw/<键名>.html`。保存原始响应，不另存浏览器改写后的 DOM，不收跳转页。已有输出请选用全新工作副本，避免覆盖前次证据。重新采集时填实际日期。下面的日期对应本轮快照。

```powershell
$env:PYTHONUTF8='1'
.venv/Scripts/python.exe -B -m scripts.r11.prepare logs/ai/r11/raw --collected 2026-12-25 --output logs/ai/r11/review
if ($LASTEXITCODE) { throw '请人工核对原页差异' }
uv run --offline --no-sync --env-file .env.test python -B manage.py test tests.integration.test_r11_history tests.integration.test_ai7_legal tests.integration.test_r6_legal --settings=config.settings_test
$env:LAW_R11_PUBLIC='1'
$env:LAW_AI7_LIVE='1'
uv run --offline --no-sync --env-file .env.test python -B manage.py test scripts.r11.public_review tests.e2e.ai7_desktop --settings=config.settings_test
```

[阅读本](./reading.py)生成的 `reading.html` 可直接离线打开，支持跨版双向跳转，原页须主动点击。仅保留条文或批复分项，公告、标题层级与上下文请回到原页。`changes.json` 记录变更，`test-pack.json` 为专用测试包，保留 `TEST-` 标志和每条的 `test_source_sha256`，禁止作为正式包使用。原始页面、生成文件、测试日志不进仓库。

[公开原页专项](./public_review.py)仅在隔离库运行。由另一测试账号批准后，核对原文顺序、数据库回读、引文定位、逐条改字、旧版失效、跨三版查询和撤回。桌面专项另外需要 WebView2、Tauri 调试程序和 Playwright。测试账号批准无法替代独立专业复核与签字。
