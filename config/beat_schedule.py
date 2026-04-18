from celery.schedules import crontab

CELERY_BEAT_SCHEDULE = {
    "process-outbox": {
        "task": "apps.jobs.tasks.process_outbox",
        "schedule": 5.0,  # every 5 seconds
    },
    "check-deadlines": {
        "task": "apps.jobs.tasks.check_deadlines",
        "schedule": 30.0,  # every 30 seconds
    },
}
