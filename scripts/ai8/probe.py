"""仅对内置虚构样本走本机评测网关。只输出计数，不写入数据库。"""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_test")

import django

django.setup()

from django.conf import settings

from apps.practice import model_gateway as gateway, skills, team_analysis as team
from apps.practice.analysis import FACT_SCOPE
from apps.practice.evaluation import TIMELINE
from apps.practice.models import MaterialPage, MaterialRecord, ModelPurpose, SkillSuggestion
from scripts.ai8.samples import examples


def main():
    if (settings.APP_ENV != "test" or settings.DATABASES["default"]["NAME"] != "law_eval"
            or settings.OLLAMA_BASE_URL != "http://127.0.0.1:11434"):
        raise SystemExit("仅允许本机独立测试配置")
    pages = [MaterialPage(pk=i, material=MaterialRecord(pk=i, version_number=1), page_number=1, text=text)
             for i, text in enumerate(examples(), 1)]
    batches = team.timeline_batches(pages, [1, 1], FACT_SCOPE)
    if len(batches) != 2:
        raise SystemExit("未按预期拆为两批")
    results = {team.CHECK: team.independent(pages)}
    for name, ids in {ModelPurpose.FACT: [1], **batches}.items():
        purpose = ModelPurpose.FACT if name == ModelPurpose.FACT else ModelPurpose.TIMELINE
        selected = [p for p in pages if p.pk in ids]
        prompt = skills.model_prompt(purpose, [(p.page_number, p.text) for p in selected])
        if purpose == ModelPurpose.FACT:
            prompt = team.fact_prompt(FACT_SCOPE, (selected[0].page_number, selected[0].text))
        request = gateway.ModelRequest(purpose, "synthetic", ModelPurpose.METRICS, settings.OLLAMA_MODEL, prompt)
        reply = gateway.invoke(request, lambda: None)
        print(name, "bytes", len(prompt.encode()), "gateway", reply.status, flush=True)
        if reply.status != "candidate":
            raise SystemExit("本机未返回候选")
        drafts, _ = skills._model_drafts(purpose, selected, "", "", reply.text)
        rows = [skills._ephemeral_payload(item) for item in drafts]
        if not rows or any(row["status"] != SkillSuggestion.PROPOSED or row["supports"] is False for row in rows):
            raise SystemExit("候选未通过原文检查")
        results[name] = rows
    plan = dict(batches=batches)
    events = team.branches(plan, results)[ModelPurpose.TIMELINE]
    report = team.reconcile(plan, pages, results)
    if ([(e["material_id"], e["occurred_on"]) for e in events] != [(1, "2026-03-02"), (2, "2026-03-05")]
            or report["uncovered"] or [r["quote"] for r in report["objections"]] != list(TIMELINE)):
        raise SystemExit("来源、日期或异议未按预期保留")
    print("两批各命中一条预期日期和来源，独立回查保留两份原文。")


if __name__ == "__main__":
    main()
