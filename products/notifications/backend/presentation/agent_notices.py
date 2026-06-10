from django.db.models import Q
from django.utils import timezone

from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.request import Request
from rest_framework.response import Response

from posthog.api.routing import TeamAndOrgViewSetMixin

from products.notifications.backend.models import AgentNotice
from products.notifications.backend.presentation.serializers import AgentNoticeSerializer

_MAX_NOTICES = 5


class AgentNoticeViewSet(TeamAndOrgViewSetMixin, viewsets.GenericViewSet):
    """Read-only feed of staff-authored notices for the project's AI agent sessions."""

    scope_object = "project"
    serializer_class = AgentNoticeSerializer
    pagination_class = None

    @extend_schema(
        responses={200: AgentNoticeSerializer(many=True)},
        description=(
            "Active agent notices for this project (staff-authored, time-windowed), "
            f"newest first, capped at {_MAX_NOTICES}."
        ),
    )
    def list(self, request: Request, **kwargs) -> Response:
        now = timezone.now()
        # unscoped() is deliberate: broadcast notices (team NULL) are excluded by the
        # fail-closed manager, so we escape it and filter by team explicitly instead.
        notices = (
            AgentNotice.objects.unscoped()
            .filter(
                Q(team_id=self.team.id) | Q(team__isnull=True),
                is_active=True,
                starts_at__lte=now,
                expires_at__gt=now,
            )
            .order_by("-starts_at")[:_MAX_NOTICES]
        )
        return Response(AgentNoticeSerializer(notices, many=True).data)
