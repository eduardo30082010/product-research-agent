import codecs
from pathlib import Path

import pytest

from pra import config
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


def test_guard_refuses_an_auth_token(monkeypatch):
    # Claude Code sends ANTHROPIC_AUTH_TOKEN as a bearer token instead of the Pro sign-in.
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-for-tests")
    with pytest.raises(ConfigError, match="ANTHROPIC_AUTH_TOKEN") as refused:
        assert_plan_billing()
    assert "token-for-tests" not in str(refused.value)


@pytest.mark.parametrize("name", ["CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"])
@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "on"])
def test_guard_refuses_a_cloud_provider_switch(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        assert_plan_billing()


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_guard_ignores_a_cloud_provider_switch_that_is_off(monkeypatch, value):
    for name in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        monkeypatch.setenv(name, value)
    assert_plan_billing()


def test_guard_refuses_a_base_url_and_says_where_to_run(monkeypatch):
    # A terminal inside the Claude desktop app passes its own ANTHROPIC_BASE_URL to the agent.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9/for-tests")
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as refused:
        assert_plan_billing()
    message = str(refused.value)
    assert "PowerShell" in message and "Task Scheduler" in message and "Claude desktop app" in message
    assert "127.0.0.1" not in message


def test_guard_names_every_variable_it_found(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    with pytest.raises(ConfigError) as refused:
        assert_plan_billing()
    assert "ANTHROPIC_API_KEY" in str(refused.value) and "ANTHROPIC_BASE_URL" in str(refused.value)
    assert config.billing_variables() == ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"]


def test_settings_file_with_a_byte_order_mark(tmp_path):
    # Notepad can save UTF-8 with a byte order mark; that must not fail every run.
    p = tmp_path / "s.toml"
    p.write_bytes(codecs.BOM_UTF8 + b"[costs]\nus_duty_rate = 0.25\n")
    s = load_settings(p)
    assert s.costs.us_duty_rate == 0.25


def test_default_cj_categories_cover_every_product_category():
    s = load_settings(Path("does-not-exist.toml"))
    assert set(s.cj_categories) == {"home", "fitness", "electronics_accessory"}
    ids = [cid for group in s.cj_categories.values() for cid in group.values()]
    assert len(ids) == len(set(ids)) == 9 and all(ids)
    assert s.cj_cost_usd == (6, 30)


def test_cj_categories_from_toml(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text('cj_cost_usd = [8, 20]\n[cj_categories.home]\n"Kitchen Storage" = "K-1"\n', encoding="utf-8")
    s = load_settings(path)
    assert s.cj_categories == {"home": {"Kitchen Storage": "K-1"}} and s.cj_cost_usd == (8, 20)
