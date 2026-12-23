from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from apps.accounts.models import AuditEvent, Team
from apps.practice.models import (
    ArchiveRecord,
    CaseCard,
    CaseCardAdoption,
    MatterStanding,
    PotentialMatter,
    ReviewEvent,
    WorkTask,
)
from tests.integration import test_m2_materials as m2_support

FIXTURES = m2_support.FIXTURES

User = get_user_model()


class M6CardTests(TestCase):
    def setUp(self):
        self.host = m2_support.M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()
        self.old_id, self.assistant = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")
        self.reviewer = self.host.auth("demo-reviewer")
        self.other = self.host.auth("demo-other-lawyer")
        self.admin = self.host.auth("demo-admin")
        self.colleague = User.objects.get(username="demo-other-colleague")

    def lock_archive(self, matter_id):
        standing, _created = MatterStanding.objects.get_or_create(matter_id=matter_id)
        standing.closed = True
        standing.archive_locked = True
        standing.outcome = MatterStanding.OUTCOME_SETTLED
        standing.save()
        ArchiveRecord.objects.create(
            matter_id=matter_id,
            catalog=[{"id": 1, "original_name": "inspection-signed.txt", "version_number": 1}],
            summary="已归档",
            status=ArchiveRecord.APPROVED,
            locked=True,
        )

    def prepare_old_card_source(self):
        uploaded = self.host.upload(
            self.assistant,
            self.old_id,
            "inspection-signed.txt",
            (FIXTURES / "inspection-signed.txt").read_bytes(),
            "request-m6-signed",
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        call_command("run_worker", "--once")
        issue = self.client.post(
            f"/api/v1/matters/{self.old_id}/issues/",
            data={"title": "检验报告是否对应批次"},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(issue.status_code, 201, issue.content)
        self.lock_archive(self.old_id)

    def pending_card(self, **fields):
        created = self.client.post(
            f"/api/v1/matters/{self.old_id}/cards/",
            data={"issue_title": "检验报告对应批次", **fields},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(created.status_code, 201, created.content)
        submitted = self.client.post(
            f"/api/v1/cards/{created.json()['id']}/submit/",
            data={"record_version": created.json()["record_version"]},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        return submitted.json()

    def publish_card(self, **fields):
        return self.approve_card(self.pending_card(**fields))

    def approve_card(self, pending, expected=200):
        other_team = Team.objects.get(slug="other")
        published = self.client.post(
            f"/api/v1/cards/{pending['id']}/review/",
            data={
                "record_version": pending["record_version"],
                "reuse_allowed": True,
                "identity_checked": True,
                "deidentified": True,
                "visible_team_id": other_team.id,
                "purpose": "类案对照",
                "valid_until": (timezone.localdate() + timedelta(days=90)).isoformat(),
            },
            content_type="application/json",
            **self.reviewer,
        )
        self.assertEqual(published.status_code, expected, published.content)
        return published.json()

    def file_other_matter(self, evidence=None):
        created = self.client.post(
            "/api/v1/matters/",
            data={
                "client_party": "新案客户",
                "counterparty": "新案买方",
                "related_parties": "",
                "matter_type": "货款争议",
                "urgent_date": timezone.localdate().isoformat(),
            },
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(created.status_code, 201, created.content)
        matter_id = created.json()["id"]
        review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.CONFLICT)
        cleared = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.reviewer,
        )
        self.assertEqual(cleared.status_code, 200, cleared.content)
        interviewed = self.client.post(
            f"/api/v1/matters/{matter_id}/interview/",
            data={"notes": "新案只有报告截图。"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(interviewed.status_code, 200, interviewed.content)
        engaged = self.client.post(
            f"/api/v1/matters/{matter_id}/engagement/",
            data={
                "scope": "质量扣款",
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(engaged.status_code, 200, engaged.content)
        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": self.colleague.id},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        decided = self.client.post(
            f"/api/v1/reviews/{submitted.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.host.auth("demo-other-colleague"),
        )
        self.assertEqual(decided.status_code, 200, decided.content)
        screenshot = self.host.upload(
            self.other,
            matter_id,
            "inspection-screenshot.txt",
            evidence or "虚构样本。\n检验报告截图\n签署页：未见\n批次号：未写明\n样品编号：无法对应送货单\n".encode(),
            "request-m6-screenshot",
        )
        self.assertEqual(screenshot.status_code, 201, screenshot.content)
        call_command("run_worker", "--once")
        return matter_id

    def test_archive_without_publish_stays_closed_to_other_team(self):
        self.prepare_old_card_source()
        archives = self.client.get("/api/v1/archives/", **self.lawyer)
        self.assertEqual(archives.status_code, 200, archives.content)
        self.assertTrue(any(item["matter_id"] == self.old_id for item in archives.json()["results"]))
        hidden_archives = self.client.get("/api/v1/archives/", **self.other)
        self.assertEqual(hidden_archives.json()["results"], [])
        new_id = self.file_other_matter()
        analogous = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            data={"issue_title": "检验报告对应批次"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(analogous.status_code, 200, analogous.content)
        self.assertEqual(analogous.json()["results"], [])
        self.assertEqual(analogous.json()["detail"], "在当前获准范围内未找到可比案例")
        old = self.client.get(f"/api/v1/matters/{self.old_id}/", **self.other)
        self.assertEqual(old.status_code, 404, old.content)
        self.assertEqual(old.json()["detail"], "没有可查看的记录")
        self.assertNotIn("示例客户", analogous.content.decode())

    def test_second_lawyer_sees_card_differences_but_not_old_file(self):
        self.prepare_old_card_source()
        card = self.publish_card()
        self.assertNotIn("示例客户", str(card))
        self.assertNotIn("matter_id", self.client.get(f"/api/v1/cards/{card['id']}/", **self.other).json())
        new_id = self.file_other_matter()
        analogous = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            data={"issue_title": "检验报告对应批次"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(analogous.status_code, 200, analogous.content)
        self.assertEqual(len(analogous.json()["results"]), 1)
        match = analogous.json()["results"][0]
        blob = " ".join(match["differences"])
        self.assertIn("签署页", blob)
        self.assertIn("批次号", blob)
        self.assertIn("不能说明扣款有法律依据", match["cannot_copy"])
        self.assertTrue(match["counterexamples"])
        self.assertIn("未知项不算相同", " ".join(match["differences"]))
        self.assertNotIn("示例客户", analogous.content.decode())
        self.assertNotIn("inspection-signed.txt", analogous.content.decode())
        opened = self.client.get(f"/api/v1/matters/{self.old_id}/", **self.other)
        self.assertEqual(opened.status_code, 404)
        original = self.client.get(f"/api/v1/materials/{MaterialStandingSafe(self.old_id)}/original/", **self.other)
        self.assertEqual(original.status_code, 404)
        adopted = self.client.post(
            f"/api/v1/cards/{card['id']}/adopt/",
            data={"matter_id": new_id, "card_version": card["version"], "question": "能否提供完整报告及附件？"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(adopted.status_code, 201, adopted.content)
        self.assertEqual(adopted.json()["card_version"], card["version"])
        self.assertTrue(
            WorkTask.objects.filter(matter_id=new_id, kind=WorkTask.CARD_FOLLOWUP, title="能否提供完整报告及附件？").exists()
        )
        self.assertEqual(CaseCardAdoption.objects.get(matter_id=new_id).card_version, card["version"])

    def test_withdraw_and_old_case_change_stop_reuse_without_leaking(self):
        self.prepare_old_card_source()
        card = self.publish_card()
        new_id = self.file_other_matter()
        analogous = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(len(analogous.json()["results"]), 1)
        adopted = self.client.post(
            f"/api/v1/cards/{card['id']}/adopt/",
            data={"matter_id": new_id, "card_version": card["version"], "question": "报告中的样品编号如何对应到送货单？"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(adopted.status_code, 201, adopted.content)
        opened = self.client.get(f"/api/v1/cards/{card['id']}/", **self.other)
        self.assertEqual(opened.json()["version"], card["version"])
        withdrawn = self.client.post(
            f"/api/v1/cards/{card['id']}/withdraw/",
            data={"record_version": CaseCard.objects.get(pk=card["id"]).record_version},
            content_type="application/json",
            **self.reviewer,
        )
        self.assertEqual(withdrawn.status_code, 200, withdrawn.content)
        again = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(again.json()["results"], [])
        hidden = self.client.get(f"/api/v1/cards/{card['id']}/", **self.other)
        self.assertEqual(hidden.status_code, 404, hidden.content)
        reminder = WorkTask.objects.get(matter_id=new_id, kind=WorkTask.CARD_REVIEW)
        self.assertEqual(reminder.title, "类案对照需复核")
        self.assertNotIn("示例客户", reminder.title)
        workbench = self.client.get("/api/v1/workbench/", **self.other)
        titles = [item["title"] for item in workbench.json()["pending_check"]]
        self.assertIn("类案对照需复核", titles)
        followups = workbench.json()["followups"]["items"]
        entry = next(item for item in followups if item["matter_id"] == new_id)
        self.assertIn("card_review", entry["reasons"])
        self.assertNotIn("card_question", entry["reasons"])
        self.assertNotIn("样品编号", str(followups))
        self.assertNotIn("示例客户", workbench.content.decode())

        card2 = self.publish_card()
        self.client.post(
            f"/api/v1/cards/{card2['id']}/adopt/",
            data={"matter_id": new_id, "card_version": card2["version"], "question": "能否提供完整报告及附件？"},
            content_type="application/json",
            **self.other,
        )
        changed = self.client.post(
            f"/api/v1/matters/{self.old_id}/cards/recheck/",
            data={"reason": "judgment_changed"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(changed.status_code, 200, changed.content)
        stopped = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(stopped.json()["results"], [])
        summaries = " ".join(AuditEvent.objects.values_list("summary", flat=True))
        self.assertNotIn("示例客户", summaries)
        self.assertNotIn("新案客户", summaries)
        admin = self.client.get("/api/v1/archives/", **self.admin)
        self.assertEqual(admin.json()["results"], [])

        card3 = self.publish_card()
        withdrawn_auth = self.client.post(
            f"/api/v1/matters/{self.old_id}/cards/recheck/",
            data={"reason": "authorization_withdrawn"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(withdrawn_auth.status_code, 200, withdrawn_auth.content)
        stopped_auth = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(stopped_auth.json()["results"], [])
        hidden_after_auth = self.client.get(f"/api/v1/cards/{card3['id']}/", **self.other)
        self.assertEqual(hidden_after_auth.status_code, 404, hidden_after_auth.content)

    def test_publish_requires_review_checks_and_blocks_identity_leaks(self):
        self.prepare_old_card_source()
        created = self.client.post(
            f"/api/v1/matters/{self.old_id}/cards/",
            data={"issue_title": "检验报告对应批次", "background": "示例客户的检验经过"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(created.status_code, 201, created.content)
        leaked = self.client.post(
            f"/api/v1/cards/{created.json()['id']}/submit/",
            data={"record_version": created.json()["record_version"]},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(leaked.status_code, 400, leaked.content)
        clean = self.client.post(
            f"/api/v1/matters/{self.old_id}/cards/",
            data={"issue_title": "检验报告对应批次", "lawyer_review": "先核样品编号，再对送货单。"},
            content_type="application/json",
            **self.lawyer,
        )
        submitted = self.client.post(
            f"/api/v1/cards/{clean.json()['id']}/submit/",
            data={"record_version": clean.json()["record_version"], "lawyer_review": "先核样品编号，再对送货单。"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        lawyer_publish = self.client.post(
            f"/api/v1/cards/{clean.json()['id']}/review/",
            data={
                "record_version": submitted.json()["record_version"],
                "reuse_allowed": True,
                "identity_checked": True,
                "deidentified": True,
                "visible_team_id": Team.objects.get(slug="other").id,
                "purpose": "类案对照",
                "valid_until": (timezone.localdate() + timedelta(days=90)).isoformat(),
            },
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(lawyer_publish.status_code, 403, lawyer_publish.content)
        unchecked = self.client.post(
            f"/api/v1/cards/{clean.json()['id']}/review/",
            data={
                "record_version": submitted.json()["record_version"],
                "reuse_allowed": False,
                "identity_checked": True,
                "deidentified": True,
                "visible_team_id": Team.objects.get(slug="other").id,
                "purpose": "类案对照",
                "valid_until": (timezone.localdate() + timedelta(days=90)).isoformat(),
            },
            content_type="application/json",
            **self.reviewer,
        )
        self.assertEqual(unchecked.status_code, 400, unchecked.content)
        reviewer_card = self.client.get(f"/api/v1/cards/{clean.json()['id']}/", **self.reviewer)
        self.assertEqual(reviewer_card.status_code, 200, reviewer_card.content)
        self.assertIn("teams", reviewer_card.json())
        opened = self.client.get(f"/api/v1/matters/{self.old_id}/", **self.reviewer)
        self.assertEqual(opened.status_code, 404, opened.content)
        expired = self.client.post(
            f"/api/v1/cards/{clean.json()['id']}/review/",
            data={
                "record_version": submitted.json()["record_version"],
                "reuse_allowed": True,
                "identity_checked": True,
                "deidentified": True,
                "visible_team_id": Team.objects.get(slug="other").id,
                "purpose": "类案对照",
                "valid_until": "2020-01-01",
            },
            content_type="application/json",
            **self.reviewer,
        )
        self.assertEqual(expired.status_code, 200, expired.content)
        new_id = self.file_other_matter()
        analogous = self.client.post(
            f"/api/v1/matters/{new_id}/analogous/",
            data={"issue_title": "检验报告对应批次"},
            content_type="application/json",
            **self.other,
        )
        self.assertEqual(analogous.json()["results"], [])
        self.assertEqual(analogous.json()["detail"], "在当前获准范围内未找到可比案例")
        admin_card = self.client.get(f"/api/v1/cards/{clean.json()['id']}/", **self.admin)
        self.assertEqual(admin_card.status_code, 404, admin_card.content)

    def search(self, mid, **criteria):
        response = self.client.post(f"/api/v1/matters/{mid}/analogous/", criteria,
                                    content_type="application/json", **self.other)
        self.assertEqual(response.status_code, 200)
        return response.json()["results"]

    def flag_change(self, reason):
        response = self.client.post(f"/api/v1/matters/{self.old_id}/cards/recheck/", {"reason": reason},
                                    content_type="application/json", **self.lawyer)
        self.assertEqual(response.status_code, 200)

    def test_withdrawn_counterexample_disappears_from_other_cards(self):
        self.prepare_old_card_source()
        mid = self.file_other_matter()
        first = self.publish_card(title="对照卡甲")
        second = self.publish_card(title="对照卡乙", approaches_and_result="请求未获支持")
        self.assertIn("对照卡乙", str(self.search(mid)[0]["counterexamples"]))
        response = self.client.post(f"/api/v1/cards/{second['id']}/withdraw/",
                                    {"record_version": second["record_version"]},
                                    content_type="application/json", **self.reviewer)
        self.assertEqual(response.status_code, 200)
        matches = self.search(mid)
        self.assertEqual([row["id"] for row in matches], [first["id"]])
        self.assertNotIn("对照卡乙", str(matches))

    def test_recheck_invalidates_pending_review(self):
        self.prepare_old_card_source()
        pending = self.pending_card()
        self.flag_change("authorization_withdrawn")
        self.approve_card(pending, expected=409)
        current = CaseCard.objects.get(pk=pending["id"])
        self.assertEqual(current.status, CaseCard.NEEDS_REVIEW)
        self.assertFalse(current.reuse_allowed)
        self.assertEqual(self.search(self.file_other_matter()), [])

    def test_unrelated_card_does_not_supply_its_own_issue(self):
        self.prepare_old_card_source()
        mid = self.file_other_matter()
        self.publish_card(issue_title="租赁合同解除", title="租赁解除")
        self.assertEqual(self.search(mid), [])
        self.assertEqual(self.search(mid, issue_title="检验报告对应批次"), [])
        self.publish_card(procedure_stage="unknown")
        matches = self.search(mid, procedure_stage="unknown")
        self.assertEqual(len(matches), 1)
        self.assertNotIn("对照争点相同。", matches[0]["similarities"])
        self.assertNotIn("两案程序阶段相同。", matches[0]["similarities"])
        self.client.post(f"/api/v1/matters/{mid}/issues/", {"title": "检验报告是否对应批次"},
                         content_type="application/json", **self.other)
        self.assertIn("对照争点相同。", self.search(mid)[0]["similarities"])

    def test_supplement_replaces_screenshot_assumptions(self):
        self.prepare_old_card_source()
        self.publish_card()
        mid = self.file_other_matter()
        self.assertIn("批次号", str(self.search(mid)[0]["differences"]))
        r = self.host.upload(self.other, mid, "signed.txt", (FIXTURES / "inspection-signed.txt").read_bytes(),
                             "request-m6-supplement")
        self.assertEqual(r.status_code, 201)
        call_command("run_worker", "--once")
        result = self.search(mid)[0]
        self.assertEqual(result["comparison_basis"]["evidence"], "签署版")
        self.assertNotIn("签署页", str(result["differences"]))
        self.assertNotIn("批次号尚未核实", str(result["differences"]))

    def test_unknown_evidence_is_not_a_screenshot(self):
        self.prepare_old_card_source()
        self.publish_card()
        mid = self.file_other_matter(evidence="送货单和运费清单。".encode())
        self.assertEqual(self.search(mid), [])
        result = self.search(mid, issue_title="检验报告对应批次")[0]
        self.assertEqual(result["comparison_basis"]["evidence"], "待核")
        self.assertNotIn("截图", str(result["differences"]))
        self.assertNotIn("两案都涉及检验记录或批次核对。", result["similarities"])

    def test_negative_evidence_is_not_signed(self):
        receipt = self.host.upload(self.assistant, self.old_id, "memo.txt",
                                   "检验报告草稿，未取得签署版，样品编号与送货单对应关系不明。".encode(),
                                   "request-m6-unsigned")
        self.assertEqual(receipt.status_code, 201)
        call_command("run_worker", "--once")
        self.lock_archive(self.old_id)
        facts = self.pending_card()["facts_and_evidence"]
        self.assertNotIn("签署版", facts)
        self.assertNotIn("已写明", facts)
        self.assertIn("待核", facts)

    def test_identity_checks_cover_metadata_and_questions(self):
        self.prepare_old_card_source()
        for field in ("jurisdiction", "rule_version", "stance", "procedure_stage", "suggested_questions"):
            with self.subTest(field=field):
                value = ["示例客户"] if field == "suggested_questions" else "示例客户"
                draft = self.client.post(f"/api/v1/matters/{self.old_id}/cards/", {field: value},
                                         content_type="application/json", **self.lawyer).json()
                response = self.client.post(f"/api/v1/cards/{draft['id']}/submit/",
                                            {"record_version": draft["record_version"]},
                                            content_type="application/json", **self.lawyer)
                self.assertEqual(response.status_code, 400)

    def test_adoption_requires_seen_version_and_retries_reuse_task(self):
        self.prepare_old_card_source()
        card = self.publish_card()
        mid = self.file_other_matter()
        seen = self.search(mid)[0]
        self.flag_change("judgment_changed")
        current = CaseCard.objects.get(pk=card["id"])
        submitted = self.client.post(f"/api/v1/cards/{current.pk}/submit/", {
            "record_version": current.record_version, "approaches_and_result": "已改判",
        }, content_type="application/json", **self.lawyer)
        latest = self.approve_card(submitted.json())
        self.assertGreater(latest["version"], seen["version"])

        def adopt(**extra):
            return self.client.post(f"/api/v1/cards/{current.pk}/adopt/", {
                "matter_id": mid, "question": seen["suggested_questions"][0], **extra,
            }, content_type="application/json", **self.other)

        self.assertEqual(adopt().status_code, 409)
        self.assertEqual(adopt(card_version=seen["version"]).status_code, 409)
        self.assertFalse(CaseCardAdoption.objects.filter(matter_id=mid).exists())
        first = adopt(card_version=latest["version"])
        again = adopt(card_version=latest["version"])
        self.assertEqual((first.status_code, again.status_code), (201, 200))
        self.assertEqual(first.json()["task_id"], again.json()["task_id"])
        self.assertEqual(CaseCardAdoption.objects.get(matter_id=mid).card_version, latest["version"])
        self.assertEqual(WorkTask.objects.filter(matter_id=mid, kind=WorkTask.CARD_FOLLOWUP).count(), 1)


def MaterialStandingSafe(matter_id):
    from apps.practice.models import MaterialRecord

    material = MaterialRecord.objects.filter(matter_id=matter_id, original_name="inspection-signed.txt").first()
    return 0 if material is None else material.id


class M6ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.host = M6CardTests(methodName="test_archive_without_publish_stays_closed_to_other_team")
        self.host.client = self.client
        self.host.setUp()
        self.host.prepare_old_card_source()
        self.mid = self.host.file_other_matter()
        self.card = self.host.publish_card()

    def race(self, other):
        barrier = Barrier(2, timeout=10)

        def send(action):
            try:
                client = Client()
                barrier.wait()
                return action(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return tuple(pool.map(send, (self.adopt, other)))

    def adopt(self, client):
        return client.post(f"/api/v1/cards/{self.card['id']}/adopt/", {
            "matter_id": self.mid, "card_version": self.card["version"],
            "question": self.card["suggested_questions"][0],
        }, content_type="application/json", **self.host.other)

    def test_simultaneous_adoptions_create_one_task(self):
        first, second = self.race(self.adopt)
        self.assertCountEqual([first.status_code, second.status_code], [200, 201])
        self.assertEqual(first.json()["task_id"], second.json()["task_id"])
        self.assertEqual(CaseCardAdoption.objects.filter(matter_id=self.mid).count(), 1)
        self.assertEqual(WorkTask.objects.filter(matter_id=self.mid, kind=WorkTask.CARD_FOLLOWUP).count(), 1)

    def test_adoption_racing_with_withdrawal_is_refused_or_flagged(self):
        def withdraw(client):
            return client.post(f"/api/v1/cards/{self.card['id']}/withdraw/", {
                "record_version": self.card["record_version"],
            }, content_type="application/json", **self.host.reviewer)

        adopted, withdrawn = self.race(withdraw)
        self.assertEqual(withdrawn.status_code, 200)
        self.assertIn(adopted.status_code, [201, 404])
        self.assertEqual(self.host.search(self.mid), [])
        tasks = WorkTask.objects.filter(matter_id=self.mid)
        for kind in (WorkTask.CARD_REVIEW, WorkTask.CARD_FOLLOWUP):
            self.assertEqual(tasks.filter(kind=kind).count(), int(adopted.status_code == 201))
