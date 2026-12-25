# Freight Broker AI - Dataset Pipeline & Carrier Intelligence

This dedicated module connects external freight and motor carrier datasets from **Hugging Face** to **PostgreSQL** to power carrier matching, rate estimation, and capacity sourcing for your Freight Broker AI Agent.

---

## 🏗️ Architecture & Data Flow

```
+-----------------------------------------------------------+
|                   Hugging Face Datasets                   |
|   (e.g., CyberMax-tools/haulroll-new-motor-carriers)      |
+-----------------------------+-----------------------------+
                              |
                              v
+-----------------------------------------------------------+
|               1. Python Ingestion Engine                  |
|    (Streaming batch download, SHA-256 hash generation)    |
+-----------------------------+-----------------------------+
                              |
                              v
+-----------------------------------------------------------+
|          2. Raw Staging Table: `dataset_raw`              |
|        - JSONB raw data preserves original attributes     |
|        - UNIQUE(record_hash) prevents duplicate imports   |
+-----------------------------+-----------------------------+
                              |
                              v
+-----------------------------------------------------------+
|         3. Cleaning & Standardization Engine              |
|        - Maps varied column names (usdot, phy_city, etc.) |
|        - Standardizes state codes, phone, equipment JSONB |
|        - Idempotent upsert (ON CONFLICT (dot_number))     |
+-----------------------------+-----------------------------+
                              |
                              v
+-----------------------------------------------------------+
|         4. Production Structured Table: `carriers`        |
|        - Indexed on dot_number, state, equipment_types    |
+-----------------------------+-----------------------------+
                              |
                              v
+-----------------------------------------------------------+
|            5. Freight Broker AI Agent & API               |
|        - Lane matching (Origin State -> Destination State)|
|        - Equipment matching (Reefer, Dry Van, Flatbed)    |
|        - API: GET /api/v1/rfq/{id}/matched-carriers       |
+-----------------------------------------------------------+
```

---

## 📁 Directory Structure

```
data_pipeline/
├── __init__.py               # Package exports
├── config.py                 # DB connection and pipeline settings from .env
├── schema.sql                # Complete PostgreSQL DDL for dataset_raw and carriers
├── download_dataset.py       # Inspect and download Hugging Face datasets
├── store_raw_dataset.py      # Batch-insert raw JSONB with SHA-256 deduplication
├── clean_and_transform.py    # Normalize, standardize, and upsert into carriers
├── carrier_service.py        # Carrier matching logic for RFQs & loads
├── run_pipeline.py           # Unified CLI runner for end-to-end execution
└── README.md                 # Complete documentation
```

---

## 🗄️ Database Tables

### 1. `dataset_raw` (Raw Staging)
- `id` (BIGSERIAL PRIMARY KEY)
- `dataset_name` (VARCHAR)
- `record_hash` (CHAR(64) UNIQUE) - SHA-256 hash of the record data for strict deduplication
- `record_data` (JSONB) - Exact raw record from Hugging Face
- `imported_at` (TIMESTAMPTZ)

### 2. `carriers` (Standardized Motor Carrier Master)
- `dot_number` (VARCHAR UNIQUE) - Primary USDOT identifier
- `mc_number` (VARCHAR) - Interstate operating authority
- `legal_name` & `dba_name` (TEXT)
- `city`, `state`, `postal_code`, `country`
- `phone`, `email`
- `truck_count`, `driver_count`, `power_units`
- `equipment_types` (JSONB) - e.g. `["Reefer", "Dry Van"]`
- `cargo_types` (JSONB) - e.g. `["Frozen Food Pallets", "Meat"]`
- `carrier_status` - e.g. `ACTIVE`
- `safety_rating` - e.g. `SATISFACTORY`

---

## 🚀 How to Run the Pipeline

Ensure your virtual environment is active:
```bash
source venv/bin/activate
```

### Option A: Run Quick Offline Test (Sample Carriers)
Test the entire pipeline immediately without depending on remote network or Hugging Face token:
```bash
python3 -m data_pipeline.run_pipeline --sample
```
This will:
1. Create `dataset_raw` and `carriers` tables with indexes.
2. Ingest realistic freight motor carrier sample records.
3. Clean, standardize, and upsert into the `carriers` table.
4. Execute a carrier match test for a sample Reefer load (IL -> TX).

### Option B: Ingest Live Hugging Face Dataset
Download and ingest live motor carrier data:
```bash
python3 -m data_pipeline.run_pipeline --dataset CyberMax-tools/haulroll-new-motor-carriers
```

### Option C: Inspect a Hugging Face Dataset First
Inspect the schema and preview the first 5 records without modifying the database:
```bash
python3 -m data_pipeline.download_dataset --dataset CyberMax-tools/haulroll-new-motor-carriers --limit 5
```

### Option D: Query Matching Carriers via CLI
```bash
python3 -m data_pipeline.run_pipeline --match --origin IL --dest TX --equipment Reefer
```

---

## 🌐 API Integration with RFQ Platform

The Freight Broker AI platform exposes a dedicated REST endpoint for matched carriers:

### **`GET /api/v1/rfq/{rfq_id}/matched-carriers`**

**Response Example:**
```json
{
  "rfq_id": "060d4b14-0ce4-4cf5-b1a9-b6bb5cb5dce8",
  "lane": "Chicago, IL -> Dallas, TX",
  "origin_state": "IL",
  "destination_state": "TX",
  "equipment_type": "Reefer",
  "matched_carriers_count": 2,
  "carriers": [
    {
      "dot_number": "2198765",
      "mc_number": "MC-654321",
      "legal_name": "Midwest Cold Chain Transport Inc",
      "dba_name": "Midwest Cool Express",
      "city": "Chicago",
      "state": "IL",
      "phone": "+1-312-555-0144",
      "email": "loads@midwestcool.com",
      "truck_count": 30,
      "driver_count": 34,
      "equipment_types": ["Reefer"],
      "cargo_types": ["Frozen Food Pallets", "Dairy", "Meat Products"],
      "safety_rating": "SATISFACTORY"
    },
    {
      "dot_number": "3456789",
      "mc_number": "MC-987654",
      "legal_name": "Lone Star Express Freight LLC",
      "dba_name": "Lone Star Logistics",
      "city": "Dallas",
      "state": "TX",
      "phone": "+1-214-555-0199",
      "email": "dispatch@lonestarfreight.com",
      "truck_count": 45,
      "driver_count": 50,
      "equipment_types": ["Reefer", "Dry Van"],
      "cargo_types": ["Refrigerated Food", "Packaged Consumer Goods"],
      "safety_rating": "SATISFACTORY"
    }
  ]
}
```

---

## ⚙️ Configuration

Database connection settings are loaded directly from your root `.env` file:
```ini
DB_USER=postgres
DB_PASSWORD=postgres
DB_HOST=localhost
DB_PORT=5432
DB_NAME=freight_brokers_ai_project
```
You can also override the default dataset or batch size in `.env`:
```ini
DEFAULT_CARRIER_DATASET="CyberMax-tools/haulroll-new-motor-carriers"
DATASET_BATCH_SIZE=500
```
