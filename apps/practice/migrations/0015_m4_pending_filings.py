"""Quarantine pre-fix transcripts without deleting originals or approved filings."""

from django.db import migrations


def separate_pending(apps, schema_editor):
    db = schema_editor.connection.alias
    filings = apps.get_model("practice", "HearingFiling").objects.using(db)
    materials = apps.get_model("practice", "MaterialRecord").objects.using(db)
    jobs = apps.get_model("practice", "ParseJob").objects.using(db)
    ids = filings.filter(status="pending", material__state="held").values_list("material_id", flat=True)
    for material in materials.filter(pk__in=ids).iterator():
        # The old importer deduplicated across hearings. Keep approved sources intact
        # and give each pending review its own state, sharing the immutable file.
        reviews = filings.filter(material=material, status="pending").order_by("id")
        if not filings.filter(material=material, status="filed").exists():
            materials.filter(pk=material.pk).update(state="pending_filing")
            jobs.filter(material=material, status__in=["pending", "running"]).update(status="cancelled")
            reviews = reviews[1:]
        for review in reviews:
            copy = materials.create(
                firm_id=material.firm_id, matter_id=material.matter_id, state="pending_filing",
                original_name=material.original_name, content_type=material.content_type,
                sha256=material.sha256, byte_size=material.byte_size, storage_name=material.storage_name,
                created_by_id=material.created_by_id, parse_status="pending",
            )
            filings.filter(pk=review.pk).update(material=copy)


class Migration(migrations.Migration):
    dependencies = [("practice", "0014_m4_hearing")]
    operations = [migrations.RunPython(separate_pending, migrations.RunPython.noop)]
