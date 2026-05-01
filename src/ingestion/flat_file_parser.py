"""
ingestion/flat_file_parser.py
-----------------------------
Parses vendor address flat files (CSV) into raw DataFrames.

Supports multi-vendor feeds with different column layouts by
applying a per-vendor column mapping defined in config.
"""

import logging
import os
from pathlib import Path
from typing import Iterator

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Vendor column mappings  (vendor_name -> {canonical_col: vendor_col})
# Add new vendors here without touching core logic.
# ---------------------------------------------------------------------------
VENDOR_COLUMN_MAPS: dict[str, dict[str, str]] = {
    "HERE": {
        "source_id":            "source_id",
        "house_number":         "house_number",
        "direction_prefix":     "direction_prefix",
        "street_name":          "street_name",
        "street_type":          "street_type",
        "direction_suffix":     "direction_suffix",
        "unit":                 "unit",
        "city":                 "city",
        "state_code":           "state_code",
        "postal_code":          "postal_code",
        "country_code":         "country_code",
        "latitude":             "latitude",
        "longitude":            "longitude",
        "geocode_confidence":   "geocode_confidence",
        "match_type":           "match_type",
    },
    "TomTom": {
        # TomTom uses different column names; map them to canonical names
        "source_id":            "record_id",
        "house_number":         "houseNumber",
        "direction_prefix":     "streetDirectionPre",
        "street_name":          "streetName",
        "street_type":          "streetType",
        "direction_suffix":     "streetDirectionSuf",
        "unit":                 "unitNumber",
        "city":                 "municipality",
        "state_code":           "countrySubdivision",
        "postal_code":          "postalCode",
        "country_code":         "countryCode",
        "latitude":             "lat",
        "longitude":            "lon",
        "geocode_confidence":   "score",
        "match_type":           "matchType",
    },
    "OpenStreetMap": {
        "source_id":            "@id",
        "house_number":         "addr:housenumber",
        "direction_prefix":     None,
        "street_name":          "addr:street",
        "street_type":          None,
        "direction_suffix":     None,
        "unit":                 "addr:unit",
        "city":                 "addr:city",
        "state_code":           "addr:state",
        "postal_code":          "addr:postcode",
        "country_code":         "addr:country",
        "latitude":             "lat",
        "longitude":            "lon",
        "geocode_confidence":   None,
        "match_type":           None,
    },
}

CANONICAL_COLUMNS = list(VENDOR_COLUMN_MAPS["HERE"].keys())


class FlatFileParser:
    """
    Reads address flat files from a directory and yields chunks as DataFrames
    with canonical column names, regardless of vendor layout.

    Parameters
    ----------
    config : dict
        Parsed config.yaml content.
    vendor_name : str
        Key into VENDOR_COLUMN_MAPS (e.g. 'HERE', 'TomTom').
    """

    def __init__(self, config: dict, vendor_name: str = "HERE"):
        self.config      = config
        self.vendor_name = vendor_name
        self.chunk_size  = config["ingestion"].get("chunk_size", 5000)
        self.encoding    = config["ingestion"].get("encoding", "utf-8")
        self.delimiter   = config["ingestion"].get("delimiter", ",")
        self.input_dir   = Path(config["ingestion"]["input_dir"])

        if vendor_name not in VENDOR_COLUMN_MAPS:
            raise ValueError(
                f"Unknown vendor '{vendor_name}'. "
                f"Supported: {list(VENDOR_COLUMN_MAPS.keys())}"
            )
        self._col_map = VENDOR_COLUMN_MAPS[vendor_name]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def list_files(self) -> list[Path]:
        """Return all CSV files matching the configured file pattern."""
        pattern = self.config["ingestion"].get("file_pattern", "*.csv")
        files = sorted(self.input_dir.glob(pattern))
        logger.info("Found %d file(s) in %s matching '%s'", len(files), self.input_dir, pattern)
        return files

    def parse_file(self, filepath: Path) -> Iterator[pd.DataFrame]:
        """
        Yield chunks of canonically-named rows from a single flat file.

        Yields
        ------
        pd.DataFrame
            Chunk with canonical column names and a '_source_file' column.
        """
        logger.info("Parsing file: %s", filepath.name)

        reader = pd.read_csv(
            filepath,
            dtype=str,                    # read everything as string first
            encoding=self.encoding,
            sep=self.delimiter,
            chunksize=self.chunk_size,
            keep_default_na=False,        # preserve empty strings; handle NaN explicitly
        )

        for chunk_num, chunk in enumerate(reader, start=1):
            chunk = self._rename_to_canonical(chunk)
            chunk = self._add_metadata(chunk, filepath)
            logger.debug(
                "  chunk %d: %d rows, %d columns",
                chunk_num, len(chunk), len(chunk.columns)
            )
            yield chunk

    def parse_all(self) -> Iterator[pd.DataFrame]:
        """Iterate over every file in the input directory and yield chunks."""
        for filepath in self.list_files():
            yield from self.parse_file(filepath)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _rename_to_canonical(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Rename vendor-specific columns to canonical names.
        Missing columns are filled with None so downstream code stays uniform.
        """
        rename_map = {}
        for canonical, vendor_col in self._col_map.items():
            if vendor_col and vendor_col in df.columns:
                rename_map[vendor_col] = canonical

        df = df.rename(columns=rename_map)

        # Ensure every canonical column exists (fill missing with None)
        for col in CANONICAL_COLUMNS:
            if col not in df.columns:
                df[col] = None

        # Return only canonical columns (drop vendor-specific extras)
        return df[CANONICAL_COLUMNS].copy()

    def _add_metadata(self, df: pd.DataFrame, filepath: Path) -> pd.DataFrame:
        """Attach pipeline metadata columns to the chunk."""
        df["_source_file"]   = filepath.name
        df["_vendor_name"]   = self.vendor_name
        df["_ingested_at"]   = pd.Timestamp.utcnow()
        return df
