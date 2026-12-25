# Freight Brokers AI — Complete Features & Latest Backend Logic

This document summarizes every implemented module, workflow, API endpoint, database table, and master dataset across the platform.

---

## 1. End-to-End Platform Architecture

```text
Incoming RFQ (Gmail / PDF / Email / CSV / Image)
  -> Hybrid Extraction (Local NLP + Ollama qwen2.5:3b) + Source Page Mapping
  -> Material & Time-Based Vehicle Prediction (transport_vehicles.csv)
  -> Distance (Live Nominatim + OSRM) & Pricing (lane_rate_history / master_freight_costs.csv)
  -> Guardrails (Duplicate Detection, Min Margin %, Expiry, Customer Rules)
  -> Auto-Approve & Send Quote Email + PDF (or Hold for Broker Review)
  -> Customer Confirmation Reply Tracking (ACCEPTED / DECLINED / REPLY_RECEIVED)
  -> Convert Won Quote -> Load -> FMCSA-Verified Carrier -> Rate Con PDF -> POD -> Invoice Reconciliation

Shared Truck Freight (Real-Time Multi-Customer Space Sharing)
  -> Booking Created -> Compatibility & Route-Segment Capacity Check (check_route / best_insertion)
  -> 60s Offer (1 PENDING offer per truck & booking) -> Driver Accept / Reject / Expire
  -> Live GPS Tracking (200m Arrival + ETA Recalc + Late Warnings)
  -> OTP + Photo Proof Pickup/Delivery -> Space Freed -> Auto-Recommend Waiting Customers
```

---

## 2. Core Feature Modules & APIs

### A. Shared Truck Freight ([shared_truck.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/shared_truck.py))
Implements the complete multi-customer shared truck backend logic:
- **Database Tables ([shared_truck.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/models/shared_truck.py)):**
  - Fleet directory and ownership: `logistics_companies`, `truck_types`, and company/type links on `trucks`.
  - Fleet lifecycle: `trucks.lifecycle_status` supports `ONBOARDING`, `READY_TO_LOAD`, `UNDER_REPAIR`, and `REPAIRED`; dispatch matching only offers company-owned trucks that are ready or repaired.
  - Assignment history: `truck_driver_assignments` and order-driven `truck_customer_assignments`; accepting an offer creates the truck/customer/booking link, and delivery/cancellation closes it.
  - `shared_truck_settings` (`max_detour_km=30`, `max_empty_pickup_km=50`, `offer_expiry_seconds=60`, `gps_max_age_seconds=300`, `arrival_radius_meters=200`, `search_radius_km=50`, `wait_bonus_per_hour=50`, `avg_speed_kmh=55`)
  - `trucks`, `drivers`, `shared_customers`, `bookings`, `trips`, `stops`, `truck_locations`, and `offers` (enforcing **1 `PENDING` offer per truck & per booking** via partial unique indexes).
- **Matching Rules ([matching.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/shared_truck/matching.py)):**
  - Truck must be `IDLE` or `ON_TRIP`, documents valid, driver licence unexpired, and GPS `< 5 min` old.
  - Body/material compatibility: no `FOOD`/`FROZEN`/`PHARMA` with `CHEMICAL`; `FROZEN` requires `REEFER`; `LIQUID` requires `TANKER`.
  - `check_route(...)` verifies weight, volume, `ready_at`, and `deliver_by` on **every segment** of the route.
  - `best_insertion(...)` tries every `(i, j)` pickup/drop insertion within `MAX_DETOUR_KM` (`30 km`) / `MAX_EMPTY_PICKUP_KM` (`50 km`), maximizing `profit = booking.price - extra_km * cost_per_km`.
- **Operations & Problem Cases ([operations.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/shared_truck/operations.py)):**
  - Transaction-safe `accept_offer` (version + movement recheck; `OfferExpiredError` / `OfferStaleError`).
  - `reject_offer` (never re-offers same booking to rejecting driver; moves to next truck).
  - `update_truck_location` (200m `ARRIVED`, ETA recalculation, late warnings).
  - Idempotent `complete_stop` requiring **OTP + photo proof**, rechecking later stops if `actual_weight_kg` differs, freeing space on `DROP`, and triggering `recommend_for_truck` (`profit + waited_hours * wait_bonus_per_hour`).
  - Handles oversized loads (`SPLIT_REQUIRED`), cancellation before vs. after pickup, truck `BREAKDOWN`, and stale offer/booking expiry.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` / `PATCH` | `/api/v1/shared/settings` | View or update configurable limits |
| `POST` / `GET` | `/api/v1/shared/trucks` | Create / list trucks |
| `GET` | `/api/v1/shared/trucks/{truck_id}` | Truck, logistics company, truck type, driver history, and customer/order assignments |
| `PATCH` | `/api/v1/shared/trucks/{truck_id}/lifecycle` | Update onboarding, load-ready, repair, or repaired status |
| `POST` / `GET` | `/api/v1/shared/logistics-companies` | Create / list logistics companies |
| `PATCH` | `/api/v1/shared/logistics-companies/{company_id}/status` | Complete company onboarding, activate, or suspend dispatch |
| `POST` / `GET` | `/api/v1/shared/truck-types` | Manage truck/equipment directory, including wheel and axle counts |
| `POST` / `GET` | `/api/v1/shared/drivers` | Create / list drivers |
| `POST` / `GET` | `/api/v1/shared/trucks/{truck_id}/drivers`, `/api/v1/shared/truck-driver-assignments` | Assign drivers and inspect assignment history |
| `GET` | `/api/v1/shared/truck-customer-assignments` | Inspect customer/order assignments created by accepted shared-load offers |
| `POST` / `GET` | `/api/v1/shared/customers` | Create / list shared-truck customers |
| `POST` | `/api/v1/shared/bookings` | Create booking and start matching |
| `GET` | `/api/v1/shared/bookings/{booking_id}` | Status, live truck location, and ETA |
| `POST` | `/api/v1/shared/bookings/{booking_id}/cancel` | Cancel before/after pickup & recheck queue |
| `POST` | `/api/v1/shared/trips` | Driver starts trip with `END` stop |
| `POST` | `/api/v1/shared/trucks/{truck_id}/location` | GPS update (`200m` arrival + ETAs) |
| `POST` | `/api/v1/shared/trucks/{truck_id}/breakdown` | Stop offers & flag active loads for transfer |
| `POST` | `/api/v1/shared/offers/{offer_id}/accept` | Accept offer (version-locked) |
| `POST` | `/api/v1/shared/offers/{offer_id}/reject` | Reject offer & try next truck |
| `POST` | `/api/v1/shared/stops/{stop_id}/complete` | Complete stop with OTP + photo proof |
| `POST` | `/api/v1/shared/recommend` | Expire stale offers & recommend waiting loads |
| `POST` | `/api/v1/shared/simulator/seed` | Seed simulator trucks, drivers, customers, trip |

---

### B. RFQ Ingestion, Upload-and-Send & Hybrid AI Extraction ([rfq.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/rfq.py))
- **Hybrid NLP + Ollama ([llm_rfq_extractor.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/llm_rfq_extractor.py), [local_nlp_rfq_extractor.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/local_nlp_rfq_extractor.py)):**
  - Uses local Ollama (`qwen2.5:3b`) with fast JSON mode + whitespace-normalized evidence grounding + HTML stripping, merged with spaCy/regex Local NLP.
  - Classifies messages (`SPOT_QUOTE`, `CONTRACT_QUOTE`, `CARRIER_OFFER`, `TRACKING_UPDATE`, `DOCUMENT`, `NON_RFQ_GENERAL`, `OTHER`).
  - Maps extracted PDF snippets back to their `source_page` in `evidence_map`.
- **Material & Time-Based Vehicle Prediction ([vehicle.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/freight_engine/vehicle.py)):**
  - When `equipment_type` is missing, recommends the best vehicle from `master_data/transport_vehicles.csv` based on `commodity`, `special_requirements`, `weight_lbs`, `pallet_count`, and urgency (`pickup_date`/`delivery_date`/time windows).

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/rfq/upload` | Manual upload (`.eml`, `.msg`, `.pdf`, `.txt`, images) as draft RFQ |
| `POST` | `/api/v1/rfq/upload-and-send` | Upload PDF/email/image/text, extract, quote & auto-email customer |
| `POST` | `/api/v1/rfq/upload-csv-and-send` | Upload RFQ `.csv` rows, predict vehicle, quote & email each customer |
| `POST` | `/api/v1/rfq/inbox/sync` | Trigger Gmail/IMAP sync manually |
| `GET` | `/api/v1/rfq` / `/api/v1/rfq/{rfq_id}` | List, filter, and inspect RFQs |
| `GET` | `/api/v1/rfq/dashboard` | Dashboard KPIs & analytics |
| `GET` | `/api/v1/rfq/customer-history` | Customer history lookup |
| `POST` | `/api/v1/rfq/{rfq_id}/extract-nlp` / `/extract-llm` | Re-run NLP or Ollama extraction |
| `PUT` | `/api/v1/rfq/{rfq_id}/quote` | Broker manual field/quote override |
| `GET` | `/api/v1/rfq/{rfq_id}/quote-breakdown` / `/quote-preview` | Internal cost breakdown & email preview |
| `POST` | `/api/v1/rfq/{rfq_id}/send-quote` | Send quote email + PDF |
| `GET` | `/api/v1/rfq/{rfq_id}/download` / `/matched-carriers` | Download source doc / carrier matches |

---

### C. Quotation Engine & Guardrails ([quotations.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/quotations.py), [quotation_automation.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/services/quotation_automation.py))
- Checks broker-imported CSV lane rates (`lane_rate_history`) **first**, then `master_data/master_freight_costs.csv`, plus live **Nominatim + OSRM** road distance.
- Enforces **duplicate RFQ detection** (`duplicate_of_rfq_id`), **minimum margin guardrail** (`MIN_MARGIN_PERCENT=8.0%` or per-customer rule), **quote expiry (`valid_until`)**, **assumptions**, and **custom email templates**.
- Tracks customer email replies automatically (`AWAITING_REPLY` $\rightarrow$ `ACCEPTED` / `DECLINED` / `REPLY_RECEIVED`).

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/quotations/calculate/{rfq_id}` | Calculate & persist versioned quote |
| `GET` | `/api/quotations/{quotation_id}` / `/breakdown` | View snapshot or internal breakdown |
| `GET` | `/api/quotations/rfq/{rfq_id}` | List calculation versions for an RFQ |
| `POST` | `/api/quotations/{quotation_id}/recalculate` | Re-run calculation (supersedes pending) |
| `PATCH` | `/api/quotations/{quotation_id}/review` | Broker override amount / notes |
| `POST` | `/api/quotations/{quotation_id}/approve` | Approve final customer quote |
| `POST` | `/api/quotations/{quotation_id}/send` | Send approved quote + PDF |

---

### D. Load & Carrier Execution ([loads.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/loads.py))

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` / `GET` | `/api/v1/carriers` | Create (`UNVERIFIED`) / list carriers |
| `POST` | `/api/v1/carriers/{carrier_id}/verify-fmcsa` | Record manual FMCSA verification |
| `POST` | `/api/v1/loads/from-quote/{quotation_id}` | Convert approved/sent quote to Load |
| `GET` | `/api/v1/loads` | Load status board (optional `?status=`) |
| `PATCH` | `/api/v1/loads/{load_id}/status` | Update status & assign verified carrier (`409` if unverified) |
| `GET` | `/api/v1/loads/{load_id}/rate-confirmation.pdf` | Generate Rate Confirmation PDF |
| `POST` | `/api/v1/loads/{load_id}/pod` | Upload POD (`>5%` weight mismatch $\rightarrow$ `EXCEPTION`) |
| `GET` | `/api/v1/loads/{load_id}/timeline` | Full load activity audit timeline |

---

### E. Operations, Rules, Imports, RBAC, Exports & Analytics ([operations.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/operations.py))

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` / `GET` | `/api/v1/rates/import-csv` / `/rates/history` | Import & view historical lane rate CSV |
| `POST` / `GET` | `/api/v1/customers/import-csv` / `/customer-rules` | Import & list customer rules (margin, expiry, template) |
| `POST` / `GET` | `/api/v1/vehicles/import-csv` / `/vehicles` | Import & list `transport_vehicles.csv` |
| `GET` | `/api/v1/exceptions` | Unanswered quotes, escalations & POD mismatches |
| `POST` | `/api/v1/communications/draft` | Save approval-required email draft |
| `POST` | `/api/v1/communications/{draft_id}/approve-send` | Approve & send saved draft |
| `POST` | `/api/v1/quotations/retry-failed` | Retry failed `APPROVED` quote deliveries |
| `POST` | `/api/v1/agency/setup` | Onboarding & initial `ADMIN` user |
| `POST` / `GET` | `/api/v1/agency/users` | Add (`X-User-Role: ADMIN`) / list team members |
| `PATCH` | `/api/v1/agency/retention` | Update retention days (`X-User-Role: ADMIN`) |
| `GET` | `/api/v1/export/quotes.csv` / `/loads.csv` | Download CSV exports |
| `GET` | `/api/v1/analytics/lane-win-loss` | Win rate by lane |
| `POST` | `/api/v1/loads/{load_id}/carrier-offers/compare` | Side-by-side carrier comparison (verified first) |
| `POST` | `/api/v1/loads/{load_id}/reconcile-invoice` | Invoice vs Rate Con variance check |

---

### F. Commercial, Demo, ROI & Metering ([commercial.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/commercial.py))

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/demo/run-synthetic` | No-signup demo quoting synthetic RFQs |
| `POST` | `/api/v1/tools/roi-calculator` | Monthly hours saved, margin lift & ROI % |
| `GET` | `/api/v1/tools/rfq-checklist` | Practical Freight RFQ checklist |
| `GET` | `/api/v1/trial-terms` | Trial limits (`14` days, `100` RFQs) & privacy terms |
| `POST` | `/api/v1/leads` | Demo lead & referral capture |
| `POST` | `/api/v1/pilots` | Pilot onboarding with baseline metrics |
| `GET` | `/api/v1/usage/metering` | Usage counts & AI unit cost |
| `POST` | `/api/v1/feedback` | Task- and release-linked feedback |

---

### G. Maps & Routing ([maps.py](file:///home/rohith/FreightProject/freight_brokers_AI_project/app/routers/maps.py))
- `POST /api/maps/geocode` — Nominatim geocoding with DB cache
- `POST /api/maps/route` — OSRM road route with DB cache
- `POST /api/rfqs/{rfq_id}/route` & `GET /api/rfqs/{rfq_id}/route` — Persist/fetch RFQ route

---

## 3. Active Master Data CSVs (`master_data/`)
- [census_zip_coordinates.csv](file:///home/rohith/FreightProject/freight_brokers_AI_project/master_data/census_zip_coordinates.csv) — Fast local ZIP $\rightarrow$ `(lat, lon)` lookup
- [eia_diesel_prices.csv](file:///home/rohith/FreightProject/freight_brokers_AI_project/master_data/eia_diesel_prices.csv) — EIA retail diesel benchmarks
- [master_freight_costs.csv](file:///home/rohith/FreightProject/freight_brokers_AI_project/master_data/master_freight_costs.csv) — Base lane cost benchmarks
- [transport_vehicles.csv](file:///home/rohith/FreightProject/freight_brokers_AI_project/master_data/transport_vehicles.csv) — 15 transport vehicle types with aliases, payload limits, MPG & surcharges

*(Unused `osrm_lane_routes.csv` and `elevation_profiles.csv` were removed.)*

---

## 4. Verification & Startup Commands

```bash
# Start Docker services (PostgreSQL + Ollama)
docker compose up -d

# Start FastAPI backend (without watching venv/)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload --reload-dir app --reload-dir email_extractor

# Seed Shared Truck simulator data
python3 scripts/seed_shared_truck_simulator.py

# Run test suites
python3 -m pytest tests/test_shared_truck_logic.py tests/test_full_e2e_complete.py tests/test_mvp_features.py tests/test_ollama_vehicle_quote_e2e.py tests/test_master_data_csvs.py tests/test_email_extractor.py tests/test_maps.py tests/test_parsers.py -v
```
