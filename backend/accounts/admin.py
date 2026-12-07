from django.contrib import admin

from .models import TwoFactor


# US1.5: if someone loses their phone, an admin deletes their row here to turn two-step login off.
@admin.register(TwoFactor)
class TwoFactorAdmin(admin.ModelAdmin):
    list_display = ("user", "enabled")
    fields = ("user", "enabled")
    readonly_fields = ("user", "enabled")
