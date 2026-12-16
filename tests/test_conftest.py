"""The shared test setup keeps tests away from the owner's real .env and n8n webhook."""

import os

from pra import cli, ml_auth, pipeline


def test_tests_never_read_the_real_env_file():
    for module in (pipeline, cli, ml_auth):
        assert module.ENV_PATH != module.ROOT / ".env"
        assert not module.ENV_PATH.exists()


def test_tests_start_without_webhook_settings():
    assert "PRA_N8N_WEBHOOK_URL" not in os.environ
    assert "PRA_N8N_SECRET" not in os.environ
