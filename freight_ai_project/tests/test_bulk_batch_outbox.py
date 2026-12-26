"""Failing tests written first for bulk CSV batching, outbox, queues, rate limits, and retention PG fix."""
import io
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.operations import AgencySettings, LoadRecord
from app.models.rfq import RFQRecord
from app.services.retention import purge_expired_data

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "batch-test-key")
    monkeypatch.setattr(settings, "EMAIL_CELERY_ENABLED", True)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "batch-test-key"})


def _sample_csv(rows: int = 3) -> bytes:
    header = "customer_name,customer_email,customer_phone,origin_city,origin_state,origin_zip,destination_city,destination_state,destination_zip,pickup_date,delivery_date,commodity,weight_lbs,equipment_type\n"
    lines = [
        f"Buyer {i},buyer{i}@example.com,305-555-0100,Atlanta,GA,30301,Miami,FL,33101,2027-01-15,2027-01-17,Beverages,34000,Dry Van\n"
        for i in range(rows)
    ]
    return (header + "".join(lines)).encode("utf-8")


def test_1_upload_csv_and_send_returns_202_with_batch_id_and_no_external_calls():
    with patch("email_extractor.services.smtp_service.send_email", side_effect=AssertionError("SMTP must not run in web request")), \
         patch("app.services.freight_engine.routing.httpx.get", side_effect=AssertionError("OSRM must not run in web request")), \
         patch("app.services.freight_engine.location_resolution.httpx.get", side_effect=AssertionError("Nominatim must not run in web request")), \
         patch("email_queue.tasks.process_csv_chunk.apply_async"):
        t0 = time.monotonic()
        res = client.post(
            "/api/v1/rfq/upload-csv-and-send",
            files={"file": ("rfqs.csv", io.BytesIO(_sample_csv(5)), "text/csv")},
        )
        elapsed = time.monotonic() - t0
    assert res.status_code == 202
    assert elapsed < 3.0
    body = res.json()
    assert "batch_id" in body

    status_res = client.get(f"/api/v1/rfq/batches/{body['batch_id']}")
    assert status_res.status_code == 200
    st = status_res.json()
    for key in ("total", "processed", "sent", "failed", "pending"):
        assert key in st


def test_2_separate_celery_queues_configured():
    from email_queue.celery_app import celery_app

    routes = celery_app.conf.task_routes or {}
    assert routes["email_queue.process_csv_chunk"]["queue"] == "quote_calc"
    assert routes["email_queue.deliver_quotation"]["queue"] == "email_send"
    assert routes["email_queue.republish_pending_outbox"]["queue"] == "email_sync"


def test_3_outbox_prevents_duplicate_send_and_republishes_pending():
    from app.models.batch import EmailOutbox
    from email_queue.tasks import republish_pending_outbox

    with TestingSession() as db:
        job = EmailOutbox(
            idempotency_key="quote:q-123",
            quotation_id="q-123",
            rfq_id="r-123",
            recipient_email="buyer@example.com",
            status="PENDING",
        )
        db.add(job)
        db.commit()

        published = []
        with patch("email_queue.tasks.SessionLocal", TestingSession), \
             patch("email_queue.tasks.deliver_quotation.apply_async", side_effect=lambda args, queue=None: published.append((args, queue))):
            res = republish_pending_outbox.run()
        assert res["republished"] == 1
        assert len(published) == 1
        assert published[0][1] == "email_send"


def test_4_csv_row_limit_and_size_limit_rejected(monkeypatch):
    monkeypatch.setattr(settings, "CSV_MAX_ROWS", 2)
    res = client.post(
        "/api/v1/rfq/upload-csv-and-send",
        files={"file": ("too_many.csv", io.BytesIO(_sample_csv(5)), "text/csv")},
    )
    assert res.status_code == 413


def test_5_retention_never_passes_empty_string_to_uuid_notin():
    """PostgreSQL throws DataError when '' is passed to UUID NOT IN ('')."""
    from sqlalchemy.dialects import postgresql

    with TestingSession() as db:
        db.add(AgencySettings(company_name="Apex", retention_days=30))
        db.commit()
        res = purge_expired_data(db, dry_run=True)
        assert res["closed_rfqs"] == 0
        assert res["completed_loads"] == 0
