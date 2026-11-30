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
