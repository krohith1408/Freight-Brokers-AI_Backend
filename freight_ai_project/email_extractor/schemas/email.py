from datetime import datetime
from typing import Any, Optional
import re
from pydantic import BaseModel, Field, field_validator

class OutgoingAttachment(BaseModel):
    filename: str = Field(max_length=255)
    mime_type: str = Field(default="application/octet-stream", max_length=255)
    content_base64: str

class SendEmailRequest(BaseModel):
    to: list[str]
    subject: str = Field(max_length=998)
    text: str
    html: Optional[str] = None
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    attachments: list[OutgoingAttachment] = Field(default_factory=list)

    @field_validator("to", "cc", "bcc")
    @classmethod
    def validate_addresses(cls, values):
        pattern = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
        if any(not pattern.fullmatch(value) for value in values):
            raise ValueError("Each recipient must be a valid email address")
        return values

class AttachmentView(BaseModel):
    id: str
    filename: str
    mime_type: Optional[str]
    file_size: int

class EmailView(BaseModel):
    id: str
    account_email: str
    uid: str
    message_id: Optional[str]
    sender_name: Optional[str]
    sender_email: Optional[str]
    recipient_email: list[str]
    cc: list[str]
    bcc: list[str]
    subject: Optional[str]
    body_text: Optional[str]
    body_html: Optional[str]
    received_at: Optional[datetime]
    sent_at: Optional[datetime]
    folder: str
    is_read: bool
    attachment_count: int
    attachments: list[AttachmentView] = Field(default_factory=list)
    extracted_fields: dict[str, Any] = Field(default_factory=dict)

class PaginatedEmails(BaseModel):
    total: int
    items: list[EmailView]
