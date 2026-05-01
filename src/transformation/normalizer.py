"""
transformation/normalizer.py
----------------------------
Transforms raw flat address records into a normalized relational structure
matching the star schema in 01_schema.sql.

Flat input  →  dim_country, dim_state, dim_city, dim_postal_code,
               dim_street, fact_address
"""

import logging
import re
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Street type abbreviation → full form  (mirrors fn_standardize_street_type)
# ---------------------------------------------------------------------------
STREET_TYPE_MAP: dict[str, str] = {
    "ST":   "STREET",   "AVE":  "AVENUE",   "AV":   "AVENUE",
    "BLVD": "BOULEVARD","DR":   "DRIVE",     "RD":   "ROAD",
    "LN":   "LANE",     "CT":   "COURT",     "PL":   "PLACE",
    "TER":  "TERRACE",  "CIR":  "CIRCLE",    "PKWY": "PARKWAY",
    "HWY":  "HIGHWAY",  "FWY":  "FREEWAY",   "EXPY": "EXPRESSWAY",
    "LOOP": "LOOP",     "WAY":  "WAY",       "PATH": "PATH",
    "PARK": "PARK",
}

DIRECTION_MAP: dict[str, str] = {
    "N":  "NORTH",     "S":  "SOUTH",
    "E":  "EAST",      "W":  "WEST",
    "NE": "NORTHEAST", "NW": "NORTHWEST",
    "SE": "SOUTHEAST", "SW": "SOUTHWEST",
}


class AddressNormalizer:
    """
    Normalizes a raw address DataFrame (canonical columns from FlatFileParser)
    into dimension and fact dictionaries ready for DB loading.

    Usage
    -----
    normalizer = AddressNormalizer(config)
    result = normalizer.normalize(raw_df)
    # result keys: countries, states, cities, postal_codes, streets, addresses
    """

    def __init__(self, config: dict):
        self.config = config

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def normalize(self, df: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """
        Full flat-to-normalized transformation pipeline.

        Returns
        -------
        dict with keys:
            countries    : dim_country rows
            states       : dim_state rows
            cities       : dim_city rows
            postal_codes : dim_postal_code rows
            streets      : dim_street rows
            addresses    : fact_address rows (pre-ID linkage)
        """
        logger.info("Normalizing %d raw address records", len(df))

        df = self._clean_and_cast(df)
        df = self._standardize_street_type(df)
        df = self._standardize_direction(df)
        df = self._standardize_postal_code(df)
        df = self._build_full_address(df)
        df = self._build_full_street_name(df)

        countries    = self._extract_countries(df)
        states       = self._extract_states(df)
        cities       = self._extract_cities(df)
        postal_codes = self._extract_postal_codes(df)
        streets      = self._extract_streets(df)
        addresses    = self._extract_addresses(df)

        logger.info(
            "Normalization complete | countries=%d states=%d cities=%d "
            "postal_codes=%d streets=%d addresses=%d",
            len(countries), len(states), len(cities),
            len(postal_codes), len(streets), len(addresses),
        )

        return {
            "countries":    countries,
            "states":       states,
            "cities":       cities,
            "postal_codes": postal_codes,
            "streets":      streets,
            "addresses":    addresses,
        }

    # ------------------------------------------------------------------
    # Step 1: Clean & type-cast raw strings
    # ------------------------------------------------------------------

    def _clean_and_cast(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()

        # Strip whitespace from all string columns
        str_cols = df.select_dtypes(include="object").columns
        for col in str_cols:
            df[col] = df[col].str.strip().replace("", None)

        # Cast numeric columns
        for col in ("latitude", "longitude", "geocode_confidence"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # Upper-case code columns for consistent lookup
        for col in ("country_code", "state_code"):
            if col in df.columns:
                df[col] = df[col].str.upper()

        logger.debug("After clean_and_cast: %d rows", len(df))
        return df

    # ------------------------------------------------------------------
    # Step 2: Standardize street type abbreviations
    # ------------------------------------------------------------------

    def _standardize_street_type(self, df: pd.DataFrame) -> pd.DataFrame:
        if "street_type" not in df.columns:
            return df

        df = df.copy()
        df["street_type"] = (
            df["street_type"]
            .str.upper()
            .str.strip()
            .map(lambda x: STREET_TYPE_MAP.get(x, x) if pd.notna(x) else x)
        )
        return df

    # ------------------------------------------------------------------
    # Step 3: Standardize directional prefixes / suffixes
    # ------------------------------------------------------------------

    def _standardize_direction(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        for col in ("direction_prefix", "direction_suffix"):
            if col in df.columns:
                df[col] = (
                    df[col]
                    .str.upper()
                    .str.strip()
                    .map(lambda x: DIRECTION_MAP.get(x, x) if pd.notna(x) else x)
                )
        return df

    # ------------------------------------------------------------------
    # Step 4: Normalize postal codes (remove spaces, uppercase)
    # ------------------------------------------------------------------

    def _standardize_postal_code(self, df: pd.DataFrame) -> pd.DataFrame:
        if "postal_code" not in df.columns:
            return df

        df = df.copy()
        # Remove internal spaces (UK postcodes have them), uppercase
        df["postal_code"] = (
            df["postal_code"]
            .str.replace(r"\s+", "", regex=True)
            .str.upper()
        )
        return df

    # ------------------------------------------------------------------
    # Step 5: Build full_address string (canonical display form)
    # ------------------------------------------------------------------

    def _build_full_address(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()

        def compose(row: pd.Series) -> str:
            parts = []
            if pd.notna(row.get("house_number")):
                parts.append(str(row["house_number"]))
            if pd.notna(row.get("direction_prefix")):
                parts.append(str(row["direction_prefix"]))
            if pd.notna(row.get("street_name")):
                parts.append(str(row["street_name"]))
            if pd.notna(row.get("street_type")):
                parts.append(str(row["street_type"]))
            if pd.notna(row.get("direction_suffix")):
                parts.append(str(row["direction_suffix"]))
            if pd.notna(row.get("unit")):
                parts.append(f"Unit {row['unit']}")

            address_line = " ".join(parts)

            location_parts = []
            if pd.notna(row.get("city")):
                location_parts.append(str(row["city"]))
            if pd.notna(row.get("state_code")):
                location_parts.append(str(row["state_code"]))
            if pd.notna(row.get("postal_code")):
                location_parts.append(str(row["postal_code"]))
            if pd.notna(row.get("country_code")):
                location_parts.append(str(row["country_code"]))

            location_line = ", ".join(location_parts)
            return f"{address_line}, {location_line}".strip(", ")

        df["full_address"] = df.apply(compose, axis=1)
        return df

    # ------------------------------------------------------------------
    # Step 6: Build full_street_name for dim_street deduplication
    # ------------------------------------------------------------------

    def _build_full_street_name(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()

        def compose_street(row: pd.Series) -> Optional[str]:
            parts = []
            if pd.notna(row.get("direction_prefix")):
                parts.append(str(row["direction_prefix"]))
            if pd.notna(row.get("street_name")):
                parts.append(str(row["street_name"]))
            if pd.notna(row.get("street_type")):
                parts.append(str(row["street_type"]))
            if pd.notna(row.get("direction_suffix")):
                parts.append(str(row["direction_suffix"]))
            return " ".join(parts) if parts else None

        df["full_street_name"] = df.apply(compose_street, axis=1)
        return df

    # ------------------------------------------------------------------
    # Dimension extractors (deduplicated)
    # ------------------------------------------------------------------

    def _extract_countries(self, df: pd.DataFrame) -> pd.DataFrame:
        return (
            df[["country_code"]]
            .dropna(subset=["country_code"])
            .drop_duplicates()
            .rename(columns={"country_code": "country_code"})
            .reset_index(drop=True)
        )

    def _extract_states(self, df: pd.DataFrame) -> pd.DataFrame:
        return (
            df[["country_code", "state_code"]]
            .dropna(subset=["country_code", "state_code"])
            .drop_duplicates()
            .reset_index(drop=True)
        )

    def _extract_cities(self, df: pd.DataFrame) -> pd.DataFrame:
        return (
            df[["country_code", "state_code", "city"]]
            .dropna(subset=["state_code", "city"])
            .drop_duplicates()
            .reset_index(drop=True)
        )

    def _extract_postal_codes(self, df: pd.DataFrame) -> pd.DataFrame:
        return (
            df[["country_code", "state_code", "city", "postal_code"]]
            .dropna(subset=["city", "postal_code"])
            .drop_duplicates()
            .reset_index(drop=True)
        )

    def _extract_streets(self, df: pd.DataFrame) -> pd.DataFrame:
        return (
            df[[
                "country_code", "state_code", "city",
                "street_name", "street_type",
                "direction_prefix", "direction_suffix",
                "full_street_name",
            ]]
            .dropna(subset=["city", "full_street_name"])
            .drop_duplicates(subset=["country_code", "state_code", "city", "full_street_name"])
            .reset_index(drop=True)
        )

    def _extract_addresses(self, df: pd.DataFrame) -> pd.DataFrame:
        cols = [
            "source_id", "house_number", "unit", "full_address",
            "latitude", "longitude", "geocode_confidence", "match_type",
            # join keys for FK resolution in db_loader
            "country_code", "state_code", "city", "postal_code", "full_street_name",
            "_source_file", "_vendor_name",
        ]
        available = [c for c in cols if c in df.columns]
        return df[available].copy().reset_index(drop=True)
