import structlog
from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend

from apps.jobs.models import AuditLog
from .models import Host, HostBlock
from .serializers import HostSerializer, HostCreateSerializer, HostBlockSerializer, SetBlocksSerializer

logger = structlog.get_logger(__name__)


class HostViewSet(viewsets.ModelViewSet):
    queryset = Host.objects.prefetch_related("blocks").filter(is_active=True)
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["is_active"]

    def get_serializer_class(self):
        if self.action == "create":
            return HostCreateSerializer
        return HostSerializer

    @action(detail=True, methods=["put"], url_path="blocks")
    def set_blocks(self, request, pk=None):
        """
        PUT /hosts/{host_id}/blocks
        Replaces all blocks on the host atomically.
        """
        host = self.get_object()
        ser = SetBlocksSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        actor = request.headers.get("X-Actor", "api")
        new_blocks = ser.validated_data["blocks"]

        with transaction.atomic():
            host.blocks.all().delete()
            created = []
            for b in new_blocks:
                block = HostBlock.objects.create(
                    host=host,
                    command_type=b["command_type"],
                    reason=b.get("reason", ""),
                    created_by=b.get("created_by", actor),
                )
                created.append(block)

            AuditLog.record(
                action="blocks_set",
                object_type="host",
                object_id=host.id,
                actor=actor,
                hostname=host.hostname,
                blocks=[b["command_type"] for b in new_blocks],
            )

        logger.info("host_blocks_set", host=host.hostname, count=len(created))
        return Response(HostBlockSerializer(created, many=True).data)

    @action(detail=True, methods=["delete"], url_path=r"blocks/(?P<command_type>[^/.]+)")
    def remove_block(self, request, pk=None, command_type=None):
        """
        DELETE /hosts/{host_id}/blocks/{command_type}
        """
        host = self.get_object()
        actor = request.headers.get("X-Actor", "api")

        deleted, _ = host.blocks.filter(command_type=command_type).delete()
        if not deleted:
            return Response(
                {"detail": f"No block for command_type '{command_type}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        AuditLog.record(
            action="block_removed",
            object_type="host",
            object_id=host.id,
            actor=actor,
            hostname=host.hostname,
            command_type=command_type,
        )
        logger.info("host_block_removed", host=host.hostname, command_type=command_type)
        return Response(status=status.HTTP_204_NO_CONTENT)
