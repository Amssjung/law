import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("practice", "0008_m3_checks"),
    ]

    operations = [
        migrations.AddField(
            model_name="decisionrecord",
            name="signing_status",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="decisionrecord",
            name="signing_voucher",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AlterField(
            model_name="skillrun",
            name="matter",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="skill_runs",
                to="practice.potentialmatter",
            ),
        ),
    ]
