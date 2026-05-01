"""
tests/test_validator.py
-----------------------
Unit tests for AddressValidator covering all validation rules.
"""

import pytest
import pandas as pd
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.validation.address_validator import AddressValidator, AddressValidationRules


@pytest.fixture
def config():
    return {
        "validation": {
            "geocode_confidence_threshold": 0.70,
            "required_fields": ["house_number", "street_name", "city",
                                 "state_code", "postal_code", "country_code"],
        }
    }


@pytest.fixture
def validator(config):
    return AddressValidator(config, strict=True)


@pytest.fixture
def good_row():
    return pd.Series({
        "source_id": "T001", "house_number": "100", "street_name": "Main",
        "street_type": "STREET", "direction_prefix": None, "direction_suffix": None,
        "city": "Springfield", "state_code": "IL", "postal_code": "62701",
        "country_code": "US", "latitude": 39.80, "longitude": -89.64,
        "geocode_confidence": 0.96, "match_type": "EXACT",
    })


class TestRequiredFields:
    def test_passes_with_all_fields(self, validator, good_row):
        df = pd.DataFrame([good_row])
        report = validator.validate(df)
        assert report.passed_rows == 1

    def test_fails_missing_house_number(self, validator, good_row):
        row = good_row.copy()
        row["house_number"] = None
        df = pd.DataFrame([row])
        report = validator.validate(df)
        assert report.failed_rows == 1
        assert "REQUIRED_FIELDS" in report.rule_failures

    def test_fails_empty_string_city(self, validator, good_row):
        row = good_row.copy()
        row["city"] = "   "
        df = pd.DataFrame([row])
        report = validator.validate(df)
        assert report.failed_rows == 1


class TestCoordinateRange:
    def test_valid_coordinates_pass(self, good_row):
        passed, msg = AddressValidationRules.coordinate_range(good_row)
        assert passed is True

    def test_latitude_out_of_range_fails(self, good_row):
        row = good_row.copy()
        row["latitude"] = 999.0
        passed, msg = AddressValidationRules.coordinate_range(row)
        assert passed is False
        assert "Latitude" in msg

    def test_longitude_out_of_range_fails(self, good_row):
        row = good_row.copy()
        row["longitude"] = -999.0
        passed, msg = AddressValidationRules.coordinate_range(row)
        assert passed is False

    def test_non_numeric_coordinates_fail(self, good_row):
        row = good_row.copy()
        row["latitude"] = "not_a_number"
        passed, msg = AddressValidationRules.coordinate_range(row)
        assert passed is False


class TestGeocodeConfidence:
    def test_above_threshold_passes(self, good_row):
        passed, _ = AddressValidationRules.geocode_confidence_threshold(good_row, 0.70)
        assert passed is True

    def test_below_threshold_fails(self, good_row):
        row = good_row.copy()
        row["geocode_confidence"] = 0.50
        passed, msg = AddressValidationRules.geocode_confidence_threshold(row, 0.70)
        assert passed is False
        assert "0.5" in msg or "threshold" in msg

    def test_exactly_at_threshold_passes(self, good_row):
        row = good_row.copy()
        row["geocode_confidence"] = 0.70
        passed, _ = AddressValidationRules.geocode_confidence_threshold(row, 0.70)
        assert passed is True

    def test_missing_confidence_fails(self, good_row):
        row = good_row.copy()
        row["geocode_confidence"] = None
        passed, _ = AddressValidationRules.geocode_confidence_threshold(row, 0.70)
        assert passed is False


class TestCountryCodeFormat:
    def test_valid_two_char_code_passes(self, good_row):
        passed, _ = AddressValidationRules.country_code_format(good_row)
        assert passed is True

    def test_three_char_code_fails(self, good_row):
        row = good_row.copy()
        row["country_code"] = "USA"
        passed, msg = AddressValidationRules.country_code_format(row)
        assert passed is False

    def test_missing_country_code_fails(self, good_row):
        row = good_row.copy()
        row["country_code"] = None
        passed, _ = AddressValidationRules.country_code_format(row)
        assert passed is False


class TestDuplicateSourceId:
    def test_unique_source_ids_all_pass(self, good_row):
        rows = [good_row.copy(), good_row.copy()]
        rows[1]["source_id"] = "T002"
        df = pd.DataFrame(rows)
        result = AddressValidationRules.no_duplicate_source_id(df)
        assert result.all()

    def test_duplicate_source_id_flagged(self, good_row):
        rows = [good_row.copy(), good_row.copy()]   # same source_id
        df = pd.DataFrame(rows)
        result = AddressValidationRules.no_duplicate_source_id(df)
        # First occurrence kept, second flagged
        assert result.iloc[0] is True or result.iloc[0]
        assert not result.iloc[1]


class TestValidationReport:
    def test_report_pass_rate_calculation(self, validator, good_row):
        good = good_row.copy()
        bad  = good_row.copy()
        bad["house_number"] = None
        bad["source_id"]    = "T002"
        df = pd.DataFrame([good, bad])
        report = validator.validate(df)
        assert report.total_rows == 2
        assert report.passed_rows == 1
        assert report.failed_rows == 1
        assert report.pass_rate == 0.5

    def test_failed_df_has_error_column(self, validator, good_row):
        row = good_row.copy()
        row["house_number"] = None
        df = pd.DataFrame([row])
        report = validator.validate(df)
        assert "_validation_errors" in report.failed_df.columns
        assert report.failed_df["_validation_errors"].notna().all()

    def test_summary_string_contains_stats(self, validator, good_row):
        df = pd.DataFrame([good_row])
        report = validator.validate(df)
        summary = report.summary()
        assert "Total rows" in summary
        assert "Passed" in summary
