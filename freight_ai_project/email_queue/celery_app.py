"""Celery application using RabbitMQ as the job broker."""
from celery import Celery
from celery.schedules import schedule

from app.config import settings

email_credentials_ready = bool(
    settings.EMAIL_ADDRESS
    and (
        settings.EMAIL_OAUTH_ACCESS_TOKEN
        if settings.EMAIL_AUTH_METHOD.strip().lower() == "oauth2"
        else settings.EMAIL_APP_PASSWORD
    )
)

celery_app = Celery(
    "freight_customer_email",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=["email_queue.tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_routes={
        "email_queue.process_csv_chunk": {"queue": "quote_calc"},
        "email_queue.deliver_quotation": {"queue": "email_send"},
        "email_queue.send_outbound_email": {"queue": "email_send"},
        "email_queue.send_communication_draft": {"queue": "email_send"},
        "email_queue.send_rfq_quote": {"queue": "email_send"},
        "email_queue.sync_customer_replies": {"queue": "email_sync"},
        "email_queue.republish_pending_outbox": {"queue": "email_sync"},
    },
    beat_schedule={
        "republish-pending-outbox": {
            "task": "email_queue.republish_pending_outbox",
            "schedule": schedule(max(5, settings.EMAIL_OUTBOX_REPUBLISH_SECONDS)),
        },
        **({
            "sync-customer-replies": {
                "task": "email_queue.sync_customer_replies",
                "schedule": schedule(max(5, settings.EMAIL_SYNC_INTERVAL_SECONDS)),
            }
        } if settings.EMAIL_AUTO_SYNC_ENABLED and email_credentials_ready else {}),
    },
)
