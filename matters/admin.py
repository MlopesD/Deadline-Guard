from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from matters.models import (
    Deadline,
    Matter,
    User,
)

admin.site.register(User, UserAdmin)


@admin.register(Matter)
class MatterAdmin(admin.ModelAdmin):
    """Admin listing for matters."""

    list_display = ['reference', 'title', 'division', 'owner', 'created_at']


@admin.register(Deadline)
class DeadlineAdmin(admin.ModelAdmin):
    """Admin listing for deadlines, showing the original and adjusted dates side by side."""

    list_display = ['matter', 'due_date', 'effective_due_date', 'is_unverified']
