# Geocoding Data Pipeline & Address Normalization Platform

An end-to-end Python/SQL pipeline that ingests raw address flat files
from commercial and open-source data vendors (Here, TomTom,
OpenStreetMap, Tiger/Line), transforms them into a normalized relational
schema, runs spatial SQL quality checks via PostgreSQL stored procedures,
and produces geocoding match rate reports.

---

## Architecture

```
Vendor CSV Feed
     │
     ▼
FlatFileParser          ← ingestion/flat_file_parser.py
  (multi-vendor col mapping, chunked reads)
     │
     ▼
AddressValidator        ← validation/address_validator.py
  (data spec enforcement, pre-load rejection)
     │
     ▼
AddressNormalizer       ← transformation/normalizer.py
  (flat → dim_country / dim_state / dim_city /
           dim_postal_code / dim_street / fact_address)
     │
     ▼
DatabaseLoader          ← loading/db_loader.py
  (upsert dimensions, insert facts, FK resolution)
     │
     ▼
PostgreSQL + PostGIS
  sp_run_quality_checks()  ← sql/02_stored_procedures.sql
  fn_calculate_geocode_match_rate()
  fn_find_nearby_addresses()   (spatial proximity)
  fn_spatial_validate_coordinates()
```

---

## Database Schema (Normalized — 3NF)

```
dim_vendor
dim_country ──► dim_state ──► dim_city ──► dim_postal_code
                                     └───► dim_street
                                                │
                                           fact_address ──► geocoding_quality_log
                                                │
                                           etl_run_log
```

---

## Stored Procedures

| Name | Purpose |
|---|---|
| `sp_run_quality_checks(vendor_id)` | Runs 8 checks per address; writes to `geocoding_quality_log`; updates `quality_score` |
| `fn_calculate_geocode_match_rate(vendor_id)` | Returns match rate, avg quality score, fail counts |
| `fn_find_nearby_addresses(lat, lon, radius_m)` | PostGIS spatial proximity search |
| `fn_spatial_validate_coordinates(lat, lon, country)` | Validates point falls within country boundary |
| `fn_standardize_street_type(raw)` | ST→STREET, AVE→AVENUE, etc. |
| `fn_standardize_direction(raw)` | N→NORTH, SW→SOUTHWEST, etc. |

---

## Setup

### Prerequisites

- Python 3.11+
- PostgreSQL 13+ with PostGIS extension
- `pip install -r requirements.txt`

### Database Initialization

```bash
psql -U postgres -d geocoding_db -f sql/01_schema.sql
psql -U postgres -d geocoding_db -f sql/02_stored_procedures.sql
```

### Configuration

Edit `config/config.yaml`. Set the database password via environment variable:

```bash
export DB_PASSWORD=your_password
```

---

## Running the Pipeline

```bash
# Full pipeline run
python run.py

# Dry run (no DB writes — for testing ingestion and validation)
python run.py --dry-run

# Custom config
python run.py --config config/config.yaml

# Run test suite
python run.py --test
# or directly:
pytest tests/ -v
```

---

## Adding a New Vendor

1. Add a column mapping entry in `src/ingestion/flat_file_parser.py` → `VENDOR_COLUMN_MAPS`
2. Update `config/config.yaml` → `vendor.name`
3. Drop vendor CSV files into the `data/` directory
4. Run the pipeline

---

## Querying Results

```sql
-- Match rate report for vendor 1
SELECT * FROM fn_calculate_geocode_match_rate(1);

-- Addresses within 200m of a point
SELECT * FROM fn_find_nearby_addresses(41.88, -87.62, 200);

-- All failed addresses with reasons
SELECT * FROM vw_failed_addresses ORDER BY failed_check_count DESC;

-- ETL audit trail
SELECT * FROM etl_run_log ORDER BY run_started_at DESC;
```

---

## Project Structure

```
geocoding-pipeline/
├── config/
│   └── config.yaml                  # DB, vendor, validation settings
├── data/
│   └── sample_vendor_feed.csv       # Sample HERE address feed (20 rows)
├── sql/
│   ├── 01_schema.sql                # Normalized PostgreSQL schema + indexes
│   └── 02_stored_procedures.sql     # Spatial SQL functions & quality checks
├── src/
│   ├── ingestion/
│   │   └── flat_file_parser.py      # Multi-vendor CSV parser
│   ├── transformation/
│   │   └── normalizer.py            # Flat → normalized transformation
│   ├── validation/
│   │   └── address_validator.py     # Data spec enforcement
│   ├── loading/
│   │   └── db_loader.py             # PostgreSQL upsert + FK resolution
│   └── pipeline.py                  # Orchestrator
├── tests/
│   ├── test_normalizer.py           # 20 unit tests for normalizer
│   └── test_validator.py            # 16 unit tests for validator
├── run.py                           # CLI entry point
└── requirements.txt
```
