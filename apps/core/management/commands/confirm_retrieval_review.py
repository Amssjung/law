"""恢复操作员在隔离环境完成授权复核后显式开放新检索接口。"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import F
from django.utils import timezone

from apps.practice.models import DraftReview, ReviewMemory


class Command(BaseCommand):
    help = "确认已在恢复副本重放备份后的权限、设备、版本与删除变更。"

    def add_arguments(self, parser):
        parser.add_argument("--reviewed-database", required=True)

    def handle(self, *args, **options):
        marker = Path(settings.PRIVATE_MEDIA_ROOT) / "materials" / ".retrieval-review"
        name = connection.settings_dict["NAME"]
        if (options["reviewed_database"] != name or not marker.is_file()
                or marker.read_text(encoding="ascii") != "pending"):
            raise CommandError("恢复库名或待复核状态不符")
        # 旧备份可能早于用户的撤回或删除。先停止旧记忆，再开放读取，不能据此自动重新批准。
        paused = ReviewMemory.objects.filter(status__in=["active", "pending"]).update(
            status="paused", revision=F("revision") + 1, reviewer=None, reviewed_at=None,
        )
        invalidated = DraftReview.objects.filter(action__in=["submit", "approve"], restored_at=None).update(
            restored_at=timezone.now(),
        )
        marker.write_text("reviewed", encoding="ascii")
        self.stdout.write(f"已标记 {invalidated} 条恢复的文书送审和复核记录，须重新送审")
        self.stdout.write(f"已停用 {paused} 条恢复的记忆，请本人重新确认，共享项须重新审核")
        self.stdout.write("已登记恢复后权限复核，检索仍受当前案件和设备授权限制")
