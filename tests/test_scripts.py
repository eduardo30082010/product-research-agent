"""Checks for the Windows scripts (scripts/*.ps1) and the setup guide (README.md).

The PowerShell tests never register or remove the real task. They run register_task.ps1 only
with -DryRun, and every run goes through GUARD, which replaces the Task Scheduler commands
that change tasks with stubs that fail. They skip when a task named ProductResearchAgent
already exists, and they check afterwards that no task was created. They also skip when
ANTHROPIC_API_KEY is set for the Windows user or the machine, because the scripts refuse to
run then by design.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from pra.config import Caps
from pra.sources.youtube import WINDOW_DAYS

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "scripts" / "register_task.ps1"
RUN_NOW = ROOT / "scripts" / "run_now.ps1"
SCRIPTS = [REGISTER, RUN_NOW]
README = ROOT / "README.md"
ENV_EXAMPLE = ROOT / ".env.example"
TASK_NAME = "ProductResearchAgent"
FAKE_API_KEY = "fake-anthropic-key-for-tests-0001"
YOUTUBE_UNITS_PER_CALL = 100  # search.list costs 100 quota units per call


def _find_powershell() -> str | None:
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    if found:
        return found
    fallback = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    fallback = fallback / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(fallback) if fallback.is_file() else None


POWERSHELL = _find_powershell() if sys.platform == "win32" else None
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None, reason="Windows PowerShell (powershell.exe) is not available"
)


# --- helpers -------------------------------------------------------------------------------

def _decode(raw: bytes) -> str:
    # Windows PowerShell writes redirected output in the console (OEM) code page.
    return raw.decode("oem" if sys.platform == "win32" else "utf-8", errors="replace")


def _powershell(args: list[str], *, env: dict[str, str] | None = None,
                cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", *args],
        capture_output=True, stdin=subprocess.DEVNULL, env=env, cwd=cwd, timeout=180,
    )


# Runs $env:PRA_TEST_SCRIPT with the switches named in $env:PRA_TEST_SWITCHES. Every Task
# Scheduler command that changes a task is first replaced by a stub that throws, so even a
# broken -DryRun cannot register or remove a real task. The module is imported first because
# loading it later would hide the stubs again.
GUARD = (
    "Import-Module ScheduledTasks; "
    "foreach ($verb in 'Register', 'Unregister', 'Set', 'Start', 'Stop', 'Enable', 'Disable') { "
    "Set-Item -Path ('function:' + $verb + '-ScheduledTask') "
    "-Value { throw 'blocked by tests/test_scripts.py' } }; "
    "$switches = @{}; "
    "foreach ($name in ($env:PRA_TEST_SWITCHES -split ',')) { if ($name) { $switches[$name] = $true } }; "
    "& $env:PRA_TEST_SCRIPT @switches; "
    "exit $LASTEXITCODE"
)


def _run_script(script: Path, *switches: str, env: dict[str, str], cwd: Path) -> tuple[int, str]:
    """Run a script with -ExecutionPolicy Bypass, as the README does, behind GUARD."""
    env = dict(
        env,
        PRA_TEST_SCRIPT=str(script),
        PRA_TEST_SWITCHES=",".join(s.lstrip("-") for s in switches),
    )
    proc = _powershell(["-ExecutionPolicy", "Bypass", "-Command", GUARD], env=env, cwd=cwd)
    return proc.returncode, _decode(proc.stdout) + _decode(proc.stderr)


def _task_exists() -> bool:
    proc = _powershell([
        "-Command",
        f"if (Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue)"
        " { 'present' } else { 'absent' }",
    ])
    answer = _decode(proc.stdout).strip()
    assert answer in ("present", "absent"), _decode(proc.stdout) + _decode(proc.stderr)
    return answer == "present"


def _api_key_set_for_user_or_machine() -> bool:
    """Read-only registry check; the value itself is never kept or shown."""
    import winreg

    places = [
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ]
    for hive, path in places:
        try:
            with winreg.OpenKey(hive, path) as key:
                if winreg.QueryValueEx(key, "ANTHROPIC_API_KEY")[0]:
                    return True
        except OSError:
            continue
    return False


@pytest.fixture(scope="module")
def no_real_task():
    """Skip every test that runs register_task.ps1 if the owner's task already exists."""
    if _task_exists():
        pytest.skip(f"a task named {TASK_NAME} already exists; not touching it")


@pytest.fixture(scope="module")
def no_api_key_outside_process():
    if _api_key_set_for_user_or_machine():
        pytest.skip("ANTHROPIC_API_KEY is set for the Windows user or machine; the scripts refuse")


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() != "ANTHROPIC_API_KEY"}


@pytest.fixture(scope="module")
def fake_uv(tmp_path_factory):
    """A stand-in uv on PATH, so the dry runs never depend on the real uv install."""
    bin_dir = tmp_path_factory.mktemp("fake-uv-bin")
    uv = bin_dir / "uv.cmd"
    uv.write_text("@exit /b 0\r\n", encoding="ascii")
    env = _clean_env()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return uv, env


@pytest.fixture(scope="module")
def register_dry_run(no_real_task, no_api_key_outside_process, fake_uv, tmp_path_factory):
    uv, env = fake_uv
    logs = ROOT / "data" / "logs"
    logs_existed = logs.exists()
    code, out = _run_script(REGISTER, "-DryRun", env=env, cwd=tmp_path_factory.mktemp("cwd"))
    return {
        "code": code,
        "out": out,
        "uv": uv,
        "task_after": _task_exists(),
        "logs_created": logs.exists() and not logs_existed,
    }


def _command_line(out: str) -> str:
    lines = [line for line in out.splitlines() if line.startswith("Command line:")]
    assert len(lines) == 1, out
    return lines[0][len("Command line:"):].strip()


# --- the PowerShell files ------------------------------------------------------------------

@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_are_plain_ascii(script):
    # Windows PowerShell 5.1 reads a file without a byte order mark as ANSI, so any
    # non-ASCII character (a dash or a quote mark from a word processor) can break it.
    assert script.read_bytes().isascii()


@needs_powershell
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_parse_in_windows_powershell(script):
    check = (
        "$tokens = $null; $errors = $null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        "$env:PRA_PS1_PATH, [ref]$tokens, [ref]$errors); "
        "'ERRORS=' + $errors.Count; "
        "foreach ($e in $errors) { 'line ' + $e.Extent.StartLineNumber + ': ' + $e.Message }"
    )
    env = dict(_clean_env(), PRA_PS1_PATH=str(script))
    proc = _powershell(["-Command", check], env=env)
    out = _decode(proc.stdout) + _decode(proc.stderr)
    assert proc.returncode == 0, out
    assert "ERRORS=0" in out.splitlines(), out


@needs_powershell
def test_guard_blocks_every_task_change(tmp_path):
    # Like the scripts, the probe reads tasks first (that loads the module), then tries to
    # change one. The changes would fail anyway if the guard did not work: invalid XML and an
    # unknown task name.
    probe = tmp_path / "probe.ps1"
    probe.write_text(
        "$ErrorActionPreference = 'Stop'\r\n"
        "$null = Get-ScheduledTask -TaskName 'PraGuardProbe' -ErrorAction SilentlyContinue\r\n"
        "$calls = { Register-ScheduledTask -TaskName 'PraGuardProbe' -Xml '<not-a-task/>' },\r\n"
        "         { Unregister-ScheduledTask -TaskName 'PraGuardProbe' -Confirm:$false }\r\n"
        "foreach ($call in $calls) {\r\n"
        "    try { & $call } catch { 'result: ' + $_.Exception.Message }\r\n"
        "}\r\n",
        encoding="ascii",
    )
    _, out = _run_script(probe, env=_clean_env(), cwd=tmp_path)
    assert out.count("result: blocked by tests/test_scripts.py") == 2, out


def test_register_script_holds_the_schedule_rules():
    text = REGISTER.read_text(encoding="ascii")
    required = {
        "task name": r"'ProductResearchAgent'",
        "Sunday": r"-DaysOfWeek\s+Sunday\b",
        "02:00": r"'02:00'",
        "RestartCount 4": r"-RestartCount\s+4\b",
        "Hours 5": r"-RestartInterval\s+\(New-TimeSpan\s+-Hours\s+5\)",
        "6 hour limit": r"-ExecutionTimeLimit\s+\(New-TimeSpan\s+-Hours\s+6\)",
        "missed run": r"-StartWhenAvailable\b",
        "one copy at a time": r"-MultipleInstances\s+IgnoreNew\b",
        # Task Scheduler's restart-on-failure acts only when a task cannot start, so the
        # retries come from the Sunday start repeating every 5 hours.
        "repeat every 5 hours": r"-RepetitionInterval\s+\(New-TimeSpan\s+-Hours\s+5\)",
        "repeat 4 more times": r"-RepetitionDuration\s+\(New-TimeSpan\s+-Hours\s+21\)",
        "repeats never stop a run": r"\.StopAtDurationEnd\s*=\s*\$false",
        "Interactive": r"-LogonType\s+Interactive\b",
        "ANTHROPIC_API_KEY": r"ANTHROPIC_API_KEY",
        "user scope": r"'User'",
        "machine scope": r"'Machine'",
        "uv lookup": r"Get-Command\s+uv\b",
        "-Unregister": r"\[switch\]\$Unregister\b",
        "-DryRun": r"\[switch\]\$DryRun\b",
    }
    missing = [name for name, pattern in required.items() if not re.search(pattern, text)]
    assert not missing


@needs_powershell
def test_register_dry_run_registers_nothing(register_dry_run):
    assert register_dry_run["code"] == 0, register_dry_run["out"]
    assert "nothing was registered" in register_dry_run["out"].lower()
    assert register_dry_run["task_after"] is False, "the dry run registered the task"
    assert register_dry_run["logs_created"] is False, "the dry run created data\\logs"


@needs_powershell
def test_register_dry_run_prints_the_command_line(register_dry_run):
    out = register_dry_run["out"]
    line = _command_line(out)
    logs = ROOT / "data" / "logs"
    assert re.match(r'"[^"]*\\cmd\.exe" /d /v:on /s /c "', line, re.IGNORECASE), line
    assert f'"{register_dry_run["uv"]}" run pra run >> "{logs}\\run-!PRA_DAY!.log" 2>&1' in line, line
    assert f'"{logs}\\run-!PRA_DAY!.done"' in line, line
    assert "Get-Date -Format yyyyMMdd" in line, line
    assert line.endswith('exit !PRA_RC!"'), line
    assert re.search(r"^Start in:\s+" + re.escape(str(ROOT)) + r"\s*$", out, re.MULTILINE), out
    for value in (
        "LogonType=Interactive", "DaysOfWeek=Sunday", "WeeksInterval=1", "T02:00:00",
        "RepetitionInterval=PT5H", "RepetitionDuration=PT21H", "StopAtDurationEnd=False",
        "RestartCount=4", "RestartInterval=PT5H", "ExecutionTimeLimit=PT6H",
        "StartWhenAvailable=True", "MultipleInstances=IgnoreNew",
    ):
        assert value in out, value


@needs_powershell
def test_run_now_dry_run_uses_the_same_command_and_log(register_dry_run, fake_uv, tmp_path):
    _, env = fake_uv
    code, out = _run_script(RUN_NOW, "-DryRun", "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    assert "nothing was run" in out.lower()
    assert _command_line(out) == _command_line(register_dry_run["out"])


@needs_powershell
@pytest.mark.parametrize(
    "script,args",
    [(REGISTER, ["-DryRun"]), (RUN_NOW, ["-DryRun", "-NoPause"])],
    ids=["register_task", "run_now"],
)
def test_scripts_refuse_when_api_key_is_set(no_real_task, fake_uv, tmp_path, script, args):
    _, env = fake_uv
    env = dict(env, ANTHROPIC_API_KEY=FAKE_API_KEY)
    code, out = _run_script(script, *args, env=env, cwd=tmp_path)
    assert code != 0, out
    assert "ANTHROPIC_API_KEY" in out
    assert FAKE_API_KEY not in out, "the script printed the key value"
    assert "Command line:" not in out
    assert not _task_exists()


@needs_powershell
def test_register_refuses_without_uv(no_real_task, no_api_key_outside_process, tmp_path):
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    env = _clean_env()
    env["PATH"] = os.pathsep.join(
        str(p) for p in (system / "System32", system, system / "System32" / "WindowsPowerShell" / "v1.0")
    )
    code, out = _run_script(REGISTER, "-DryRun", env=env, cwd=tmp_path)
    assert code != 0, out
    assert "uv was not found" in out
    assert not _task_exists()


@needs_powershell
def test_unregister_dry_run_changes_nothing(no_real_task, fake_uv, tmp_path):
    _, env = fake_uv
    code, out = _run_script(REGISTER, "-Unregister", "-DryRun", env=env, cwd=tmp_path)
    assert code == 0, out
    assert "not registered" in out.lower()
    assert not _task_exists()


# --- the command itself, run in a throwaway copy of the project ---------------------------

FAKE_UV_SCRIPT = "\r\n".join([
    "@echo off",
    "echo fake uv args: %*",
    'echo fake uv cwd: "%CD%"',
    "echo fake uv stderr line 1>&2",
    "exit /b %FAKE_UV_EXIT%",
]) + "\r\n"


@pytest.fixture
def sandbox_project(no_real_task, no_api_key_outside_process, tmp_path):
    """The two scripts in a project folder whose path has spaces, brackets and an ampersand,
    with a fake uv that prints a line to stdout and stderr and exits with FAKE_UV_EXIT."""
    project = tmp_path / "proj (x) & y"
    (project / "scripts").mkdir(parents=True)
    for script in SCRIPTS:
        shutil.copy(script, project / "scripts" / script.name)
    (project / "pyproject.toml").write_text('[project]\nname = "sandbox"\n', encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv.cmd").write_text(FAKE_UV_SCRIPT, encoding="ascii")
    env = _clean_env()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return project, env


def _today_files(project: Path) -> tuple[Path, Path]:
    logs = project / "data" / "logs"
    day = f"{date.today():%Y%m%d}"
    return logs / f"run-{day}.log", logs / f"run-{day}.done"


def _scheduled_command(project: Path, env: dict[str, str], cwd: Path) -> str:
    code, out = _run_script(project / "scripts" / REGISTER.name, "-DryRun", env=env, cwd=cwd)
    assert code == 0, out
    return _command_line(out)


def _start_like_task_scheduler(command: str, project: Path, env: dict[str, str]) -> int:
    # Task Scheduler starts cmd.exe with exactly this command line, in the project folder.
    proc = subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120)
    return proc.returncode


@needs_powershell
@pytest.mark.parametrize("exit_code", [75, 1], ids=["paused", "failed"])
def test_scheduled_command_keeps_the_exit_code_and_runs_again_on_the_next_start(
    sandbox_project, tmp_path, exit_code
):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = str(exit_code)
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env) == exit_code
    assert _start_like_task_scheduler(command, project, env) == exit_code  # the 5-hour repeat
    log, done = _today_files(project)
    assert sorted(p.name for p in log.parent.iterdir()) == [log.name]
    assert not done.exists()
    text = log.read_text(encoding="utf-8", errors="replace")
    assert text.count("fake uv args: run pra run") == 2
    assert text.count("fake uv stderr line") == 2
    assert text.count(f"Run ended with exit code {exit_code}.") == 2
    assert f'fake uv cwd: "{project}"' in text
    assert not _task_exists()


@needs_powershell
def test_scheduled_command_skips_once_the_day_has_a_finished_run(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env) == 0
    log, done = _today_files(project)
    assert done.exists()
    assert _start_like_task_scheduler(command, project, env) == 0  # the 5-hour repeat
    text = log.read_text(encoding="utf-8", errors="replace")
    assert text.count("fake uv args: run pra run") == 1
    assert text.count("Skipped: a run already finished today.") == 1


@needs_powershell
def test_run_now_runs_the_command_and_passes_on_the_exit_code(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "75"
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 75, out
    assert "usage limit" in out.lower()
    log, done = _today_files(project)
    assert "fake uv args: run pra run" in log.read_text(encoding="utf-8", errors="replace")
    assert not done.exists()


@needs_powershell
def test_run_now_does_not_start_a_second_run_on_the_same_day(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    run_now = project / "scripts" / RUN_NOW.name
    code, out = _run_script(run_now, "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    code, out = _run_script(run_now, "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    log, done = _today_files(project)
    assert "already finished today" in out
    assert str(done) in out
    assert log.read_text(encoding="utf-8", errors="replace").count("fake uv args: run pra run") == 1


# --- README --------------------------------------------------------------------------------

def _readme() -> str:
    return README.read_text(encoding="utf-8")


def _env_example_names() -> list[str]:
    names: list[str] = []
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*#?\s*([A-Z][A-Z0-9_]*)\s*=", line)
        if match and match.group(1) not in names:
            names.append(match.group(1))
    return names


def test_readme_names_every_env_variable():
    names = _env_example_names()
    assert {"CJ_API_KEY", "YOUTUBE_API_KEY"} <= set(names)
    text = _readme()
    missing = [n for n in [*names, "ML_REDIRECT_URI"] if not re.search(rf"\b{n}\b", text)]
    assert not missing


def test_readme_names_the_commands_and_scripts():
    text = _readme()
    for needed in (
        "uv sync", "uv run pra spike", "uv run pra check-keys", "uv run pra ml-auth",
        "scripts\\register_task.ps1", "scripts\\run_now.ps1", "-Unregister",
        "ANTHROPIC_API_KEY", "75",
    ):
        assert needed in text, needed


def test_readme_youtube_quota_matches_the_code():
    per_run = Caps().youtube_products * len(WINDOW_DAYS) * YOUTUBE_UNITS_PER_CALL
    text = _readme()
    assert f"{per_run:,}" in text
    assert "10,000" in text


SECRET_PATTERNS = {
    "Google API key": r"AIza[0-9A-Za-z_\-]{30,}",
    "Anthropic API key": r"sk-ant-[0-9A-Za-z_\-]{8,}",
    "sk- style key": r"\bsk-[0-9A-Za-z]{20,}",
    "Mercado Livre token": r"\b(?:APP_USR|TG)-[0-9A-Za-z\-]{10,}",
    "CJ API key": r"@api@[0-9A-Za-z]{8,}",
    "JSON web token": r"\beyJ[0-9A-Za-z_\-]{10,}\.[0-9A-Za-z_\-]{10,}",
    "long random string": r"\b(?=[0-9A-Za-z_\-]*\d)(?=[0-9A-Za-z_\-]*[A-Za-z])[0-9A-Za-z_\-]{32,}\b",
}
NOT_SECRET_VALUES = {"ML_REDIRECT_URI": {"https://localhost/", "https://www.google.com/"}}


def _leaked_secret_names(text: str) -> list[str]:
    """Names of real keys (from the environment or .env) whose value appears in text.

    Only names leave this function, so a failing test never prints a secret.
    """
    names = set(_env_example_names()) | {"ANTHROPIC_API_KEY"}
    names -= set(NOT_SECRET_VALUES)
    values = {n: os.environ.get(n, "") for n in names}
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in names:
                values[name.strip()] = value.strip().strip("'\"")
    return sorted(n for n, v in values.items() if len(v) >= 8 and v in text)


def test_readme_has_no_real_looking_secret():
    text = _readme()
    found = [label for label, pattern in SECRET_PATTERNS.items() if re.search(pattern, text)]
    assert not found
    assigned = []
    for name in [*_env_example_names(), "ML_REDIRECT_URI", "ANTHROPIC_API_KEY"]:
        for match in re.finditer(rf"\b{name}=(\S*)", text):
            value = match.group(1).strip("`'\".,;:)")
            if value and value not in NOT_SECRET_VALUES.get(name, set()):
                assigned.append(name)
    assert not assigned, "README gives a value for these variables"
    leaked = _leaked_secret_names(text)
    assert not leaked, "README holds the real value of these variables"
