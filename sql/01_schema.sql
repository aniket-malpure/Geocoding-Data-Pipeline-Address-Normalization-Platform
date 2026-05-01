-- ============================================================
-- Geocoding Data Pipeline & Address Normalization Platform
-- Schema: Normalized relational model (3NF)
-- Requires: PostgreSQL 13+ with PostGIS extension
-- ============================================================

CREATE EXTENSION IF NOT EXISTS postgis;

-- ============================================================
-- DIMENSION: Data vendors (Here, TomTom, OpenStreetMap, Tiger)
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_vendor (
    vendor_id       SERIAL          PRIMARY KEY,
    vendor_name     VARCHAR(100)    NOT NULL,
    feed_type       VARCHAR(50)     NOT NULL,
    feed_version    VARCHAR(50),
    loaded_at       TIMESTAMP       DEFAULT NOW(),
    CONSTRAINT uq_vendor_feed UNIQUE (vendor_name, feed_version)
);

-- ============================================================
-- DIMENSION: Countries (ISO 3166-1)
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_country (
    country_id      SERIAL          PRIMARY KEY,
    country_code    CHAR(2)         NOT NULL UNIQUE,
    country_code3   CHAR(3),
    country_name    VARCHAR(100)    NOT NULL,
    geometry        GEOMETRY(MULTIPOLYGON, 4326)
);

-- ============================================================
-- DIMENSION: States / Provinces
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_state (
    state_id        SERIAL          PRIMARY KEY,
    country_id      INT             NOT NULL REFERENCES dim_country(country_id),
    state_code      VARCHAR(10)     NOT NULL,
    state_name      VARCHAR(100),
    geometry        GEOMETRY(MULTIPOLYGON, 4326),
    CONSTRAINT uq_state UNIQUE (country_id, state_code)
);

-- ============================================================
-- DIMENSION: Cities
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_city (
    city_id         SERIAL          PRIMARY KEY,
    state_id        INT             NOT NULL REFERENCES dim_state(state_id),
    city_name       VARCHAR(100)    NOT NULL,
    geometry        GEOMETRY(POINT, 4326),
    CONSTRAINT uq_city UNIQUE (state_id, city_name)
);

-- ============================================================
-- DIMENSION: Postal codes
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_postal_code (
    postal_code_id  SERIAL          PRIMARY KEY,
    city_id         INT             NOT NULL REFERENCES dim_city(city_id),
    postal_code     VARCHAR(20)     NOT NULL,
    centroid        GEOMETRY(POINT, 4326),
    geometry        GEOMETRY(MULTIPOLYGON, 4326),
    CONSTRAINT uq_postal_code UNIQUE (city_id, postal_code)
);

-- ============================================================
-- DIMENSION: Streets (standardized, normalized names)
-- ============================================================
CREATE TABLE IF NOT EXISTS dim_street (
    street_id           SERIAL          PRIMARY KEY,
    city_id             INT             NOT NULL REFERENCES dim_city(city_id),
    street_name         VARCHAR(200)    NOT NULL,
    street_type         VARCHAR(50),        -- STREET, AVENUE, BOULEVARD ...
    direction_prefix    VARCHAR(10),        -- N, S, E, W, NE, NW ...
    direction_suffix    VARCHAR(10),
    full_street_name    VARCHAR(300)    NOT NULL,
    geometry            GEOMETRY(MULTILINESTRING, 4326),
    CONSTRAINT uq_street UNIQUE (city_id, full_street_name)
);

-- ============================================================
-- FACT: Individual geocoded address points
-- ============================================================
CREATE TABLE IF NOT EXISTS fact_address (
    address_id          SERIAL          PRIMARY KEY,
    street_id           INT             REFERENCES dim_street(street_id),
    postal_code_id      INT             REFERENCES dim_postal_code(postal_code_id),
    vendor_id           INT             NOT NULL REFERENCES dim_vendor(vendor_id),
    house_number        VARCHAR(20),
    unit                VARCHAR(50),
    full_address        VARCHAR(500)    NOT NULL,
    latitude            DECIMAL(10, 8),
    longitude           DECIMAL(11, 8),
    geometry            GEOMETRY(POINT, 4326),   -- spatial index applied below
    geocode_confidence  DECIMAL(5, 4),           -- 0.0000 to 1.0000
    match_type          VARCHAR(50),             -- EXACT | INTERPOLATED | CENTROID | FAILED
    quality_score       DECIMAL(5, 2),           -- populated by sp_run_quality_checks
    source_row_id       VARCHAR(100),            -- original row ID in vendor feed
    loaded_at           TIMESTAMP       DEFAULT NOW(),
    is_valid            BOOLEAN         DEFAULT TRUE
);

-- ============================================================
-- LOG: Per-address quality check results
-- ============================================================
CREATE TABLE IF NOT EXISTS geocoding_quality_log (
    log_id          SERIAL          PRIMARY KEY,
    address_id      INT             NOT NULL REFERENCES fact_address(address_id),
    check_type      VARCHAR(100)    NOT NULL,
    passed          BOOLEAN         NOT NULL,
    error_message   TEXT,
    checked_at      TIMESTAMP       DEFAULT NOW()
);

-- ============================================================
-- LOG: ETL pipeline run audit trail
-- ============================================================
CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id              SERIAL          PRIMARY KEY,
    vendor_id           INT             REFERENCES dim_vendor(vendor_id),
    source_file         VARCHAR(500),
    rows_ingested       INT             DEFAULT 0,
    rows_passed         INT             DEFAULT 0,
    rows_failed         INT             DEFAULT 0,
    match_rate          DECIMAL(5, 4),
    run_started_at      TIMESTAMP       DEFAULT NOW(),
    run_completed_at    TIMESTAMP,
    status              VARCHAR(20)     DEFAULT 'RUNNING'  -- RUNNING | SUCCESS | FAILED
);

-- ============================================================
-- INDEXES
-- ============================================================
CREATE INDEX IF NOT EXISTS idx_fact_address_geometry
    ON fact_address USING GIST(geometry);

CREATE INDEX IF NOT EXISTS idx_fact_address_postal_code
    ON fact_address(postal_code_id);

CREATE INDEX IF NOT EXISTS idx_fact_address_street
    ON fact_address(street_id);

CREATE INDEX IF NOT EXISTS idx_fact_address_vendor
    ON fact_address(vendor_id);

CREATE INDEX IF NOT EXISTS idx_fact_address_confidence
    ON fact_address(geocode_confidence);

CREATE INDEX IF NOT EXISTS idx_dim_street_city
    ON dim_street(city_id);

CREATE INDEX IF NOT EXISTS idx_dim_postal_code_city
    ON dim_postal_code(city_id);

CREATE INDEX IF NOT EXISTS idx_quality_log_address
    ON geocoding_quality_log(address_id);

CREATE INDEX IF NOT EXISTS idx_quality_log_check_type
    ON geocoding_quality_log(check_type, passed);
