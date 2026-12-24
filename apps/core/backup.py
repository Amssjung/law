"""Backup and restore the firm database together with private files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import psycopg
from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, connections, transaction
from django.db.models import F
from django.utils import timezone
from psycopg import sql

from apps.accounts.models import AuditEvent, Device, DeviceSession, Team, TeamMembership, User
from apps.practice.models import (
    AuthorizationScope,
    CaseCard,
    Hearing,
    HearingPermission,
    LegalEdition,
    DraftReview,
    InquiryEvent,
    ReviewMemory,
    ReviewMemoryUse,
    MaterialRecord,
    ParseJob,
    PerformanceObligation,
    ReviewEvent,
)
from config.version import SERVICE_VERSION


class BackupError(Exception):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_manifest(alias="default") -> dict:
    materials = [
        {
            "id": row.id,
            "sha256": row.sha256,
            "version_number": row.version_number,
            "state": row.state,
            "storage_name": row.storage_name,
        }
        for row in MaterialRecord.objects.using(alias).order_by("id")
    ]
    grants = [
        {
            "matter_id": row.matter_id,
            "user_id": row.user_id,
            "purpose": row.purpose,
            "revoked": row.revoked_at is not None,
        }
        for row in AuthorizationScope.objects.using(alias).order_by("id")
    ]
    cards = [
        {"id": row.id, "status": row.status, "version": row.version, "record_version": row.record_version}
        for row in CaseCard.objects.using(alias).order_by("id")
    ]
    writeoffs = [
        {
            "id": row.id,
            "status": row.status,
            "voucher_material_id": row.voucher_material_id,
        }
        for row in PerformanceObligation.objects.using(alias).order_by("id")
    ]
    jobs = [
        {"id": row.id, "status": row.status, "attempts": row.attempts}
        for row in ParseJob.objects.using(alias).order_by("id")
    ]
    users = [
        {"id": row.id, "username": row.username, "is_active": row.is_active}
        for row in User.objects.using(alias).order_by("id")
    ]
    devices = [
        {"id": row.id, "enabled": row.enabled, "user_id": row.user_id}
        for row in Device.objects.using(alias).order_by("id")
    ]
    return {
        "created_at": timezone.now().isoformat(),
        "service_version": SERVICE_VERSION,
        "database": settings.DATABASES["default"]["NAME"],
        "materials": materials,
        "grants": grants,
        "cards": cards,
        "draft_reviews": list(DraftReview.objects.using(alias).order_by("pk").values(
            "id", "decision_id", "actor_id", "submission_id", "action", "basis",
        )),
        "inquiry_events": list(InquiryEvent.objects.using(alias).order_by("pk").values(
            "id", "matter_id", "revision", "parent_id", "fact_id", "fact_version",
        )),
        "review_memory": list(ReviewMemory.objects.using(alias).order_by("pk").values(
            "id", "firm_id", "status", "revision",
        )),
        "review_memory_uses": ReviewMemoryUse.objects.using(alias).count(),
        "legal_editions": list(LegalEdition.objects.using(alias).order_by("pk").values(
            "id", "firm_id", "status", "digest", "submitted_by_id", "approved_by_id",
        )),
        "writeoffs": writeoffs,
        "jobs": jobs,
        "users": users,
        "devices": devices,
        "roles": list(User.groups.through.objects.using(alias).order_by("id").values("user_id", "group__name")),
        "teams": list(Team.objects.using(alias).order_by("id").values("id", "firm_id", "slug")),
        "memberships": list(TeamMembership.objects.using(alias).order_by("id").values("team_id", "user_id")),
        "audit_count": AuditEvent.objects.using(alias).count(),
        "reviews": list(ReviewEvent.objects.using(alias).order_by("id").values("id", "status", "decided_by_id")),
        "withdrawn_card_ids": [row["id"] for row in cards if row["status"] == CaseCard.WITHDRAWN],
        "written_off_ids": [row["id"] for row in writeoffs if row["status"] == PerformanceObligation.WRITTEN_OFF],
    }


def _pg_tool(tool: str, database: str, *args, **streams):
    config = connection.settings_dict
    env = os.environ.copy()
    executable = shutil.which(tool)
    if executable:
        command = [executable, "-h", config["HOST"], "-p", str(config["PORT"])]
        env["PGPASSWORD"] = config["PASSWORD"]
    elif settings.APP_ENV in {"development", "test"}:
        test = settings.APP_ENV == "test"
        command = [
            # 独立源码副本可从包外传入测试配置，不随源码复制凭据。
            "docker", "compose", "--env-file", env.get("LAW_TEST_ENV_FILE", ".env.test") if test else ".env",
            "-f", "compose.test.yaml" if test else "compose.yaml",
            "-p", "law-test" if test else "law-1", "exec", "-T", "db", tool,
        ]
    else:
        raise BackupError("请使用带有 PostgreSQL 17 客户端的应用镜像")
    result = subprocess.run(
        [*command, "-U", config["USER"], "-d", database, "--no-owner", *args],
        cwd=settings.BASE_DIR, env=env, stderr=subprocess.PIPE, check=False, **streams,
    )
    if result.returncode:
        raise BackupError(f"{tool} 执行失败，请核对数据库版本、连接和权限")


def _run_pg_dump(destination: Path, snapshot: str) -> None:
    with destination.open("xb") as handle:
        _pg_tool("pg_dump", connection.settings_dict["NAME"], "--format=custom", "--snapshot", snapshot, stdout=handle)
    if not destination.stat().st_size:
        raise BackupError("数据库备份为空")


def _run_pg_restore(source: Path, database: str) -> None:
    with source.open("rb") as handle:
        _pg_tool("pg_restore", database, "--single-transaction", "--exit-on-error", stdin=handle)


def _material_files(manifest: dict) -> dict[str, str]:
    files = {}
    for row in manifest["materials"]:
        name = row["storage_name"]
        if not name:
            continue
        if not re.fullmatch(r"materials/[0-9]+/[0-9a-f]{64}", name) or name.split("/")[-1] != row["sha256"]:
            raise BackupError("材料存储位置与摘要不一致")
        files[name] = row["sha256"]
    return files


def _stage_files(source: Path, destination: Path, files: dict) -> None:
    # Only immutable objects referenced by the snapshot belong to the backup.
    if not source.is_dir():
        raise BackupError("缺少私有文件目录")
    (destination / "materials").mkdir(parents=True)
    for relative, expected in files.items():
        path = source / relative
        if not path.is_file() or not path.resolve().is_relative_to(source.resolve()):
            raise BackupError("备份缺少材料")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        if _sha256_file(target) != expected:
            raise BackupError("材料摘要不一致")


def latest_backup_status() -> dict:
    marker = Path(settings.BACKUP_ROOT) / "latest.json"
    if not marker.is_file():
        return {"available": False, "detail": "还没有备份记录"}
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"available": False, "detail": "备份记录无法读取"}
    return {
        "available": True,
        "created_at": payload.get("created_at", ""),
        "detail": payload.get("detail", "备份完成"),
        "service_version": payload.get("service_version", ""),
    }


def create_backup(label: str = "") -> Path:
    root = Path(settings.BACKUP_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S-%f")
    target = root / stamp
    with tempfile.TemporaryDirectory(dir=root, prefix=".pending-") as scratch:
        stage = Path(scratch) / stamp
        stage.mkdir()
        dump = stage / "database.dump"
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute("SELECT pg_export_snapshot()")
                snapshot = cursor.fetchone()[0]
            _run_pg_dump(dump, snapshot)
            manifest = collect_manifest()
        manifest["files"] = _material_files(manifest)
        _stage_files(Path(settings.PRIVATE_MEDIA_ROOT), stage / "private", manifest["files"])
        manifest["database_sha256"] = _sha256_file(dump)
        manifest["label"] = label[:80]
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        latest = {
            "created_at": manifest["created_at"], "detail": "备份完成",
            "service_version": SERVICE_VERSION, "path": stamp,
        }
        marker = Path(scratch) / "latest.json"
        marker.write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
        stage.rename(target)
        marker.replace(root / "latest.json")
    return target


def _verify_staged_database(name: str, manifest: dict) -> None:
    staged = connection.copy(alias=name)
    staged.settings_dict["NAME"] = name
    connections[name] = staged
    try:
        current = collect_manifest(name)
        for key, value in current.items():
            if key not in {"created_at", "database", "service_version"} and manifest.get(key) != value:
                raise BackupError(f"恢复后的业务记录与备份不一致（{key}）")
        # 只在校验通过的暂存库失效，切换失败时原库的登录和庭次不受影响。
        with transaction.atomic(using=name):
            DeviceSession.objects.using(name).filter(revoked_at=None).update(revoked_at=timezone.now())
            Session.objects.using(name).all().delete()
            pending = Hearing.objects.using(name).exclude(status=Hearing.CLOSED)
            HearingPermission.objects.using(name).filter(hearing__in=pending).update(
                record_version=F("record_version") + 1)
            pending.filter(status=Hearing.LIVE).update(status=Hearing.RECESSED)
            pending.update(permissions_confirmed=False, needs_reconfirm=True,
                           record_version=F("record_version") + 1)
    finally:
        staged.close()
        del connections[name]


def _switch_database(admin, database, stage_db, previous_db, root, stage):
    live = root / "materials"
    previous = root / previous_db
    moved = installed = False
    try:
        # PostgreSQL refuses the rename if another connection is using the target.
        with admin.transaction():
            for before, after in ((database, previous_db), (stage_db, database)):
                admin.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(before), sql.Identifier(after),
                ))
            if live.exists():
                live.rename(previous)
                moved = True
            (stage / "materials").rename(live)
            installed = True
    except BaseException:
        if installed:
            live.rename(stage / "materials")
        if moved:
            previous.rename(live)
        raise
    return previous


def restore_backup(backup_dir: Path, *, allow_development: bool = False) -> dict:
    database = connection.settings_dict["NAME"]
    if (database == "law_dev" or settings.APP_ENV == "development") and not allow_development:
        raise BackupError("恢复开发库须另行确认")
    if settings.APP_ENV == "production" and not database.endswith("_restore"):
        raise BackupError("正式镜像只允许恢复到独立的 _restore 空库")
    root = Path(settings.PRIVATE_MEDIA_ROOT).resolve()
    source = Path(backup_dir).resolve()
    if source.is_relative_to(root) or root.is_relative_to(source):
        raise BackupError("备份与材料目录不能重叠")
    if connection.in_atomic_block:
        raise BackupError("请在独立维护进程中恢复")
    if settings.APP_ENV == "production" and (connection.introspection.table_names() or any(root.iterdir())):
        raise BackupError("恢复目标必须是独立的空库和空材料卷")
    try:
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        files = _material_files(manifest)
        if files != manifest["files"]:
            raise BackupError("备份材料清单不完整")
        digest = manifest["database_sha256"]
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise BackupError("备份清单缺失或格式错误") from exc
    if not (source / "database.dump").is_file():
        raise BackupError("缺少数据库备份")
    stage_db = "stage_" + uuid.uuid4().hex
    previous_db = "previous_" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=root, prefix=".restore-") as scratch:
        stage = Path(scratch)
        dump = stage / "database.dump"
        shutil.copyfile(source / "database.dump", dump)
        if _sha256_file(dump) != digest:
            raise BackupError("备份数据库文件摘要不一致")
        _stage_files(source / "private", stage, files)
        # 连同原件目录原子切换。每次恢复都须重新核对备份之后的撤权和删除。
        (stage / "materials" / ".retrieval-review").write_text("pending", encoding="ascii")
        connection.close()
        params = {**connection.get_connection_params(), "dbname": "postgres"}
        with psycopg.connect(**params, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(stage_db)))
            try:
                _run_pg_restore(dump, stage_db)
                _verify_staged_database(stage_db, manifest)
                previous = _switch_database(admin, database, stage_db, previous_db, root, stage)
            except BaseException:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(stage_db)))
                raise
            # Only discard a disposable Django test target or the empty restore database.
            if (settings.APP_ENV == "test" and database.startswith("test_")) or settings.APP_ENV == "production":
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(previous_db)))
                if previous.exists():
                    shutil.rmtree(previous)
            else:
                manifest["previous_database"] = previous_db
    return manifest
