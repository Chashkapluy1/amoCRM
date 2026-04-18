"""
Celery tasks for execution workers and outbox processor.

Key design decisions:
- run_execution uses SELECT FOR UPDATE to prevent two workers executing same row
- Outbox processor polls DB for unprocessed events (transactional reliability)
- Retries use exponential backoff, distinguishing network vs permanent errors
- Timeout enforcement via Celery soft_time_limit
"""
import structlog
from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import transaction
from django.db import DatabaseError
from django.utils import timezone

from .models import (
    Execution, ExecutionStatus, ExecutionLog,
    OutboxEvent, Job, JobStatus,
)

logger = structlog.get_logger(__name__)

NETWORK_ERROR_CODES = {408, 502, 503, 504}  # retryable HTTP errors
TIMEOUT_SECONDS = getattr(settings, "EXECUTION_TIMEOUT", 300)
RETRY_BACKOFF = getattr(settings, "EXECUTION_RETRY_BACKOFF", 60)


@shared_task(
    bind=True,
    max_retries=0,  # We handle retries manually for fine-grained control
    soft_time_limit=TIMEOUT_SECONDS,
    acks_late=True,
    queue="default",
)
def run_execution(self, execution_id: str):
    """
    Execute a single Execution on its assigned host via the agent.

    Concurrency safety: SELECT FOR UPDATE ensures only one worker
    processes this execution at a time (no double-execution).
    """
    structlog.contextvars.bind_contextvars(execution_id=execution_id)

    try:
        with transaction.atomic():
            try:
                execution = (
                    Execution.objects
                    .select_for_update(nowait=True)
                    .select_related("job", "host")
                    .get(id=execution_id)
                )
            except Execution.DoesNotExist:
                logger.error("execution_not_found", execution_id=execution_id)
                return
            except DatabaseError as exc:
                msg = str(exc).lower()
                # MySQL backend in Django may not support NOWAIT flag directly.
                if "nowait" in msg and "support" in msg:
                    execution = (
                        Execution.objects
                        .select_for_update()
                        .select_related("job", "host")
                        .get(id=execution_id)
                    )
                else:
                    # Another worker likely holds lock. Requeue shortly so the
                    # execution is not left stuck in QUEUED if this was the only task.
                    logger.warning(
                        "execution_locked_by_another_worker",
                        execution_id=execution_id,
                        error=str(exc),
                    )
                    try:
                        run_execution.apply_async(
                            args=[execution_id],
                            queue=Execution.objects.get(id=execution_id).job.celery_queue,
                            countdown=2,
                        )
                    except Exception:
                        logger.exception("execution_requeue_after_lock_failed", execution_id=execution_id)
                    return

            # Guard: skip if cancelled or already running/done
            if execution.status in (
                ExecutionStatus.RUNNING, ExecutionStatus.SUCCESS,
                ExecutionStatus.CANCELLED, ExecutionStatus.BLOCKED,
            ):
                logger.info("execution_skip", status=execution.status,
                            execution_id=execution_id)
                return

            # Guard: check if job was cancelled
            if execution.job.status == JobStatus.CANCELLED:
                execution.status = ExecutionStatus.CANCELLED
                execution.finished_at = timezone.now()
                execution.save(update_fields=["status", "finished_at", "updated_at"])
                return

            # Guard: SLA deadline check
            if execution.job.deadline and timezone.now() > execution.job.deadline:
                execution.status = ExecutionStatus.TIMEOUT
                execution.finished_at = timezone.now()
                execution.error_message = "SLA deadline exceeded before execution started"
                execution.save(update_fields=["status", "finished_at", "error_message", "updated_at"])
                _add_log(execution, "TIMEOUT", "SLA deadline exceeded")
                _maybe_complete_job(execution.job_id)
                return

            # Guard: check host block (may have been added after job creation)
            if execution.host.has_block(execution.job.command_type):
                execution.status = ExecutionStatus.BLOCKED
                execution.finished_at = timezone.now()
                execution.error_message = "Host block active"
                execution.save(update_fields=["status", "finished_at", "error_message", "updated_at"])
                _add_log(execution, "ERROR", "Blocked: host-level block is active")
                _maybe_complete_job(execution.job_id)
                return

            # Transition to RUNNING
            execution.status = ExecutionStatus.RUNNING
            execution.started_at = timezone.now()
            execution.attempt += 1
            execution.save(update_fields=["status", "started_at", "attempt", "updated_at"])
            _add_log(execution, "INFO", f"Starting attempt #{execution.attempt}")

        # --- Execute outside the lock transaction ---
        _do_execute(execution)

    except SoftTimeLimitExceeded:
        _handle_timeout(execution_id)
    except Exception as exc:
        logger.exception("run_execution_unexpected_error", execution_id=execution_id)
        _handle_failure(execution_id, str(exc), is_permanent=True)


def _do_execute(execution: Execution):
    """Call the agent and handle the response."""
    from apps.agents.client import AgentClient, AgentNetworkError, AgentPermanentError

    client = AgentClient()
    try:
        result = client.execute(
            host=execution.host.hostname,
            command_type=execution.job.command_type,
            payload=execution.job.payload,
            execution_id=str(execution.id),
        )
        # Success
        with transaction.atomic():
            execution.status = ExecutionStatus.SUCCESS
            execution.finished_at = timezone.now()
            execution.output = result.get("output", "")
            execution.save(update_fields=["status", "finished_at", "output", "updated_at"])
            _add_log(execution, "INFO", f"Success: {execution.output[:500]}")

        _maybe_complete_job(execution.job_id)
        logger.info("execution_success", execution_id=str(execution.id),
                    host=execution.host.hostname)

    except AgentNetworkError as exc:
        # Retryable: network flap, timeout, 5xx
        logger.warning("execution_network_error", execution_id=str(execution.id),
                       error=str(exc), attempt=execution.attempt)
        _handle_failure(str(execution.id), str(exc), is_permanent=False)

    except AgentPermanentError as exc:
        # Non-retryable: 4xx, bad payload, etc.
        logger.error("execution_permanent_error", execution_id=str(execution.id),
                     error=str(exc))
        _handle_failure(str(execution.id), str(exc), is_permanent=True)


def _handle_failure(execution_id: str, error_msg: str, is_permanent: bool):
    try:
        execution = Execution.objects.select_related("job").get(id=execution_id)
    except Execution.DoesNotExist:
        return

    # Retry decision is based on error class and remaining attempts.
    # At this moment execution status is usually RUNNING, so using execution.can_retry()
    # would incorrectly suppress retries on transient failures.
    can_retry = (not is_permanent) and (execution.attempt < execution.max_retries)

    with transaction.atomic():
        if can_retry:
            backoff = RETRY_BACKOFF * (2 ** (execution.attempt - 1))  # exponential
            execution.status = ExecutionStatus.QUEUED
            execution.error_message = error_msg
            execution.save(update_fields=["status", "error_message", "updated_at"])
            _add_log(execution, "WARN",
                     f"Network error, retry #{execution.attempt} in {backoff}s: {error_msg}")
            run_execution.apply_async(
                args=[execution_id],
                queue=execution.job.celery_queue,
                countdown=backoff,
            )
        else:
            execution.status = ExecutionStatus.FAILED
            execution.finished_at = timezone.now()
            execution.error_message = error_msg
            execution.save(update_fields=["status", "finished_at", "error_message", "updated_at"])
            _add_log(execution, "ERROR",
                     f"{'Permanent error' if is_permanent else 'Max retries exceeded'}: {error_msg}")

    if not can_retry:
        _maybe_complete_job(execution.job_id)


def _handle_timeout(execution_id: str):
    try:
        execution = Execution.objects.select_related("job").get(id=execution_id)
    except Execution.DoesNotExist:
        return

    with transaction.atomic():
        execution.status = ExecutionStatus.TIMEOUT
        execution.finished_at = timezone.now()
        execution.error_message = "Execution timed out (soft limit)"
        execution.save(update_fields=["status", "finished_at", "error_message", "updated_at"])
        _add_log(execution, "TIMEOUT", "Task soft time limit exceeded")

    _maybe_complete_job(execution.job_id)


def _add_log(execution: Execution, level: str, message: str):
    ExecutionLog.objects.create(
        execution=execution,
        level=level,
        message=message,
    )


def _maybe_complete_job(job_id):
    try:
        job = Job.objects.get(id=job_id)
    except Job.DoesNotExist:
        return
    from .services import update_job_completion
    update_job_completion(job)


# ─────────────────────────────────────────────
# Outbox processor — runs every 5 seconds via Celery Beat
# ─────────────────────────────────────────────

@shared_task
def process_outbox():
    """
    Polls the OutboxEvent table for unprocessed events and dispatches them.
    Runs frequently (every 5s). Idempotent — skips already processed events.

    This pattern ensures job creation and task dispatch are atomic:
    if the process crashes between DB write and Celery publish,
    the outbox processor picks it up on restart.
    """
    events = OutboxEvent.objects.filter(
        processed_at__isnull=True,
        retry_count__lt=5,
    ).order_by("created_at")[:50]

    for event in events:
        try:
            _dispatch_outbox_event(event)
            event.processed_at = timezone.now()
            event.save(update_fields=["processed_at"])
        except Exception as exc:
            logger.exception("outbox_dispatch_failed",
                             event_id=event.id, event_type=event.event_type)
            event.retry_count += 1
            event.error = str(exc)
            event.save(update_fields=["retry_count", "error"])


def _dispatch_outbox_event(event: OutboxEvent):
    from .services import dispatch_executions, enqueue_approved_executions

    if event.event_type == "job_created":
        job = Job.objects.get(id=event.payload["job_id"])
        if not job.requires_approval:
            dispatch_executions(job)

    elif event.event_type == "job_approved":
        job = Job.objects.get(id=event.payload["job_id"])
        # If executions don't exist yet (approved before dispatch), create them
        if not job.executions.exists():
            dispatch_executions(job)
        else:
            enqueue_approved_executions(job)

    else:
        logger.warning("unknown_outbox_event_type", event_type=event.event_type)


# ─────────────────────────────────────────────
# Periodic: check for SLA deadline violations
# ─────────────────────────────────────────────

@shared_task
def check_deadlines():
    """Mark overdue running executions as TIMEOUT."""
    now = timezone.now()
    overdue = Execution.objects.filter(
        status__in=[ExecutionStatus.RUNNING, ExecutionStatus.QUEUED],
        job__deadline__lt=now,
    ).select_related("job")

    for execution in overdue:
        with transaction.atomic():
            execution.status = ExecutionStatus.TIMEOUT
            execution.finished_at = now
            execution.error_message = "SLA deadline exceeded"
            execution.save(update_fields=["status", "finished_at", "error_message", "updated_at"])
            _add_log(execution, "TIMEOUT", "SLA deadline exceeded — periodic check")
        _maybe_complete_job(execution.job_id)

    if overdue:
        logger.info("deadlines_enforced", count=len(overdue))
