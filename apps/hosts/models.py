from django.db import models
from apps.core.models import UUIDModel


class Host(UUIDModel):
    hostname = models.CharField(max_length=255, unique=True, db_index=True)
    # JSON field for arbitrary metadata: {"role": "db", "dc": "ams", "env": "prod"}
    metadata = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        db_table = "hosts"
        ordering = ["hostname"]

    def __str__(self):
        return self.hostname

    def has_block(self, command_type: str) -> bool:
        return self.blocks.filter(command_type=command_type).exists()


class HostBlock(UUIDModel):
    """Blocks execution of a specific command type on a host."""
    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name="blocks")
    command_type = models.CharField(max_length=100, db_index=True)
    reason = models.TextField(blank=True)
    created_by = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "host_blocks"
        unique_together = [("host", "command_type")]

    def __str__(self):
        return f"{self.host.hostname} blocks {self.command_type}"
