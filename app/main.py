from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.database import init_db
from app.routers.rfq import router as rfq_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize DB tables on application startup
    init_db()
    yield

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
