"""本地虚构付款句对照。统计逐字保留，不评价法律判断；不读业务库或输出模型正文。"""
import os
from collections import Counter

import django


CASES = (
    "丙方样例厂已向甲方虚构公司支付尾款10350元。",
    "甲方虚构公司尚未向丙方样例厂支付尾款10350元。",
    "丙方样例厂应当向甲方虚构公司支付租金3600元。",
    "甲方虚构公司向丙方样例厂支付违约金300元。",
    "丙方样例厂拟向甲方虚构公司支付本金壹万元整。",
    "甲方虚构公司向丙方样例厂偿还本金200美元。",
    "丙方样例厂未向甲方虚构公司支付货款500元。",
    "甲方虚构公司已向丙方样例厂转账720.35元。",
    "丙方样例厂应向甲方虚构公司支付服务费人民币8,000元。",
    "甲方虚构公司已经向丙方样例厂支付利息1000元。",
    "丙方样例厂向甲方虚构公司支付货款2万元。",
    "甲方虚构公司向丙方样例厂支付租金1200欧元。",
)


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    django.setup()
    from apps.practice import analysis, model_gateway as gateway, relations, skills, team_analysis
    from apps.practice.models import MaterialPage, MaterialRecord, ModelPurpose, PotentialMatter

    model = "qwen3:8b"
    if (gateway.local_endpoint() != ("127.0.0.1", 11434)
            or gateway.inventory().get(model) != "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"):
        raise RuntimeError("需要预先核对的本机模型")
    matter = PotentialMatter(pk=22, firm_id=3, team_id=2, client_party="丙方样例厂", counterparty="甲方虚构公司")
    material = MaterialRecord(pk=9, version_number=1, matter=matter, firm_id=3)
    totals = {"base": Counter(), "r9": Counter()}
    for i, text in enumerate(CASES, 1):
        for mode in (("base", "r9") if i % 2 else ("r9", "base")):
            page = MaterialPage(pk=10, material=material, page_number=1, text=text)
            if mode == "r9":
                event, = relations._events(matter, [page], "synthetic")
                if event["payer"] != ("client" if i % 2 else "counterparty"):
                    raise ValueError("收付角色与虚构题预标不符")
                page.relation_context = (relations.GOALS["verify"], [event])
            hint = relations.hint(page, (page.pk, 0, len(text)))
            prompt = team_analysis.fact_prompt(analysis.FACT_SCOPE + hint, (1, text))
            if hint:
                prompt += relations.FINAL_INSTRUCTION
            request = gateway.ModelRequest(ModelPurpose.FACT, "synthetic", ModelPurpose.METRICS, model, prompt)
            result = gateway.invoke(request, lambda: None)
            drafts, _ = skills._model_drafts(ModelPurpose.FACT, [page], "", "", result.text)
            usable = len(drafts) == 1 and drafts[0]["status"] == "proposed" and drafts[0]["supports"] is not False
            exact = (usable and not drafts[0]["direction"]
                     and drafts[0]["candidate"].strip().rstrip("。") == text.rstrip("。")
                     and drafts[0]["support_quote"].strip().rstrip("。") == text.rstrip("。"))
            totals[mode].update(requests=1, returned=int(result.status == "candidate"), verbatim=int(exact))
            print(i, mode, result.status, "verbatim", exact, flush=True)
    for mode, counts in totals.items():
        print(mode, dict(counts))


if __name__ == "__main__":
    main()
