from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Evidence(BaseModel):
    source_id: Literal["email_subject", "email_body", "email_metadata"]
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    quote: str
    rule_id: str


class ExtractedField(BaseModel):
    value: str | float | int | None = None
    source_value: str | None = None
    status: Literal["matched", "missing", "ambiguous", "conflicting"] = "missing"
    evidence: list[Evidence] = Field(default_factory=list)


class EmailDraftInput(BaseModel):
    subject: str | None = None
    sender: str | None = None
    received_at: datetime | None = None
    body_text: str = Field(min_length=1)


class ReviewInput(BaseModel):
    expected_version: int = Field(ge=1)
    corrections: dict[str, str | float | int | None]


class ConfirmInput(BaseModel):
    reviewed_version: int = Field(ge=1)


class DraftResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    rfq_id: str
    extraction_id: str
    status: str
    review_version: int
    confirmed_version: int | None = None
    classification: str
    matched_rule_ids: list[str]
    fields: dict[str, ExtractedField]
    issues: list[str]
    attachments: list[dict] = Field(default_factory=list)
