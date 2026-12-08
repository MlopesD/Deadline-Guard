from django.db.models import (
    Prefetch,
    QuerySet,
)
from rest_framework import (
    mixins,
    serializers,
    status,
    viewsets,
)
from rest_framework.request import Request
from rest_framework.response import Response

from config.api_params import id_query_param
from matters.api.serializers import (
    DeadlineCreateSerializer,
    DeadlineSerializer,
    MatterDetailSerializer,
    MatterSerializer,
)
from matters.models import (
    Deadline,
    Matter,
)
from matters.tasks import refresh_effective_due_dates
from notifications.models import Reminder


class MatterViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Create and read the requesting user's matters; other users' matters do not exist for them."""

    def get_queryset(self) -> QuerySet[Matter]:
        """The user's matters, with their deadlines loaded in one extra query for the detail view.

        Returns:
            Matters owned by the requesting user, ordered by reference.
            matters: <QuerySet [<Matter: TM-2026-001: Trademark renewal>]>
        """
        matters = Matter.objects.filter(owner_id=self.request.user.pk).order_by('reference')
        if self.action == 'retrieve':
            return matters.prefetch_related(
                Prefetch(
                    'deadlines',
                    queryset=Deadline.objects.order_by('effective_due_date', 'due_date', 'id'),
                ),
            )
        return matters

    def get_serializer_class(self) -> type[serializers.BaseSerializer]:
        """The detail view includes deadlines; list and create do not.

        Returns:
            The serializer class for the current action.
            serializer_class: MatterDetailSerializer
        """
        if self.action == 'retrieve':
            return MatterDetailSerializer
        return MatterSerializer

    def perform_create(self, serializer: serializers.BaseSerializer) -> None:
        """Save a new matter as owned by the requesting user.

        Args:
            serializer: The validated matter serializer.
        """
        serializer.save(owner=self.request.user)


class DeadlineViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Create and read deadlines on the requesting user's matters; filter the list with ?matter=<id>."""

    def get_queryset(self) -> QuerySet[Deadline]:
        """The user's deadlines with reminders and their deliveries, in a fixed number of queries.

        Returns:
            Deadlines on matters owned by the requesting user, soonest effective date first.
            deadlines: <QuerySet [<Deadline: TM-2026-001 due 2026-12-25>]>
        """
        deadlines = (
            Deadline.objects.filter(matter__owner_id=self.request.user.pk)
            .prefetch_related(
                Prefetch(
                    'reminders',
                    queryset=Reminder.objects.select_related('delivery').order_by('scheduled_at', 'id'),
                ),
            )
            .order_by('effective_due_date', 'due_date', 'id')
        )
        matter_id = id_query_param(
            request=self.request,
            param_name='matter',
        )
        if matter_id:
            deadlines = deadlines.filter(matter_id=matter_id)
        return deadlines

    def get_serializer_class(self) -> type[serializers.BaseSerializer]:
        """Creation takes reminders as input; responses show the scheduled reminders.

        Returns:
            The serializer class for the current action.
            serializer_class: DeadlineSerializer
        """
        if self.action == 'create':
            return DeadlineCreateSerializer
        return DeadlineSerializer

    def create(self, request: Request) -> Response:
        """Create a deadline with its reminders and return it in the read format.

        When no holiday data is cached, the deadline is stored without an effective date and a background task
        computes it, so the request never waits on GOV.UK.

        Args:
            request: Body with matter, due_date and an optional list of reminders.

        Returns:
            201 with the deadline and its scheduled reminders.
            response: Response({'id': 1, 'due_date': '2026-12-25', 'effective_due_date': '2026-12-29', ...}, status=201)
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        deadline = serializer.save()
        response_data = DeadlineSerializer(self.get_queryset().get(pk=deadline.pk)).data

        # If the effective date is not yet known, a background task will compute it and reschedule the reminders.
        if not deadline.effective_due_date:
            refresh_effective_due_dates.delay()

        return Response(
            response_data,
            status=status.HTTP_201_CREATED,
        )
