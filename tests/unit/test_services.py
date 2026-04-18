"""
Unit tests for job service layer.
Uses pytest-django with @pytest.mark.django_db for DB access.
"""
import uuid
import pytest
from django.utils import timezone
from unittest.mock import patch, MagicMock

from apps.jobs.models import (
    Job, Execution, Approval, OutboxEvent, AuditLog,
    JobStatus, ExecutionStatus, ApprovalStatus,
)
from apps.jobs.services import (
    create_job, approve_job, reject_job, cancel_job,
    dispatch_executions, update_job_completion,
)
from tests.factories import HostFactory, JobFactory, ExecutionFactory, ApprovalFactory, HostBlockFactory


@pytest.mark.django_db
class TestCreateJob:
    def test_creates_job_and_outbox_event(self):
        data = {
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": []},
            "priority": "normal",
        }
        job = create_job(data, actor="test")

        assert job.status == JobStatus.PENDING
        assert OutboxEvent.objects.filter(object_id=str(job.id), event_type="job_created").exists()
        assert AuditLog.objects.filter(object_id=str(job.id), action="job_created").exists()

    def test_approval_required_command_sets_wait_approval(self):
        data = {
            "external_id": str(uuid.uuid4()),
            "command_type": "RESTART_SERVICE",
            "payload": {},
            "host_selector": {"host_ids": []},
            "priority": "normal",
        }
        job = create_job(data, actor="test")

        assert job.status == JobStatus.WAIT_APPROVAL
        assert Approval.objects.filter(job=job, status=ApprovalStatus.PENDING).exists()

    def test_idempotent_on_duplicate_external_id(self):
        ext_id = str(uuid.uuid4())
        data = {
            "external_id": ext_id,
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": []},
            "priority": "normal",
        }
        job1 = create_job(data)
        # Second call with same external_id should raise IntegrityError
        # (handled by the webhook view to return existing job)
        from django.db import IntegrityError
        with pytest.raises(IntegrityError):
            create_job(data)


@pytest.mark.django_db
class TestApproveRejectJob:
    def test_approve_job_transitions_status(self):
        job = JobFactory(command_type="RESTART_SERVICE", status=JobStatus.WAIT_APPROVAL)
        ApprovalFactory(job=job)

        result = approve_job(job, reviewed_by="alice", comment="LGTM")

        assert result.status == JobStatus.RUNNING
        assert result.approval.status == ApprovalStatus.APPROVED
        assert result.approval.reviewed_by == "alice"
        assert AuditLog.objects.filter(action="job_approved", object_id=str(job.id)).exists()

    def test_approve_already_approved_raises(self):
        job = JobFactory(command_type="RESTART_SERVICE", status=JobStatus.RUNNING)
        approval = ApprovalFactory(job=job)
        approval.status = ApprovalStatus.APPROVED
        approval.save()

        with pytest.raises(ValueError, match="already in state"):
            approve_job(job, reviewed_by="alice")

    def test_reject_cancels_executions(self):
        job = JobFactory(command_type="RESTART_SERVICE", status=JobStatus.WAIT_APPROVAL)
        ApprovalFactory(job=job)
        host = HostFactory()
        exec1 = ExecutionFactory(job=job, host=host, status=ExecutionStatus.WAIT_APPROVAL)

        reject_job(job, reviewed_by="bob", comment="Too risky")

        exec1.refresh_from_db()
        job.refresh_from_db()
        assert exec1.status == ExecutionStatus.CANCELLED
        assert job.status == JobStatus.CANCELLED


@pytest.mark.django_db
class TestCancelJob:
    def test_cancel_cancels_non_terminal_executions(self):
        job = JobFactory(status=JobStatus.RUNNING)
        host1 = HostFactory()
        host2 = HostFactory()
        exec_running = ExecutionFactory(job=job, host=host1, status=ExecutionStatus.RUNNING)
        exec_queued = ExecutionFactory(job=job, host=host2, status=ExecutionStatus.QUEUED)

        cancel_job(job, cancelled_by="ops-team")

        exec_running.refresh_from_db()
        exec_queued.refresh_from_db()
        job.refresh_from_db()

        assert exec_running.status == ExecutionStatus.CANCELLED
        assert exec_queued.status == ExecutionStatus.CANCELLED
        assert job.status == JobStatus.CANCELLED
        assert job.cancelled_by == "ops-team"

    def test_cancel_completed_job_raises(self):
        job = JobFactory(status=JobStatus.COMPLETED)
        with pytest.raises(ValueError, match="Cannot cancel"):
            cancel_job(job, cancelled_by="ops")


@pytest.mark.django_db
class TestDispatchExecutions:
    def test_creates_executions_for_resolved_hosts(self):
        host1 = HostFactory()
        host2 = HostFactory()
        job = JobFactory(
            command_type="PING",
            status=JobStatus.PENDING,
            host_selector={"host_ids": [str(host1.id), str(host2.id)]},
        )

        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="celery-task-id")
            dispatch_executions(job)

        assert job.executions.count() == 2
        assert job.executions.filter(status=ExecutionStatus.QUEUED).count() == 2

    def test_blocked_host_gets_blocked_status(self):
        host = HostFactory()
        HostBlockFactory(host=host, command_type="PING")
        job = JobFactory(
            command_type="PING",
            status=JobStatus.PENDING,
            host_selector={"host_ids": [str(host.id)]},
        )

        with patch("apps.jobs.tasks.run_execution"):
            dispatch_executions(job)

        exec = job.executions.get()
        assert exec.status == ExecutionStatus.BLOCKED

    def test_chunking_creates_all_executions(self):
        hosts = HostFactory.create_batch(5)
        job = JobFactory(
            command_type="PING",
            status=JobStatus.PENDING,
            host_selector={"host_ids": [str(h.id) for h in hosts]},
        )

        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="task-id")
            dispatch_executions(job, chunk_size=2)  # force small chunks

        assert job.executions.count() == 5


@pytest.mark.django_db
class TestUpdateJobCompletion:
    def test_all_success_marks_completed(self):
        job = JobFactory(status=JobStatus.RUNNING)
        host = HostFactory()
        ExecutionFactory(job=job, host=host, status=ExecutionStatus.SUCCESS)

        update_job_completion(job)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED

    def test_all_failed_marks_failed(self):
        job = JobFactory(status=JobStatus.RUNNING)
        host = HostFactory()
        ExecutionFactory(job=job, host=host, status=ExecutionStatus.FAILED)

        update_job_completion(job)
        job.refresh_from_db()
        assert job.status == JobStatus.FAILED

    def test_mixed_success_and_failed_marks_completed(self):
        job = JobFactory(status=JobStatus.RUNNING)
        host1 = HostFactory()
        host2 = HostFactory()
        ExecutionFactory(job=job, host=host1, status=ExecutionStatus.SUCCESS)
        ExecutionFactory(job=job, host=host2, status=ExecutionStatus.FAILED)

        update_job_completion(job)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED

    def test_still_running_does_not_update(self):
        job = JobFactory(status=JobStatus.RUNNING)
        host1 = HostFactory()
        host2 = HostFactory()
        ExecutionFactory(job=job, host=host1, status=ExecutionStatus.SUCCESS)
        ExecutionFactory(job=job, host=host2, status=ExecutionStatus.RUNNING)

        update_job_completion(job)
        job.refresh_from_db()
        assert job.status == JobStatus.RUNNING  # unchanged


@pytest.mark.django_db
class TestHostBlock:
    def test_has_block_returns_true_when_blocked(self):
        host = HostFactory()
        HostBlockFactory(host=host, command_type="RESTART_SERVICE")
        assert host.has_block("RESTART_SERVICE") is True

    def test_has_block_returns_false_for_other_command(self):
        host = HostFactory()
        HostBlockFactory(host=host, command_type="RESTART_SERVICE")
        assert host.has_block("PING") is False


@pytest.mark.django_db
class TestExecution:
    def test_can_retry_when_failed_and_under_limit(self):
        exec = ExecutionFactory(status=ExecutionStatus.FAILED, attempt=1, max_retries=3)
        assert exec.can_retry() is True

    def test_cannot_retry_when_max_reached(self):
        exec = ExecutionFactory(status=ExecutionStatus.FAILED, attempt=3, max_retries=3)
        assert exec.can_retry() is False

    def test_cannot_retry_permanent_failure(self):
        exec = ExecutionFactory(status=ExecutionStatus.SUCCESS, attempt=1, max_retries=3)
        assert exec.can_retry() is False
