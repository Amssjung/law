import hashlib
import json
import shutil
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import psycopg
from psycopg import sql

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Device, LawFirm, Team
from apps.accounts.roles import ADMIN
from apps.core import backup
from apps.core.backup import create_backup, restore_backup
from apps.practice.models import CaseCard, MaterialRecord, ParseJob, PerformanceObligation
from apps.practice.worker import recover_expired

User = get_user_model()
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "synthetic"


def material_host(testcase):
    from tests.integration.test_m2_materials import M2MaterialTests

    host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
    host.client = testcase.client
    host.setUp()
    return host


class M7InitializationTests(TestCase):
    def test_first_admin_can_create_team_without_demo_users(self):
        args = ["init_firm", "--name", "测试律所", "--slug", "pilot", "--admin", "first-admin", "--password-stdin"]
        with patch("sys.stdin", StringIO("short\n")), self.assertRaises(CommandError):
            call_command(*args)
        self.assertFalse(LawFirm.objects.exists())
        with patch("sys.stdin", StringIO("synthetic-admin-only-207!\n")):
            call_command(*args)
        admin = User.objects.get()
        self.assertFalse(admin.is_superuser)
        self.assertTrue(admin.groups.filter(name=ADMIN).exists())
        with self.assertRaises(CommandError):
            call_command(*args)
        self.assertTrue(self.client.login(username=admin.username, password="synthetic-admin-only-207!"))
        data = {"name": "承办团队", "slug": "lead"}
        self.assertEqual(self.client.post("/manage/teams/create/", data).status_code, 302)
        self.assertEqual(self.client.post("/manage/teams/create/", data).status_code, 400)
        self.assertEqual(Team.objects.get().firm, admin.firm)


class M7ManageTests(TestCase):
    def setUp(self):
        call_command("seed_demo")
        self.admin = User.objects.get(username="demo-admin")
        self.admin.set_password("local-test-password")
        self.admin.save(update_fields=["password"])
        self.lawyer = User.objects.get(username="demo-lawyer")
        self.lawyer.set_password("local-test-password")
        self.lawyer.save(update_fields=["password"])

    def test_disabled_administrator_cannot_replace_last_active_admin(self):
        self.lawyer.groups.add(self.admin.groups.get(name=ADMIN))
        self.client.force_login(self.admin)
        self.client.post(f"/manage/members/{self.lawyer.id}/", {"action": "disable"})
        data = {"role": ADMIN, "action": "remove", "user_id": self.admin.id}
        response = self.client.post("/manage/roles/change/", data)
        self.assertContains(response, "至少保留一名启用的管理员", status_code=400)
        self.assertTrue(self.admin.groups.filter(name=ADMIN).exists())

    def test_admin_registers_and_disables_member_without_reading_files(self):
        self.client.force_login(self.admin)
        created = self.client.post(
            "/manage/members/create/",
            {
                "username": "pilot-lawyer",
                "display_name": "试点律师",
                "password": "local-test-password",
                "role": "承办律师",
            },
        )
        self.assertEqual(created.status_code, 302, created.content)
        member = User.objects.get(username="pilot-lawyer")
        self.assertTrue(member.is_active)
        home = self.client.get("/manage/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "最近备份")
        self.assertNotContains(home, "示例客户")
        disabled = self.client.post(f"/manage/members/{member.id}/", {"action": "disable"})
        self.assertEqual(disabled.status_code, 302)
        member.refresh_from_db()
        self.assertFalse(member.is_active)
        matter = self.client.get("/api/v1/matters/")
        self.assertIn(matter.status_code, {401, 403})

    def test_disabled_account_cannot_reuse_old_session(self):
        Device.objects.create(
            firm=self.lawyer.firm,
            user=self.lawyer,
            label="desk",
            device_key="device-demo-lawyer",
        )
        login = self.client.post(
            "/api/v1/auth/login/",
            data={"username": "demo-lawyer", "password": "local-test-password", "device_key": "device-demo-lawyer"},
            content_type="application/json",
            HTTP_X_CLIENT_VERSION="0.1.0",
        )
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        self.lawyer.is_active = False
        self.lawyer.save(update_fields=["is_active"])
        blocked = self.client.get(
            "/api/v1/workbench/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_CLIENT_VERSION="0.1.0",
        )
        self.assertEqual(blocked.status_code, 401)
        self.assertIn("设备已停用或会话无效", blocked.content.decode())

    def test_admin_cannot_open_case_files(self):
        host = material_host(self)
        matter_id, _assistant = host.filed_matter()
        admin_headers = host.auth("demo-admin")
        hidden = self.client.get(f"/api/v1/matters/{matter_id}/", **admin_headers)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(hidden.json()["detail"], "没有可查看的记录")


@contextmanager
def isolated_restore(source):
    """Copy the backup to a separate root and restore into a fresh disposable database."""
    original = connections["default"]
    name = f"test_{uuid.uuid4().hex}_restore"
    params = {**original.get_connection_params(), "dbname": "postgres"}
    with tempfile.TemporaryDirectory(prefix="law-drill-") as folder, psycopg.connect(**params, autocommit=True) as admin:
        copied = shutil.copytree(source, Path(folder) / "transfer")
        root = Path(folder) / "private"
        root.mkdir()
        target = original.copy(alias="default")
        target.settings_dict["NAME"] = name
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        try:
            connections["default"] = target
            with override_settings(PRIVATE_MEDIA_ROOT=root):
                restore_backup(copied)
                yield target, root
        finally:
            connections["default"] = original
            target.close()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


class M7PrivacyTests(TransactionTestCase):
    def test_hearing_markers_in_full_restored_backup(self):
        from tests.integration.test_m4_hearing import M4HearingTests, reset_live_sessions

        scenario = M4HearingTests(methodName="test_six_permission_modes")
        scenario.client = self.client
        scenario.setUp()
        self.addCleanup(reset_live_sessions)
        scenario.test_six_permission_modes()
        scenario.test_device_allowed_but_transfer_forbidden_creates_no_stream()
        forbidden = [b"M4MARK-" + mode for mode in (b"DEVICE-OFF", b"COURT-ONLY", b"NO-FILE", b"NO-TRANSFER")]
        forbidden += [hashlib.sha256(value).hexdigest().encode() for value in forbidden]
        saved = create_backup("m7-privacy")
        with isolated_restore(saved) as (database, root):
            # Scan decoded rows, since byte searches in a compressed pg_dump give false negatives.
            positive = False
            with database.cursor() as cursor:
                for table in database.introspection.table_names():
                    cursor.execute(sql.SQL("SELECT row_to_json(t)::text FROM {} t").format(sql.Identifier(table)))
                    for (text,) in cursor:
                        positive |= "M4MARK-TEXT-KEEP" in text
                        self.assertFalse(any(marker in text.encode() for marker in forbidden), table)
            self.assertTrue(positive, "保留模式的阳性对照缺失")
            for directory in (saved, root):
                for path in directory.rglob("*"):
                    if path.is_file():
                        content = path.read_bytes()
                        self.assertFalse(any(marker in content for marker in forbidden))


class M7BackupTests(TransactionTestCase):
    def setUp(self):
        self.backup_root = tempfile.TemporaryDirectory(prefix="law-m7-backup-")
        # 恢复会留下待复核标记。每例使用独立材料根，避免改变后续案件的检索权限。
        media = self.enterContext(tempfile.TemporaryDirectory(prefix="law-m7-media-"))
        self.override = override_settings(BACKUP_ROOT=Path(self.backup_root.name), PRIVATE_MEDIA_ROOT=Path(media))
        self.override.enable()
        self.host = material_host(self)

    def tearDown(self):
        self.override.disable()
        self.backup_root.cleanup()

    def test_restore_keeps_hashes_writeoff_and_withdrawn_card(self):
        matter_id, assistant = self.host.filed_matter()
        uploaded = self.host.upload(
            assistant,
            matter_id,
            "contract.txt",
            (FIXTURES / "contract.txt").read_bytes(),
            "request-m7-contract",
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        call_command("run_worker", "--once")
        material = MaterialRecord.objects.get(matter_id=matter_id, original_name="contract.txt")
        lawyer = User.objects.get(username="demo-lawyer")
        obligation = PerformanceObligation.objects.create(
            matter_id=matter_id,
            label="首期",
            amount="300000.00",
            status=PerformanceObligation.WRITTEN_OFF,
            voucher_material=material,
            written_off_by=lawyer,
            written_off_at=timezone.now(),
        )
        card = CaseCard.objects.create(
            firm_id=lawyer.firm_id,
            matter_id=matter_id,
            issue_title="检验报告对应批次",
            title="质量扣款核对方法",
            status=CaseCard.WITHDRAWN,
            created_by=lawyer,
        )
        backup_dir = create_backup("m7-drill")
        material_path = Path(material.storage_name)
        from django.conf import settings

        stored = Path(settings.PRIVATE_MEDIA_ROOT) / material.storage_name
        stored.write_bytes(b"tampered")
        card.status = CaseCard.PUBLISHED
        card.save(update_fields=["status"])
        obligation.status = PerformanceObligation.OPEN
        obligation.save(update_fields=["status"])
        from apps.accounts.models import AuditEvent
        from apps.practice.cards import review_card
        from apps.practice.fulfillment import write_off

        start = time.monotonic()
        with isolated_restore(backup_dir) as (_, root):
            print(f"独立副本复制及空库恢复耗时 {time.monotonic() - start:.2f} 秒")
            self.assertEqual(CaseCard.objects.get(pk=card.pk).status, CaseCard.WITHDRAWN)
            recovered = PerformanceObligation.objects.get(pk=obligation.pk)
            self.assertEqual(recovered.status, PerformanceObligation.WRITTEN_OFF)
            self.assertEqual(recovered.voucher_material_id, material.pk)
            self.assertEqual(recovered.written_off_by_id, lawyer.pk)
            self.assertEqual(hashlib.sha256((root / material_path).read_bytes()).hexdigest(), material.sha256)
            reviewer = User.objects.get(username="demo-reviewer")
            self.assertEqual(review_card(reviewer, card.pk, {"record_version": card.record_version})[0], 409)
            self.assertEqual(CaseCard.objects.get(pk=card.pk).status, CaseCard.WITHDRAWN)
            audits = AuditEvent.objects.filter(action="performance.writeoff").count()
            self.assertEqual(write_off(lawyer, recovered.pk, {"record_version": recovered.record_version})[0], 200)
            self.assertEqual(AuditEvent.objects.filter(action="performance.writeoff").count(), audits)
            original_version = recovered.record_version
            recovered.refresh_from_db()
            self.assertEqual(recovered.record_version, original_version)
            self.assertEqual(recovered.status, PerformanceObligation.WRITTEN_OFF)
        self.assertEqual(stored.read_bytes(), b"tampered")
        self.assertEqual(CaseCard.objects.get(pk=card.pk).status, CaseCard.PUBLISHED)
        restore_backup(backup_dir)
        material.refresh_from_db()
        card.refresh_from_db()
        obligation.refresh_from_db()
        self.assertEqual(card.status, CaseCard.WITHDRAWN)
        self.assertEqual(obligation.status, PerformanceObligation.WRITTEN_OFF)
        self.assertEqual(PerformanceObligation.objects.filter(status=PerformanceObligation.WRITTEN_OFF).count(), 1)
        restored = Path(settings.PRIVATE_MEDIA_ROOT) / material.storage_name
        self.assertEqual(restored.read_bytes(), (FIXTURES / "contract.txt").read_bytes())
        self.assertEqual(material.sha256, uploaded.json()["sha256"])
        self.assertTrue(material_path)

    def test_expired_parse_job_returns_to_queue(self):
        matter_id, assistant = self.host.filed_matter()
        uploaded = self.host.upload(
            assistant,
            matter_id,
            "contract.txt",
            (FIXTURES / "contract.txt").read_bytes(),
            "request-m7-recover",
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        job = ParseJob.objects.get(material_id=uploaded.json()["id"])
        job.status = ParseJob.RUNNING
        job.claimed_at = timezone.now() - timedelta(minutes=20)
        job.claimed_by = "stopped-worker"
        job.save(update_fields=["status", "claimed_at", "claimed_by"])
        recovered = recover_expired()
        self.assertEqual(recovered, 1)
        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.PENDING)
        call_command("run_worker", "--once")
        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.DONE)
        self.assertEqual(MaterialRecord.objects.filter(matter_id=matter_id, original_name="contract.txt").count(), 1)

    def test_model_off_keeps_manual_handling(self):
        from django.test import override_settings

        matter_id, assistant = self.host.filed_matter()
        with override_settings(MODEL_BACKEND="off"):
            capability = self.client.get("/api/v1/agent/capability/", **assistant)
        self.assertEqual(capability.status_code, 200, capability.content)
        self.assertFalse(any(item["enabled"] for item in capability.json()["purposes"]))
        opened = self.client.get(f"/api/v1/matters/{matter_id}/", **assistant)
        self.assertEqual(opened.status_code, 200, opened.content)

    def test_missing_media_and_corrupt_dump_leave_original_untouched(self):
        from django.conf import settings

        matter_id, assistant = self.host.filed_matter()
        response = self.host.upload(
            assistant, matter_id, "contract.txt", (FIXTURES / "contract.txt").read_bytes(), "request-m7-damage",
        )
        material = MaterialRecord.objects.get(pk=response.json()["id"])
        original = Path(settings.PRIVATE_MEDIA_ROOT) / material.storage_name
        saved = create_backup()
        original.write_bytes(b"current")
        (saved / "private" / material.storage_name).unlink()
        with self.assertRaises(backup.BackupError), patch.object(backup, "_run_pg_restore") as restore:
            restore_backup(saved)
        restore.assert_not_called()
        self.assertEqual(original.read_bytes(), b"current")
        (saved / "database.dump").write_bytes(b"incomplete")
        with self.assertRaisesRegex(backup.BackupError, "数据库文件摘要"):
            restore_backup(saved)
        self.assertEqual(original.read_bytes(), b"current")
        with self.assertRaises(backup.BackupError):
            create_backup()
        marker = json.loads((Path(settings.BACKUP_ROOT) / "latest.json").read_text())
        self.assertEqual(marker["path"], saved.name)

    def test_business_mismatch_rejected_before_switch(self):
        saved = create_backup()
        manifest_path = saved / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["audit_count"] += 1
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        User.objects.filter(username="demo-lawyer").update(display_name="现有记录")
        with self.assertRaisesRegex(backup.BackupError, "业务记录"):
            restore_backup(saved)
        self.assertTrue(User.objects.filter(display_name="现有记录").exists())

    def test_interrupted_switch_rolls_back_database_and_media(self):
        from django.conf import settings

        saved = create_backup()
        User.objects.filter(username="demo-lawyer").update(display_name="原记录")
        directory = Path(settings.PRIVATE_MEDIA_ROOT) / "materials"
        directory.mkdir(exist_ok=True)
        marker = directory / "keep"
        marker.write_bytes(b"keep")
        rename = Path.rename

        def interrupt(path, target):
            if path.parent.name.startswith(".restore-") and target == directory:
                raise OSError("模拟目录切换失败")
            return rename(path, target)

        with patch.object(Path, "rename", interrupt), self.assertRaisesRegex(OSError, "模拟目录"):
            restore_backup(saved)
        self.assertTrue(User.objects.filter(display_name="原记录").exists())
        self.assertEqual(marker.read_bytes(), b"keep")

    def test_backup_snapshot_excludes_concurrent_commit(self):
        dump = backup._run_pg_dump

        def change_account():
            try:
                User.objects.filter(username="demo-lawyer").update(is_active=False)
            finally:
                connections.close_all()

        def during_dump(path, snapshot):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(change_account).result(timeout=10)
            dump(path, snapshot)

        with patch.object(backup, "_run_pg_dump", during_dump):
            saved = create_backup()
        self.assertFalse(User.objects.get(username="demo-lawyer").is_active)
        restore_backup(saved)
        self.assertTrue(User.objects.get(username="demo-lawyer").is_active)

    def test_production_refuses_live_database(self):
        with override_settings(APP_ENV="production"), self.assertRaisesRegex(backup.BackupError, "_restore"):
            restore_backup(Path(self.backup_root.name))


class AdminConcurrencyTests(TransactionTestCase):
    def test_concurrent_role_removals_leave_one_active_admin(self):
        call_command("seed_demo")
        first = User.objects.get(username="demo-admin")
        second = User.objects.get(username="demo-lawyer")
        second.groups.add(first.groups.get(name=ADMIN))
        ready = Barrier(2)

        def remove_self(user):
            try:
                client = Client()
                client.force_login(user)
                ready.wait(timeout=10)
                return client.post("/manage/roles/change/", {
                    "action": "remove", "role": ADMIN, "user_id": user.pk,
                }).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(remove_self, (first, second)))
        self.assertEqual(sorted(results), [302, 400])
        self.assertEqual(User.objects.filter(firm=first.firm, is_active=True, groups__name=ADMIN).count(), 1)
