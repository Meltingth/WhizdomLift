<#
.SYNOPSIS
  Read-only inspection of an installed Viewer release, its Scheduled Task and its listener.
  For the owner to run ELEVATED; it changes nothing.

.DESCRIPTION
  Answers, with evidence, which code serves the Viewer port:
    - the task: name, action, working directory, principal, triggers, last run, running instance PID;
    - the process listening on 127.0.0.1:<Port> and its parent chain (name, PID, start, path, command line, owner);
    - the manifest's SHA-256 against the expected value;
    - the SHA-256 of every file in the release folder, compared with the manifest's list when it has one;
    - the import / path lines of the launcher;
    - the ACLs (SDDL) of the release root, the release folder and every file - the values a rollback must restore.

  Every command here only reads: Get-*, Export-ScheduledTask (prints XML), Get-FileHash, Get-Acl,
  Get-NetTCPConnection, Get-CimInstance and the Task Scheduler COM GetRunningTasks.
  Nothing is started, stopped, registered, written or re-permissioned. The only file written is the
  report, in -OutDir, which must be outside any git checkout (operational data stays out of Git).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File inspect_viewer_release.ps1 `
     -TaskName <task> -ReleaseRoot <folder holding the releases> -ReleaseId <id> `
     -ManifestSha256 <expected> -Port 8765 -OutDir <folder outside git>
#>
param(
    [Parameter(Mandatory)][string]$TaskName,
    [Parameter(Mandatory)][string]$ReleaseRoot,
    [Parameter(Mandatory)][string]$ReleaseId,
    [Parameter(Mandatory)][string]$ManifestSha256,
    [Parameter(Mandatory)][int]$Port,
    [Parameter(Mandatory)][string]$OutDir
)
$ErrorActionPreference = 'Continue'

# the report must not land in a git checkout
$probe = (Resolve-Path -LiteralPath $OutDir -ErrorAction SilentlyContinue)
if (-not $probe) { Write-Error "OutDir does not exist: $OutDir"; exit 2 }
$d = $probe.Path
while ($d) {
    if (Test-Path -LiteralPath (Join-Path $d '.git')) { Write-Error "OutDir is inside a git checkout ($d) - choose a folder outside Git"; exit 2 }
    $parent = Split-Path -Parent $d
    if ($parent -eq $d) { break }
    $d = $parent
}

$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$out = Join-Path $probe.Path "viewer_release_inspect_$stamp.txt"
$lines = New-Object System.Collections.Generic.List[string]
function Say([string]$s) { $lines.Add($s); Write-Host $s }
function Section([string]$s) { Say ''; Say ('=' * 8 + " $s " + '=' * 8) }

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
Say "inspect_viewer_release  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')  elevated=$isAdmin  user=$env:USERNAME"
if (-not $isAdmin) { Say 'WARNING: not elevated - the task, the process owner and the release folder may be unreadable' }

# ---- task ---------------------------------------------------------------------------------
Section "Scheduled Task $TaskName"
try {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    Say "path        : $($t.TaskPath)$($t.TaskName)"
    Say "state       : $($t.State)"
    Say "principal   : user=$($t.Principal.UserId) group=$($t.Principal.GroupId) logon=$($t.Principal.LogonType) runlevel=$($t.Principal.RunLevel)"
    foreach ($a in $t.Actions) {
        Say "action      : execute=$($a.Execute)"
        Say "              arguments=$($a.Arguments)"
        Say "              workdir=$($a.WorkingDirectory)"
    }
    foreach ($tr in $t.Triggers) {
        Say ("trigger     : {0} delay={1} repeat={2}" -f $tr.CimClass.CimClassName, $tr.Delay, $tr.Repetition.Interval)
    }
    $i = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $t.TaskPath -ErrorAction SilentlyContinue
    if ($i) { Say "last run    : $($i.LastRunTime) result=$($i.LastTaskResult) next=$($i.NextRunTime) missed=$($i.NumberOfMissedRuns)" }
    Say '--- task XML ---'
    (Export-ScheduledTask -TaskName $TaskName -TaskPath $t.TaskPath) -split "`r?`n" | ForEach-Object { Say $_ }
} catch { Say "NOT READABLE: $($_.Exception.Message)" }

Section 'Running task instances (EnginePID)'
try {
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    $found = $false
    foreach ($r in $svc.GetRunningTasks(1)) {
        if ($r.Name -eq $TaskName) { Say "instance    : path=$($r.Path) enginePID=$($r.EnginePID) action=$($r.CurrentAction)"; $found = $true }
    }
    if (-not $found) { Say 'no running instance of this task' }
} catch { Say "NOT READABLE: $($_.Exception.Message)" }

# ---- listener -----------------------------------------------------------------------------
Section "Listener on port $Port"
$listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if (-not $listeners) { Say 'nothing listens on this port' }
foreach ($l in $listeners) {
    Say "listen      : $($l.LocalAddress):$($l.LocalPort) owner pid=$($l.OwningProcess)"
    $procId = $l.OwningProcess
    $depth = 0
    while ($procId -and $depth -lt 6) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
        if (-not $p) { Say "  pid $procId : not found"; break }
        $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction SilentlyContinue
        $owner = if ($o -and $o.ReturnValue -eq 0) { "$($o.Domain)\$($o.User)" } else { "unreadable (rc=$($o.ReturnValue))" }
        Say ("  {0}pid {1} {2} started={3} session={4} owner={5}" -f ('  ' * $depth), $p.ProcessId, $p.Name, $p.CreationDate, $p.SessionId, $owner)
        Say ("  {0}  path={1}" -f ('  ' * $depth), $p.ExecutablePath)
        Say ("  {0}  cmd={1}" -f ('  ' * $depth), $p.CommandLine)
        $procId = $p.ParentProcessId
        $depth++
    }
}

# ---- manifest and files ------------------------------------------------------------------
$rel = Join-Path $ReleaseRoot $ReleaseId
$man = Join-Path $ReleaseRoot "release-$ReleaseId.json"
Section 'Manifest'
try {
    $h = (Get-FileHash -LiteralPath $man -Algorithm SHA256 -ErrorAction Stop).Hash
    Say "manifest    : $man"
    Say "sha256      : $h"
    Say ("expected    : {0}  -> {1}" -f $ManifestSha256.ToUpper(), $(if ($h -eq $ManifestSha256.ToUpper()) { 'MATCH' } else { 'MISMATCH' }))
    $json = Get-Content -LiteralPath $man -Raw | ConvertFrom-Json
} catch { Say "NOT READABLE: $($_.Exception.Message)"; $json = $null }

# a manifest with a list of {path, sha256} (any of a few key spellings) is compared file by file
$expect = @{}
if ($json) {
    $lists = @($json.files, $json.Files, $json.entries) | Where-Object { $_ }
    foreach ($lst in $lists) {
        foreach ($e in @($lst)) {
            $pth = @($e.path, $e.Path, $e.name, $e.file) | Where-Object { $_ } | Select-Object -First 1
            $sha = @($e.sha256, $e.SHA256, $e.Sha256, $e.hash) | Where-Object { $_ } | Select-Object -First 1
            if ($pth -and $sha) { $expect[($pth -replace '/', '\').TrimStart('\')] = $sha.ToUpper() }
        }
    }
    if ($json.files -is [pscustomobject]) {                       # {"files": {"a.py": "<sha>"}}
        foreach ($pp in $json.files.PSObject.Properties) { $expect[($pp.Name -replace '/', '\')] = "$($pp.Value)".ToUpper() }
    }
    Say "manifest lists $($expect.Count) file hash(es)"
}

Section "Release files ($rel)"
try {
    $files = @(Get-ChildItem -LiteralPath $rel -Recurse -File -Force -ErrorAction Stop)
    Say "count       : $($files.Count)"
    $bad = 0
    foreach ($f in $files) {
        $relp = $f.FullName.Substring($rel.Length).TrimStart('\')
        $h = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
        $cmp = ''
        if ($expect.Count) {
            if (-not $expect.ContainsKey($relp)) { $cmp = '  NOT IN MANIFEST'; $bad++ }
            elseif ($expect[$relp] -ne $h) { $cmp = '  MISMATCH'; $bad++ }
            else { $cmp = '  ok' }
        }
        Say ("{0}  {1,8}  {2}{3}" -f $h, $f.Length, $relp, $cmp)
    }
    if ($expect.Count) {
        $have = $files | ForEach-Object { $_.FullName.Substring($rel.Length).TrimStart('\') }
        foreach ($k in $expect.Keys) { if ($have -notcontains $k) { Say "MISSING     : $k"; $bad++ } }
        Say "compare     : $bad difference(s) against the manifest"
    }
} catch { Say "NOT READABLE: $($_.Exception.Message)" }

Section 'Launcher import and path lines (run_viewer.py)'
foreach ($cand in @((Join-Path $rel 'run_viewer.py'))) {
    if (Test-Path -LiteralPath $cand) {
        Select-String -LiteralPath $cand -Pattern 'import|sys\.path|chdir|environ|LIFT_VIEW|ROOT|CODE|8765|127\.0\.0\.1|serve' |
            ForEach-Object { Say ("{0,4}: {1}" -f $_.LineNumber, $_.Line) }
    } else { Say "not found: $cand" }
}

Section 'ACLs (SDDL) - what a rollback must restore'
foreach ($x in @($ReleaseRoot, $rel, $man)) {
    try { Say "$x"; Say "  $((Get-Acl -LiteralPath $x -ErrorAction Stop).Sddl)" } catch { Say "  NOT READABLE: $($_.Exception.Message)" }
}
try {
    Get-ChildItem -LiteralPath $rel -Recurse -Force -ErrorAction Stop | ForEach-Object {
        Say ("{0}  {1}" -f $_.FullName.Substring($rel.Length).TrimStart('\'), (Get-Acl -LiteralPath $_.FullName).Sddl)
    }
} catch { Say "  NOT READABLE: $($_.Exception.Message)" }

[IO.File]::WriteAllLines($out, $lines)
Write-Host ''
Write-Host "report written: $out"
