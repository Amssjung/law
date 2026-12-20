import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
        ("practice", "0017_m5_settlement_restart"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CaseCard",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("issue_title", models.CharField(max_length=200)),
                ("title", models.CharField(max_length=200)),
                ("status", models.CharField(default="draft", max_length=32)),
                ("reuse_allowed", models.BooleanField(default=False)),
                ("identity_checked", models.BooleanField(default=False)),
                ("deidentified", models.BooleanField(default=False)),
                ("purpose", models.CharField(blank=True, default="", max_length=50)),
                ("valid_until", models.DateField(blank=True, null=True)),
                ("jurisdiction", models.CharField(blank=True, default="", max_length=80)),
                ("rule_version", models.CharField(blank=True, default="", max_length=80)),
                ("stance", models.CharField(blank=True, default="", max_length=80)),
                ("procedure_stage", models.CharField(blank=True, default="", max_length=80)),
                ("background", models.TextField(blank=True, default="")),
                ("facts_and_evidence", models.TextField(blank=True, default="")),
                ("approaches_and_result", models.TextField(blank=True, default="")),
                ("lawyer_review", models.TextField(blank=True, default="")),
                ("cannot_copy", models.TextField(blank=True, default="")),
                ("suggested_questions", models.JSONField(blank=True, default=list)),
                ("version", models.PositiveIntegerField(default=1)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("published_at", models.DateTimeField(blank=True, null=True)),
                ("withdrawn_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="created_case_cards",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "firm",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="case_cards",
                        to="accounts.lawfirm",
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="case_cards",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "reviewed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reviewed_case_cards",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "visible_team",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="visible_case_cards",
                        to="accounts.team",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="CaseCardAdoption",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("card_version", models.PositiveIntegerField()),
                ("question", models.CharField(max_length=300)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "adopted_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="card_adoptions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "card",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="adoptions",
                        to="practice.casecard",
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="card_adoptions",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "task",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="card_adoptions",
                        to="practice.worktask",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
    ]
