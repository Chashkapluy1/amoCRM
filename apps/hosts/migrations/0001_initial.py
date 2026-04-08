import uuid
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Host",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)),
                ("hostname", models.CharField(db_index=True, max_length=255, unique=True)),
                ("metadata", models.JSONField(blank=True, default=dict)),
                ("is_active", models.BooleanField(db_index=True, default=True)),
            ],
            options={"db_table": "hosts", "ordering": ["hostname"]},
        ),
        migrations.CreateModel(
            name="HostBlock",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)),
                (
                    "host",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="blocks",
                        to="hosts.host",
                    ),
                ),
                ("command_type", models.CharField(db_index=True, max_length=100)),
                ("reason", models.TextField(blank=True)),
                ("created_by", models.CharField(blank=True, max_length=255)),
            ],
            options={"db_table": "host_blocks"},
        ),
        migrations.AlterUniqueTogether(
            name="hostblock",
            unique_together={("host", "command_type")},
        ),
    ]
