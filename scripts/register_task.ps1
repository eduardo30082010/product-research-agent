<#
.SYNOPSIS
Registers the Windows Task Scheduler task that runs the Product Research Agent.

.DESCRIPTION
Registers the task "ProductResearchAgent" for the current Windows user:

- Every Monday, Wednesday and Friday at 05:30 local time (Brasilia), then again every 5 hours,
  up to 01:30 the next night. Three runs a week, not seven: most of a run's Claude usage goes to
  collecting and matching products, which change over weeks, not days. YouTube's daily searches
  renew at 05:00 Brasilia (04:00 in US summer time), so each start has the full YouTube quota.
- Logon type Interactive: it runs only while this user is signed in to Windows (a locked
  screen is fine). The agent's Claude sign-in lives in the user's profile, and
  docs/spike-notes.md shows that scheduled runs work this way.
- Action: cmd.exe runs "<full path of uv> run pra run" in the project folder (the folder
  above this scripts folder) and appends stdout and stderr to data\logs\run-<yyyyMMdd>.log,
  one log per day.
- Retries: "pra run" ends with
    0   done;
    75  stopped before the end with its progress saved: paused at the Claude plan usage
        limit, stopped by an error that the next start resumes from (up to 3 errors), or
        another run was going. The next start resumes from the last finished stage;
    78  a setup or sign-in problem, such as a missing key, ANTHROPIC_API_KEY set, a settings
        file that cannot be read, or Claude Code not signed in. Retrying cannot fix it; once
        the owner has fixed it, the next start resumes the run;
    1   the run stopped with an error 3 times, so it is closed; the next start begins a new run.
  Task Scheduler's "restart on failure" acts only when a task cannot start at all; a
  program that ends with 75, 78 or 1 counts as completed. So the 05:30 start repeats every
  5 hours, 5 starts in all. The command keeps notes on each run day in data\logs. A run day
  goes from 05:00 to 05:00 the next morning, the same as YouTube's quota day, and is named
  after the date it starts on:
    day-<yyyyMMdd>.done    the run ended with 0. Later starts that day do nothing (exit 0), so
                           the YouTube quota is never used twice in one day.
    day-<yyyyMMdd>.failed  the run ended with a code other than 0 and 75; the note holds 78
                           for a setup or sign-in problem, else 1. The log says why and what
                           to do. Later starts that day do nothing and end with that code:
                           retrying cannot fix a setup problem, and after a closed run a
                           retry would be a new full run that spends the plan usage and the
                           YouTube quota a second time.
    day-<yyyyMMdd>.starts  how many times the run started that day. After 5 starts (the
                           first start and 4 retries, spec section 12) later starts do
                           nothing (exit 75).
  So a run that stopped with 75 is tried again 5 hours later, up to 4 times. A run still
  paused at the end of the day goes on at the next scheduled 05:30 start, from where it stopped
  (Friday to Monday is 3 days, the longest a paused run can wait and still be resumed).
  scripts\run_now.ps1 clears the notes of the day before it starts a run by hand, so after
  the owner fixes a setup problem it goes on with the run. The restart settings (4 times,
  5 hours apart) stay on for a start that fails outright.
- One run at a time: the command holds data\logs\run.lock open while it runs, and a start
  that finds it held does nothing (exit 75), whether the other run came from this task or
  from scripts\run_now.ps1.
- A run missed because the PC was off starts as soon as possible afterwards.
- A run is stopped after 6 hours, and Task Scheduler never starts a second copy of the task.

The script refuses to register the task while ANTHROPIC_API_KEY is set: with that
variable, Claude would bill the API instead of using the Pro plan.

Run it again after moving the project folder or reinstalling uv; it replaces the task.
Works in Windows PowerShell 5.1. No administrator rights are needed.

.PARAMETER Unregister
Removes the task instead of registering it.

.PARAMETER DryRun
Prints what would be registered (or removed). Changes nothing.

.PARAMETER Now
For tests: the time the first run is counted from. Default: the current time.

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -DryRun

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [switch]$Unregister,
    [switch]$DryRun,
    [datetime]$Now = (Get-Date)
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$TaskName = 'ProductResearchAgent'
$RunTime = '05:30'  # shortcut: Brasilia time, 30 minutes after YouTube's day starts; change it if the PC uses another time zone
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
    Write-Host "Removed task $TaskName. The scheduled runs are off."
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
#  2. PowerShell prints today's date and the date of the run day, 5 hours earlier (yyyyMMdd),
#     because cmd's %DATE% depends on the Windows language settings. A run day goes from 05:00
#     to 05:00, YouTube's quota day in Brasilia, so the 01:30 start still counts for the day
#     before. cmd's FOR turns = ; and , into spaces, so they are escaped with ^, and the
#     expression has no brackets, which would end the FOR. /v:on lets !PRA_DAY! and !PRA_RUNDAY!
#     be read after the loop has set them.
#  3. data\logs is created when it is missing. If that fails, the command says so on the screen
#     and stops with 1; otherwise the lock below could not open and would look like a busy one.
#  4. The rest runs while cmd.exe holds data\logs\run.lock open as handle 9. cmd.exe opens a
#     file without sharing write access, so no second command can open it until this process,
#     and any child that is still running, has ended; a killed run frees it too. Holding it:
#     a. this run day's run finished (day-<run day>.done): note it in the log and stop with 0;
#     b. this run day's run stopped with a code other than 0 and 75 (day-<run day>.failed holds
#        78 for a setup or sign-in problem, else 1): note it and stop with that code. Retrying
#        cannot fix either, so only run_now.ps1 starts the run again;
#     c. the run already started 5 times this run day (day-<run day>.starts holds the count):
#        note it and stop with 75;
#     d. otherwise count this start, and run uv ("pra run") with stdout and stderr appended to
#        the log between a start line and an end line with the exit code. Exit code 0 writes
#        the done note. 75 (usage limit, an error the run resumes from, or a busy run) writes
#        nothing, so the next start resumes the run. 78 writes the failed note with 78 and a
#        log line about a setup or sign-in problem; any other code writes it with 1 and a log
#        line about a run closed after 3 errors or a program that could not run. Both lines
#        say what to do.
#  5. When another run holds the lock, the start does nothing: it notes that in the log (not
#     possible while the other run writes that same log) and on the screen, and stops with 75.
#  6. cmd.exe ends with uv's exit code, which Task Scheduler shows as the last run result.
# Each echo text ends with a period, so a digit is never read as a handle number before >>,
# and holds no brackets, which would end the block around it.
# /d skips cmd AutoRun commands; /s /c runs everything between the outer quotes as it is.
$log = '{0}\run-!PRA_DAY!.log' -f $LogDir
$done = '{0}\day-!PRA_RUNDAY!.done' -f $LogDir
$failed = '{0}\day-!PRA_RUNDAY!.failed' -f $LogDir
$starts = '{0}\day-!PRA_RUNDAY!.starts' -f $LogDir
$lock = '{0}\run.lock' -f $LogDir
$dates = '$t ^= Get-Date^; $ts ^= New-TimeSpan -Hours 5^; $s ^= $t - $ts^; $a ^= Get-Date -Date $t -Format yyyyMMdd^; $b ^= Get-Date -Date $s -Format yyyyMMdd^; $a + [char]32 + $b'
$locked = @(
    'set "PRA_LOCKED=1"',
    ('(if exist "{0}" (echo [!DATE! !TIME!] Skipped: a run finished today.>> "{1}" & exit 0))' -f $done, $log),
    ('(if exist "{0}" (set "PRA_FAILED=1" & set /p PRA_FAILED=<"{0}" & (if not "!PRA_FAILED!"=="78" set "PRA_FAILED=1") & echo [!DATE! !TIME!] Skipped: today has a run that stopped with exit code !PRA_FAILED!. Retrying cannot fix it. Read the log of that day, fix the cause, then start scripts\run_now.ps1.>> "{1}" & exit !PRA_FAILED!))' -f $failed, $log),
    'set "PRA_STARTS=0"',
    ('(if exist "{0}" set /p PRA_STARTS=<"{0}")' -f $starts),
    ('(if !PRA_STARTS! geq 5 (echo [!DATE! !TIME!] Skipped: the run was started 5 times today. Start scripts\run_now.ps1 after the plan usage limit resets.>> "{0}" & exit 75))' -f $log),
    'set /a "PRA_STARTS+=1" >nul',
    ('(>"{0}" echo !PRA_STARTS!)' -f $starts),
    ('echo [!DATE! !TIME!] Run started, start !PRA_STARTS! of 5 today.>> "{0}"' -f $log),
    ('"{0}" run pra run >> "{1}" 2>&1' -f $UvPath, $log),
    'set "PRA_RC=!ERRORLEVEL!"',
    ('echo [!DATE! !TIME!] Run ended with exit code !PRA_RC!.>> "{0}"' -f $log),
    ('(if !PRA_RC! equ 0 (echo done> "{0}"))' -f $done),
    ('(if !PRA_RC! equ 78 ((>"{0}" echo 78) & echo [!DATE! !TIME!] Stopped: a setup or sign-in problem, such as a missing key or an expired Claude sign-in. Retrying cannot fix it, so later starts today do nothing. Read the lines above, fix the cause, then start scripts\run_now.ps1 to go on with the run.>> "{1}"))' -f $failed, $log),
    ('(if !PRA_RC! neq 0 if !PRA_RC! neq 75 if !PRA_RC! neq 78 ((>"{0}" echo 1) & echo [!DATE! !TIME!] Failed: the run stopped with an error 3 times and is closed, or the program could not run. Later starts today do nothing. Read the lines above, fix the cause, then start scripts\run_now.ps1 for a new run.>> "{1}"))' -f $failed, $log)
)
$parts = @(
    'set "PYTHONIOENCODING=utf-8"',
    'set "PYTHONUNBUFFERED=1"',
    'set "PRA_DAY=nodate"',
    'set "PRA_RUNDAY=nodate"',
    'set "PRA_LOCKED="',
    ('(for /f "tokens=1,2" %d in (''"{0}" -NoProfile -NonInteractive -Command {1}'') do @(set "PRA_DAY=%d" & set "PRA_RUNDAY=%e"))' -f $PowerShellExe, $dates),
    ('(if not exist "{0}\" mkdir "{0}")' -f $LogDir),
    ('(if not exist "{0}\" (echo [!DATE! !TIME!] Could not create the folder "{0}". Nothing was started. & exit 1))' -f $LogDir),
    ('(({0}) 9>> "{1}")' -f ($locked -join ' & '), $lock),
    ('(if not defined PRA_LOCKED ((echo [!DATE! !TIME!] Skipped: another run is going.>> "{0}") 2>nul & echo Skipped: another run is going. Nothing was started. & exit 75))' -f $log),
    'exit !PRA_RC!'
)
$Arguments = '/d /v:on /s /c "' + ($parts -join ' & ') + '"'
$CommandLine = '"' + $CmdExe + '" ' + $Arguments

# --- the task --------------------------------------------------------------------------------

# The first start is the next Monday, Wednesday or Friday 05:30 that is still ahead, so
# registering never counts as a missed run that would start at once.
$RunDays = [DayOfWeek]::Monday, [DayOfWeek]::Wednesday, [DayOfWeek]::Friday
$timeOfDay = [datetime]::ParseExact($RunTime, 'HH:mm', $Invariant).TimeOfDay
$firstRun = $Now.Date.Add($timeOfDay)
while ($RunDays -notcontains $firstRun.DayOfWeek -or $firstRun -le $Now) {
    $firstRun = $firstRun.AddDays(1)
}
$trigger = New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Monday, Wednesday, Friday -At $firstRun
# Retries: the 05:30 start repeats every 5 hours for 21 hours: 10:30, 15:30, 20:30 and 01:30,
# all inside the same run day. The command counts the starts and stops after 5 a day. A weekly
# trigger takes its repetition from a -Once trigger in Windows PowerShell 5.1. A repeat must
# never stop a run that is still going.
$repeat = New-ScheduledTaskTrigger -Once -At $firstRun -RepetitionInterval (New-TimeSpan -Hours 5) -RepetitionDuration (New-TimeSpan -Hours 21)
$trigger.Repetition = $repeat.Repetition
$trigger.Repetition.StopAtDurationEnd = $false
# New-ScheduledTaskTrigger stores the start in UTC ("...Z"). Windows then keeps the UTC time,
# and the local run time moves when daylight saving time starts or ends. A start without a
# time zone stays at 05:30 local time all year.
$trigger.StartBoundary = $firstRun.ToString('yyyy-MM-ddTHH:mm:ss', $Invariant)

$userId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

# Restart on failure covers a start that fails outright (Task Scheduler does not count an
# exit code of 75, 78 or 1 as a failure; the repeats above handle 75). A missed start runs
# when the PC is next available. Battery power does not stop or skip a run.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 4 -RestartInterval (New-TimeSpan -Hours 5) -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$action = New-ScheduledTaskAction -Execute $CmdExe -Argument $Arguments -WorkingDirectory $ProjectDir
$description = "Product Research Agent: 'uv run pra run' on Monday, Wednesday and Friday. Log: $LogDir\run-<yyyyMMdd>.log. Made by scripts\register_task.ps1."
$task = New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Description $description

# --- report ----------------------------------------------------------------------------------

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
$replaces = ''
if ($existing) { $replaces = ' (replaces the task that is there now)' }
$dayNames = 'Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'
$days = @(for ($i = 0; $i -lt 7; $i++) { if ($trigger.DaysOfWeek -band (1 -shl $i)) { $dayNames[$i] } }) -join ','
$summary = @(
    "Task name:    $TaskName$replaces",
    "Runs as:      $userId, only while this user is signed in to Windows",
    "Schedule:     every Monday, Wednesday and Friday at $RunTime local time; first run $($firstRun.ToString('yyyy-MM-dd HH:mm', $Invariant))",
    "Start in:     $ProjectDir",
    "Log file:     $LogDir\run-<yyyyMMdd>.log, one per day",
    'Retries:      starts again every 5 hours, up to 01:30. Exit 75 (plan usage limit, or an',
    '              error the run resumes from) is tried again 5 hours later, up to 4 times. A start',
    "              does nothing once today's run finished (exit 0) or stopped with 78 (a setup or",
    '              sign-in problem) or 1 (closed after 3 errors), after 5 starts in a day, or while',
    '              another run is going. A run day goes from 05:00 to 05:00, like the YouTube quota.',
    "Day notes:    $LogDir\day-<yyyyMMdd of the run day>.done, .failed and .starts",
    'Missed run:   starts as soon as possible after a missed 05:30 start, with the same retries.',
    '              A run still paused at the end of its day goes on at the next scheduled start.',
    "Time limit:   6 hours; two runs never go at the same time ($LogDir\run.lock)",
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
