#!/usr/bin/env python3
"""
Unified Freight Data Pipeline Orchestrator.

Manages the end-to-end data lifecycle:
1. Initialize PostgreSQL schemas (dataset_raw & carriers).
2. Fetch & store raw data from Hugging Face or offline sample fixtures.
3. Clean, standardize, normalize, and upsert records into the carriers table.
4. Verify carrier matching for RFQ dispatchers and brokers.

Usage examples:
    # 1. Quick test with sample data (offline / instant):
    python3 -m data_pipeline.run_pipeline --sample

    # 2. End-to-end with live Hugging Face dataset:
    python3 -m data_pipeline.run_pipeline --dataset CyberMax-tools/haulroll-new-motor-carriers

    # 3. Only run carrier matching test:
    python3 -m data_pipeline.run_pipeline --match --origin IL --dest TX --equipment Reefer
"""

import sys
import argparse
import psycopg2
from data_pipeline.config import config
from data_pipeline.store_raw_dataset import (
    store_records,
    ingest_from_huggingface,
    ensure_dataset_raw_table,
    SAMPLE_CARRIER_RECORDS
)
from data_pipeline.clean_and_transform import (
    ensure_carriers_table,
    clean_and_transform_all
)
from data_pipeline.carrier_service import CarrierService


def init_database_tables():
    """Initializes dataset_raw and carriers tables in PostgreSQL."""
    print("🛠️ Initializing PostgreSQL tables (dataset_raw & carriers)...")
    params = config.get_psycopg_params()
    try:
        conn = psycopg2.connect(**params)
        ensure_dataset_raw_table(conn)
        ensure_carriers_table(conn)
        conn.close()
        print("✅ Database tables and indexes ready.")
        return True
    except Exception as e:
        print(f"❌ Failed to connect to PostgreSQL: {e}")
        print(f"   Target: {config.DB_HOST}:{config.DB_PORT}/{config.DB_NAME} as {config.DB_USER}")
        return False


def run_pipeline(
    dataset_name: str = None,
    use_sample: bool = False,
    split: str = "train",
    batch_size: int = None
):
    """Executes the full data ingestion and transformation pipeline."""
    batch_size = batch_size or config.DEFAULT_BATCH_SIZE
    dataset_name = dataset_name or config.DEFAULT_CARRIER_DATASET

    print("\n" + "=" * 60)
    print("🚀 FREIGHT BROKER AI - DATA PIPELINE EXECUTION")
    print("=" * 60)

    # Step 1: Ensure Tables
    if not init_database_tables():
        sys.exit(1)

    # Step 2: Ingest Raw Data
    print("\n--- STEP 1: Ingesting Raw Dataset into PostgreSQL (dataset_raw) ---")
    if use_sample:
        print("📦 Ingesting realistic sample motor carriers (offline mode)...")
        store_records(SAMPLE_CARRIER_RECORDS, dataset_name="sample-motor-carriers", batch_size=batch_size)
    else:
        print(f"🌐 Fetching '{dataset_name}' from Hugging Face...")
        ingest_from_huggingface(dataset_name=dataset_name, split=split, batch_size=batch_size)

    # Step 3: Clean & Standardize
    print("\n--- STEP 2: Standardizing & Normalizing (carriers table) ---")
    clean_and_transform_all(batch_size=batch_size)

    # Step 4: Verification & Match Test
    print("\n--- STEP 3: Verifying Carrier Matching Service ---")
    matches = CarrierService.match_carriers_for_rfq(
        origin_state="IL",
        destination_state="TX",
        equipment_type="Reefer",
        limit=3
    )
    print(f"🎯 Matched {len(matches)} carriers for sample Reefer load (IL -> TX):")
    for idx, c in enumerate(matches, 1):
        print(f"   {idx}. {c.get('legal_name')} | DOT: {c.get('dot_number')} | {c.get('city')}, {c.get('state')} | Trucks: {c.get('truck_count')}")

    print("\n" + "=" * 60)
    print("🎉 DATA PIPELINE EXECUTION COMPLETE!")
    print("=" * 60 + "\n")


def main():
    parser = argparse.ArgumentParser(description="Freight Broker AI Dataset Pipeline")
    parser.add_argument("--sample", action="store_true", help="Use built-in sample freight carrier records")
    parser.add_argument("--dataset", type=str, default=config.DEFAULT_CARRIER_DATASET, help="Hugging Face dataset identifier")
    parser.add_argument("--split", type=str, default="train", help="Dataset split")
    parser.add_argument("--batch-size", type=int, default=config.DEFAULT_BATCH_SIZE, help="Batch size")
    parser.add_argument("--match", action="store_true", help="Test carrier matching query only")
    parser.add_argument("--origin", type=str, default="IL", help="Origin state for match test")
    parser.add_argument("--dest", type=str, default="TX", help="Destination state for match test")
    parser.add_argument("--equipment", type=str, default="Reefer", help="Equipment type for match test")

    args = parser.parse_args()

    if args.match:
        print(f"🔍 Searching carriers for {args.equipment} from {args.origin} to {args.dest}:")
        results = CarrierService.match_carriers_for_rfq(
            origin_state=args.origin,
            destination_state=args.dest,
            equipment_type=args.equipment,
            limit=5
        )
        print(f"Found {len(results)} carriers:")
        for r in results:
            print(f" - {r.get('legal_name')} (DOT: {r.get('dot_number')}) - {r.get('state')} - Equipment: {r.get('equipment_types')}")
        return

    run_pipeline(
        dataset_name=args.dataset,
        use_sample=args.sample,
        split=args.split,
        batch_size=args.batch_size
    )


if __name__ == "__main__":
    main()
