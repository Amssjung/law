"""R13。用独立连接验证虚构材料重投、撤权和人工核对回执。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, Device
from apps.practice import analysis, materials
from apps.practice.models import AnalysisRun, AuthorizationScope, MaterialRecord, ParseJob
from tests.integration import test_ai8_team, test_m4_hearing
from tests.integration.test_ai2_analysis import Scenario
from tests.integration.test_m7_ops import material_host


def concurrently(*jobs):
    start = Barrier(len(jobs), timeout=15)

    def turn(job):
        try:
            start.wait()
            return job(Client(raise_request_exception=False))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(turn, jobs))


class ImportTests(TransactionTestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()

    def upload(self, request_id, *, data=b"synthetic", previous=None, matter=None, name="note.txt"):
        def send(client):
            body = dict(file=SimpleUploadedFile(name, data), request_id=request_id)
            if previous:
                body["supersedes_id"] = previous
            return client.post(f"/api/v1/matters/{matter or self.mid}/materials/", body, **self.headers)
        return send

    def overlap(self, *jobs):
        # 两份请求都已读完文件，等到即将取案件锁才放行，避免依赖线程调度碰巧重合。
        ready = Barrier(len(jobs), timeout=15)
        lock = materials.lock_for_write

        def wait(matter):
            ready.wait()
            return lock(matter)

        with patch.object(materials, "lock_for_write", side_effect=wait):
            return concurrently(*jobs)

    def assert_single_import(self, replies):
        self.assertEqual(sorted(r.status_code for r in replies), [200, 201])
        self.assertEqual([r.json()["duplicate"] for r in sorted(replies, key=lambda r: r.status_code)], [True, False])
        self.assertEqual(len({r.json()["id"] for r in replies}), 1)
        self.assertEqual(MaterialRecord.objects.count(), 1)
        self.assertEqual(ParseJob.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="material.import").count(), 1)

    def test_same_request_cannot_double_write_or_error(self):
        job = self.upload("same-request")
        self.assert_single_import(self.overlap(job, job))

    def test_different_requests_same_bytes(self):
        self.assert_single_import(self.overlap(self.upload("import-a"), self.upload("import-b")))

    def test_same_request_different_bytes_conflict(self):
        jobs = [self.upload("same-request", data=data) for data in (b"first", b"second")]
        replies = self.overlap(*jobs)
        self.assertEqual(sorted(r.status_code for r in replies), [201, 409])
        self.assertEqual(MaterialRecord.objects.count(), 1)
        self.assertEqual(ParseJob.objects.count(), 1)

    def test_replay_after_revision_preserves_original_intent(self):
        parent = self.upload("material-v1")(self.client).json()["id"]
        job = self.upload("material-v2", data=b"version two", previous=parent)
        self.assertEqual(sorted(r.status_code for r in self.overlap(job, job)), [200, 201])
        self.assertEqual(job(self.client).status_code, 200)
        self.assertEqual(self.upload("material-v2", data=b"version two")(self.client).status_code, 409)
        self.assertEqual(MaterialRecord.objects.count(), 2)
        self.assertEqual(ParseJob.objects.count(), 2)

    def test_empty_upload_does_not_require_form_fields(self):
        reply = self.client.generic("POST", f"/api/v1/matters/{self.mid}/materials/", **self.headers)
        self.assertEqual(reply.status_code, 400)
        self.assertFalse(MaterialRecord.objects.exists())

    def test_invalid_parent_is_never_treated_as_new_material(self):
        for previous in ("0", "-1", "one", "²", str(2**63), ["1", "2"]):
            with self.subTest(previous=previous):
                self.assertEqual(self.upload("invalid-parent", previous=previous)(self.client).status_code, 400)
        self.assertFalse(MaterialRecord.objects.exists())

    def test_old_request_cannot_switch_parent_or_content_type(self):
        parent = self.upload("material-parent", data=b"parent")(self.client).json()["id"]
        self.assertEqual(self.upload("initial-request")(self.client).status_code, 201)
        self.assertEqual(self.upload("initial-request", previous=parent)(self.client).status_code, 409)
        self.assertEqual(self.upload("initial-request", name="note.pdf")(self.client).status_code, 409)
        self.assertEqual(MaterialRecord.objects.count(), 2)

    def test_duplicate_content_stays_separate_across_cases(self):
        other, self.headers = self.host.filed_matter()
        jobs = self.upload("first-matter"), self.upload("other-matter", matter=other)
        replies = self.overlap(*jobs)
        self.assertEqual([r.status_code for r in replies], [201, 201])
        records = list(MaterialRecord.objects.all())
        self.assertEqual({r.matter_id for r in records}, {self.mid, other})
        self.assertEqual([materials.read_stored_bytes(r) for r in records], [b"synthetic"] * 2)
        self.assertEqual(ParseJob.objects.count(), 2)

    def test_firm_request_collision_across_cases_is_a_conflict(self):
        other, self.headers = self.host.filed_matter()
        jobs = self.upload("one-firm-id"), self.upload("one-firm-id", matter=other, data=b"other")
        replies = self.overlap(*jobs)
        self.assertEqual(sorted(r.status_code for r in replies), [201, 409])
        self.assertEqual(MaterialRecord.objects.count(), 1)

    def test_revocation_while_waiting_for_case_lock(self):
        lock = materials.lock_for_write

        def revoke(matter):
            AuthorizationScope.objects.filter(matter=matter, user__username="demo-assistant").update(
                revoked_at=timezone.now())
            return lock(matter)

        with patch.object(materials, "lock_for_write", side_effect=revoke):
            self.assertEqual(self.upload("case-revoked")(self.client).status_code, 404)
        self.assertFalse(MaterialRecord.objects.exists() or ParseJob.objects.exists())

    def test_disabled_device_during_retry_must_not_read_existing_receipt(self):
        job = self.upload("device-disabled")
        self.assertEqual(job(self.client).status_code, 201)
        lock = materials.lock_for_write

        def revoke(matter):
            Device.objects.filter(user__username="demo-assistant").update(enabled=False)
            return lock(matter)

        with patch.object(materials, "lock_for_write", side_effect=revoke):
            reply = job(self.client)
        self.assertEqual(reply.status_code, 404)
        self.assertNotIn("id", reply.json())

    def test_transaction_failure_no_success_audit_then_retry_once(self):
        job = self.upload("rollback-then-retry")
        with patch.object(materials, "record_audit", side_effect=RuntimeError("simulated failure")):
            with self.assertRaises(RuntimeError):
                job(self.client)
        self.assertFalse(MaterialRecord.objects.exists() or ParseJob.objects.exists())
        self.assert_single_import([job(self.client), job(self.client)])


class FilingTests(TransactionTestCase):
    def test_replayed_transcript_has_one_filing_and_one_audit(self):
        case = test_m4_hearing.M4HearingTests()
        case.client = self.client
        case.setUp()
        hid, _ = case.open_hearing(allow_filing=True)
        path = f"/api/v1/hearings/{hid}/transcript/"

        def submit(client):
            return client.post(path, dict(request_id="transcript-retry", file=SimpleUploadedFile("note.txt", b"test")),
                               **case.assistant)

        replies = concurrently(submit, submit)
        self.assertEqual([r.status_code for r in replies], [200, 200])
        self.assertEqual(replies[0].json()["transcript"], replies[1].json()["transcript"])
        self.assertEqual(AuditEvent.objects.filter(action="hearing.transcript").count(), 1)
        self.assertFalse(ParseJob.objects.exists())


@override_settings(MODEL_BACKEND="fixture")
class ReviewTests(Scenario, TransactionTestCase):
    def test_conflicting_reviews_race_and_only_winner_can_replay(self):
        self.start["mode"] = "team"
        action = test_ai8_team.TeamTests.review(self)
        report = self.latest()["report"]
        size = len(report["objections"]) + len(report["counterpoints"])
        self.assertGreater(size, 0)

        def submit(choice):
            return lambda client: client.post(self.path, dict(action, positions=[choice] * size),
                                              content_type="application/json", **self.headers)

        jobs = [submit("retain"), submit("supplement")]
        responses = concurrently(*jobs)
        codes = [r.status_code for r in responses]
        self.assertEqual(sorted(codes), [200, 409])
        self.assertTrue(analysis.execute(analysis.claim()))
        self.assertEqual([job(self.client).status_code for job in jobs], codes)
        self.assertEqual(self.latest()["summary"]["positions"], [["retain", "supplement"][codes.index(200)]] * size)
        self.assertEqual(AnalysisRun.objects.count(), 1)
        for action in ("analysis.start", "analysis.review", "analysis.complete"):
            self.assertEqual(AuditEvent.objects.filter(action=action).count(), 1)
