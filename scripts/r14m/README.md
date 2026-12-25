# R14-M 跨段更正、时序与案内身份

2026-12-25 · [采集前约定](./protocol.md) · [虚构案组](./examples.txt) · [上轮核对](../r14l/README.md) · [遗留清单](../../law-firm-agent-open-items.md)

**达到扩大离线复验条件。** 对同一批回答，程序给 8B 和 14B 分别补回 1 处、5 处相反线索。优先核对的反证多报减少，全部多报数及额外核对题次没有减少。未改变办案配置和模型权重。

## 后来的材料能改变哪一项

| 记录 | 文字 |
| --- | --- |
| 订单 BX-31，5 月 12 日 | 映湖公司已寄出样本，正禾厂已支付运费。 |
| 订单 BX-31，5 月 18 日 | 更正为映湖未寄出样本。 |

本案已确认“映湖”是映湖公司的简称。两段的寄送记录相反，原句和更正句同时留给人核对。运费仍有可回查的出处。若更正日期早于原记录，整组进入时间关系复核，保留相反线索。若更正写的是另一份订单，则单列编号问题，不能改动 BX-31 的原记录。

[时序核对](./timeline.py)仅使用当前案号、材料版本、核对目标、事项编号和已确认的角色及简称。交换甲乙方必须重新绑定。重名冲突或登记失效时停止。程序按主体、动作、对象定位分项，保存原文偏移。日期只说明记载先后，不据此认定履行状态。另号、材料撤回、没有凭证和事实相反分别呈现。

[审核](./review.py)保留原程序和模型的意见，不升级任何待核建议。明确相反及尚未解释的异议都要优先核对。仅在原文明确时，另号、撤回、缺证的异议分列复核。身份不明的“经办人”仍属优先核实范围。分类只用于本轮离线报告。

## 本机结果

六对虚构案件交换双方角色和目标。每案八种材料组合，各换序一次，每款 192 题次、384 个段落位置。两种核对共用原答。主试验 748 次本机生成均有效。

| 指标 | Qwen3 8B | Qwen3 14B |
| --- | ---: | ---: |
| 原提示命中本事项相反记载 /72 | 71 | 67 |
| 核对后命中 /72 | 72 | 72 |
| 原多报 → 保留的全部多报 | 102 → 102 | 71 → 71 |
| 其中仍需优先核对 | 58 | 37 |
| 另号、撤回、缺证分列 | 24、10、10 | 24、2、8 |
| 额外人工核对题次 | 182 → 182 | 182 → 182 |
| 普通对照两段都答对 /24 | 20 | 24 |
| 调用、输入 token、累计秒 | 374、96338、91.83 | 374、96338、125.40 |

- 每款程序在 192 题次均匹配预标关系与受影响项。96 对输入交换顺序后，按原文位置还原的程序结果一致。192 处可回查位置均定位，未出现串用另号材料、错误升级建议或丢失旧异议。
- 14B 漏掉的 5 处中，4 处是先后记载不同，1 处是更正日期倒置。8B 漏掉的 1 处是先后记载不同。优先多报中，涉及身份不明确的题组分别占 29/58、25/37。分类后仍保留全部原提示，未验证人工耗时变化。
- 原记录与支持项的对应按题次、段落和分项计。同一材料被多个变式复用。模型提出的支持项中，8B 有 167/340 处、14B 有 182/386 处符合本次回查条件。其余含时序不清、身份不明或已撤回的材料，不能全部算作模型答错。只有普通对照统计两段方向，24 题的成绩无法代表整套模型准确率。

## 名称兼容和限制

[专项测试](../../tests/unit/test_r14m_timeline.py)覆盖同名冲突、跨案换角色、同日、日期缺失、闰日、授权撤回和任务换版。对已登记的“曾某”“泊月店”和宾语“说明书”，新路径在明确位置解析，保留时间与转述限制。旧路径拒绝的命题恢复分项询问后仍须人工核定。另做 24 次本机调用，每款各六题，涉事项原始回答分别识别 6/6、5/6 处反证，程序均保留更正与原句。该组不计入主成绩。

本轮使用人工预置的案内关系、两段规范短句和显式编号。尚未连接实际登记界面或处理多版连续补正、未知简称自动消歧、长卷引用链。旧规则不识别的语法可能整组转回人工。后续优先验证身份不明时如何向用户求证、确认后只重算本案受影响的内容，并记录误报与实际核对成本。

## 复现

在项目根目录准备[项目环境](../../README.md)及[同版本机权重](../r3/compare.py)。专项测试不需要模型或数据库。

```powershell
$env:PYTHONUTF8='1'
$python='.venv/Scripts/python.exe'
& $python -B -m unittest tests.unit.test_r14m_timeline tests.unit.test_r14l_context tests.unit.test_r14k_source tests.unit.test_r14j_applicability tests.unit.test_r14i_attribution tests.unit.test_r14h_routing tests.unit.test_r14g_facts tests.unit.test_r14f_recheck tests.unit.test_r14e_routing tests.unit.test_r14d_panel tests.unit.test_r14c_review tests.unit.test_r14b_events tests.unit.test_r14a_claims tests.unit.test_r14_experiment tests.unit.test_r10_semantics tests.unit.test_r3_bench tests.unit.test_r2_review scripts.r1.test_benchmark
if ($LASTEXITCODE) { throw '离线测试未通过' }
$out='logs/ai/r14m/' + (Get-Date -Format yyyyMMdd-HHmmss)
New-Item -ItemType Directory -Path $out -ErrorAction Stop | Out-Null
& $python -B -m scripts.r14m.collect "$out/frozen" freeze
if ($LASTEXITCODE) { throw '冻结失败' }
& $python -B -m scripts.r14m.collect "$out/frozen" all
if ($LASTEXITCODE) { throw '采集失败' }
& $python -B -m scripts.r14m.score "$out/frozen" "$out/results.json"
if ($LASTEXITCODE) { throw '评分失败' }
```

[采集](./collect.py)只访问本机回环模型。每次使用新目录。[评分](./score.py)重建每次条件请求并核对分块、角色、原文顺序和提示摘要。`models` 按题保留原文、主体、记录日期、分项位置、原判、异议及复核类别。历史回答与本机审计记录不随库分发。
