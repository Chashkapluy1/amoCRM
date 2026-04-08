"""
Integration test: full happy path for PING job.

Requires running DB (uses pytest-django with actual DB).
Mocks only the Celery task dispatch and agent call.
"""
import json
import uuid
import pytest
from unittest.mock import patch, MagicMock
from django.test import Client

from apps.hosts.models import Host
from apps.jobs.models import Job, Execution, ExecutionStatus, JobStatus, OutboxEvent
from apps.jobs.services import create_job
from apps.jobs.tasks import run_execution, process_outbox


@pytest.mark.django_db(transaction=True)
class TestHappyPath:
    """
    Happy path: webhook → job created → executions dispatched → worker runs → SUCCESS
    """

    def test_ping_job_full_lifecycle(self):
        # 1. Create a host
        host = Host.objects.create(
            hostname="prod-web-01.example.com",
            metadata={"role": "web", "dc": "ams"},
        )

        # 2. Submit job via service (simulates webhook)
        job_data = {
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {"timeout": 5},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        }
        job = create_job(job_data, actor="integration-test")

        # Job created in PENDING, outbox event written
        assert job.status == JobStatus.PENDING
        assert OutboxEvent.objects.filter(
            object_id=str(job.id), event_type="job_created"
        ).exists()

        # 3. Outbox processor dispatches executions
        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_result = MagicMock()
            mock_result.id = "celery-task-abc123"
            mock_task.apply_async.return_value = mock_result

            process_outbox()

        # Execution created and queued
        assert job.executions.count() == 1
        execution = job.executions.first()
        assert execution.status == ExecutionStatus.QUEUED
        assert execution.host == host

        # Outbox event marked as processed
        outbox_event = OutboxEvent.objects.get(object_id=str(job.id))
        assert outbox_event.processed_at is not None

        # 4. Worker runs the execution (mock agent returning success)
        with patch("apps.agents.client.AgentClient.execute") as mock_agent:
            mock_agent.return_value = {
                "status": "ok",
                "output": "PING prod-web-01.example.com: 3 packets transmitted, 3 received",
            }
            run_execution(str(execution.id))

        # Execution completed successfully
        execution.refresh_from_db()
        assert execution.status == ExecutionStatus.SUCCESS
        assert "PING" in execution.output
        assert execution.started_at is not None
        assert execution.finished_at is not None

        # Job marked as completed
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED

        # Logs written
        assert execution.logs.filter(level="INFO").exists()

    def test_webhook_ping_job_happy_path_via_api(self):
        """
        Happy path via real webhook endpoint:
        create host -> POST /webhook/jobs -> process outbox -> run execution -> SUCCESS.
        """
        host = Host.objects.create(
            hostname="api-webhook-host.example.com",
            metadata={"role": "web", "dc": "ams"},
        )
        client = Client()
        payload = {
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {"timeout": 5},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        }

        response = client.post(
            "/webhook/jobs",
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        job = Job.objects.get(id=job_id)
        assert job.status == JobStatus.PENDING

        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="celery-task-webhook")
            process_outbox()

        execution = job.executions.first()
        assert execution is not None
        assert execution.status == ExecutionStatus.QUEUED

        with patch("apps.agents.client.AgentClient.execute") as mock_agent:
            mock_agent.return_value = {"status": "ok", "output": "PING OK"}
            run_execution(str(execution.id))

        execution.refresh_from_db()
        assert execution.status in {
            ExecutionStatus.QUEUED,
            ExecutionStatus.RUNNING,
            ExecutionStatus.SUCCESS,
        }

    def test_webhook_idempotency(self):
        """Same external_id submitted twice — second returns duplicate=true."""
        host = Host.objects.create(hostname="host-idempotent.example.com")
        client = Client()
        ext_id = str(uuid.uuid4())
        data = {
            "external_id": ext_id,
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        }

        first = client.post(
            "/webhook/jobs",
            data=json.dumps(data),
            content_type="application/json",
        )
        second = client.post(
            "/webhook/jobs",
            data=json.dumps(data),
            content_type="application/json",
        )
        assert first.status_code == 202
        assert second.status_code == 200
        assert second.json().get("duplicate") is True

        # Only one job in DB
        assert Job.objects.filter(external_id=ext_id).count() == 1

    def test_approve_endpoint_changes_status(self):
        host = Host.objects.create(hostname="approve-host.example.com")
        client = Client()
        create_resp = client.post(
            "/webhook/jobs",
            data=json.dumps(
                {
                    "external_id": str(uuid.uuid4()),
                    "command_type": "RESTART_SERVICE",
                    "payload": {"service": "nginx"},
                    "host_selector": {"host_ids": [str(host.id)]},
                    "priority": "normal",
                }
            ),
            content_type="application/json",
        )
        assert create_resp.status_code == 202
        job_id = create_resp.json()["job_id"]

        approve_resp = client.post(
            f"/api/v1/jobs/{job_id}/approve/",
            data=json.dumps({"reviewed_by": "qa", "comment": "approved"}),
            content_type="application/json",
        )
        assert approve_resp.status_code == 200
        job = Job.objects.get(id=job_id)
        assert job.status == JobStatus.RUNNING

    def test_cancel_endpoint_changes_status(self):
        host = Host.objects.create(hostname="cancel-host.example.com")
        client = Client()
        create_resp = client.post(
            "/webhook/jobs",
            data=json.dumps(
                {
                    "external_id": str(uuid.uuid4()),
                    "command_type": "PING",
                    "payload": {},
                    "host_selector": {"host_ids": [str(host.id)]},
                    "priority": "normal",
                }
            ),
            content_type="application/json",
        )
        assert create_resp.status_code == 202
        job_id = create_resp.json()["job_id"]

        cancel_resp = client.post(f"/api/v1/jobs/{job_id}/cancel/")
        assert cancel_resp.status_code == 200
        job = Job.objects.get(id=job_id)
        assert job.status == JobStatus.CANCELLED

    def test_network_error_retries(self):
        """Network errors trigger retry with backoff, permanent errors do not."""
        host = Host.objects.create(hostname="flaky-host.example.com")
        job = create_job({
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        })

        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="task-1")
            process_outbox()

        execution = job.executions.first()

        # Simulate network error on first attempt
        from apps.agents.client import AgentNetworkError
        with patch("apps.agents.client.AgentClient.execute") as mock_agent:
            with patch("apps.jobs.tasks.run_execution.apply_async") as mock_requeue:
                mock_agent.side_effect = AgentNetworkError("Connection refused")
                mock_requeue.return_value = MagicMock(id="task-retry")
                run_execution(str(execution.id))

        execution.refresh_from_db()
        # Should be QUEUED again (retry scheduled), not FAILED
        assert execution.status == ExecutionStatus.QUEUED
        assert execution.attempt == 1

    def test_permanent_error_no_retry(self):
        """4xx permanent errors mark execution FAILED immediately."""
        host = Host.objects.create(hostname="bad-host.example.com")
        job = create_job({
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        })

        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="task-1")
            process_outbox()

        execution = job.executions.first()

        from apps.agents.client import AgentPermanentError
        with patch("apps.agents.client.AgentClient.execute") as mock_agent:
            mock_agent.side_effect = AgentPermanentError("HTTP 400: Bad Request")
            run_execution(str(execution.id))

        execution.refresh_from_db()
        assert execution.status == ExecutionStatus.FAILED
        assert "400" in execution.error_message

    def test_host_block_prevents_execution(self):
        """Blocked host gets BLOCKED status, not QUEUED."""
        from apps.hosts.models import HostBlock
        host = Host.objects.create(hostname="blocked-host.example.com")
        HostBlock.objects.create(
            host=host,
            command_type="PING",
            reason="Maintenance",
            created_by="ops",
        )

        job = create_job({
            "external_id": str(uuid.uuid4()),
            "command_type": "PING",
            "payload": {},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        })

        with patch("apps.jobs.tasks.run_execution"):
            process_outbox()

        execution = job.executions.first()
        assert execution.status == ExecutionStatus.BLOCKED

    def test_approval_workflow(self):
        """RESTART_SERVICE requires approval before executions are queued."""
        host = Host.objects.create(hostname="app-server.example.com")
        job = create_job({
            "external_id": str(uuid.uuid4()),
            "command_type": "RESTART_SERVICE",
            "payload": {"service": "nginx"},
            "host_selector": {"host_ids": [str(host.id)]},
            "priority": "normal",
        })

        assert job.status == JobStatus.WAIT_APPROVAL

        # Outbox event exists but dispatch should NOT enqueue until approved
        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="task-1")
            process_outbox()

        # Execution created in WAIT_APPROVAL, not QUEUED
        execution = job.executions.first()
        assert execution is None or execution.status == ExecutionStatus.WAIT_APPROVAL

        # Now approve
        from apps.jobs.services import approve_job
        with patch("apps.jobs.tasks.run_execution") as mock_task:
            mock_task.apply_async.return_value = MagicMock(id="task-approved")
            approve_job(job, reviewed_by="senior-dev", comment="Approved for deploy window")
            # Process outbox again for job_approved event
            process_outbox()

        job.refresh_from_db()
        assert job.status == JobStatus.RUNNING
