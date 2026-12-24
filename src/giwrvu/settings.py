import tomllib
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEPARATE_MODIFIERS = ("by_situation", "59", "XS")
DEFAULT_SHEET_CONTEXTS = {
    "ERCP": "ercp",
    "EUS": "eus",
    "EGD": "egd",
    "Colonoscopy": "colon",
    "Flex sig": "sig",
}


@dataclass(frozen=True, kw_only=True)
class CodingSettings:
    separate_service_modifier: str = "59"
    modifier_51: str = "on"
    default_eus_extent: str = "complete"
    default_scope: str = "egd"
    ercp_image_interpretation_default: bool = True
    ercp_sweep_default: bool = True
    ercp_sphincterotomy_default: bool = True
    # A fallback value alone does not tell us the user chose it.
    saved_defaults: frozenset[str] = frozenset()

    def __post_init__(self):
        if self.separate_service_modifier not in SEPARATE_MODIFIERS:
            raise ValueError("separate_service_modifier must be by_situation, 59 or XS")
        if self.modifier_51 not in ("on", "off"):
            raise ValueError("modifier_51 must be on or off")
        for key in (
            "ercp_image_interpretation_default",
            "ercp_sweep_default",
            "ercp_sphincterotomy_default",
        ):
            if not isinstance(getattr(self, key), bool):
                raise TypeError(f"{key} must be a boolean")
        if not isinstance(self.default_eus_extent, str) or not isinstance(
            self.default_scope, str
        ):
            raise TypeError("default_eus_extent and default_scope must be strings")


@dataclass(frozen=True, kw_only=True)
class FeedbackCheck:
    corrections: int = 3
    quiet_days: int = 14
    failure_days: int = 2
    training_gold: int = 200
    holdout_gold: int = 50
    last_retrain: str = ""

    def __post_init__(self):
        for count in (
            self.corrections,
            self.quiet_days,
            self.failure_days,
            self.training_gold,
            self.holdout_gold,
        ):
            if type(count) is not int or count < 1:
                raise ValueError("Feedback thresholds must be positive whole numbers.")
        if (
            self.last_retrain != ""
            and date.fromisoformat(self.last_retrain).isoformat() != self.last_retrain
        ):
            raise ValueError("Use YYYY-MM-DD for the last retrain.")


@dataclass(frozen=True, repr=False)
class Settings(CodingSettings):
    fee_schedule_release: str
    credit_mode: str
    date_precision: str
    # Legacy TOML values remain readable for older clients. Month only uses the database.
    rate_per_wrvu: Decimal | None = None
    incentive_share: Decimal | None = None
    base_salary: Decimal | None = None
    avg_weekly_wrvu_prior_year: Decimal | None = None
    sheet_contexts: dict[str, str] = field(default_factory=DEFAULT_SHEET_CONTEXTS.copy)
    feedback_check: FeedbackCheck = field(default_factory=FeedbackCheck)


def pin_date_precision(db, new_log, data, root=PROJECT_ROOT):
    """Save the log's own fallback once, including during a staged restore."""
    if db.execute(
        "SELECT 1 FROM app_settings WHERE name='desktop.precision'"
    ).fetchone():
        return
    # Before full dates became the default, skipping Setup meant month, even
    # for an empty log. A local settings file overrode that fallback.
    precision = "month"
    if new_log or (data / "settings.toml").exists():
        precision = load_settings(root, data=data).date_precision
    db.execute(
        "INSERT OR IGNORE INTO app_settings VALUES ('desktop.precision', ?)",
        (precision,),
    )


def load_settings(
    root: Path = PROJECT_ROOT, *, example: bool = False, data: Path | None = None
) -> Settings:
    """Use the example only when the local settings file is absent."""
    path = (data if data is not None else root / "private/data") / "settings.toml"
    if example or not path.exists():
        path = root / "sample/settings.example.toml"
    with path.open("rb") as source:
        values = tomllib.load(source, parse_float=Decimal)

    release = values.get("fee_schedule_release")
    if not isinstance(release, str) or not release.strip():
        raise ValueError("fee_schedule_release must be a nonempty string")
    if values.get("credit_mode") not in ("full", "modifier_adjusted"):
        raise ValueError("credit_mode must be full or modifier_adjusted")
    if values.get("date_precision") not in ("day", "month", "year"):
        raise ValueError("date_precision must be day, month or year")

    for key in (
        "rate_per_wrvu",
        "incentive_share",
        "base_salary",
        "avg_weekly_wrvu_prior_year",
    ):
        if key not in values:
            continue
        value = values[key]
        # TOML whole numbers bypass parse_float. Exclude booleans, a subclass of int.
        if type(value) is int:
            value = Decimal(value)
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError(f"{key} must be a finite number")
        values[key] = value
    if "incentive_share" in values and not 0 <= values["incentive_share"] <= Decimal(
        "0.05"
    ):
        raise ValueError("incentive_share must be between 0 and 0.05")

    sheets = values.get("sheet_contexts", {})
    if not isinstance(sheets, dict) or any(
        not key.strip() or value not in DEFAULT_SHEET_CONTEXTS.values()
        for key, value in sheets.items()
    ):
        raise ValueError("sheet_contexts must map sheet names to known procedure types")
    values["sheet_contexts"] = DEFAULT_SHEET_CONTEXTS | sheets
    values["feedback_check"] = FeedbackCheck(**values.get("feedback_check", {}))
    values["saved_defaults"] = frozenset(
        {"default_eus_extent", "ercp_image_interpretation_default"} & values.keys()
    )
    return Settings(**values)
