from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import ResumeAIUsage


def reserve_resume_ai_request(owner):
    usage, _ = ResumeAIUsage.objects.get_or_create(
        owner=owner,
        day=timezone.now().date(),
    )

    updated_rows = ResumeAIUsage.objects.filter(
        pk=usage.pk,
        requests_used__lt=settings.RESUME_AI_DAILY_LIMIT,
    ).update(requests_used=F("requests_used") + 1)

    return updated_rows == 1
