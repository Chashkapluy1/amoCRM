import uuid
from django.db import models
from django.utils import timezone
from apps.core.models import UUIDModel


class CommandType(models.TextChoices):
    PING = "PING", "Ping"
    RESTART_SERVICE = "RESTART_SERVICE", "Restart Service"
    DEPLOY = "DEPLOY", "Deploy"
    RUN_SCRIPT = "RUN_SCRIPT", "Run Script"


# Commands that require approval before execution
APPROVAL_REQUIRED_COMMANDS = {
    CommandType.RESTART_SERVICE,
    CommandType.DEPLOY,
}


class JobStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"         # just created
    WAIT_APPROVAL = "WAIT_APPROVAL", "Waiting for Approval"
    RUNNING = "RUNNING", "Running"
    COMPLETED = "COMPLETED", "Completed"   # all executions finished
    CANCELLED = "CANCELLED", "Cancelled"
    FAILED = "FAILED", "Failed"            # all/most executions failed


class ExecutionStatus(models.TextChoices):
    NEW = "NEW", "New"
    WAIT_APPROVAL = "WAIT_APPROVAL", "Waiting for Approval"
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    SUCCESS = "SUCCESS", "Success"
    FAILED = "FAILED", "Failed"
    CANCELLED = "CANCELLED", "Cancelled"
    TIMEOUT = "TIMEOUT", "Timeout"
    BLOCKED = "BLOCKED", "Blocked"


class ApprovalStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Rejected"


class Job(UUIDModel):
    """
    A job represents a request to run a command on one or more hosts.
    Comes from external systems via webhook.
    """
    external_id = models.CharField(max_length=255, unique=True, db_index=True)
    command_type = models.CharField(max_length=100, choices=CommandType.choices, db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    # Host selector: {"host_ids": [...]} or {"tags": {"role": "db", "dc": "ams"}}
    host_selector = models.JSONField()
    status = models.CharField(
        max_length=20,
        choices=JobStatus.choices,
        default=JobStatus.PENDING,
        db_index=True,
    )
    priority = models.CharField(
        max_length=20,
        choices=[("normal", "Normal"), ("emergency", "Emergency")],
        default="normal",
        db_index=True,
    )
    # SLA deadline: if set, executions not finished by this time → TIMEOUT
    deadline = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "jobs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["command_type", "status"]),
        ]

    def __str__(self):
        return f"Job({self.command_type}, {self.status})"

    @property
    def requires_approval(self) -> bool:
        return self.command_type in APPROVAL_REQUIRED_COMMANDS

    @property
    def celery_queue(self) -> str:
        return "high_priority" if self.priority == "emergency" else "default"

    def get_aggregate_status(self) -> dict:
        from django.db.models import Count
        counts = (
            self.executions.values("status")
            .annotate(count=Count("id"))
        )
        result = {s: 0 for s in ExecutionStatus.values}
        for row in counts:
            result[row["status"]] = row["count"]
        total = sum(result.values())
        return {"total": total, "by_status": result}


class Execution(UUIDModel):
    """
    Represents execution of a Job on a single Host.
    One Job → many Executions (one per host).
    """
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="executions")
    host = models.ForeignKey("hosts.Host", on_delete=models.CASCADE, related_name="executions")
    status = models.CharField(
        max_length=20,
        choices=ExecutionStatus.choices,
        default=ExecutionStatus.NEW,
        db_index=True,
    )
    attempt = models.PositiveSmallIntegerField(default=0)
    max_retries = models.PositiveSmallIntegerField(default=3)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Celery task id for tracking
    celery_task_id = models.CharField(max_length=255, blank=True, db_index=True)
    # Output / error from agent
    output = models.TextField(blank=True)
    error_message = models.TextField(blank=True)

    class Meta:
        db_table = "executions"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["job", "status"]),
            models.Index(fields=["host", "status"]),
            models.Index(fields=["status", "created_at"]),
        ]
        # Prevent duplicate execution of same job on same host
        unique_together = [("job", "host")]

    def __str__(self):
        return f"Execution({self.job_id}, {self.host}, {self.status})"

    def can_retry(self) -> bool:
        return (
            self.status in (ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT)
            and self.attempt < self.max_retries
        )


class ExecutionLog(models.Model):
    """Append-only log entries for an execution."""
    id = models.BigAutoField(primary_key=True)
    execution = models.ForeignKey(Execution, on_delete=models.CASCADE, related_name="logs")
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    level = models.CharField(max_length=10, default="INFO")  # INFO, ERROR, DEBUG
    message = models.TextField()

    class Meta:
        db_table = "execution_logs"
        ordering = ["timestamp"]


class Approval(UUIDModel):
    """Approval record for a Job requiring manual sign-off."""
    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="approval")
    status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.PENDING,
        db_index=True,
    )
    reviewed_by = models.CharField(max_length=255, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)

    class Meta:
        db_table = "approvals"

    def __str__(self):
        return f"Approval({self.job_id}, {self.status})"


class OutboxEvent(models.Model):
    """
    Transactional outbox pattern: events written in same DB transaction as model changes,
    then picked up by a worker to dispatch to Celery.
    Ensures at-least-once delivery without dual-write problems.
    """
    id = models.BigAutoField(primary_key=True)
    event_type = models.CharField(max_length=100, db_index=True)
    # Reference to the related object
    object_id = models.CharField(max_length=36, db_index=True)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    error = models.TextField(blank=True)
    retry_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "outbox_events"
        indexes = [
            models.Index(fields=["processed_at", "created_at"]),
        ]


class AuditLog(models.Model):
    """
    Immutable audit trail for key actions:
    webhook received, approval granted/rejected, block set/removed, job cancelled.
    """
    id = models.BigAutoField(primary_key=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    action = models.CharField(max_length=100, db_index=True)
    actor = models.CharField(max_length=255, blank=True)  # who did it (user/system/IP)
    object_type = models.CharField(max_length=50)         # "job", "host", "execution"
    object_id = models.CharField(max_length=36, db_index=True)
    details = models.JSONField(default=dict)

    class Meta:
        db_table = "audit_logs"
        ordering = ["-timestamp"]

    @classmethod
    def record(cls, action: str, object_type: str, object_id: str,
               actor: str = "system", **details):
        return cls.objects.create(
            action=action,
            actor=actor,
            object_type=object_type,
            object_id=str(object_id),
            details=details,
        )
