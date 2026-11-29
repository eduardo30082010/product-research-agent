from pathlib import Path

import pytest

from pra.config import ConfigError, assert_plan_billing, load_settings


def test_defaults_match_spec():
    s = load_settings(Path("does-not-exist.toml"))
    assert s.costs.us_duty_rate == 0.30
    assert s.costs.br_import_tax_rate == 0.60
    assert s.costs.br_icms_rate == 0.17
    assert s.costs.payment_fee_rate == 0.04
    assert s.costs.return_allowance_rate == 0.05
    assert s.thresholds.min_margin == 0.50
    assert s.thresholds.max_break_even_roas == 2.5
    assert s.thresholds.price_us == (25, 120)
    assert s.thresholds.price_br == (80, 500)
    assert s.thresholds.max_weight_kg == 2.0
    assert (s.thresholds.max_days_us, s.thresholds.max_days_br) == (12, 15)
    assert s.thresholds.min_stock == 200
    assert s.caps.deep_dives == 15 and s.caps.web_searches == 40
    assert s.caps.youtube_products == 24 and s.caps.picks_per_list == 5
    assert s.caps.ad_test_budget_usd == 50
    assert s.models.extract == "claude-haiku-5-5"
    assert s.models.research == "claude-sonnet-5-5"
    assert s.models.critic == "claude-opus-5-5"
    assert "bluetooth" in s.exclusion_keywords and "battery" in s.exclusion_keywords


def test_toml_overrides_one_field(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text("[costs]\nus_duty_rate = 0.25\n")
    s = load_settings(p)
    assert s.costs.us_duty_rate == 0.25
    assert s.costs.br_icms_rate == 0.17


def test_api_key_guard(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        assert_plan_billing()


def test_api_key_guard_passes_when_unset(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert_plan_billing()
