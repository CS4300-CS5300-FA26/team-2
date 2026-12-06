from django.db import migrations, models
from django.db.models import Max, Min, Q


def dedupe(apps, schema_editor):
    """Keep one Notification per (alert, listing); the survivor stays 'emailed' if any copy was.

    Set-based (a few statements, not one per row): this runs inside the migration transaction, which
    holds the table lock, so a row-by-row loop kept the table blocked for over a minute at 100k rows."""
    Notification = apps.get_model("tracking", "Notification")
    pairs = Notification.objects.values("alert_id", "listing_id")
    # per pair keep the oldest emailed copy, or the oldest copy if none was emailed
    emailed = pairs.filter(emailed_at__isnull=False).annotate(keep=Min("id")).values("keep")
    unsent = pairs.annotate(keep=Min("id"), last=Max("emailed_at")).filter(last__isnull=True).values("keep")
    Notification.objects.exclude(Q(id__in=emailed) | Q(id__in=unsent)).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("listings", "0009_listing_description"),
        ("tracking", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="claimed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(dedupe, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.UniqueConstraint(fields=("alert", "listing"), name="unique_notification_per_alert_listing"),
        ),
    ]
