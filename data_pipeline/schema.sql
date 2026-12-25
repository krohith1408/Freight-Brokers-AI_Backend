-- ============================================================================
-- Data Pipeline Schema: Hugging Face Carrier & Freight Datasets
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ============================================================================
-- 1. Raw Staging Table (Raw JSONB Staging Area)
-- Holds unmodified records directly from Hugging Face datasets.
-- ============================================================================
CREATE TABLE IF NOT EXISTS dataset_raw (
    id BIGSERIAL PRIMARY KEY,
    dataset_name VARCHAR(150) NOT NULL,
    record_hash CHAR(64) UNIQUE,                     -- SHA-256 to prevent duplicate raw ingestion
    record_data JSONB NOT NULL,                      -- Full raw Hugging Face payload
    imported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_dataset_raw_name ON dataset_raw(dataset_name);
CREATE INDEX IF NOT EXISTS idx_dataset_raw_imported_at ON dataset_raw(imported_at DESC);
CREATE INDEX IF NOT EXISTS idx_dataset_raw_gin ON dataset_raw USING GIN (record_data);


-- ============================================================================
-- 2. Structured Motor Carriers Table
-- Standardized carrier records for matching, dispatch, and rating.
-- ============================================================================
CREATE TABLE IF NOT EXISTS carriers (
    id BIGSERIAL PRIMARY KEY,
    dot_number VARCHAR(30) UNIQUE NOT NULL,          -- US DOT Number (Unique identifier)
    mc_number VARCHAR(30),                           -- MC / FF / MX Number
    legal_name TEXT NOT NULL,                        -- Operating carrier name
    dba_name TEXT,                                   -- "Doing Business As" name
    
    -- Location & Contact
    physical_address TEXT,
    city VARCHAR(100),
    state VARCHAR(50),                               -- 2-letter state code e.g. "TX"
    postal_code VARCHAR(20),
    country VARCHAR(10) DEFAULT 'US',
    phone VARCHAR(50),
    email VARCHAR(255),
    
    -- Fleet & Driver Capacity
    truck_count INT DEFAULT 0 CHECK (truck_count >= 0),
    driver_count INT DEFAULT 0 CHECK (driver_count >= 0),
    power_units INT DEFAULT 0,
    trailers_count INT DEFAULT 0,
    
    -- Cargo & Equipment Capabilities
    equipment_types JSONB NOT NULL DEFAULT '[]'::jsonb, -- e.g. ["Dry Van", "Reefer", "Flatbed"]
    cargo_types JSONB NOT NULL DEFAULT '[]'::jsonb,     -- e.g. ["General Freight", "Refrigerated Food"]
    hazardous_materials BOOLEAN DEFAULT FALSE,
    
    -- Safety, Authority & Status
    carrier_status VARCHAR(50) DEFAULT 'ACTIVE',       -- ACTIVE, INACTIVE, OUT_OF_SERVICE
    operating_status VARCHAR(100),
    safety_rating VARCHAR(50),                         -- SATISFACTORY, CONDITIONAL, UNSATISFACTORY, NONE
    safety_rating_date DATE,
    
    -- Source Metadata
    source VARCHAR(100) DEFAULT 'HuggingFace:CyberMax-tools/haulroll-new-motor-carriers',
    raw_id BIGINT REFERENCES dataset_raw(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ============================================================================
-- Indexes for Sub-Millisecond AI Carrier Matching
-- ============================================================================
CREATE INDEX IF NOT EXISTS idx_carriers_dot ON carriers(dot_number);
CREATE INDEX IF NOT EXISTS idx_carriers_state_status ON carriers(state, carrier_status);
CREATE INDEX IF NOT EXISTS idx_carriers_city_state ON carriers(city, state);
CREATE INDEX IF NOT EXISTS idx_carriers_equipment_gin ON carriers USING GIN (equipment_types);
CREATE INDEX IF NOT EXISTS idx_carriers_cargo_gin ON carriers USING GIN (cargo_types);
CREATE INDEX IF NOT EXISTS idx_carriers_truck_count ON carriers(truck_count DESC);
