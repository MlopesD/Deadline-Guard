from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Custom user model, identical to Django's default user for now."""


class Division(models.TextChoices):
    """UK bank holiday divisions, matching the keys of the GOV.UK bank-holidays feed."""

    ENGLAND_AND_WALES = 'england-and-wales', 'England and Wales'
    SCOTLAND = 'scotland', 'Scotland'
    NORTHERN_IRELAND = 'northern-ireland', 'Northern Ireland'


class Matter(models.Model):
    """A case or file that owns deadlines; its division decides which bank holidays apply."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='matters',
    )
    title = models.CharField(max_length=255)
    reference = models.CharField(max_length=64, unique=True)
    division = models.CharField(max_length=32, choices=Division.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'{self.reference}: {self.title}'


class Deadline(models.Model):
    """A due date for a matter, plus the business-day-adjusted date reminders are based on."""

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name='deadlines',
    )
    due_date = models.DateField()
    effective_due_date = models.DateField(null=True, blank=True)
    is_unverified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['matter', 'effective_due_date'],
                name='deadline_matter_effective_idx',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.matter.reference} due {self.due_date}'
