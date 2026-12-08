import uuid

from django.db import models

from matters.models import Deadline


class Channel(models.TextChoices):
    """Channels a reminder can be sent through."""

    EMAIL = 'email', 'Email'
    SMS = 'sms', 'SMS'


class DeliveryStatus(models.TextChoices):
    """Lifecycle of a delivery; it only moves forward, never back."""

    PENDING = 'pending', 'Pending'
    SENDING = 'sending', 'Sending'
    SENT = 'sent', 'Sent'
    DELIVERED = 'delivered', 'Delivered'
    FAILED = 'failed', 'Failed'


class Reminder(models.Model):
    """A message to send about a deadline at a given time."""

    deadline = models.ForeignKey(
        Deadline,
        on_delete=models.CASCADE,
        related_name='reminders',
    )
    days_before = models.PositiveSmallIntegerField()
    scheduled_at = models.DateTimeField()
    channel = models.CharField(max_length=16, choices=Channel.choices)
    recipient = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['scheduled_at'],
                name='reminder_scheduled_at_idx',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.channel} to {self.recipient} at {self.scheduled_at}'


class Delivery(models.Model):
    """The send job for a reminder: one row per reminder, retries increment attempts on the same row."""

    reminder = models.OneToOneField(
        Reminder,
        on_delete=models.CASCADE,
        related_name='delivery',
    )
    delivery_id = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    status = models.CharField(
        max_length=16,
        choices=DeliveryStatus.choices,
        default=DeliveryStatus.PENDING,
    )
    attempts = models.PositiveIntegerField(default=0)
    provider_message_id = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'deliveries'
        indexes = [
            models.Index(
                fields=['status'],
                name='delivery_status_idx',
            ),
        ]

    def __str__(self) -> str:
        return f'Delivery {self.delivery_id} ({self.status})'


class WebhookEvent(models.Model):
    """A delivery status event received from the provider, stored once per provider event id."""

    provider_event_id = models.CharField(max_length=255, unique=True)
    delivery = models.ForeignKey(
        Delivery,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='webhook_events',
    )
    payload = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f'WebhookEvent {self.provider_event_id}'
