"""The `pra` command line: the check-keys report and the ml-auth hand-off."""

from pathlib import Path

import pytest
from dotenv import dotenv_values

from pra import cli, ml_auth

NAMES = ("CJ_API_KEY", "YOUTUBE_API_KEY", "ML_CLIENT_ID", "ML_CLIENT_SECRET", "ML_REDIRECT_URI", "ML_REFRESH_TOKEN",
         "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "PRA_N8N_WEBHOOK_URL", "PRA_N8N_SECRET")
EXAMPLE = """# Copy to .env and fill in. Never commit .env.
# Do NOT set ANTHROPIC_API_KEY: the agent uses your Claude Pro sign-in.
CJ_API_KEY=
YOUTUBE_API_KEY=
ML_CLIENT_ID=
ML_CLIENT_SECRET=
# Must equal the redirect URI registered for your Mercado Livre app.
ML_REDIRECT_URI=https://localhost/
ML_REFRESH_TOKEN=
EBAY_CLIENT_ID=
EBAY_CLIENT_SECRET=
PRA_N8N_WEBHOOK_URL=
PRA_N8N_SECRET=
"""
VALUES = {
    "CJ_API_KEY": "cjValue0001", "YOUTUBE_API_KEY": "ytValue0002", "ML_CLIENT_ID": "mlIdValue0003",
    "ML_CLIENT_SECRET": "mlSecretValue0004", "ML_REDIRECT_URI": "https://example.test/cb0005",
    "ML_REFRESH_TOKEN": "TG-refreshValue0006", "PRA_N8N_WEBHOOK_URL": "http://localhost:5678/webhook/t0008",
    "PRA_N8N_SECRET": "n8nSecretValue0009", "EBAY_CLIENT_ID": "ebayIdValue0010",
    "EBAY_CLIENT_SECRET": "ebaySecretValue0011",
}
ANTHROPIC_VALUE = "sk-ant-fixtureValue0007"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """check-keys loads .env into os.environ; start without these names and restore them afterwards."""
    for name in (*NAMES, "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "placeholder")  # teardown now restores the original state, set or not
        monkeypatch.delenv(name)


@pytest.fixture
def paths(tmp_path):
    example = tmp_path / ".env.example"
    example.write_text(EXAMPLE, encoding="utf-8")
    return tmp_path / ".env", example, tmp_path / "data" / "ml_token.json"


def write_env(path: Path, values: dict[str, str]) -> None:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


def check(paths, capsys) -> tuple[int, list[str]]:
    env, example, token = paths
    code = cli.check_keys(env_path=env, example_path=example, token_path=token)
    out = capsys.readouterr()
    assert out.err == ""
    return code, out.out.splitlines()


def token_line(lines: list[str]) -> str:
    [line] = [line for line in lines if "ml_token.json" in line]
    return line


def test_check_keys_all_set_prints_no_values(paths, capsys):
    write_env(paths[0], VALUES)
    code, lines = check(paths, capsys)
    assert code == 0
    assert [f"{name}: set" for name in NAMES] == [line for line in lines if line.startswith(NAMES)]
    for value in VALUES.values():
        assert all(value not in line for line in lines)
    assert ": not found" in token_line(lines)
    assert not any("WARNING" in line for line in lines)


def test_check_keys_blank_counts_as_missing(paths, capsys):
    write_env(paths[0], {"CJ_API_KEY": "cjValue0001", "YOUTUBE_API_KEY": "ytValue0002",
                         "ML_CLIENT_ID": "   ", "ML_CLIENT_SECRET": '""'})
    code, lines = check(paths, capsys)
    assert code == 0  # Mercado Livre is optional
    assert {"CJ_API_KEY: set", "YOUTUBE_API_KEY: set", "ML_CLIENT_ID: missing", "ML_CLIENT_SECRET: missing",
            "ML_REDIRECT_URI: missing", "ML_REFRESH_TOKEN: missing"} <= set(lines)


@pytest.mark.parametrize("absent", ["CJ_API_KEY", "YOUTUBE_API_KEY"])
def test_check_keys_fails_without_a_key_the_run_needs(paths, capsys, absent):
    write_env(paths[0], {k: v for k, v in VALUES.items() if k != absent})
    code, lines = check(paths, capsys)
    assert code == 1
    assert f"{absent}: missing" in lines
    assert any(absent in line and "needs" in line for line in lines if not line.startswith(absent))


def test_check_keys_without_env_file(paths, capsys):
    code, lines = check(paths, capsys)
    assert code == 1
    assert {f"{name}: missing" for name in NAMES} <= set(lines)
    assert any(".env" in line and "Copy .env.example" in line for line in lines)


def test_check_keys_explains_a_utf16_env_file(paths, capsys):
    """PowerShell 5.1's > and Out-File write UTF-16, which python-dotenv cannot read."""
    paths[0].write_bytes("".join(f"{k}={v}\r\n" for k, v in VALUES.items()).encode("utf-16"))
    code, lines = check(paths, capsys)
    assert code == 1
    [warning] = [line for line in lines if line.startswith("WARNING")]
    assert "UTF-8" in warning
    assert "CJ_API_KEY: missing" in lines
    for value in VALUES.values():
        assert all(value not in line for line in lines)


def test_check_keys_counts_the_process_environment(paths, capsys, monkeypatch):
    """Like `pra run`, .env does not override variables that are already set (override=False)."""
    write_env(paths[0], {"CJ_API_KEY": ""})
    monkeypatch.setenv("CJ_API_KEY", "cjValue0001")
    monkeypatch.setenv("YOUTUBE_API_KEY", "ytValue0002")
    code, lines = check(paths, capsys)
    assert code == 0 and "CJ_API_KEY: set" in lines and "YOUTUBE_API_KEY: set" in lines


@pytest.mark.parametrize("where", ["env file", "environment"])
def test_check_keys_warns_about_anthropic_api_key(paths, capsys, monkeypatch, where):
    values = dict(VALUES)
    if where == "env file":
        values["ANTHROPIC_API_KEY"] = ANTHROPIC_VALUE
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_VALUE)
    write_env(paths[0], values)
    code, lines = check(paths, capsys)
    assert code == 0  # a warning, not a failure
    [warning] = [line for line in lines if line.startswith("WARNING")]
    assert "ANTHROPIC_API_KEY" in warning and "Pro plan" in warning
    assert all(ANTHROPIC_VALUE not in line for line in lines)


@pytest.mark.parametrize(("name", "value"), [
    ("ANTHROPIC_AUTH_TOKEN", "authTokenValue0009"),
    ("ANTHROPIC_BASE_URL", "http://127.0.0.1:9/baseUrlValue0010"),
    ("CLAUDE_CODE_USE_VERTEX", "1"),
])
@pytest.mark.parametrize("where", ["env file", "environment"])
def test_check_keys_warning_names_the_billing_variable_found(paths, capsys, monkeypatch, name, value, where):
    values = dict(VALUES)
    if where == "env file":
        values[name] = value
    else:
        monkeypatch.setenv(name, value)
    write_env(paths[0], values)
    code, lines = check(paths, capsys)
    assert code == 0  # a warning, not a failure
    [warning] = [line for line in lines if line.startswith("WARNING")]
    assert name in warning and "ANTHROPIC_API_KEY" not in warning
    assert "'pra run' refuses to start" in warning
    if len(value) > 1:
        assert all(value not in line for line in lines)


def test_check_keys_sees_the_mercado_livre_sign_in_file(paths, capsys):
    write_env(paths[0], VALUES)
    paths[2].parent.mkdir(parents=True)
    paths[2].write_text('{"refresh_token": "TG-savedValue0008"}', encoding="utf-8")
    code, lines = check(paths, capsys)
    line = token_line(lines)
    assert code == 0 and ": found" in line and "not found" not in line
    assert all("TG-savedValue0008" not in line for line in lines)


def test_check_keys_without_example_file_checks_the_standard_names(paths, capsys):
    env, example, token = paths
    example.unlink()
    write_env(env, VALUES)
    code, lines = check(paths, capsys)
    assert code == 0
    assert [f"{name}: set" for name in NAMES] == [line for line in lines if line.startswith(NAMES)]


def test_env_example_lists_the_standard_keys_and_the_default_redirect_uri():
    values = dotenv_values(cli.ENV_EXAMPLE_PATH)
    assert list(values) == list(cli.STANDARD_KEYS) == list(NAMES)
    assert values["ML_REDIRECT_URI"] == "https://localhost/"
    assert all(not values[name] for name in NAMES if name != "ML_REDIRECT_URI")


def test_cli_check_keys_command(paths, capsys, monkeypatch):
    env, example, token = paths
    write_env(env, {"CJ_API_KEY": "cjValue0001"})
    monkeypatch.setattr(cli, "ENV_PATH", env)
    monkeypatch.setattr(cli, "ENV_EXAMPLE_PATH", example)
    monkeypatch.setattr(cli, "TOKEN_PATH", token)
    with pytest.raises(SystemExit) as done:
        cli.main(["check-keys"])
    assert done.value.code == 1
    assert "YOUTUBE_API_KEY: missing" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(("argv", "passed"), [(["ml-auth"], []), (["ml-auth", "--no-pkce"], ["--no-pkce"])])
def test_cli_ml_auth_command(monkeypatch, argv, passed):
    calls = []

    def fake_main(args):
        calls.append(args)
        return 0

    monkeypatch.setattr(ml_auth, "main", fake_main)
    with pytest.raises(SystemExit) as done:
        cli.main(argv)
    assert done.value.code == 0 and calls == [passed]


def test_cli_help_lists_every_command(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert all(command in out for command in ("spike", "run", "ml-auth", "check-keys"))


@pytest.fixture
def deep_env(tmp_path, monkeypatch):
    from datetime import date, datetime, timedelta

    from pra import db, pipeline
    from test_report import pick

    monkeypatch.setattr(pipeline, "ENV_PATH", tmp_path / "missing.env")
    monkeypatch.setattr(pipeline, "DB_PATH", tmp_path / "pra.db")
    monkeypatch.setattr(pipeline, "REPORTS_DIR", tmp_path / "reports")
    conn = db.connect(tmp_path / "pra.db")
    ids = []
    for back, name in ((2, "Foam Roller"), (1, "Posture Corrector")):
        run = db.start_or_resume_run(conn, datetime.combine(date.today() - timedelta(days=back), datetime.min.time()))
        ids.append(db.save_pick(conn, run.id, pick(name)))
        db.finish_run(conn, run.id, "done")
    conn.close()
    return ids


def test_deep_lists_recent_picks(deep_env, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["deep"])
    out = capsys.readouterr().out
    assert e.value.code == 0
    assert out.index("Posture Corrector") < out.index("Foam Roller")  # newest first
    assert all(str(i) in out for i in deep_env) and "US" in out


def test_deep_unknown_id_exits_2(deep_env, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["deep", "999"])
    assert e.value.code == 2 and "999" in capsys.readouterr().out


def test_deep_usage_limit_exits_75(deep_env, monkeypatch, capsys):
    from pra import deep
    from pra.llm import UsageLimitError

    async def limited(*args, **kwargs):
        raise UsageLimitError("limit reached")

    monkeypatch.setattr(deep, "deep_research", limited)
    with pytest.raises(SystemExit) as e:
        cli.main(["deep", str(deep_env[0])])
    assert e.value.code == 75 and "usage limit" in capsys.readouterr().out.lower()


def test_deep_broken_settings_is_one_line(deep_env, tmp_path, monkeypatch, capsys):
    from pra import pipeline

    bad = tmp_path / "settings.toml"
    bad.write_text("[thresholds\n", encoding="utf-8")
    monkeypatch.setattr(pipeline, "SETTINGS_PATH", bad)
    with pytest.raises(SystemExit) as e:
        cli.main(["deep", str(deep_env[0])])
    out = capsys.readouterr()
    assert e.value.code == 78
    assert "settings" in out.out and "Traceback" not in out.out + out.err


def test_deep_skips_an_unreadable_saved_pick(deep_env, tmp_path, capsys):
    import sqlite3

    from pra import pipeline

    conn = sqlite3.connect(pipeline.DB_PATH)
    with conn:
        conn.execute("UPDATE picks SET json = '{}' WHERE id = ?", (deep_env[0],))
    conn.close()
    with pytest.raises(SystemExit) as e:
        cli.main(["deep"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "Posture Corrector" in out
    assert "1 saved pick could not be read" in out
    with pytest.raises(SystemExit) as e:
        cli.main(["deep", str(deep_env[0])])
    assert e.value.code == 2 and "cannot be read" in capsys.readouterr().out
