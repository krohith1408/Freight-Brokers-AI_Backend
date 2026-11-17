from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, ConfigDict

class EvidenceItem(BaseModel):
    value: Any = None
    evidence_snippet: Optional[str] = None
    source_location: Optional[str] = None
    confidence: float = 1.0

class CustomerDetails(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    company: Optional[str] = None

class LoadDetails(BaseModel):
    origin_city: Optional[str] = None
    origin_state: Optional[str] = None
    origin_zip: Optional[str] = None
    origin_raw: Optional[str] = None

    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None
    destination_raw: Optional[str] = None

    pickup_date: Optional[str] = None
    pickup_time_window: Optional[str] = None
    delivery_date: Optional[str] = None
    delivery_time_window: Optional[str] = None

    equipment_type: Optional[str] = None
    weight_lbs: Optional[float] = None
    commodity: Optional[str] = None
    pallet_count: Optional[int] = None
    dimensions: Optional[str] = None
    special_requirements: List[str] = Field(default_factory=list)

class RFQUpdateQuoteRequest(BaseModel):
    draft_quote_amount: Optional[float] = None
    quote_currency: Optional[str] = "USD"
    status: Optional[str] = None  # PENDING_REVIEW, APPROVED, REJECTED, QUOTED
    broker_notes: Optional[str] = None

    # Allows broker to adjust any extracted field during review
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    customer_phone: Optional[str] = None
    customer_company: Optional[str] = None

    origin_city: Optional[str] = None
    origin_state: Optional[str] = None
    origin_zip: Optional[str] = None
    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None

    pickup_date: Optional[str] = None
    delivery_date: Optional[str] = None
    equipment_type: Optional[str] = None
    weight_lbs: Optional[float] = None
    commodity: Optional[str] = None

class DocumentResponse(BaseModel):
    id: str
    original_filename: str
    file_size_bytes: int
    mime_type: Optional[str]
    file_hash_sha256: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

class RFQResponse(BaseModel):
    id: str
    document_id: Optional[str] = None
    source_type: str
    is_rfq: bool
    rfq_classification: str
    confidence_score: float

    # Customer
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    customer_phone: Optional[str] = None
    customer_company: Optional[str] = None

    # Load Details
    origin_city: Optional[str] = None
    origin_state: Optional[str] = None
    origin_zip: Optional[str] = None
    origin_raw: Optional[str] = None

    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None
    destination_raw: Optional[str] = None

    pickup_date: Optional[str] = None
    pickup_time_window: Optional[str] = None
    delivery_date: Optional[str] = None
    delivery_time_window: Optional[str] = None

    equipment_type: Optional[str] = None
    weight_lbs: Optional[float] = None
    commodity: Optional[str] = None
    pallet_count: Optional[int] = None
    dimensions: Optional[str] = None
    special_requirements: List[str] = Field(default_factory=list)

    # Verification / AI Transparency
    missing_fields: List[str] = Field(default_factory=list)
    evidence_map: Dict[str, Any] = Field(default_factory=dict)
    raw_text: Optional[str] = None

    # Quoting & Status
    status: str
    draft_quote_amount: Optional[float] = None
    quote_currency: str
    broker_notes: Optional[str] = None

    created_at: datetime
    updated_at: datetime

    document: Optional[DocumentResponse] = None

    model_config = ConfigDict(from_attributes=True)

class RFQListResponse(BaseModel):
    total: int
    items: List[RFQResponse]
