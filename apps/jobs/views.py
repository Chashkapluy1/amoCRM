import hashlib
import json
import structlog
from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from django_filters import rest_framework as filters
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .models import (
    Job, Execution, ExecutionLog, AuditLog,
    JobStatus, ExecutionStatus,
)
from .serializers import (
    JobSerializer, JobCreateSerializer,
    ExecutionSerializer, ExecutionLogSerializer,
    ApproveRejectSerializer, AuditLogSerializer,
)
from .services import create_job, approve_job, reject_job, cancel_job

logger = structlog.get_logger(__name__)


class WebhookJobView:
    pass  # defined below as a function-based view for clarity


from rest_framework.views import APIView


class WebhookReceiveView(APIView):
    """
    POST /webhook/jobs

    Accepts jobs from external systems.
    Idempotency: same external_id + signature is deduplicated — returns existing job.
    Responds fast: creates job record synchronously, dispatches async via outbox.
    """

    def post(self, request):
        ser = JobCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        actor = request.headers.get("X-Actor", request.META.get("REMOTE_ADDR", "unknown"))

        try:
            job = create_job(ser.validated_data, actor=actor)
            structlog.contextvars.bind_contextvars(job_id=str(job.id))
            logger.info("webhook_job_received", external_id=job.external_id)
            return Response(
                {"job_id": str(job.id), "status": job.status},
                status=status.HTTP_202_ACCEPTED,
            )

        except IntegrityError:
            # Duplicate external_id — return existing job (idempotent)
            existing = Job.objects.get(external_id=ser.validated_data["external_id"])
            logger.info("webhook_duplicate", external_id=existing.external_id)
            return Response(
                {"job_id": str(existing.id), "status": existing.status, "duplicate": True},
                status=status.HTTP_200_OK,
            )


class ExecutionFilter(filters.FilterSet):
    status = filters.MultipleChoiceFilter(choices=ExecutionStatus.choices)
    host = filters.CharFilter(field_name="host__hostname", lookup_expr="icontains")

    class Meta:
        model = Execution
        fields = ["status", "host"]


class JobViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Job.objects.select_related("approval").order_by("-created_at")
    serializer_class = JobSerializer
    filterset_fields = ["status", "command_type", "priority"]
    ordering_fields = ["created_at", "updated_at"]

    @action(detail=True, methods=["get"], url_path="executions")
    def executions(self, request, pk=None):
        job = self.get_object()
        qs = job.executions.select_related("host").order_by("-created_at")

        # Filter by status
        status_filter = request.query_params.getlist("status")
        if status_filter:
            qs = qs.filter(status__in=status_filter)

        host_filter = request.query_params.get("host")
        if host_filter:
            qs = qs.filter(host__hostname__icontains=host_filter)

        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ExecutionSerializer(page, many=True).data)
        return Response(ExecutionSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, pk=None):
        job = self.get_object()
        if job.status != JobStatus.WAIT_APPROVAL:
            return Response(
                {"detail": f"Job is not waiting for approval (status: {job.status})."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ser = ApproveRejectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        actor = request.headers.get("X-Actor", ser.validated_data.get("reviewed_by", "api"))
        try:
            job = approve_job(
                job,
                reviewed_by=ser.validated_data.get("reviewed_by") or actor,
                comment=ser.validated_data.get("comment", ""),
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(JobSerializer(job).data)

    @action(detail=True, methods=["post"], url_path="reject")
    def reject(self, request, pk=None):
        job = self.get_object()
        if job.status != JobStatus.WAIT_APPROVAL:
            return Response(
                {"detail": f"Job is not waiting for approval (status: {job.status})."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ser = ApproveRejectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        actor = request.headers.get("X-Actor", ser.validated_data.get("reviewed_by", "api"))
        try:
            job = reject_job(
                job,
                reviewed_by=ser.validated_data.get("reviewed_by") or actor,
                comment=ser.validated_data.get("comment", ""),
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(JobSerializer(job).data)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        job = self.get_object()
        actor = request.headers.get("X-Actor", "api")
        try:
            job = cancel_job(job, cancelled_by=actor)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(JobSerializer(job).data)


class ExecutionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Execution.objects.select_related("job", "host").order_by("-created_at")
    serializer_class = ExecutionSerializer
    filterset_class = ExecutionFilter
    ordering_fields = ["created_at", "started_at", "finished_at"]

    @action(detail=True, methods=["get"], url_path="logs")
    def logs(self, request, pk=None):
        execution = self.get_object()
        qs = execution.logs.order_by("timestamp")
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ExecutionLogSerializer(page, many=True).data)
        return Response(ExecutionLogSerializer(qs, many=True).data)


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditLog.objects.order_by("-timestamp")
    serializer_class = AuditLogSerializer
    filterset_fields = ["action", "object_type", "object_id", "actor"]
    ordering_fields = ["timestamp"]
