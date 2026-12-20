import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("practice", "0009_m3_authority"),
    ]

    operations = [
        migrations.CreateModel(
            name="LedgerTransaction",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("transaction_key", models.CharField(max_length=64)),
                ("direction", models.CharField(blank=True, default="", max_length=16)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=14)),
                ("occurred_on", models.DateField(blank=True, null=True)),
                ("counterparty", models.CharField(blank=True, default="", max_length=80)),
                ("memo", models.CharField(blank=True, default="", max_length=80)),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ledger_transactions",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="ledgertransaction",
            constraint=models.UniqueConstraint(fields=("matter", "transaction_key"), name="unique_ledger_transaction"),
        ),
        migrations.AddField(
            model_name="factstatement",
            name="ledger_transaction",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="facts",
                to="practice.ledgertransaction",
            ),
        ),
        migrations.AddField(
            model_name="balancereconciliation",
            name="transaction",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="reconciliations",
                to="practice.ledgertransaction",
            ),
        ),
        migrations.AddConstraint(
            model_name="balancereconciliation",
            constraint=models.UniqueConstraint(fields=("transaction",), name="unique_balance_transaction"),
        ),
        migrations.AddField(
            model_name="skillsuggestion",
            name="relation",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.CreateModel(
            name="SigningAuthorization",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("plan_version", models.PositiveIntegerField()),
                ("voucher", models.TextField()),
                ("voucher_key", models.CharField(max_length=64)),
                ("authorizer", models.CharField(max_length=80)),
                ("scope", models.TextField()),
                ("valid_until", models.DateField()),
                ("status", models.CharField(default="active", max_length=16)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "confirmed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="signing_authorizations",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "decision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="authorizations",
                        to="practice.decisionrecord",
                    ),
                ),
                (
                    "matter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="signing_authorizations",
                        to="practice.potentialmatter",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="signingauthorization",
            constraint=models.UniqueConstraint(fields=("matter", "voucher_key"), name="unique_signing_voucher"),
        ),
    ]
