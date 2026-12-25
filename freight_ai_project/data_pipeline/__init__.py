"""
Freight Broker Data Pipeline Package.
Automates downloading, raw staging, cleaning, and carrier matching from Hugging Face datasets into PostgreSQL.
"""

from data_pipeline.config import config
from data_pipeline.carrier_service import CarrierService

__all__ = ["config", "CarrierService"]
