import os, re, uuid
from pathlib import Path
from app.config import settings

ALLOWED = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt", ".png", ".jpg", ".jpeg", ".zip"}
EXPECTED_MIME = {
    ".pdf": {"application/pdf"}, ".doc": {"application/msword"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ".xls": {"application/vnd.ms-excel"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".csv": {"text/csv", "application/csv", "text/plain"},
    ".txt": {"text/plain"}, ".png": {"image/png"},
    ".jpg": {"image/jpeg"}, ".jpeg": {"image/jpeg"},
    ".zip": {"application/zip", "application/x-zip-compressed"},
}

def store_attachment(filename: str, data: bytes, mime_type: str):
    safe_name = Path(filename.replace("\\", "/")).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in ALLOWED: return None
    normalized_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime and normalized_mime not in EXPECTED_MIME[suffix] and normalized_mime != "application/octet-stream": return None
    if len(data) > settings.ATTACHMENT_MAX_BYTES: return None
    os.makedirs(settings.ATTACHMENT_DIRECTORY, mode=0o700, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{suffix}"
    target = os.path.abspath(os.path.join(settings.ATTACHMENT_DIRECTORY, stored))
    if os.path.commonpath([target, os.path.abspath(settings.ATTACHMENT_DIRECTORY)]) != os.path.abspath(settings.ATTACHMENT_DIRECTORY): return None
    with open(target, "xb") as out: out.write(data)
    return {"filename": safe_name[:512], "stored_filename": stored, "file_path": target, "mime_type": mime_type[:255], "file_size": len(data)}
