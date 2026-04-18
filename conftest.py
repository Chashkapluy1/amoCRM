import django
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Override DB for tests — use SQLite in-memory for speed
# Can be overridden with TEST_USE_MYSQL=1 env var for full integration
import django.conf


def pytest_configure(config):
    use_mysql = os.environ.get("TEST_USE_MYSQL", "0") == "1"
    if not use_mysql:
        django.conf.settings.DATABASES = {
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": ":memory:",
            }
        }
        # Disable celery task execution in tests — use eager mode
        django.conf.settings.CELERY_TASK_ALWAYS_EAGER = True
        django.conf.settings.CELERY_TASK_EAGER_PROPAGATES = True
