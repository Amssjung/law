from django.db import migrations, models


def align_plan_versions(apps, schema_editor):
    SigningAuthorization = apps.get_model("practice", "SigningAuthorization")
    SigningAuthorization.objects.filter(status="active").update(plan_version=1)


class Migration(migrations.Migration):

    dependencies = [
        ("practice", "0010_m3_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="decisionrecord",
            name="plan_version",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="ledgertransaction",
            name="serial",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.RunPython(align_plan_versions, migrations.RunPython.noop),
    ]
