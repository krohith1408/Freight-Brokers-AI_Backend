# FreightIQ dashboard data contract

`GET /api/v1/rfq/dashboard` aggregates RFQ rows for the selected inclusive date range. It never derives a metric from an unrelated field. RFQ status, quote, lane, commodity, equipment, and USD quote amount data are currently persisted in `rfq_records`; inbox receipt timestamps are in `emails`.

## Available now

- `total_rfqs`, status counts, quote counts, pending count, quote amount totals, lanes, commodities, and equipment demand are SQL aggregates over matching `rfq_records`.
- `quotes_sent` counts rows with status `QUOTED`. The send API changes the status only after SMTP accepts the email.
- Margin uses persisted `customer_price_amount - carrier_cost_amount`. Percent is `(customer price - carrier cost) / carrier cost * 100`, matching the quote service's markup-on-carrier-cost basis. Profitable lane aggregates include only successfully quoted rows with both persisted numeric amounts.
- New quote sends persist `customer_price_amount`, `carrier_cost_amount`, and `quote_sent_at` on `rfq_records`. The migration backfills customer price and carrier cost for earlier `QUOTED` rows from their saved quote amount and quote breakdown; it does not invent historical send times.
- Response time requires a linked `emails.received_at` and `rfq_records.quote_sent_at`. Rows missing either timestamp are excluded. Manual uploads without an email receipt timestamp do not count.
- Pending quotes are `PENDING_REVIEW` plus `APPROVED`; `REJECTED` and `QUOTED` are not pending.
- Equipment groups normalize known names such as reefer, dry van, flatbed, step deck, power only, box truck, and conestoga. Unknown names are lowercased and grouped consistently.

No explicit test/seed marker exists on RFQ records, so the API does not guess which rows are fixtures. Existing application RFQ data is included if it matches the requested filters.

## Unavailable domains

The current schema has no quote won/lost decision, reviewed extraction corrections/evaluations, or operational load tracking. Accordingly:

- `win_rate_percent` is `null`; `quote_outcomes` is `[]`; `data_availability.outcomes` is `false`. A `REJECTED` RFQ is not treated as a lost quote because rejection does not prove a quote was sent and lost.
- `ai_accuracy_percent` is `null`; `data_availability.ai_accuracy` is `false`. `confidence_score` is not an accuracy measurement.
- `active_loads` is `null`; `load_status_counts` is `{}`; `data_availability.loads` is `false`. RFQ workflow status is not a shipment status.
- Response-time values are `null` for a selected range with no linked sent RFQ having both timestamps; its availability flag is false for that range.

## Data required to activate unavailable metrics

### Quote outcomes

Add a `rfq_quote_outcomes` table with at least:

| Field | Purpose |
|---|---|
| `id` | Primary key |
| `rfq_id` | Foreign key to the sent RFQ |
| `outcome` | `WON` or `LOST`; pending remains an unresolved state |
| `recorded_at` | Time the broker recorded the customer decision |
| `reason` | Optional decision note |
| `recorded_by` | Broker/user audit identity |

Enforce one current outcome per RFQ or keep an auditable outcome event history and select its latest decision. Do not map `REJECTED` to `LOST` automatically.

### Extraction accuracy

Add an `rfq_extraction_reviews` table with `id`, `rfq_id`, `field_name`, `extracted_value` (JSON), `corrected_value` (JSON), `reviewed_by`, and `reviewed_at`. Define accuracy over reviewed fields or reviewed RFQs and expose the denominator; an extraction confidence score is not ground truth.

### Carrier/customer costs and response timestamps

These scalar fields are now on `rfq_records`: `carrier_cost_amount`, `customer_price_amount`, and `quote_sent_at`. `quote_sent_at` is set only after successful SMTP delivery. `emails.received_at` is the receipt-time source for inbox RFQs. Keep quote price/cost in the same currency (currently the dashboard totals USD rows only).

### Shipment tracking

Add a `loads` table linked to `rfq_id`, with `id`, persisted `status` (`TENDERED`, `IN_TRANSIT`, `DELIVERED`, `EXCEPTION`, `CANCELLED`), `created_at`, `updated_at`, and status event timestamps/history. Define active loads as `TENDERED`, `IN_TRANSIT`, and `EXCEPTION`; exclude `DELIVERED` and `CANCELLED`. Equipment demand can then explicitly state whether it counts RFQs or created loads.
