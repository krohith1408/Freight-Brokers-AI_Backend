from contextlib import asynccontextmanager
import asyncio
import logging
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.config import settings
from app.database import init_db
from app.routers.rfq import router as rfq_router
from app.routers.quotations import router as quotations_router
from app.routers.maps import router as maps_router
from app.routers.loads import router as loads_router
from app.routers.operations import router as operations_router
from app.routers.commercial import router as commercial_router
from app.routers.shared_truck import router as shared_truck_router
from email_extractor.api.routes import router as email_router
from email_extractor.api.nlp_routes import router as nlp_email_router
import email_extractor.models  # register email tables with SQLAlchemy metadata
import app.models.batch  # register bulk batch and outbox tables with SQLAlchemy metadata
from email_extractor.services.background_sync import email_sync_loop, mailbox_credentials_ready
from app.database import SessionLocal
from app.services.retention import purge_expired_data
from app.auth import authenticate_headers

logger = logging.getLogger(__name__)


def _run_retention_once():
    with SessionLocal() as db:
        return purge_expired_data(db, dry_run=False)


def _expire_shared_offers_once():
    from app.services.shared_truck.operations import expire_stale_offers_and_bookings

    with SessionLocal() as db:
        return expire_stale_offers_and_bookings(db)


async def _shared_offer_expiry_loop():
    while True:
        try:
            summary = await asyncio.to_thread(_expire_shared_offers_once)
            if summary.get("expired_offers") or summary.get("expired_bookings"):
                logger.info("Shared-truck expiry task processed %s", summary)
        except Exception:
            logger.exception("Scheduled shared-truck offer expiry failed")
        await asyncio.sleep(max(1, settings.SHARED_TRUCK_OFFER_EXPIRY_INTERVAL_SECONDS))


async def _retention_loop():
    while True:
        try:
            counts = await asyncio.to_thread(_run_retention_once)
            if any(counts.values()):
                logger.info("Expired data cleanup removed %s", counts)
        except Exception:
            logger.exception("Scheduled expired data cleanup failed")
        await asyncio.sleep(24 * 60 * 60)

@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.services.shared_truck.notifications import validate_sms_configuration

    validate_sms_configuration()
    # Initialize DB tables on application startup
    try:
        init_db()
    except Exception as e:
        logger.warning("Could not auto-create database tables: %s", e)

    sync_task = None
    retention_task = (
        asyncio.create_task(_retention_loop(), name="data-retention-cleanup")
        if settings.DATA_RETENTION_ENABLED else None
    )
    expiry_task = asyncio.create_task(_shared_offer_expiry_loop(), name="shared-truck-offer-expiry")
    if settings.EMAIL_AUTO_SYNC_ENABLED:
        if settings.EMAIL_CELERY_ENABLED:
            logger.info("Email inbox/reply polling is delegated to the Celery Beat service")
        elif mailbox_credentials_ready():
            sync_task = asyncio.create_task(email_sync_loop(), name="email-rfq-auto-sync")
            logger.info(
                "Automatic RFQ email sync enabled for folders %s every %s seconds",
                settings.EMAIL_SYNC_FOLDERS,
                settings.EMAIL_SYNC_INTERVAL_SECONDS,
            )
        else:
            logger.warning(
                "Automatic email sync is enabled, but EMAIL_ADDRESS or mailbox authentication credentials are missing; polling is not started"
            )
    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
        if retention_task is not None:
            retention_task.cancel()
            try:
                await retention_task
            except asyncio.CancelledError:
                pass
        if expiry_task is not None:
            expiry_task.cancel()
            try:
                await expiry_task
            except asyncio.CancelledError:
                pass

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="""
    Freight Brokers AI Platform - RFQ Upload & Processing Engine:
    
    * **Manual Upload First**: Support for `.eml`, `.msg`, `.pdf`, scanned PDFs, and image uploads.
    * **Secure Storage**: Stores original files with SHA256 checksums and UUIDs.
    * **Database UUIDs**: Every document and RFQ row is keyed with a unique UUID.
    * **Extraction & Classification**: Detects RFQs, extracts customer details and load specifications.
    * **Evidence Mapping**: Maps each extracted field to exact snippets and source locations.
    * **No Hallucination**: Explicitly flags missing fields instead of guessing.
    * **Draft Quoting**: Prepares automated draft pricing ready for broker review and approval.
    """,
    version="1.0.0",
    lifespan=lifespan
)

_PUBLIC_ROUTES = {
    "/health", "/api/health", "/api/v1/leads", "/api/v1/trial-terms",
    "/api/v1/tools/roi-calculator", "/api/v1/tools/rfq-checklist",
    "/api/v1/tools/rfq-checklist.txt", "/api/v1/demo/run-synthetic",
    "/docs", "/redoc", "/openapi.json",
}


class AuthenticationMiddleware:
    """Pure ASGI auth middleware avoids buffering request/response bodies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        if request.method == "OPTIONS" or request.url.path in _PUBLIC_ROUTES:
            await self.app(scope, receive, send)
            return
        identity = authenticate_headers(request.headers)
        if identity is None:
            response = JSONResponse(
                {
                    "detail": (
                        "A valid API key or user bearer token is required. "
                        "In Swagger, select Authorize and enter the API_SECRET_KEY as X-API-Key."
                    )
                },
                status_code=401,
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["identity"] = identity
        await self.app(scope, receive, send)


app.add_middleware(AuthenticationMiddleware)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(rfq_router, prefix=settings.API_V1_STR)
app.include_router(quotations_router)
app.include_router(maps_router)
app.include_router(loads_router)
app.include_router(operations_router)
app.include_router(commercial_router)
app.include_router(shared_truck_router)
app.include_router(email_router)
app.include_router(nlp_email_router)

@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "version": "1.0.0"
    }


def _custom_openapi():
    """Expose the API key middleware through Swagger's Authorize control."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["ApiKeyAuth"] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "Use the API_SECRET_KEY configured by the service operator.",
    }
    public_paths = _PUBLIC_ROUTES | {"/docs", "/redoc", "/openapi.json"}
    for path, operations in schema.get("paths", {}).items():
        if path in public_paths:
            continue
        for operation in operations.values():
            if isinstance(operation, dict) and "responses" in operation:
                operation["security"] = [{"ApiKeyAuth": []}]
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = _custom_openapi

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
