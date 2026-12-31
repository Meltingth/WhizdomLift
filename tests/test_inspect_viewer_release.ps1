# Offline only. Real fixture files and hashes, no Task Scheduler, processes, ports or ACL reads.
# Run with Windows PowerShell 5.1 or pwsh: -NoProfile -File tests/test_inspect_viewer_release.ps1
$ErrorActionPreference = 'Stop'
$inspector = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\inspect_viewer_release.ps1'
$temp = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
$sandbox = Join-Path $temp ("viewer fixture " + [guid]::NewGuid().ToString('N'))
$tree = Join-Path $sandbox 'releases'
$folder = Join-Path $tree 'example'
$manifest = Join-Path $tree 'release-example.json'
$python = Join-Path $sandbox 'python.exe'
$launcher = Join-Path $folder 'run_viewer.py'
$arguments = '-I -B -S "' + $launcher + '"'
$start = [datetime]'2026-03-12T04:50:00'
$taskId = 'inspect-fixture'
$portNumber = 19000
$service = 'S-1-5-19'

function Get-ScheduledTask {
    if ($scenario -eq 'denied task') { throw [UnauthorizedAccessException]::new() }
    $action = [pscustomobject]@{
        Execute = $python; Arguments = $arguments; WorkingDirectory = $folder
    }
    $boot = [pscustomobject]@{
        CimClass = @{CimClassName='MSFT_TaskBootTrigger'}; Enabled=$true; Delay='PT20S'
        Repetition=@{Interval='PT5M'}
    }
    $task = [pscustomobject]@{
        TaskName = $taskId; TaskPath = '\'; State = 'Running'
        Principal = @{UserId='LOCAL SERVICE'; LogonType='ServiceAccount'}
        Actions = @($action); Triggers = @($boot)
    }
    switch ($scenario) {
        'other path' { $task.TaskPath = '\other\' }
        'other name' { $task.TaskName = 'other' }
        'other principal' { $task.Principal.UserId = 'S-1-5-18' }
        'inactive' { $task.State = 'Ready' }
        'extra action' { $task.Actions += $action }
        'other launcher' { $action.Arguments = $arguments.Replace('run_viewer.py','other.py') }
        'other workdir' { $action.WorkingDirectory = $tree }
        'no watchdog' { $boot.Repetition = $null }
        'disabled trigger' { $boot.Enabled = $false }
    }
    $task
}
function Get-ScheduledTaskInfo { [pscustomobject]@{LastRunTime=$start; LastTaskResult=267009} }
function Export-ScheduledTask { '<Task><Description>fixture</Description></Task>' }
function New-Object {
    param([Parameter(Position=0)]$TypeName, $ComObject)
    if ($TypeName) { return Microsoft.PowerShell.Utility\New-Object $TypeName }
    if ($ComObject -ne 'Schedule.Service') { throw 'unexpected COM request' }
    $scheduler = [pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod Connect {}
    $scheduler | Add-Member ScriptMethod GetRunningTasks {
        $instance = [pscustomobject]@{
            Name=$taskId; Path="\$taskId"; EnginePID=101; State=4; CurrentAction=$python
        }
        if ($scenario -eq 'wrong instance') { $instance.Path = "\other\$taskId" }
        if ($scenario -eq 'unrelated engine') { $instance.EnginePID = 999 }
        if ($scenario -eq 'different action') { $instance.CurrentAction = 'other.exe' }
        if ($scenario -eq 'two instances') { $instance }
        $instance
    }
    $scheduler
}
function Get-NetTCPConnection {
    $listener = [pscustomobject]@{LocalAddress='127.0.0.1'; LocalPort=$portNumber; OwningProcess=101}
    if ($scenario -eq 'second listener') { $listener }
    if ($scenario -eq 'public listener') { $listener.LocalAddress = '0.0.0.0' }
    $listener
}
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_Service') {
        if ($scenario -eq 'other parent') { return @{ProcessId=99; State='Running'} }
        return @{ProcessId=100; State='Running'}
    }
    if ($Filter -match 'ProcessId\s*=\s*100$') {
        $created = $start.AddSeconds(-30)
        if ($scenario -eq 'reused parent') { $created = $start.AddSeconds(30) }
        return [pscustomobject]@{ProcessId=100; ParentProcessId=0; CreationDate=$created; SessionId=0}
    }
    $proc = [pscustomobject]@{
        ProcessId=101; ParentProcessId=100; Name='python.exe'; SessionId=0
        CreationDate=$start; ExecutablePath=$python; CommandLine="`"$python`" $arguments"
    }
    switch ($scenario) {
        'different executable' { $proc.ExecutablePath = Join-Path $tree 'python.exe' }
        'different arguments' { $proc.CommandLine += ' extra' }
        'wrong session' { $proc.SessionId = 1 }
        'different start' { $proc.CreationDate = $start.AddMinutes(5) }
    }
    $proc
}
function Invoke-CimMethod {
    if ($scenario -eq 'denied owner') { return @{ReturnValue=2} }
    if ($scenario -eq 'wrong owner') { return @{ReturnValue=0; Sid='S-1-5-18'} }
    @{ReturnValue=0; Sid=$service}
}
function Get-Acl {
    if ($scenario -eq 'denied acl') { throw [UnauthorizedAccessException]::new() }
    @{Sddl='D:(A;;FR;;;LS)'}
}

$failed = 0
$total = 0
function Test-Inspection([string]$scenario, [int]$want, [string]$content=$array, [int]$count=34) {
    [IO.File]::WriteAllText($manifest, $content, [Text.UTF8Encoding]::new($scenario -ne 'no BOM'))
    $pin = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash
    if ($scenario -eq 'wrong pin') { $pin = '0' * 64 }
    $params = @{
        TaskName=$taskId; Port=$portNumber; ReleaseRoot=$tree; ReleaseId='example'
        ManifestSha256=$pin; OutDir=$sandbox
    }
    if ($count -ne 34) { $params.ExpectedFileCount = $count }
    try {
        $output = & $inspector @params *>&1
        $actual = $LASTEXITCODE
    } catch {
        $output = $_.Exception.Message
        $actual = 'unhandled exception'
    }
    $report = @(Get-ChildItem -LiteralPath $sandbox -Filter 'viewer_release_inspect_*.txt')
    $text = if ($report.Count -eq 1) { Get-Content -LiteralPath $report[0].FullName -Raw }
    $status = @('PASS','FAIL','BLOCKED')[$want]
    $script:total++
    if ($actual -ne $want -or $text -notmatch "(?m)^RESULT=$status\s*$" -or
        ($want -eq 0 -and ($text -notmatch "$count/$count" -or $text -notmatch '<Task>' -or $text -notmatch 'D:\(')) -or
        ($scenario -eq 'wrong pin' -and $text -notmatch 'manifest SHA-256 mismatch')) {
        $script:failed++
        Write-Host "FAIL $scenario want=$want got=$actual $(($output | Select-Object -Last 1))"
        if ($text) { Write-Host (($text -split '\r?\n' | Select-Object -Last 4) -join ' ') }
    } else { Write-Host "ok $scenario -> $status" }
    foreach ($file in $report) { Remove-Item -LiteralPath $file.FullName }
}

function Test-Refusal([string]$scenario, [string]$destination, [string]$id='example') {
    $params = @{
        TaskName=$taskId; Port=$portNumber; ReleaseRoot=$tree; ReleaseId=$id
        ManifestSha256=(Get-FileHash -LiteralPath $manifest).Hash; OutDir=$destination
    }
    $output = & $inspector @params *>&1
    $script:total++
    if ($LASTEXITCODE -ne 1 -or (Get-ChildItem -LiteralPath $destination -Filter 'viewer_release_inspect_*.txt')) {
        $script:failed++
        Write-Host "FAIL $scenario expected refusal without writing a report"
    } else { Write-Host "ok $scenario -> refused" }
}

try {
    [void][IO.Directory]::CreateDirectory((Join-Path $folder 'lib'))
    [IO.File]::WriteAllText($python, 'dummy')
    $names = @('run_viewer.py','lift_view.py','board.html','lib/lift_now.py','lib/lift_decode.py')
    $names += 1..29 | ForEach-Object { "lib/item$_.py" }
    $rows = foreach ($name in $names) {
        $path = Join-Path $folder $name
        [IO.File]::WriteAllText($path, "# fixture $name")
        @{file=$name; sha256=(Get-FileHash -LiteralPath $path).Hash}
    }
    $array = ConvertTo-Json -InputObject $rows -Compress
    $map = @{}
    foreach ($row in $rows) { $map[$row.file] = $row.sha256 }
    $mapJson = ConvertTo-Json -InputObject @{files=$map} -Compress
    Test-Inspection 'top array' 0
    Test-Inspection 'no BOM' 0
    Test-Inspection 'wrapped array' 0 "{`"files`":$array}"
    Test-Inspection 'entries array' 0 "{`"entries`":$array}"
    Test-Inspection 'wrapped map' 0 $mapJson
    Test-Inspection 'duplicate map key' 1 ($mapJson.Replace('"board.html":','"board.html":"a","board.html":'))
    Test-Inspection 'duplicate row key' 1 ($array.Replace('"file":','"file":"a","file":'))
    Test-Inspection 'wrong pin' 1 'not JSON'
    Test-Inspection 'invalid json' 1 '['
    Test-Inspection 'empty list' 1 '[]'
    Test-Inspection 'no list' 1 '{}'
    Test-Inspection 'ambiguous lists' 1 "{`"entries`":$array,`"files`":$array}"
    Test-Inspection 'duplicate' 1 (ConvertTo-Json -InputObject ($rows + $rows[0]))
    Test-Inspection 'alias duplicate' 1 ($array.Replace('lib/item2.py','LIB\\item1.py'))
    Test-Inspection 'path traversal' 1 ($array.Replace('lib/item2.py','../item2.py'))
    Test-Inspection 'bad digest' 1 ($array.Replace($rows[0].SHA256,'abc'))
    Test-Inspection 'too few' 1 (ConvertTo-Json -InputObject $rows[0..32])
    $extra = Join-Path $folder 'extra.py'
    [IO.File]::WriteAllText($extra, 'added')
    Test-Inspection 'extra file' 1
    $newRow = @{file='extra.py'; sha256=(Get-FileHash -LiteralPath $extra).Hash}
    $more = ConvertTo-Json -InputObject ($rows + $newRow)
    Test-Inspection 'manifest and tree both larger' 1 $more
    Test-Inspection 'explicit larger release' 0 $more 35
    Remove-Item -LiteralPath $extra
    Remove-Item -LiteralPath $launcher
    Test-Inspection 'missing file' 1
    [IO.File]::WriteAllText($launcher,'altered')
    Test-Inspection 'changed file' 1
    [IO.File]::WriteAllText($launcher,'# fixture run_viewer.py')
    foreach ($case in 'other path','other name','other principal','inactive','extra action','other launcher',
        'other workdir','no watchdog','disabled trigger','public listener','second listener','wrong instance',
        'two instances','unrelated engine','reused parent','wrong owner','different executable',
        'different start','other parent','different action',
        'different arguments','wrong session') { Test-Inspection $case 1 }
    foreach ($case in 'denied task','denied acl','denied owner') { Test-Inspection $case 2 }
    $lock = [IO.File]::Open($launcher, 'Open', 'Read', 'None')
    try { Test-Inspection 'unreadable file' 2 } finally { $lock.Dispose() }
    $mockRepo = Join-Path $sandbox 'mockRepo'
    [void][IO.Directory]::CreateDirectory((Join-Path $mockRepo '.git'))
    Test-Refusal 'inside Git' $mockRepo
    Test-Refusal 'inside release' $folder
    Test-Refusal 'invalid release ID' $sandbox '..'
} finally {
    $resolved = (Resolve-Path -LiteralPath $sandbox).Path
    if ($resolved -eq $sandbox -and (Split-Path -Parent $resolved) -eq $temp.TrimEnd('\') -and
        (Split-Path -Leaf $resolved) -match '^viewer fixture [0-9a-f]{32}$') {
        Remove-Item -LiteralPath $resolved -Force -Recurse
    }
}
Write-Host "$total checks, $failed failures"
if ($failed) { exit 1 }
exit 0
