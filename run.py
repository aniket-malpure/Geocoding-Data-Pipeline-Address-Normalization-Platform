"""
run.py
------
CLI entry point for the Geocoding Address Normalization Pipeline.

Usage
-----
  # Full run (requires Postgres + PostGIS)
  python run.py

  # Dry run (parse + validate + normalize only — no DB write)
  python run.py --dry-run

  # Custom config file
  python run.py --config path/to/config.yaml

  # Run tests
  python run.py --test
"""

import argparse
import sys

from src.pipeline import GeocodingPipeline


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Geocoding Data Pipeline & Address Normalization Platform"
    )
    parser.add_argument(
        "--config",
        default="config/config.yaml",
        help="Path to YAML configuration file (default: config/config.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse, validate and normalize without writing to the database",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run the unit test suite via pytest",
    )
    return parser.parse_args()


def run_tests() -> int:
    """Run pytest programmatically and return exit code."""
    try:
        import pytest
        return pytest.main(["-v", "tests/"])
    except ImportError:
        print("pytest not installed. Run: pip install pytest")
        return 1


def main() -> None:
    args = parse_args()

    if args.test:
        sys.exit(run_tests())

    pipeline = GeocodingPipeline(
        config_path=args.config,
        dry_run=args.dry_run,
    )
    totals = pipeline.run()

    # Exit non-zero if any rows failed
    if totals.get("rows_failed_validation", 0) > 0:
        print(f"\nWarning: {totals['rows_failed_validation']} rows failed validation.")
        print("Check logs/rejected/ for rejection CSVs.")


if __name__ == "__main__":
    main()
