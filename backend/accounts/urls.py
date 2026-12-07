from django.urls import path

from . import api

urlpatterns = [
    path("csrf", api.csrf),
    path("me", api.me),
    path("login", api.login_view),
    path("login/mfa", api.login_mfa),
    path("logout", api.logout_view),
    path("signup", api.signup),
    path("signup/profile", api.signup_profile),
    path("signup/verify", api.signup_verify),
    path("signup/resend", api.signup_resend),
    path("mfa", api.mfa_status),
    path("mfa/setup", api.mfa_setup),
    path("mfa/enable", api.mfa_enable),
    path("mfa/disable", api.mfa_disable),
]
