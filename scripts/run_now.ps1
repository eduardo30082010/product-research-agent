<#
.SYNOPSIS
Runs the Product Research Agent now, by hand.

.DESCRIPTION
Use it when the PC was off on Sunday, or when you want a report now. It runs the same
command as the weekly task that scripts\register_task.ps1 registers ("uv run pra run" in
the project folder) and appends to the same log, data\logs\run-<yyyyMMdd>.log. The window
stays open until the run ends, which can take a long time.

The script ends with the run's exit code: 0 done, 75 paused at the Claude plan usage limit
(run it again after the limit resets; the run resumes from its last finished stage),
1 failed (read the log).

It refuses to run while ANTHROPIC_API_KEY is set, or while the weekly task is running.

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
$done = '{0}\run-!PRA_DAY!.done' -f $LogDir
$parts = @(
    'set "PYTHONIOENCODING=utf-8"',
    'set "PYTHONUNBUFFERED=1"',
    'set "PRA_DAY=nodate"',
    ('(for /f "delims=" %d in (''"{0}" -NoProfile -NonInteractive -Command Get-Date -Format yyyyMMdd'') do @set "PRA_DAY=%d")' -f $PowerShellExe),
    ('(if not exist "{0}\" mkdir "{0}")' -f $LogDir),
    ('(if exist "{0}" (echo [!DATE! !TIME!] Skipped: a run already finished today.>> "{1}" & exit 0))' -f $done, $log),
    ('echo [!DATE! !TIME!] Run started.>> "{0}"' -f $log),
    ('"{0}" run pra run >> "{1}" 2>&1' -f $UvPath, $log),
    'set "PRA_RC=!ERRORLEVEL!"',
    ('echo [!DATE! !TIME!] Run ended with exit code !PRA_RC!.>> "{0}"' -f $log),
    ('(if !PRA_RC! equ 0 (echo done> "{0}"))' -f $done),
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

# --- run -------------------------------------------------------------------------------------

$today = Get-Date -Format yyyyMMdd
$todayLog = Join-Path $LogDir "run-$today.log"
$todayDone = Join-Path $LogDir "run-$today.done"
if (Test-Path -LiteralPath $todayDone) {
    # The command would skip anyway; say why instead of reporting a silent success.
    Write-Host "A run already finished today, so nothing was run. Its log: $todayLog" -ForegroundColor Yellow
    Write-Host 'A second run on the same day would use the YouTube quota twice.'
    Write-Host "To run again anyway, delete $todayDone and start this script again."
    Wait-ForEnter
    exit 0
}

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
    Write-Host 'Paused (exit code 75): the Claude plan usage limit was reached. The progress is saved.' -ForegroundColor Yellow
    Write-Host 'Run this script again after the limit resets. The run goes on from where it stopped, for up to 3 days.'
} else {
    Write-Host "The run failed (exit code $code). The end of the log:" -ForegroundColor Red
    if (Test-Path -LiteralPath $todayLog) {
        foreach ($line in @(Get-Content -LiteralPath $todayLog -Tail 20 -Encoding UTF8)) { Write-Host $line }
    }
}
Wait-ForEnter
exit $code
