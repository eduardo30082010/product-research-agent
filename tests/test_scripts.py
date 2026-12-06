"""Checks for the Windows scripts (scripts/*.ps1) and the setup guide (README.md).

The PowerShell tests never register or remove the real task. They run register_task.ps1 only
with -DryRun, and every run goes through GUARD, which replaces the Task Scheduler commands
that change tasks with stubs that fail. They skip when a task named ProductResearchAgent
already exists, and they check afterwards that no task was created. They also skip when
ANTHROPIC_API_KEY is set for the Windows user or the machine, because the scripts refuse to
run then by design.

The tests that start two runs at once keep the first one waiting in a fake uv until the test
creates a release file. The release file is always created at the end, and a run that still
does not end is killed.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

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
    "foreach ($name in ($env:PRA_TEST_SWITCHES -split ',')) { "
    "if ($name -match '^(\w+)=(.*)$') { $switches[$Matches[1]] = $Matches[2] } "
    "elseif ($name) { $switches[$name] = $true } }; "
    "& $env:PRA_TEST_SCRIPT @switches; "
    "exit $LASTEXITCODE"
)


def _script_call(script: Path, *switches: str, env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The powershell.exe arguments and environment that run a script behind GUARD, with
    -ExecutionPolicy Bypass as the README does. A switch "-Name=value" passes a value."""
    env = dict(
        env,
        PRA_TEST_SCRIPT=str(script),
        PRA_TEST_SWITCHES=",".join(s.lstrip("-") for s in switches),
    )
    return [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", GUARD], env


def _run_script(script: Path, *switches: str, env: dict[str, str], cwd: Path) -> tuple[int, str]:
    args, env = _script_call(script, *switches, env=env)
    proc = subprocess.run(
        args, capture_output=True, stdin=subprocess.DEVNULL, env=env, cwd=cwd, timeout=180,
    )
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
        "Mon/Wed/Fri": r"-Weekly\s+-WeeksInterval\s+1\s+-DaysOfWeek\s+Monday,\s*Wednesday,\s*Friday\b",
        "05:30": r"'05:30'",
        "RestartCount 4": r"-RestartCount\s+4\b",
        "Hours 5": r"-RestartInterval\s+\(New-TimeSpan\s+-Hours\s+5\)",
        "6 hour limit": r"-ExecutionTimeLimit\s+\(New-TimeSpan\s+-Hours\s+6\)",
        "missed run": r"-StartWhenAvailable\b",
        "one copy at a time": r"-MultipleInstances\s+IgnoreNew\b",
        # Task Scheduler's restart-on-failure acts only when a task cannot start, so the
        # retries come from the 05:30 start repeating every 5 hours, up to 01:30, inside one run
        # day (05:00 to 05:00); the command itself allows 5 starts a day.
        "repeat every 5 hours": r"-RepetitionInterval\s+\(New-TimeSpan\s+-Hours\s+5\)",
        "repeat for 21 hours": r"-RepetitionDuration\s+\(New-TimeSpan\s+-Hours\s+21\)",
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
    for note in ("done", "failed", "starts"):
        assert f'"{logs}\\day-!PRA_RUNDAY!.{note}"' in line, note
    assert f'9>> "{logs}\\run.lock"' in line, line
    assert "Get-Date -Date $t -Format yyyyMMdd" in line, line
    assert line.endswith('exit !PRA_RC!"'), line
    assert re.search(r"^Start in:\s+" + re.escape(str(ROOT)) + r"\s*$", out, re.MULTILINE), out
    for value in (
        "LogonType=Interactive", "DaysOfWeek=Monday,Wednesday,Friday", "WeeksInterval=1", "T05:30:00",
        "RepetitionInterval=PT5H", "RepetitionDuration=PT21H", "StopAtDurationEnd=False",
        "RestartCount=4", "RestartInterval=PT5H", "ExecutionTimeLimit=PT6H",
        "StartWhenAvailable=True", "MultipleInstances=IgnoreNew",
    ):
        assert value in out, value
    # Registering on a Tuesday, or on a Monday after 05:30, must not show a start that never comes.
    first = re.search(r"^Schedule:.*first run (\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*$", out, re.MULTILINE)
    assert first, out
    first_run = datetime.strptime(first.group(1), "%Y-%m-%d %H:%M")
    assert first_run.weekday() in (0, 2, 4) and first_run > datetime.now(), first_run


@needs_powershell
@pytest.mark.parametrize("now, first", [
    ("2026-12-08T10:00:00", "2026-12-09 05:30"),  # a Tuesday: the Wednesday start
    ("2026-12-07T06:00:00", "2026-12-09 05:30"),  # a Monday after 05:30: not a start already past
    ("2026-12-07T05:00:00", "2026-12-07 05:30"),  # a Monday before 05:30: that same morning
    ("2026-12-11T06:00:00", "2026-12-14 05:30"),  # a Friday after 05:30: the Monday start
])
def test_register_first_run_is_the_next_monday_wednesday_or_friday(
    no_real_task, no_api_key_outside_process, fake_uv, tmp_path, now, first
):
    _, env = fake_uv
    code, out = _run_script(REGISTER, "-DryRun", f"-Now={now}", env=env, cwd=tmp_path)
    assert code == 0, out
    assert re.search(rf"^Schedule:.*first run {first}\s*$", out, re.MULTILINE), out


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

# A stand-in for uv. It prints a line to stdout and stderr, writes FAKE_UV_STARTED (when set)
# once it runs, waits while FAKE_UV_RELEASE (when set) does not exist, and exits with
# FAKE_UV_EXIT. It is a batch file, so it runs inside the cmd.exe that holds the run lock.
FAKE_UV_SCRIPT = "\r\n".join([
    "@echo off",
    "echo fake uv args: %*",
    'echo fake uv cwd: "%CD%"',
    "echo fake uv stderr line 1>&2",
    'if defined FAKE_UV_STARTED echo started> "%FAKE_UV_STARTED%"',
    ":wait",
    'if defined FAKE_UV_RELEASE if not exist "%FAKE_UV_RELEASE%" (ping -n 2 127.0.0.1 >nul & goto wait)',
    "exit /b %FAKE_UV_EXIT%",
]) + "\r\n"

UV_RAN = "fake uv args: run pra run"
SKIP_DONE = "Skipped: a run finished today."
SKIP_FAILED = "Skipped: today has a run that stopped with exit code"
SKIP_STARTS = "Skipped: the run was started 5 times today."
SKIP_BUSY = "Skipped: another run is going."
STOPPED_SETUP = "Stopped: a setup or sign-in problem"  # logged after exit code 78
STOPPED_FAILED = "Failed: the run stopped with an error 3 times and is closed"  # after 1 or another code


@pytest.fixture
def sandbox_project(no_real_task, no_api_key_outside_process, tmp_path):
    """The two scripts in a project folder whose path has spaces, brackets and an ampersand,
    with the fake uv (FAKE_UV_SCRIPT) first on PATH."""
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


def _day_key(now: datetime) -> str:
    """yyyyMMdd of the run day `now` falls in, as the command names its notes: a run day goes
    from 05:00 to 05:00, YouTube's quota day in Brasilia."""
    return f"{now - timedelta(hours=5):%Y%m%d}"


def test_day_key_starts_at_five_in_the_morning():
    assert _day_key(datetime(2026, 12, 4, 5, 30)) == "20261204"  # the daily start
    assert _day_key(datetime(2026, 12, 4, 23, 59)) == "20261204"
    assert _day_key(datetime(2026, 12, 5, 1, 30)) == "20261204"  # the last retry, after midnight
    assert _day_key(datetime(2026, 12, 5, 5, 0)) == "20261205"


class RunFiles(NamedTuple):
    log: Path      # one per calendar day: data\logs\run-<day>.log
    done: Path     # one per run day: data\logs\day-<run day>.done
    failed: Path
    starts: Path


def _run_files(project: Path, now: datetime | None = None) -> RunFiles:
    logs = project / "data" / "logs"
    now = now or datetime.now()
    day = _day_key(now)
    return RunFiles(
        log=logs / f"run-{now:%Y%m%d}.log",
        done=logs / f"day-{day}.done",
        failed=logs / f"day-{day}.failed",
        starts=logs / f"day-{day}.starts",
    )


def _log_text(files: RunFiles) -> str:
    return files.log.read_text(encoding="utf-8", errors="replace") if files.log.exists() else ""


def _starts(files: RunFiles) -> int | None:
    return int(files.starts.read_text(encoding="ascii").strip()) if files.starts.exists() else None


def _write_note(path: Path, text: str, *, days_ago: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")
    if days_ago:
        when = time.time() - days_ago * 86400
        os.utime(path, (when, when))


def _scheduled_command(project: Path, env: dict[str, str], cwd: Path) -> str:
    code, out = _run_script(project / "scripts" / REGISTER.name, "-DryRun", env=env, cwd=cwd)
    assert code == 0, out
    return _command_line(out)


def _start_like_task_scheduler(command: str, project: Path, env: dict[str, str]) -> tuple[int, str]:
    # Task Scheduler starts cmd.exe with exactly this command line, in the project folder.
    proc = subprocess.run(
        command, cwd=project, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=120,
    )
    return proc.returncode, _decode(proc.stdout) + _decode(proc.stderr)


def _waiting_uv(env: dict[str, str], tmp_path: Path) -> tuple[Path, Path]:
    """Make the fake uv signal when it runs and wait for a release file."""
    started, release = tmp_path / "uv-started", tmp_path / "uv-release"
    env.update(FAKE_UV_STARTED=str(started), FAKE_UV_RELEASE=str(release))
    return started, release


@contextlib.contextmanager
def _first_run(args, *, cwd: Path, env: dict[str, str], started: Path, release: Path):
    """Start a run in the background and yield it once the fake uv is running; at the end let
    it finish (or kill it) and leave its exit code in .returncode and its output in .output."""
    proc = subprocess.Popen(
        args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    proc.output = ""
    try:
        deadline = time.monotonic() + 120
        while not started.exists():
            if proc.poll() is not None:
                pytest.fail("the first run ended before uv started: " + _decode(proc.stdout.read()))
            if time.monotonic() > deadline:
                pytest.fail("the first run did not reach uv within 120 s")
            time.sleep(0.2)
        yield proc
    finally:
        release.touch()
        try:
            raw, _ = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            raw, _ = proc.communicate(timeout=60)
        proc.output = _decode(raw or b"")


@needs_powershell
def test_scheduled_command_resumes_a_paused_run_on_the_next_start(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "75"
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env)[0] == 75
    assert _start_like_task_scheduler(command, project, env)[0] == 75  # the 5-hour repeat
    files = _run_files(project)
    assert sorted(p.name for p in files.log.parent.iterdir()) == sorted(
        [files.log.name, files.starts.name, "run.lock"]
    )
    assert _starts(files) == 2
    text = _log_text(files)
    assert text.count(UV_RAN) == 2
    assert text.count("fake uv stderr line") == 2
    assert text.count("Run ended with exit code 75.") == 2
    assert f'fake uv cwd: "{project}"' in text
    assert not _task_exists()


@needs_powershell
@pytest.mark.parametrize(("exit_code", "line", "skip_code"), [
    (78, STOPPED_SETUP, 78),
    (1, STOPPED_FAILED, 1),
    (2, STOPPED_FAILED, 1),
], ids=["setup-problem", "closed-after-crashes", "other-error"])
def test_scheduled_command_does_not_retry_a_run_that_needs_the_owner(sandbox_project, tmp_path, exit_code, line,
                                                                    skip_code):
    # Review I1: exit code 75 covers every stop the next start can resume from (usage limit,
    # crash, busy). 78 (a setup or sign-in problem) and 1 (closed after 3 crashes) cannot be fixed
    # by retrying, so the task stops for the day and the log says why and what to do.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = str(exit_code)
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env)[0] == exit_code
    files = _run_files(project)
    assert files.failed.exists()
    text = _log_text(files)
    assert text.count(line) == 1 and "scripts\\run_now.ps1" in text.split(line, 1)[1].splitlines()[0]
    env["FAKE_UV_EXIT"] = "0"
    # The 5-hour repeat does nothing and keeps the cause visible as the last run result.
    assert _start_like_task_scheduler(command, project, env)[0] == skip_code
    text = _log_text(files)
    assert text.count(UV_RAN) == 1
    assert text.count(f"{SKIP_FAILED} {skip_code}.") == 1
    assert not files.done.exists()
    assert _starts(files) == 1


@needs_powershell
def test_scheduled_command_retries_a_resumable_stop_without_a_failed_note(sandbox_project, tmp_path):
    # Exit code 75 also stands for a crash the next start resumes from: no failed note, no stop line.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "75"
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env)[0] == 75
    files = _run_files(project)
    assert not files.failed.exists() and not files.done.exists()
    text = _log_text(files)
    assert STOPPED_SETUP not in text and STOPPED_FAILED not in text


@needs_powershell
def test_scheduled_command_skips_for_the_rest_of_the_day_once_a_run_finished(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    command = _scheduled_command(project, env, tmp_path)
    assert _start_like_task_scheduler(command, project, env)[0] == 0
    files = _run_files(project)
    assert files.done.exists()
    assert _start_like_task_scheduler(command, project, env)[0] == 0  # a later repeat
    text = _log_text(files)
    assert text.count(UV_RAN) == 1
    assert text.count(SKIP_DONE) == 1


@needs_powershell
def test_scheduled_command_stops_after_five_starts_in_a_day(sandbox_project, tmp_path):
    # Spec section 12: up to 4 retries. The command counts the starts of the run day.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "75"
    command = _scheduled_command(project, env, tmp_path)
    files = _run_files(project)
    _write_note(files.starts, "4\r\n")
    assert _start_like_task_scheduler(command, project, env)[0] == 75  # the 5th start still runs
    assert _starts(files) == 5
    assert _start_like_task_scheduler(command, project, env)[0] == 75  # the run is still paused
    text = _log_text(files)
    assert text.count(UV_RAN) == 1
    assert text.count(SKIP_STARTS) == 1
    assert _starts(files) == 5


@needs_powershell
def test_a_second_start_does_nothing_while_a_run_is_going(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    started, release = _waiting_uv(env, tmp_path)
    command = _scheduled_command(project, env, tmp_path)
    files = _run_files(project)
    with _first_run(command, cwd=project, env=env, started=started, release=release) as first:
        code, out = _start_like_task_scheduler(command, project, env)
        assert code == 75, out
        assert SKIP_BUSY in out
        assert _starts(files) == 1
    assert first.returncode == 0, first.output
    assert _log_text(files).count(UV_RAN) == 1
    assert files.done.exists()
    assert not files.failed.exists()


@needs_powershell
def test_scheduled_start_does_nothing_while_run_now_is_running(sandbox_project, tmp_path):
    # Review finding: after a missed start the owner may start run_now.ps1, and minutes later
    # Task Scheduler starts the missed run. The second start must not run at the same time.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    started, release = _waiting_uv(env, tmp_path)
    command = _scheduled_command(project, env, tmp_path)
    args, run_now_env = _script_call(project / "scripts" / RUN_NOW.name, "-NoPause", env=env)
    files = _run_files(project)
    with _first_run(args, cwd=tmp_path, env=run_now_env, started=started, release=release) as manual:
        code, out = _start_like_task_scheduler(command, project, env)
        assert code == 75, out
        assert SKIP_BUSY in out
    assert manual.returncode == 0, manual.output
    assert _log_text(files).count(UV_RAN) == 1
    assert files.done.exists()
    assert not _task_exists()


@needs_powershell
def test_scheduled_command_says_so_when_the_log_folder_cannot_be_made(sandbox_project, tmp_path):
    # Without data\logs the run lock cannot be opened either; that must not read as a busy lock.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    command = _scheduled_command(project, env, tmp_path)
    (project / "data").mkdir()
    (project / "data" / "logs").write_text("a file where the folder should be", encoding="ascii")
    code, out = _start_like_task_scheduler(command, project, env)
    assert code == 1, out
    assert "Could not create the folder" in out
    assert SKIP_BUSY not in out
    assert UV_RAN not in out


@needs_powershell
def test_run_now_refuses_while_a_run_is_going(sandbox_project, tmp_path):
    # The daily task is not registered here, so only the run lock can show the running run.
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    started, release = _waiting_uv(env, tmp_path)
    command = _scheduled_command(project, env, tmp_path)
    files = _run_files(project)
    with _first_run(command, cwd=project, env=env, started=started, release=release) as first:
        code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
        assert code == 1, out
        assert "A run is going right now" in out
        assert _starts(files) == 1
    assert first.returncode == 0, first.output
    assert _log_text(files).count(UV_RAN) == 1


@needs_powershell
def test_run_now_runs_the_command_and_passes_on_the_exit_code(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "75"
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 75, out
    assert "usage limit" in out.lower()
    files = _run_files(project)
    assert UV_RAN in _log_text(files)
    assert _starts(files) == 1
    assert not files.done.exists()
    assert not files.failed.exists()


@needs_powershell
def test_run_now_explains_a_setup_problem(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "78"
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 78, out
    assert "exit code 78" in out and "setup or sign-in problem" in out
    assert "goes on from where it stopped" in out
    files = _run_files(project)
    assert files.failed.exists()
    assert STOPPED_SETUP in _log_text(files)


@needs_powershell
def test_run_now_explains_a_closed_run(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "1"
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 1, out
    assert "3 times" in out and "starts a new run" in out


@needs_powershell
def test_run_now_starts_a_failed_run_again_and_the_task_then_resumes_it(sandbox_project, tmp_path):
    project, env = sandbox_project
    command = _scheduled_command(project, env, tmp_path)
    files = _run_files(project)
    env["FAKE_UV_EXIT"] = "1"
    assert _start_like_task_scheduler(command, project, env)[0] == 1
    assert files.failed.exists()
    env["FAKE_UV_EXIT"] = "75"
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 75, out
    assert not files.failed.exists()
    assert _starts(files) == 1  # a start by hand begins a new count of 5
    assert _start_like_task_scheduler(command, project, env)[0] == 75  # the next repeat resumes
    assert _log_text(files).count(UV_RAN) == 3
    assert _starts(files) == 2


@needs_powershell
def test_run_now_does_not_start_a_second_run_on_the_same_day(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    run_now = project / "scripts" / RUN_NOW.name
    code, out = _run_script(run_now, "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    code, out = _run_script(run_now, "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    files = _run_files(project)
    assert "already finished today" in out
    assert str(files.done) in out
    assert _log_text(files).count(UV_RAN) == 1


@needs_powershell
def test_run_now_runs_when_the_run_finished_on_an_earlier_day(sandbox_project, tmp_path):
    project, env = sandbox_project
    env["FAKE_UV_EXIT"] = "0"
    files = _run_files(project)
    _write_note(_run_files(project, datetime.now() - timedelta(days=1)).done, "done\r\n")
    code, out = _run_script(project / "scripts" / RUN_NOW.name, "-NoPause", env=env, cwd=tmp_path)
    assert code == 0, out
    assert _log_text(files).count(UV_RAN) == 1
    assert files.done.exists()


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


def test_readme_matches_the_retry_and_overlap_rules():
    # Review findings: a paused run is retried every 5 hours inside its run day, and two runs
    # never overlap. Review I1: exit code 75 (usage limit or an error the run resumes from) is
    # retried and resumed; 78 (setup or sign-in) and 1 (closed after 3 errors) are not retried.
    text = _readme()
    for needed in (
        "again every 5 hours, up to 01:30",
        "up to 4 times",
        "or stopped with an error (exit code 75), is tried again 5 hours later",
        "(exit code 78), such as a missing key or an expired Claude sign-in, is not tried again by itself",
        "stopped with an error 3 times (exit code 1) is closed and is not tried again by itself",
        "**Exit code 78 (setup or sign-in problem).**",
        "`0x4E` is 78",
        "Two runs never go at the same time",
        "If the PC was off at 05:30, you do not need this script",
        "data\\logs\\day-<yyyyMMdd>.done",
    ):
        assert needed in text, needed
    for wrong in (
        "or failed (exit code 1) is tried again",
        "On Sunday the task also tries again 5 hours later",
        "Use this when the PC was off on Sunday",
        "Do not start it on a Sunday before 22:00",
        "If it has not finished by Sunday night",
        # A stopped run resumes from its checkpoints, so there is nothing to wait a day for.
        "The task does not try a failed run again",
        "failed (exit code 1) is not tried again by itself",
        "wait until the next day",
    ):
        assert wrong not in text, wrong


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_explain_the_exit_codes_the_pipeline_uses(script):
    # Review I1: the scripts and the pipeline agree on what each exit code means.
    text = script.read_text(encoding="ascii")
    for wrong in ("does not resume a failed run", "the next start would be a new full run"):
        assert wrong not in text, wrong
    for needed in ("78", "75", "setup or sign-in problem"):
        assert needed in text, needed


def test_readme_says_which_setup_problems_stop_the_run_before_it_starts():
    # Review M5: a terminal inside the Claude desktop app sets ANTHROPIC_BASE_URL, which the
    # billing guard refuses. Review M9: without YouTube the report would be empty, so the run
    # does not start. Both end with exit code 78 before any Claude call.
    text = _readme()
    assert 'so the run refuses to start ("ANTHROPIC_BASE_URL is set") or fails with "Not logged in"' in text
    assert 'and the run then fails with "Not logged in"' not in text
    assert "The run refuses to start without it (exit code 78)" in text


def test_readme_promises_no_more_than_own_history_and_tracking_do():
    # Review I4 and declined item 9: own history adds one source and one demand point and never
    # lists a product by itself; past picks re-check YouTube, competitor stores and CJ stock only.
    text = _readme()
    for needed in (
        "at least 4 earlier weeks with a completed run",
        "never puts a product in a list by itself",
        "Seen in N earlier weeks",
        "It re-checks YouTube and the competitor stores (then and now) and the CJ supplier stock (now)",
        "Mercado Livre sold counts are not checked again",
        "estimated videos per 90 days",
    ):
        assert needed in text, needed
    for wrong in (
        "they need a few months of the agent's own history",
        "competitor stores and Mercado Livre sold counts (then and now)",
    ):
        assert wrong not in text, wrong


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
NOT_SECRET_VALUES = {"ML_REDIRECT_URI": {"https://localhost/", "https://www.google.com/"},
                     "PRA_N8N_WEBHOOK_URL": {"http://localhost:5678/webhook/pra-run"}}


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
