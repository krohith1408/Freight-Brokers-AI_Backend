# Freight Broker AI API Guide

FastAPI serves interactive Swagger at `/docs` and its OpenAPI document at `/openapi.json`.

For the complete React/frontend integration reference—including request/response shapes and user workflows—see [Frontend API Integration](FRONTEND_API_INTEGRATION.md). The freight quote calculation and customer PDF workflow has additional detail in [Freight Quotation API Integration](FREIGHT_QUOTATION_ENGINE.md).

## Base URL and authentication

Local base URL: `http://localhost:8000`.

Pass the value of `API_SECRET_KEY` from `.env` in the `X-API-Key` header for these routes:

- Mailbox and email routes under `/api/email/*`, `/api/emails/*`, `/api/attachments/*`, and `/api/extracted-data`.
- Quote preview, quote breakdown, and quote sending routes under `/api/v1/rfq/{rfq_id}/*`.
- RFQ dashboard and inbox sync at `/api/v1/rfq/dashboard` and `/api/v1/rfq/inbox/sync`.
- Versioned freight quotation endpoints under `/api/quotations/*`.

Manual RFQ upload, list, detail, review, file download, and carrier lookup routes currently do not require this header.

```bash
export API_KEY="$(sed -n 's/^API_SECRET_KEY=//p' .env)"
```

Keep the key private. Restart Uvicorn after changing `.env`.

## Health

| Method | Path | Auth | Result |
|---|---|---|---|
| GET | `/health` | No | API health and project name |
| GET | `/api/health` | No | Email service health |

## RFQ and quote APIs

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/api/v1/rfq/upload` | No | Upload an email, PDF, image, or text RFQ; parse and save it |
| POST | `/api/v1/rfq/inbox/sync` | `X-API-Key` | Compatibility alias for configured inbox and spam/junk RFQ-only sync |
| GET | `/api/v1/rfq/customer-history?email=...` | `X-API-Key` | List RFQs for one customer email, newest first, without merging separate loads |
| GET | `/api/v1/rfq/dashboard` | `X-API-Key` | RFQ totals, workflow status, time buckets, lanes, commodities, transport types, and quote aggregates |
| GET | `/api/v1/rfq` | No | Paginated RFQ list |
| GET | `/api/v1/rfq/{rfq_id}` | No | Full RFQ record, evidence, draft amount, and quote breakdown |
| PUT | `/api/v1/rfq/{rfq_id}/quote` | No | Edit extracted fields, price, status, and broker notes |
| GET | `/api/v1/rfq/{rfq_id}/download` | No | Download uploaded source document |
| GET | `/api/v1/rfq/{rfq_id}/matched-carriers` | No | Find carriers for the RFQ lane and equipment |
| GET | `/api/v1/rfq/{rfq_id}/quote-breakdown` | `X-API-Key` | Internal detailed costs and master-data sources |
| GET | `/api/v1/rfq/{rfq_id}/quote-preview` | `X-API-Key` | Customer recipient, subject, and exact email body; sends nothing |
| POST | `/api/v1/rfq/{rfq_id}/send-quote` | `X-API-Key` | Send an approved quote as a reply and mark RFQ `QUOTED` |
| POST | `/api/quotations/calculate/{rfq_id}` | `X-API-Key` | Create a versioned engine calculation for an RFQ |
| GET | `/api/quotations/rfq/{rfq_id}` | `X-API-Key` | List saved automatic/manual quote calculations for the RFQ |
| GET | `/api/quotations/{quotation_id}` | `X-API-Key` | Read a saved calculation, review state, and result |
| GET | `/api/quotations/{quotation_id}/breakdown` | `X-API-Key` | Read costs, pricing, source warnings, and route details |
| POST | `/api/quotations/{quotation_id}/recalculate` | `X-API-Key` | Create a new linked calculation version |
| PATCH | `/api/quotations/{quotation_id}/review` | `X-API-Key` | Set optional broker price override and notes |
| POST | `/api/quotations/{quotation_id}/approve` | `X-API-Key` | Approve the calculation's reviewed amount |
| POST | `/api/quotations/{quotation_id}/send` | `X-API-Key` | Email approved quote as source-thread reply with PDF |

For complete frontend API integration and the automatic inbox → calculate → send → customer reply lifecycle, see [Frontend API Integration](FRONTEND_API_INTEGRATION.md). The versioned calculation, review, approval, and PDF email flow is also described in [Freight quotation engine](FREIGHT_QUOTATION_ENGINE.md). The engine uses exact available master lane data and marks missing coverage; the compatibility quote endpoints below retain their original behavior.

### Upload an RFQ

Multipart form field `file` is required. Optional query parameter `source_type` defaults to `MANUAL_UPLOAD`.

```bash
curl -X POST 'http://localhost:8000/api/v1/rfq/upload' \
  -F 'file=@customer_request.eml'
```

Success returns an `RFQResponse` containing fields such as `id`, `customer_email`, `origin_city`, `destination_city`, `pickup_date`, `equipment_type`, `weight_lbs`, `missing_fields`, `evidence_map`, `draft_quote_amount`, and `quote_breakdown`.

### RFQ dashboard

The dashboard only counts records classified as RFQs. `period` can be `day`, `month`, or `year`; `date_from` and `date_to` are inclusive (`YYYY-MM-DD`). With no dates, it covers the last 30 calendar days. An optional `source_type` filters to `SHARED_INBOX`, `MANUAL_UPLOAD`, or `SIMULATOR`.

```bash
curl -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/v1/rfq/dashboard?period=day&date_from=2026-11-01&date_to=2026-11-21'
```

The response retains `total_rfqs`, `status_counts`, `quotes`, `time_series`, `top_lanes`, `commodities`, and `transport_types` for existing consumers. It adds `summary`, `quote_outcomes`, `profitable_lanes`, `equipment_demand`, `load_status_counts`, and `data_availability`. All aggregates use the selected inclusive date range and optional `source_type`. Time series includes zero-activity periods. Quote amounts are summed in USD only; quote counts use persisted `QUOTED` status, which is set only after successful SMTP delivery. `pending_quotes` includes `PENDING_REVIEW` and `APPROVED`.

Margin is customer price minus carrier cost; margin percent is this amount divided by carrier cost (the quote service's markup-on-cost basis). `quotes` totals include persisted USD draft/final amounts. Average response time uses source email `received_at` and RFQ `quote_sent_at`; historic sends without the newly persisted send timestamp are not assigned an inferred duration. Outcomes, extraction accuracy, and load tracking return unavailable values until their data domains exist. See [Dashboard data requirements](DASHBOARD_DATA_MODEL.md) for the fields and tables needed to activate them.

### List and filter RFQs

Query parameters:

- `status`: status such as `PENDING_REVIEW`, `APPROVED`, or `QUOTED`.
- `is_rfq`: `true` or `false`.
- `source_type`: `MANUAL_UPLOAD`, `SHARED_INBOX`, or `SIMULATOR`.
- `skip`: offset, default `0`.
- `limit`: 1–100, default `20`.

```bash
curl 'http://localhost:8000/api/v1/rfq?source_type=SHARED_INBOX&status=PENDING_REVIEW&skip=0&limit=20'
```

Response shape: `{ "total": 1, "items": [ /* RFQResponse */ ] }`.

### Review and approve a quote

`PUT /api/v1/rfq/{rfq_id}/quote` accepts any subset of these JSON fields:

`draft_quote_amount`, `quote_currency`, `status`, `broker_notes`, `customer_name`, `customer_email`, `customer_phone`, `customer_company`, `origin_city`, `origin_state`, `origin_zip`, `destination_city`, `destination_state`, `destination_zip`, `pickup_date`, `delivery_date`, `equipment_type`, `weight_lbs`, `commodity`.

```bash
curl -X PUT 'http://localhost:8000/api/v1/rfq/RFQ_ID/quote' \
  -H 'Content-Type: application/json' \
  -d '{"status":"APPROVED","draft_quote_amount":3384.26,"quote_currency":"USD"}'
```

Each inbound RFQ has its own `rfq_id`, source email, shipment details, quote, and status. When the same customer sends another RFQ, sync creates a new RFQ row; it does not overwrite the prior shipment. Find that customer's previous RFQs by sender email:

```bash
curl -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/v1/rfq/customer-history?email=buyer@example.com'
```

Use the returned `rfq_id` to inspect or update that specific RFQ. Its `source_email_id` refers to the saved incoming message and can be opened with `GET /api/emails/{source_email_id}`. For a repeat RFQ from the exact same sender email, missing customer name/company/phone fields are copied from that sender's most recent RFQ and marked in `evidence_map` as `prior_customer_rfq`. New information from the email takes precedence. Shipment fields are never copied. Updating customer contact or load fields with `PUT /api/v1/rfq/{rfq_id}/quote` changes only that RFQ snapshot; it does not rewrite older RFQs for the customer.

The normal statuses are `PENDING_REVIEW` (new RFQ), `APPROVED` (broker reviewed amount), `REJECTED`, and `QUOTED` (SMTP send succeeded). Set the approved amount and status using `PUT /api/v1/rfq/{rfq_id}/quote`. `QUOTED` is set by the send endpoint after SMTP succeeds; setting it manually is rejected.

The recommended order before sending a quote is:

1. `GET /api/v1/rfq/{rfq_id}/quote-preview` with `X-API-Key`; inspect `recipient`, `subject`, `message`, amount, and distance. It replies to the source email's Message-ID when available.
2. `PUT /api/v1/rfq/{rfq_id}/quote` and set `status` to `APPROVED`; optionally set the approved amount.
3. `POST /api/v1/rfq/{rfq_id}/send-quote` with `X-API-Key`.

Send body is empty. The endpoint uses the approved amount, replies to the original customer message when available, records the final amount and master-data quote breakdown, then sets status to `QUOTED`. Further send attempts are rejected. It requires working SMTP credentials in `.env`.

### Quote breakdown

The compatibility breakdown returns lane, road miles and source, distance/time, fuel, operating costs, equipment/accessorials, carrier cost, broker margin, price tiers, and line items. Road miles and transit time are requested from live OSRM using coordinates resolved from ZIP data or Nominatim; the saved `osrm_lane_routes.csv` distance is not used. The customer email contains the customer total and per-mile rate, not internal cost or margin details. If OSRM cannot return a route, the breakdown is unavailable instead of substituting stored or straight-line distance.

### Carrier matching

`GET /api/v1/rfq/{rfq_id}/matched-carriers?limit=10`; `limit` is 1–50.

## Mailbox and email APIs

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/api/email/connect` | `X-API-Key` | Authenticate and verify every configured IMAP folder |
| POST | `/api/email/sync` | `X-API-Key` | Persist messages from all `EMAIL_SYNC_FOLDERS` (Inbox and Spam/Junk) |
| GET | `/api/email/fetch/{uid}` | `X-API-Key` | Read one current-folder IMAP UID; does not persist or mark it read |
| GET | `/api/email/by-date?start=YYYY-MM-DD&end=YYYY-MM-DD` | `X-API-Key` | Read bounded messages in an inclusive date range; does not persist |
| GET | `/api/emails` | `X-API-Key` | Paginated stored email list; optional `q` search |
| GET | `/api/emails/search?q=...` | `X-API-Key` | Search stored subject, sender, or plain body |
| GET | `/api/emails/unread` | `X-API-Key` | List stored messages recorded unread |
| GET | `/api/emails/{email_id}` | `X-API-Key` | Stored message, attachments, and extracted fields |
| GET | `/api/emails/{email_id}/attachments` | `X-API-Key` | List attachment metadata |
| GET | `/api/attachments/{attachment_id}/download` | `X-API-Key` | Download stored attachment bytes |
| GET | `/api/extracted-data` | `X-API-Key` | Paginated structured rule-based data |
| POST | `/api/email/send` | `X-API-Key` | Send an independent email with optional HTML, CC, BCC, and attachments |

### Connect and synchronize

```bash
curl -X POST 'http://localhost:8000/api/email/connect' -H "X-API-Key: $API_KEY"
curl -X POST 'http://localhost:8000/api/email/sync?limit=100' -H "X-API-Key: $API_KEY"
```

`limit` is 1–500 per configured folder. Sync first inspects body and supported attachment text in memory. It saves the email, extracted fields, and allowed attachments only if the message is classified as a freight RFQ. Other messages are skipped and only the folder's last processed UID is retained so the same non-RFQ messages are not reprocessed. The response includes `processed_count`, `rfq_count`, `skipped_non_rfq_count`, and each folder's stored message/RFQ IDs. It fetches with `BODY.PEEK` and read-only folder selection, so it does not change server read/unread status. Successfully synced RFQs appear under `GET /api/v1/rfq?source_type=SHARED_INBOX`.

`GET /api/emails` accepts `skip` (default 0), `limit` (1–200, default 50), and optional `q`. `GET /api/emails/unread` accepts `skip` and `limit`. `/api/emails/search` requires `q` and accepts `skip` and `limit`.

`GET /api/email/by-date` requires `start` and `end` as `YYYY-MM-DD`; optional `limit` is 1–500 (default 100). `/api/email/fetch/{uid}` and date-range fetch are mailbox reads only; use sync to persist and extract.

### Send an independent email

```http
POST /api/email/send
X-API-Key: <API_SECRET_KEY>
Content-Type: application/json
```

JSON body:

```json
{
  "to": ["customer@example.com"],
  "subject": "Freight quote",
  "text": "Your quote is ...",
  "html": null,
  "cc": [],
  "bcc": [],
  "attachments": []
}
```

Each attachment has `filename`, `mime_type`, and `content_base64`. This endpoint sends immediately; use the RFQ preview/approval/send workflow for customer freight quotes.

## Integration examples

```bash
# Preview an RFQ reply
curl -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/v1/rfq/RFQ_ID/quote-preview'

# Send after the broker approves the displayed price
curl -X POST -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/v1/rfq/RFQ_ID/send-quote'

# Read the source email linked to an inbox RFQ
curl -H "X-API-Key: $API_KEY" \
  'http://localhost:8000/api/emails/EMAIL_ID'
```

## Common response codes

- `200`: successful read, preview, sync, or send.
- `201`: upload created an RFQ.
- `401`: missing/incorrect `X-API-Key` on protected API.
- `409`: quote is not approved or has already been sent.
- `422`: invalid request or quote cannot be calculated from missing route details.
- `502`: IMAP/SMTP connection or delivery failure.
