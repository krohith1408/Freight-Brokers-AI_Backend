# Freight Brokers AI - RFQ Platform (Manual Upload & Extraction MVP)

This repository implements the **Manual Upload First** stage of the Freight Broker AI RFQ workflow. It provides high-performance FastAPI endpoints for manual upload, automated parsing, entity extraction, evidence mapping, database persistence with UUIDs, and broker quote review/approval.

---

## 🎯 Architecture & Workflow

```text
Customer sends email / PDF / Image
              |
              v
Broker uploads file (.eml, .msg, .pdf, .jpg, .png)
              |
              v
FastAPI Upload Endpoint (/api/v1/rfq/upload)
              |
              +---> Secure File Storage & SHA-256 Checksum
              +---> Persist Document Record (UUID primary key)
              +---> Content Parser (EML, Outlook MSG, Native PDF, OCR for Scanned/Images)
              +---> AI / Rule Extraction Engine:
              |       * RFQ Classification
              |       * Customer Details (Name, Email, Phone, Company)
              |       * Load Details (Origin, Destination, Dates, Equipment, Weight, Commodity)
              |       * Source Evidence Mapping (Snippet + Confidence + Location)
              |       * Missing Field Flagging (Flags missing info; never hallucinates)
              +---> Draft Quote Preparation
              +---> Persist RFQ Record (UUID primary key)
              |
              v
Broker Reviews, Adjusts Pricing, Approves Quote (/api/v1/rfq/{id}/quote)
```

---

## 🚀 Key Features

1. **Multi-Format Support**:
   - `.eml` (RFC 822 MIME standard email files with attachment parsing)
   - `.msg` (Outlook Compound File Binary Format via `olefile`)
   - `.pdf` (Native text extraction and scanned page detection via `pypdfium2`)
   - Images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.tiff`, `.bmp`) with OCR pipeline
2. **UUID Primary Keys**:
   - Every uploaded document (`rfq_documents`) and every extracted RFQ (`rfq_records`) gets a guaranteed unique UUID (`uuid4`).
3. **Evidence Mapping**:
   - Every extracted field includes its `evidence_snippet`, `source_location` (e.g. `email_header`, `signature_company`, `location_explicit_marker`), and `confidence` score.
4. **No Hallucination (Strict Missing Field Flagging)**:
   - Mandatory quoting fields (`origin`, `destination`, `pickup_date`, `equipment_type`, `weight_lbs`) are strictly verified. If absent, they are explicitly added to `missing_fields` instead of guessed.
5. **Broker Review & Pricing Workflow**:
   - Prepares an automated draft quote based on equipment and estimated lane mileage.
   - Broker can edit customer/load details, set rate, add internal notes, and transition status (`PENDING_REVIEW` -> `APPROVED` / `REJECTED`).
6. **Next Release Ready**:
   - Designed with a `source_type` field (`MANUAL_UPLOAD` vs `SHARED_INBOX`), enabling seamless future addition of Gmail/Outlook OAuth mailbox sync.

---

## 📁 Project Structure

```
.
├── app/
│   ├── config.py                   # App settings (file limits, allowed formats, quoting rates)
│   ├── database.py                 # SQLAlchemy DB engine & SessionLocal (SQLite/PostgreSQL)
│   ├── main.py                     # FastAPI application setup & health check
│   ├── models/
│   │   ├── __init__.py
│   │   └── rfq.py                  # RFQDocument & RFQRecord models with UUID primary keys
│   ├── schemas/
│   │   ├── __init__.py
│   │   └── rfq.py                  # Pydantic request/response schemas & EvidenceItem
│   ├── services/
│   │   ├── file_storage.py         # File saving, SHA-256 validation, size limits
│   │   ├── quote_service.py        # Draft quote & highway mileage estimation
│   │   ├── extractor.py            # Classification, customer & load extraction, evidence map
│   │   └── parsers/
│   │       ├── email_parser.py     # .eml and .msg email parser
│   │       ├── pdf_parser.py       # pypdfium2 PDF page text & scanned page extractor
│   │       └── ocr_service.py      # Tesseract / Vision OCR pipeline
│   └── routers/
│       ├── __init__.py
│       └── rfq.py                  # FastAPI router endpoints
├── tests/
│   ├── test_rfq_api.py             # End-to-end API tests (EML, PDF, Image, Review, Download)
│   └── test_parsers.py             # Unit tests for email, attachments, and extractors
└── README.md
```

---

## 📡 API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/v1/rfq/upload` | Upload `.eml`, `.msg`, `.pdf`, or image; extracts data & stores in DB with UUID |
| `GET` | `/api/v1/rfq` | List all RFQs with pagination and status/is_rfq filters |
| `GET` | `/api/v1/rfq/{rfq_id}` | Retrieve complete RFQ details, customer info, evidence map, and quote |
| `PUT` | `/api/v1/rfq/{rfq_id}/quote` | Broker reviews, adjusts pricing, edits fields, and approves quote |
| `GET` | `/api/v1/rfq/{rfq_id}/download` | Download original uploaded document file |
| `GET` | `/health` | Service health check |

---

## 🛠️ How to Run

### 1. Start the FastAPI Server
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Interactive Swagger UI will be available at: `http://localhost:8000/docs`

### 2. Run the Test Suite
```bash
python3 -m pytest -v
```
