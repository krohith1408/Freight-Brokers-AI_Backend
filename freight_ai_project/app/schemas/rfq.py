from datetime import date, datetime
from typing import Optional, List, Dict, Any, Literal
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
    phone_number: Optional[str] = None
    company: Optional[str] = None

class LoadDetails(BaseModel):
    from_address: Optional[str] = None
    origin_city: Optional[str] = None
    origin_state: Optional[str] = None
    origin_zip: Optional[str] = None
    origin_raw: Optional[str] = None

    to_address: Optional[str] = None
    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None
    destination_raw: Optional[str] = None

    pickup_date: Optional[str] = None
    pickup_time_window: Optional[str] = None
    delivery_date: Optional[str] = None
    delivery_time_window: Optional[str] = None

    equipment_type: Optional[str] = None
    item_transport: Optional[str] = None
    commodity: Optional[str] = None
    weight_lbs: Optional[float] = None
    weight: Optional[float] = None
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
    origin_raw: Optional[str] = None
    from_address: Optional[str] = None
    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None
    destination_raw: Optional[str] = None
    to_address: Optional[str] = None

    pickup_date: Optional[str] = None
    delivery_date: Optional[str] = None
    equipment_type: Optional[str] = None
    weight_lbs: Optional[float] = None
    commodity: Optional[str] = None
    special_requirements: Optional[List[str]] = None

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
    source_email_id: Optional[str] = None
    source_type: str
    is_rfq: bool
    rfq_classification: str
    confidence_score: float

    # Customer
    customer_name: Optional[str] = None
    customer_email: Optional[str] = None
    customer_phone: Optional[str] = None
    phone_number: Optional[str] = None
    customer_company: Optional[str] = None

    # Load Details & Addresses
    from_address: Optional[str] = None
    origin_city: Optional[str] = None
    origin_state: Optional[str] = None
    origin_zip: Optional[str] = None
    origin_raw: Optional[str] = None

    to_address: Optional[str] = None
    destination_city: Optional[str] = None
    destination_state: Optional[str] = None
    destination_zip: Optional[str] = None
    destination_raw: Optional[str] = None

    pickup_date: Optional[str] = None
    pickup_time_window: Optional[str] = None
    delivery_date: Optional[str] = None
    delivery_time_window: Optional[str] = None

    equipment_type: Optional[str] = None
    item_transport: Optional[str] = None
    commodity: Optional[str] = None
    weight_lbs: Optional[float] = None
    weight: Optional[float] = None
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
    quote_breakdown: Dict[str, Any] = Field(default_factory=dict)
    quote_currency: str
    broker_notes: Optional[str] = None
    customer_response_status: str = "NOT_SENT"
    customer_reply_email_id: Optional[str] = None
    customer_replied_at: Optional[datetime] = None

    created_at: datetime
    updated_at: datetime

    document: Optional[DocumentResponse] = None

    model_config = ConfigDict(from_attributes=True)

class RFQListResponse(BaseModel):
    total: int
    items: List[RFQResponse]


class RFQDashboardFilters(BaseModel):
    period: Literal["day", "month", "year"]
    date_from: date
    date_to: date
    source_type: Optional[str] = None


class RFQDashboardSummary(BaseModel):
    total_rfqs: int
    quotes_sent: int
    win_rate_percent: Optional[float] = None
    average_margin_amount: Optional[float] = None
    average_margin_percent: Optional[float] = None
    pending_quotes: int
    ai_accuracy_percent: Optional[float] = None
    average_response_time_minutes: Optional[float] = None
    active_loads: Optional[int] = None


class RFQDashboardTimeBucket(BaseModel):
    period: str
    total: int
    statuses: Dict[str, int]
    quote_amount_total: float
    rfqs_received: int
    quotes_sent: int
    average_response_time_minutes: Optional[float] = None
    ai_accuracy_percent: Optional[float] = None


class RFQDashboardCountItem(BaseModel):
    name: str
    count: int


class RFQDashboardLane(BaseModel):
    lane: str
    count: Optional[int] = None
    loads_count: Optional[int] = None
    average_margin_amount: Optional[float] = None
    total_margin_amount: Optional[float] = None


class RFQDashboardAvailability(BaseModel):
    margin: bool
    outcomes: bool
    ai_accuracy: bool
    response_time: bool
    loads: bool


class RFQDashboardResponse(BaseModel):
    filters: RFQDashboardFilters
    summary: RFQDashboardSummary
    status_counts: Dict[str, int]
    quotes: Dict[str, Any]
    time_series: List[RFQDashboardTimeBucket]
    quote_outcomes: List[RFQDashboardCountItem]
    profitable_lanes: List[RFQDashboardLane]
    equipment_demand: List[RFQDashboardCountItem]
    load_status_counts: Dict[str, int]
    data_availability: RFQDashboardAvailability
    customer_response_counts: Dict[str, int] = Field(default_factory=dict)
    # Backwards-compatible fields used by the existing React/API consumers.
    total_rfqs: int
    top_lanes: List[RFQDashboardLane]
    commodities: List[RFQDashboardCountItem]
    transport_types: List[RFQDashboardCountItem]
