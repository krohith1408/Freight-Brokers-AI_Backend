-- ============================================================================
-- Master Data Schema: Freight Lane Intelligence & Cost Engine
-- Table: master_data
-- Stores end-to-end calculated lane costs: ZIP coords, road distance,
-- elevation climb, diesel prices, equipment penalties, and broker margins.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ============================================================================
-- 1. Master Data Table (Freight Costs & Lane Benchmarks)
-- ============================================================================
CREATE TABLE IF NOT EXISTS master_data (
    id BIGSERIAL PRIMARY KEY,
    
    -- Origin & Destination Lane
    origin_zip VARCHAR(10) NOT NULL,
    destination_zip VARCHAR(10) NOT NULL,
    origin_lat NUMERIC(9,6),
    origin_lon NUMERIC(9,6),
    destination_lat NUMERIC(9,6),
    destination_lon NUMERIC(9,6),
    origin_city VARCHAR(100),
    origin_state VARCHAR(10),
    destination_city VARCHAR(100),
    destination_state VARCHAR(10),

    -- Road Transit & Terrain Metrics
    miles NUMERIC(10,2) NOT NULL,
    hours NUMERIC(10,2) NOT NULL,
    total_climb_ft NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    climb_per_100mi NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    
    -- Fuel Economics
    diesel_per_gal NUMERIC(6,3) NOT NULL,
    base_mpg NUMERIC(5,2) NOT NULL DEFAULT 6.50,
    effective_mpg NUMERIC(5,2) NOT NULL,
    fuel_gallons NUMERIC(10,2) NOT NULL,
    fuel_cost NUMERIC(10,2) NOT NULL,
    
    -- Operating Cost Breakdown (ATRI / Operational Expenses)
    driver_cost_per_mile NUMERIC(6,2) NOT NULL DEFAULT 0.0,
    driver_cost_total NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    other_cost_per_mile NUMERIC(6,2) NOT NULL DEFAULT 0.0,
    other_cost_total NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    tolls NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    carrier_cost_est NUMERIC(10,2) NOT NULL,
    
    -- Broker Margins & Customer Pricing
    margin_pct NUMERIC(5,4) NOT NULL DEFAULT 0.1200,
    margin_amount NUMERIC(10,2) NOT NULL DEFAULT 0.0,
    customer_price_est NUMERIC(10,2) NOT NULL,
    rate_per_mile NUMERIC(6,2) NOT NULL,

    -- Detailed Geometry & Audit Trail
    route_points JSONB DEFAULT '[]'::jsonb,       -- Sampled GPS waypoints [(lat, lon), ...]
    assumptions JSONB NOT NULL DEFAULT '{}'::jsonb, -- Exact parameters used for calculation
    raw_metadata JSONB DEFAULT '{}'::jsonb,      -- Raw provider responses (OSRM, EIA, Topo)
    sources TEXT NOT NULL DEFAULT 'Census Gazetteer, OSRM/OSM, OpenTopoData NED, EIA',

    -- Status & Audit Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    -- Unique constraint for lane caching & upsert
    CONSTRAINT uq_master_data_lane UNIQUE (origin_zip, destination_zip)
);

-- Indexes for ultra-fast lane lookups & filtering
CREATE INDEX IF NOT EXISTS idx_master_data_origin ON master_data(origin_zip);
CREATE INDEX IF NOT EXISTS idx_master_data_dest ON master_data(destination_zip);
CREATE INDEX IF NOT EXISTS idx_master_data_lane ON master_data(origin_zip, destination_zip);
CREATE INDEX IF NOT EXISTS idx_master_data_created ON master_data(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_master_data_assumptions ON master_data USING GIN (assumptions);
