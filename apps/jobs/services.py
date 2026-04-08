"""
Service layer for job/execution business logic.
Keeps views thin and logic testable.
"""
import structlog
from django.db import transaction
from django.utils import timezone

from apps.hosts.selector import resolve_hosts
from .models import (
    Job, Execution, Approval, OutboxEvent, AuditLog,
    JobStatus, ExecutionStatus, ApprovalStatus, APPROVAL_REQUIRED_COMMANDS,
)

logger = structlog.get_logger(__name__)

CHUNK_SIZE = 100  # will be overridden by settings in tasks


def create_job(validated_data: dict, actor: str = "webhook") -> Job:
    """
    Create a Job and schedule execution dispatch via outbox.
    Entire operation is atomic: job + outbox event written together.
    """
    with transaction.atomic():
        job = Job.objects.create(**validated_data)

        if job.requires_approval:
            job.status = JobStatus.WAIT_APPROVAL
            job.save(update_fields=["status", "updated_at"])
            Approval.objects.create(job=job)

        # Write outbox event — picked up by outbox worker to dispatch Celery tasks
        OutboxEvent.objects.create(
            event_type="job_created",
            object_id=str(job.id),
            payload={"job_id": str(job.id)},
        )

        AuditLog.record(
            action="job_created",
            object_type="job",
            object_id=job.id,
            actor=actor,
            command_type=job.command_type,
            external_id=job.external_id,
            requires_approval=job.requires_approval,
        )

    logger.info("job_created", job_id=str(job.id), command_type=job.command_type,
                requires_approval=job.requires_approval)
    return job


def approve_job(job: Job, reviewed_by: str, comment: str = "") -> Job:
    with transaction.atomic():
        approval = job.approval
        if approval.status != ApprovalStatus.PENDING:
            raise ValueError(f"Approval already in state '{approval.status}'.")

        approval.status = ApprovalStatus.APPROVED
        approval.reviewed_by = reviewed_by
        approval.reviewed_at = timezone.now()
        approval.comment = comment
        approval.save()

        job.status = JobStatus.RUNNING
        job.save(update_fields=["status", "updated_at"])

        # Trigger execution dispatch via outbox
        OutboxEvent.objects.create(
            event_type="job_approved",
            object_id=str(job.id),
            payload={"job_id": str(job.id)},
        )

        AuditLog.record(
            action="job_approved",
            object_type="job",
            object_id=job.id,
            actor=reviewed_by,
            comment=comment,
        )

    logger.info("job_approved", job_id=str(job.id), reviewed_by=reviewed_by)
    return job


def reject_job(job: Job, reviewed_by: str, comment: str = "") -> Job:
    with transaction.atomic():
        approval = job.approval
        if approval.status != ApprovalStatus.PENDING:
            raise ValueError(f"Approval already in state '{approval.status}'.")

        approval.status = ApprovalStatus.REJECTED
        approval.reviewed_by = reviewed_by
        approval.reviewed_at = timezone.now()
        approval.comment = comment
        approval.save()

        # Cancel all pending executions
        job.executions.filter(
            status__in=[ExecutionStatus.NEW, ExecutionStatus.WAIT_APPROVAL]
        ).update(status=ExecutionStatus.CANCELLED, updated_at=timezone.now())

        job.status = JobStatus.CANCELLED
        job.save(update_fields=["status", "updated_at"])

        AuditLog.record(
            action="job_rejected",
            object_type="job",
            object_id=job.id,
            actor=reviewed_by,
            comment=comment,
        )

    logger.info("job_rejected", job_id=str(job.id))
    return job


def cancel_job(job: Job, cancelled_by: str) -> Job:
    """
    Cancel a job and all non-terminal executions.
    RUNNING executions are marked CANCELLED — the worker checks this before sending to agent.
    """
    terminal = {
        ExecutionStatus.SUCCESS, ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED, ExecutionStatus.TIMEOUT,
    }
    with transaction.atomic():
        if job.status in (JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.FAILED):
            raise ValueError(f"Cannot cancel job in state '{job.status}'.")

        job.executions.exclude(status__in=list(terminal)).update(
            status=ExecutionStatus.CANCELLED,
            updated_at=timezone.now(),
        )

        job.status = JobStatus.CANCELLED
        job.cancelled_at = timezone.now()
        job.cancelled_by = cancelled_by
        job.save(update_fields=["status", "cancelled_at", "cancelled_by", "updated_at"])

        AuditLog.record(
            action="job_cancelled",
            object_type="job",
            object_id=job.id,
            actor=cancelled_by,
        )

    logger.info("job_cancelled", job_id=str(job.id), cancelled_by=cancelled_by)
    return job


def dispatch_executions(job: Job, chunk_size: int = CHUNK_SIZE):
    """
    Resolve hosts, create Execution rows in chunks, enqueue Celery tasks.
    Chunking prevents blowing up DB/queue for 1000+ hosts.
    """
    from django.conf import settings
    chunk_size = getattr(settings, "EXECUTION_CHUNK_SIZE", chunk_size)

    hosts = list(resolve_hosts(job.host_selector).only("id", "hostname"))
    if not hosts:
        logger.warning("no_hosts_resolved", job_id=str(job.id),
                       selector=job.host_selector)
        job.status = JobStatus.FAILED
        job.save(update_fields=["status", "updated_at"])
        return

    logger.info("dispatch_executions", job_id=str(job.id), host_count=len(hosts))

    from .tasks import run_execution
    max_retries = getattr(settings, "EXECUTION_MAX_RETRIES", 3)

    for i in range(0, len(hosts), chunk_size):
        chunk = hosts[i: i + chunk_size]
        with transaction.atomic():
            for host in chunk:
                # Skip hosts with block for this command type
                if host.has_block(job.command_type):
                    Execution.objects.get_or_create(
                        job=job,
                        host=host,
                        defaults={
                            "status": ExecutionStatus.BLOCKED,
                            "max_retries": max_retries,
                        },
                    )
                    logger.info("execution_blocked", job_id=str(job.id),
                                host=host.hostname, command_type=job.command_type)
                    continue

                initial_status = (
                    ExecutionStatus.WAIT_APPROVAL
                    if job.requires_approval
                    else ExecutionStatus.QUEUED
                )
                execution, created = Execution.objects.get_or_create(
                    job=job,
                    host=host,
                    defaults={
                        "status": initial_status,
                        "max_retries": max_retries,
                    },
                )
                if created and initial_status == ExecutionStatus.QUEUED:
                    execution_id = str(execution.id)

                    def _enqueue(exec_id=execution_id, job_queue=job.celery_queue):
                        result = run_execution.apply_async(
                            args=[exec_id],
                            queue=job_queue,
                            countdown=0,
                        )
                        Execution.objects.filter(id=exec_id).update(celery_task_id=result.id)

                    transaction.on_commit(_enqueue)

    # Update job status
    if job.status == JobStatus.PENDING:
        job.status = JobStatus.RUNNING
        job.save(update_fields=["status", "updated_at"])


def enqueue_approved_executions(job: Job):
    """After approval, enqueue all WAIT_APPROVAL executions."""
    from .tasks import run_execution

    executions = job.executions.filter(status=ExecutionStatus.WAIT_APPROVAL)
    for execution in executions:
        with transaction.atomic():
            execution.status = ExecutionStatus.QUEUED
            execution.save(update_fields=["status", "updated_at"])
            execution_id = str(execution.id)

            def _enqueue(exec_id=execution_id, job_queue=job.celery_queue):
                result = run_execution.apply_async(
                    args=[exec_id],
                    queue=job_queue,
                )
                Execution.objects.filter(id=exec_id).update(celery_task_id=result.id)

            transaction.on_commit(_enqueue)


def update_job_completion(job: Job):
    """
    Check if all executions are terminal; update job status accordingly.
    Called after each execution completes.
    """
    from django.db.models import Q
    non_terminal = job.executions.filter(
        ~Q(status__in=[
            ExecutionStatus.SUCCESS, ExecutionStatus.FAILED,
            ExecutionStatus.CANCELLED, ExecutionStatus.TIMEOUT,
            ExecutionStatus.BLOCKED,
        ])
    ).exists()

    if non_terminal:
        return  # still running

    has_success = job.executions.filter(status=ExecutionStatus.SUCCESS).exists()
    has_failure = job.executions.filter(
        status__in=[ExecutionStatus.FAILED, ExecutionStatus.TIMEOUT]
    ).exists()

    if has_success and not has_failure:
        new_status = JobStatus.COMPLETED
    elif has_failure and not has_success:
        new_status = JobStatus.FAILED
    else:
        new_status = JobStatus.COMPLETED  # partial success — completed with some failures

    job.status = new_status
    job.save(update_fields=["status", "updated_at"])
    logger.info("job_finished", job_id=str(job.id), status=new_status)
