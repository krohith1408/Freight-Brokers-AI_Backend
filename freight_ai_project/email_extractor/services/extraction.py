from pathlib import Path
import tempfile
from email_extractor.services.parser import extract_business_fields

def extract_attachment_content(path: str) -> str:
    suffix = Path(path).suffix.lower()
    try:
        if suffix == ".pdf":
            from app.services.parsers.pdf_parser import PDFParser
            return PDFParser.parse_pdf_file(path).get("full_text", "")
        if suffix in {".txt", ".csv"}:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        if suffix == ".docx":
            from docx import Document
            return "\n".join(p.text for p in Document(path).paragraphs)
        if suffix == ".xlsx":
            from openpyxl import load_workbook
            book = load_workbook(path, read_only=True, data_only=True)
            return "\n".join(" | ".join(str(v) for v in row if v is not None) for sheet in book for row in sheet.iter_rows(values_only=True))
    except Exception:
        return ""
    return ""

def extract_attachment_bytes(filename: str, data: bytes) -> str:
    """Extract text from a supported attachment without persisting it."""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".txt", ".csv", ".docx", ".xlsx"}:
        return ""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
            temp.write(data)
            temp_path = temp.name
        return extract_attachment_content(temp_path)
    finally:
        if temp_path:
            Path(temp_path).unlink(missing_ok=True)

def extract_email_fields(text: str, attachments: list[tuple[str, str]]) -> dict:
    combined = text + "\n" + "\n".join(content for _, content in attachments)
    fields = extract_business_fields(combined)
    fields["attachment_extraction"] = {name: ("extracted" if content else "no_text_extracted") for name, content in attachments}
    return fields
