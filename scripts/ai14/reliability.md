# AI-14 后续核查 · 判断、法源与连接中断

2026-12-23 · 基线 `73ca844` · [总计划](../../law-firm-agent-implementation-plan.md) · [跟踪清单](../../law-firm-agent-open-items.md)

M7-C 与 AI-0 至 AI-14 共 182 个文件按本地候选清单归档，4 个 Python 文件仅另去掉末尾空行。保留 AI-14 原始评测，下面的实验未修改业务调用、模型参数、法源启用规则或专业试点结论。

## 同模型对照

本机 qwen3:8b（短标识 500a1f067a9f），上下文 4096，温度 0，seed 42。原题、原评分、模型摘要保持一致。前三组按轮次轮换顺序，每组同样的 30 题各测三轮，第四组单轮。复算时检查模型摘要、轮次、题号、去重和分母。三轮固定种子重复不构成 90 道新题。

| 方案 | 标签正确 | 标签、引用及格式全对 | 格式及原句检查接受的错误 |
| --- | ---: | ---: | ---: |
| 原提示、原结构 | 54/90 | 45/90 | 18/90 |
| 细化判定说明、原结构 | 45/90 | 15/90 | 9/90 |
| 逐条标关系、程序回填原句 | 48/90 | 48/90 | 39/90 |
| 原提示与结构、开思考并将输出上限从 180 提到 2048 | 9/30 | 7/30 | 2/30 |

改写提示后仅 24 次通过格式与原句检查，错误放过数下降同时损失了正确答案。逐条关系方案有 87 次通过形式检查，仍会把计划判成已履行。第 5 题三轮均返回 ValueError，按失败计，未从分母剔除。开思考组用时中位数 8.38 秒，第 27 题达到上限未完成。开思考与预算同时变化，不能分离两者贡献。未比较不同权重。

原题本身也需复核。第 1 题命题带有原文未明确的时间限定，第 10 题将可行表态按承诺标注。保留原得分。下一轮由专业人员预标新题，分别测直接证据、反证、未知及冲突。控制模型与任务形式分别变化，关注错误被采纳的风险。不得用提取成功或格式通过替代语义正确。

## 公开原页离线整理

按民商事测试范围选取最高人民法院网站的[民法典](https://www.court.gov.cn/zixun/xiangqing/233181.html)和[合同编通则司法解释](https://www.court.gov.cn/zixun/xiangqing/419382.html)。将两个公开原页另存为 UTF-8 HTML，分别命名为 `233181.html`、`419382.html`。不向站点提交案件或查询内容。程序只读取本机文件，保留来源地址和原页摘要。若网站格式、标题、版次标记或条号发生变化，停止并人工核对。

本轮按顺序提取 1260 条和 69 条，保留段落、移除目录与编章标题。首次遇到分编标题和跨行标题时停止，调整后复验。原文副本在本机，未上传仓库。输出的 `reading.html` 支持离线查找和条号定位，`sources.json` 保存逐条待核文本。仅核对两个发布页，未核准后续修改、时效、适用范围、来源许可和维护责任。

现有单批上限 500 条，批准新批会替换整批。仅取民法典第 463–594 条和解释 69 条生成 201 条 `TEST-` 格式演练包。该包使用现有“法规”大类，按文件标识区分司法解释。采集日期仅用于格式测试。全部候选核验返回待核，非测试配置拒绝导入。禁止去掉前缀或分批覆盖正式库。扩容及逐版审核另行安排。未向任何业务库导入。

## 断开连接

[诊断脚本](./trace_disconnects.py)仅在隔离桌面测试中观察 Django 测试服务器的异常类别和调用栈函数名，保留原始异常处理。M3、AI-5、AI-6、AI-8、AI-10、AI-11 真实窗口复测 6/6。出现 5 次 Broken pipe，均为 ConnectionAbortedError，Windows 10053，均在 handle_one_request 读取请求行时中断。没有观察到这 5 次发生在写响应阶段。尚不清楚是首个请求、复用连接、窗口关闭或其他本机软件所致。旧 8 条没有调用栈，无法逐条归因。保留 AI11-03，后续用不含正文的请求编号核对客户端取消、服务端提交、回执和重试。

## 复跑

进入项目根目录，在全新本机日志目录放入两个公开页面。按实际采集日传参。使用本机已准备的模型、测试专库和调试桌面，详见[接管手册](./handover.md)。桌面测试需独占测试库和 1420 端口。

```powershell
$env:PYTHONUTF8='1'
$lab='logs/ai/reliability-01'
.venv/Scripts/python.exe -B -m scripts.ai14.prompt_trial | Tee-Object "$lab/trial.jsonl"
.venv/Scripts/python.exe -B -m scripts.ai14.reasoning_trial | Tee-Object "$lab/reasoning.jsonl"
.venv/Scripts/python.exe -B -m scripts.ai7.prepare_public $lab --collected 2026-12-23 --output "$lab/edition"
uv run --offline --no-sync --env-file .env.test python -B manage.py test scripts.ai0.test_lab scripts.ai0.test_offline scripts.ai14.test_reliability scripts.ai14.test_score scripts.ai14.test_source --settings=config.settings_test
uv run --offline --no-sync --env-file .env.test python -B -m scripts.ai14.trace_disconnects
```

本机日志保存在 `logs/ai/reliability-01/`。Django 专项 15/15，桌面诊断在 AI-14 重建副本上执行。已复算全部 300 次尝试，检查 201 条候选、非测试拒绝、离线页面 1329 个条目及导航和窄屏布局。未重跑全部 347 项、未部署、未训练、未联调云模型或外部业务系统。
