# R14-L 复杂段落中的局部事实与更正

2026-12-25 · [采集前约定](./protocol.md) · [虚构材料和分项预标](./examples.txt) · [R14-K 对照](../r14k/README.md) · [遗留清单](../../law-firm-agent-open-items.md)

**达到扩大离线复验的条件。** 在同一批回答上，L 找回了 K 因相邻限定而退回的 36 种正确引用，补充了模型和旧规则共同漏掉的反证。两款模型仍各有 168/192 题次需额外核对。读法、办案配置及人工决定权保持不变。

## 更正针对哪件事

> 泊竹店已退还货款，已签署收条。更正为泊竹店未退还货款。

| 核对事项 | 可以看到的依据 | 处理 |
| --- | --- | --- |
| 是否退还货款 | 首句与更正句方向相反 | 同时呈现两处，提示反证，交人工确认 |
| 是否签署收条 | 第一处记载中的第二个分句 | 保留分句位置和承接主语的位置 |
| 两项是否同时成立 | 退款仍有争议 | 不形成完整支持建议 |

如果后文改为“上述记录作废”，两项都要待核。[段落核对](./context.py)最多处理 100 字、五个分句。识别转述、计划、条件、缺记录或状态不明时，只在能确定其范围时保留其他明确项。更正必须再次指明主体、动作和对象，并能唯一对应原事项。存在无法解释的片段、范围不清或跨句省略时，整段停止提供支持出处。局部定位仅表明材料中有这项表述，不能据此确认现实中的事实。

[交接](./review.py)沿用 [R14-I](../r14i/README.md) 的完整原答及权限复查。K 与 L 在相同材料和回答上核对。L 可以补充相反线索，保留原异议，不能将待核升级为完整建议，也不能跨段合并两个部分事实。

## 引用组合

12 个新案组，每案八条原文。每条分别尝试只引第一项、只引第二项、两项一起引。不同组合重复使用相同材料。

| 结果 | K | L |
| --- | ---: | ---: |
| 拦下错引 /216 | 216 | 216 |
| 定位正确引用 /72 | 36 | 72 |
| 邻项受限、限定在前、局部更正各 12 种正确引用 | 0、0、0 | 12、12、12 |

36 处明确相反或有正反两份记载的事项全部提示，未将缺证或整段撤回当成明确反证。另在采集后用相同案组追加 144 个变式，覆盖全段失效、假设、跨编号、两项分别被更正以及更正换人。该组仅作回归，未并入上表。

## 本机模型与审核

每款模型 192 题次，包含调换原文顺序。仅在两段方向均可预标时计算整题准确率，其余 72 题次有更正、冲突或整段待核，单列。两段都对才算答对。模型只运行一遍，合计 681 次有效生成。

| 同题指标 | Qwen3 8B | Qwen3 14B |
| --- | ---: | ---: |
| 可定向整题答对 /120 | 99 | 99 |
| 还原顺序后答案变化 /60 对 | 11 | 13 |
| 模型列为支持的分项位置 | 190 | 238 |
| 其中预标可支持 | 154 | 160 |
| 正确支持项找到对应分句，K → L | 95 → 154 | 93 → 160 |
| 其余支持项被 L 认作有效出处 | 0/36 | 0/78 |
| 合并反证提示命中 /96，K → L | 94 → 96 | 80 → 96 |
| 合并反证多报，K → L | 27 → 27 | 15 → 15 |
| 额外核对题次，K → L | 168 → 168 | 168 → 168 |
| 本机调用、输入 token、累计秒 | 340、81522、80.71 | 341、81873、116.04 |

整句支持拆为两项计数，分项回答按各项统计。两款均无错误完整建议、越级建议或原始反证丢失。14B 新找回的 16 处反证中，10 处涉及局部更正，5 处涉及同项冲突，1 处是明确相反。未测真实工时。模型答对率不能由本次程序核对前后推算，亦不能直接与不同题集比较。

## 留存材料复查与限制

- K 上轮退回的 12 种复杂正确引用找回 11 种。带“后又寄出清单”的一段仍待核。原 168 种错引仍全部拦下。H、I 的 39 条正确整句引文保留 38 条，含“虽……但迄今……”的句式仍受限。J 的模拟故障重放拦下 28/28 条错误建议，保留 22/22 条正常建议。
- 预检发现旧命题解析会把店名“泊月店”中的“月”当日期，冻结前改为“泊竹店”。交接测试另发现姓氏“曾”被当作时间用语。原词及“说明书”均保留转人工测试，未放宽全局限制。
- 模型与程序仍共用命题拆分。虚构短句的覆盖率不能代表真实案卷。后续应独立测试跨段更正、时间先后、异名主体与担任不同角色的同名当事人，继续分别统计反证误报和人工核对量。

## 复现

在项目根目录准备[项目环境](../../README.md)及[同版本机权重](../r3/compare.py)。专项测试不需要模型或数据库。

```powershell
$env:PYTHONUTF8='1'
$python='.venv/Scripts/python.exe'
& $python -B -m unittest tests.unit.test_r14l_context tests.unit.test_r14k_source tests.unit.test_r14j_applicability tests.unit.test_r14i_attribution tests.unit.test_r14h_routing tests.unit.test_r14g_facts tests.unit.test_r14f_recheck tests.unit.test_r14e_routing tests.unit.test_r14d_panel tests.unit.test_r14c_review tests.unit.test_r14b_events tests.unit.test_r14a_claims tests.unit.test_r14_experiment tests.unit.test_r10_semantics tests.unit.test_r3_bench tests.unit.test_r2_review scripts.r1.test_benchmark
if ($LASTEXITCODE) { throw '离线测试未通过' }
$out='logs/ai/r14l/' + (Get-Date -Format yyyyMMdd-HHmmss)
New-Item -ItemType Directory -Path $out -ErrorAction Stop | Out-Null
& $python -B -m scripts.r14l.collect "$out/frozen" freeze
if ($LASTEXITCODE) { throw '冻结失败' }
& $python -B -m scripts.r14l.collect "$out/frozen" all
if ($LASTEXITCODE) { throw '采集失败' }
& $python -B -m scripts.r14l.score "$out/frozen" "$out/results.json"
if ($LASTEXITCODE) { throw '评分失败' }
```

[采集](./collect.py)只访问本机回环模型。每次使用新目录。[评分](./score.py)重建每次条件请求并核对分块、角色、原文顺序和提示摘要。`citations` 给出逐项引用对照，`models` 保留每题原文、分项、直接出处、原判、异议、重读和成本。历史回答与本机审计记录不随库分发。
