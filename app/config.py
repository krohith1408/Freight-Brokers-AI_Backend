import os
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    PROJECT_NAME: str = "Freight Brokers AI - RFQ Platform"
    API_V1_STR: str = "/api/v1"
    
    # Storage settings
    BASE_DIR: str = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    UPLOAD_DIR: str = os.path.join(BASE_DIR, "uploads")
    MAX_FILE_SIZE_BYTES: int = 25 * 1024 * 1024  # 25 MB
    
    # Allowed upload extensions
    ALLOWED_EXTENSIONS: set = {
        ".eml", ".msg", 
        ".pdf", 
        ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".bmp",
        ".txt"
    }
    
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{os.path.join(BASE_DIR, 'freight_rfq.db')}")
    
    # Default quoting parameters (baseline estimation)
    DEFAULT_BASE_RATE_PER_MILE: float = 2.45
    REEFER_SURCHARGE_PER_MILE: float = 0.50
    FLATBED_SURCHARGE_PER_MILE: float = 0.40

    model_config = SettingsConfigDict(case_sensitive=True)

settings = Settings()

# Ensure uploads directory exists
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
