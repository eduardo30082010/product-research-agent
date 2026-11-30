<#
.SYNOPSIS
Runs the Product Research Agent now, by hand.

.DESCRIPTION
Use it when you want a report now, to go on with a run after you fixed a setup or sign-in
problem (exit code 78), to start a new run after one was closed (exit code 1), or to start a
run that is still paused after the weekly task's retries. After a missed Sunday it is not
needed: the weekly task that scripts\register_task.ps1 registers starts the run by itself
soon after you sign in.

It runs the same command as the weekly task ("uv run pra run" in the project folder) and
appends to the same log, data\logs\run-<yyyyMMdd>.log. The window stays open until the run
ends, which can take a long time.

The script ends with the run's exit code: 0 done; 75 stopped before the end with its
progress saved (the Claude plan usage limit, or an error), and the next start resumes it
from its last finished stage; 78 a setup or sign-in problem that retrying cannot fix (read
the log, fix it, then run this script again to go on with the run); 1 the run stopped with
an error 3 times, so it is closed (read the log; the next start begins a new run).

Before it starts the run, it removes this week's notes (data\logs\week-<yyyyMMdd>.done,
.failed and .starts, named after the week's Sunday). The weekly task then treats the run as
new: if it pauses, the task tries again 5 hours later, up to 4 times, until Tuesday night.

It refuses to run while ANTHROPIC_API_KEY is set, while another run is going (the weekly
task, or this script in another window), and on a day when a run already finished (a second
run on one day would use the YouTube quota twice).

To start it: right-click this file and choose "Run with PowerShell", or type
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_now.ps1

Works in Windows PowerShell 5.1.

.PARAMETER DryRun
Prints the command and runs nothing.

.PARAMETER NoPause
Ends without waiting for Enter.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoPause
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$TaskName = 'ProductResearchAgent'

# The same values as in register_task.ps1. tests/test_scripts.py checks that both scripts
# print the same command line.
$ProjectDir = [IO.Path]::GetDirectoryName($PSScriptRoot)
$LogDir = Join-Path $ProjectDir 'data\logs'
$SystemDir = [Environment]::SystemDirectory
$CmdExe = Join-Path $SystemDir 'cmd.exe'
$PowerShellExe = Join-Path $SystemDir 'WindowsPowerShell\v1.0\powershell.exe'

function Wait-ForEnter {
    # Keeps a "Run with PowerShell" window open so the result can be read.
    if ($NoPause) { return }
    try {
        if ([Console]::IsInputRedirected) { return }
        [void](Read-Host 'Press Enter to close this window')
    } catch {
        # No console to read from: end at once.
    }
}

function Stop-Script([string]$Message) {
    Write-Host $Message -ForegroundColor Red
    Wait-ForEnter
    exit 1
}

function Get-ApiKeyScope {
    # Where ANTHROPIC_API_KEY is set. The value itself is never kept or printed.
    $found = @()
    foreach ($scope in 'Process', 'User', 'Machine') {
        if (-not [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable('ANTHROPIC_API_KEY', $scope))) {
            $found += $scope
        }
    }
    return $found
}

function Test-RunGoing([string]$LockPath) {
    # A running command holds the lock file open, and cmd.exe shares it with readers only, so
    # opening it for writing fails while a run is going.
    if (-not [IO.File]::Exists($LockPath)) { return $false }
    try {
        $stream = [IO.File]::Open($LockPath, [IO.FileMode]::Open, [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite)
        $stream.Close()
        return $false
    } catch [IO.IOException] {
        return $true
    }
}

# --- checks ------------------------------------------------------------------------------------

$keyScopes = @(Get-ApiKeyScope)
if ($keyScopes.Count -gt 0) {
    Stop-Script ((
        "ANTHROPIC_API_KEY is set ($($keyScopes -join ', ')). Nothing was run.",
        'This agent must use your Claude Pro sign-in. With an API key, Claude would bill the API instead.',
        'Remove the variable, open a new PowerShell window, and run this script again.',
        '  User:     [Environment]::SetEnvironmentVariable(''ANTHROPIC_API_KEY'', $null, ''User'')',
        '  Machine:  the same command with ''Machine'' instead of ''User'', in a PowerShell window opened as administrator',
        '  Process:  Remove-Item Env:ANTHROPIC_API_KEY   (this window only)'
    ) -join [Environment]::NewLine)
}

if (-not (Test-Path -LiteralPath (Join-Path $ProjectDir 'pyproject.toml'))) {
    Stop-Script "pyproject.toml was not found in $ProjectDir. Keep this script in the scripts folder of the project."
}

$uvCommand = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $uvCommand) {
    Stop-Script 'uv was not found. Install uv (see README.md), open a new PowerShell window, and run this script again.'
}
$UvPath = $uvCommand.Path

foreach ($path in @($ProjectDir, $UvPath, $PowerShellExe)) {
    # cmd.exe reads % ! and ^ as variable and escape marks, even inside quotes.
    if ($path -match '[%!^"]') {
        Stop-Script "This path holds one of the characters % ! ^ that the command cannot use: $path. Move it to a folder without them."
    }
}

# --- the command (see register_task.ps1 for what each part does) -----------------------------

$log = '{0}\run-!PRA_DAY!.log' -f $LogDir
$done = '{0}\week-!PRA_WEEK!.done' -f $LogDir
$failed = '{0}\week-!PRA_WEEK!.failed' -f $LogDir
$starts = '{0}\week-!PRA_WEEK!.starts' -f $LogDir
$lock = '{0}\run.lock' -f $LogDir
$dates = '$t ^= [DateTime]::Today^; $n ^= -[int]$t.DayOfWeek^; $ts ^= New-TimeSpan -Days $n^; $s ^= $t + $ts^; $a ^= Get-Date -Date $t -Format yyyyMMdd^; $b ^= Get-Date -Date $s -Format yyyyMMdd^; $a + [char]32 + $b'
$locked = @(
    'set "PRA_LOCKED=1"',
    ('(if exist "{0}" (echo [!DATE! !TIME!] Skipped: this week has a finished run.>> "{1}" & exit 0))' -f $done, $log),
    ('(if exist "{0}" (set "PRA_FAILED=1" & set /p PRA_FAILED=<"{0}" & (if not "!PRA_FAILED!"=="78" set "PRA_FAILED=1") & echo [!DATE! !TIME!] Skipped: this week has a run that stopped with exit code !PRA_FAILED!. Retrying cannot fix it. Read the log of that day, fix the cause, then start scripts\run_now.ps1.>> "{1}" & exit !PRA_FAILED!))' -f $failed, $log),
    'set "PRA_STARTS=0"',
    ('(if exist "{0}" set /p PRA_STARTS=<"{0}")' -f $starts),
    ('(if !PRA_STARTS! geq 5 (echo [!DATE! !TIME!] Skipped: the run was started 5 times this week. Start scripts\run_now.ps1 after the plan usage limit resets.>> "{0}" & exit 75))' -f $log),
    'set /a "PRA_STARTS+=1" >nul',
    ('(>"{0}" echo !PRA_STARTS!)' -f $starts),
    ('echo [!DATE! !TIME!] Run started, start !PRA_STARTS! of 5 this week.>> "{0}"' -f $log),
    ('"{0}" run pra run >> "{1}" 2>&1' -f $UvPath, $log),
    'set "PRA_RC=!ERRORLEVEL!"',
    ('echo [!DATE! !TIME!] Run ended with exit code !PRA_RC!.>> "{0}"' -f $log),
    ('(if !PRA_RC! equ 0 (echo done> "{0}"))' -f $done),
    ('(if !PRA_RC! equ 78 ((>"{0}" echo 78) & echo [!DATE! !TIME!] Stopped: a setup or sign-in problem, such as a missing key or an expired Claude sign-in. Retrying cannot fix it, so later starts this week do nothing. Read the lines above, fix the cause, then start scripts\run_now.ps1 to go on with the run.>> "{1}"))' -f $failed, $log),
    ('(if !PRA_RC! neq 0 if !PRA_RC! neq 75 if !PRA_RC! neq 78 ((>"{0}" echo 1) & echo [!DATE! !TIME!] Failed: the run stopped with an error 3 times and is closed, or the program could not run. Later starts this week do nothing. Read the lines above, fix the cause, then start scripts\run_now.ps1 for a new run.>> "{1}"))' -f $failed, $log)
)
$parts = @(
    'set "PYTHONIOENCODING=utf-8"',
    'set "PYTHONUNBUFFERED=1"',
    'set "PRA_DAY=nodate"',
    'set "PRA_WEEK=nodate"',
    'set "PRA_LOCKED="',
    ('(for /f "tokens=1,2" %d in (''"{0}" -NoProfile -NonInteractive -Command {1}'') do @(set "PRA_DAY=%d" & set "PRA_WEEK=%e"))' -f $PowerShellExe, $dates),
    ('(if not exist "{0}\" mkdir "{0}")' -f $LogDir),
    ('(if not exist "{0}\" (echo [!DATE! !TIME!] Could not create the folder "{0}". Nothing was started. & exit 1))' -f $LogDir),
    ('(({0}) 9>> "{1}")' -f ($locked -join ' & '), $lock),
    ('(if not defined PRA_LOCKED ((echo [!DATE! !TIME!] Skipped: another run is going.>> "{0}") 2>nul & echo Skipped: another run is going. Nothing was started. & exit 75))' -f $log),
    'exit !PRA_RC!'
)
$Arguments = '/d /v:on /s /c "' + ($parts -join ' & ') + '"'
$CommandLine = '"' + $CmdExe + '" ' + $Arguments

if ($DryRun) {
    Write-Host 'Dry run: nothing was run. This is what the script would run:'
    Write-Host "Start in:     $ProjectDir"
    Write-Host "Log file:     $LogDir\run-<yyyyMMdd>.log"
    Write-Host "Command line: $CommandLine"
    exit 0
}

$scheduled = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($scheduled -and "$($scheduled.State)" -eq 'Running') {
    Stop-Script "The weekly task $TaskName is running right now. Wait until it ends, then try again."
}
# The command checks the lock again when it starts; this check only gives a clearer message.
if (Test-RunGoing (Join-Path $LogDir 'run.lock')) {
    Stop-Script 'A run is going right now, started by the weekly task or by this script in another window. Nothing was started. Wait until it ends, then try again.'
}

# --- this week's notes (the names the command uses) -------------------------------------------

$today = [DateTime]::Today
$sunday = $today.AddDays(-[int]$today.DayOfWeek)
$todayLog = Join-Path $LogDir ('run-{0}.log' -f (Get-Date -Date $today -Format yyyyMMdd))
$weekNote = Join-Path $LogDir ('week-{0}' -f (Get-Date -Date $sunday -Format yyyyMMdd))
$weekDone = "$weekNote.done"
$weekFailed = "$weekNote.failed"
$weekStarts = "$weekNote.starts"
if (Test-Path -LiteralPath $weekDone) {
    $finished = (Get-Item -LiteralPath $weekDone).LastWriteTime
    if ($finished.Date -eq $today) {
        # The command would skip anyway; say why instead of reporting a silent success.
        Write-Host "A run already finished today, so nothing was run. Its log: $todayLog" -ForegroundColor Yellow
        Write-Host 'A second run on the same day would use the YouTube quota twice.'
        Write-Host "To run again anyway, delete $weekDone and start this script again."
        Wait-ForEnter
        exit 0
    }
    Write-Host "This week's run finished on $($finished.ToString('yyyy-MM-dd')). This starts a new run."
}
if (Test-Path -LiteralPath $weekFailed) {
    Write-Host "This week's run stopped earlier with a problem that needed you. This starts it again: after a setup or sign-in problem (exit code 78) the run goes on from where it stopped; after a closed run (exit code 1) a new run begins."
}
# A start by hand begins the week's notes again: no finished or failed run, and a new count
# of 5 starts, so the weekly task can retry this run if it pauses.
foreach ($note in @($weekDone, $weekFailed, $weekStarts)) {
    if (Test-Path -LiteralPath $note) { Remove-Item -LiteralPath $note -Force }
}

# --- run -------------------------------------------------------------------------------------

$started = Get-Date
Write-Host 'Running the Product Research Agent now. Leave this window open until it ends; that can take a long time.'
Write-Host "Everything the run prints goes to $todayLog"

$startInfo = New-Object System.Diagnostics.ProcessStartInfo
$startInfo.FileName = $CmdExe
$startInfo.Arguments = $Arguments
$startInfo.WorkingDirectory = $ProjectDir
$startInfo.UseShellExecute = $false
$process = [System.Diagnostics.Process]::Start($startInfo)
$process.WaitForExit()
$code = $process.ExitCode

Write-Host ''
if ($code -eq 0) {
    Write-Host 'Done (exit code 0).' -ForegroundColor Green
    $report = Get-ChildItem -LiteralPath (Join-Path $ProjectDir 'reports') -Filter 'report.html' -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -ge $started } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($report) { Write-Host "Report: $($report.FullName)" }
} elseif ($code -eq 75) {
    Write-Host 'Paused (exit code 75): the run stopped before the end, at the Claude plan usage limit or after an error, and its progress is saved. The log says which.' -ForegroundColor Yellow
    Write-Host 'The weekly task tries again 5 hours later, until Tuesday night, or run this script again (after the limit resets, if that was the cause).'
    Write-Host 'The run goes on from where it stopped, for up to 3 days after it first started.'
} elseif ($code -eq 78) {
    Write-Host 'Stopped (exit code 78): a setup or sign-in problem, such as a missing key or an expired Claude sign-in. Retrying cannot fix it. The end of the log:' -ForegroundColor Red
    if (Test-Path -LiteralPath $todayLog) {
        foreach ($line in @(Get-Content -LiteralPath $todayLog -Tail 20 -Encoding UTF8)) { Write-Host $line }
    }
    Write-Host 'The weekly task does not try again this week. Fix the cause, then run this script again: the run goes on from where it stopped.'
    Write-Host 'See Troubleshooting in README.md.'
} else {
    Write-Host "The run failed (exit code $code): it stopped with an error 3 times, so it is closed, or the program could not run. The end of the log:" -ForegroundColor Red
    if (Test-Path -LiteralPath $todayLog) {
        foreach ($line in @(Get-Content -LiteralPath $todayLog -Tail 20 -Encoding UTF8)) { Write-Host $line }
    }
    Write-Host 'The weekly task does not try again this week. Fix the cause, then run this script again: it starts a new run.'
    Write-Host 'See Troubleshooting in README.md.'
}
Wait-ForEnter
exit $code
