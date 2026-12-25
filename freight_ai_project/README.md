# Freight Brokers AI - RFQ Platform (Manual Upload & Extraction MVP)

This repository implements the **Manual Upload First** stage of the Freight Broker AI RFQ workflow. It provides high-performance FastAPI endpoints for manual upload, automated parsing, entity extraction, evidence mapping, database persistence with UUIDs, and broker quote review/approval.

## RabbitMQ and Celery email backend

Outbound emails are queued to RabbitMQ and sent by a Celery worker. Celery Beat schedules
IMAP reply checks. Configure the mail account in `.env`, then run `docker compose up --build -d`.
See [`email_queue/README.md`](email_queue/README.md) for the flow and standalone commands.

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
   - Syncs configured inbox and spam/junk folders, classifies message bodies and supported attachments first, and stores only freight RFQs and their related documents. Non-RFQ email content is not persisted.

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
| `GET` | `/api/v1/rfq/customer-history?email=...` | Authenticated list of a customer's RFQs; each shipment remains a separate record |
| `GET` | `/api/v1/rfq/dashboard` | Authenticated RFQ status, date bucket, lane, commodity, equipment, and quote summary |
| `GET` | `/api/v1/rfq/{rfq_id}` | Retrieve complete RFQ details, customer info, evidence map, and quote |
| `PUT` | `/api/v1/rfq/{rfq_id}/quote` | Broker reviews, adjusts pricing, edits fields, and approves quote |
| `GET` | `/api/v1/rfq/{rfq_id}/download` | Download original uploaded document file |
| `GET` | `/api/v1/rfq/{rfq_id}/quote-preview` | Preview the customer email and master-data quote (requires `X-API-Key`) |
| `POST` | `/api/v1/rfq/{rfq_id}/send-quote` | Send the approved quote as a reply to the customer (requires `X-API-Key`) |
| `GET` | `/health` | Service health check |

---

## 🛠️ How to Run

### 1. Start the FastAPI Server
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Interactive Swagger UI will be available at: `http://localhost:8000/docs`

### 2. Configure and sync the shared inbox
Set the `EMAIL_*` IMAP settings in `.env`, then call `POST /api/email/sync` (or compatibility endpoint `POST /api/v1/rfq/inbox/sync`) with `X-API-Key`. The sync scans configured inbox and spam/junk folders but persists only messages classified as freight RFQs. See [the API guide](docs/API_GUIDE.md) for dashboard date filters and response details. SMTP is only needed for sending quotes; inbox reading uses IMAP.

### 3. Run the Test Suite
```bash
python3 -m pytest -v
```
#uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

Complete request/response and integration examples are in [the frontend API integration guide](docs/FRONTEND_API_INTEGRATION.md) and [API guide](docs/API_GUIDE.md). Swagger is available at `/docs`, and the OpenAPI JSON is at `/openapi.json`.

## Mailbox extraction and management

The mailbox module stores complete message metadata and bodies in `emails`, attachment metadata in `email_attachments`, structured email fields in `extracted_email_data`, and resumable folder state in `email_sync_state`. Freight RFQs recognized in incoming email are saved to `rfq_records` with `source_type=SHARED_INBOX` and a `source_email_id` link to their source message. Local spaCy/rule-based NLP extracts RFQ fields without a key and saves evidence snippets in the RFQ row. `OPENAI_API_KEY` is optional and enables hosted LLM extraction; if unavailable, local NLP is used. Attachment bytes are stored under `ATTACHMENT_DIRECTORY`; downloaded files are never executed. IMAP runs in read-only folder mode and fetches with `BODY.PEEK`, so sync does not change message read/unread state. Each committed email and its sync UID update are transactional. Repeated syncs are idempotent by account, folder, and IMAP UID.

### Configure `.env`

Set `EMAIL_ADDRESS`, `EMAIL_APP_PASSWORD`, and a strong random `API_SECRET_KEY`. Configure `EMAIL_SYNC_FOLDERS` to include inbox and spam/junk folders; Gmail commonly exposes spam as `[Gmail]/Spam`, while Outlook commonly uses `Junk Email`. Folder naming can vary by provider/account language, so adjust this value to the actual IMAP mailbox folder names. Do not send mailbox credentials over chat or commit `.env`. Gmail commonly uses `imap.gmail.com:993` and `smtp.gmail.com:587`; Outlook.com commonly uses `outlook.office365.com:993` and `smtp-mail.outlook.com:587`; Microsoft 365 business commonly uses `outlook.office365.com:993` and `smtp.office365.com:587`. Provider security settings and OAuth requirements can change; use the mailbox provider's current documentation. For Gmail, Google recommends signing in with Google; app passwords are a fallback for accounts with 2-Step Verification, not the preferred method ([Gmail setup](https://support.google.com/mail/answer/7126229), [app passwords](https://support.google.com/mail/answer/185833)). Outlook.com requires OAuth2/Modern Auth for IMAP/SMTP ([Microsoft server settings](https://support.microsoft.com/en-gb/outlook/pop-imap-and-smtp-settings-for-outlook-com?nochrome=true)). Set `EMAIL_AUTH_METHOD=oauth2` and provide a pre-issued bearer token in `EMAIL_OAUTH_ACCESS_TOKEN`; token acquisition and refresh must be managed securely outside this service. For app-password auth on providers that allow it, use `EMAIL_AUTH_METHOD=app_password` and `EMAIL_APP_PASSWORD`.

The `.env.example` has blank credential fields. Generate a REST API key with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` and store it as `API_SECRET_KEY`. Set `EMAIL_PROVIDER=gmail` or `outlook`, matching `IMAP_HOST`, `SMTP_HOST`, and ports. `EMAIL_SYNC_FOLDERS` defaults to `INBOX,[Gmail]/Spam` for Gmail and is adjusted to `INBOX,Junk Email` for Outlook/Microsoft 365 unless explicitly configured. Automatic polling is enabled by default with `EMAIL_AUTO_SYNC_ENABLED=True` and checks every configured folder every 10 seconds (`EMAIL_SYNC_INTERVAL_SECONDS=10`). It extracts new freight RFQs and matches customer replies to sent quote threads. With `AUTO_SEND_COMPLETE_RFQ_QUOTES=True`, complete Inbox RFQs with a calculated total are automatically emailed without a broker approval step. When no exact lane cost exists, the engine can calculate a labeled estimate from master ZIP coordinates and master cost-per-mile benchmarks; the email and PDF identify estimate-based pricing. Missing shipment fields, unsupported equipment, unpriced requirements, unresolved locations, and Spam/Junk RFQs wait for broker review. Internal cost details stay in the quote UI. `FETCH_UNREAD_ONLY=True` fetches unread mail; otherwise sync reads new UIDs after each folder's last successful UID. `EMAIL_LIMIT` controls the per-call maximum batch size. Attachments are saved under `ATTACHMENT_DIRECTORY` with generated filenames, only allowlisted extensions, and the `ATTACHMENT_MAX_BYTES` limit. PDF, TXT, CSV, DOCX, and XLSX text is included in structured field extraction when the optional parser dependency supports it; DOC, XLS, images, and ZIP are safely saved but not text-parsed by the initial rule extractor.

### Install, migrate, and run

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
sudo pg_ctlcluster 18 main start  # skip if PostgreSQL is already running
sudo -u postgres createdb --owner=postgres freight_brokers_ai_project  # one-time database creation
python3 -m alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

The `.env` database URL points to local PostgreSQL on `localhost:5432`. Create the configured database before running migrations; the `createdb` command above is a one-time step. The email tables use JSONB on PostgreSQL and JSON for SQLite-based local tests. Set `API_SECRET_KEY` before using email APIs; send it in the `X-API-Key` header. The key protects sync, message content, attachments, search, and send endpoints. After syncing, list inbox- and spam-generated freight quotes with `GET /api/v1/rfq?source_type=SHARED_INBOX`. Each RFQ has a `source_email_id`; use it with `GET /api/emails/{source_email_id}` to review the complete source message.

The synthetic RFQ email simulator and its import/validation commands are documented in [docs/RFQ_SIMULATOR.md](docs/RFQ_SIMULATOR.md). Simulator RFQs use `source_type=SIMULATOR` and can be isolated from live inbox data in the RFQ API and dashboard.

### Email API

All APIs are documented in Swagger at `/docs`.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/email/connect` | Test IMAP connection and folder access |
| POST | `/api/email/sync?limit=100` | Fetch a bounded UID batch, persist messages and attachments |
| GET | `/api/email/fetch/{uid}` | Fetch one UID without changing its read state |
| GET | `/api/email/by-date?start=2025-01-01&end=2025-01-31` | Fetch a bounded date range |
| GET | `/api/emails?skip=0&limit=50` | Paginated email list; optional `q` search |
| GET | `/api/emails/{id}` | Full email and extracted data |
| GET | `/api/emails/{id}/attachments` | Attachment metadata |
| GET | `/api/attachments/{id}/download` | Download a stored attachment |
| GET | `/api/emails/search?q=invoice` | Search email content and sender |
| GET | `/api/emails/unread` | Locally recorded unread messages |
| POST | `/api/email/send` | Send plain text / HTML with optional CC, BCC, and base64 attachments |
| GET | `/api/extracted-data` | Paginated rule-based structured extraction |
| GET | `/api/health` | Health check |

Example:

```bash
curl -H "X-API-Key: $API_SECRET_KEY" -X POST http://localhost:8000/api/email/connect
curl -H "X-API-Key: $API_SECRET_KEY" -X POST 'http://localhost:8000/api/email/sync?limit=100'
```

Bcc recipients and read state may not be present in messages returned by the provider; the database stores Bcc only when the message source exposes it. Rules extract business identifiers, amounts, phone numbers, dates, and URLs when explicitly labeled or present. They do not infer absent values, and the original bodies remain stored to allow review. OAuth token refresh, scheduled sync, and advanced OCR/document extraction need provider-specific setup beyond this initial implementation.

### Master-data freight quotes and customer replies

For the versioned freight calculation, broker review and approval workflow with a customer PDF, use the new engine APIs under `/api/quotations/*`. The code is in `app/services/freight_engine/`; examples and current master-data coverage are documented in [Freight quotation engine](docs/FREIGHT_QUOTATION_ENGINE.md). Exact-lane data is used where available; missing pricing inputs are returned as incomplete for broker review.

Quote distance and transit time come from a live OSRM road-route request using resolved location coordinates; master-data distance files and straight-line distance estimates are not used for quote routing. `master_data/master_freight_costs.csv` remains available for pricing and operating-cost benchmarks. If OSRM cannot return a route, the quote has no verified distance and remains for broker review. Draft amount and breakdown for the compatibility flow are saved on `rfq_records.quote_breakdown`.

Customer email is a two-step broker workflow for manual uploads. Shared inbox RFQs that meet the required data checks are automatically calculated and emailed; estimates from master lane benchmarks and accessorial estimate rates are identified as estimates in the customer email and PDF.

1. `GET /api/v1/rfq/{id}/quote-preview` with `X-API-Key` shows the recipient, reply subject, and exact message without sending it.
2. Approve the RFQ and amount using `PUT /api/v1/rfq/{id}/quote` with `status: "APPROVED"`. Then call `POST /api/v1/rfq/{id}/send-quote` with the `X-API-Key` header. This sends a threaded reply to the source customer message, saves the final amount/breakdown, and changes RFQ status to `QUOTED`. Repeated sends are blocked by the status check.

The customer email contains the total, per-mile price, lane, estimated miles, and available pickup/delivery/equipment details. Internal cost components and broker margin are not included.

## Map geocoding and driving routes

Map calls are made only by the FastAPI backend. The maps endpoints require the existing `X-API-Key` authentication (`API_SECRET_KEY`) and use `MAPS_TENANT_ID` as the server-side tenant for RFQ access. Configure a distinct authenticated deployment or replace this single-tenant API-key guard with your identity provider before serving multiple customer companies. Existing RFQs created before this feature have no tenant owner; assign `rfq_records.tenant_id` through a trusted administrative migration before accessing their routes.

Configure `NOMINATIM_BASE_URL`, `OSRM_BASE_URL`, `NOMINATIM_USER_AGENT`, `GEOCODE_CACHE_TTL_HOURS`, `ROUTE_CACHE_TTL_HOURS`, and `MAPS_TENANT_ID` in `.env`. Public OSM demo services are defaults for development. Production deployments should use a properly configured/self-hosted or licensed provider. Apply database changes with `alembic upgrade head`.

Endpoints:

- `POST /api/maps/geocode`
- `POST /api/maps/route`
- `POST /api/rfqs/{rfq_id}/route`
- `GET /api/rfqs/{rfq_id}/route`

Successful route replacements retain the previous route snapshot and an audit action in `rfq_route_audit`. RFQs created by the current upload endpoint are assigned the configured `MAPS_TENANT_ID`; other trusted RFQ creation workflows should set `tenant_id` in the same way.
