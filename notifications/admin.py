from django.contrib import admin

from notifications.models import (
    Delivery,
    Reminder,
    WebhookEvent,
)

WEBHOOK_EVENT_FIELDS = ('provider_event_id', 'payload', 'received_at', 'processed_at')


@admin.register(Reminder)
class ReminderAdmin(admin.ModelAdmin):
    """Admin listing for reminders."""

    list_display = ['deadline', 'channel', 'recipient', 'scheduled_at']


class WebhookEventInline(admin.TabularInline):
    """Read-only history of the provider events received for a delivery."""

    model = WebhookEvent
    fields = WEBHOOK_EVENT_FIELDS
    readonly_fields = WEBHOOK_EVENT_FIELDS
    extra = 0
    can_delete = False


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):
    """Admin listing for deliveries, filterable by status to spot stuck or failed sends."""

    list_display = ['delivery_id', 'reminder', 'status', 'attempts', 'updated_at']
    list_filter = ['status']
    inlines = [WebhookEventInline]


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    """Admin listing for received provider webhook events."""

    list_display = ['provider_event_id', 'delivery', 'received_at', 'processed_at']
