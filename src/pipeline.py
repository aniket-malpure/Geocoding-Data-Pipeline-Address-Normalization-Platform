"""
pipeline.py
-----------
Orchestrates the end-to-end geocoding address normalization pipeline:

  FlatFileParser  →  AddressValidator  →  AddressNormalizer  →  DatabaseLoader

Each stage is independently testable. The pipeline logs progress at
each step and writes a full audit trail to etl_run_log.
"""

import logging
import os
import sys
from pathlib import Path

import yaml

from src.ingestion.flat_file_parser import FlatFileParser
from src.transformation.normalizer import AddressNormalizer
from src.validation.address_validator import AddressValidator
from src.loading.db_loader import DatabaseLoader

logger = logging.getLogger(__name__)


def load_config(config_path: str = "config/config.yaml") -> dict:
    with open(config_path, "r") as fh:
        return yaml.safe_load(fh)


def setup_logging(config: dict) -> None:
    log_cfg = config.get("logging", {})
    log_dir = Path(log_cfg.get("log_dir", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / log_cfg.get("log_file", "pipeline.log")
    level    = getattr(logging, log_cfg.get("level", "INFO").upper(), logging.INFO)

    logging.basicConfig(
        level=level,
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file),
        ],
    )


class GeocodingPipeline:
    """
    End-to-end pipeline: ingest → validate → normalize → load → quality-check.

    Parameters
    ----------
    config_path : str
        Path to config/config.yaml.
    dry_run : bool
        If True, skip the database load step (useful for testing ingestion
        and validation without a live Postgres instance).
    """

    def __init__(self, config_path: str = "config/config.yaml", dry_run: bool = False):
        self.config   = load_config(config_path)
        self.dry_run  = dry_run
        setup_logging(self.config)

        vendor_name = self.config["vendor"]["name"]

        self.parser      = FlatFileParser(self.config, vendor_name=vendor_name)
        self.validator   = AddressValidator(self.config, strict=True)
        self.normalizer  = AddressNormalizer(self.config)

        if not dry_run:
            self.loader = DatabaseLoader(self.config)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> dict:
        """
        Execute the pipeline for all files in the configured input directory.

        Returns
        -------
        dict  Summary statistics across all processed files.
        """
        logger.info("=" * 60)
        logger.info("Geocoding Address Normalization Pipeline STARTING")
        logger.info("Vendor : %s", self.config["vendor"]["name"])
        logger.info("Dry run: %s", self.dry_run)
        logger.info("=" * 60)

        totals = {
            "files_processed":  0,
            "rows_ingested":    0,
            "rows_passed_validation": 0,
            "rows_failed_validation": 0,
            "rows_loaded_db":   0,
        }

        # Register vendor once per pipeline run
        vendor_id = None
        if not self.dry_run:
            vendor_id = self.loader.get_or_create_vendor(self.config)
            logger.info("Vendor registered: vendor_id=%d", vendor_id)

        files = self.parser.list_files()
        if not files:
            logger.warning("No input files found. Exiting.")
            return totals

        for filepath in files:
            logger.info("Processing file: %s", filepath.name)
            run_id = None

            if not self.dry_run:
                run_id = self.loader.create_run(vendor_id, filepath.name)

            file_stats = self._process_file(filepath, vendor_id, run_id)

            totals["files_processed"]          += 1
            totals["rows_ingested"]            += file_stats["ingested"]
            totals["rows_passed_validation"]   += file_stats["passed"]
            totals["rows_failed_validation"]   += file_stats["failed"]
            totals["rows_loaded_db"]           += file_stats.get("loaded_db", 0)

        logger.info("=" * 60)
        logger.info("Pipeline COMPLETE")
        for k, v in totals.items():
            logger.info("  %-35s %d", k, v)
        logger.info("=" * 60)

        return totals

    # ------------------------------------------------------------------
    # Per-file processing
    # ------------------------------------------------------------------

    def _process_file(
        self, filepath: Path, vendor_id: int | None, run_id: int | None
    ) -> dict:
        stats = {"ingested": 0, "passed": 0, "failed": 0, "loaded_db": 0}

        for chunk in self.parser.parse_file(filepath):
            stats["ingested"] += len(chunk)

            # --- Validate ---
            report = self.validator.validate(chunk)
            stats["passed"] += report.passed_rows
            stats["failed"] += report.failed_rows

            if report.failed_rows > 0:
                self._log_failed_rows(report.failed_df, filepath.name)

            if report.passed_df.empty:
                logger.warning("Entire chunk failed validation; skipping.")
                continue

            # --- Normalize ---
            normalized = self.normalizer.normalize(report.passed_df)

            # --- Load (unless dry run) ---
            if not self.dry_run and vendor_id is not None:
                result = self.loader.load(
                    normalized, vendor_id, filepath.name, run_id
                )
                stats["loaded_db"] += result["rows_loaded"]
            else:
                # Dry run: just log dimension row counts
                for key, df in normalized.items():
                    logger.info("  [DRY RUN] %-15s %d rows", key, len(df))

        return stats

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _log_failed_rows(self, failed_df, source_file: str) -> None:
        """Write failed rows to a rejection CSV for analyst review."""
        reject_dir = Path("logs/rejected")
        reject_dir.mkdir(parents=True, exist_ok=True)
        reject_path = reject_dir / f"rejected_{source_file}"
        failed_df.to_csv(reject_path, index=False)
        logger.warning(
            "  %d rows failed validation → %s", len(failed_df), reject_path
        )
