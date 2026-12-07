from django.contrib import admin

from notifications.models import (
    Delivery,
    Reminder,
    WebhookEvent,
)


@admin.register(Reminder)
class ReminderAdmin(admin.ModelAdmin):
    """Admin listing for reminders."""

    list_display = ['deadline', 'channel', 'recipient', 'scheduled_at']


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):
    """Admin listing for deliveries, filterable by status to spot stuck or failed sends."""

    list_display = ['delivery_id', 'reminder', 'status', 'attempts', 'updated_at']
    list_filter = ['status']


@admin.register(WebhookEvent)
class WebhookEventAdmin(admin.ModelAdmin):
    """Admin listing for received provider webhook events."""

    list_display = ['provider_event_id', 'received_at', 'processed_at']
