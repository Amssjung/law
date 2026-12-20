from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("practice", "0012_m3_signing_review"),
    ]

    operations = [
        migrations.AddField(
            model_name="skillsuggestion",
            name="currency",
            field=models.CharField(blank=True, default="CNY", max_length=8),
        ),
        migrations.AddField(
            model_name="ledgertransaction",
            name="currency",
            field=models.CharField(blank=True, default="CNY", max_length=8),
        ),
    ]
