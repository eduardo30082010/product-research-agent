"""Settings with defaults copied from the design spec, plus TOML overrides."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = ROOT / "config" / "settings.toml"


class ConfigError(Exception):
    """Configuration that would break a spec constraint."""


class Costs(BaseModel):
    us_duty_rate: float = 0.30
    br_import_tax_rate: float = 0.60
    br_icms_rate: float = 0.17
    payment_fee_rate: float = 0.04
    return_allowance_rate: float = 0.05


class Thresholds(BaseModel):
    min_margin: float = 0.50
    max_break_even_roas: float = 2.5
    price_us: tuple[float, float] = (25, 120)
    price_br: tuple[float, float] = (80, 500)
    max_weight_kg: float = 2.0
    max_days_us: int = 12
    max_days_br: int = 15
    min_stock: int = 200


class Caps(BaseModel):
    deep_dives: int = 15
    web_searches: int = 40
    youtube_products: int = 24
    picks_per_list: int = 5
    ad_test_budget_usd: float = 50


class Models(BaseModel):
    extract: str = "claude-haiku-5-5"
    research: str = "claude-sonnet-5-5"
    critic: str = "claude-opus-5-5"


DEFAULT_EXCLUSION_KEYWORDS = [
    "battery", "lithium", "rechargeable", "bluetooth", "wireless", "wifi", "wi-fi",
    "rf", "usb-c charging", "supplement", "capsule", "serum", "cream", "lotion",
    "baby", "infant", "toddler", "glass", "ceramic", "porcelain", "shirt", "pants",
    "dress", "shoe", "size", "knife", "blade",
]


class Settings(BaseModel):
    costs: Costs = Field(default_factory=Costs)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    caps: Caps = Field(default_factory=Caps)
    models: Models = Field(default_factory=Models)
    exclusion_keywords: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUSION_KEYWORDS))
    seed_keywords: dict[str, list[str]] = Field(default_factory=lambda: {
        "home": ["kitchen organizer", "storage", "cleaning tool", "home decor"],
        "fitness": ["resistance band", "yoga", "massage", "workout"],
        "electronics_accessory": ["phone stand", "cable organizer", "laptop stand", "monitor mount"],
    })
    mercadolivre_categories: dict[str, str] = Field(default_factory=dict)


def load_settings(path: Path | None = None) -> Settings:
    """Load defaults, then apply overrides from the TOML file if it exists."""
    path = path or DEFAULT_SETTINGS_PATH
    data: dict = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
    if "mercadolivre" in data:
        data["mercadolivre_categories"] = data.pop("mercadolivre").get("categories", {})
    return Settings.model_validate(data)


def assert_plan_billing() -> None:
    """Refuse to run if an API key would bill the Claude API instead of the Pro plan."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        raise ConfigError(
            "ANTHROPIC_API_KEY is set. Unset it: this agent must use your Claude Pro "
            "sign-in, and an API key would bill the Claude API instead."
        )
