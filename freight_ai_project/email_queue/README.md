# RabbitMQ and Celery email backend

The API queues outbound email jobs in RabbitMQ. Celery's outbound worker sends jobs through
SMTP one at a time (`--concurrency=1`). Celery Beat schedules IMAP inbox sync; the dedicated
single-concurrency sync worker uses the existing UID and message-thread matching logic to record
customer replies without overlapping poll runs.

## Run with Docker Compose

Configure `EMAIL_ADDRESS`, `EMAIL_AUTH_METHOD`, and either `EMAIL_APP_PASSWORD` or
`EMAIL_OAUTH_ACCESS_TOKEN` in the project `.env`, then run:

```bash
docker compose up --build -d
```

API: port `8000`. RabbitMQ management: port `15672`. Queue state persists in the `rabbitmq_data`
volume across container restarts. If the entire host is down, sending pauses until the host and
worker are available again.

## Email flow

- Quote, draft, and general email endpoints publish tasks to RabbitMQ.
- The outbound Celery worker sends SMTP messages sequentially and retries transient SMTP errors.
- Celery Beat schedules inbox/reply sync only when automatic sync is enabled and mailbox
  credentials are present.
- The sync worker polls IMAP and associates customer replies with sent quote threads.
- Generic `/api/email/send` returns a `task_id`; check it with `GET /api/email/tasks/{task_id}`.

Run workers separately by installing `requirements.txt`, setting `CELERY_BROKER_URL`,
`CELERY_RESULT_BACKEND`, database and mail environment variables, then starting:

```bash
celery -A email_queue.celery_app:celery_app worker --loglevel=INFO --queues=celery --concurrency=1
celery -A email_queue.celery_app:celery_app worker --loglevel=INFO --queues=email_sync --concurrency=1
celery -A email_queue.celery_app:celery_app beat --loglevel=INFO
```
