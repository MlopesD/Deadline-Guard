import datetime
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from matters.models import (
    Deadline,
    Matter,
)
from matters.services.deadlines import (
    ReminderRequest,
    create_deadline,
)
from notifications.api.serializers import (
    ReminderInputSerializer,
    ReminderSerializer,
)


class MatterSerializer(serializers.ModelSerializer):
    """A matter, as listed and created."""

    class Meta:
        model = Matter
        fields = [
            'id',
            'reference',
            'title',
            'division',
            'created_at',
        ]


class DeadlineSummarySerializer(serializers.ModelSerializer):
    """A deadline inside a matter's detail."""

    class Meta:
        model = Deadline
        fields = [
            'id',
            'due_date',
            'effective_due_date',
            'is_unverified',
        ]


class MatterDetailSerializer(MatterSerializer):
    """A matter with its deadlines."""

    deadlines = DeadlineSummarySerializer(
        many=True,
        read_only=True,
    )

    class Meta(MatterSerializer.Meta):
        fields = [
            *MatterSerializer.Meta.fields,
            'deadlines',
        ]


class DeadlineSerializer(serializers.ModelSerializer):
    """A deadline with its reminders, as returned by the API."""

    reminders = ReminderSerializer(
        many=True,
        read_only=True,
    )

    class Meta:
        model = Deadline
        fields = [
            'id',
            'matter',
            'due_date',
            'effective_due_date',
            'is_unverified',
            'reminders',
            'created_at'
        ]


class DeadlineCreateSerializer(serializers.Serializer):
    """Request body to create a deadline on one of the user's matters, with its reminders."""

    matter = serializers.PrimaryKeyRelatedField(queryset=Matter.objects.all())
    due_date = serializers.DateField()
    reminders: serializers.ListSerializer[dict[str, Any]] = serializers.ListSerializer(
        child=ReminderInputSerializer(),
        required=False,
        max_length=10,
    )

    def validate_matter(self, matter: Matter) -> Matter:
        """Reject matters owned by someone else with the same error as a missing one, so ids do not leak.

        Args:
            matter: The matter the id refers to.

        Returns:
            The matter, if the requesting user owns it.
            matter: Matter(reference='TM-2026-001')

        Raises:
            serializers.ValidationError: If the user does not own the matter.
        """
        if matter.owner_id != self.context['request'].user.pk:
            raise serializers.ValidationError(f'Invalid pk "{matter.pk}" - object does not exist.')
        return matter

    def validate_due_date(self, due_date: datetime.date) -> datetime.date:
        """Reject due dates that have already passed.

        Args:
            due_date: Due date as entered.

        Returns:
            The same date.
            due_date: datetime.date(2026, 12, 25)

        Raises:
            serializers.ValidationError: If the date is before today.
        """
        if due_date < timezone.localdate():
            raise serializers.ValidationError('Due date cannot be in the past.')
        return due_date

    def create(self, validated_data: dict[str, Any]) -> Deadline:
        """Create the deadline and its reminders.

        Args:
            validated_data: Validated request body.

        Returns:
            The saved deadline.
            deadline: Deadline(due_date=datetime.date(2026, 12, 25), effective_due_date=datetime.date(2026, 12, 29))
        """
        return create_deadline(
            matter=validated_data['matter'],
            due_date=validated_data['due_date'],
            reminders=[ReminderRequest(**reminder) for reminder in validated_data.get('reminders', [])],
        )
