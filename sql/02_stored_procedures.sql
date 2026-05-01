-- ============================================================
-- Geocoding Data Pipeline & Address Normalization Platform
-- Stored Procedures: Spatial SQL operations & quality checks
-- ============================================================


-- ============================================================
-- FUNCTION: Standardize abbreviated street types
-- e.g. ST -> STREET, AVE -> AVENUE, BLVD -> BOULEVARD
-- ============================================================
CREATE OR REPLACE FUNCTION fn_standardize_street_type(raw_type VARCHAR)
RETURNS VARCHAR AS $$
DECLARE
    normalized VARCHAR;
BEGIN
    IF raw_type IS NULL THEN
        RETURN NULL;
    END IF;

    normalized := UPPER(TRIM(raw_type));

    RETURN CASE normalized
        WHEN 'ST'       THEN 'STREET'
        WHEN 'AVE'      THEN 'AVENUE'
        WHEN 'AV'       THEN 'AVENUE'
        WHEN 'BLVD'     THEN 'BOULEVARD'
        WHEN 'DR'       THEN 'DRIVE'
        WHEN 'RD'       THEN 'ROAD'
        WHEN 'LN'       THEN 'LANE'
        WHEN 'CT'       THEN 'COURT'
        WHEN 'PL'       THEN 'PLACE'
        WHEN 'TER'      THEN 'TERRACE'
        WHEN 'CIR'      THEN 'CIRCLE'
        WHEN 'PKWY'     THEN 'PARKWAY'
        WHEN 'HWY'      THEN 'HIGHWAY'
        WHEN 'FWY'      THEN 'FREEWAY'
        WHEN 'EXPY'     THEN 'EXPRESSWAY'
        WHEN 'LOOP'     THEN 'LOOP'
        WHEN 'WAY'      THEN 'WAY'
        WHEN 'PATH'     THEN 'PATH'
        WHEN 'PARK'     THEN 'PARK'
        ELSE normalized
    END;
END;
$$ LANGUAGE plpgsql IMMUTABLE;


-- ============================================================
-- FUNCTION: Standardize directional prefixes/suffixes
-- e.g. N -> NORTH, SW -> SOUTHWEST
-- ============================================================
CREATE OR REPLACE FUNCTION fn_standardize_direction(raw_dir VARCHAR)
RETURNS VARCHAR AS $$
DECLARE
    normalized VARCHAR;
BEGIN
    IF raw_dir IS NULL OR TRIM(raw_dir) = '' THEN
        RETURN NULL;
    END IF;

    normalized := UPPER(TRIM(raw_dir));

    RETURN CASE normalized
        WHEN 'N'    THEN 'NORTH'
        WHEN 'S'    THEN 'SOUTH'
        WHEN 'E'    THEN 'EAST'
        WHEN 'W'    THEN 'WEST'
        WHEN 'NE'   THEN 'NORTHEAST'
        WHEN 'NW'   THEN 'NORTHWEST'
        WHEN 'SE'   THEN 'SOUTHEAST'
        WHEN 'SW'   THEN 'SOUTHWEST'
        ELSE normalized
    END;
END;
$$ LANGUAGE plpgsql IMMUTABLE;


-- ============================================================
-- FUNCTION: Validate that coordinates fall within
--           a country's geographic boundary (PostGIS)
-- Returns TRUE if valid, FALSE otherwise
-- ============================================================
CREATE OR REPLACE FUNCTION fn_spatial_validate_coordinates(
    p_latitude      DECIMAL,
    p_longitude     DECIMAL,
    p_country_code  CHAR(2)
)
RETURNS BOOLEAN AS $$
DECLARE
    v_country_geom  GEOMETRY;
    v_point         GEOMETRY;
BEGIN
    -- Basic range sanity check first
    IF p_latitude NOT BETWEEN -90 AND 90 THEN
        RETURN FALSE;
    END IF;
    IF p_longitude NOT BETWEEN -180 AND 180 THEN
        RETURN FALSE;
    END IF;

    v_point := ST_SetSRID(ST_MakePoint(p_longitude, p_latitude), 4326);

    -- Fetch stored country boundary polygon
    SELECT geometry
    INTO   v_country_geom
    FROM   dim_country
    WHERE  country_code = UPPER(p_country_code);

    -- No boundary stored: fall back to range check only (already passed above)
    IF v_country_geom IS NULL THEN
        RETURN TRUE;
    END IF;

    RETURN COALESCE(ST_Within(v_point, v_country_geom), FALSE);
END;
$$ LANGUAGE plpgsql STABLE;


-- ============================================================
-- FUNCTION: Find all addresses within N metres of a point
-- Uses PostGIS geography cast for accurate metre-based distance
-- ============================================================
CREATE OR REPLACE FUNCTION fn_find_nearby_addresses(
    p_latitude   DECIMAL,
    p_longitude  DECIMAL,
    p_radius_m   INT DEFAULT 500
)
RETURNS TABLE (
    address_id      INT,
    full_address    VARCHAR,
    distance_m      DECIMAL,
    quality_score   DECIMAL,
    geocode_confidence DECIMAL
) AS $$
DECLARE
    v_point GEOMETRY;
BEGIN
    v_point := ST_SetSRID(ST_MakePoint(p_longitude, p_latitude), 4326);

    RETURN QUERY
    SELECT
        a.address_id,
        a.full_address,
        ROUND(
            ST_Distance(a.geometry::GEOGRAPHY, v_point::GEOGRAPHY)::DECIMAL, 2
        )                           AS distance_m,
        a.quality_score,
        a.geocode_confidence
    FROM fact_address a
    WHERE a.geometry IS NOT NULL
      AND ST_DWithin(a.geometry::GEOGRAPHY, v_point::GEOGRAPHY, p_radius_m)
    ORDER BY distance_m ASC;
END;
$$ LANGUAGE plpgsql STABLE;


-- ============================================================
-- PROCEDURE: Run all quality checks on addresses for a vendor
-- Inserts results into geocoding_quality_log and updates
-- quality_score on fact_address.
-- ============================================================
CREATE OR REPLACE PROCEDURE sp_run_quality_checks(p_vendor_id INT)
LANGUAGE plpgsql AS $$
DECLARE
    v_rec   RECORD;
    v_pass  BOOLEAN;
    v_total INT;
    v_ok    INT;
BEGIN
    FOR v_rec IN
        SELECT
            a.address_id,
            a.latitude,
            a.longitude,
            a.full_address,
            a.geocode_confidence,
            a.house_number,
            a.street_id,
            a.postal_code_id,
            a.match_type,
            c.country_code
        FROM  fact_address a
        LEFT  JOIN dim_postal_code  pc ON a.postal_code_id = pc.postal_code_id
        LEFT  JOIN dim_city         ci ON pc.city_id        = ci.city_id
        LEFT  JOIN dim_state        st ON ci.state_id       = st.state_id
        LEFT  JOIN dim_country       c ON st.country_id     = c.country_id
        WHERE a.vendor_id = p_vendor_id
          AND a.address_id NOT IN (
                  SELECT DISTINCT address_id FROM geocoding_quality_log
              )
    LOOP
        -- CHECK 1: Coordinates not null
        v_pass := (v_rec.latitude IS NOT NULL AND v_rec.longitude IS NOT NULL);
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'COORDINATES_PRESENT', v_pass,
                CASE WHEN NOT v_pass THEN 'Missing latitude or longitude' END);

        -- CHECK 2: Coordinate value range
        v_pass := (
            v_rec.latitude  BETWEEN -90  AND 90  AND
            v_rec.longitude BETWEEN -180 AND 180
        );
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'COORDINATE_RANGE', v_pass,
                CASE WHEN NOT v_pass
                     THEN 'lat=' || v_rec.latitude || ' lon=' || v_rec.longitude || ' out of range'
                END);

        -- CHECK 3: Spatial containment within country boundary
        IF v_rec.country_code IS NOT NULL AND v_rec.latitude IS NOT NULL
           AND v_rec.latitude BETWEEN -90 AND 90 THEN
            v_pass := fn_spatial_validate_coordinates(
                v_rec.latitude, v_rec.longitude, v_rec.country_code
            );
            INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
            VALUES (v_rec.address_id, 'SPATIAL_COUNTRY_BOUNDS', v_pass,
                    CASE WHEN NOT v_pass
                         THEN 'Coordinates fall outside ' || v_rec.country_code || ' boundary'
                    END);
        END IF;

        -- CHECK 4: Geocode confidence above threshold
        v_pass := (
            v_rec.geocode_confidence IS NOT NULL AND
            v_rec.geocode_confidence >= 0.70
        );
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'GEOCODE_CONFIDENCE', v_pass,
                CASE WHEN NOT v_pass
                     THEN 'Confidence ' || COALESCE(v_rec.geocode_confidence::TEXT,'NULL')
                          || ' is below 0.70 threshold'
                END);

        -- CHECK 5: House number present
        v_pass := (
            v_rec.house_number IS NOT NULL AND
            LENGTH(TRIM(v_rec.house_number)) > 0
        );
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'HOUSE_NUMBER_PRESENT', v_pass,
                CASE WHEN NOT v_pass THEN 'Missing house number' END);

        -- CHECK 6: Street dimension linkage
        v_pass := (v_rec.street_id IS NOT NULL);
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'STREET_LINKED', v_pass,
                CASE WHEN NOT v_pass THEN 'No matching street record in dim_street' END);

        -- CHECK 7: Postal code linkage
        v_pass := (v_rec.postal_code_id IS NOT NULL);
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'POSTAL_CODE_LINKED', v_pass,
                CASE WHEN NOT v_pass THEN 'No matching postal code in dim_postal_code' END);

        -- CHECK 8: Match type is not FAILED
        v_pass := (v_rec.match_type IS NULL OR v_rec.match_type != 'FAILED');
        INSERT INTO geocoding_quality_log (address_id, check_type, passed, error_message)
        VALUES (v_rec.address_id, 'MATCH_TYPE_VALID', v_pass,
                CASE WHEN NOT v_pass THEN 'Vendor reported match_type=FAILED' END);

        -- Compute and persist quality score (% of checks passed)
        SELECT
            COUNT(*),
            SUM(CASE WHEN passed THEN 1 ELSE 0 END)
        INTO v_total, v_ok
        FROM geocoding_quality_log
        WHERE address_id = v_rec.address_id;

        UPDATE fact_address
        SET    quality_score = ROUND(100.0 * v_ok / NULLIF(v_total, 0), 2)
        WHERE  address_id = v_rec.address_id;

    END LOOP;

    RAISE NOTICE 'Quality checks complete for vendor_id=%', p_vendor_id;
END;
$$;


-- ============================================================
-- FUNCTION: Return geocoding match rate summary per vendor
-- ============================================================
CREATE OR REPLACE FUNCTION fn_calculate_geocode_match_rate(p_vendor_id INT)
RETURNS TABLE (
    vendor_name         VARCHAR,
    total_addresses     BIGINT,
    high_confidence     BIGINT,
    match_rate_pct      DECIMAL,
    avg_quality_score   DECIMAL,
    failed_checks_total BIGINT
) AS $$
BEGIN
    RETURN QUERY
    SELECT
        v.vendor_name,
        COUNT(a.address_id)                                                     AS total_addresses,
        COUNT(a.address_id) FILTER (WHERE a.geocode_confidence >= 0.70)         AS high_confidence,
        ROUND(
            100.0 * COUNT(a.address_id) FILTER (WHERE a.geocode_confidence >= 0.70)
            / NULLIF(COUNT(a.address_id), 0),
        2)                                                                      AS match_rate_pct,
        ROUND(AVG(a.quality_score), 2)                                          AS avg_quality_score,
        COUNT(ql.log_id) FILTER (WHERE NOT ql.passed)                           AS failed_checks_total
    FROM   fact_address         a
    JOIN   dim_vendor           v  ON a.vendor_id   = v.vendor_id
    LEFT   JOIN geocoding_quality_log ql ON a.address_id = ql.address_id
    WHERE  a.vendor_id = p_vendor_id
    GROUP  BY v.vendor_name;
END;
$$ LANGUAGE plpgsql STABLE;


-- ============================================================
-- VIEW: Failed addresses with error reasons (analyst-friendly)
-- ============================================================
CREATE OR REPLACE VIEW vw_failed_addresses AS
SELECT
    a.address_id,
    a.full_address,
    a.geocode_confidence,
    a.match_type,
    a.quality_score,
    v.vendor_name,
    STRING_AGG(ql.error_message, ' | ' ORDER BY ql.check_type) AS failure_reasons,
    COUNT(*) FILTER (WHERE NOT ql.passed)                       AS failed_check_count
FROM  fact_address         a
JOIN  dim_vendor           v  ON a.vendor_id   = v.vendor_id
JOIN  geocoding_quality_log ql ON a.address_id = ql.address_id
WHERE NOT ql.passed
GROUP BY a.address_id, a.full_address, a.geocode_confidence,
         a.match_type, a.quality_score, v.vendor_name;
