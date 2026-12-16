"""Shared test setup.

A test process started from a terminal inside the Claude desktop app inherits that app's
ANTHROPIC_BASE_URL (and possibly other Claude variables), which config.assert_plan_billing
refuses. Every test therefore starts without the variables the billing guard checks; a test
that needs one sets it itself.
"""

from __future__ import annotations

import pytest

BILLING_GUARD_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)


@pytest.fixture(autouse=True)
def _no_billing_guard_variables(monkeypatch):
    for name in BILLING_GUARD_VARIABLES:
        # Set, then delete: monkeypatch then restores the original state after the test even
        # when the test (or a .env file it loads) sets the variable again.
        monkeypatch.setenv(name, "set-by-conftest")
        monkeypatch.delenv(name)


WEBHOOK_VARIABLES = ("PRA_N8N_WEBHOOK_URL", "PRA_N8N_SECRET")


@pytest.fixture(autouse=True)
def _no_real_env_file(monkeypatch, tmp_path):
    """Run from the main folder, a test would load the owner's .env and post to the real n8n
    webhook, sending fake run alerts to Telegram. Every test starts with no .env and no webhook
    settings; a test that needs either sets it itself."""
    from pra import cli, ml_auth, pipeline

    for module in (pipeline, cli, ml_auth):
        monkeypatch.setattr(module, "ENV_PATH", tmp_path / "no-such.env")
    for name in WEBHOOK_VARIABLES:
        monkeypatch.setenv(name, "set-by-conftest")
        monkeypatch.delenv(name)
