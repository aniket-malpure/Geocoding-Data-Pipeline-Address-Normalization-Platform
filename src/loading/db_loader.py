"""
loading/db_loader.py
---------------------
Loads normalized address data into PostgreSQL (star schema).

Strategy:
  - Dimensions (country, state, city, postal_code, street) are upserted
    so re-runs are idempotent.
  - fact_address rows are inserted with FK IDs resolved from dimensions.
  - ETL run audit trail written to etl_run_log.
  - sp_run_quality_checks is called post-load to score new records.
"""

import logging
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)


class DatabaseLoader:
    """
    Handles all database write operations for the geocoding pipeline.

    Parameters
    ----------
    config : dict
        Parsed config.yaml.
    """

    def __init__(self, config: dict):
        db_cfg = config["database"]
        import os
        password = os.environ.get("DB_PASSWORD", db_cfg.get("password", ""))

        self._dsn = (
            f"host={db_cfg['host']} "
            f"port={db_cfg['port']} "
            f"dbname={db_cfg['name']} "
            f"user={db_cfg['user']} "
            f"password={password}"
        )
        self._pool_size = db_cfg.get("pool_size", 5)

    # ------------------------------------------------------------------
    # Connection context manager
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self):
        conn = psycopg2.connect(self._dsn)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Public: orchestrate full load
    # ------------------------------------------------------------------

    def load(
        self,
        normalized: dict[str, pd.DataFrame],
        vendor_id: int,
        source_file: str,
        run_id: int,
    ) -> dict[str, int]:
        """
        Load all normalized tables in dependency order.

        Returns
        -------
        dict  { 'rows_loaded': int, 'rows_failed': int }
        """
        with self._connect() as conn:
            country_ids     = self._upsert_countries(conn, normalized["countries"])
            state_ids       = self._upsert_states(conn, normalized["states"], country_ids)
            city_ids        = self._upsert_cities(conn, normalized["cities"], state_ids)
            postal_ids      = self._upsert_postal_codes(conn, normalized["postal_codes"], city_ids)
            street_ids      = self._upsert_streets(conn, normalized["streets"], city_ids)
            loaded, failed  = self._insert_addresses(
                conn, normalized["addresses"],
                vendor_id, street_ids, postal_ids
            )
            self._finalize_run(conn, run_id, loaded, failed)

        # Post-load: run SQL quality checks stored procedure
        self._run_quality_checks(vendor_id)

        return {"rows_loaded": loaded, "rows_failed": failed}

    # ------------------------------------------------------------------
    # Vendor registration
    # ------------------------------------------------------------------

    def get_or_create_vendor(self, config: dict) -> int:
        """Register vendor in dim_vendor and return vendor_id."""
        v = config["vendor"]
        sql = """
            INSERT INTO dim_vendor (vendor_name, feed_type, feed_version)
            VALUES (%s, %s, %s)
            ON CONFLICT ON CONSTRAINT uq_vendor_feed DO UPDATE
                SET feed_type = EXCLUDED.feed_type
            RETURNING vendor_id;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (v["name"], v["feed_type"], v["feed_version"]))
                return cur.fetchone()[0]

    def create_run(self, vendor_id: int, source_file: str) -> int:
        """Insert an etl_run_log record and return run_id."""
        sql = """
            INSERT INTO etl_run_log (vendor_id, source_file, status)
            VALUES (%s, %s, 'RUNNING')
            RETURNING run_id;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (vendor_id, source_file))
                return cur.fetchone()[0]

    # ------------------------------------------------------------------
    # Dimension upserts
    # ------------------------------------------------------------------

    def _upsert_countries(
        self, conn, df: pd.DataFrame
    ) -> dict[str, int]:
        """Upsert dim_country rows. Returns {country_code -> country_id}."""
        if df.empty:
            return {}

        sql = """
            INSERT INTO dim_country (country_code, country_name)
            VALUES (%s, %s)
            ON CONFLICT (country_code) DO NOTHING
            RETURNING country_code, country_id;
        """
        ids: dict[str, int] = {}
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                code = row["country_code"]
                cur.execute(sql, (code, code))   # country_name defaults to code if unknown
                result = cur.fetchone()
                if result:
                    ids[result[0]] = result[1]

            # Fetch IDs for pre-existing rows
            codes = tuple(df["country_code"].dropna().unique())
            cur.execute(
                "SELECT country_code, country_id FROM dim_country WHERE country_code IN %s",
                (codes,)
            )
            for code, cid in cur.fetchall():
                ids[code] = cid

        logger.debug("Country upsert: %d countries resolved", len(ids))
        return ids

    def _upsert_states(
        self, conn, df: pd.DataFrame, country_ids: dict
    ) -> dict[tuple, int]:
        """Returns {(country_code, state_code) -> state_id}."""
        if df.empty:
            return {}

        sql = """
            INSERT INTO dim_state (country_id, state_code)
            VALUES (%s, %s)
            ON CONFLICT ON CONSTRAINT uq_state DO NOTHING
            RETURNING state_id;
        """
        ids: dict[tuple, int] = {}
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                cid = country_ids.get(row["country_code"])
                if not cid:
                    continue
                cur.execute(sql, (cid, row["state_code"]))

            # Re-fetch all
            if country_ids:
                cur.execute("""
                    SELECT c.country_code, s.state_code, s.state_id
                    FROM dim_state s
                    JOIN dim_country c ON s.country_id = c.country_id
                """)
                for ccode, scode, sid in cur.fetchall():
                    ids[(ccode, scode)] = sid

        logger.debug("State upsert: %d states resolved", len(ids))
        return ids

    def _upsert_cities(
        self, conn, df: pd.DataFrame, state_ids: dict
    ) -> dict[tuple, int]:
        """Returns {(country_code, state_code, city) -> city_id}."""
        if df.empty:
            return {}

        sql = """
            INSERT INTO dim_city (state_id, city_name)
            VALUES (%s, %s)
            ON CONFLICT ON CONSTRAINT uq_city DO NOTHING;
        """
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                sid = state_ids.get((row["country_code"], row["state_code"]))
                if not sid:
                    continue
                cur.execute(sql, (sid, row["city"]))

            # Re-fetch all
            cur.execute("""
                SELECT c.country_code, s.state_code, ci.city_name, ci.city_id
                FROM dim_city ci
                JOIN dim_state s ON ci.state_id = s.state_id
                JOIN dim_country c ON s.country_id = c.country_id
            """)
            ids = {(r[0], r[1], r[2]): r[3] for r in cur.fetchall()}

        logger.debug("City upsert: %d cities resolved", len(ids))
        return ids

    def _upsert_postal_codes(
        self, conn, df: pd.DataFrame, city_ids: dict
    ) -> dict[tuple, int]:
        """Returns {(country_code, state_code, city, postal_code) -> postal_code_id}."""
        if df.empty:
            return {}

        sql = """
            INSERT INTO dim_postal_code (city_id, postal_code)
            VALUES (%s, %s)
            ON CONFLICT ON CONSTRAINT uq_postal_code DO NOTHING;
        """
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                cid = city_ids.get((row["country_code"], row["state_code"], row["city"]))
                if not cid:
                    continue
                cur.execute(sql, (cid, row["postal_code"]))

            cur.execute("""
                SELECT c.country_code, s.state_code, ci.city_name,
                       pc.postal_code, pc.postal_code_id
                FROM dim_postal_code pc
                JOIN dim_city ci ON pc.city_id = ci.city_id
                JOIN dim_state s ON ci.state_id = s.state_id
                JOIN dim_country c ON s.country_id = c.country_id
            """)
            ids = {(r[0], r[1], r[2], r[3]): r[4] for r in cur.fetchall()}

        logger.debug("Postal code upsert: %d postal codes resolved", len(ids))
        return ids

    def _upsert_streets(
        self, conn, df: pd.DataFrame, city_ids: dict
    ) -> dict[tuple, int]:
        """Returns {(country_code, state_code, city, full_street_name) -> street_id}."""
        if df.empty:
            return {}

        sql = """
            INSERT INTO dim_street
                (city_id, street_name, street_type, direction_prefix,
                 direction_suffix, full_street_name)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT ON CONSTRAINT uq_street DO NOTHING;
        """
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                cid = city_ids.get((row["country_code"], row["state_code"], row["city"]))
                if not cid:
                    continue
                cur.execute(sql, (
                    cid,
                    row.get("street_name"),
                    row.get("street_type"),
                    row.get("direction_prefix"),
                    row.get("direction_suffix"),
                    row.get("full_street_name"),
                ))

            cur.execute("""
                SELECT c.country_code, s.state_code, ci.city_name,
                       st.full_street_name, st.street_id
                FROM dim_street st
                JOIN dim_city ci ON st.city_id = ci.city_id
                JOIN dim_state s ON ci.state_id = s.state_id
                JOIN dim_country c ON s.country_id = c.country_id
            """)
            ids = {(r[0], r[1], r[2], r[3]): r[4] for r in cur.fetchall()}

        logger.debug("Street upsert: %d streets resolved", len(ids))
        return ids

    # ------------------------------------------------------------------
    # Fact address insert
    # ------------------------------------------------------------------

    def _insert_addresses(
        self,
        conn,
        df: pd.DataFrame,
        vendor_id: int,
        street_ids: dict,
        postal_ids: dict,
    ) -> tuple[int, int]:
        """Insert fact_address rows. Returns (loaded, failed) counts."""
        sql = """
            INSERT INTO fact_address
                (street_id, postal_code_id, vendor_id, house_number, unit,
                 full_address, latitude, longitude, geometry,
                 geocode_confidence, match_type, source_row_id)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s,
                 ST_SetSRID(ST_MakePoint(%s, %s), 4326),
                 %s, %s, %s)
        """
        loaded = failed = 0
        with conn.cursor() as cur:
            for _, row in df.iterrows():
                street_key  = (
                    row.get("country_code"), row.get("state_code"),
                    row.get("city"),         row.get("full_street_name"),
                )
                postal_key  = (
                    row.get("country_code"), row.get("state_code"),
                    row.get("city"),         row.get("postal_code"),
                )
                street_id   = street_ids.get(street_key)
                postal_id   = postal_ids.get(postal_key)

                lat = row.get("latitude")
                lon = row.get("longitude")

                try:
                    cur.execute(sql, (
                        street_id, postal_id, vendor_id,
                        row.get("house_number"), row.get("unit"),
                        row.get("full_address"),
                        lat, lon,
                        lon, lat,        # ST_MakePoint(lon, lat)
                        row.get("geocode_confidence"),
                        row.get("match_type"),
                        row.get("source_id"),
                    ))
                    loaded += 1
                except Exception as exc:
                    logger.warning("Row insert failed [source_id=%s]: %s",
                                   row.get("source_id"), exc)
                    failed += 1

        logger.info("fact_address: %d loaded, %d failed", loaded, failed)
        return loaded, failed

    # ------------------------------------------------------------------
    # Post-load
    # ------------------------------------------------------------------

    def _run_quality_checks(self, vendor_id: int) -> None:
        """Call sp_run_quality_checks to score newly inserted records."""
        logger.info("Running quality checks for vendor_id=%d", vendor_id)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("CALL sp_run_quality_checks(%s);", (vendor_id,))
        logger.info("Quality checks complete")

    def _finalize_run(self, conn, run_id: int, loaded: int, failed: int) -> None:
        sql = """
            UPDATE etl_run_log
            SET rows_ingested     = %s,
                rows_passed       = %s,
                rows_failed       = %s,
                match_rate        = %s,
                run_completed_at  = NOW(),
                status            = %s
            WHERE run_id = %s;
        """
        total     = loaded + failed
        match_rate = round(loaded / total, 4) if total else 0.0
        status     = "SUCCESS" if failed == 0 else "PARTIAL"
        with conn.cursor() as cur:
            cur.execute(sql, (total, loaded, failed, match_rate, status, run_id))
        logger.info("ETL run %d finalized: status=%s match_rate=%.2f%%",
                    run_id, status, match_rate * 100)
