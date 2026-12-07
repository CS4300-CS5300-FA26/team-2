import logging
import re
import urllib.request
from datetime import timedelta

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


MAX_LISTED_IN_EMAIL = 25   # longer lists say "and N more" and point at the notifications page
SUMMARY_MAX_LENGTH = 100
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


def _one_line(text, limit=None):
    """Make user/feed text safe for an email subject: no control characters, tidy spaces, trimmed."""
    text = " ".join(_CONTROL_CHARS.sub(" ", text or "").split())
    return text if limit is None or len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _web_link(url):
    """Only http(s) links go into emails; anything else (javascript:, data:, ...) is dropped."""
    return url if isinstance(url, str) and url.lower().startswith(("http://", "https://")) else ""


def alert_summary(alert):
    """Short human description of what an alert looks for, e.g. 'backend in Denver'."""
    parts = [alert.keywords, f"in {alert.location}" if alert.location else "", f"({alert.job_type})" if alert.job_type else ""]
    return _one_line(" ".join(p for p in parts if p), SUMMARY_MAX_LENGTH) or "your alert"


def _listing_line(listing):
    details = ", ".join(x for x in (listing.location, listing.remote_type.replace("_", " ")) if x)
    return _one_line(listing.title), _one_line(listing.company), _one_line(details), _web_link(listing.apply_url)


def _listing_blocks(notifications):
    """Text lines and HTML items for up to MAX_LISTED_IN_EMAIL listings, plus the count left out."""
    text_lines, html_items = [], []
    for n in notifications[:MAX_LISTED_IN_EMAIL]:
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
    return text_lines, html_items, max(0, len(notifications) - MAX_LISTED_IN_EMAIL)


def send_notification_email(user, notifications, alert=None):
    count = len(notifications)
    summary = alert_summary(alert) if alert else "your alerts"
    manage = f"{settings.SITE_URL}/notifications"
    alerts_page = f"{settings.SITE_URL}/alerts"
    text_lines, html_items, more = _listing_blocks(notifications)
    if more:
        text_lines.append(f"...and {more} more. See them all: {manage}")
        html_items.append(f"<li>...and {more} more. <a href=\"{escape(manage)}\">See them all</a></li>")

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


def send_alert_created_email(alert, now=None):
    """Confirm a new email alert. ONE email: the confirmation plus, for instant alerts, every job
    that already matches (they are then marked as emailed). Daily alerts just say when the digest comes."""
    user = alert.user
    if not user.email:
        return
    instant = alert.frequency == Alert.Frequency.INSTANT
    now = now or timezone.now()
    pending = _claim_pending(alert, now) if instant else []
    when = "right away, as new jobs come in" if instant else f"in a daily digest at {alert.digest_time:%H:%M} UTC"
    alerts_page = f"{settings.SITE_URL}/alerts"
    manage = f"{settings.SITE_URL}/notifications"
    summary = alert_summary(alert)
    name = user.first_name or user.username

    text = f"Hi {name},\n\nYour alert for {summary} is on. We'll email you {when}.\n"
    html = f"<p>Hi {escape(name)},</p><p>Your alert for <strong>{escape(summary)}</strong> is on. We'll email you {escape(when)}.</p>"
    subject = f"Your Pathfinder alert is on: {summary}"
    if pending:
        noun = "job" if len(pending) == 1 else "jobs"
        text_lines, html_items, more = _listing_blocks(pending)
        if more:
            text_lines.append(f"...and {more} more. See them all: {manage}")
            html_items.append(f"<li>...and {more} more. <a href=\"{escape(manage)}\">See them all</a></li>")
        text += f"\n{len(pending)} {noun} already match:\n\n" + "\n".join(text_lines) + "\n"
        html += f"<p>{len(pending)} {noun} already match:</p><ul style=\"padding-left:18px\">{''.join(html_items)}</ul>"
        subject += f" ({len(pending)} {noun} match now)"
    text += f"\nManage or pause it any time: {alerts_page}\n"
    html += f"<p><a href=\"{escape(alerts_page)}\">Manage or pause it any time</a></p>"

    try:
        send_mail(subject=subject, message=text, from_email=None, recipient_list=[user.email], html_message=html)
    except Exception:
        _release(pending, now)
        raise


def create_notifications(alert):
    """Create a Notification for every listing that newly matches this alert."""
    for listing in match_alert(alert):
        Notification.objects.create(user=alert.user, alert=alert, listing=listing)


def _digest_due(alert, now):
    """A daily digest is due in the hour after its time of day (the cron job runs hourly), once per day."""
    for days_ago in (0, 1):  # yesterday's window can still be open just after midnight
        due = (now - timedelta(days=days_ago)).replace(
            hour=alert.digest_time.hour, minute=alert.digest_time.minute, second=0, microsecond=0)
        if due <= now < due + timedelta(hours=1) and (alert.last_digest_sent_at is None or alert.last_digest_sent_at < due):
            return True
    return False


def process_alert(alert, now, send_digest=True):
    """Match one alert against listings, then email its pending notifications if due.

    One bad alert must never stop the others, so each phase logs and moves on. Creating an alert
    calls this with send_digest=False: daily digests are only sent by the scheduled job.
    """
    try:
        create_notifications(alert)
    except Exception:
        logger.exception("Alert matching failed for alert id=%s", alert.id)
        return

    if alert.notify_method != Alert.NotifyMethod.EMAIL or not alert.user.email:
        return

    try:
        if alert.frequency == Alert.Frequency.INSTANT:
            _send_instant(alert, now)
        elif send_digest and _digest_due(alert, now):
            _send_digest(alert, now)
    except Exception:
        logger.exception("Email send failed for alert id=%s", alert.id)


def _claim_pending(alert, now):
    """Mark this alert's unsent notifications as emailed BEFORE sending, and return the ones this run
    claimed. The update is atomic, so a second run that overlaps (a retried cron call, say) finds
    nothing left to send and cannot email the same matches again. A failed send releases the claim."""
    ids = list(Notification.objects.filter(alert=alert, emailed_at__isnull=True).values_list("id", flat=True))
    if not ids:
        return []
    Notification.objects.filter(id__in=ids, emailed_at__isnull=True).update(emailed_at=now)
    return list(Notification.objects.filter(id__in=ids, emailed_at=now).select_related("listing"))


def _release(claimed, now):
    """Undo a claim after a failed send so the next run retries those notifications."""
    Notification.objects.filter(id__in=[n.id for n in claimed], emailed_at=now).update(emailed_at=None)


def _send_pending(alert, now):
    claimed = _claim_pending(alert, now)
    if not claimed:
        return False
    try:
        send_notification_email(alert.user, claimed, alert)
    except Exception:
        _release(claimed, now)
        raise
    return True


def _send_instant(alert, now):
    # ONE email for everything new, never one per job (PR #131 review). If sending fails, nothing is
    # marked as sent, so the next run retries them all.
    _send_pending(alert, now)


def _send_digest(alert, now):
    if _send_pending(alert, now):
        alert.last_digest_sent_at = now
        alert.save(update_fields=["last_digest_sent_at"])


class Command(BaseCommand):
    help = "Match active alerts against new listings and create/send notifications."

    def handle(self, *args, **options):
        now = timezone.now()
        for alert in Alert.objects.filter(is_active=True):
            process_alert(alert, now)

        ping_honeybadger_checkin()
