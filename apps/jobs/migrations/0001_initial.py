import uuid
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("hosts", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Job",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)),
                ("external_id", models.CharField(db_index=True, max_length=255, unique=True)),
                ("command_type", models.CharField(db_index=True, max_length=100)),
                ("payload", models.JSONField(blank=True, default=dict)),
                ("host_selector", models.JSONField()),
                (
                    "status",
                    models.CharField(
                        db_index=True,
                        default="PENDING",
                        max_length=20,
                        choices=[
                            ("PENDING", "Pending"),
                            ("WAIT_APPROVAL", "Waiting for Approval"),
                            ("RUNNING", "Running"),
                            ("COMPLETED", "Completed"),
                            ("CANCELLED", "Cancelled"),
                            ("FAILED", "Failed"),
                        ],
                    ),
                ),
                (
                    "priority",
                    models.CharField(
                        db_index=True,
                        default="normal",
                        max_length=20,
                        choices=[("normal", "Normal"), ("emergency", "Emergency")],
                    ),
                ),
                ("deadline", models.DateTimeField(blank=True, null=True)),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                ("cancelled_by", models.CharField(blank=True, max_length=255)),
            ],
            options={"db_table": "jobs", "ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="job",
            index=models.Index(fields=["status", "created_at"], name="jobs_status_created_idx"),
        ),
        migrations.AddIndex(
            model_name="job",
            index=models.Index(fields=["command_type", "status"], name="jobs_cmd_status_idx"),
        ),
        migrations.CreateModel(
            name="Execution",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)),
                (
                    "job",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="executions",
                        to="jobs.job",
                    ),
                ),
                (
                    "host",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="executions",
                        to="hosts.host",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        db_index=True,
                        default="NEW",
                        max_length=20,
                        choices=[
                            ("NEW", "New"),
                            ("WAIT_APPROVAL", "Waiting for Approval"),
                            ("QUEUED", "Queued"),
                            ("RUNNING", "Running"),
                            ("SUCCESS", "Success"),
                            ("FAILED", "Failed"),
                            ("CANCELLED", "Cancelled"),
                            ("TIMEOUT", "Timeout"),
                            ("BLOCKED", "Blocked"),
                        ],
                    ),
                ),
                ("attempt", models.PositiveSmallIntegerField(default=0)),
                ("max_retries", models.PositiveSmallIntegerField(default=3)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("celery_task_id", models.CharField(blank=True, db_index=True, max_length=255)),
                ("output", models.TextField(blank=True)),
                ("error_message", models.TextField(blank=True)),
            ],
            options={"db_table": "executions", "ordering": ["-created_at"]},
        ),
        migrations.AlterUniqueTogether(
            name="execution",
            unique_together={("job", "host")},
        ),
        migrations.AddIndex(
            model_name="execution",
            index=models.Index(fields=["job", "status"], name="exec_job_status_idx"),
        ),
        migrations.AddIndex(
            model_name="execution",
            index=models.Index(fields=["host", "status"], name="exec_host_status_idx"),
        ),
        migrations.AddIndex(
            model_name="execution",
            index=models.Index(fields=["status", "created_at"], name="exec_status_created_idx"),
        ),
        migrations.CreateModel(
            name="ExecutionLog",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                (
                    "execution",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="logs",
                        to="jobs.execution",
                    ),
                ),
                ("timestamp", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("level", models.CharField(default="INFO", max_length=10)),
                ("message", models.TextField()),
            ],
            options={"db_table": "execution_logs", "ordering": ["timestamp"]},
        ),
        migrations.CreateModel(
            name="Approval",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)),
                (
                    "job",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="approval",
                        to="jobs.job",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        db_index=True,
                        default="PENDING",
                        max_length=20,
                        choices=[
                            ("PENDING", "Pending"),
                            ("APPROVED", "Approved"),
                            ("REJECTED", "Rejected"),
                        ],
                    ),
                ),
                ("reviewed_by", models.CharField(blank=True, max_length=255)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("comment", models.TextField(blank=True)),
            ],
            options={"db_table": "approvals"},
        ),
        migrations.CreateModel(
            name="OutboxEvent",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("event_type", models.CharField(db_index=True, max_length=100)),
                ("object_id", models.CharField(db_index=True, max_length=36)),
                ("payload", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("processed_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("error", models.TextField(blank=True)),
                ("retry_count", models.PositiveSmallIntegerField(default=0)),
            ],
            options={"db_table": "outbox_events"},
        ),
        migrations.AddIndex(
            model_name="outboxevent",
            index=models.Index(
                fields=["processed_at", "created_at"], name="outbox_unprocessed_idx"
            ),
        ),
        migrations.CreateModel(
            name="AuditLog",
            fields=[
                ("id", models.BigAutoField(primary_key=True)),
                ("timestamp", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("action", models.CharField(db_index=True, max_length=100)),
                ("actor", models.CharField(blank=True, max_length=255)),
                ("object_type", models.CharField(max_length=50)),
                ("object_id", models.CharField(db_index=True, max_length=36)),
                ("details", models.JSONField(default=dict)),
            ],
            options={"db_table": "audit_logs", "ordering": ["-timestamp"]},
        ),
    ]
