from django.db import migrations, models
from django.db.models import Min


def dedupe(apps, schema_editor):
    """Keep the oldest report per (listing, user); the view already refused duplicates.
    One set-based DELETE: it runs under the migration's table lock, so no row-by-row loop."""
    Report = apps.get_model("listings", "Report")
    survivors = Report.objects.values("listing_id", "user").annotate(keep=Min("id")).values("keep")
    Report.objects.exclude(id__in=survivors).delete()


class Migration(migrations.Migration):

    dependencies = [("listings", "0009_listing_description")]

    operations = [
        migrations.RunPython(dedupe, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="report",
            constraint=models.UniqueConstraint(fields=("listing", "user"), name="unique_report_per_user_listing"),
        ),
    ]
