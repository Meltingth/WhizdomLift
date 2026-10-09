<#
.SYNOPSIS
    Start a log_lift.py capture for every lift that does not already have one.

.DESCRIPTION
    Idempotent on purpose: it looks at the process table first and only starts
    what is missing, so it is safe to run on a timer as a watchdog. Two
    processes recording one lift is the failure CLAUDE.md 6.8 is about - the
    second would find its port held, search forever and record nothing while
    looking alive.

    Ports are resolved ONCE, up front, by asking each board which lift it is
    (port_resolver.py). Letting four loggers each run their own search at boot
    works but has them queueing behind each other's probes; one shared scan is
    the same answer, sooner. A lift the scan cannot find is started with
    "auto" anyway, so it keeps looking on its own.

    Every capture is started with --follow, so a dongle moved to a different
    USB socket - and therefore a different COM number - is followed by the
    identity its board announces rather than lost.

    EVERY RUN APPENDS TO capture_launcher.log. That is not decoration. Run
    from a Scheduled Task this script has no console: it returned exit code 0
    for seven and a half hours while starting nothing, and the task reported
    "result=0" the whole time, which is the self-contradicting report of
    CLAUDE.md 6.15 with nowhere to read the contradiction. The log is where
    that evidence now lives.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\start_captures.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\start_captures.ps1 -Lifts 1,2,3,5
#>
[CmdletBinding()]
param(
    # A STRING, not [int[]], and that is deliberate. Invoked through
    # "powershell.exe -File script.ps1 -Lifts 1,2,3,5" - which is how a
    # Scheduled Task runs it - the arguments arrive as plain strings and
    # PowerShell binds "1,2,3,5" to [int[]] by parsing it as ONE number,
    # reading the commas as thousands separators: [int]"1,2,3,5" = 1235.
    # The script then hunted for a lift 1235 every 15 minutes for seven and a
    # half hours and exited 0 each time. Taking a string and splitting it here
    # behaves the same from -File, from -Command, and interactively.
    [string] $Lifts = '1,2,3,5',
    [string] $Python = $null
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$LogPath = Join-Path $root 'capture_launcher.log'

function Say([string] $msg) {
    $line = '{0}  {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $msg
    Write-Host $msg
    # With two launchers running together, about 85% of their lines used to
    # vanish into an empty catch - and this log is the whole record of what a
    # run did (6.19). Retrying Add-Content did not help: on Windows PowerShell
    # 5.1 a failed Add-Content keeps its handle open until garbage collection,
    # so every retry inside the window failed as well. AppendAllText opens,
    # writes and closes deterministically, and then a retry can succeed.
    $utf8 = New-Object Text.UTF8Encoding $false
    for ($i = 0; $i -lt 40; $i++) {
        try { [IO.File]::AppendAllText($LogPath, $line + "`r`n", $utf8); return } catch { Start-Sleep -Milliseconds 50 }
    }
}

# Who is running this, and how? A run from a Scheduled Task and a run from a
# console differ in exactly the ways that broke this before, so both are on
# the record rather than assumed.
Say ('--- run start | user=' + $env:USERNAME +
     ' | interactive=' + [Environment]::UserInteractive +
     ' | session=' + (Get-Process -Id $PID).SessionId +
     ' | cwd=' + (Get-Location).Path + ' ---')

try {
    if (-not $Python) {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        $Python = if ($cmd) { $cmd.Source } else { 'C:\Python312\python.exe' }
        Say ('python resolved to ' + $Python + $(if ($cmd) { ' (from PATH)' } else { ' (fallback - not on PATH here)' }))
    }
    if (-not (Test-Path $Python)) {
        Say ('FATAL python not found at ' + $Python)
        exit 2
    }

    # pyserial is installed per-user, under
    # %APPDATA%\Python\Python312\site-packages. A process started from a
    # Scheduled Task does not get that directory on sys.path - APPDATA is set,
    # but Python's user-site is disabled in that context - so every logger the
    # task started died on "import serial" at line 25 before writing a single
    # line. The task still reported result=0. Putting the directory on
    # PYTHONPATH here is inherited by everything spawned below.
    # Run a native command and hand back its exit code and output. Two traps
    # in one helper: under ErrorActionPreference 'Stop' anything a native
    # command writes to stderr becomes a TERMINATING error, so a python
    # traceback aborts the script before its own exit-code check can run; and
    # the captured output arrives as an array of lines, which Test-Path and
    # string comparison then quietly fail on.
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

    # The question is not "does a site-packages directory exist" - under the
    # task, Test-Path said no for a directory that demonstrably does exist, and
    # putting that directory on PYTHONPATH did not help either: a process
    # started by the Scheduled Task cannot read the user profile at all. So ask
    # the only question that matters - can THIS interpreter, in THIS context,
    # import pyserial - and work down a list of remedies until it can.
    #
    # vendor\ is the one that actually holds, because it lives beside the repo
    # on D: instead of inside a profile:  pip install --target vendor pyserial
    $vendor = Join-Path $root 'vendor'
    $chk = Invoke-Native $Python @('-c', 'import serial')
    if ($chk.Code -ne 0) {
        Say 'pyserial not importable as-is - trying the known locations'
        foreach ($cand in @(
            @{ Name = 'vendor'; Path = $vendor },
            @{ Name = 'user site-packages'
               Path = (Invoke-Native $Python @('-c', 'import site;print(site.getusersitepackages())')).Out }
        )) {
            if (-not $cand.Path) { continue }
            $env:PYTHONPATH = $cand.Path
            $chk = Invoke-Native $Python @('-c', 'import serial')
            Say ('  tried ' + $cand.Name + ' (' + $cand.Path + ') -> ' +
                 $(if ($chk.Code -eq 0) { 'works' } else { 'no' }))
            if ($chk.Code -eq 0) { break }
        }
        if ($chk.Code -ne 0) { $env:PYTHONPATH = $null }
    }
    if ($chk.Code -ne 0) {
        Say 'FATAL this python cannot import pyserial, so every logger would die on startup'
        Say ('  interpreter : ' + $Python)
        Say ('  APPDATA     : ' + $env:APPDATA)
        foreach ($l in ($chk.Out -split "`r?`n" | Where-Object { $_.Trim() })) {
            Say ('  | ' + $l)
        }
        Say '  fix it once - no administrator rights needed, and it puts the'
        Say '  package outside the user profile where a task can reach it:'
        Say ('    & "' + $Python + '" -m pip install --target "' + $vendor + '" pyserial')
        exit 4
    }
    Say ('pyserial import check passed' +
         $(if ($env:PYTHONPATH) { ' via ' + $env:PYTHONPATH } else { ' (already on sys.path)' }))

    function Get-RunningLifts {
        # The second positional argument of log_lift.py is the lift. Matching
        # the first one as COM\d+ would miss a capture started as "auto" and
        # report a running logger as absent - which would then start a second.
        $out = @{}
        Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*log_lift*' } |
            ForEach-Object {
                if ($_.CommandLine -match 'log_lift\.py\s+(\S+)\s+(\S+)') {
                    $out[$Matches[2].ToUpper()] = @{ Pid = $_.ProcessId; Port = $Matches[1] }
                }
            }
        return $out
    }

    $wanted = @($Lifts -split '[,;\s]+' | Where-Object { $_ -ne '' })
    $bad = @($wanted | Where-Object { $_ -notmatch '^[0-9]+$' })
    if ($bad.Count -or $wanted.Count -eq 0) {
        Say ("FATAL cannot read -Lifts '$Lifts' as a list of lift numbers" +
             $(if ($bad.Count) { ' (bad: ' + ($bad -join ',') + ')' } else { '' }))
        exit 2
    }
    Say ('lifts requested: ' + ($wanted -join ', '))

    $running = Get-RunningLifts
    Say ('already capturing: ' + $(if ($running.Count) {
            (($running.Keys | Sort-Object) | ForEach-Object { "$_=$($running[$_].Pid)" }) -join ' '
        } else { '(none)' }))

    # A process started by the Scheduled Task reports an EMPTY CommandLine to
    # a query from an ordinary shell, so Get-RunningLifts cannot see it and
    # would start a second logger on the same lift - the corruption CLAUDE.md
    # 6.8 exists to prevent. Process EXISTENCE is still visible, so the logger
    # leaves its pid in capture_lift_<n>.pid and that is what gets checked.
    #
    # An earlier version used the log file's timestamp instead. That was worse
    # in a way worth remembering: a logger killed ten seconds ago has a log
    # that looks exactly as fresh as a live one, so the guard protected three
    # dead captures and the watchdog left them dead. A pid either exists or it
    # does not.
    $bootTime = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime

    # Since 9 Oct 2026 a logger holds a byte-range lock on capture_lift_<n>.lock
    # for its whole life, and the OS drops it the moment the process dies.
    # $true: a logger owns the lift. $false: nobody holds it - which does NOT
    # mean no logger: one started before the lock existed holds none. $null: no
    # lock file, or it cannot be opened. So only $true is ever acted on. The
    # probe takes the lock for an instant when it is free; a starting logger
    # retries for five seconds, so the two cannot trip each other.
    function Test-LiftLockHeld([string] $lift) {
        $f = Join-Path $root ("capture_lift_{0}.lock" -f $lift)
        if (-not (Test-Path -LiteralPath $f)) { return $null }
        try {
            $fs = New-Object IO.FileStream($f, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
        } catch { return $null }
        try {
            try { $fs.Lock(0, 1) } catch [System.IO.IOException] { return $true }
            $fs.Unlock(0, 1)
            return $false
        } finally { $fs.Dispose() }
    }

    # How much later than its pid file a process may have been created and
    # still be the file's writer. The clock is corrected from the network
    # seconds after boot - exactly when loggers start - so a pid file written
    # in the first ten minutes after boot gets 300 s; a later one 5 s, because
    # Windows hands a freed pid to a new process within a minute. log_lift.py
    # and capture_status.py use the same three numbers.
    function Get-PidReuseSlack([datetime] $written) {
        if (($written - $script:bootTime).TotalSeconds -lt 600) { return 300 }
        return 5
    }

    # Remove-Item can end the run with a terminating error, -ErrorAction or
    # not, when the file vanishes between resolving and deleting it - two
    # launchers at once, or a logger removing its own pid file on exit.
    function Remove-Quietly([string] $f) {
        try { Remove-Item -LiteralPath $f -ErrorAction Stop } catch { }
    }

    function Test-PidAlive([string] $lift) {
        # Anything failing in here answers "not alive", and that is safe: a
        # logger started for a lift that does have one is refused by the
        # lift's lock, or by its own pid-file check, and says so in its .exit
        # file. An error escaping from here used to end the whole run.
        try { return (Test-PidAliveInner $lift) }
        catch {
            Say ("lift ${lift}: could not judge its pid file (" + $_.Exception.Message + ") - treating it as not running")
            return $false
        }
    }

    function Test-PidAliveInner([string] $lift) {
        # A logger holding the lift's lock is alive, whatever its pid file says
        # and however the clock has moved - and its pid file is never deleted.
        if ((Test-LiftLockHeld $lift) -eq $true) { return $true }
        $f = Join-Path $root ("capture_lift_{0}.pid" -f $lift)
        $item = Get-Item -LiteralPath $f -ErrorAction SilentlyContinue
        # FileInfo loads its times lazily: a file gone by then reads 1601-01-01.
        if (-not $item -or $item.LastWriteTime.Year -lt 2000) { return $false }
        # A pid file written before the last boot names a pid from a machine
        # that no longer exists. Windows reuses pid numbers freely, so an
        # unrelated python.exe can land on it and the watchdog would then skip
        # that lift forever - silently, which is this project's whole failure
        # mode. Anything older than the boot is deleted rather than trusted.
        if ($item.LastWriteTime -lt $script:bootTime) {
            Say ("lift $lift has a pid file from before the last boot - discarding it")
            Remove-Quietly $f
            return $false
        }
        # The pid first, then the write time: a file rewritten in between is
        # then judged by a time at least as new as the pid it holds. (Read the
        # other way round, an old time paired with a new logger's pid made a
        # live logger look like a reused number.) An empty file - a logger
        # killed between creating and writing it - used to throw here and end
        # the whole run.
        $raw = Get-Content -LiteralPath $f -Raw -ErrorAction SilentlyContinue
        $item = Get-Item -LiteralPath $f -ErrorAction SilentlyContinue
        if ($null -eq $raw -or -not $item -or $item.LastWriteTime.Year -lt 2000) { return $false }
        $id = $raw.Trim()
        $written = $item.LastWriteTime
        if ($id -notmatch '^\d+$') { return $false }
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
        if ($null -eq $proc -or $proc.Name -ne 'python.exe') { return $false }
        # Pid numbers are reused while the machine runs, too: a logger killed
        # outright cannot remove its pid file, and a python started later can
        # land on the number. The logger that wrote the file existed when it
        # wrote it, so a process CREATED well after that write is somebody else.
        $slack = Get-PidReuseSlack $written
        if ($proc.CreationDate -and $proc.CreationDate -gt $written.AddSeconds($slack)) {
            Say ("lift $lift's pid file names pid $id, a python created " +
                 [int]($proc.CreationDate - $written).TotalSeconds + " s after the file was written - a reused pid, discarding it")
            # Only the exact file that was judged: same pid, same write time.
            $again = Get-Item -LiteralPath $f -ErrorAction SilentlyContinue
            if ($again -and $again.LastWriteTime -eq $written -and
                ((Get-Content -LiteralPath $f -Raw -ErrorAction SilentlyContinue) -match "^\s*$id\s*$")) {
                Remove-Quietly $f
            }
            return $false
        }
        return $true
    }

    # Why a logger this run started has already exited, in its own words:
    # log_lift.py writes capture_lift_<n>.exit on every way out - imports
    # included - as "<date> <time> pid=<n> <reason>". Quoted only when the pid
    # is the one started here AND the record is no older than that start, so
    # another process's reason is never passed off as this one's. No record
    # means the process never got as far as Python's exit handling.
    function Get-ExitReason([string] $lift, $procId, $since) {
        $f = Join-Path $root ("capture_lift_{0}.exit" -f $lift)
        $t = Get-Content -LiteralPath $f -Raw -ErrorAction SilentlyContinue
        if (-not ($t -and $procId -and $since)) { return $null }
        if ($t -notmatch ("^(\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d) pid={0} (.*)" -f $procId)) { return $null }
        $why = $Matches[2].Trim()
        $at = [datetime]::MinValue
        if (-not [datetime]::TryParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss',
                [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref] $at)) { return $null }
        if ($at -lt $since.AddSeconds(-5)) { return $null }
        return $why
    }

    $missing = @()
    foreach ($l in $wanted) {
        if ($running.ContainsKey("$l")) { continue }
        if (Test-PidAlive $l) {
            Say ("lift $l is not visible in the process table, but its lock or pid file shows a live logger - leaving it alone")
            continue
        }
        $missing += $l
    }
    if ($missing.Count -eq 0) {
        Say 'nothing to start - every requested lift is already capturing'
        exit 0
    }
    Say ('missing, will start: ' + ($missing -join ', '))

    # One shared identity scan. It never transmits, and a port another capture
    # holds comes back as "claimed" and is left alone.
    $map = @{}
    try {
        Say 'resolving ports by identity (a moment per free port)'
        # Keep stdout and stderr apart. Merging them with 2>&1 turns any
        # Python warning into a PowerShell error under ErrorActionPreference
        # 'Stop', and the log then shows one meaningless line of a traceback.
        $scan = Invoke-Native $Python @('port_resolver.py', '--json')
        if ($scan.Code -ne 0) {
            foreach ($l in ($scan.Out -split "`r?`n" | Where-Object { $_.Trim() })) {
                Say ('  port_resolver: ' + $l)
            }
            throw ('port_resolver exited ' + $scan.Code)
        }
        $rows = $scan.Out | ConvertFrom-Json
        foreach ($row in $rows) {
            if ($row.state -eq 'identified') { $map[[string]$row.lift] = $row.port }
        }
        Say ('scan says: ' + $(if ($rows) {
                ($rows | ForEach-Object { "$($_.port)=$(if ($_.state -eq 'identified') { 'lift' + $_.lift } else { $_.state })" }) -join ' '
            } else { '(no rows)' }))
    } catch {
        Say ('port scan failed (' + $_.Exception.Message + ') - every lift will start with auto')
    }

    $startedPid = @{}
    $startedAt = @{}
    function Start-Logger([string] $lift, [string] $port) {
        # not $args: that is an automatic variable in PowerShell
        $procArgs = @('log_lift.py', $port, "$lift", '--listen', '--follow')
        # Start-Process is enough. An earlier version used Win32_Process.Create
        # to escape the task's job object, on the theory that the task killed
        # its own children - it does not: a logger started this way from the
        # task has since run for hours. What actually killed them was
        # "import serial" failing, which the check above now prevents.
        try {
            $script:startedAt["$lift"] = Get-Date
            $p = Start-Process -FilePath $Python -ArgumentList $procArgs `
                               -WorkingDirectory $root -WindowStyle Hidden -PassThru
            Say ("lift $lift started on $port as pid $($p.Id)")
            $script:startedPid["$lift"] = $p.Id
        } catch {
            Say ("lift $lift FAILED to start on ${port}: " + $_.Exception.Message)
        }
    }

    # Lifts with a known port first; searches only once those hold their ports.
    # On 9 Oct 2026 this loop started Lift 1 as "auto" four seconds before Lift
    # 3 on COM21. Lift 1's search opened COM21 to listen for a beacon, Lift 3
    # met "Access is denied" three times, gave up, and was gone 12 seconds
    # later. A search reads a port a logger already holds as "claimed" and
    # leaves it alone - so the order alone closes the race on this side.
    # (log_lift.py also waits out a busy port now, for whatever order misses.)
    $fixed  = @($missing | Where-Object { $map.ContainsKey("$_") })
    $search = @($missing | Where-Object { -not $map.ContainsKey("$_") })
    foreach ($lift in $fixed) {
        Start-Logger $lift $map["$lift"]
        Start-Sleep -Seconds 2
    }
    if ($search.Count -and $startedPid.Count) {
        # A logger writes its pid file a moment before it opens its port, so
        # waiting for each one's pid file (plus two seconds) is waiting until
        # its open has been tried. That is all this can see from outside: a
        # logger that found its port busy is waiting it out by now, and one
        # that died is no longer worth waiting for. Python can take many
        # seconds to start straight after a boot, which is when this matters.
        $deadline = (Get-Date).AddSeconds(60)
        do {
            $pending = @($startedPid.Keys | Where-Object {
                $own = $startedPid[$_]
                $pf  = Join-Path $root ("capture_lift_{0}.pid" -f $_)
                $mine  = (Get-Content -LiteralPath $pf -Raw -ErrorAction SilentlyContinue) -match "^\s*$own\s*$"
                $alive = $null -ne (Get-Process -Id $own -ErrorAction SilentlyContinue)
                $alive -and -not $mine
            })
            if (-not $pending.Count) { break }
            Start-Sleep -Milliseconds 500
        } while ((Get-Date) -lt $deadline)
        Start-Sleep -Seconds 2
        $died = @($startedPid.Keys | Where-Object { $null -eq (Get-Process -Id $startedPid[$_] -ErrorAction SilentlyContinue) })
        Say ('known-port loggers claimed their lifts before the search started: ' +
             $(if ($pending.Count) { 'NO - lift ' + ($pending -join ',') + ' wrote no pid file in 60 s, searching anyway' }
               else { 'yes' }) +
             $(if ($died.Count) { ' (already exited: lift ' + ($died -join ',') + ')' } else { '' }))
    }
    foreach ($lift in $search) {
        Start-Logger $lift 'auto'
        Start-Sleep -Seconds 2
    }

    # Did the processes this run started actually survive the run? A Scheduled
    # Task can tear down its own job object on exit and take them with it, and
    # that failure is invisible from inside the run that caused it.
    Start-Sleep -Seconds 8
    $after = Get-RunningLifts
    $alive = @($missing | Where-Object { $after.ContainsKey("$_") -or (Test-PidAlive $_) })
    $dead = @($missing | Where-Object { -not ($after.ContainsKey("$_") -or (Test-PidAlive $_)) })
    Say ('8s later - alive: ' + $(if ($alive) { $alive -join ',' } else { 'none' }) +
         '  gone: ' + $(if ($dead) { $dead -join ',' } else { 'none' }))
    if ($dead.Count) {
        # This used to say, for every death, that they were "being killed,
        # not failing to start". On 9 Oct Lift 3 had in fact failed to start -
        # its own log said so - and the launcher asserted the opposite. Each
        # logger now leaves its reason with its pid, from its imports onward;
        # a process killed from outside cannot. Report what is known, and
        # assert nothing beyond it.
        $silent = @(); $explained = @(); $never = @()
        foreach ($l in $dead) {
            if (-not $startedPid.ContainsKey("$l")) {
                Say ("  lift $l was never started (the FAILED line above says why)")
                $never += $l
                continue
            }
            $why = Get-ExitReason $l $startedPid["$l"] $startedAt["$l"]
            if ($why) { Say ("  lift $l exited: " + $why); $explained += $l }
            else {
                Say ("  lift $l (pid " + $startedPid["$l"] + ") left no exit record - killed from outside, or it " +
                     "failed before Python could record anything (log_lift.py not compiling, the interpreter " +
                     "itself); run it by hand to see")
                $silent += $l
            }
        }
        if ($silent.Count) {
            Say ('WARNING processes started by this run are already gone without leaving a reason (lift ' +
                 ($silent -join ',') + ') - killed from outside, or failed before Python started')
        }
        if ($explained.Count) {
            Say ('WARNING processes started by this run are already gone (lift ' + ($explained -join ',') +
                 ') - each one''s own reason is above')
        }
        if ($never.Count) {
            Say ('WARNING lift ' + ($never -join ',') + ' could not be started at all - see the FAILED line above')
        }
    }
    Say '--- run end ---'
} catch {
    Say ('UNHANDLED ' + $_.Exception.GetType().Name + ': ' + $_.Exception.Message)
    Say ('  at ' + $_.InvocationInfo.PositionMessage)
    Say '--- run end (error) ---'
    exit 3
}
