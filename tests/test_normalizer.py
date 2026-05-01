"""
tests/test_normalizer.py
------------------------
Unit tests for AddressNormalizer covering:
  - Street type standardization
  - Direction standardization
  - Postal code normalization
  - Full address composition
  - Dimension deduplication
  - Flat-to-normalized output structure
"""

import pytest
import pandas as pd
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.transformation.normalizer import AddressNormalizer, STREET_TYPE_MAP, DIRECTION_MAP


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def config():
    return {
        "transformation": {
            "street_type_standardize": True,
            "direction_standardize":   True,
            "postal_code_normalize":   True,
            "drop_duplicates":         True,
        },
        "vendor": {"name": "HERE", "feed_type": "ADDRESS_POINTS", "feed_version": "2025-Q1"},
    }


@pytest.fixture
def normalizer(config):
    return AddressNormalizer(config)


@pytest.fixture
def sample_df():
    """Canonical-column DataFrame mirroring FlatFileParser output."""
    return pd.DataFrame([
        {
            "source_id": "V001-00001", "house_number": "100",
            "direction_prefix": "N", "street_name": "Main", "street_type": "ST",
            "direction_suffix": None, "unit": None,
            "city": "Springfield", "state_code": "IL", "postal_code": "62 701",
            "country_code": "us", "latitude": 39.80, "longitude": -89.64,
            "geocode_confidence": "0.96", "match_type": "EXACT",
            "_source_file": "feed.csv", "_vendor_name": "HERE",
        },
        {
            "source_id": "V001-00002", "house_number": "350",
            "direction_prefix": "N", "street_name": "Michigan", "street_type": "AVE",
            "direction_suffix": None, "unit": None,
            "city": "Chicago", "state_code": "IL", "postal_code": "60601",
            "country_code": "US", "latitude": 41.88, "longitude": -87.62,
            "geocode_confidence": "0.97", "match_type": "EXACT",
            "_source_file": "feed.csv", "_vendor_name": "HERE",
        },
        {
            # Duplicate city/state as row 1 — city/state dim should deduplicate
            "source_id": "V001-00003", "house_number": "200",
            "direction_prefix": None, "street_name": "Elm", "street_type": "DR",
            "direction_suffix": None, "unit": "5B",
            "city": "Springfield", "state_code": "IL", "postal_code": "62702",
            "country_code": "US", "latitude": 39.80, "longitude": -89.64,
            "geocode_confidence": "0.85", "match_type": "INTERPOLATED",
            "_source_file": "feed.csv", "_vendor_name": "HERE",
        },
    ])


# ---------------------------------------------------------------------------
# Street type tests
# ---------------------------------------------------------------------------

class TestStreetTypeStandardization:

    def test_abbreviation_expanded(self, normalizer, sample_df):
        result = normalizer._standardize_street_type(sample_df.copy())
        assert result.loc[0, "street_type"] == "STREET"
        assert result.loc[1, "street_type"] == "AVENUE"
        assert result.loc[2, "street_type"] == "DRIVE"

    def test_all_map_entries_produce_full_form(self, normalizer, config):
        for abbr, full in STREET_TYPE_MAP.items():
            df = pd.DataFrame([{"street_type": abbr}])
            out = normalizer._standardize_street_type(df)
            assert out.loc[0, "street_type"] == full, f"Failed for abbr={abbr}"

    def test_unknown_type_preserved_uppercased(self, normalizer):
        df = pd.DataFrame([{"street_type": "plaza"}])
        out = normalizer._standardize_street_type(df)
        assert out.loc[0, "street_type"] == "PLAZA"

    def test_none_type_preserved(self, normalizer):
        df = pd.DataFrame([{"street_type": None}])
        out = normalizer._standardize_street_type(df)
        assert out.loc[0, "street_type"] is None or pd.isna(out.loc[0, "street_type"])


# ---------------------------------------------------------------------------
# Direction tests
# ---------------------------------------------------------------------------

class TestDirectionStandardization:

    def test_prefix_expanded(self, normalizer, sample_df):
        result = normalizer._standardize_direction(sample_df.copy())
        assert result.loc[0, "direction_prefix"] == "NORTH"
        assert result.loc[1, "direction_prefix"] == "NORTH"

    def test_none_direction_stays_none(self, normalizer, sample_df):
        result = normalizer._standardize_direction(sample_df.copy())
        assert pd.isna(result.loc[2, "direction_prefix"])

    def test_all_direction_abbreviations(self, normalizer):
        for abbr, full in DIRECTION_MAP.items():
            df = pd.DataFrame([{"direction_prefix": abbr, "direction_suffix": None}])
            out = normalizer._standardize_direction(df)
            assert out.loc[0, "direction_prefix"] == full


# ---------------------------------------------------------------------------
# Postal code normalization
# ---------------------------------------------------------------------------

class TestPostalCodeNormalization:

    def test_spaces_removed(self, normalizer, sample_df):
        result = normalizer._standardize_postal_code(sample_df.copy())
        assert result.loc[0, "postal_code"] == "62701"    # "62 701" → "62701"

    def test_lowercase_uppercased(self, normalizer):
        df = pd.DataFrame([{"postal_code": "nw1 6xe"}])
        out = normalizer._standardize_postal_code(df)
        assert out.loc[0, "postal_code"] == "NW16XE"


# ---------------------------------------------------------------------------
# Country code normalization
# ---------------------------------------------------------------------------

class TestCountryCodeNormalization:

    def test_lowercase_uppercased(self, normalizer, sample_df):
        result = normalizer._clean_and_cast(sample_df.copy())
        assert result.loc[0, "country_code"] == "US"      # "us" → "US"

    def test_already_uppercase_unchanged(self, normalizer, sample_df):
        result = normalizer._clean_and_cast(sample_df.copy())
        assert result.loc[1, "country_code"] == "US"


# ---------------------------------------------------------------------------
# Full address composition
# ---------------------------------------------------------------------------

class TestFullAddressComposition:

    def test_address_contains_key_components(self, normalizer, sample_df):
        df = normalizer._clean_and_cast(sample_df.copy())
        df = normalizer._standardize_street_type(df)
        df = normalizer._standardize_direction(df)
        df = normalizer._standardize_postal_code(df)
        df = normalizer._build_full_address(df)

        addr = df.loc[0, "full_address"]
        assert "100"         in addr
        assert "NORTH"       in addr
        assert "Main"        in addr
        assert "STREET"      in addr
        assert "Springfield" in addr
        assert "IL"          in addr

    def test_unit_included_when_present(self, normalizer, sample_df):
        df = normalizer._clean_and_cast(sample_df.copy())
        df = normalizer._standardize_street_type(df)
        df = normalizer._standardize_direction(df)
        df = normalizer._standardize_postal_code(df)
        df = normalizer._build_full_address(df)
        assert "Unit 5B" in df.loc[2, "full_address"]


# ---------------------------------------------------------------------------
# Dimension deduplication
# ---------------------------------------------------------------------------

class TestDimensionDeduplication:

    def test_city_dim_deduplicates(self, normalizer, sample_df):
        df = normalizer._clean_and_cast(sample_df)
        cities = normalizer._extract_cities(df)
        # Springfield IL appears in rows 0 and 2 — should be one record
        springfield = cities[
            (cities["city"] == "Springfield") & (cities["state_code"] == "IL")
        ]
        assert len(springfield) == 1

    def test_state_dim_deduplicates(self, normalizer, sample_df):
        df = normalizer._clean_and_cast(sample_df)
        states = normalizer._extract_states(df)
        il_rows = states[states["state_code"] == "IL"]
        assert len(il_rows) == 1

    def test_country_dim_deduplicates(self, normalizer, sample_df):
        df = normalizer._clean_and_cast(sample_df)
        countries = normalizer._extract_countries(df)
        us_rows = countries[countries["country_code"] == "US"]
        assert len(us_rows) == 1


# ---------------------------------------------------------------------------
# End-to-end normalize() output structure
# ---------------------------------------------------------------------------

class TestNormalizeOutputStructure:

    def test_returns_all_expected_keys(self, normalizer, sample_df):
        result = normalizer.normalize(sample_df)
        expected_keys = {"countries", "states", "cities", "postal_codes", "streets", "addresses"}
        assert expected_keys == set(result.keys())

    def test_addresses_count_matches_input(self, normalizer, sample_df):
        result = normalizer.normalize(sample_df)
        assert len(result["addresses"]) == len(sample_df)

    def test_all_outputs_are_dataframes(self, normalizer, sample_df):
        result = normalizer.normalize(sample_df)
        for key, df in result.items():
            assert isinstance(df, pd.DataFrame), f"{key} is not a DataFrame"

    def test_full_street_name_built(self, normalizer, sample_df):
        result = normalizer.normalize(sample_df)
        streets = result["streets"]
        assert "full_street_name" in streets.columns
        assert streets["full_street_name"].notna().all()
