"""JSON auth endpoints for the React app, mounted under /api/auth/.

Errors are returned as 400 {"errors": {field_or___all__: [messages]}}.
"""
import base64
import hmac
import json
import secrets
import time
from datetime import timedelta

import pyotp
import qrcode
import qrcode.image.svg

from django.contrib.auth import authenticate, login, logout
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .forms import ProfileForm, VerifyCodeForm
from .models import EmailVerification, TwoFactor

# after this many wrong codes the code stops working (US1.3)
MAX_CODE_ATTEMPTS = 5
# a code only works for this long after it is emailed (US1.3)
CODE_LIFETIME = timedelta(minutes=10)
# at most one code email per this long, so nobody can flood an inbox (US1.3)
RESEND_COOLDOWN = timedelta(minutes=1)
# after the right password, the app code has to come within this long (US1.5)
MFA_LOGIN_WINDOW = timedelta(minutes=5)
# after MAX_CODE_ATTEMPTS wrong app codes in a row, codes are refused this long (US1.5)
MFA_LOCKOUT = timedelta(minutes=15)

User = get_user_model()


def is_profile_complete(user):
    return bool(user.first_name and user.last_name and user.email)


def _user_json(user):
    return {
        "id": user.id,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        # sign-up step 2 cannot be skipped: the frontend sends users here until True
        "profile_complete": is_profile_complete(user),
        # sign-up step 3 (US1.3): False until the emailed code is entered
        "email_verified": not EmailVerification.objects.filter(user=user).exists(),
    }


def _body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _errors(form_errors):
    return JsonResponse({"errors": form_errors}, status=400)


def _not_logged_in():
    return JsonResponse({"errors": {"__all__": ["Not logged in."]}}, status=401)


# Locks the user's row until the request's transaction ends, so two requests from
# the same user (e.g. two tabs, or a script) run one after the other. Without it,
# both could read the same wrong-code count or resend time before either saves.
def _lock_user(request):
    return User.objects.select_for_update().get(pk=request.user.pk)


@require_GET
@ensure_csrf_cookie
def csrf(request):
    # token in the body too: a cross-origin page can't read this API's cookie
    return JsonResponse({"detail": "ok", "csrfToken": get_token(request)})


@require_GET
def me(request):
    if not request.user.is_authenticated:
        return JsonResponse({"user": None})
    return JsonResponse({"user": _user_json(request.user)})


@require_POST
def login_view(request):
    data = _body(request)
    user = authenticate(request, username=data.get("username"), password=data.get("password"))
    if user is None:
        return _errors({"__all__": ["Please enter a correct username and password."]})
    if TwoFactor.objects.filter(user=user, enabled=True).exists():
        # US1.5: the password was right, but they aren't logged in until login_mfa gets the app code.
        # logout() first, so a session that was already logged in doesn't stay logged in meanwhile.
        logout(request)
        request.session["mfa_user"] = user.pk
        request.session["mfa_started"] = time.time()
        return JsonResponse({"user": None, "mfa_required": True})
    login(request, user)
    return JsonResponse({"user": _user_json(user)})


# Step 2 of logging in for users with two-step login on (US1.5): the 6-digit code from their app.
@require_POST
@transaction.atomic
def login_mfa(request):
    pk = request.session.get("mfa_user")
    started = request.session.get("mfa_started", 0)
    # locked so two guesses at once can't both read the same wrong-code count
    two_factor = TwoFactor.objects.select_for_update().select_related("user").filter(user_id=pk, enabled=True).first()
    if two_factor is None or time.time() - started > MFA_LOGIN_WINDOW.total_seconds():
        return _errors({"__all__": ["Your log-in timed out. Enter your password again."]})
    error = _code_error(two_factor, _body(request))
    if error:
        return _errors({"code": [error]})
    del request.session["mfa_user"], request.session["mfa_started"]
    login(request, two_factor.user, backend="django.contrib.auth.backends.ModelBackend")
    return JsonResponse({"user": _user_json(two_factor.user)})


@require_POST
def logout_view(request):
    logout(request)
    return JsonResponse({"user": None})


@require_POST
def signup(request):
    form = UserCreationForm(_body(request))
    if not form.is_valid():
        return _errors(form.errors)
    user = form.save()
    login(request, user)
    # remember they still owe steps 2 and 3 (ProfileStepMiddleware checks this)
    EmailVerification.objects.create(user=user)
    return JsonResponse({"user": _user_json(user)}, status=201)


@require_POST
@transaction.atomic
def signup_profile(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    user = _lock_user(request)
    # accounts from before US1.3 have no row and count as verified
    pending = EmailVerification.objects.filter(user=user).first()
    # Finished accounts can't use this: changing the email here would make a new,
    # unverified address count as verified.
    if pending is None and is_profile_complete(user):
        return _errors({"__all__": ["Your profile is already finished."]})
    code_sent = bool(pending and pending.code)
    old_email = user.email  # is_valid() below writes the new values onto user
    form = ProfileForm(_body(request), instance=user)
    if not form.is_valid():
        return _errors(form.errors)
    # On step 3 a typo'd email can be fixed, but the old code must stop working,
    # so a new one goes out, at most once a minute like Resend code.
    email_changed = form.cleaned_data["email"].lower() != old_email.lower()
    if code_sent and email_changed and timezone.now() - pending.sent_at < RESEND_COOLDOWN:
        return _errors({"email": ["Wait a minute before changing your email again."]})
    try:
        with transaction.atomic():
            user = form.save()
    except IntegrityError:
        # someone else saved the same email at the same moment; the
        # database's unique email index (migration 0003) stopped it
        return _errors({"email": ["An account with this email already exists."]})

    if settings.EMAIL_VERIFICATION:
        if not code_sent or email_changed:
            # next step: confirm the email with a code (US1.3)
            send_verification_code(user)
    elif pending is not None:
        pending.delete()
    return JsonResponse({"user": _user_json(user)})


# Makes a new random 6-digit code for the user and emails it to them (US1.3).
# Returns False (and sends nothing) if a code was emailed less than a minute ago.
def send_verification_code(user):
    pending = EmailVerification.objects.filter(user=user).first()
    if pending and pending.code and timezone.now() - pending.sent_at < RESEND_COOLDOWN:
        return False

    code = f"{secrets.randbelow(1000000):06d}"
    EmailVerification.objects.update_or_create(
        user=user, defaults={"code": code, "attempts": 0, "sent_at": timezone.now()}
    )
    send_mail(
        "Your Pathfinder verification code",
        f"Your Pathfinder verification code is {code}.",
        None,  # sent from DEFAULT_FROM_EMAIL
        [user.email],
    )
    return True


# Step 3 of sign-up (US1.3): the user sends the code from their email.
# The account only counts as activated once the right code is entered.
@require_POST
@transaction.atomic
def signup_verify(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    _lock_user(request)
    pending = EmailVerification.objects.filter(user=request.user).first()
    # nothing to verify (already done)
    if pending is None:
        return JsonResponse({"user": _user_json(request.user)})
    # no code yet means step 2 isn't done
    if not pending.code:
        return _errors({"__all__": ["Finish your profile first."]})

    form = VerifyCodeForm(_body(request))
    if not form.is_valid():
        return _errors(form.errors)

    if pending.attempts >= MAX_CODE_ATTEMPTS:
        msg = "Too many wrong codes. Click Resend code to get a new one."
    elif timezone.now() - pending.sent_at > CODE_LIFETIME:
        msg = "That code has expired. Click Resend code to get a new one."
    elif form.cleaned_data["code"].strip() == pending.code:
        pending.delete()
        return JsonResponse({"user": _user_json(request.user)})
    else:
        pending.attempts += 1
        pending.save()
        if pending.attempts >= MAX_CODE_ATTEMPTS:
            msg = "Too many wrong codes. Click Resend code to get a new one."
        else:
            msg = "That code is not correct. Check your email and try again."
    return _errors({"code": [msg]})


# The "Resend code" button on step 3 (US1.3).
@require_POST
@transaction.atomic
def signup_resend(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    _lock_user(request)
    pending = EmailVerification.objects.filter(user=request.user).first()
    if pending is None or not pending.code:
        return _errors({"__all__": ["There is no code to resend."]})
    if not send_verification_code(request.user):
        return JsonResponse({"detail": "We just sent you a code. Wait a minute before asking for another."}, status=429)
    return JsonResponse({"detail": "We emailed you a new code."})


# US1.4: find people by their real name (or username). Only finished accounts show up,
# and only the username and name are shared, never the email.
@require_GET
def people_search(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    # capped so one request can't build a huge query
    words = request.GET.get("q", "")[:100].split()[:5]
    if not words or len(" ".join(words)) < 2:
        return JsonResponse({"people": []})
    people = User.objects.filter(is_active=True, emailverification__isnull=True)
    # every word has to match the first name, last name or username ("ada love" finds Ada Lovelace)
    for word in words:
        people = people.filter(
            Q(first_name__icontains=word) | Q(last_name__icontains=word) | Q(username__icontains=word)
        )
    people = people.order_by("last_name", "first_name", "username")[:20]
    return JsonResponse({"people": [
        {"username": p.username, "first_name": p.first_name, "last_name": p.last_name} for p in people
    ]})


# US1.5: checks a 6-digit code from the user's authenticator app (two_factor must be locked
# with select_for_update). Returns an error message, or None if the code is right.
def _code_error(two_factor, data):
    form = VerifyCodeForm(data)
    code = form.cleaned_data["code"].strip() if form.is_valid() else ""
    now = timezone.now()
    if two_factor.attempts >= MAX_CODE_ATTEMPTS:
        if now - two_factor.last_failed_at < MFA_LOCKOUT:
            return "Too many wrong codes. Wait 15 minutes and try again."
        two_factor.attempts = 0
    totp = pyotp.TOTP(two_factor.secret)
    # the code from 30 seconds before or after also works, in case the phone's clock is a bit off
    for offset in (-1, 0, 1):
        if hmac.compare_digest(totp.at(now, counter_offset=offset).encode(), code.encode()):
            step = totp.timecode(now) + offset
            # a code that was already used doesn't work again (someone could have seen it)
            if step <= two_factor.last_step:
                return "That code was already used. Wait for the next one in your app."
            two_factor.last_step = step
            two_factor.attempts = 0
            two_factor.save()
            return None
    two_factor.attempts += 1
    two_factor.last_failed_at = now
    two_factor.save()
    return "That code is not correct. Check your authenticator app and try again."


# US1.5: the Security page asks whether two-step login is on.
@require_GET
def mfa_status(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    return JsonResponse({"enabled": TwoFactor.objects.filter(user=request.user, enabled=True).exists()})


# US1.5, turning it on, part 1: a new secret, shown as a QR code to scan with the app.
# It isn't on yet: mfa_enable turns it on once the app gives a right code.
# Asks for the password again, so someone with a stolen logged-in session can't put
# two-step login on their own phone and lock the real owner out.
@require_POST
@transaction.atomic
def mfa_setup(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    _lock_user(request)
    if TwoFactor.objects.filter(user=request.user, enabled=True).exists():
        return _errors({"__all__": ["Two-step login is already on."]})
    password = _body(request).get("password")
    if not isinstance(password, str) or not request.user.check_password(password):
        # capped, so a stolen session can't be used to guess the password: 5 wrong logs it out
        wrong = request.session.get("mfa_setup_wrong", 0) + 1
        if wrong >= MAX_CODE_ATTEMPTS:
            logout(request)
            return _errors({"__all__": ["Too many wrong passwords. Log in again."]})
        request.session["mfa_setup_wrong"] = wrong
        return _errors({"password": ["That password is not correct."]})
    request.session.pop("mfa_setup_wrong", None)
    secret = pyotp.random_base32()
    TwoFactor.objects.update_or_create(
        user=request.user, defaults={"secret": secret, "last_step": 0, "attempts": 0}
    )
    uri = pyotp.TOTP(secret).provisioning_uri(name=request.user.username, issuer_name="Pathfinder")
    svg = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage).to_string()
    return JsonResponse({"secret": secret, "qr": "data:image/svg+xml;base64," + base64.b64encode(svg).decode()})


# US1.5, turning it on, part 2: a right code proves the app is set up, so it's safe to require it.
@require_POST
@transaction.atomic
def mfa_enable(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    two_factor = TwoFactor.objects.select_for_update().filter(user=request.user, enabled=False).first()
    if two_factor is None:
        return _errors({"__all__": ["Start setup first."]})
    error = _code_error(two_factor, _body(request))
    if error:
        return _errors({"code": [error]})
    two_factor.enabled = True
    two_factor.save()
    return JsonResponse({"enabled": True})


# US1.5: turning it off needs a code too, so someone at an unlocked computer can't just switch it off.
@require_POST
@transaction.atomic
def mfa_disable(request):
    if not request.user.is_authenticated:
        return _not_logged_in()
    two_factor = TwoFactor.objects.select_for_update().filter(user=request.user, enabled=True).first()
    if two_factor is None:
        return _errors({"__all__": ["Two-step login is already off."]})
    error = _code_error(two_factor, _body(request))
    if error:
        return _errors({"code": [error]})
    two_factor.delete()
    return JsonResponse({"enabled": False})
