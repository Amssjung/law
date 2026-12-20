import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("practice", "0015_m4_pending_filings"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MatterStanding",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("engagement_status", models.CharField(default="active", max_length=32)),
                ("procedure_status", models.CharField(default="ongoing", max_length=32)),
                ("performance_status", models.CharField(default="not_started", max_length=32)),
                ("outcome", models.CharField(default="unknown", max_length=32)),
                ("settlement_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True)),
                ("settlement_currency", models.CharField(default="CNY", max_length=8)),
                ("pause_scope", models.CharField(blank=True, default="", max_length=200)),
                ("pause_reason", models.CharField(blank=True, default="", max_length=300)),
                ("pause_review_on", models.DateField(blank=True, null=True)),
                ("pause_contact", models.CharField(blank=True, default="", max_length=120)),
                ("closed", models.BooleanField(default=False)),
                ("archive_locked", models.BooleanField(default=False)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "matter",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="standing",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="PerformanceObligation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("label", models.CharField(max_length=120)),
                ("obligor", models.CharField(blank=True, default="", max_length=120)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=14)),
                ("currency", models.CharField(default="CNY", max_length=8)),
                ("due_on", models.DateField(blank=True, null=True)),
                ("condition", models.CharField(blank=True, default="", max_length=300)),
                ("status", models.CharField(default="open", max_length=32)),
                ("written_off_at", models.DateTimeField(blank=True, null=True)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="performance_obligations",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "voucher_material",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="performance_vouchers",
                        to="practice.materialrecord",
                    ),
                ),
                (
                    "written_off_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="written_off_obligations",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="HandoverRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=32)),
                ("pause_scope", models.CharField(blank=True, default="", max_length=200)),
                ("reason", models.CharField(blank=True, default="", max_length=300)),
                ("review_on", models.DateField(blank=True, null=True)),
                ("contact", models.CharField(blank=True, default="", max_length=120)),
                ("done_items", models.TextField(blank=True, default="")),
                ("pending_items", models.TextField(blank=True, default="")),
                ("next_deadline", models.CharField(blank=True, default="", max_length=200)),
                ("materials_destination", models.CharField(blank=True, default="", max_length=200)),
                ("receiver_name", models.CharField(blank=True, default="", max_length=120)),
                ("status", models.CharField(default="unclaimed", max_length=32)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="created_handovers",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="handovers",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="CloseRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("remaining_deadlines_checked", models.BooleanField(default=False)),
                ("handover_recorded", models.BooleanField(default=False)),
                ("client_notified", models.BooleanField(default=False)),
                ("materials_returned", models.BooleanField(default=False)),
                ("fees_recorded", models.BooleanField(default=False)),
                ("end_reason", models.CharField(blank=True, default="", max_length=300)),
                ("known_result", models.CharField(blank=True, default="", max_length=300)),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("record_version", models.PositiveIntegerField(default=1)),
                (
                    "approved_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="approved_closes",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "matter",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="close_record",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="ArchiveRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("catalog", models.JSONField(blank=True, default=list)),
                ("missing_items", models.JSONField(blank=True, default=list)),
                ("summary", models.TextField(blank=True, default="")),
                ("end_reason", models.CharField(blank=True, default="", max_length=300)),
                ("known_result", models.CharField(blank=True, default="", max_length=300)),
                ("status", models.CharField(default="draft", max_length=16)),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("locked", models.BooleanField(default=False)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "approved_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="approved_archives",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="archives",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="MatterRestart",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="matter_restarts",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "new_matter",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="restarted_from",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "previous_archive",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="restarts",
                        to="practice.archiverecord",
                    ),
                ),
                (
                    "previous_matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="restarts_from",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
    ]
