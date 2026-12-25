import json
import psycopg2
from psycopg2.extras import Json
from data_pipeline.config import config

def ensure_carriers_table(conn):
    """Ensures structured carriers table exists."""
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS carriers (
            id BIGSERIAL PRIMARY KEY,
            dot_number VARCHAR(30) UNIQUE NOT NULL,
            mc_number VARCHAR(30),
            legal_name TEXT NOT NULL,
            dba_name TEXT,
            physical_address TEXT,
            city VARCHAR(100),
            state VARCHAR(50),
            postal_code VARCHAR(20),
            country VARCHAR(10) DEFAULT 'US',
            phone VARCHAR(50),
            email VARCHAR(255),
            truck_count INT DEFAULT 0,
            driver_count INT DEFAULT 0,
            power_units INT DEFAULT 0,
            trailers_count INT DEFAULT 0,
            equipment_types JSONB NOT NULL DEFAULT '[]'::jsonb,
            cargo_types JSONB NOT NULL DEFAULT '[]'::jsonb,
            hazardous_materials BOOLEAN DEFAULT FALSE,
            carrier_status VARCHAR(50) DEFAULT 'ACTIVE',
            operating_status VARCHAR(100),
            safety_rating VARCHAR(50),
            source VARCHAR(100) DEFAULT 'HuggingFace',
            raw_id BIGINT REFERENCES dataset_raw(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_carriers_dot ON carriers(dot_number);
        CREATE INDEX IF NOT EXISTS idx_carriers_state ON carriers(state);
        """)
        conn.commit()

def clean_record(raw_id: int, dataset_name: str, data: dict) -> dict:
    """
    Cleans, standardizes, and maps raw JSON dictionary to the structured Carrier model.
    Handles varied column names commonly seen in motor carrier datasets:
    - dot_number / dot / usdot
    - legal_name / carrier_name / name
    - phy_city / city, phy_state / state
    - nbr_power_unit / truck_count / total_cdl
    """
    # 1. DOT Number (required)
    dot = data.get("dot_number") or data.get("dot") or data.get("usdot") or data.get("DOT_NUMBER")
    if not dot:
        return None
    dot_str = str(dot).strip().replace(".0", "")

    # 2. Legal & Trade Name
    legal_name = (
        data.get("legal_name") or data.get("carrier_name") or data.get("name") or 
        data.get("LEGAL_NAME") or "Unknown Carrier"
    ).strip().title()

    dba_name = data.get("dba_name") or data.get("DBA_NAME") or None
    if dba_name:
        dba_name = str(dba_name).strip().title()

    # 3. Location
    city = data.get("city") or data.get("phy_city") or data.get("PHY_CITY")
    if city:
        city = str(city).strip().title()

    state = data.get("state") or data.get("phy_state") or data.get("PHY_STATE")
    if state:
        state = str(state).strip().upper()

    address = data.get("physical_address") or data.get("phy_street") or data.get("address")
    postal = data.get("postal_code") or data.get("phy_zip") or data.get("zip")

    # 4. Fleet & Drivers
    def to_int(val, default=0):
        try:
            return max(0, int(val)) if val is not None else default
        except (ValueError, TypeError):
            return default

    truck_count = to_int(data.get("truck_count") or data.get("nbr_power_unit") or data.get("power_units"))
    driver_count = to_int(data.get("driver_count") or data.get("driver_total") or data.get("total_cdl"))

    # 5. Equipment & Cargo Types
    equipment_raw = data.get("equipment_types") or data.get("equipment") or []
    if isinstance(equipment_raw, str):
        equipment_list = [eq.strip() for eq in equipment_raw.split(",") if eq.strip()]
    elif isinstance(equipment_raw, list):
        equipment_list = [str(x).strip() for x in equipment_raw if str(x).strip()]
    else:
        equipment_list = ["Dry Van"]  # Default standard freight assumption

    cargo_raw = data.get("cargo_types") or data.get("cargo") or []
    if isinstance(cargo_raw, str):
        cargo_list = [c.strip() for c in cargo_raw.split(",") if c.strip()]
    elif isinstance(cargo_raw, list):
        cargo_list = [str(x).strip() for x in cargo_raw if str(x).strip()]
    else:
        cargo_list = ["General Freight"]

    # 6. Status & Contacts
    status = str(data.get("carrier_status") or data.get("status") or "ACTIVE").upper().strip()
    phone = data.get("phone") or data.get("telephone") or data.get("contact_phone")
    email = data.get("email") or data.get("contact_email")
    safety = data.get("safety_rating") or "SATISFACTORY"

    return {
        "dot_number": dot_str,
        "mc_number": data.get("mc_number"),
        "legal_name": legal_name,
        "dba_name": dba_name,
        "physical_address": address,
        "city": city,
        "state": state,
        "postal_code": postal,
        "phone": phone,
        "email": email,
        "truck_count": truck_count,
        "driver_count": driver_count,
        "equipment_types": equipment_list,
        "cargo_types": cargo_list,
        "carrier_status": status,
        "safety_rating": safety,
        "source": f"HuggingFace:{dataset_name}",
        "raw_id": raw_id
    }

def clean_and_transform_all(batch_size: int = 500):
    """
    Reads uncleaned raw records from dataset_raw, applies standardizations,
    and upserts into the structured carriers table.
    """
    params = config.get_psycopg_params()
    conn = psycopg2.connect(**params)
    ensure_carriers_table(conn)

    upsert_sql = """
    INSERT INTO carriers (
        dot_number, mc_number, legal_name, dba_name, physical_address,
        city, state, postal_code, phone, email, truck_count, driver_count,
        equipment_types, cargo_types, carrier_status, safety_rating, source, raw_id
    ) VALUES (
        %(dot_number)s, %(mc_number)s, %(legal_name)s, %(dba_name)s, %(physical_address)s,
        %(city)s, %(state)s, %(postal_code)s, %(phone)s, %(email)s, %(truck_count)s, %(driver_count)s,
        %(equipment_types)s, %(cargo_types)s, %(carrier_status)s, %(safety_rating)s, %(source)s, %(raw_id)s
    )
    ON CONFLICT (dot_number) DO UPDATE SET
        legal_name = EXCLUDED.legal_name,
        city = COALESCE(EXCLUDED.city, carriers.city),
        state = COALESCE(EXCLUDED.state, carriers.state),
        truck_count = GREATEST(EXCLUDED.truck_count, carriers.truck_count),
        driver_count = GREATEST(EXCLUDED.driver_count, carriers.driver_count),
        equipment_types = EXCLUDED.equipment_types,
        cargo_types = EXCLUDED.cargo_types,
        carrier_status = EXCLUDED.carrier_status,
        updated_at = CURRENT_TIMESTAMP;
    """

    total_cleaned = 0

    try:
        with conn.cursor() as read_cur:
            read_cur.execute("SELECT id, dataset_name, record_data FROM dataset_raw ORDER BY id;")
            batch = []

            while True:
                rows = read_cur.fetchmany(batch_size)
                if not rows:
                    break

                for row_id, ds_name, record_data in rows:
                    cleaned = clean_record(row_id, ds_name, record_data)
                    if cleaned:
                        # Wrap json fields in psycopg2 Json
                        cleaned["equipment_types"] = Json(cleaned["equipment_types"])
                        cleaned["cargo_types"] = Json(cleaned["cargo_types"])
                        batch.append(cleaned)

                if batch:
                    with conn.cursor() as write_cur:
                        from psycopg2.extras import execute_batch
                        execute_batch(write_cur, upsert_sql, batch)
                    conn.commit()
                    total_cleaned += len(batch)
                    print(f"  Cleaned and upserted {total_cleaned:,} carriers into 'carriers' table...")
                    batch = []

        print(f"✅ Finished! Total carriers standardized and active in database: {total_cleaned:,}")
    finally:
        conn.close()

if __name__ == "__main__":
    print("🧹 Cleaning & transforming raw Hugging Face records into structured carriers...")
    clean_and_transform_all()
