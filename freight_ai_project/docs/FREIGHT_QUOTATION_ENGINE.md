# Freight Quotation API Integration Guide

This document describes the FreightIQ freight quotation engine and its REST API for a backend, frontend, or external integration.

## 1. Service information

| Setting | Value |
|---|---|
| Local base URL | `http://localhost:8000` |
| API prefix | `/api/quotations` |
| Content type for JSON requests | `application/json` |
| Authentication | `X-API-Key` header on every quotation endpoint |
| API key source | `API_SECRET_KEY` in the service `.env` |
| Interactive API reference | `GET /docs` |
| OpenAPI schema | `GET /openapi.json` |

Never send the API key from a browser application. A frontend should call its own backend, which adds the secret header when calling FreightIQ.

```bash
export API_BASE_URL='http://localhost:8000'
export API_KEY='the-value-configured-as-API_SECRET_KEY'
export RFQ_ID='the-rfq-record-id'
```

Every request below uses this header:

```http
X-API-Key: <API_SECRET_KEY>
```

## 2. Integration flow

```text
Shared Inbox RFQ
  -> background sync extracts and calculates
  -> if complete and eligible: auto-approve and reply by email with PDF
  -> otherwise: show blockers for broker review

Manual upload / broker-reviewed RFQ
  -> calculate and persist snapshot
  -> read breakdown and warnings
  -> broker review (optional amount override / notes)
  -> approve
  -> send customer email reply + PDF
```

For RFQs received by the configured mailbox, the background sync worker creates the calculation automatically. `POST /api/quotations/calculate/{rfq_id}` also resumes the automatic workflow for an inbox RFQ when needed, while manual uploads remain pending review. `GET /api/quotations/rfq/{rfq_id}` lists calculation versions for the frontend. Complete Inbox RFQs may be auto-approved and sent; incomplete or Spam/Junk RFQs remain for broker review. See [Frontend API Integration](FRONTEND_API_INTEGRATION.md) for the full automatic lifecycle and response statuses.

An `rfq_id` is the ID of an existing RFQ record, usually obtained from `GET /api/v1/rfq` or the email synchronization result. For a Shared Inbox RFQ, the background sync calculates it and automatically sends when all data, pricing, mailbox-folder, and configuration checks pass. `POST /api/quotations/calculate/{rfq_id}` resumes that automatic workflow for an eligible Shared Inbox RFQ; it can send email. Manual-upload RFQs remain in broker review, where the explicit `/send` endpoint is used after approval.

### Endpoint summary

| Method | Path | Request body | Success |
|---|---|---|---|
| `POST` | `/api/quotations/calculate/{rfq_id}` | none | `201` calculation snapshot |
| `GET` | `/api/quotations/{quotation_id}` | none | `200` calculation snapshot |
| `GET` | `/api/quotations/{quotation_id}/breakdown` | none | `200` pricing / route / quality details |
| `POST` | `/api/quotations/{quotation_id}/recalculate` | none | `201` new linked snapshot |
| `PATCH` | `/api/quotations/{quotation_id}/review` | JSON, optional fields | `200` reviewed snapshot |
| `POST` | `/api/quotations/{quotation_id}/approve` | none | `200` approved snapshot |
| `POST` | `/api/quotations/{quotation_id}/send` | none | `200` sent snapshot |

Every `{quotation_id}` is the `id` returned by calculate/recalculate. IDs are UUID strings. These routes require `X-API-Key`.

## 3. Calculate a quote

### `POST /api/quotations/calculate/{rfq_id}`

Creates or returns a versioned database snapshot from the persisted RFQ. It does not change the RFQ's extracted shipment fields. For Shared Inbox RFQs it runs the automatic approval and delivery gates, and may email the customer when those gates pass. For manual uploads it only calculates and persists the snapshot. It returns `404` if the ID is missing or is not classified as an RFQ.

```bash
curl --fail-with-body -X POST \
  -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/calculate/$RFQ_ID"
```

### Calculation response

The response is `QuotationCalculationResponse`. The example below omits RFQ snapshot fields whose value is `null` and abbreviates some warning/assumption arrays for readability; the response includes them:

```json
{
  "id": "quotation-uuid",
  "rfq_id": "rfq-uuid",
  "parent_calculation_id": null,
  "calculation_version": "1.0.0",
  "status": "PENDING_REVIEW",
  "input_snapshot": {
    "customer_name": "Avery Buyer",
    "customer_email": "buyer@example.com",
    "origin_city": "Los Angeles",
    "origin_state": "CA",
    "origin_zip": "90001",
    "destination_city": "Dallas",
    "destination_state": "TX",
    "destination_zip": "75201",
    "equipment_type": "Dry Van",
    "weight_lbs": 35000,
    "special_requirements": []
  },
  "result": {
    "rfq_id": "rfq-uuid",
    "status": "CALCULATED_WITH_WARNINGS",
    "customer": {
      "name": "Avery Buyer",
      "email": "buyer@example.com",
      "company": null,
      "phone": null
    },
    "shipment": {
      "origin": "Los Angeles, CA, 90001",
      "destination": "Dallas, TX, 75201",
      "pickup_date": "2026-12-01",
      "delivery_date": "2026-12-03",
      "weight_lbs": 35000,
      "equipment_type": "Dry Van",
      "normalized_equipment": "DRY_VAN",
      "commodity": "General freight",
      "transport_mode": "ROAD"
    },
    "route": {
      "road_distance_miles": 1443.12,
      "estimated_driving_hours": 24.91,
      "route_status": "CALCULATED",
      "route_provider": "OSRM_ROUTED",
      "route_geometry": null,
      "route_segments": null,
      "truck_restrictions_checked": false,
      "source": "OSRM / OpenStreetMap / DOT Highway Circuity",
      "terrain": {
        "elevation_gain_ft": 2669.8,
        "terrain_adjustment": null,
        "classification": "Mountainous (Rockies / Continental Divide)",
        "status": "SUMMARY_ONLY",
        "source": "master_data/master_freight_costs.csv"
      }
    },
    "cost_breakdown": {
      "fuel_cost": 856.98,
      "driver_cost": 1226.65,
      "maintenance_cost": null,
      "other_operating_costs": 938.03,
      "toll_cost": 0.0,
      "terrain_adjustment": null,
      "equipment_cost": 0.0,
      "accessorial_charges": 0.0,
      "operational_overhead": null,
      "carrier_cost_total": 3021.66
    },
    "line_items": [
      {"name":"Fuel","amount":856.98,"currency":"USD","source":"master lane fuel calculation"},
      {"name":"Driver","amount":1226.65,"currency":"USD","source":"master lane driver cost"},
      {"name":"Other operating costs","amount":938.03,"currency":"USD","source":"combined master lane operating cost"},
      {"name":"Tolls","amount":0.0,"currency":"USD","source":"master lane value; toll provider not verified"},
      {"name":"Equipment","amount":0.0,"currency":"USD","source":"application_settings"}
    ],
    "total_operating_cost": 3021.66,
    "pricing": {
      "pricing_method": "MARKUP_ON_OPERATING_COST",
      "markup_percent": 12.0,
      "profit_amount": 362.6,
      "recommended_quote": 3384.26,
      "quote_amount": 3384.26,
      "rate_per_mile": 2.35,
      "currency": "USD",
      "manual_override": false,
      "minimum_quote_applied": false
    },
    "data_quality": {
      "locations_resolved": true,
      "coordinates_available": true,
      "route_verified": true,
      "truck_restrictions_checked": false,
      "fuel_price_verified": true,
      "fuel_price_source": "EIA",
      "fuel_price_effective_date": "2026-11-19",
      "toll_data_verified": false,
      "terrain_data_available": true,
      "vehicle_capacity_verified": false,
      "missing_inputs": [],
      "warnings": ["Truck-specific restrictions are not checked by the available route data."]
    },
    "transport_mode_comparison": [],
    "calculation_metadata": {
      "calculation_version": "1.0.0",
      "data_sources": ["OSRM / OpenStreetMap live road route", "master_data/master_freight_costs.csv"],
      "assumptions": ["Lane margin is markup on carrier operating cost."]
    }
  },
  "recommended_amount": "3384.26",
  "approved_amount": null,
  "carrier_cost_amount": "3021.66",
  "currency": "USD",
  "broker_notes": null,
  "calculated_at": "2026-11-21T14:36:06.841964Z",
  "approved_at": null,
  "sent_at": null,
  "created_at": "2026-11-21T14:36:06.841964Z",
  "updated_at": "2026-11-21T14:36:06.841964Z"
}
```

This is an example for the sample Los Angeles (`90001`) to Dallas (`75201`) master lane. IDs, timestamps, shipment fields, line items, and data warnings vary by record and dataset. JSON numeric amounts in `result` are rounded to cents; persisted amount columns are decimal/numeric values and may serialize as strings.

### Calculation statuses

`result.status` is the engine's data/calculation quality:

- `CALCULATED_WITH_WARNINGS`: a lane price was calculated, but the result has known coverage warnings. Broker review is still required.
- `INCOMPLETE`: required lane/price/equipment inputs or an accessorial price are missing. A broker may enter a manual price in review.

The top-level `status` is the persisted workflow status (`PENDING_REVIEW`, `APPROVED`, or `SENT`; a replaced pending snapshot becomes `SUPERSEDED`). Do not treat `CALCULATED_WITH_WARNINGS` as the workflow status.

## 4. Read quote and cost details

### `GET /api/quotations/{quotation_id}`

Returns the same full snapshot contract as calculate, including the immutable calculation result and current workflow fields.

```bash
curl --fail-with-body -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID"
```

### `GET /api/quotations/{quotation_id}/breakdown`

Returns a compact response for quote review. This is internal pricing information; do not display carrier cost or margin in the customer-facing UI or email.

```json
{
  "quotation_id": "quotation-uuid",
  "rfq_id": "rfq-uuid",
  "status": "PENDING_REVIEW",
  "calculation_status": "CALCULATED_WITH_WARNINGS",
  "route": {},
  "cost_breakdown": {},
  "line_items": [],
  "pricing": {},
  "data_quality": {},
  "calculation_metadata": {}
}
```

```bash
curl --fail-with-body -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID/breakdown"
```

## 5. Review the quote

### `PATCH /api/quotations/{quotation_id}/review`

Accepts either or both of these optional fields:

| Field | Type | Rules |
|---|---|---|
| `quote_amount` | decimal number | Must be greater than zero; saved to cents. This is a broker override of the suggested amount. |
| `broker_notes` | string or `null` | Saved with the calculation for the review record. |

Example request:

```json
{
  "quote_amount": 3384.26,
  "broker_notes": "Reviewed lane, equipment, and pickup date."
}
```

If the price is incomplete, enter the broker-approved amount here before approving. An empty object `{}` is accepted to record a review action without changing the amount or notes. Only `PENDING_REVIEW` calculations can be edited.

```bash
curl --fail-with-body -X PATCH \
  -H "X-API-Key: $API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"quote_amount":3384.26,"broker_notes":"Reviewed shipment and lane."}' \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID/review"
```

The response is the full updated `QuotationCalculationResponse`. A manual quote is indicated by `result.pricing.manual_override: true` when it differs from the engine's recommendation or when no recommendation exists.

## 6. Approve

### `POST /api/quotations/{quotation_id}/approve`

No request body. Approval chooses `result.pricing.quote_amount`, falling back to `result.pricing.recommended_quote`. It persists the approved amount, sets the calculation to `APPROVED`, and updates the linked RFQ status and draft quote fields. It does not send email.

```bash
curl --fail-with-body -X POST \
  -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID/approve"
```

If both available prices are absent, the API returns `422`; review the RFQ, set a manual `quote_amount`, then retry approval.

## 7. Send the approved quote to the customer

### `POST /api/quotations/{quotation_id}/send`

No request body. This endpoint:

- Requires an `APPROVED` calculation with an approved amount.
- Uses the customer email saved on the linked RFQ; callers cannot override the recipient in this request.
- Replies to the linked source email's Message-ID when present and prefixes the source subject with `Re:`.
- Attaches `freight-quotation-{quotation_id}.pdf`.
- Includes the approved customer total and shipment details in the customer content; excludes carrier cost and profit/margin.
- On successful SMTP delivery, marks the calculation `SENT` and RFQ `QUOTED`, storing quote/send facts.
- Blocks simulator RFQs and blocks sending an older approved calculation if a newer calculation exists.

SMTP must be configured in `.env` before calling this API. Do not call it in an integration test against live SMTP; mock the sender or use a controlled test mailbox.

```bash
curl --fail-with-body -X POST \
  -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID/send"
```

The success response is the full quotation object with `status: "SENT"` and a non-null `sent_at`. A second send attempt returns `409` because the calculation is no longer approved/pending for send.

## 8. Recalculate after a change

### `POST /api/quotations/{quotation_id}/recalculate`

No request body. Re-runs the engine against the current linked RFQ row and creates a new calculation with `parent_calculation_id` set to the prior calculation. The old calculation remains in history; if it was pending review, it becomes `SUPERSEDED`. A new calculation needs a fresh review and approval. If data has changed on the RFQ, update the RFQ first using the RFQ API, then recalculate.

```bash
curl --fail-with-body -X POST \
  -H "X-API-Key: $API_KEY" \
  "$API_BASE_URL/api/quotations/$QUOTATION_ID/recalculate"
```

Success is `201` with a new full `QuotationCalculationResponse`; use its new `id` for subsequent review, approval, or send calls.

## 9. Error responses

Errors use FastAPI's JSON shape:

```json
{"detail":"Description of the error"}
```

| HTTP status | Typical reason | Integration handling |
|---|---|---|
| `401` | Missing or invalid `X-API-Key` | Check that the service secret matches `API_SECRET_KEY`. |
| `503` | The service has no `API_SECRET_KEY` configured | Configure the key in `.env` and restart the service. |
| `404` | RFQ or quotation ID not found | Refresh the RFQ/calculation list and check the ID. |
| `409` | Wrong workflow state, simulator email blocked, or an older calculation is stale | Fetch the current calculation and follow review/approve for the newest version. |
| `422` | Invalid request fields, no quote price to approve, or invalid customer recipient | Correct the request or RFQ, then recalculate/review. |
| `502` | SMTP send failed | Check SMTP configuration/provider response; verify delivery before retrying. |

FastAPI can return a structured validation response for invalid JSON fields, for example a non-positive `quote_amount`:

```json
{
  "detail": [
    {"type":"greater_than","loc":["body","quote_amount"],"msg":"Input should be greater than 0","input":0}
  ]
}
```

## 10. Workflow and persistence states

| Status | Meaning |
|---|---|
| `PENDING_REVIEW` | Calculation saved and waiting for broker review. |
| `APPROVED` | Broker approved the final customer amount; email has not yet been sent. |
| `SENT` | SMTP send succeeded and the linked RFQ is marked `QUOTED`. |
| `SUPERSEDED` | A pending calculation was replaced by a later calculation. |

The engine also writes audit events (`CALCULATED`, `REVIEWED`, `APPROVED`, `SENT`, `SUPERSEDED`, and recalculation history) to `quotation_audit_logs`. Each new calculation persists the source RFQ field snapshot and calculation result in `quotation_calculations`.

## 11. Pricing and data coverage

The engine is in `app/services/freight_engine/`. It resolves coordinates from ZIP data or Nominatim, then requests current road miles and drive time from OSRM. The runtime ignores `master_data/osrm_lane_routes.csv` and does not substitute straight-line or circuity distance if OSRM is unavailable; such a quote remains incomplete for review. `master_data/master_freight_costs.csv` continues to supply cost and pricing benchmarks, but its saved distance is not used for routing. If an exact lane cost is absent, the engine scales median per-mile driver/operating/toll costs from that dataset by the live OSRM distance, master diesel pricing, and median lane margin. The result uses `pricing.pricing_basis=MASTER_DATA_BENCHMARK`, reports `data_quality.lane_cost_verified=false`, and includes a warning. Lane margin is a markup on carrier operating cost. The configured reefer/flatbed per-mile surcharge is added to cost before markup.

The current master data does not provide truck-specific height/weight/bridge restrictions, verified toll-provider data, vehicle payload capacities, route geometry, per-segment terrain values, or a persisted accessorial rate catalog. Common accessorials use explicit estimate rates in `pricing.py`; other requested accessorials use the generic estimate rate there. Estimates are identified in the quote. An unresolved location or missing required shipment field keeps the result `INCOMPLETE`. `transport_mode_comparison` is empty because verified non-road routing/pricing sources are not configured.

`result.cost_breakdown` and the `/breakdown` response contain internal costs and must only be available to authorized broker/internal users. The generated customer email and PDF contain the approved total, shipment facts, and reference only.

## 12. Database and service startup

The versioned calculation history, audit log, and customer reply tracking use Alembic revisions `20261121_04` and `20261121_05`. Start local PostgreSQL and apply pending migrations:

```bash
python3 -m alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Then open `http://localhost:8000/docs`. Confirm the app's `.env` points to local PostgreSQL and that the sender's SMTP configuration is set before using `/send`.
