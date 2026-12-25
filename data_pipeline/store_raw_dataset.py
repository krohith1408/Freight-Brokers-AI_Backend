import hashlib
import json
import psycopg2
from psycopg2.extras import Json
from data_pipeline.config import config

SAMPLE_CARRIER_RECORDS = [
    {
        "dot_number": "3456789",
        "mc_number": "MC-987654",
        "legal_name": "Lone Star Express Freight LLC",
        "dba_name": "Lone Star Logistics",
        "physical_address": "1200 Logistics Blvd",
        "city": "Dallas",
        "state": "TX",
        "postal_code": "75201",
        "phone": "+1-214-555-0199",
        "email": "dispatch@lonestarfreight.com",
        "truck_count": 45,
        "driver_count": 50,
        "equipment_types": ["Reefer", "Dry Van"],
        "cargo_types": ["Refrigerated Food", "Packaged Consumer Goods", "Beverages"],
        "carrier_status": "ACTIVE",
        "safety_rating": "SATISFACTORY"
    },
    {
        "dot_number": "2198765",
        "mc_number": "MC-654321",
        "legal_name": "Midwest Cold Chain Transport Inc",
        "dba_name": "Midwest Cool Express",
        "physical_address": "4500 Industrial Pkwy",
        "city": "Chicago",
        "state": "IL",
        "postal_code": "60609",
        "phone": "+1-312-555-0144",
        "email": "loads@midwestcool.com",
        "truck_count": 30,
        "driver_count": 34,
        "equipment_types": ["Reefer"],
        "cargo_types": ["Frozen Food Pallets", "Dairy", "Meat Products"],
        "carrier_status": "ACTIVE",
        "safety_rating": "SATISFACTORY"
    },
    {
        "dot_number": "4123890",
        "mc_number": "MC-445566",
        "legal_name": "Peach State Flatbed Haulers LLC",
        "dba_name": "Peach State Hauling",
        "physical_address": "800 Interstate South",
        "city": "Atlanta",
        "state": "GA",
        "postal_code": "30301",
        "phone": "+1-404-555-0182",
        "email": "ops@peachstatehauling.com",
        "truck_count": 22,
        "driver_count": 25,
        "equipment_types": ["Flatbed", "Step Deck"],
        "cargo_types": ["Building Materials", "Machinery", "Steel Coils"],
        "carrier_status": "ACTIVE",
        "safety_rating": "SATISFACTORY"
    },
    {
        "dot_number": "5566778",
        "mc_number": "MC-112233",
        "legal_name": "Sunshine Coastal Carriers Corp",
        "dba_name": "Sunshine Freight",
        "physical_address": "2200 Ocean Port Rd",
        "city": "Miami",
        "state": "FL",
        "postal_code": "33101",
        "phone": "+1-305-555-0137",
        "email": "dispatch@sunshinecoastal.com",
        "truck_count": 18,
        "driver_count": 20,
        "equipment_types": ["Reefer", "Dry Van"],
        "cargo_types": ["Produce", "Frozen Seafood", "General Freight"],
        "carrier_status": "ACTIVE",
        "safety_rating": "SATISFACTORY"
    },
    {
        "dot_number": "6677889",
        "mc_number": "MC-778899",
        "legal_name": "Great Lakes Dry Van Lines LLC",
        "dba_name": "Great Lakes Van",
        "physical_address": "900 Lakeshore Dr",
        "city": "Detroit",
        "state": "MI",
        "postal_code": "48201",
        "phone": "+1-313-555-0155",
        "email": "booking@greatlakesvan.com",
        "truck_count": 60,
        "driver_count": 65,
        "equipment_types": ["Dry Van"],
        "cargo_types": ["Auto Parts", "Industrial Supplies", "General Freight"],
        "carrier_status": "ACTIVE",
        "safety_rating": "SATISFACTORY"
    }
]

def hash_record(record_dict: dict) -> str:
    """Computes a deterministic SHA-256 hash of a JSON-serializable record."""
    serialized = json.dumps(record_dict, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

def ensure_raw_table(conn):
    """Creates the dataset_raw table if it does not exist."""
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS dataset_raw (
            id BIGSERIAL PRIMARY KEY,
            dataset_name VARCHAR(150) NOT NULL,
            record_hash CHAR(64) UNIQUE,
            record_data JSONB NOT NULL,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_dataset_raw_name ON dataset_raw(dataset_name);
        """)
        conn.commit()

ensure_dataset_raw_table = ensure_raw_table

def store_records(records_iterable, dataset_name: str, batch_size: int = None):
    """
    Ingests an iterable of record dictionaries into the dataset_raw PostgreSQL table.
    Uses ON CONFLICT DO NOTHING to guarantee idempotency.
    """
    batch_size = batch_size or config.DEFAULT_BATCH_SIZE
    params = config.get_psycopg_params()
    
    print(f"Connecting to PostgreSQL ({params['host']}:{params['port']}, db='{params['dbname']}')...")
    conn = psycopg2.connect(**params)
    ensure_raw_table(conn)

    insert_sql = """
    INSERT INTO dataset_raw (dataset_name, record_hash, record_data)
    VALUES (%s, %s, %s)
    ON CONFLICT (record_hash) DO NOTHING;
    """

    batch = []
    total_processed = 0
    total_inserted = 0

    try:
        with conn.cursor() as cur:
            for record in records_iterable:
                # Convert row to plain dict if needed
                row_dict = dict(record) if not isinstance(record, dict) else record
                rec_hash = hash_record(row_dict)
                batch.append((dataset_name, rec_hash, Json(row_dict)))
                total_processed += 1

                if len(batch) >= batch_size:
                    cur.executemany(insert_sql, batch)
                    total_inserted += cur.rowcount if cur.rowcount != -1 else len(batch)
                    conn.commit()
                    batch = []
                    print(f"  Processed {total_processed:,} records...")

            if batch:
                cur.executemany(insert_sql, batch)
                total_inserted += cur.rowcount if cur.rowcount != -1 else len(batch)
                conn.commit()

        print(f"✅ Stored {total_processed:,} raw records for dataset '{dataset_name}'. (Deduplicated)")
    finally:
        conn.close()

def ingest_from_huggingface(dataset_name: str = None, split: str = "train", batch_size: int = None):
    """Downloads dataset from Hugging Face and streams it into dataset_raw."""
    dataset_name = dataset_name or config.DEFAULT_CARRIER_DATASET
    try:
        from datasets import load_dataset
        print(f"Loading '{dataset_name}' from Hugging Face...")
        ds = load_dataset(dataset_name, split=split)
        store_records(ds, dataset_name=dataset_name, batch_size=batch_size)
    except Exception as e:
        print(f"❌ Failed loading from Hugging Face: {e}")
        print("💡 You can run with sample data instead: python3 -m data_pipeline.store_raw_dataset --sample")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Store Hugging Face dataset in PostgreSQL raw staging")
    parser.add_argument("--dataset", type=str, default=config.DEFAULT_CARRIER_DATASET, help="Hugging Face repo id")
    parser.add_argument("--split", type=str, default="train", help="Dataset split")
    parser.add_argument("--batch-size", type=int, default=config.DEFAULT_BATCH_SIZE, help="Batch size")
    parser.add_argument("--sample", action="store_true", help="Ingest built-in sample motor carriers for testing")
    args = parser.parse_args()

    if args.sample:
        print("Ingesting sample freight motor carriers into dataset_raw...")
        store_records(SAMPLE_CARRIER_RECORDS, dataset_name="sample-motor-carriers", batch_size=args.batch_size)
    else:
        ingest_from_huggingface(dataset_name=args.dataset, split=args.split, batch_size=args.batch_size)
