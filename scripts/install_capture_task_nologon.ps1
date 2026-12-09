<#
.SYNOPSIS
    Make the lift captures start WITHOUT anyone logging on. Run from an ELEVATED PowerShell.

.DESCRIPTION
    Context. 6-9 Oct 2026 the Gateway was off for three days and seven hours - it did not power back
    on after the power came back (BIOS setting), and nothing outside it noticed. Logon was NOT what
    held capture back that time: this Gateway signs in automatically 8-14 s after every boot, and
    the old logon task then started capture within about two minutes. But that makes capture depend
    on automatic sign-in still working, and it keeps an administrator desktop signed in on an
    unattended machine. This task removes that dependency. Full record:
    docs/ops/2026-10-09_capture_without_logon.md

    What it does. Replaces the 'WhizdomLift captures' task IN PLACE - same name, same action, same
    start_captures.ps1 - with one that runs whether or not anyone is logged on, and fires:
      * at boot, after a delay so the USB-RS485 dongles finish enumerating;
      * at logon, after the same delay (with automatic sign-in the logon is ~12 s after boot, and an
        undelayed logon trigger would scan the ports before the boot delay could help);
      * every 15 minutes - start_captures.ps1 only starts what is missing.

    ONE task, on purpose. Two launcher runs at once scan the ports twice, and a scan holds each
    free port for up to ~35 s - exactly how Lift 3 lost its port at boot on 9 Oct (CLAUDE.md 6.20,
    P6). Since 10 Oct 2026 log_lift.py takes a per-lift lock and removes its pid file on every
    exit, so a second logger for the same lift now exits cleanly instead of leaving a dead pid
    (P5) - but overlapping runs are still wasted work and port contention at boot. A single task
    with MultipleInstances=IgnoreNew never overlaps itself. (Someone running start_captures.ps1 by
    hand still can - don't.)

    What it does NOT touch: start_captures.ps1, log_lift.py, any COM port. The four loggers running
    now were started by the OLD task inside the signed-in desktop session, so they keep running
    until that session ends (sign-out or reboot); then the new task brings them back within its boot
    delay or the next 15-minute run, in its own session-0 context.

    Requires elevation: a boot trigger and a Highest/SYSTEM principal can only be registered from an
    administrator token. Without one it refuses and changes nothing.

.PARAMETER RunAs
    S4U-Highest  (default) Same account, "run whether user is logged on or not", no password stored,
                 full token so the COM ports open regardless of their device ACL.
    S4U-Limited  Least privilege. UNVERIFIED whether the CH340 ports admit a non-interactive limited
                 token (could not be tested without stopping a live capture).
    SYSTEM       LocalSystem; files it creates are owned by SYSTEM.

.PARAMETER EnableTaskHistory
    Turns on the Microsoft-Windows-TaskScheduler/Operational event log (system-wide, off by default).
    Without it nothing records WHICH trigger started a run, and with automatic sign-in the reboot
    test cannot otherwise prove a no-logon start (verify_nologon_boot.ps1 then says INCONCLUSIVE).

.PARAMETER TimeLimitMinutes
    The old task had no limit; with IgnoreNew a single hung run would block every later run forever,
    silently. A normal run takes under two minutes. If the limit is hit, Task Scheduler stops that run;
    loggers it had just started may stop with it, and the next 15-minute run restarts them.

.EXAMPLE
    # From "Windows PowerShell" opened with "Run as administrator":
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\install_capture_task_nologon.ps1 -EnableTaskHistory

.NOTES
    Exit codes: 0 installed and self-test passed; 1 not elevated / busy - nothing changed;
    2 preflight failed - nothing changed; 3 registration failed (previous task kept or restored);
    4 registered but read-back does not match; 5 self-test failed; 6 unexpected error after registering.

    Rollback - ALSO from an elevated PowerShell (a non-elevated shell cannot replace a task that runs
    with a Highest/SYSTEM principal):
        powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\install_capture_task.ps1
    which puts back the logon-only task, or re-register the exact definition this script backed up:
        Register-ScheduledTask -TaskName 'WhizdomLift captures' -Xml (Get-Content <backup.xml> -Raw) -Force
    Neither stops a running logger. -WhatIf is deliberately not offered (CLAUDE.md 6.16).
#>
[CmdletBinding()]
param(
    [ValidateSet('S4U-Highest', 'S4U-Limited', 'SYSTEM')]
    [string] $RunAs = 'S4U-Highest',
    [string] $TaskName = 'WhizdomLift captures',
    # A string, as start_captures.ps1 takes it: "1,2,3,5" bound to [int[]] once became 1235.
    [string] $Lifts = '1,2,3,5',
    [int]    $WatchdogMinutes = 15,
    [int]    $BootDelayMinutes = 2,
    [int]    $TimeLimitMinutes = 30,
    # Outside git on purpose: the exported XML names the account and local paths.
    [string] $BackupDir = 'D:\WhizdomLift-releases\task-backups',
    [switch] $EnableTaskHistory,
    [switch] $SkipSelfTest
)

$ErrorActionPreference = 'Stop'

# $PSScriptRoot is read in the body: on Windows PowerShell 5.1 with -File it reads empty inside a
# CmdletBinding() param default expression.
$root     = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $PSScriptRoot 'start_captures.ps1'
$logPath  = Join-Path $root 'capture_launcher.log'
# capture_status.py opens its logs and pid files RELATIVE to the working directory, and an elevated
# console starts in C:\Windows\System32 - where it would find nothing and report every lift missing.
Set-Location -LiteralPath $root

function Step([string] $msg) { Write-Host ''; Write-Host "== $msg" }

# Run a native command without letting stderr become a terminating error (EAP 'Stop').
function Invoke-Native([string] $exe, [string[]] $arguments) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $exe @arguments 2>&1 | Out-String
        return @{ Code = $LASTEXITCODE; Out = $out.Trim() }
    } finally {
        $ErrorActionPreference = $prev
    }
}

# Launcher timestamps use the running account's calendar (Buddhist year under a Thai culture).
function Parse-LauncherTs([string] $line) {
    if ($line -notmatch '^\W*(\d{4})(-\d\d-\d\d \d\d:\d\d:\d\d)') { return $null }
    $y = [int]$Matches[1]; if ($y -gt 2400) { $y -= 543 }
    $d = [datetime]::MinValue
    if ([datetime]::TryParseExact(('{0}{1}' -f $y, $Matches[2]), 'yyyy-MM-dd HH:mm:ss',
            [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref] $d)) { return $d }
    return $null
}

# ------------------------------------------------------------------ preflight
Step 'preflight'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$elevated = ([Security.Principal.WindowsPrincipal] $identity).IsInRole(
                [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $elevated) {
    Write-Host 'NOT ELEVATED - nothing was changed.'
    Write-Host 'Open "Windows PowerShell" with "Run as administrator" and run this script again.'
    exit 1
}
Write-Host ('elevated as {0}, working directory {1}' -f $identity.Name, (Get-Location).Path)

if (-not (Test-Path -LiteralPath $launcher)) { Write-Host "FATAL cannot find $launcher"; exit 2 }
if ($Lifts -notmatch '^\s*\d+(\s*,\s*\d+)*\s*$') { Write-Host "FATAL -Lifts '$Lifts' is not a list of lift numbers"; exit 2 }
$Lifts = ($Lifts -replace '\s', '')

# The interpreter start_captures.ps1 falls back to when python is not on PATH - which is the case
# for SYSTEM, and may be for an S4U logon.
$py = 'C:\Python312\python.exe'
if (-not (Test-Path -LiteralPath $py)) { Write-Host "FATAL $py not found"; exit 2 }
$prevPP = $env:PYTHONPATH
$env:PYTHONPATH = Join-Path $root 'vendor'
$imp = Invoke-Native $py @('-c', 'import serial; print(serial.__version__)')
$env:PYTHONPATH = $prevPP
if ($imp.Code -ne 0) { Write-Host "FATAL pyserial is not importable from vendor\: $($imp.Out)"; exit 2 }
Write-Host ('python {0}, pyserial {1} via vendor\' -f $py, $imp.Out)

$old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$backup = $null
if ($old) {
    Write-Host ('existing task: principal {0} / {1} / {2}, state {3}' -f
                $old.Principal.UserId, $old.Principal.LogonType, $old.Principal.RunLevel, $old.State)
    if ($old.State -eq 'Running') {
        Write-Host 'the launcher is mid-run right now - wait a minute and run this again (nothing was changed).'
        exit 1
    }
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    $backup = Join-Path $BackupDir ('{0}_{1:yyyyMMdd_HHmmss}.xml' -f ($TaskName -replace '\W', '_'), (Get-Date))
    Export-ScheduledTask -TaskName $TaskName | Set-Content -LiteralPath $backup -Encoding Unicode
    if (-not (Test-Path -LiteralPath $backup) -or (Get-Item -LiteralPath $backup).Length -lt 200) {
        Write-Host "FATAL could not back up the existing task to $backup - nothing was changed."
        exit 2
    }
    Write-Host "backed up the existing task to $backup"
} else {
    Write-Host "no task named '$TaskName' yet - creating it"
}

$statusBefore = Invoke-Native $py @('capture_status.py')
Write-Host ('capture_status before: exit {0} ({1})' -f $statusBefore.Code,
            $(if ($statusBefore.Code -eq 0) { 'all capturing' } else { 'NOT all capturing - see below' }))
if ($statusBefore.Code -ne 0) { $statusBefore.Out -split "`r?`n" | ForEach-Object { Write-Host "  | $_" } }

# ------------------------------------------------------------------ definition
Step 'building the task'
$argLine = ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -Lifts {1}' -f $launcher, $Lifts)
$action  = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argLine -WorkingDirectory $root

$delay = ('PT{0}M' -f $BootDelayMinutes)
$boot = New-ScheduledTaskTrigger -AtStartup
$boot.Delay = $delay
$logon = New-ScheduledTaskTrigger -AtLogOn
$logon.Delay = $delay
$first = (Get-Date).AddMinutes(3)
$first = $first.AddSeconds(-$first.Second)
$repeatForever = { New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes $WatchdogMinutes) }
$repeatLong    = { New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes $WatchdogMinutes) `
                                           -RepetitionDuration (New-TimeSpan -Days 3650) }

switch ($RunAs) {
    'S4U-Highest' { $principal = New-ScheduledTaskPrincipal -UserId ('{0}\{1}' -f $env:USERDOMAIN, $env:USERNAME) -LogonType S4U -RunLevel Highest }
    'S4U-Limited' { $principal = New-ScheduledTaskPrincipal -UserId ('{0}\{1}' -f $env:USERDOMAIN, $env:USERNAME) -LogonType S4U -RunLevel Limited }
    'SYSTEM'      { $principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\SYSTEM' -LogonType ServiceAccount -RunLevel Highest }
}

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes $TimeLimitMinutes)

$desc = ("Keeps log_lift.py capturing for lifts $Lifts, with or without a logged-on user " +
         "(boot/logon +${BootDelayMinutes}m, every ${WatchdogMinutes}m). Starts only what is missing. " +
         "Installed by scripts/install_capture_task_nologon.ps1 ($RunAs).")

# ------------------------------------------------------------------ register
Step "registering '$TaskName' ($RunAs)"
$registered = $null
$errors = @()
foreach ($form in @(@{ Name = 'repeat forever'; Build = $repeatForever },
                    @{ Name = 'repeat for 10 years'; Build = $repeatLong })) {
    try {
        $triggers = @($boot, $logon, (& $form.Build))
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers `
            -Settings $settings -Principal $principal -Description $desc -Force -ErrorAction Stop | Out-Null
        $registered = $form.Name
        break
    } catch {
        $errors += ('{0}: {1}' -f $form.Name, ($_.Exception.Message -replace "`r?`n", ' '))
    }
}
if (-not $registered) {
    Write-Host 'REGISTRATION FAILED:'
    $errors | ForEach-Object { Write-Host "  - $_" }
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) -and $backup) {
        Write-Host "the task is gone - restoring the backup $backup"
        try {
            Register-ScheduledTask -TaskName $TaskName -Xml (Get-Content -LiteralPath $backup -Raw) -Force -ErrorAction Stop | Out-Null
            Write-Host 'restored the previous task.'
        } catch {
            Write-Host ('RESTORE FAILED: ' + $_.Exception.Message)
            Write-Host 'run install_capture_task.ps1 from this elevated window to put the logon task back.'
        }
    } else {
        Write-Host 'the previous task is still in place, unchanged.'
    }
    exit 3
}

try {
    # -------------------------------------------------------------- task history (optional)
    if ($EnableTaskHistory) {
        Step 'enabling Task Scheduler history (Microsoft-Windows-TaskScheduler/Operational)'
        $wev = Invoke-Native 'wevtutil.exe' @('set-log', 'Microsoft-Windows-TaskScheduler/Operational', '/enabled:true')
        $now = (Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational').IsEnabled
        Write-Host ('  wevtutil exit {0}; log enabled now: {1}' -f $wev.Code, $now)
    }

    # -------------------------------------------------------------- read back
    # Report what Task Scheduler holds, not what was asked for (CLAUDE.md 6.16).
    Step 'registered - read back from Task Scheduler'
    $t = Get-ScheduledTask -TaskName $TaskName
    Write-Host ('  principal : {0}  logon={1}  runlevel={2}' -f $t.Principal.UserId, $t.Principal.LogonType, $t.Principal.RunLevel)
    foreach ($tr in $t.Triggers) {
        $kind = $tr.CimClass.CimClassName -replace '^MSFT_Task', '' -replace 'Trigger$', ''
        Write-Host ('  trigger   : {0,-7} delay={1} interval={2} duration={3}' -f $kind,
            $(if ($tr.Delay) { $tr.Delay } else { '-' }),
            $(if ($tr.Repetition.Interval) { $tr.Repetition.Interval } else { '-' }),
            $(if ($tr.Repetition.Duration) { $tr.Repetition.Duration } else { $(if ($tr.Repetition.Interval) { 'forever' } else { '-' }) }))
    }
    Write-Host ('  settings  : multipleInstances={0} timeLimit={1} startWhenAvailable={2}' -f
                $t.Settings.MultipleInstances, $t.Settings.ExecutionTimeLimit, $t.Settings.StartWhenAvailable)
    Write-Host ('  repetition form used: {0}' -f $registered)
    $noLogon = $t.Principal.LogonType -in @('S4U', 'ServiceAccount', 'Password')
    $hasBoot = @($t.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' }).Count -gt 0
    if (-not $noLogon -or -not $hasBoot) {
        Write-Host 'FAIL: the registered task does not run without a logon at boot (see the read-back above).'
        exit 4
    }

    # -------------------------------------------------------------- self-test
    if ($SkipSelfTest) {
        Write-Host ''
        Write-Host 'self-test skipped (-SkipSelfTest).'
    } else {
        Step 'self-test: run the task once now, in its no-logon context'
        # Not while an instance is running: IgnoreNew would drop this start, and the lines read back
        # would belong to some other run.
        $waitUntil = (Get-Date).AddSeconds(150)
        while ((Get-ScheduledTask -TaskName $TaskName).State -eq 'Running' -and (Get-Date) -lt $waitUntil) { Start-Sleep -Seconds 5 }
        $since = Get-Date
        Start-ScheduledTask -TaskName $TaskName
        $deadline = (Get-Date).AddSeconds(150)
        $restarted = $false
        do {
            Start-Sleep -Seconds 5
            $info  = Get-ScheduledTaskInfo -TaskName $TaskName
            $state = (Get-ScheduledTask -TaskName $TaskName).State
            if (-not $restarted -and $state -ne 'Running' -and $info.LastRunTime -lt $since.AddSeconds(-2) -and ((Get-Date) - $since).TotalSeconds -gt 20) {
                Start-ScheduledTask -TaskName $TaskName      # the first start was swallowed; try once more
                $restarted = $true
            }
        } while (((Get-Date) -lt $deadline) -and ($state -eq 'Running' -or $info.LastRunTime -lt $since.AddSeconds(-2)))

        # Only this run's lines: from the last "run start" stamped at or after the self-test began.
        $all = @(Get-Content -LiteralPath $logPath -Encoding UTF8)
        $startIdx = -1
        for ($i = $all.Count - 1; $i -ge 0; $i--) {
            if ($all[$i] -match 'run start \| user=') {
                $ts = Parse-LauncherTs $all[$i]
                if ($ts -and $ts -ge $since.AddSeconds(-2)) { $startIdx = $i }
                break
            }
        }
        $thisRun = if ($startIdx -ge 0) { @($all[$startIdx..($all.Count - 1)]) } else { @() }
        $runLine = if ($thisRun.Count) { $thisRun[0] } else { $null }
        # start_captures.ps1 ends a healthy run in one of two ways: "--- run end ---" after starting
        # something, or "nothing to start" followed straight by exit 0 when every lift is capturing.
        $endOk  = @($thisRun | Where-Object { $_ -match '--- run end ---$' -or $_ -match 'nothing to start - every requested lift is already capturing' }).Count -gt 0
        $idle   = @($thisRun | Where-Object { $_ -match 'nothing to start' }).Count -gt 0
        $bad    = @($thisRun | Where-Object { $_ -match 'FATAL|UNHANDLED|run end \(error\)' })
        Write-Host ('  task state {0}, last result {1}, last run {2}' -f $state, $info.LastTaskResult, $info.LastRunTime)
        Write-Host '  capture_launcher.log lines from this run:'
        $thisRun | ForEach-Object { Write-Host "    $_" }

        $ctxOk = $false
        if ($runLine -match 'interactive=(\w+) \| session=(\d+)') { $ctxOk = ($Matches[1] -eq 'False' -and $Matches[2] -eq '0') }
        $statusAfter = Invoke-Native $py @('capture_status.py')

        Write-Host ''
        if ($runLine -and $ctxOk -and $endOk -and -not $bad.Count -and $info.LastTaskResult -eq 0 -and $statusAfter.Code -eq 0) {
            Write-Host 'SELF-TEST PASS: the task ran non-interactively in session 0, the launcher finished cleanly,'
            Write-Host '  and capture_status reports every lift capturing.'
            if ($idle) {
                Write-Host '  Every lift was already capturing, so this run started no logger: it proves the task'
                Write-Host '  runs in its no-logon context, NOT that a logger it starts can open its COM port.'
                Write-Host '  Only the reboot test below proves that.'
            }
        } else {
            Write-Host 'SELF-TEST FAIL - what did not hold:'
            if (-not $runLine)               { Write-Host '  - no "run start" line from this run in capture_launcher.log (did the task run at all?)' }
            elseif (-not $ctxOk)             { Write-Host "  - the run was not non-interactive/session 0: $runLine" }
            if ($runLine -and -not $endOk)   { Write-Host '  - the run neither reached "--- run end ---" nor reported "nothing to start" within 150 s' }
            if ($bad.Count)                  { $bad | ForEach-Object { Write-Host "  - $_" } }
            if ($info.LastTaskResult -ne 0)  { Write-Host ('  - last task result {0}' -f $info.LastTaskResult) }
            if ($statusAfter.Code -ne 0)     { Write-Host '  - capture_status is not all-capturing:'; $statusAfter.Out -split "`r?`n" | ForEach-Object { Write-Host "      | $_" } }
            Write-Host ''
            Write-Host 'The new task is still registered. Roll back from THIS elevated window with install_capture_task.ps1,'
            Write-Host 'or re-register the backup shown above.'
            exit 5
        }
    }
} catch {
    Write-Host ('UNEXPECTED ERROR after registering: ' + $_.Exception.Message)
    Write-Host ('  at ' + $_.InvocationInfo.PositionMessage)
    Write-Host 'The new task is registered; check it with Get-ScheduledTask, or roll back as described in the header.'
    exit 6
}

# ------------------------------------------------------------------ next
Write-Host ''
Write-Host 'NEXT - the real test (CLAUDE.md 6.16/6.19: prove recovery, do not just run it):'
Write-Host '  1. restart the Gateway (or, to test the BIOS setting too, cut its power at the wall and restore it)'
Write-Host '  2. wait 10 minutes, then run (no elevation needed):'
Write-Host ('       powershell -NoProfile -ExecutionPolicy Bypass -File "{0}"' -f (Join-Path $PSScriptRoot 'verify_nologon_boot.ps1'))
Write-Host '     PASS = every lift was started by a run that needs no logon.'
if (-not $EnableTaskHistory -and -not (Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational').IsEnabled) {
    Write-Host '     Task history is OFF: with automatic sign-in the result will be INCONCLUSIVE.'
    Write-Host '     Rerun this installer with -EnableTaskHistory first.'
}
Write-Host ''
Write-Host 'Hand-over: the loggers running now belong to the signed-in session and keep running until it'
Write-Host 'ends; after that this task restarts them (boot +2 min, or the next 15-minute run).'
if ($backup) { Write-Host ''; Write-Host "previous task definition: $backup" }
exit 0
