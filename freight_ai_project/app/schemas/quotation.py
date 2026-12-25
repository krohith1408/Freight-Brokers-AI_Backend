from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class QuotationReviewRequest(BaseModel):
    quote_amount: Optional[Decimal] = Field(default=None, gt=0)
    carrier_cost_amount: Optional[Decimal] = Field(default=None, ge=0)
    broker_notes: Optional[str] = None


class QuotationCalculationResponse(BaseModel):
    id: str
    rfq_id: str
    parent_calculation_id: Optional[str] = None
    calculation_version: str
    status: str
    input_snapshot: dict[str, Any]
    result: dict[str, Any]
    recommended_amount: Optional[Decimal] = None
    approved_amount: Optional[Decimal] = None
    carrier_cost_amount: Optional[Decimal] = None
    currency: str
    broker_notes: Optional[str] = None
    automatic_send: bool = False
    outbound_message_id: Optional[str] = None
    delivery_error: Optional[str] = None
    calculated_at: datetime
    approved_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class QuotationCalculationListResponse(BaseModel):
    rfq_id: str
    total: int
    items: list[QuotationCalculationResponse]
