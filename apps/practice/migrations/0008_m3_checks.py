import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_auditevent_target_id_auditevent_target_type"),
        ("practice", "0007_m3_skills"),
    ]

    operations = [
        migrations.AddField(
            model_name="factstatement",
            name="origin",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="skillsuggestion",
            name="occurred_on",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="BalanceReconciliation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="balance_reconciliations",
                        to="practice.potentialmatter",
                    ),
                ),
                (
                    "claim",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reconciled_as_claim",
                        to="practice.factstatement",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reconciled_as_receipt",
                        to="practice.factstatement",
                    ),
                ),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reconciled_as_balance",
                        to="practice.factstatement",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="balancereconciliation",
            constraint=models.UniqueConstraint(fields=("receipt",), name="unique_balance_receipt"),
        ),
        migrations.CreateModel(
            name="ModelSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("allowed_model", models.CharField(blank=True, default="", max_length=80)),
                (
                    "firm",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="model_setting",
                        to="accounts.lawfirm",
                    ),
                ),
            ],
        ),
    ]
