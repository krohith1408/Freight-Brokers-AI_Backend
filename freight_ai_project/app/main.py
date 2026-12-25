from contextlib import asynccontextmanager
import asyncio
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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
from email_extractor.services.background_sync import email_sync_loop, mailbox_credentials_ready

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize DB tables on application startup
    try:
        init_db()
    except Exception as e:
        logger.warning("Could not auto-create database tables: %s", e)

    sync_task = None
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

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
