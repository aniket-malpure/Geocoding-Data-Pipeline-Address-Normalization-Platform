"""
validation/address_validator.py
--------------------------------
Enforces data specification rules for address attribution before
records are loaded into the normalized database.

Each rule maps to a check also run post-load by the SQL stored
procedure sp_run_quality_checks. Running checks here (pre-load)
allows fast rejection without touching the DB.
"""

import logging
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Validation result dataclass
# ---------------------------------------------------------------------------

@dataclass
class ValidationReport:
    total_rows:     int = 0
    passed_rows:    int = 0
    failed_rows:    int = 0
    rule_failures:  dict = field(default_factory=dict)   # rule_name -> failure count
    failed_df:      pd.DataFrame = field(default_factory=pd.DataFrame)
    passed_df:      pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def pass_rate(self) -> float:
        return round(self.passed_rows / self.total_rows, 4) if self.total_rows else 0.0

    def summary(self) -> str:
        lines = [
            f"Validation Summary",
            f"  Total rows  : {self.total_rows}",
            f"  Passed      : {self.passed_rows}  ({self.pass_rate * 100:.1f}%)",
            f"  Failed      : {self.failed_rows}",
        ]
        if self.rule_failures:
            lines.append("  Rule failures:")
            for rule, count in sorted(self.rule_failures.items(), key=lambda x: -x[1]):
                lines.append(f"    {rule:40s}  {count}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Individual validation rules
# ---------------------------------------------------------------------------

class AddressValidationRules:
    """
    Collection of validation functions.
    Each function accepts a DataFrame row (pd.Series) and
    returns (passed: bool, message: str | None).
    """

    @staticmethod
    def required_fields(row: pd.Series, required: list[str]) -> tuple[bool, str | None]:
        missing = [
            f for f in required
            if f not in row.index or pd.isna(row[f]) or str(row[f]).strip() == ""
        ]
        if missing:
            return False, f"Missing required fields: {missing}"
        return True, None

    @staticmethod
    def coordinate_range(row: pd.Series) -> tuple[bool, str | None]:
        lat = pd.to_numeric(row.get("latitude"), errors="coerce")
        lon = pd.to_numeric(row.get("longitude"), errors="coerce")
        if pd.isna(lat) or pd.isna(lon):
            return False, "Non-numeric or missing latitude/longitude"
        if not (-90 <= lat <= 90):
            return False, f"Latitude {lat} out of range [-90, 90]"
        if not (-180 <= lon <= 180):
            return False, f"Longitude {lon} out of range [-180, 180]"
        return True, None

    @staticmethod
    def geocode_confidence_threshold(
        row: pd.Series, threshold: float = 0.70
    ) -> tuple[bool, str | None]:
        conf = pd.to_numeric(row.get("geocode_confidence"), errors="coerce")
        if pd.isna(conf):
            return False, "Missing geocode_confidence"
        if conf < threshold:
            return False, f"geocode_confidence {conf:.4f} below threshold {threshold}"
        return True, None

    @staticmethod
    def country_code_format(row: pd.Series) -> tuple[bool, str | None]:
        code = row.get("country_code")
        if pd.isna(code) or not str(code).strip():
            return False, "Missing country_code"
        if len(str(code).strip()) != 2:
            return False, f"country_code '{code}' must be ISO 3166-1 alpha-2 (2 chars)"
        return True, None

    @staticmethod
    def match_type_allowlist(row: pd.Series) -> tuple[bool, str | None]:
        allowed = {"EXACT", "INTERPOLATED", "CENTROID", "ROOFTOP", "RANGE_INTERPOLATED"}
        mt = str(row.get("match_type", "")).strip().upper()
        if mt and mt not in allowed and mt != "FAILED":
            return False, f"Unexpected match_type '{mt}'"
        return True, None

    @staticmethod
    def no_duplicate_source_id(df: pd.DataFrame) -> pd.Series:
        """
        Row-level boolean: True if source_id is unique in this batch.
        Applied to the whole DataFrame for efficiency.
        """
        if "source_id" not in df.columns:
            return pd.Series(True, index=df.index)
        duplicated = df.duplicated(subset=["source_id"], keep="first")
        return ~duplicated


# ---------------------------------------------------------------------------
# Main validator class
# ---------------------------------------------------------------------------

class AddressValidator:
    """
    Validates a raw or normalized address DataFrame against
    data specification rules from config.

    Parameters
    ----------
    config : dict
        Parsed config.yaml content.
    strict : bool
        If True, failed rows are excluded from the passed set.
        If False, all rows pass through but failures are flagged.
    """

    def __init__(self, config: dict, strict: bool = True):
        self.config   = config
        self.strict   = strict
        self.required = config["validation"].get("required_fields", [])
        self.conf_thr = config["validation"].get("geocode_confidence_threshold", 0.70)
        self.rules    = AddressValidationRules()

    def validate(self, df: pd.DataFrame) -> ValidationReport:
        """
        Run all validation rules against each row.

        Returns
        -------
        ValidationReport
            Contains passed_df, failed_df, and summary statistics.
        """
        report = ValidationReport(total_rows=len(df))
        fail_mask = pd.Series(False, index=df.index)
        failure_log: list[dict] = []

        # --- Batch-level check: duplicate source_id ---
        dup_mask = ~AddressValidationRules.no_duplicate_source_id(df)
        for idx in df[dup_mask].index:
            fail_mask[idx] = True
            failure_log.append({"index": idx, "rule": "NO_DUPLICATE_SOURCE_ID",
                                 "message": f"Duplicate source_id={df.at[idx, 'source_id']}"})
            report.rule_failures["NO_DUPLICATE_SOURCE_ID"] = (
                report.rule_failures.get("NO_DUPLICATE_SOURCE_ID", 0) + 1
            )

        # --- Row-level checks ---
        row_rules: list[tuple[str, Callable]] = [
            ("REQUIRED_FIELDS",         lambda r: self.rules.required_fields(r, self.required)),
            ("COORDINATE_RANGE",        self.rules.coordinate_range),
            ("GEOCODE_CONFIDENCE",      lambda r: self.rules.geocode_confidence_threshold(r, self.conf_thr)),
            ("COUNTRY_CODE_FORMAT",     self.rules.country_code_format),
            ("MATCH_TYPE_ALLOWLIST",    self.rules.match_type_allowlist),
        ]

        for idx, row in df.iterrows():
            for rule_name, rule_fn in row_rules:
                passed, msg = rule_fn(row)
                if not passed:
                    fail_mask[idx] = True
                    failure_log.append({"index": idx, "rule": rule_name, "message": msg})
                    report.rule_failures[rule_name] = (
                        report.rule_failures.get(rule_name, 0) + 1
                    )

        # --- Split into passed / failed ---
        if self.strict:
            report.passed_df = df[~fail_mask].copy()
            report.failed_df = df[fail_mask].copy()
        else:
            report.passed_df = df.copy()
            report.failed_df = df[fail_mask].copy()

        report.passed_rows = len(report.passed_df)
        report.failed_rows = len(report.failed_df)

        # Attach failure reasons to failed_df for debugging
        if failure_log:
            flog_df = (
                pd.DataFrame(failure_log)
                .groupby("index")["message"]
                .apply(lambda msgs: " | ".join(msgs))
                .rename("_validation_errors")
            )
            if not report.failed_df.empty:
                report.failed_df = report.failed_df.join(flog_df, how="left")

        logger.info(report.summary())
        return report
