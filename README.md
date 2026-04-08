# HostManager — Distributed Command Execution Service

Backend-сервис для управления выполнением команд на парке хостов (1000+) с нестабильной сетью.

## Быстрый старт

```bash
# 1. Клонировать репозиторий
git clone <repo_url>
cd hostmanager

# 2. Поднять все сервисы
docker-compose up --build -d

# 3. Применить миграции
docker-compose exec api python manage.py migrate

# 4. (Опционально) Загрузить тестовые данные
docker-compose exec api python manage.py shell -c "
from apps.hosts.models import Host
for i in range(10):
    Host.objects.get_or_create(
        hostname=f'host-{i:04d}.example.com',
        defaults={'metadata': {'role': 'web' if i % 2 == 0 else 'db', 'dc': 'ams'}}
    )
print('Created 10 test hosts')
"

# 5. API доступен на http://localhost:8000
# 6. Swagger UI: http://localhost:8000/api/docs/
```

## Запуск тестов

```bash
# Установить зависимости локально
pip install -r requirements.txt

# Unit + integration тесты (SQLite in-memory, быстро)
pytest tests/ -v

# С реальной MySQL (нужен запущенный docker-compose)
TEST_USE_MYSQL=1 pytest tests/ -v
```

---

## Примеры запросов (curl)

### 1. Создать хост

```bash
curl -X POST http://localhost:8000/api/v1/hosts/ \
  -H "Content-Type: application/json" \
  -d '{
    "hostname": "prod-web-01.example.com",
    "metadata": {"role": "web", "dc": "ams", "env": "prod"}
  }'
```

### 2. Отправить job через webhook (PING — без approval)

```bash
curl -X POST http://localhost:8000/webhook/jobs \
  -H "Content-Type: application/json" \
  -H "X-Actor: external-system" \
  -d '{
    "external_id": "deploy-20240115-001",
    "command_type": "PING",
    "payload": {"timeout": 5},
    "host_selector": {"host_ids": ["<host_uuid>"]},
    "priority": "normal"
  }'

# Ответ:
# {"job_id": "uuid", "status": "PENDING"}
```

### 3. Отправить job по тегам (tag selector)

```bash
curl -X POST http://localhost:8000/webhook/jobs \
  -H "Content-Type: application/json" \
  -d '{
    "external_id": "restart-db-ams-001",
    "command_type": "RESTART_SERVICE",
    "payload": {"service": "mysql"},
    "host_selector": {"tags": {"role": "db", "dc": "ams"}},
    "priority": "emergency"
  }'

# Ответ: {"job_id": "uuid", "status": "WAIT_APPROVAL"}
# (RESTART_SERVICE требует approval)
```

### 4. Повторная доставка того же webhook (idempotency)

```bash
# Тот же external_id — вернёт существующий job без дубликата
curl -X POST http://localhost:8000/webhook/jobs \
  -H "Content-Type: application/json" \
  -d '{
    "external_id": "deploy-20240115-001",
    "command_type": "PING",
    "payload": {},
    "host_selector": {"host_ids": ["<host_uuid>"]}
  }'

# Ответ: {"job_id": "uuid", "status": "...", "duplicate": true}
```

### 5. Approve job

```bash
curl -X POST http://localhost:8000/api/v1/jobs/<job_id>/approve \
  -H "Content-Type: application/json" \
  -H "X-Actor: senior-dev" \
  -d '{
    "reviewed_by": "alice",
    "comment": "Approved for maintenance window"
  }'
```

### 6. Reject job

```bash
curl -X POST http://localhost:8000/api/v1/jobs/<job_id>/reject \
  -H "Content-Type: application/json" \
  -d '{
    "reviewed_by": "bob",
    "comment": "Too risky, postponed"
  }'
```

### 7. Отменить job

```bash
curl -X POST http://localhost:8000/api/v1/jobs/<job_id>/cancel \
  -H "X-Actor: ops-team"
```

### 8. Статус job + сводка по executions

```bash
curl http://localhost:8000/api/v1/jobs/<job_id>/

# Ответ содержит execution_summary:
# {
#   "status": "RUNNING",
#   "execution_summary": {
#     "total": 42,
#     "by_status": {"SUCCESS": 38, "RUNNING": 3, "FAILED": 1, ...}
#   }
# }
```

### 9. Список executions с фильтрацией

```bash
# Только упавшие
curl "http://localhost:8000/api/v1/jobs/<job_id>/executions?status=FAILED"

# По имени хоста
curl "http://localhost:8000/api/v1/jobs/<job_id>/executions?host=prod-web"

# С пагинацией
curl "http://localhost:8000/api/v1/jobs/<job_id>/executions?limit=20&offset=0"
```

### 10. Логи конкретного execution

```bash
curl http://localhost:8000/api/v1/executions/<execution_id>/logs/
```

### 11. Установить блокировки на хост

```bash
# Запретить restart и deploy на host-42
curl -X PUT http://localhost:8000/api/v1/hosts/<host_id>/blocks/ \
  -H "Content-Type: application/json" \
  -H "X-Actor: ops" \
  -d '{
    "blocks": [
      {"command_type": "RESTART_SERVICE", "reason": "Maintenance", "created_by": "ops"},
      {"command_type": "DEPLOY", "reason": "Freeze period"}
    ]
  }'
```

### 12. Снять конкретную блокировку

```bash
curl -X DELETE http://localhost:8000/api/v1/hosts/<host_id>/blocks/RESTART_SERVICE \
  -H "X-Actor: ops"
```

### 13. Audit log

```bash
# Все события по конкретному job
curl "http://localhost:8000/api/v1/audit-logs/?object_id=<job_id>"

# Все approve-события
curl "http://localhost:8000/api/v1/audit-logs/?action=job_approved"
```

---

## Архитектура и ключевые решения

### 1. Idempotency webhook

Поле `external_id` имеет уникальный индекс в БД. При попытке вставить дубликат возникает `IntegrityError`, которая перехватывается в view и возвращает существующий job с флагом `"duplicate": true`. Никакой логики на уровне приложения — надёжная гарантия на уровне БД.

### 2. Outbox Pattern (транзакционная постановка в очередь)

**Проблема:** если написать в БД и затем вызвать `celery.apply_async()` — между этими двумя операциями может произойти сбой. Job создан, но задача никогда не попадёт в очередь.

**Решение:** `create_job()` пишет `Job` + `OutboxEvent` в **одной транзакции**. Отдельный Celery Beat task `process_outbox()` каждые 5 секунд читает необработанные события и диспатчит Celery tasks. Если `process_outbox` упал — при следующем запуске он подберёт непроцессированные события.

```
Webhook → [DB transaction: Job + OutboxEvent] → 200 OK (fast)
                                    ↓
                    process_outbox (every 5s)
                                    ↓
                    run_execution.apply_async()
```

### 3. Конкурентная безопасность (SELECT FOR UPDATE)

В начале `run_execution` выполняется:
```python
Execution.objects.select_for_update(nowait=True).get(id=execution_id)
```
Если другой воркер уже держит строку — `nowait=True` немедленно бросает исключение, и второй воркер просто пропускает задачу. Это предотвращает двойное выполнение одного execution.

Дополнительная защита: проверка статуса после получения блокировки — если уже `RUNNING` или `SUCCESS`, выходим.

### 4. Chunking (батчевый dispatch)

`dispatch_executions()` разбивает список хостов на батчи по `EXECUTION_CHUNK_SIZE` (default 100). Каждый батч обрабатывается в отдельной транзакции. Это предотвращает:
- Одну гигантскую транзакцию на 1000+ INSERT'ов
- Взрыв очереди Redis при одновременной постановке 1000 задач
- Таймаут транзакции в MySQL

### 5. Ретраи по типам ошибок

Два типа ошибок агента:

| Тип | Примеры | Поведение |
|-----|---------|-----------|
| `AgentNetworkError` | 5xx, таймаут, обрыв соединения | Retry с exponential backoff: `60 * 2^(attempt-1)` сек |
| `AgentPermanentError` | 4xx, неизвестная команда | Сразу FAILED, без retry |

Exponential backoff: попытка 1 → 60s, попытка 2 → 120s, попытка 3 → 240s.

### 6. Приоритизация очередей

Jobs с `priority=emergency` отправляются в очередь `high_priority`, обычные — в `default`. Celery worker слушает обе: `-Q default,high_priority`.

### 7. Host Selector (тег-фильтрация)

Два формата `host_selector`:
- `{"host_ids": ["uuid1", "uuid2"]}` — явный список
- `{"tags": {"role": "db", "dc": "ams"}}` — фильтр по метаданным через MySQL JSON path: `metadata__role="db"` AND `metadata__dc="ams"`
- Комбинация: union обоих через `Q(id__in=...) | Q(metadata__...)`

### 8. SLA Deadline

Если в job задан `deadline`, то:
1. В начале `run_execution` проверяется `timezone.now() > job.deadline` → TIMEOUT
2. Периодический task `check_deadlines` (каждые 30s) находит overdue executions

### 9. Audit Log

Неизменяемая таблица `audit_logs`. Записи добавляются через `AuditLog.record()` внутри тех же транзакций что и основные изменения. События: `job_created`, `job_approved`, `job_rejected`, `job_cancelled`, `blocks_set`, `block_removed`.

---

## Что упрощено и почему

| Что | Почему |
|-----|--------|
| Агент — HTTP-симулятор | В реальной системе агент был бы постоянным процессом на хосте с двусторонней связью (gRPC/WebSocket). Симулятор достаточен для демонстрации логики retry/timeout |
| Нет аутентификации | Добавление JWT/API keys не меняет архитектуру, но добавит объём кода. В prod: DRF TokenAuthentication или django-rest-knox |
| Метрики — только концепт | В prod: Prometheus + django-prometheus, счётчики для queue_depth, execution_duration, retry_count |
| SQLite в тестах | Для скорости. Реальная MySQL используется с `TEST_USE_MYSQL=1` |
| Нет WebSocket для real-time статусов | В prod: Django Channels + Redis pub/sub для push-уведомлений о смене статуса |

---

## Структура проекта

```
hostmanager/
├── config/
│   ├── settings.py          # Django settings
│   ├── celery_app.py        # Celery + Beat schedule
│   ├── beat_schedule.py     # Periodic tasks config
│   └── urls.py
├── apps/
│   ├── core/
│   │   └── models.py        # UUIDModel, TimestampedModel
│   ├── hosts/
│   │   ├── models.py        # Host, HostBlock
│   │   ├── serializers.py
│   │   ├── views.py         # HostViewSet (blocks endpoints)
│   │   ├── selector.py      # host_selector resolver (IDs + tags)
│   │   └── urls.py
│   ├── jobs/
│   │   ├── models.py        # Job, Execution, ExecutionLog,
│   │   │                    # Approval, OutboxEvent, AuditLog
│   │   ├── serializers.py
│   │   ├── views.py         # JobViewSet, ExecutionViewSet, WebhookReceiveView
│   │   ├── services.py      # Business logic: create/approve/reject/cancel/dispatch
│   │   ├── tasks.py         # run_execution, process_outbox, check_deadlines
│   │   ├── urls.py
│   │   └── webhook_urls.py
│   └── agents/
│       ├── client.py        # AgentClient + error taxonomy
│       └── simulator.py     # Standalone HTTP server (stdlib only)
├── tests/
│   ├── conftest.py
│   ├── factories.py         # factory_boy factories
│   ├── unit/
│   │   └── test_services.py # 12 unit tests
│   └── integration/
│       └── test_happy_path.py # 6 integration tests
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── README.md
```

---

## Сервисы docker-compose

| Сервис | Описание | Порт |
|--------|----------|------|
| `api` | Django + Gunicorn | 8000 |
| `worker` | Celery worker (default + high_priority) | — |
| `beat` | Celery Beat (outbox, deadlines) | — |
| `agent_simulator` | Симулятор агентов (15% failure, 8% timeout) | 8001 |
| `db` | MySQL 8.0 | 3306 |
| `redis` | Redis 7 | 6379 |
