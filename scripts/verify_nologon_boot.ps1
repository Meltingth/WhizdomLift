<#
.SYNOPSIS
    After a reboot: would every lift have started capturing with NOBODY logged on? Read-only.

.DESCRIPTION
    Run after the reboot test that install_capture_task_nologon.ps1 asks for. Opens no COM port and
    changes nothing; it reads the boot time, logon evidence, Task Scheduler history (if enabled),
    capture_launcher.log and capture_lift_<n>.log.

    This Gateway signs in AUTOMATICALLY 8-14 s after every boot (10 of 10 boots, Sep-Oct 2026), so
    "capture started before anyone logged on" can almost never be observed directly. Two kinds of
    proof are therefore accepted, and the report says which one it used:

      STRICT   the lift was recording (first data row) before the first logon at all;
      TRIGGER  the launcher run that started the lift ran non-interactively (session 0) and was
               fired by the BOOT trigger or the 15-minute TIME trigger - both fire without a logon.
               Needs Task Scheduler history (install with -EnableTaskHistory), because nothing else
               records which trigger fired.

    A run fired by the LOGON trigger proves the task's context works, not that it would have started
    without a logon - that gives INCONCLUSIVE, not PASS.

    Per lift, always required: a capture session since boot whose OWN rows and LIFT=<n> beacon show it
    recording (a failed first attempt cannot borrow a later session's data), started by a launcher run
    with interactive=False.

    Exit: 0 PASS, 1 FAIL, 2 INCONCLUSIVE, 3 the check itself could not run.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\verify_nologon_boot.ps1
#>
[CmdletBinding()]
param(
    [string] $Lifts = '1,2,3,5',
    # Your own logon time, if the detection below cannot see it. It never overrides a logon the
    # script detected itself: the EARLIER of the two is used.
    [string] $LogonTime = '',
    [string] $TaskName = 'WhizdomLift captures',
    # Testing only: synthetic logs, a fixed boot time, and a JSON file of Task Scheduler events
    # ([{"When":"yyyy-MM-dd HH:mm:ss","Id":118,"InstanceId":"{..}"}], Id 100 = started) standing in
    # for Task Scheduler history.
    [string] $Root = '',
    [string] $BootTime = '',
    [string] $TaskEventsFile = ''
)
$ErrorActionPreference = 'Stop'
$fmt = 'yyyy-MM-dd HH:mm:ss'
$inv = [Globalization.CultureInfo]::InvariantCulture

try {
$root = if ($Root) { $Root } else { Split-Path -Parent $PSScriptRoot }
$wanted = @($Lifts -split '[,;\s]+' | Where-Object { $_ -match '^\d+$' })
if (-not $wanted.Count) { Write-Host "ERROR: -Lifts '$Lifts' names no lift - nothing would be checked."; exit 3 }
$testMode = [bool]$BootTime

# Read a file another process is appending to; strip the NUL bytes a power cut leaves behind (the
# 9 Oct 13:22:44 cut did, in capture_launcher.log - unstripped they hid the next run's start line).
function Read-SharedLines([string] $path) {
    $fs = New-Object IO.FileStream($path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try {
        $sr = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8)
        $lines = New-Object Collections.Generic.List[string]
        while ($null -ne ($l = $sr.ReadLine())) { $lines.Add($l.Trim([char]0, [char]0xFEFF)) }
        return $lines
    } finally { $fs.Dispose() }
}

# start_captures.ps1 stamps lines with (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), which uses the
# running account's calendar: under a Thai culture that is the Buddhist year (2569 for 2026).
function Parse-Ts([string] $s) {
    $d = [datetime]::MinValue
    if ($s -notmatch '^(\d{4})(-\d\d-\d\d \d\d:\d\d:\d\d)$') { return $null }
    $y = [int]$Matches[1]
    if ($y -gt 2400) { $s = ('{0}{1}' -f ($y - 543), $Matches[2]) }
    if ([datetime]::TryParseExact($s, $fmt, $inv, [Globalization.DateTimeStyles]::None, [ref] $d)) { return $d }
    return $null
}

function Get-EventField($ev, [string] $name) {
    $x = [xml]$ev.ToXml()
    return ($x.Event.EventData.Data | Where-Object { $_.Name -eq $name } | Select-Object -First 1).'#text'
}

# ------------------------------------------------------------ boot
if ($testMode) {
    $boot = [datetime]::ParseExact($BootTime, $fmt, $inv)
    Write-Host ('boot          : {0}  (given with -BootTime - test mode)' -f $boot.ToString($fmt))
} else {
    # LastBootUpTime alone is wrong after a Fast Startup boot: it keeps the time of the last FULL boot,
    # possibly days earlier, and old logs would then count as "since boot". The latest kernel boot
    # events are written on every kind of boot, so the latest of all three is the real start.
    $cands = @((Get-CimInstance Win32_OperatingSystem).LastBootUpTime)
    $kb = Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-Boot'; Id = 27 } -MaxEvents 1 -ErrorAction SilentlyContinue
    $kg = Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-General'; Id = 12 } -MaxEvents 1 -ErrorAction SilentlyContinue
    if ($kb) { $cands += $kb.TimeCreated }
    if ($kg) { $cands += $kg.TimeCreated }
    $boot = ($cands | Sort-Object | Select-Object -Last 1)
    $btype = if ($kb -and $kb.Message -match '0x(\d)') { @{ '0' = 'full boot'; '1' = 'FAST STARTUP'; '2' = 'resume from hibernation' }[$Matches[1]] } else { 'unknown' }
    Write-Host ('boot          : {0}  ({1})' -f $boot.ToString($fmt), $btype)
}

# ------------------------------------------------------------ logon
$logonCands = @()
if (-not $testMode) {
    try {
        foreach ($s in @(Get-CimInstance Win32_LogonSession -Filter 'LogonType=2 or LogonType=10 or LogonType=11' -ErrorAction Stop)) {
            if ($s.StartTime -lt $boot) { continue }
            $acct = Get-CimAssociatedInstance -InputObject $s -Association Win32_LoggedOnUser -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $acct -or $acct.Domain -in @('Window Manager', 'Font Driver Host')) { continue }   # DWM-n / UMFD-n start at boot
            $logonCands += [pscustomobject]@{ When = $s.StartTime; Source = ('session {0}\{1}' -f $acct.Domain, $acct.Name) }
        }
    } catch { Write-Host ('  (logon sessions not readable: {0})' -f $_.Exception.Message) }
    # Sessions only show who is logged on NOW; a logon that has since signed out leaves this event.
    foreach ($e in @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Winlogon'; Id = 7001; StartTime = $boot } -ErrorAction SilentlyContinue)) {
        $logonCands += [pscustomobject]@{ When = $e.TimeCreated; Source = 'Winlogon logon event' }
    }
    foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='explorer.exe'" -ErrorAction SilentlyContinue)) {
        if ($p.CreationDate -ge $boot) { $logonCands += [pscustomobject]@{ When = $p.CreationDate; Source = 'explorer.exe' } }
    }
}
if ($LogonTime) { $logonCands += [pscustomobject]@{ When = [datetime]::ParseExact($LogonTime, $fmt, $inv); Source = 'given with -LogonTime' } }
$logon = $null
if ($logonCands.Count) {
    $logon = ($logonCands | Sort-Object When | Select-Object -First 1).When
    $list = ($logonCands | Sort-Object When | ForEach-Object { '{0} {1}' -f $_.When.ToString('HH:mm:ss'), $_.Source } | Select-Object -Unique) -join '; '
    Write-Host ('first logon   : {0}  (+{1:N0} s after boot; earliest of: {2})' -f $logon.ToString($fmt), ($logon - $boot).TotalSeconds, $list)
} else {
    Write-Host 'first logon   : none seen since boot'
}
$autoSignIn = $logon -and (($logon - $boot).TotalSeconds -lt 90)
if ($autoSignIn) { Write-Host '                -> automatic sign-in: STRICT proof is not possible this boot; TRIGGER proof is needed' }

# ------------------------------------------------------------ which trigger fired, per task run
# At boot the boot trigger and the logon trigger both fire, ~12 s apart, and both are delayed by the
# same 2 minutes; IgnoreNew then drops whichever comes second. Their times alone cannot say which one
# launched the run. Every trigger event (107/110/118/119) and the "task started" event (100) carry the
# instance GUID, so a run is matched to the instance that actually STARTED just before it, and that
# instance to its trigger. Time proximity is only the fallback when no event 100 is recorded.
$taskPath = '\' + $TaskName
$triggers = @()
$starts = @()
$history = $false
$kindOf = @{ 118 = 'boot'; 119 = 'logon'; 107 = 'time'; 110 = 'manual' }
if ($TaskEventsFile) {
    $history = $true
    # [{"When":"yyyy-MM-dd HH:mm:ss","Id":118,"InstanceId":"{...}"}] - InstanceId optional; Id 100 = started
    # Assign first: on PowerShell 5.1 ConvertFrom-Json emits a JSON array as ONE object, and @(...)
    # around the pipeline would wrap it instead of enumerating it.
    $evs = Get-Content -LiteralPath $TaskEventsFile -Raw | ConvertFrom-Json
    foreach ($e in $evs) {
        $o = [pscustomobject]@{ When = [datetime]::ParseExact($e.When, $fmt, $inv); Kind = $kindOf[[int]$e.Id]; Instance = [string]$e.InstanceId }
        if ([int]$e.Id -eq 100) { $starts += $o } else { $triggers += $o }
    }
} elseif (-not $testMode) {
    $log = Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational' -ErrorAction SilentlyContinue
    if ($log -and $log.IsEnabled) {
        $history = $true
        foreach ($e in @(Get-WinEvent -FilterHashtable @{ LogName = 'Microsoft-Windows-TaskScheduler/Operational'; Id = 100, 107, 110, 118, 119; StartTime = $boot } -ErrorAction SilentlyContinue)) {
            if ((Get-EventField $e 'TaskName') -ne $taskPath) { continue }
            $o = [pscustomobject]@{ When = $e.TimeCreated; Kind = $kindOf[$e.Id]; Instance = [string](Get-EventField $e 'InstanceId') }
            if ($e.Id -eq 100) { $starts += $o } else { $triggers += $o }
        }
    }
}
Write-Host ('task history  : {0}' -f $(if ($history) { '{0} trigger event(s), {1} start event(s) for {2} since boot: {3}' -f $triggers.Count, $starts.Count, $taskPath, (($triggers | Sort-Object When | ForEach-Object { '{0} {1}' -f $_.When.ToString('HH:mm:ss'), $_.Kind }) -join ', ') } else { 'OFF - which trigger fired cannot be known (reinstall with -EnableTaskHistory)' }))

function Get-RunTrigger([datetime] $ts) {
    if (-not $history) { return 'unknown' }
    $st = $starts | Where-Object { $_.When -le $ts.AddSeconds(5) -and ($ts - $_.When).TotalSeconds -le 60 } | Sort-Object When | Select-Object -Last 1
    if ($st) {
        if (-not $st.Instance) { return 'unattributed' }
        $tr = $triggers | Where-Object { $_.Instance -eq $st.Instance } | Select-Object -First 1
        if ($tr) { return $tr.Kind } else { return 'unattributed' }
    }
    if ($starts.Count) { return 'none-recorded' }
    # No start events at all: the latest trigger event at most 2 minutes before the run.
    $tr = $triggers | Where-Object { $_.When -le $ts.AddSeconds(5) -and ($ts - $_.When).TotalSeconds -le 120 } | Sort-Object When | Select-Object -Last 1
    if ($tr) { return $tr.Kind } else { return 'none-recorded' }
}

if (-not $testMode) {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {
        $kinds = ($t.Triggers | ForEach-Object { $_.CimClass.CimClassName -replace '^MSFT_Task', '' -replace 'Trigger$', '' }) -join ','
        Write-Host ('task          : {0} logon={1} runlevel={2} triggers={3}' -f $t.Principal.UserId, $t.Principal.LogonType, $t.Principal.RunLevel, $kinds)
    } else { Write-Host "task          : '$TaskName' NOT FOUND" }
}

# ------------------------------------------------------------ launcher runs since boot
Write-Host ''
Write-Host 'launcher runs since boot (capture_launcher.log):'
$runs = New-Object Collections.Generic.List[object]
$startedBy = @{}
$cur = $null
foreach ($line in (Read-SharedLines (Join-Path $root 'capture_launcher.log'))) {
    if ($line.Length -lt 20) { continue }
    $ts = Parse-Ts $line.Substring(0, 19)
    if (-not $ts) { continue }
    if ($ts -lt $boot) { $cur = $null; continue }
    $msg = $line.Substring(19).Trim()
    if ($msg -match 'run start \| user=(\S+) \| interactive=(\w+) \| session=(\d+)') {
        $cur = [pscustomobject]@{ When = $ts; User = $Matches[1]; Interactive = $Matches[2]; Session = $Matches[3]
                                  Trigger = (Get-RunTrigger $ts); Summary = '' }
        $runs.Add($cur)
        continue
    }
    if (-not $cur) { continue }
    if ($msg -match '^lift (\d+) started on (\S+) as pid (\d+)') {
        if (-not $startedBy.ContainsKey($Matches[1])) { $startedBy[$Matches[1]] = New-Object Collections.Generic.List[object] }
        $startedBy[$Matches[1]].Add([pscustomobject]@{ When = $ts; Run = $cur; Port = $Matches[2] })
        $cur.Summary += ('start {0}@{1} ' -f $Matches[1], $Matches[2])
    } elseif ($msg -match 'nothing to start') { $cur.Summary += 'nothing-to-start ' }
    elseif ($msg -match '8s later - alive: (\S+)\s+gone: (\S+)') { $cur.Summary += ('alive:{0} gone:{1} ' -f $Matches[1], $Matches[2]) }
    elseif ($msg -match 'FATAL|UNHANDLED') { $cur.Summary += ('!! ' + $msg + ' ') }
}
if (-not $runs.Count) { Write-Host '  (none - the task has not run since this boot)' }
foreach ($r in $runs) {
    Write-Host ('  {0}  interactive={1} session={2} trigger={3}  {4}' -f $r.When.ToString('HH:mm:ss'), $r.Interactive, $r.Session, $r.Trigger, $r.Summary)
}

# ------------------------------------------------------------ per lift
Write-Host ''
Write-Host 'per lift:'
$verdicts = @()
foreach ($n in $wanted) {
    $path = Join-Path $root ("capture_lift_{0}.log" -f $n)
    if (-not (Test-Path -LiteralPath $path)) { Write-Host ("  lift {0}: FAIL - no {1}" -f $n, (Split-Path $path -Leaf)); $verdicts += 'FAIL'; continue }

    # Every session since boot, with rows and beacons counted INSIDE that session only.
    $sessions = New-Object Collections.Generic.List[object]
    $cs = $null
    foreach ($line in (Read-SharedLines $path)) {
        if ($line -match '^===== capture started (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+lift=(\S+)\s+port=(\S+)') {
            $ts = Parse-Ts $Matches[1]
            $cs = if ($ts -and $ts -ge $boot) { [pscustomobject]@{ Start = $ts; Port = $Matches[3]; Rows = 0; Beacon = $false; FirstRow = $null } } else { $null }
            if ($cs) { $sessions.Add($cs) }
            continue
        }
        if (-not $cs) { continue }
        if ($line -match '^(\d\d:\d\d:\d\d)\.\d+\s+\d+\s+[0-9A-Fa-f]{13}') {
            $cs.Rows++
            if (-not $cs.FirstRow) {
                # Rows carry the PC clock but no date: date it from the session header, rolling past midnight.
                $t = $cs.Start.Date + [TimeSpan]::Parse($Matches[1])
                if ($t -lt $cs.Start.AddMinutes(-5)) { $t = $t.AddDays(1) }
                $cs.FirstRow = $t
            }
        } elseif ($line -match '^--- rebound to (COM\d+)') {
            # A logger started with "auto" opens its session as port=AUTO and records where it landed.
            $cs.Port = $Matches[1]
        } elseif ($line -match ("LIFT={0}\b" -f $n)) { $cs.Beacon = $true }
    }
    if (-not $sessions.Count) { Write-Host ("  lift {0}: FAIL         no capture started since boot" -f $n); $verdicts += 'FAIL'; continue }
    $rec = $sessions | Where-Object { $_.Rows -gt 0 -and $_.Beacon } | Select-Object -First 1
    if (-not $rec) {
        Write-Host ("  lift {0}: FAIL         {1} capture session(s) since boot, none recorded data from a board announcing LIFT={0}" -f $n, $sessions.Count)
        $verdicts += 'FAIL'; continue
    }
    $failedBefore = @($sessions | Where-Object { $_.Start -lt $rec.Start }).Count
    $by = $null
    if ($startedBy.ContainsKey("$n")) { $by = $startedBy["$n"] | Where-Object { $_.When -le $rec.Start } | Select-Object -Last 1 }

    $problems = @()
    if (-not $by) { $problems += 'no launcher run since boot records starting it' }
    elseif ($by.Run.Interactive -ne 'False') { $problems += ('started by an interactive run (session {0}) - the old logon task, not the no-logon task' -f $by.Run.Session) }

    $strict  = $logon -and ($rec.FirstRow -lt $logon)
    $trigOk  = $by -and $by.Run.Interactive -eq 'False' -and ($by.Run.Trigger -in @('boot', 'time'))
    $proof = if ($problems.Count) { '' } elseif ($strict) { 'STRICT' } elseif ($trigOk) { 'TRIGGER' } else { '' }
    $why = @()
    if (-not $problems.Count -and -not $proof) {
        if ($by.Run.Trigger -eq 'logon')    { $why += 'started by the LOGON trigger - proves the context, not a no-logon start' }
        elseif ($by.Run.Trigger -eq 'manual'){ $why += 'started by a manual run' }
        elseif (-not $history)               { $why += 'which trigger fired is unknown (task history off)' }
        else                                 { $why += ('trigger {0}' -f $by.Run.Trigger) }
        if ($logon) { $why += ('first data {0}, after the logon at {1}' -f $rec.FirstRow.ToString('HH:mm:ss'), $logon.ToString('HH:mm:ss')) }
    }
    $verdict = if ($problems.Count) { 'FAIL' } elseif ($proof) { 'PASS' } else { 'INCONCLUSIVE' }
    $verdicts += $verdict
    Write-Host ('  lift {0}: {1,-12} first data {2} on {3} (+{4:N1} min after boot), rows {5}, run {6} trigger={7}{8}{9}{10}' -f
        $n, $(if ($proof) { "PASS/$proof" } else { $verdict }), $rec.FirstRow.ToString('HH:mm:ss'), $rec.Port, ($rec.FirstRow - $boot).TotalMinutes, $rec.Rows,
        $(if ($by) { $by.Run.When.ToString('HH:mm:ss') } else { '?' }), $(if ($by) { $by.Run.Trigger } else { '?' }),
        $(if ($failedBefore) { " [$failedBefore earlier session(s) recorded nothing]" } else { '' }),
        $(if ($problems.Count) { ' -- ' + ($problems -join '; ') } else { '' }),
        $(if ($why.Count) { ' -- ' + ($why -join '; ') } else { '' }))
}

Write-Host ''
if ($verdicts -contains 'FAIL') { Write-Host 'RESULT: FAIL'; exit 1 }
if ($verdicts -contains 'INCONCLUSIVE') {
    Write-Host 'RESULT: INCONCLUSIVE - the new task ran, but this boot cannot show it would have started with nobody logged on.'
    Write-Host '  Either reinstall with -EnableTaskHistory (records which trigger fired) and reboot again,'
    Write-Host '  or turn automatic sign-in off for one test boot and wait 10+ minutes at the sign-in screen.'
    exit 2
}
Write-Host 'RESULT: PASS - every lift was started by a run that needs no logon.'
exit 0
} catch {
    Write-Host ('ERROR: the check itself failed: {0}' -f $_.Exception.Message)
    Write-Host ('  at {0}' -f $_.InvocationInfo.PositionMessage)
    exit 3
}
