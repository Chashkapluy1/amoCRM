from rest_framework import serializers
from .models import Job, Execution, ExecutionLog, Approval, AuditLog


class ExecutionLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExecutionLog
        fields = ["id", "timestamp", "level", "message"]


class ExecutionSerializer(serializers.ModelSerializer):
    host_hostname = serializers.CharField(source="host.hostname", read_only=True)

    class Meta:
        model = Execution
        fields = [
            "id", "job", "host", "host_hostname", "status",
            "attempt", "max_retries", "started_at", "finished_at",
            "output", "error_message", "celery_task_id", "created_at", "updated_at",
        ]
        read_only_fields = fields


class ApprovalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Approval
        fields = ["id", "status", "reviewed_by", "reviewed_at", "comment", "created_at"]
        read_only_fields = fields


class JobSerializer(serializers.ModelSerializer):
    approval = ApprovalSerializer(read_only=True)
    execution_summary = serializers.SerializerMethodField()

    class Meta:
        model = Job
        fields = [
            "id", "external_id", "command_type", "payload", "host_selector",
            "status", "priority", "deadline", "approval", "execution_summary",
            "cancelled_at", "cancelled_by", "created_at", "updated_at",
        ]
        read_only_fields = fields

    def get_execution_summary(self, obj):
        return obj.get_aggregate_status()


class JobCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Job
        fields = ["external_id", "command_type", "payload", "host_selector", "priority", "deadline"]
        extra_kwargs = {
            # Idempotency is enforced at DB level and handled in webhook view via IntegrityError.
            # Disable DRF unique validator to avoid returning 400 before hitting DB transaction.
            "external_id": {"validators": []},
        }

    def validate_host_selector(self, value):
        if "host_ids" not in value and "tags" not in value:
            raise serializers.ValidationError(
                "host_selector must contain 'host_ids' (list) or 'tags' (dict)."
            )
        if "host_ids" in value and not isinstance(value["host_ids"], list):
            raise serializers.ValidationError("'host_ids' must be a list.")
        if "tags" in value and not isinstance(value["tags"], dict):
            raise serializers.ValidationError("'tags' must be a dict.")
        return value


class ApproveRejectSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    reviewed_by = serializers.CharField(required=False, allow_blank=True, default="")


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = ["id", "timestamp", "action", "actor", "object_type", "object_id", "details"]
        read_only_fields = fields
