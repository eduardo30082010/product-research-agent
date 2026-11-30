<#
.SYNOPSIS
Registers the weekly Windows Task Scheduler task that runs the Product Research Agent.

.DESCRIPTION
Registers the task "ProductResearchAgent" for the current Windows user:

- Every Sunday at 02:00 local time.
- Logon type Interactive: it runs only while this user is signed in to Windows (a locked
  screen is fine). The agent's Claude sign-in lives in the user's profile, and
  docs/spike-notes.md shows that scheduled runs work this way.
- Action: cmd.exe runs "<full path of uv> run pra run" in the project folder (the folder
  above this scripts folder) and appends stdout and stderr to data\logs\run-<yyyyMMdd>.log.
- Retries: "pra run" ends with 0 when done, 75 when it paused at the Claude plan usage
  limit (the next start resumes from the last finished stage) and 1 when it failed.
  Task Scheduler's "restart on failure" acts only when a task cannot start at all; a
  program that ends with 75 or 1 counts as completed. So the Sunday start also repeats
  every 5 hours, 4 more times (07:00, 12:00, 17:00, 22:00). A run that ends with 0 writes
  data\logs\run-<yyyyMMdd>.done, and a start on a day that has that file does nothing.
  Both 75 and 1 are therefore tried again 5 hours later, up to 4 times. The restart
  settings (4 times, 5 hours apart) stay on for a start that fails outright.
- A run missed because the PC was off starts as soon as possible afterwards.
- A run is stopped after 6 hours, and a second copy never starts while one is running.

The script refuses to register the task while ANTHROPIC_API_KEY is set: with that
variable, Claude would bill the API instead of using the Pro plan.

Run it again after moving the project folder or reinstalling uv; it replaces the task.
Works in Windows PowerShell 5.1. No administrator rights are needed.

.PARAMETER Unregister
Removes the task instead of registering it.

.PARAMETER DryRun
Prints what would be registered (or removed). Changes nothing.

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -DryRun

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [switch]$Unregister,
    [switch]$DryRun
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$TaskName = 'ProductResearchAgent'
$RunTime = '02:00'
$Invariant = [Globalization.CultureInfo]::InvariantCulture

# The same values as in run_now.ps1. tests/test_scripts.py checks that both scripts
# print the same command line. .NET path calls, because PowerShell reads [ ] in a path
# as wildcards.
$ProjectDir = [IO.Path]::GetDirectoryName($PSScriptRoot)
$LogDir = Join-Path $ProjectDir 'data\logs'
$SystemDir = [Environment]::SystemDirectory
$CmdExe = Join-Path $SystemDir 'cmd.exe'
$PowerShellExe = Join-Path $SystemDir 'WindowsPowerShell\v1.0\powershell.exe'

function Stop-Script([string]$Message) {
    Write-Host $Message -ForegroundColor Red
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

# --- remove the task -------------------------------------------------------------------------

if ($Unregister) {
    $existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if (-not $existing) {
        Write-Host "Task $TaskName is not registered. Nothing to remove."
        exit 0
    }
    if ($DryRun) {
        Write-Host "Dry run: would remove task $TaskName. Nothing was changed."
        exit 0
    }
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    Write-Host "Removed task $TaskName. The weekly run is off."
    exit 0
}

# --- checks ------------------------------------------------------------------------------------

$keyScopes = @(Get-ApiKeyScope)
if ($keyScopes.Count -gt 0) {
    Stop-Script ((
        "ANTHROPIC_API_KEY is set ($($keyScopes -join ', ')). Nothing was registered.",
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

# The full path is resolved now, because the scheduled run may not see the same PATH.
$uvCommand = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $uvCommand) {
    Stop-Script 'uv was not found. Install uv (see README.md), open a new PowerShell window, and run this script again.'
}
$UvPath = $uvCommand.Path

foreach ($path in @($ProjectDir, $UvPath, $PowerShellExe)) {
    # cmd.exe reads % ! and ^ as variable and escape marks, even inside quotes.
    if ($path -match '[%!^"]') {
        Stop-Script "This path holds one of the characters % ! ^ that the scheduled command cannot use: $path. Move it to a folder without them."
    }
}

# --- the command -----------------------------------------------------------------------------
# cmd.exe runs these parts in turn:
#  1. Python writes UTF-8 (any character fits in the log) and unbuffered (the log fills as the
#     run goes, and keeps everything if the 6 hour limit stops the run).
#  2. The date for the file names comes from PowerShell, because cmd's %DATE% depends on the
#     Windows language settings. /v:on lets !PRA_DAY! be read after the loop has set it.
#  3. data\logs is created when it is missing.
#  4. If today's run already ended with 0 (run-<day>.done exists), it notes that in the log
#     and stops with 0. This makes the 5-hourly repeats harmless after a finished run.
#  5. uv runs "pra run"; its stdout and stderr are appended to the log between a start line
#     and an end line with the exit code. Exit code 0 writes run-<day>.done.
#  6. cmd.exe ends with uv's exit code, which Task Scheduler shows as the last run result.
# Each echo text ends with a period, so a digit is never read as a handle number before >>.
# /d skips cmd AutoRun commands; /s /c runs everything between the outer quotes as it is.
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

# --- the task --------------------------------------------------------------------------------

# The first start is the next Sunday 02:00 that is still ahead, so registering never counts
# as a missed run that would start at once.
$timeOfDay = [datetime]::ParseExact($RunTime, 'HH:mm', $Invariant).TimeOfDay
$now = Get-Date
$firstRun = $now.Date.Add($timeOfDay)
while ($firstRun.DayOfWeek -ne [DayOfWeek]::Sunday -or $firstRun -le $now) {
    $firstRun = $firstRun.AddDays(1)
}
$trigger = New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Sunday -At $firstRun
# Retries: the Sunday start repeats every 5 hours for 21 hours, so 4 more starts follow at
# 07:00, 12:00, 17:00 and 22:00. A weekly trigger takes its repetition from a -Once trigger
# in Windows PowerShell 5.1. A repeat must never stop a run that is still going.
$repeat = New-ScheduledTaskTrigger -Once -At $firstRun -RepetitionInterval (New-TimeSpan -Hours 5) -RepetitionDuration (New-TimeSpan -Hours 21)
$trigger.Repetition = $repeat.Repetition
$trigger.Repetition.StopAtDurationEnd = $false
# New-ScheduledTaskTrigger stores the start in UTC ("...Z"). Windows then keeps the UTC time,
# and the local run time moves when daylight saving time starts or ends. A start without a
# time zone stays at 02:00 local time all year.
$trigger.StartBoundary = $firstRun.ToString('yyyy-MM-ddTHH:mm:ss', $Invariant)

$userId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

# Restart on failure covers a start that fails outright (Task Scheduler does not count an
# exit code of 75 or 1 as a failure; the repeats above handle those). A missed Sunday runs
# when the PC is next available. Battery power does not stop or skip a run.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 4 -RestartInterval (New-TimeSpan -Hours 5) -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$action = New-ScheduledTaskAction -Execute $CmdExe -Argument $Arguments -WorkingDirectory $ProjectDir
$description = "Product Research Agent: weekly 'uv run pra run'. Log: $LogDir\run-<yyyyMMdd>.log. Made by scripts\register_task.ps1."
$task = New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Description $description

# --- report ----------------------------------------------------------------------------------

$dayNames = 'Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'
$days = @(for ($i = 0; $i -lt 7; $i++) { if ($trigger.DaysOfWeek -band (1 -shl $i)) { $dayNames[$i] } }) -join ','
$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
$replaces = ''
if ($existing) { $replaces = ' (replaces the task that is there now)' }
$summary = @(
    "Task name:    $TaskName$replaces",
    "Runs as:      $userId, only while this user is signed in to Windows",
    "Schedule:     every Sunday at $RunTime local time; first run $($firstRun.ToString('yyyy-MM-dd HH:mm', $Invariant))",
    "Start in:     $ProjectDir",
    "Log file:     $LogDir\run-<yyyyMMdd>.log",
    'Retries:      starts again at 07:00, 12:00, 17:00 and 22:00 on Sunday; a start does nothing',
    "              once that day's run ended with 0 ($LogDir\run-<yyyyMMdd>.done exists),",
    '              so exit 75 (plan usage limit) and 1 (failed) are tried again 5 hours later, up to 4 times',
    'Missed run:   starts as soon as possible after a missed Sunday',
    'Time limit:   6 hours; a second copy never starts while one is running',
    "Command line: $CommandLine",
    ('Settings:     LogonType={0} DaysOfWeek={1} WeeksInterval={2} StartBoundary={3} RepetitionInterval={4} RepetitionDuration={5} StopAtDurationEnd={6} RestartCount={7} RestartInterval={8} ExecutionTimeLimit={9} StartWhenAvailable={10} MultipleInstances={11}' -f $principal.LogonType, $days, $trigger.WeeksInterval, $trigger.StartBoundary, $trigger.Repetition.Interval, $trigger.Repetition.Duration, $trigger.Repetition.StopAtDurationEnd, $settings.RestartCount, $settings.RestartInterval, $settings.ExecutionTimeLimit, $settings.StartWhenAvailable, $settings.MultipleInstances)
)

if ($DryRun) {
    Write-Host 'Dry run: nothing was registered. This is what the script would register:'
    foreach ($line in $summary) { Write-Host $line }
    exit 0
}

# --- register --------------------------------------------------------------------------------

[void][IO.Directory]::CreateDirectory($LogDir)
try {
    Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -InputObject $task -Force | Out-Null
} catch {
    Stop-Script "Could not register the task: $($_.Exception.Message)"
}
Write-Host "Registered task $TaskName."
foreach ($line in $summary) { Write-Host $line }
Write-Host 'To run it now by hand: powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_now.ps1'
Write-Host 'To remove it: powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Unregister'
exit 0
