"""一案一套角色。两案的双方相同，付款方向、办案目标和材料各自独立。"""
import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, User
from apps.practice import analysis as jobs, model_gateway as gateway, skills
from apps.practice.models import (
    AnalysisRun, AuthorizationScope, CaseMember, FactStatement, MaterialPage, MaterialRecord, PotentialMatter,
)
from tests.integration.test_ai2_analysis import Scenario


def other_case(test, host, headers, mid, text):
    matter = PotentialMatter.objects.get(pk=mid)
    matter.pk = None
    matter.scope = "第二案独立委托"
    matter.save()
    for member in CaseMember.objects.filter(matter_id=mid):
        CaseMember.objects.create(matter=matter, user=member.user, role_name=member.role_name)
        AuthorizationScope.objects.create(matter=matter, user=member.user, purpose="办案")
    response = host.upload(headers, matter.pk, "反向.txt", text.encode(), "reverse-r9")
    test.assertEqual(response.status_code, 201)
    call_command("run_worker", "--once", stdout=io.StringIO())
    return matter.pk


@override_settings(MODEL_BACKEND="fixture")
class RelationTests(Scenario, TestCase):
    def setUp(self):
        super().setUp()
        self.start["mode"] = "team"
        self.lawyer = self.host.auth("demo-lawyer")
        self.matter = PotentialMatter.objects.get(pk=self.mid)
        self.a = "示例客户已向示例买方支付本金壹万元整。"
        self.b = "示例买方应向示例客户支付本金10,000元。"
        self.page = MaterialPage.objects.get(material_id=self.key)
        self.text(self.a)

    def text(self, text):
        self.page.text = text
        self.page.save(update_fields=["text"])

    def read(self, mid=None, actor=None, status=200):
        response = self.client.get(f"/api/v1/matters/{mid or self.mid}/relations/", **(actor or self.lawyer))
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response.get("Cache-Control", ""))
        return response.json()

    def write(self, data, *, mid=None, actor=None, status=200, **changes):
        payload = dict(revision=data["revision"], basis=data["basis"], goal="verify",
                       selected=[r["key"] for r in data["events"]])
        payload.update(changes)
        response = self.client.post(f"/api/v1/matters/{mid or self.mid}/relations/", payload,
                                    content_type="application/json", **(actor or self.lawyer))
        self.assertEqual(response.status_code, status, response.content[:100])
        return response.json()

    def test_same_parties_opposite_roles_and_foreign_event_rejected(self):
        second = other_case(self, self.host, self.headers, self.mid, self.b)
        first = self.write(self.read(), goal="defend")
        other = self.read(second)
        self.assertEqual((other["revision"], other["goal"], other["selected"]), (0, "", []))
        self.assertNotIn(self.a, str(other))
        self.assertEqual(first["events"][0]["payer"], "client")
        self.assertEqual(other["events"][0]["payer"], "counterparty")
        self.assertEqual(first["events"][0]["amount"], "10000")
        self.write(first, mid=second, status=409)
        self.write(other, mid=second, selected=first["selected"], status=400)
        other = self.write(other, mid=second, goal="recover")
        self.assertEqual(self.read()["goal"], "defend")
        self.assertEqual(self.read(second)["goal"], "recover")
        self.assertNotIn(self.b, str(self.read()))
        self.assertNotEqual(first["basis"], other["basis"])
        self.assertFalse(FactStatement.objects.exists())

    def test_only_lawyer_can_review_and_stale_forms_cannot_overwrite(self):
        draft = self.read(actor=self.headers)
        self.assertFalse(draft["can_edit"])
        self.write(draft, actor=self.headers, status=403)
        self.write(draft, selected=["not-in-source"], status=400)
        self.write(draft, goal="给出确定结论", status=400)
        self.write(draft, revision=False, status=400)
        self.write(draft, events=[], status=400)
        current = self.write(draft)
        self.write(draft, status=409)
        self.assertEqual(self.read(actor=self.headers)["selected"], current["selected"])
        cleared = self.write(current, goal="", selected=[])
        self.assertEqual((cleared["revision"], cleared["selected"]), (2, []))
        self.assertEqual(AuditEvent.objects.filter(action="relations.review").count(), 2)

    def test_no_guessing_and_exact_repeat_offsets(self):
        self.text("如果" + self.a + "甲方向乙方支付100元。示例客户向示例客户支付1元。示例客户向示例买方支付100元？"
                  "示例客户向示例买方支付$10。示例客户向示例买方支付100元或200元。"
                  + self.a + self.a + "示例客户尚未向示例买方支付100元。")
        data = self.read()
        self.assertEqual(len(data["events"]), 3)
        self.assertEqual(len({e["key"] for e in data["events"]}), 3)
        self.assertEqual(data["events"][-1]["state"], "未付")
        for item in data["events"]:
            self.assertEqual(self.page.text[item["start"]:item["end"]], item["quote"])
        self.assertEqual(data["selected"], [])

    def test_material_replacement_and_in_place_correction_require_new_review(self):
        saved = self.write(self.read())
        self.text(self.b)
        changed = self.read()
        self.assertTrue(changed["stale"])
        self.assertFalse(changed["selected"])
        self.assertNotIn(self.a, str(changed))
        self.write(saved, status=409)
        refreshed = self.write(changed)
        replacement = self.upload("新版", self.a, self.key)
        call_command("run_worker", "--once", stdout=io.StringIO())
        latest = self.read()
        self.assertTrue(latest["stale"])
        self.assertNotIn(self.b, str(latest))
        self.assertEqual(latest["events"][0]["material"], replacement)
        self.write(refreshed, status=409)
        self.assertFalse(self.write(latest)["stale"])

    def test_revocation_and_restore_clear_access(self):
        self.write(self.read())
        with patch("apps.practice.retrieval.check_restore", side_effect=gateway.AccessChanged(503, "待核")):
            self.read(status=503)
        AuthorizationScope.objects.filter(matter=self.matter, user__username="demo-lawyer").update(revoked_at=timezone.now())
        hidden = self.read(status=404)
        self.assertNotIn(self.a, str(hidden))
        self.assertTrue(self.read(actor=self.headers)["stale"])

    def test_goal_or_review_change_discards_inflight_work(self):
        saved = self.write(self.read())
        self.begin()
        ticket = jobs.claim()
        self.assertIsNotNone(jobs.inputs(ticket))
        self.write(saved, goal="defend")
        self.assertFalse(jobs.settle(ticket, []))
        self.assertEqual(self.latest()["status"], AnalysisRun.STALE)
        self.assertNotIn("branches", self.latest())

    def test_raw_page_or_authority_change_invalidates_review(self):
        self.text(self.a + "\n2026-03-02 已收到第二批货物。")
        self.write(self.read())
        self.begin()
        for _ in range(12):
            if not jobs.process_analysis():
                break
        self.assertEqual(self.latest()["status"], AnalysisRun.REVIEW)
        PotentialMatter.objects.filter(pk=self.mid).update(scope="变更后的委托事项")
        self.assertTrue(self.read()["stale"])
        self.assertEqual(self.latest()["status"], AnalysisRun.STALE)

    @override_settings(MODEL_BACKEND="ollama")
    def test_only_assigned_span_enters_local_prompt_and_inflight_reply_is_rejected(self):
        self.text(self.a + "\n" + "这是另一段原文。\n" * 100 + self.b)
        saved = self.write(self.read(), goal="defend")
        self.begin()
        ticket = jobs.claim()
        self.assertEqual(ticket.name, "fact_extract")
        snapshot, pages = jobs.inputs(ticket)
        self.assertNotIn(self.a, str(snapshot))
        self.assertNotIn(self.b, pages[0].text)
        self.assertNotIn(self.b, str(pages[0].relation_context))

        def reply(prompt, *args, **kwargs):
            self.assertIn("核对付款抗辩", prompt)
            self.assertIn("委托方向相对方，已付", prompt)
            self.assertNotIn("相对方向委托方", prompt)
            self.assertNotIn(self.b, prompt)
            self.assertTrue(gateway._safe_prompt(prompt))
            self.write(saved, goal="", selected=[])
            return "[]"

        with patch.object(gateway.LocalModel, "generate", side_effect=reply) as model:
            self.assertFalse(jobs.execute(ticket))
            model.assert_called_once()
        self.assertEqual(self.latest()["status"], AnalysisRun.STALE)

    def test_duplicate_on_other_segment_does_not_inherit_selected_amount(self):
        self.text(self.a + "\n" + "普通无关段落。\n" * 115 + self.a)
        data = self.read()
        self.write(data, selected=[data["events"][-1]["key"]])
        self.begin()
        ticket = jobs.claim()
        _, pages = jobs.inputs(ticket)
        self.assertEqual(ticket.name, "fact_extract")
        self.assertIn(self.a, pages[0].text)
        self.assertFalse(hasattr(pages[0], "relation_context"))

    def test_checked_uppercase_amount_still_rejects_wrong_amount_currency_and_direction(self):
        self.write(self.read())
        self.begin()
        ticket = jobs.claim()
        _, pages = jobs.inputs(ticket)
        page, = pages

        def check(source, **kwargs):
            fields = {"amount": "10000", "currency": "CNY", "direction": ""} | kwargs
            return skills._fact_from_model(source, self.a, self.a, "", "人工核对", fields)

        self.assertEqual(check(page)["status"], "proposed")
        self.assertEqual(check(page)["amount"], 10000)
        self.assertEqual(check(page, amount="10001")["refusal"], skills.AMOUNT_CONFLICT)
        self.assertEqual(check(page, currency="USD")["refusal"], skills.CURRENCY_CONFLICT)
        self.assertEqual(check(page, direction="income")["refusal"], skills.DIRECTION_CONFLICT)
        self.assertEqual(check(self.page)["status"], "refused")

    def test_no_reversed_or_truncated_payment_candidate_even_with_correct_quote(self):
        self.write(self.read())
        self.begin()
        ticket = jobs.claim()
        row = dict(kind="fact", status="proposed", material_id=self.key, material_version=1,
                   page_number=1, candidate="示例买方已向示例客户支付本金壹万元整。",
                   support_quote=self.a, unknown="", refusal="", next_step="核对")
        self.assertFalse(jobs.settle(ticket, [row]))
        result = self.latest()
        self.assertEqual(result["status"], "failed")
        self.assertIn("完整原句", result["reason"])

    def test_complete_report_disappears_on_withdrawal(self):
        self.text(self.a + "\n2026-03-02 已收到第二批货物。")
        data = self.write(self.read())
        self.begin()
        for _ in range(12):
            if not jobs.process_analysis():
                break
        state = self.latest()
        self.assertEqual(state["status"], "review", state.get("reason"))
        self.post(dict(action="review", run_id=state["id"], revision=state["revision"]))
        self.assertTrue(jobs.process_analysis())
        self.assertEqual(self.latest()["status"], "complete")
        self.write(data, goal="", selected=[])
        state = self.latest()
        self.assertEqual(state["status"], "stale")
        self.assertNotIn("report", state)
        self.assertNotIn("summary", state)

    def test_overflow_never_uses_first_hundred_and_can_be_cleared(self):
        self.write(self.read())
        self.text(self.a * 101)
        data = self.read()
        self.assertTrue(data["overflow"])
        self.assertTrue(data["stale"])
        self.assertEqual(data["events"], [])
        self.assertEqual(data["selected"], [])
        self.assertFalse(self.write(data, selected=[], goal="")["stale"])

    def test_same_name_cannot_disambiguate_and_revoked_source_vanishes(self):
        self.write(self.read())
        PotentialMatter.objects.filter(pk=self.mid).update(counterparty=self.matter.client_party)
        self.assertEqual(self.read()["events"], [])
        PotentialMatter.objects.filter(pk=self.mid).update(counterparty=self.matter.counterparty)
        MaterialRecord.objects.filter(pk=self.key).update(state=MaterialRecord.REVOKED)
        view = self.read()
        self.assertTrue(view["stale"])
        self.assertNotIn(self.a, str(view))

    def test_projection_rejects_cross_firm_material_and_malformed_edges(self):
        from apps.practice.models import MatterRelations
        self.write(self.read())
        MatterRelations.objects.filter(matter_id=self.mid).update(events=[{"payer": "counterparty"}])
        self.assertTrue(self.read()["stale"])
        firm = User.objects.exclude(firm=self.matter.firm).first().firm
        MaterialRecord.objects.filter(pk=self.key).update(firm=firm)
        self.assertNotIn(self.a, str(self.read()))
