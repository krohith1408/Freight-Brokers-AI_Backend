# FreightIQ Frontend API Integration

This is the frontend integration reference for the current FastAPI backend. It covers RFQs, dashboard, inbox/email, attachments, carrier matching, and both quotation workflows. Swagger is available at `/docs`; the generated schema is `/openapi.json`.

## 1. Base URL, auth, and frontend architecture

Local base URL is `http://localhost:8000`. In production, use the backend's deployed HTTPS URL.

| API group | Authentication |
|---|---|
| `GET /health`, `GET /api/health` | none |
| RFQ upload/list/detail/edit/download/carrier matching | none in the current backend |
| RFQ dashboard, customer history, inbox sync, quote breakdown/preview/send | `X-API-Key` |
| All `/api/email/*`, `/api/emails/*`, `/api/attachments/*`, `/api/extracted-data` | `X-API-Key` |
| All `/api/quotations/*` | `X-API-Key` |

The key is the `API_SECRET_KEY` configured in the API server's `.env`. **Do not bundle this key into React/Vite/Next client code.** A browser-visible secret can be copied and used by anyone. Keep the key in a trusted backend/BFF and proxy protected API requests through it. If the frontend and API share an origin, use a server-side proxy route for protected calls.

JSON requests use `Content-Type: application/json`. File upload uses `multipart/form-data`; download endpoints return file bytes. Dates use ISO strings (`YYYY-MM-DD`); timestamps are ISO-8601. IDs are UUID strings.

Example server-side fetch helper:

```js
const API_BASE = process.env.FREIGHT_API_BASE_URL;
const API_KEY = process.env.FREIGHT_API_KEY; // server runtime only

export async function freightApi(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-API-Key", API_KEY);
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.blob();
  if (!response.ok) {
    const message = typeof body === "object" ? body.detail : response.statusText;
    throw Object.assign(new Error(message || "Freight API request failed"), {
      status: response.status,
      body,
    });
  }
  return body;
}
```

For unprotected endpoints, the same helper can omit the header. Avoid logging API keys, message bodies, or customer information in browser/server logs.

## 2. API inventory

| Method | Path | Auth | Frontend use |
|---|---|---|---|
| `GET` | `/health` | no | App/API health |
| `GET` | `/api/health` | no | Email service health |
| `POST` | `/api/v1/rfq/upload` | no | Upload `.eml`, `.msg`, `.pdf`, image, or `.txt`; extract RFQ |
| `POST` | `/api/v1/rfq/inbox/sync` | key | Compatibility inbox + Spam/Junk sync |
| `GET` | `/api/v1/rfq/customer-history` | key | RFQs for one sender/customer email |
| `GET` | `/api/v1/rfq/dashboard` | key | Dashboard metrics/charts |
| `GET` | `/api/v1/rfq` | no | RFQ table with filters/pagination |
| `GET` | `/api/v1/rfq/{rfq_id}` | no | RFQ detail and extraction evidence |
| `POST` | `/api/v1/rfq/{rfq_id}/extract-nlp` | key | Re-extract linked inbox email with local NLP; no external API key |
| `POST` | `/api/v1/rfq/{rfq_id}/extract-llm` | key | Re-extract linked inbox email with OpenAI and update RFQ fields |
| `PUT` | `/api/v1/rfq/{rfq_id}/quote` | no | Edit RFQ fields or legacy quote status/amount |
| `GET` | `/api/v1/rfq/{rfq_id}/download` | no | Download original manual upload |
| `GET` | `/api/v1/rfq/{rfq_id}/matched-carriers` | no | Carrier list for a lane/equipment |
| `GET` | `/api/v1/rfq/{rfq_id}/quote-breakdown` | key | Legacy internal quote breakdown |
| `GET` | `/api/v1/rfq/{rfq_id}/quote-preview` | key | Preview legacy customer email; sends nothing |
| `POST` | `/api/v1/rfq/{rfq_id}/send-quote` | key | Send legacy quote after approval |
| `POST` | `/api/quotations/calculate/{rfq_id}` | key | Calculate; Shared Inbox RFQs use automatic approval/send gates, manual uploads remain pending review |
| `GET` | `/api/quotations/rfq/{rfq_id}` | key | List automatic/manual calculation versions for an RFQ |
| `GET` | `/api/quotations/{quotation_id}` | key | Get versioned calculation |
| `GET` | `/api/quotations/{quotation_id}/breakdown` | key | Read its internal costs and warnings |
| `POST` | `/api/quotations/{quotation_id}/recalculate` | key | Create a linked new calculation version |
| `PATCH` | `/api/quotations/{quotation_id}/review` | key | Store broker price override/notes |
| `POST` | `/api/quotations/{quotation_id}/approve` | key | Approve the reviewed amount |
| `POST` | `/api/quotations/{quotation_id}/send` | key | Email approved quote + customer PDF |
| `POST` | `/api/email/connect` | key | Test configured IMAP account and folders |
| `POST` | `/api/email/sync` | key | Incrementally sync configured folders; stores RFQs and quote-thread replies |
| `GET` | `/api/email/fetch/{uid}` | key | Read an IMAP UID from the configured folder (not persisted) |
| `GET` | `/api/email/by-date` | key | Read mailbox messages in an inclusive date range (not persisted) |
| `GET` | `/api/emails` | key | Search/list stored emails with pagination |
| `GET` | `/api/emails/unread` | key | Stored unread emails |
| `GET` | `/api/emails/search` | key | Search stored email messages |
| `GET` | `/api/emails/{email_id}` | key | Read stored message and extracted fields |
| `GET` | `/api/emails/{email_id}/attachments` | key | List stored attachment metadata |
| `GET` | `/api/attachments/{attachment_id}/download` | key | Download stored attachment bytes |
| `GET` | `/api/extracted-data` | key | Page through stored rule-based extracted fields |
| `POST` | `/api/email/send` | key | Send an independent email (SMTP) |

### Common errors

JSON errors generally use `{"detail":"..."}`. Validation errors can use `{"detail":[...]}`.

| Status | Meaning |
|---|---|
| `400` | Unsupported upload extension or malformed request |
| `401` | Missing or invalid `X-API-Key` |
| `404` | RFQ, quotation, email, attachment, or mailbox UID not found |
| `409` | Invalid workflow transition, already-sent quote, simulator send blocked, or stale calculation |
| `413` | File/attachment exceeds the configured size limit |
| `422` | Invalid filters/body or required information missing for an operation |
| `502` | Mailbox or SMTP provider failed |
| `503` | Protected API is running without `API_SECRET_KEY` configured |

Frontend should show the API's `detail` and retain the user's current form values on `4xx` validation errors. For `502`, show a retry/support state and do not assume a successful email send.

## 3. RFQ ingestion and work queue

### Upload an RFQ document

`POST /api/v1/rfq/upload` accepts `multipart/form-data` with required field `file` and optional query parameter `source_type` (default `MANUAL_UPLOAD`). Allowed formats come from server settings; configured formats include EML, MSG, PDF, images, and TXT. It parses/classifies the input, saves an RFQ record, and returns `201` with an `RFQResponse`. A non-RFQ document can still be returned with `is_rfq: false`; the UI should inspect this flag.

```js
const form = new FormData();
form.append("file", fileInput.files[0]);
const created = await fetch(`${API_BASE}/api/v1/rfq/upload?source_type=MANUAL_UPLOAD`, {
  method: "POST",
  body: form, // don't manually set Content-Type; the browser adds the multipart boundary
}).then(async r => {
  const data = await r.json();
  if (!r.ok) throw new Error(data.detail || "Upload failed");
  return data;
});
```

The response contains `id`, `source_type`, `is_rfq`, `rfq_classification`, `confidence_score`, customer fields, origin/destination, dates, equipment, weight, commodity, `missing_fields`, `evidence_map`, raw extracted text, `draft_quote_amount`, and `quote_breakdown`. Preserve `id` as the `rfq_id` for subsequent calls. The raw text/evidence may contain customer data; only show them in authorized review screens.

### Sync configured inbox folders

`POST /api/email/sync?limit=100` (recommended) syncs configured `EMAIL_SYNC_FOLDERS`; `/api/v1/rfq/inbox/sync` is a compatibility alias. `limit` is 1–500 messages per folder. No request body. The service classifies mail before full extraction and persists only freight RFQs; other mail is skipped. Sync does not mark messages read on the provider.

Response shape:

```json
{
  "processed_count": 2,
  "rfq_count": 1,
  "skipped_non_rfq_count": 1,
  "folders": [
    {
      "folder": "INBOX",
      "processed_count": 2,
      "rfq_count": 1,
      "skipped_non_rfq_count": 1,
      "messages": [
        {"uid":"42","email_id":"email-uuid","rfq_id":"rfq-uuid","is_rfq":true}
      ],
      "last_uid":"43",
      "account_email":"inbox@example.com"
    }
  ]
}
```

Individual folder failures may appear as `{ "folder": "...", "error": "...", ... }` while other folders finish. Refresh the RFQ list after sync; use returned `rfq_id` values to open records.

`POST /api/email/connect` takes no body and returns `{ "provider", "account_email", "folders", "connected": true }` when IMAP login and each configured folder works.

The API process also starts a background sync loop when automatic sync is enabled and mailbox credentials are configured. It polls immediately at startup, then runs at the configured interval (10 seconds by default) over every `EMAIL_SYNC_FOLDERS` folder. It saves RFQ messages and their extracted fields/linked `rfq_records`, plus replies that match a sent quote thread and the customer's sender address. Local spaCy/rule-based NLP runs without an external API key. If `OPENAI_API_KEY` is configured, OpenAI structured output is used as an optional enhancement; if that call fails, the local NLP extractor is used. `RFQ_LLM_MODEL` selects the optional hosted model. Other non-RFQ messages are skipped. A React page does not need to call sync every 10 seconds. Refresh its RFQ queue/dashboard from the frontend as needed; repeated browser polling should not be used to trigger mailbox sync. To disable background polling set `EMAIL_AUTO_SYNC_ENABLED=False`; to change the interval set `EMAIL_SYNC_INTERVAL_SECONDS`.

For an already stored inbox RFQ, call `POST /api/v1/rfq/{rfq_id}/extract-nlp` with `X-API-Key` to re-run local NLP extraction without any external API key. The endpoint returns the updated RFQ detail. The optional `POST /api/v1/rfq/{rfq_id}/extract-llm` route requires `OPENAI_API_KEY`.

### RFQ table, filters, detail

`GET /api/v1/rfq` query parameters:

| Query | Type | Default / allowed |
|---|---|---|
| `status` | string | Optional, e.g. `PENDING_REVIEW`, `APPROVED`, `REJECTED`, `QUOTED` |
| `is_rfq` | boolean | Optional |
| `source_type` | string | Optional: `MANUAL_UPLOAD`, `SHARED_INBOX`, `SIMULATOR` |
| `customer_response_status` | string | Optional: `NOT_SENT`, `AWAITING_REPLY`, `REPLY_RECEIVED`, `ACCEPTED`, `DECLINED` |
| `skip` | integer | `0` or greater |
| `limit` | integer | `20`, range 1–100 |

Response: `{ "total": 12, "items": [RFQResponse, ...] }`. Sort is newest-created first. For frontend pagination, increment `skip` by `limit`; `total` is the filtered count.

`GET /api/v1/rfq/{rfq_id}` returns one `RFQResponse` or `404`. The response includes the original `document` metadata, `source_email_id`, extraction evidence, and quote data. `GET /api/v1/rfq/{rfq_id}/download` returns original uploaded file bytes (404 if the file/document is missing). Use `response.blob()` to download it.

### `RFQResponse` fields

Important fields available to the UI:

```text
id, document_id, source_email_id, source_type, is_rfq, rfq_classification,
confidence_score, customer_name, customer_email, customer_phone, customer_company,
from_address, origin_city, origin_state, origin_zip, origin_raw,
to_address, destination_city, destination_state, destination_zip, destination_raw,
pickup_date, pickup_time_window, delivery_date, delivery_time_window,
equipment_type, item_transport, commodity, weight_lbs, pallet_count, dimensions,
special_requirements, missing_fields, evidence_map, raw_text, status,
draft_quote_amount, quote_breakdown, quote_currency, broker_notes,
created_at, updated_at, document
```

`missing_fields` drives the extraction review UI. `evidence_map` maps a field name to `{ value, evidence_snippet, source_location, confidence }` (individual values can be null). `customer_response_status`, `customer_reply_email_id`, and `customer_replied_at` describe the post-quote customer reply. Do not fill missing values with assumptions; let an operator correct and save them.

### Update extracted values or legacy quote state

`PUT /api/v1/rfq/{rfq_id}/quote` accepts a JSON object with any subset of:

```json
{
  "draft_quote_amount": 3384.26,
  "quote_currency": "USD",
  "status": "PENDING_REVIEW",
  "broker_notes": "Need customer confirmation on pickup window",
  "customer_name": "Avery Buyer",
  "customer_email": "buyer@example.com",
  "customer_phone": "+1-555-0100",
  "customer_company": "Example Co",
  "origin_city": "Los Angeles",
  "origin_state": "CA",
  "origin_zip": "90001",
  "destination_city": "Dallas",
  "destination_state": "TX",
  "destination_zip": "75201",
  "pickup_date": "2026-12-01",
  "delivery_date": "2026-12-03",
  "equipment_type": "Dry Van",
  "weight_lbs": 35000,
  "commodity": "General freight"
}
```

The response is the updated `RFQResponse`. `status` can be `PENDING_REVIEW`, `APPROVED`, or `REJECTED`; manually setting `QUOTED` returns `409`. A sent RFQ's data cannot be edited (broker notes may be updated); create a new RFQ for a revised customer load. This is the legacy RFQ quote workflow. For version history and PDF quoting, use `/api/quotations/*` below.

### Customer history

`GET /api/v1/rfq/customer-history?email=buyer%40example.com&limit=50` requires the API key. `email` is required; `limit` is 1–200 (default 50). It returns separate RFQs, newest first, without merging loads:

```json
{
  "customer_email":"buyer@example.com",
  "rfq_count":1,
  "returned_count":1,
  "items":[{
    "rfq_id":"rfq-uuid",
    "source_email_id":"email-uuid",
    "customer_name":"Avery Buyer",
    "customer_company":"Example Co",
    "status":"QUOTED",
    "created_at":"2026-11-21T10:00:00",
    "lane":{"origin_city":"Los Angeles","origin_state":"CA","destination_city":"Dallas","destination_state":"TX"},
    "pickup_date":"2026-12-01",
    "delivery_date":"2026-12-03",
    "commodity":"General freight",
    "equipment_type":"Dry Van",
    "quote_amount":3384.26,
    "quote_currency":"USD"
  }]
}
```

## 4. Dashboard API

`GET /api/v1/rfq/dashboard` requires `X-API-Key`.

| Query | Type | Values |
|---|---|---|
| `period` | string | `day`, `month`, or `year` (default `day`) |
| `date_from` | date | Optional `YYYY-MM-DD` inclusive |
| `date_to` | date | Optional `YYYY-MM-DD` inclusive; must be >= `date_from` |
| `source_type` | string | Optional `SHARED_INBOX`, `MANUAL_UPLOAD`, or `SIMULATOR` |

If dates are omitted, the service uses the last 30 calendar days ending today. `time_series` includes empty buckets. `summary` and `data_availability` may contain `null`/`false` where the database does not have outcomes, extraction correction, or load tracking data; the UI should render unavailable instead of zero. Exact dashboard values and definitions are in [Dashboard data model](DASHBOARD_DATA_MODEL.md).

Response contract (all fields below are present). `customer_response_counts` is separate from the RFQ workflow status counts:

```json
{
  "filters":{"period":"day","date_from":"2026-11-01","date_to":"2026-11-21","source_type":null},
  "summary":{
    "total_rfqs":0,"quotes_sent":0,"win_rate_percent":null,
    "average_margin_amount":null,"average_margin_percent":null,
    "pending_quotes":0,"ai_accuracy_percent":null,
    "average_response_time_minutes":null,"active_loads":null
  },
  "status_counts":{"PENDING_REVIEW":0,"APPROVED":0,"REJECTED":0,"QUOTED":0},
  "quotes":{"priced_count":0,"quote_amount_total":0.0,"quote_amount_average":null,"currency":"USD"},
  "time_series":[{"period":"2026-11-21","total":0,"statuses":{},"quote_amount_total":0.0,"rfqs_received":0,"quotes_sent":0,"average_response_time_minutes":null,"ai_accuracy_percent":null}],
  "quote_outcomes":[],
  "profitable_lanes":[],
  "equipment_demand":[],
  "load_status_counts":{},
  "data_availability":{"margin":false,"outcomes":false,"ai_accuracy":false,"response_time":false,"loads":false},
  "customer_response_counts":{"NOT_SENT":0,"AWAITING_REPLY":0,"REPLY_RECEIVED":0,"ACCEPTED":0,"DECLINED":0},
  "total_rfqs":0,
  "top_lanes":[],
  "commodities":[],
  "transport_types":[]
}
```

`total_rfqs` and `status_counts` count records classified as RFQs. `quotes_sent` counts `QUOTED`. `pending_quotes` counts `PENDING_REVIEW` plus `APPROVED`. Margins use persisted customer price minus carrier cost for sent USD quotes. Outcomes, AI accuracy, and load tracking are unavailable until those domain records are persisted. Do not turn unavailable `null` values into zero in charts.

## 5. Inbox and stored email APIs

All endpoints in this section require `X-API-Key`. Stored email APIs return full message content, so only show them in authorized mailbox screens.

### Mailbox reads

| Endpoint | Parameters | Result |
|---|---|---|
| `GET /api/email/fetch/{uid}` | `uid` integer in configured `EMAIL_FOLDER` | Parsed message and attachment metadata; not saved |
| `GET /api/email/by-date?start=YYYY-MM-DD&end=YYYY-MM-DD&limit=100` | Required inclusive dates; limit 1–500 (default 100) | `{ "messages": [...] }`, not saved |

These endpoints use `BODY.PEEK` and read-only folders. Use sync to store/extract data. `end` earlier than `start` returns `422`.

### Stored email listing/search

| Endpoint | Query | Response |
|---|---|---|
| `GET /api/emails` | `skip` >=0 default 0; `limit` 1–200 default 50; optional `q` | `{ "total": n, "items": [EmailView] }` |
| `GET /api/emails/unread` | `skip`, `limit` | Same pagination, where stored `is_read` is false |
| `GET /api/emails/search?q=...` | Required non-empty `q`; `skip`, `limit` | Same pagination; searches subject, sender, plain body |
| `GET /api/emails/{email_id}` | UUID | One `EmailView` or 404 |
| `GET /api/emails/{email_id}/attachments` | UUID | Array of attachment metadata |
| `GET /api/attachments/{attachment_id}/download` | Attachment UUID | File response bytes or 404 |
| `GET /api/extracted-data?skip=0&limit=50` | `skip` >=0; `limit` 1–200 | Array of `{email_id, extracted_fields, status}` |

Email view shape:

```json
{
  "id":"email-uuid","account_email":"inbox@example.com","uid":"42",
  "message_id":"<message@example.com>","sender_name":"Avery Buyer",
  "sender_email":"buyer@example.com","recipient_email":["inbox@example.com"],
  "cc":[],"bcc":[],"subject":"Freight quote request",
  "body_text":"Please quote this shipment...","body_html":null,
  "received_at":"2026-11-21T08:00:00Z","sent_at":null,
  "folder":"INBOX","is_read":false,"attachment_count":1,
  "attachments":[{"id":"attachment-uuid","filename":"load.pdf","mime_type":"application/pdf","file_size":12345}],
  "extracted_fields":{"origin":"Los Angeles, CA"}
}
```

Attachment-list items are `{ "id", "filename", "mime_type", "file_size" }`. For a browser download, fetch the attachment endpoint as a `Blob`, create an object URL, and click a temporary download link. Do not use `response.json()` for a file response.

## 6. Carrier matching

`GET /api/v1/rfq/{rfq_id}/matched-carriers?limit=10` is unprotected in the current backend. `limit` is 1–50. Response:

```json
{
  "rfq_id":"rfq-uuid","lane":"Los Angeles, CA -> Dallas, TX",
  "origin_state":"CA","destination_state":"TX","equipment_type":"Dry Van",
  "matched_carriers_count":1,
  "carriers":[{"dot_number":"123456","legal_name":"Example Carrier","state":"CA","equipment_types":["Dry Van"]}]
}
```

Carrier field values depend on the configured carrier dataset. If the carrier database is unavailable, the current endpoint returns an empty `carriers` array and `matched_carriers_count: 0`.

## 7. Quotation integrations

### Recommended versioned quote workflow

Use the new quotation engine for calculation snapshots, review/audit history, and customer PDF delivery:

1. Calculate: `POST /api/quotations/calculate/{rfq_id}`.
2. Review the result and warnings: `GET /api/quotations/{quotation_id}` or `/breakdown`.
3. Save corrections/price: `PATCH /api/quotations/{quotation_id}/review` with e.g. `{"quote_amount":3384.26,"broker_notes":"Reviewed"}`.
4. Approve: `POST /api/quotations/{quotation_id}/approve`.
5. After explicit operator confirmation, send: `POST /api/quotations/{quotation_id}/send`.
6. If RFQ/pricing inputs change, call `POST /api/quotations/{quotation_id}/recalculate`; follow workflow on the new returned `id`.

All seven endpoints require `X-API-Key`. `/send` sends real external email using SMTP and attaches a PDF. It uses the RFQ customer's stored email and replies to source `Message-ID`. Do not trigger it automatically when the UI page loads. Simulator RFQs are blocked from sending. Internal carrier cost and margin are for broker UI only; customer PDF/email exclude them.

Full response fields, examples, data coverage and errors are in [Freight quotation API integration](FREIGHT_QUOTATION_ENGINE.md).

### Automatic inbox quote pipeline

The background worker starts the quote pipeline after syncing a new email RFQ; the frontend does not call calculate/send to trigger it. By default it polls immediately at startup and every 10 seconds.

- A quote-ready RFQ requires a valid customer email and phone, origin and destination (city/state is sufficient; ZIP/postal codes are optional), pickup date, commodity/item, supported equipment, positive weight, and a calculated total. The engine uses exact lane costs when available; otherwise it can estimate distance and costs from master ZIP coordinates, master lane cost-per-mile benchmarks, and master diesel data. Estimate-based quotes are labeled in the customer email/PDF. Every quote stays pending for broker approval before it can be sent.
- `POST /api/quotations/calculate/{rfq_id}` on a Shared Inbox RFQ also resumes this automatic workflow when needed; it returns the saved calculation and does not send duplicates. A manual-upload RFQ remains in review.
- Spam/Junk/Trash-folder RFQs are always held for broker review.
- Missing customer email/phone, origin/destination, pickup date, commodity/item, supported equipment, positive weight, or an unresolved location keeps the RFQ `PENDING_REVIEW`. Exact lane cost is not required when a master-data benchmark estimate can be calculated. Special requirements receive labeled estimates when no exact accessorial price exists. ZIP/postal codes are not required when city and state are present. The calculation's `result.automatic_workflow.mandatory_missing_fields` tells the UI what needs review.
- Individual operating costs, carrier total, broker markup and profit are returned to the authorized internal UI. The customer email/PDF contains shipment details and the approved total only.
- Successful SMTP delivery sets RFQ workflow `status: "QUOTED"` and `customer_response_status: "AWAITING_REPLY"`.
- On later polls, replies are matched by message-thread headers and the exact customer sender address. The service stores the reply and sets `customer_response_status` to `ACCEPTED`, `DECLINED`, or `REPLY_RECEIVED`. Ambiguous language goes to broker review; it is not automatically booked.
- If SMTP fails, the calculation remains `APPROVED`, `delivery_error` is populated, and the RFQ is not falsely marked sent. The broker can review/retry through the send API.

Use `GET /api/quotations/rfq/{rfq_id}` to display saved automatic/manual calculations without creating another one:

```json
{
  "rfq_id":"rfq-uuid",
  "total":1,
  "items":[{
    "id":"quotation-uuid",
    "rfq_id":"rfq-uuid",
    "status":"SENT",
    "automatic_send":true,
    "recommended_amount":"3384.26",
    "approved_amount":"3384.26",
    "carrier_cost_amount":"3021.66",
    "delivery_error":null,
    "result":{
      "cost_breakdown":{
        "fuel_cost":856.98,
        "driver_cost":1226.65,
        "maintenance_cost":null,
        "other_operating_costs":938.03,
        "toll_cost":0.0,
        "equipment_cost":0.0,
        "accessorial_charges":0.0,
        "carrier_cost_total":3021.66
      },
      "pricing":{"markup_percent":12.0,"profit_amount":362.60,"recommended_quote":3384.26,"quote_amount":3384.26},
      "data_quality":{"missing_inputs":[],"warnings":[]},
      "automatic_workflow":{"eligible_for_auto_send":true,"mandatory_missing_fields":[],"customer_response_status":"AWAITING_REPLY"}
    }
  }]
}
```

The real `result` also contains route, shipment, line-item, source, and warning details. `null` means the source data does not contain a separately calculated component; the UI should display it as unavailable rather than `$0`.

### Compatibility quote endpoints

The original `/api/v1/rfq/{rfq_id}/quote-preview`, `/quote-breakdown`, and `/send-quote` routes remain available. Preview returns `{rfq_id, status, pricing_source, recipient, subject, message, quote_amount, distance_miles, distance_source}` and sends nothing. Breakdown is internal-only cost information. To send through this legacy workflow, update the RFQ to `APPROVED`, then call `POST /api/v1/rfq/{rfq_id}/send-quote`; it replies to the source email and marks the RFQ `QUOTED`. Simulator and repeat-send attempts are rejected. Prefer the versioned `/api/quotations/*` flow for new frontend work.

## 8. Email sending

### Customer quote email

Use the quotation `/send` endpoint after review and approval. That endpoint controls reply threading, approved amount persistence, PDF generation, and status. Do not compose a second customer quote in the browser.

### Generic `POST /api/email/send`

Protected. Sends immediately via SMTP; it is for general messages, not the RFQ approval workflow. After SMTP accepts the message, the API saves its headers, recipients, text/HTML body, sent time, and attachment count in the local `emails` table with `folder: "Sent"`. The send response includes the saved message as `email`; the frontend can append that object to its message list or reload `GET /api/emails` (which includes sent messages).

```json
{
  "to":["customer@example.com"],
  "subject":"Freight update",
  "text":"Your shipment status is...",
  "html":null,
  "cc":[],
  "bcc":[],
  "attachments":[{
    "filename":"document.pdf",
    "mime_type":"application/pdf",
    "content_base64":"JVBERi0x..."
  }]
}
```

`to` must contain one or more valid email strings. `cc`, `bcc`, and `attachments` default to empty arrays. `subject` maximum length is 998 characters. Attachment bytes must be base64; malformed base64 returns `422`, oversized attachments return `413`. Success response includes `{ "sent": true, "recipient_count": n, "message_id": "...", "email": { ... } }`. The `email` object uses the same fields returned by `GET /api/emails`, including its database `id`, `sent_at`, and `folder: "Sent"`. SMTP errors return `502`.

## 9. Dashboard, RFQ, and quote frontend call sequences

### Load dashboard and RFQ queue

```js
const [dashboard, queue] = await Promise.all([
  freightApi(`/api/v1/rfq/dashboard?period=day&date_from=2026-11-01&date_to=2026-11-21&source_type=SHARED_INBOX`),
  freightApi(`/api/v1/rfq?source_type=SHARED_INBOX&status=PENDING_REVIEW&skip=0&limit=20`),
]);
```

When a user changes a filter, request the dashboard again with the selected range. Check `data_availability` before rendering metric cards; preserve `null` as unavailable. For queue paging, increase `skip`. To show the extraction review pane, fetch `/api/v1/rfq/{rfq_id}` and render `missing_fields` and `evidence_map` alongside editable values.

### Open an inbox RFQ and prior customer history

Use RFQ `source_email_id` to retrieve the stored email with `/api/emails/{email_id}`. To show other loads for this customer, call `/api/v1/rfq/customer-history?email={encoded_email}`. Do not merge prior shipment fields into the current RFQ; each request is a separate load/quote record.

### Quote review and send

Keep `rfq_id` and current `quotation_id` in frontend state. Calculate on user action, inspect `result.status`, `result.data_quality.missing_inputs`, and `warnings`, allow correction/price override, then approve. Render a final confirmation screen with recipient and approved amount before the user triggers `/send`. After send, use returned `status: "SENT"` and `sent_at` as the persisted status; refresh the RFQ list/dashboard.

## 10. Health and deployment prerequisites

- `GET /health` returns `{status, service, version}`.
- `GET /api/health` returns `{status:"healthy", service:"email-extractor"}`.
- Protected APIs require a non-empty server `API_SECRET_KEY`.
- Inbox actions require valid IMAP settings, provider folders, and configured app-password/OAuth access.
- Automatic inbox polling uses `EMAIL_AUTO_SYNC_ENABLED=True` and `EMAIL_SYNC_INTERVAL_SECONDS=10` by default. It runs inside each API worker; run one Uvicorn worker when this in-process poller is enabled.
- New quotes remain pending for broker review. A broker must approve the quote and use the explicit send endpoint; `AUTO_SEND_COMPLETE_RFQ_QUOTES` does not bypass approval.
- Email send requires SMTP configuration and valid provider authentication.
- Versioned quote history and customer reply tracking use Alembic revision `20261121_05`. Apply pending migrations to the configured local PostgreSQL database using `python3 -m alembic upgrade head`.
- Start the API with `uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload` for local development.

Some RFQ list/detail/edit and carrier endpoints are currently unprotected in the backend. Put them behind an authenticated application gateway before exposing the service to an untrusted network; the frontend should still use an authenticated server-side integration layer.
