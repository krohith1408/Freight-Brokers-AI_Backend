-- ============================================================================
-- Enterprise Normalized PostgreSQL Schema (3NF)
-- Ideal for Brokerages managing Repeat Customers & Saved Facilities
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Customers Table (Repeat customer profiles)
CREATE TABLE IF NOT EXISTS customers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_name VARCHAR(255) NOT NULL,
    phone_number VARCHAR(50),
    email VARCHAR(255) UNIQUE,
    company_name VARCHAR(255),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone_number);
CREATE INDEX IF NOT EXISTS idx_customers_name ON customers(customer_name);

-- 2. Locations / Facilities Table (Shipper & Consignee addresses)
CREATE TABLE IF NOT EXISTS locations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    facility_name VARCHAR(255),
    street_address TEXT NOT NULL,
    city VARCHAR(100) NOT NULL,
    state VARCHAR(50) NOT NULL,
    postal_code VARCHAR(20) NOT NULL,
    country VARCHAR(10) DEFAULT 'US',
    contact_phone VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_locations_city_state ON locations(city, state);
CREATE INDEX IF NOT EXISTS idx_locations_postal_code ON locations(postal_code);

-- 3. Normalized RFQs Table
CREATE TABLE IF NOT EXISTS rfq_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID REFERENCES rfq_documents(id) ON DELETE SET NULL,
    customer_id UUID REFERENCES customers(id) ON DELETE RESTRICT,
    
    -- Foreign Keys to Locations
    origin_location_id UUID REFERENCES locations(id) ON DELETE RESTRICT,
    destination_location_id UUID REFERENCES locations(id) ON DELETE RESTRICT,

    -- Item Transport & Cargo Details
    item_transport VARCHAR(255) NOT NULL, -- Commodity description
    equipment_type VARCHAR(100),          -- Dry Van, Reefer, Flatbed
    weight_lbs NUMERIC(10, 2) NOT NULL,
    pallet_count INT,
    special_requirements JSONB DEFAULT '[]'::jsonb,

    -- Dates
    pickup_date DATE NOT NULL,
    delivery_date DATE,
    pickup_time_window VARCHAR(100),
    delivery_time_window VARCHAR(100),

    -- AI Traceability
    missing_fields JSONB DEFAULT '[]'::jsonb,
    evidence_map JSONB DEFAULT '{}'::jsonb,
    raw_text TEXT,

    -- Quote & Status
    status VARCHAR(50) DEFAULT 'PENDING_REVIEW',
    draft_quote_amount NUMERIC(10, 2),
    quote_currency CHAR(3) DEFAULT 'USD',
    broker_notes TEXT,

    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_rfq_requests_status ON rfq_requests(status);
CREATE INDEX IF NOT EXISTS idx_rfq_requests_dates ON rfq_requests(pickup_date, delivery_date);
