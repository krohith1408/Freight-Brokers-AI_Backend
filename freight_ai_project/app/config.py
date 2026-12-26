import os
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator

class Settings(BaseSettings):
    PROJECT_NAME: str = "Freight Brokers AI - RFQ Platform"
    API_V1_STR: str = "/api/v1"

    # Storage settings
    BASE_DIR: str = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    UPLOAD_DIR: str = os.path.join(BASE_DIR, "uploads")
    MAX_FILE_SIZE_BYTES: int = 25 * 1024 * 1024  # 25 MB
    MAX_EMAIL_UPLOAD_BYTES: int = 5 * 1024 * 1024
    MAX_EMAIL_TEXT_CHARACTERS: int = 100_000
    
    # Allowed upload extensions
    ALLOWED_EXTENSIONS: set = {
        ".eml", ".msg", 
        ".pdf", 
        ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".bmp",
        ".txt", ".csv"
    }
    
    # Local PostgreSQL defaults (port 5432, database freight_brokers_ai_project)
    DB_USER: str = "postgres"
    DB_PASSWORD: str = "postgres"
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "freight_brokers_ai_project"

    # Database URL
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        f"postgresql+psycopg2://postgres:postgres@localhost:5432/freight_brokers_ai_project"
    )
    
    # Default quoting parameters (baseline estimation)
    DEFAULT_BASE_RATE_PER_MILE: float = 2.45
    REEFER_SURCHARGE_PER_MILE: float = 0.50
    FLATBED_SURCHARGE_PER_MILE: float = 0.40
    MIN_MARGIN_PERCENT: float = 8.0
    DEFAULT_QUOTE_EXPIRY_HOURS: int = 48
    BROKER_EMAIL_SIGNATURE: str = "Freight Quotes Team"
    BROKER_NOTIFICATION_EMAIL: str = ""
    DATA_RETENTION_ENABLED: bool = False
    ESTIMATED_AI_COST_PER_QUOTE_USD: float = 0.01

    # Shared inbox settings. Use an app password where the provider requires one.
    INBOX_IMAP_HOST: str = ""
    INBOX_IMAP_PORT: int = 993
    INBOX_EMAIL: str = ""
    INBOX_PASSWORD: str = ""
    INBOX_FOLDER: str = "INBOX"

    # General email extraction and sending (incoming uses IMAP; SMTP sends only).
    EMAIL_PROVIDER: str = "gmail"
    EMAIL_ADDRESS: str = ""
    EMAIL_AUTH_METHOD: str = "app_password"
    EMAIL_APP_PASSWORD: str = ""
    EMAIL_OAUTH_ACCESS_TOKEN: str = ""
    IMAP_HOST: str = "imap.gmail.com"
    IMAP_PORT: int = 993
    IMAP_USE_SSL: bool = True
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USE_TLS: bool = True
    EMAIL_FOLDER: str = "INBOX"
    EMAIL_SYNC_FOLDERS: str = "INBOX,[Gmail]/Spam"
    EMAIL_LIMIT: int = 100
    EMAIL_AUTO_SYNC_ENABLED: bool = True
    EMAIL_CELERY_ENABLED: bool = True
    EMAIL_SYNC_INTERVAL_SECONDS: int = 10
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    SHARED_TRUCK_OFFER_EXPIRY_INTERVAL_SECONDS: int = 5
    SHARED_TRUCK_SMS_FAKE_LOCAL: bool = False
    SHARED_TRUCK_SMS_ACCOUNT_SID: str = ""
    SHARED_TRUCK_SMS_AUTH_TOKEN: str = ""
    SHARED_TRUCK_SMS_FROM: str = ""
    CELERY_BROKER_URL: str = "amqp://guest:guest@localhost:5672//"
    CELERY_RESULT_BACKEND: str = "rpc://"
    # Automatic RFQ quote sending (disabled by default; broker review required when false).
    AUTO_SEND_COMPLETE_RFQ_QUOTES: bool = False
    AUTO_SEND_MAX_AMOUNT: float = 0.0
    AUTO_SEND_ALLOWED_SENDERS: str = ""
    AUTO_SEND_MAX_SMTP_RETRIES: int = 3
    CSV_MAX_UPLOAD_BYTES: int = 20 * 1024 * 1024
    CSV_MAX_ROWS: int = 50000
    CSV_BATCH_CHUNK_SIZE: int = 500
    EMAIL_SEND_RATE_LIMIT: str = "60/m"
    EMAIL_OUTBOX_REPUBLISH_SECONDS: int = 30
    FETCH_UNREAD_ONLY: bool = False
    DOWNLOAD_ATTACHMENTS: bool = True
    ATTACHMENT_DIRECTORY: str = os.path.join(BASE_DIR, "extracted_data", "attachments")
    ATTACHMENT_MAX_BYTES: int = 20 * 1024 * 1024
    API_SECRET_KEY: str = ""
    OPENAI_API_KEY: str = ""
    RFQ_LLM_MODEL: str = "gpt-4.1-mini"
    RFQ_LLM_TIMEOUT_SECONDS: int = 30
    LLM_PROVIDER: str = "auto"  # auto, ollama, openai
    OLLAMA_BASE_URL: str = ""
    OLLAMA_MODEL: str = "qwen2.5:3b"
    OLLAMA_TIMEOUT_SECONDS: int = 180
    NOMINATIM_BASE_URL: str = "https://nominatim.openstreetmap.org"
    OSRM_BASE_URL: str = "https://router.project-osrm.org"
    NOMINATIM_USER_AGENT: str = "FreightIQ-AI/1.0"
    GEOCODE_CACHE_TTL_HOURS: int = 168
    ROUTE_CACHE_TTL_HOURS: int = 168
    MAPS_TENANT_ID: str = ""

    @model_validator(mode="after")
    def set_known_provider_hosts(self):
        provider = self.EMAIL_PROVIDER.strip().lower().replace(" ", "")
        if provider == "outlook":
            if self.IMAP_HOST == "imap.gmail.com": self.IMAP_HOST = "outlook.office365.com"
            if self.SMTP_HOST == "smtp.gmail.com": self.SMTP_HOST = "smtp-mail.outlook.com"
            if self.EMAIL_SYNC_FOLDERS == "INBOX,[Gmail]/Spam": self.EMAIL_SYNC_FOLDERS = "INBOX,Junk Email"
        elif provider in {"microsoft365", "office365"}:
            if self.IMAP_HOST == "imap.gmail.com": self.IMAP_HOST = "outlook.office365.com"
            if self.SMTP_HOST == "smtp.gmail.com": self.SMTP_HOST = "smtp.office365.com"
            if self.EMAIL_SYNC_FOLDERS == "INBOX,[Gmail]/Spam": self.EMAIL_SYNC_FOLDERS = "INBOX,Junk Email"
        return self

    model_config = SettingsConfigDict(
        case_sensitive=True,
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="allow"
    )

settings = Settings()

# Ensure uploads directory exists
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
