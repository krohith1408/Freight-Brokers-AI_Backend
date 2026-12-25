-- ============================================================================
-- PostgreSQL Database Schema: Freight Brokers AI - Customer RFQ Platform
-- Supports: UUID Primary Keys, Full Addresses, Dates, Evidence Mapping (JSONB)
-- ============================================================================

-- 1. Enable pgcrypto extension for automatic UUID generation (gen_random_uuid())
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 2. Enumerated types for strict status and workflow control
DO $$ BEGIN
    CREATE TYPE rfq_status_enum AS ENUM (
        'PENDING_REVIEW', 
        'UNDER_PRICING', 
        'QUOTED', 
        'APPROVED', 
        'REJECTED', 
        'EXPIRED'
    );
EXCEPTION
    WHEN duplicate_object THEN null;
END $$;

DO $$ BEGIN
    CREATE TYPE rfq_source_enum AS ENUM (
        'MANUAL_UPLOAD', 
        'SHARED_INBOX_GMAIL', 
        'SHARED_INBOX_OUTLOOK', 
        'API_SUBMISSION', 
        'WEB_PORTAL'
    );
EXCEPTION
    WHEN duplicate_object THEN null;
END $$;

-- ============================================================================
-- Table 1: rfq_documents
-- Stores metadata of the original uploaded file (EML, MSG, PDF, Images)
-- ============================================================================
CREATE TABLE IF NOT EXISTS rfq_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    original_filename VARCHAR(255) NOT NULL,
    stored_path VARCHAR(512) NOT NULL,
    file_size_bytes BIGINT NOT NULL CHECK (file_size_bytes > 0),
    mime_type VARCHAR(100),
    file_hash_sha256 CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_rfq_documents_hash ON rfq_documents(file_hash_sha256);
CREATE INDEX IF NOT EXISTS idx_rfq_documents_created_at ON rfq_documents(created_at DESC);


-- ============================================================================
-- Table 2: rfq_records (Primary Freight RFQ Table)
-- Captures: Customer Name, Phone Number, Item Transport, Weight, 
--           Pickup Date, Delivery Date, Location From Address, Location To Address
-- ============================================================================
CREATE TABLE IF NOT EXISTS rfq_records (
    -- Unique Identifier
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID REFERENCES rfq_documents(id) ON DELETE SET NULL,

    -- Source & Classification
    source_type VARCHAR(50) NOT NULL DEFAULT 'MANUAL_UPLOAD',
    is_rfq BOOLEAN NOT NULL DEFAULT TRUE,
    rfq_classification VARCHAR(100) NOT NULL DEFAULT 'SPOT_QUOTE',
    confidence_score NUMERIC(4, 3) NOT NULL DEFAULT 1.000,

    -- 1. Customer Information
    customer_name VARCHAR(255),
    phone_number VARCHAR(50),
    customer_phone VARCHAR(50),
    customer_email VARCHAR(255),
    customer_company VARCHAR(255),

    -- 2. Item Transport (Cargo & Equipment)
    item_transport VARCHAR(255),          -- e.g. "Frozen Food Pallets", "Auto Parts"
    commodity VARCHAR(255),
    equipment_type VARCHAR(100),          -- e.g. "53' Dry Van", "Reefer", "Flatbed"
    weight_lbs NUMERIC(10, 2),
    weight NUMERIC(10, 2),
    pallet_count INT,
    dimensions VARCHAR(100),
    special_requirements JSONB NOT NULL DEFAULT '[]'::jsonb,

    -- 3. Location From Address (Origin / Pickup)
    from_address TEXT,                    -- Full street address or warehouse name
    origin_city VARCHAR(100),
    origin_state VARCHAR(50),             -- e.g. "IL"
    origin_zip VARCHAR(20),               -- e.g. "60632"
    origin_raw VARCHAR(255),

    -- 4. Location To Address (Destination / Delivery)
    to_address TEXT,                      -- Full street address or warehouse name
    destination_city VARCHAR(100),
    destination_state VARCHAR(50),        -- e.g. "TX"
    destination_zip VARCHAR(20),          -- e.g. "75236"
    destination_raw VARCHAR(255),

    -- 5. Dates & Schedules
    pickup_date VARCHAR(50),              -- e.g. "November 24, 2026" or "2026-11-24"
    pickup_time_window VARCHAR(100),
    delivery_date VARCHAR(50),            -- e.g. "November 26, 2026" or "2026-11-26"
    delivery_time_window VARCHAR(100),

    -- 6. AI Verification & Transparency (Audit Trail)
    missing_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
    evidence_map JSONB NOT NULL DEFAULT '{}'::jsonb,
    raw_text TEXT,

    -- 7. Broker Quoting & Workflow
    status VARCHAR(50) NOT NULL DEFAULT 'PENDING_REVIEW',
    draft_quote_amount NUMERIC(10, 2),
    final_quote_amount NUMERIC(10, 2),
    quote_currency CHAR(3) NOT NULL DEFAULT 'USD',
    broker_notes TEXT,

    -- Audit Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Alias view so both customer_rfqs and rfq_records work seamlessly
CREATE OR REPLACE VIEW customer_rfqs AS SELECT * FROM rfq_records;

-- ============================================================================
-- Performance Indexes for High-Speed Lookups
-- ============================================================================
-- 1. Lookups by Customer Info
CREATE INDEX IF NOT EXISTS idx_rfq_records_customer_name ON rfq_records(customer_name);
CREATE INDEX IF NOT EXISTS idx_rfq_records_phone_number ON rfq_records(phone_number);
CREATE INDEX IF NOT EXISTS idx_rfq_records_customer_email ON rfq_records(customer_email);

-- 2. Lookups by Origin & Destination
CREATE INDEX IF NOT EXISTS idx_rfq_records_origin_lane ON rfq_records(origin_city, origin_state);
CREATE INDEX IF NOT EXISTS idx_rfq_records_destination_lane ON rfq_records(destination_city, destination_state);

-- 3. Schedules & Dates
CREATE INDEX IF NOT EXISTS idx_rfq_records_pickup_date ON rfq_records(pickup_date);
CREATE INDEX IF NOT EXISTS idx_rfq_records_delivery_date ON rfq_records(delivery_date);

-- 4. Workflow & Review Queue Indexes
CREATE INDEX IF NOT EXISTS idx_rfq_records_status_created ON rfq_records(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rfq_records_document_id ON rfq_records(document_id);

-- 5. GIN Indexes for Fast JSONB Search (Evidence Map & Missing Fields)
CREATE INDEX IF NOT EXISTS idx_rfq_records_missing_fields_gin ON rfq_records USING GIN (missing_fields);
CREATE INDEX IF NOT EXISTS idx_rfq_records_evidence_map_gin ON rfq_records USING GIN (evidence_map);

-- ============================================================================
-- Trigger: Automatic updated_at timestamp refresher
-- ============================================================================
CREATE OR REPLACE FUNCTION update_timestamp_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_rfq_records_updated_at ON rfq_records;
CREATE TRIGGER trg_rfq_records_updated_at
BEFORE UPDATE ON rfq_records
FOR EACH ROW
EXECUTE FUNCTION update_timestamp_column();
