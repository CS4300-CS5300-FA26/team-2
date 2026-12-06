import hmac
import logging

from django.conf import settings
from django.core.management import call_command
from django.http import Http404, JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import viewsets
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.throttling import UserRateThrottle

from django.utils import timezone

from tracking.management.commands.run_alert_matching import create_notifications, process_alert, send_alert_created_email
from tracking.models import Alert, Notification
from tracking.serializers import AlertSerializer, NotificationSerializer

logger = logging.getLogger(__name__)


# The Alerts page loads this list before any create/edit/delete, so setting the
# csrftoken cookie here guarantees the frontend has a token to send back.
class AlertCreateThrottle(UserRateThrottle):
    """Each new email alert sends a confirmation email, so creating them is rate limited."""
    scope = "alert_create"

    def allow_request(self, request, view):
        return request.method != "POST" or super().allow_request(request, view)


@method_decorator(ensure_csrf_cookie, name="list")
class AlertViewSet(viewsets.ModelViewSet):
    serializer_class = AlertSerializer
    throttle_classes = [AlertCreateThrottle]

    def get_queryset(self):
        return Alert.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        alert = serializer.save(user=self.request.user)
        # Act right away so the user sees it work. The steps are independent: matching must still
        # happen if the confirmation email fails, and nothing here may fail the create.
        now = timezone.now()
        try:
            if alert.notify_method == Alert.NotifyMethod.EMAIL:
                create_notifications(alert)
            else:
                process_alert(alert, now, send_digest=False)
        except Exception:
            logger.exception("Matching failed for new alert id=%s", alert.id)
        if alert.notify_method == Alert.NotifyMethod.EMAIL:
            try:
                send_alert_created_email(alert, now)  # one email: confirmation + current matches
            except Exception:
                logger.exception("Confirmation email failed for new alert id=%s", alert.id)


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer

    def get_queryset(self):
        # the serializer reads listing.title/company: join once instead of one query per row
        return Notification.objects.filter(user=self.request.user).select_related("listing")


@api_view(["POST"])
@authentication_classes([])
@permission_classes([])
def run_alerts(request):
    """Run alert matching and emailing. Called on a schedule by .github/workflows/alerts-cron.yml,
    since App Service has no cron. Guarded by a shared bearer token instead of a user session."""
    token = settings.ALERTS_CRON_TOKEN
    # an unresolved Key Vault reference is not a secret; treat it as "not configured"
    if not token or token.startswith("@Microsoft.KeyVault"):
        raise Http404
    header = request.headers.get("Authorization", "")
    # require the "Bearer " scheme; a bare token in the header must not pass
    supplied = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    if not hmac.compare_digest(supplied.encode(), token.encode()):
        return JsonResponse({"detail": "Invalid token."}, status=403)
    call_command("run_alert_matching")
    return JsonResponse({"status": "ok"})
