#!/usr/bin/env python3
"""
Creates the master_data table in PostgreSQL.
Reads sql/master_data_schema.sql and executes it against the configured database.
"""

import os
import sys
from pathlib import Path
import psycopg2
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "postgres")
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME", "freight_brokers_ai_project")

def main():
    schema_path = ROOT_DIR / "sql" / "master_data_schema.sql"
    if not schema_path.exists():
        print(f"❌ Schema file not found: {schema_path}")
        sys.exit(1)

    print(f"Connecting to PostgreSQL ({DB_HOST}:{DB_PORT}/{DB_NAME} as {DB_USER})...")
    try:
        conn = psycopg2.connect(
            dbname=DB_NAME,
            user=DB_USER,
            password=DB_PASSWORD,
            host=DB_HOST,
            port=DB_PORT
        )
        sql_content = schema_path.read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(sql_content)
        conn.commit()
        conn.close()
        print("✅ Successfully created 'master_data' table and indexes in PostgreSQL!")
    except Exception as e:
        print(f"❌ Error creating master_data table: {e}")
        print(f"Tip: Ensure PostgreSQL is running on port {DB_PORT} with database '{DB_NAME}'.")
        sys.exit(1)

if __name__ == "__main__":
    main()
