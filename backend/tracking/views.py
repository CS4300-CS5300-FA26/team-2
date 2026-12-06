import hmac
import logging

from django.conf import settings
from django.core.management import call_command
from django.http import Http404, JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import viewsets
from rest_framework.decorators import api_view, authentication_classes, permission_classes

from django.utils import timezone

from tracking.management.commands.run_alert_matching import process_alert, send_alert_created_email
from tracking.models import Alert, Notification
from tracking.serializers import AlertSerializer, NotificationSerializer

logger = logging.getLogger(__name__)


# The Alerts page loads this list before any create/edit/delete, so setting the
# csrftoken cookie here guarantees the frontend has a token to send back.
@method_decorator(ensure_csrf_cookie, name="list")
class AlertViewSet(viewsets.ModelViewSet):
    serializer_class = AlertSerializer

    def get_queryset(self):
        return Alert.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        alert = serializer.save(user=self.request.user)
        # Act right away so the user sees it work: match existing listings now, and for
        # email alerts confirm by email. Email trouble must never fail the create.
        try:
            if alert.notify_method == Alert.NotifyMethod.EMAIL:
                send_alert_created_email(alert)
            process_alert(alert, timezone.now())
        except Exception:
            logger.exception("Post-create alert processing failed for alert id=%s", alert.id)


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user)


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
