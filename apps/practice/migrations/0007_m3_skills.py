import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_auditevent_target_id_auditevent_target_type"),
        ("practice", "0006_m2_deadline_handling"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="factstatement",
            name="direction",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.CreateModel(
            name="ModelPurpose",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("purpose", models.CharField(max_length=32)),
                ("enabled", models.BooleanField(default=True)),
                ("retention", models.CharField(default="suggestion", max_length=32)),
                (
                    "firm",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="model_purposes",
                        to="accounts.lawfirm",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="modelpurpose",
            constraint=models.UniqueConstraint(fields=("firm", "purpose"), name="unique_model_purpose"),
        ),
        migrations.CreateModel(
            name="SkillRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("skill", models.CharField(max_length=32)),
                ("skill_version", models.CharField(default="m3-1", max_length=40)),
                ("prompt_version", models.CharField(default="m3-prompt-1", max_length=40)),
                ("backend", models.CharField(max_length=16)),
                ("status", models.CharField(max_length=32)),
                ("simulated", models.BooleanField(default=False)),
                ("page_number", models.PositiveIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "firm",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="skill_runs",
                        to="accounts.lawfirm",
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="skill_runs",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "material",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="skill_runs",
                        to="practice.materialrecord",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="skill_runs",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="SkillSuggestion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=32)),
                ("candidate", models.TextField(blank=True, default="")),
                ("material_version", models.PositiveIntegerField(blank=True, null=True)),
                ("page_number", models.PositiveIntegerField(blank=True, null=True)),
                ("support_quote", models.TextField(blank=True, default="")),
                ("unknown", models.TextField(blank=True, default="")),
                ("next_step", models.CharField(blank=True, default="", max_length=200)),
                ("amount", models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True)),
                ("direction", models.CharField(blank=True, default="", max_length=16)),
                ("support_scope", models.CharField(blank=True, default="", max_length=32)),
                ("supports", models.BooleanField(blank=True, null=True)),
                ("status", models.CharField(default="proposed", max_length=32)),
                ("refusal", models.CharField(blank=True, default="", max_length=200)),
                ("record_version", models.PositiveIntegerField(default=1)),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="skill_suggestions",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "material",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="skill_suggestions",
                        to="practice.materialrecord",
                    ),
                ),
                (
                    "run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="suggestions",
                        to="practice.skillrun",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="CommunicationEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("body", models.TextField()),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="communications",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="communications",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="DecisionRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("premise", models.TextField(blank=True, default="")),
                ("change_reason", models.TextField(blank=True, default="")),
                ("options", models.TextField(blank=True, default="")),
                ("lawyer_opinion", models.TextField(blank=True, default="")),
                ("client_instruction", models.TextField(blank=True, default="")),
                ("approved_body", models.TextField(blank=True, default="")),
                ("execution_note", models.TextField(blank=True, default="")),
                ("status", models.CharField(default="pending", max_length=32)),
                ("record_version", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decisions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="decisions",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "supersedes",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="practice.decisionrecord",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
    ]
