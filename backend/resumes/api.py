"""JSON API for resume upload and AI feedback (consumed by the React pages)."""
from accounts.api import is_profile_complete
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import FileResponse, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.http import (require_GET, require_POST, require_http_methods)

from .forms import ResumeUploadForm, ResumeFieldsForm
from .limits import reserve_resume_ai_request
from .models import Resume
from .services import ResumeFeedbackError, get_resume_feedback, ResumeParseError, parse_resume_fields


def api_login_required(view):
    """401 JSON instead of a login redirect."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Authentication required."}, status=401)
        if not is_profile_complete(request.user):
            return JsonResponse({"detail": "Complete your profile first."}, status=403)
        return view(request, *args, **kwargs)

    return wrapper


def check_resume_ai_limit(user):
    if reserve_resume_ai_request(user):
        return None

    return JsonResponse(
        {
            "detail": (
                "Daily AI resume limit reached. "
                "Try again after midnight UTC."
            ),
        },
        status=429,
    )


def _lock_owner(user):
    """Lock the owner's row until the transaction ends, so one account's resume writes run in turn."""
    return get_user_model().objects.select_for_update().get(pk=user.pk)


def serialize(resume):
    return {
        "id": resume.id,
        "name": Path(resume.file.name).name,
        "url": reverse("resumes:download", args=[resume.id]),
        "uploaded_at": resume.uploaded_at.isoformat(),
        "is_default": resume.is_default,
        "skills": resume.skills,
        "experience": resume.experience,
        "education": resume.education,
    }


@api_login_required
@require_GET
def download_resume(request, resume_id):
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None or not resume.file:
        return JsonResponse({"detail": "Not found."}, status=404)

    try:
        stored_file = resume.file.storage.open(resume.file.name, "rb")
    except FileNotFoundError:
        return JsonResponse({"detail": "Not found."}, status=404)

    response = FileResponse(
        stored_file,
        as_attachment=True,
        filename=Path(resume.file.name).name,
        content_type="application/octet-stream",
    )
    response["Cache-Control"] = "private, no-store"
    return response


@api_login_required
@require_POST
def update_resume_fields(request, resume_id):
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None:
        return JsonResponse(
            {"detail": "Not found."},
            status=404,
        )

    form = ResumeFieldsForm(
        request.POST,
        instance=resume,
    )

    if not form.is_valid():
        return JsonResponse(
            {
                "detail": "Resume fields could not be saved.",
                "errors": {
                    field: list(errors)
                    for field, errors in form.errors.items()
                },
            },
            status=400,
        )

    # UPDATE only these columns: a full save() would revert is_default/file changed by a concurrent
    # request, or re-insert a resume that was deleted meanwhile
    Resume.objects.filter(pk=resume.pk).update(**form.cleaned_data)
    updated_resume = Resume.objects.filter(pk=resume.pk).first()
    if updated_resume is None:
        return JsonResponse({"detail": "Not found."}, status=404)

    return JsonResponse(
        serialize(updated_resume),
        status=200,
    )


@api_login_required
@require_POST
def parse_resume(request, resume_id):
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None:
        return JsonResponse(
            {"detail": "Not found."},
            status=404,
        )

    limit_error = check_resume_ai_limit(request.user)
    if limit_error is not None:
        return limit_error

    try:
        fields = parse_resume_fields(resume)
    except ResumeParseError:
        return JsonResponse(
            {
                "detail": (
                    "Resume parsing is unavailable right now. "
                    "Please try again later."
                )
            },
            status=503,
        )

    resume.skills = fields["skills"]
    resume.experience = fields["experience"]
    resume.education = fields["education"]
    resume.save(
        update_fields=[
            "skills",
            "experience",
            "education",
        ]
    )

    return JsonResponse(
        serialize(resume),
        status=200,
    )


@api_login_required
@require_http_methods(["GET", "POST"])
def resumes(request):
    """GET: the user's resumes. POST (multipart `file`): upload one."""
    if request.method == "POST":
        form = ResumeUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse(
                {
                    "detail": "Upload failed.",
                    "errors": {f: list(e) for f, e in form.errors.items()},
                },
                status=400,
            )

        with transaction.atomic():
            owner = get_user_model().objects.select_for_update().get(
                pk=request.user.pk,
            )
            resume_count = owner.resumes.count()
            max_resumes = settings.RESUME_MAX_FILES

            if resume_count >= max_resumes:
                return JsonResponse(
                    {
                        "detail": (
                            f"You can save up to {max_resumes} resumes. "
                            "Replace or delete one before uploading another."
                        ),
                    },
                    status=409,
                )

            resume = form.save(commit=False)
            resume.owner = owner  # never trust the client for ownership
            resume.is_default = resume_count == 0
            resume.save()

        return JsonResponse(serialize(resume), status=201)

    items = request.user.resumes.order_by("-uploaded_at")
    return JsonResponse({"results": [serialize(r) for r in items]})


@api_login_required
@require_POST
def set_default_resume(request, resume_id):
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None:
        return JsonResponse(
            {"detail": "Not found."},
            status=404,
        )

    with transaction.atomic():
        _lock_owner(request.user)  # two at once could otherwise leave two defaults
        # re-check under the lock BEFORE clearing the old default: returning 404 after the clear would
        # commit it and leave the account with no default at all
        if not request.user.resumes.filter(pk=resume.pk).exists():
            return JsonResponse({"detail": "Not found."}, status=404)  # deleted meanwhile
        request.user.resumes.filter(
            is_default=True,
        ).update(
            is_default=False,
        )
        request.user.resumes.filter(pk=resume.pk).update(is_default=True)
        resume.is_default = True

    return JsonResponse(
        serialize(resume),
        status=200,
    )


@api_login_required
@require_http_methods(["DELETE"])
def delete_resume(request, resume_id):
    """
    Deletes one resume owned by the logged-in user
    """
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None:
        return JsonResponse(
            {"detail": "Not found."},
            status=404,
        )

    file_name = resume.file.name
    storage = resume.file.storage

    with transaction.atomic():
        _lock_owner(request.user)
        resume = Resume.objects.filter(id=resume_id, owner=request.user).first()
        if resume is None:  # a concurrent delete won
            return JsonResponse({"detail": "Not found."}, status=404)
        was_default = resume.is_default
        resume.delete()

        if was_default:
            next_resume = request.user.resumes.order_by(
                "-uploaded_at",
                "-id",
            ).first()

            if next_resume is not None:
                next_resume.is_default = True
                next_resume.save(update_fields=["is_default"])

    def delete_file():
        storage.delete(file_name)

    transaction.on_commit(delete_file)

    return HttpResponse(status=204)


@api_login_required
@require_POST
def replace_resume(request, resume_id):
    """
    Replaces one resume owned by the logged-in user
    """
    resume = Resume.objects.filter(
        id=resume_id,
        owner=request.user,
    ).first()

    if resume is None:
        return JsonResponse(
            {"detail": "Not found."},
            status=404,
        )
    replacement_file = request.FILES.get("file")

    if replacement_file is None:
        return JsonResponse(
            {
                "detail": "Replacement failed.",
                "errors": {
                    "file": ["Please choose a resume file."],
                },
            },
            status=400,
        )
    with transaction.atomic():
        # lock and re-read, so a concurrent delete / set-default / field edit is not overwritten
        # by this request's stale copy (form.save() writes every column)
        _lock_owner(request.user)
        resume = Resume.objects.filter(id=resume_id, owner=request.user).first()
        if resume is None:
            return JsonResponse({"detail": "Not found."}, status=404)
        old_file_name = resume.file.name
        storage = resume.file.storage

        form = ResumeUploadForm(
            request.POST,
            request.FILES,
            instance=resume,
        )

        if not form.is_valid():
            return JsonResponse(
                {
                    "detail": "Replacement failed.",
                    "errors": {
                        field: list(errors)
                        for field, errors in form.errors.items()
                    },
                },
                status=400,
            )

        updated_resume = form.save()

        if old_file_name != updated_resume.file.name:
            def delete_old_file():
                storage.delete(old_file_name)
            transaction.on_commit(delete_old_file)
    return JsonResponse(
        serialize(updated_resume),
        status=200,
    )


@api_login_required
@require_POST
def resume_feedback(request, resume_id):
    """Generate AI feedback for one of the caller's resumes."""
    resume = Resume.objects.filter(id=resume_id, owner=request.user).first()
    if resume is None:
        return JsonResponse({"detail": "Not found."}, status=404)

    limit_error = check_resume_ai_limit(request.user)
    if limit_error is not None:
        return limit_error

    try:
        feedback = get_resume_feedback(resume)
    except ResumeFeedbackError:
        return JsonResponse(
            {"detail": "AI feedback is unavailable right now. Please try again later."},
            status=503,
        )
    # Service returns numbered plain text, one suggestion per line.
    suggestions = [ln.strip() for ln in feedback.splitlines() if ln.strip()]
    return JsonResponse(
        {"resume": serialize(resume), "feedback": feedback, "suggestions": suggestions}
    )
