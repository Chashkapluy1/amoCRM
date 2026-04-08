from rest_framework import serializers
from .models import Host, HostBlock


class HostBlockSerializer(serializers.ModelSerializer):
    class Meta:
        model = HostBlock
        fields = ["id", "command_type", "reason", "created_by", "created_at"]
        read_only_fields = ["id", "created_at"]


class HostSerializer(serializers.ModelSerializer):
    blocks = HostBlockSerializer(many=True, read_only=True)

    class Meta:
        model = Host
        fields = ["id", "hostname", "metadata", "is_active", "blocks", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class HostCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Host
        fields = ["hostname", "metadata"]


class SetBlocksSerializer(serializers.Serializer):
    blocks = serializers.ListField(
        child=serializers.DictField(),
        help_text='[{"command_type": "RESTART_SERVICE", "reason": "...", "created_by": "alice"}]',
    )

    def validate_blocks(self, value):
        for item in value:
            if "command_type" not in item:
                raise serializers.ValidationError("Each block must have 'command_type'.")
        return value
