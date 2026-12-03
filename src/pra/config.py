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
    # CJ categories whose newest products become leads: name and id from CJ's product/getCategory.
    cj_categories: dict[str, dict[str, str]] = Field(default_factory=lambda: {
        "home": {
            "Kitchen Storage": "56845C3D-4D9E-4729-B5D4-6D7DE310C031",
            "Bathroom Storage": "B62EE40F-7650-4715-A7A5-BA227540593C",
            "Cooking Tools": "E448A723-43DC-4BD8-A9AD-2FB9699338B4",
            "Home Office Storage": "87CF251F-8D11-4DE0-A154-9694D9858EB3",
        },
        "fitness": {
            "Fitness & Bodybuilding": "C20B25A2-348C-48C8-A2C8-FE33749A40DE",
            "Sports Accessories": "79F47CD1-F813-4B4D-8D21-2B35966FBA66",
        },
        "electronics_accessory": {
            "Holders & Stands": "9170B3F9-5B9C-4C39-8CD6-7DC00E481D47",
            "Tablet Accessories": "EDC3EDAF-1ED7-4776-8416-E9F8F0A5B4C6",
            "Camera & Photo Accessories": "A2B55BEF-9B7D-44A0-8E80-A14FFFBBBD94",
        },
    })
    cj_cost_usd: tuple[float, float] = (6, 30)  # supplier cost: the band for leads; its floor for every CJ offer
    mercadolivre_categories: dict[str, str] = Field(default_factory=dict)


def load_settings(path: Path | None = None) -> Settings:
    """Load defaults, then apply overrides from the TOML file if it exists.

    The file may start with a UTF-8 byte order mark, which Notepad can write.
    """
    path = path or DEFAULT_SETTINGS_PATH
    data: dict = {}
    if path.exists():
        data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
    if "mercadolivre" in data:
        data["mercadolivre_categories"] = data.pop("mercadolivre").get("categories", {})
    return Settings.model_validate(data)


# Environment variables that make Claude Code bill or route model calls somewhere other than
# the owner's Pro plan sign-in, each with the reason given when it is found.
_REMOVE = "Remove it from .env and from your Windows environment variables"
_REFUSE_WHEN_SET = {
    "ANTHROPIC_API_KEY": (
        f"ANTHROPIC_API_KEY is set. {_REMOVE}: this agent must use your Claude Pro sign-in, and an "
        "API key would bill the Claude API instead."
    ),
    "ANTHROPIC_AUTH_TOKEN": (
        f"ANTHROPIC_AUTH_TOKEN is set. {_REMOVE}: this agent must use your Claude Pro sign-in, and "
        "this token would send Claude calls to another account or bill the Claude API instead."
    ),
    "ANTHROPIC_BASE_URL": (
        "ANTHROPIC_BASE_URL is set, so Claude calls would not go to your Claude Pro sign-in. A "
        "terminal inside the Claude desktop app sets it: run the agent from a normal PowerShell "
        "window or Task Scheduler, not from a terminal inside the Claude desktop app. If you set "
        f"it yourself: {_REMOVE[0].lower()}{_REMOVE[1:]}."
    ),
}
_REFUSE_WHEN_ON = {
    "CLAUDE_CODE_USE_BEDROCK": (
        f"CLAUDE_CODE_USE_BEDROCK is set. {_REMOVE}: it sends Claude calls to Amazon Bedrock, "
        "billed outside your Claude Pro plan."
    ),
    "CLAUDE_CODE_USE_VERTEX": (
        f"CLAUDE_CODE_USE_VERTEX is set. {_REMOVE}: it sends Claude calls to Google Vertex AI, "
        "billed outside your Claude Pro plan."
    ),
    "CLAUDE_CODE_USE_FOUNDRY": (
        f"CLAUDE_CODE_USE_FOUNDRY is set. {_REMOVE}: it sends Claude calls to Microsoft Foundry, "
        "billed outside your Claude Pro plan."
    ),
}
_ON = frozenset({"1", "true", "yes", "on"})  # the values Claude Code reads as on


def billing_variables() -> list[str]:
    """Names of the set environment variables that would move Claude calls off the Pro plan."""
    found = [name for name in _REFUSE_WHEN_SET if os.environ.get(name)]
    found += [name for name in _REFUSE_WHEN_ON
              if (os.environ.get(name) or "").strip().lower() in _ON]
    return found


def assert_plan_billing() -> None:
    """Refuse to run if a variable would bill or route Claude calls outside the Pro plan.

    Refused: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ANTHROPIC_BASE_URL set to anything,
    and CLAUDE_CODE_USE_BEDROCK, CLAUDE_CODE_USE_VERTEX or CLAUDE_CODE_USE_FOUNDRY turned on.
    The message names every variable found, never its value.
    """
    reasons = {**_REFUSE_WHEN_SET, **_REFUSE_WHEN_ON}
    found = billing_variables()
    if found:
        raise ConfigError(" ".join(reasons[name] for name in found))
