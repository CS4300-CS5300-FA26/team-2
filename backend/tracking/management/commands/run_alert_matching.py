import logging
import urllib.request

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils.html import escape
from django.utils import timezone

from listings.models import Listing
from tracking.models import Alert, Notification

logger = logging.getLogger(__name__)


def ping_honeybadger_checkin():
    """Notify Honeybadger this scheduled job completed, if a check-in ID is configured.

    Only pings when HONEYBADGER_CHECKIN_ID is set (same non-empty-guard
    pattern as SENTRY_DSN/EMAIL_HOST) -- the account doesn't have one yet.
    Uses stdlib urllib rather than the honeybadger package: this is a
    single fire-and-forget GET, not worth a dependency.
    """
    checkin_id = getattr(settings, "HONEYBADGER_CHECKIN_ID", "")
    if not checkin_id:
        return
    try:
        urllib.request.urlopen(f"https://api.honeybadger.io/v1/check_in/{checkin_id}", timeout=10)
    except Exception:
        logger.exception("Honeybadger check-in ping failed")


def match_alert(alert):
    """Return Listings not yet notified for this alert.

    Every criterion the alert has must match (AND): keywords against title or company,
    location against the listing's location, job type against title or remote type.
    An alert with no criteria matches nothing.
    """
    if not (alert.keywords or alert.location or alert.job_type):
        return []
    listings = Listing.objects.exclude(notifications__alert=alert)
    if alert.keywords:
        listings = listings.filter(Q(title__icontains=alert.keywords) | Q(company__icontains=alert.keywords))
    if alert.location:
        listings = listings.filter(location__icontains=alert.location)
    if alert.job_type:
        listings = listings.filter(Q(title__icontains=alert.job_type) | Q(remote_type__icontains=alert.job_type))
    return list(listings)


def alert_summary(alert):
    """Short human description of what an alert looks for, e.g. 'backend in Denver'."""
    parts = [alert.keywords, f"in {alert.location}" if alert.location else "", f"({alert.job_type})" if alert.job_type else ""]
    return " ".join(p for p in parts if p) or "your alert"


def _listing_line(listing):
    details = ", ".join(x for x in (listing.location, listing.remote_type.replace("_", " ")) if x)
    return listing.title, listing.company, details, listing.apply_url


def send_notification_email(user, notifications, alert=None):
    count = len(notifications)
    summary = alert_summary(alert) if alert else "your alerts"
    manage = f"{settings.SITE_URL}/notifications"
    alerts_page = f"{settings.SITE_URL}/alerts"

    text_lines, html_items = [], []
    for n in notifications:
        title, company, details, apply_url = _listing_line(n.listing)
        line = f"- {title} at {company}" + (f" ({details})" if details else "")
        if apply_url:
            line += f"\n  Apply: {apply_url}"
        text_lines.append(line)
        item = f"<strong>{escape(title)}</strong> at {escape(company)}"
        if details:
            item += f" <span style=\"color:#555\">({escape(details)})</span>"
        if apply_url:
            item += f" &middot; <a href=\"{escape(apply_url)}\">Apply</a>"
        html_items.append(f"<li style=\"margin-bottom:8px\">{item}</li>")

    noun = "job" if count == 1 else "jobs"
    subject = f"{count} new {noun} matching {summary}"
    text = (
        f"Hi {user.first_name or user.username},\n\n"
        f"{count} new {noun} matched {summary}:\n\n" + "\n".join(text_lines) +
        f"\n\nSee all notifications: {manage}\nManage your alerts: {alerts_page}\n"
    )
    html = (
        f"<p>Hi {escape(user.first_name or user.username)},</p>"
        f"<p>{count} new {noun} matched <strong>{escape(summary)}</strong>:</p>"
        f"<ul style=\"padding-left:18px\">{''.join(html_items)}</ul>"
        f"<p><a href=\"{escape(manage)}\">See all notifications</a> &middot; "
        f"<a href=\"{escape(alerts_page)}\">Manage your alerts</a></p>"
    )
    send_mail(subject=subject, message=text, from_email=None, recipient_list=[user.email], html_message=html)


def send_alert_created_email(alert):
    """Confirm a new email alert so the user knows it is on."""
    user = alert.user
    if not user.email:
        return
    when = "right away, as new jobs come in" if alert.frequency == Alert.Frequency.INSTANT else (
        f"in a daily digest at {alert.digest_time:%H:%M} UTC")
    alerts_page = f"{settings.SITE_URL}/alerts"
    summary = alert_summary(alert)
    send_mail(
        subject=f"Your Pathfinder alert is on: {summary}",
        message=(
            f"Hi {user.first_name or user.username},\n\nYour alert for {summary} is on. "
            f"We'll email you {when}.\n\nManage or pause it any time: {alerts_page}\n"
        ),
        from_email=None,
        recipient_list=[user.email],
        html_message=(
            f"<p>Hi {escape(user.first_name or user.username)},</p>"
            f"<p>Your alert for <strong>{escape(summary)}</strong> is on. We'll email you {escape(when)}.</p>"
            f"<p><a href=\"{escape(alerts_page)}\">Manage or pause it any time</a></p>"
        ),
    )


def process_alert(alert, now):
    """Match one alert against listings, then email its pending notifications if due.

    One bad alert must never stop the others, so each phase logs and moves on.
    """
    try:
        for listing in match_alert(alert):
            Notification.objects.create(user=alert.user, alert=alert, listing=listing)
    except Exception:
        logger.exception("Alert matching failed for alert id=%s", alert.id)
        return

    if alert.notify_method != Alert.NotifyMethod.EMAIL:
        return

    try:
        if alert.frequency == Alert.Frequency.INSTANT:
            _send_instant(alert, now)
        elif alert.frequency == Alert.Frequency.DAILY and now.hour == alert.digest_time.hour:
            _send_digest(alert, now)
    except Exception:
        logger.exception("Email send failed for alert id=%s", alert.id)


def _send_instant(alert, now):
    pending = Notification.objects.filter(alert=alert, emailed_at__isnull=True).select_related("listing")
    for notification in pending:
        send_notification_email(alert.user, [notification], alert)
        notification.emailed_at = now
        notification.save(update_fields=["emailed_at"])


def _send_digest(alert, now):
    pending = list(Notification.objects.filter(alert=alert, emailed_at__isnull=True).select_related("listing"))
    if not pending:
        return
    send_notification_email(alert.user, pending, alert)
    Notification.objects.filter(id__in=[n.id for n in pending]).update(emailed_at=now)
    alert.last_digest_sent_at = now
    alert.save(update_fields=["last_digest_sent_at"])


class Command(BaseCommand):
    help = "Match active alerts against new listings and create/send notifications."

    def handle(self, *args, **options):
        now = timezone.now()
        for alert in Alert.objects.filter(is_active=True):
            process_alert(alert, now)

        ping_honeybadger_checkin()
