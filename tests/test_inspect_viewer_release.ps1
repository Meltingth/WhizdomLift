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
$taskId = 'inspect-fixture'
$portNumber = 19000
$service = 'S-1-5-19'

# Fixture clock and IDs are invented. The XML intentionally uses a different
# System/Execution PID from EventData/ProcessID, and no instance GUID on 129.
$fixtureTime = [datetimeoffset]'2031-02-18T00:37:02+07:00'
$start = [datetime]::SpecifyKind($fixtureTime.LocalDateTime, 'Unspecified')
$runId = '{abcdef01-1234-4abc-bdef-123456789abc}'
$previousId = '{abcdefff-1234-4abc-bdef-123456789abc}'
function Get-ScheduledTaskInfo {
    param($TaskName,$TaskPath)
    if ("$TaskPath$TaskName" -cne $fixturePath) { throw 'incorrect CIM task path' }
    $last = $start
    if ($scenario -like 'copied*' -or $scenario -like 'event*' -or $scenario -like 'boot*' -or
        $scenario -in 'demand','missing events','denied events','unrelated history','nested task','two start causes') {
        $last = $start.AddSeconds($start.Minute - $start.Second)
    }
    switch ($scenario) {
        'missing CIM time' { $last = $null }
        'CIM wrong second' { $last = $start.AddSeconds(1) }
        'CIM wrong date' { $last = $start.AddDays(-1).AddSeconds($start.Minute-$start.Second) }
        'CIM wrong hour' { $last = $start.AddHours(1).AddSeconds($start.Minute-$start.Second) }
        'CIM wrong minute' { $last = $start.AddMinutes(1).AddSeconds($start.Minute+1-$start.Second) }
        'copied with changed fraction' { $last = $last.AddTicks(1) }
        'copied CIM changed after' { if ($fixtureCounters.reads -eq 2) { $last = $start } }
        'UTC and ICT' { $last = $fixtureTime.UtcDateTime }
    }
    if ($scenario -eq 'CIM info other task') { $TaskName = 'unrelated' }
    [pscustomobject]@{TaskName=$TaskName; TaskPath=$TaskPath; LastRunTime=$last; LastTaskResult=267009; NextRunTime=$null}
}

function New-FixtureEvent([int]$Number, [string]$Instance, [int]$Engine, [datetimeoffset]$At) {
    $path = $fixturePath
    $stamp = $At.UtcDateTime.ToString('o')
    $activity = $Instance
    $provider = 'Microsoft-Windows-TaskScheduler'
    switch ($scenario) {
        'event wrong path' { if ($Number -eq 100) { $path = "\other\$taskId" } }
        'event wrong PID' { if ($Number -eq 129) { $Engine = 102 } }
        'event wrong engine' { if ($Number -eq 200) { $Engine = 102 } }
        'event wrong GUID' { if ($Number -eq 200) { $Instance = $previousId } }
        'event wrong start GUID' { if ($Number -eq 110) { $Instance = $activity = $previousId } }
        'event wrong activity' { if ($Number -eq 100) { $activity = $previousId } }
        'event wrong provider' { $provider = 'Other-Provider' }
        'event time no zone' { $stamp = $At.DateTime.ToString('o') }
        'event at limit' { $stamp = $At.AddSeconds(-5).UtcDateTime.ToString('o') }
        'event late' { if ($Number -eq 100) { $stamp = $At.AddMilliseconds(5001).UtcDateTime.ToString('o') } }
        'event one tick early' { if ($Number -eq 129) { $stamp = $At.AddSeconds(-5).AddTicks(-1).UtcDateTime.ToString('o') } }
        'event offset' { $stamp = $At.ToString('o') }
    }
    $data = "<Data Name='TaskName'>$path</Data>"
    $correlation = "<Correlation ActivityID='$activity'/>"
    if ($Number -eq 129) {
        $correlation = '<Correlation/>'
        if ($scenario -eq 'event conflicting 129 activity') { $correlation = "<Correlation ActivityID='$previousId'/>" }
        $data += "<Data Name='ProcessID'>$Engine</Data>"
        if ($scenario -eq 'event second 129 contradicts') { $data += "<Data Name='InstanceId'>$Instance</Data>" }
        if ($scenario -eq 'event duplicate field') { $data += "<Data Name='ProcessID'>$Engine</Data>" }
        if ($scenario -eq 'event conflicting 129 GUID') { $data += "<Data Name='InstanceId'>$previousId</Data>" }
    } elseif ($Number -eq 200) {
        $data += "<Data Name='TaskInstanceId'>$Instance</Data>"
        if ($scenario -ne 'event missing EnginePID') { $data += "<Data Name='EnginePID'>$Engine</Data>" }
    } else {
        $data += "<Data Name='InstanceId'>$Instance</Data>"
    }
    if ($scenario -eq 'event no correlation') { $correlation = '<Correlation/>' }
    $raw = "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>" +
        "<Provider Name='$provider'/><EventID>$Number</EventID><TimeCreated SystemTime='$stamp'/>" +
        "$correlation<Execution ProcessID='102'/><Channel>Microsoft-Windows-TaskScheduler/Operational</Channel>" +
        "</System><EventData>$data</EventData></Event>"
    $e = [pscustomobject]@{Raw=$raw; Id=$Number}
    $e | Add-Member ScriptMethod ToXml { $this.Raw }
    $e
}

function Get-WinEvent {
    param($FilterHashtable)
    if ($scenario -eq 'denied events') { throw [UnauthorizedAccessException]::new() }
    if ($scenario -eq 'missing events') { return }
    if ($FilterHashtable.LogName -ne 'Microsoft-Windows-TaskScheduler/Operational' -or
        $FilterHashtable.ProviderName -ne 'Microsoft-Windows-TaskScheduler' -or
        ($FilterHashtable.Id -join ',') -ne '100,110,118,129,200') { throw 'unexpected event query' }
    $cause = if ($scenario -like 'boot*') { 118 } else { 110 }
    if ($scenario -eq 'unrelated history') {
        foreach ($num in 100,110,129,200) {
            New-FixtureEvent $num $previousId 101 ($fixtureTime.AddDays(-1))
            New-FixtureEvent $num $previousId 303 ($fixtureTime.AddSeconds(-2))
        }
    }
    foreach ($num in 100,$cause,129,200) {
        if ($num -eq 118 -and $scenario -eq 'boot missing cause') { continue }
        if ($num -eq 118 -and $scenario -eq 'boot duplicate cause') { New-FixtureEvent $num $runId 101 $fixtureTime }
        if ($scenario -eq "event missing $num") { continue }
        New-FixtureEvent $num $runId 101 $fixtureTime
        if ($scenario -eq "event duplicate $num") { New-FixtureEvent $num $runId 101 $fixtureTime }
    }
    if ($scenario -eq 'two start causes') { New-FixtureEvent 118 $runId 101 $fixtureTime }
    if ($scenario -eq 'event second 129 contradicts') { New-FixtureEvent 129 $runId 303 $fixtureTime }
    if ($scenario -eq 'event reused PID in window') { New-FixtureEvent 200 $previousId 101 ($fixtureTime.AddSeconds(-2)) }
}

function Get-ScheduledTask {
    $fixtureCounters.reads++
    if ($scenario -eq 'denied task') { throw [UnauthorizedAccessException]::new() }
    $action = [pscustomobject]@{
        Execute = $python; Arguments = $arguments; WorkingDirectory = $folder
    }
    $boot = [pscustomobject]@{
        CimClass = @{CimClassName='MSFT_TaskBootTrigger'}; Enabled=$true; Delay='PT20S'
        Repetition=@{Interval='PT5M'}
    }
    $task = [pscustomobject]@{
        TaskName = $taskId; TaskPath = $fixtureFolder; State = 'Running'; Settings = @{Enabled=$true; MultipleInstances='IgnoreNew'}
        Principal = @{UserId='LOCAL SERVICE'; LogonType='ServiceAccount'}
        Actions = @($action); Triggers = @($boot)
    }
    switch ($scenario) {
        'two tasks' { $task }
        'other path' { $task.TaskPath = '\other\' }
        'other name' { $task.TaskName = 'other' }
        'other principal' { $task.Principal.UserId = 'S-1-5-18' }
        'disabled task' { $task.Settings.Enabled = $false }
        'parallel launch policy' { $task.Settings.MultipleInstances = 'Parallel' }
        'inactive' { $task.State = 'Ready' }
        'extra action' { $task.Actions += $action }
        'other launcher' { $action.Arguments = $arguments.Replace('run_viewer.py','other.py') }
        'other workdir' { $action.WorkingDirectory = $tree }
        'task changed after' { if ($fixtureCounters.reads -ge 2) { $action.WorkingDirectory = $tree } }
        'principal changed after' { if ($fixtureCounters.reads -eq 2) { $task.Principal.UserId = 'S-1-5-19' } }
        'no watchdog' { $boot.Repetition = $null }
        'disabled trigger' { $boot.Enabled = $false }
    }
    $task
}

function Export-ScheduledTask {
    if ($scenario -eq 'XML changed after' -and $fixtureCounters.reads -ge 2) { return '<Task><Description>edited</Description></Task>' }
    '<Task><Description>fixture</Description></Task>'
}
function New-Object {
    param([Parameter(Position=0)]$TypeName, $ComObject)
    if ($TypeName) { return Microsoft.PowerShell.Utility\New-Object $TypeName }
    if ($ComObject -ne 'Schedule.Service') { throw 'unexpected COM request' }
    $scheduler = [pscustomobject]@{}
    $scheduler | Add-Member ScriptMethod Connect {}
    $scheduler | Add-Member ScriptMethod GetFolder {
        param($rootPath)
        if ($rootPath -ne '\') { throw 'expected scheduler root' }
        $rootFolder = [pscustomobject]@{}
        $rootFolder | Add-Member ScriptMethod GetTask {
            param($absolutePath)
            if ($absolutePath -cne $fixturePath) { throw 'expected absolute task name' }
            $registration = [pscustomobject]@{
                Path=$fixturePath; State=4; Enabled=$true; LastRunTime=$start; NextRunTime=[datetime]::FromOADate(0)
            }
            switch ($scenario) {
                'registration path' { $registration.Path = "\other\$taskId" }
                'missing COM time' { $registration.LastRunTime = $null }
                'COM date zero' { $registration.LastRunTime = [datetime]::FromOADate(0) }
                'COM changed after' { if ($fixtureCounters.reads -ge 2) { $registration.LastRunTime = $start.AddTicks(1) } }
                'UTC and ICT' { $registration.LastRunTime = $fixtureTime }
            }
            $registration
        }
        $rootFolder
    }
    $scheduler | Add-Member ScriptMethod GetRunningTasks {
        $instance = [pscustomobject]@{
            Name=$taskId; Path=$fixturePath; InstanceGuid=$runId; EnginePID=101; State=4; CurrentAction=$python
        }
        if ($scenario -eq 'empty GUID') { $instance.InstanceGuid = [guid]::Empty }
        if ($scenario -eq 'bad GUID') { $instance.InstanceGuid = 'bad' }
        if ($scenario -eq 'GUID changed after' -and $fixtureCounters.reads -ge 2) { $instance.InstanceGuid = $previousId }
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
    if ($scenario -eq 'listener changed after' -and $fixtureCounters.reads -ge 2) { $listener.OwningProcess = 140 }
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
        if ($scenario -eq 'parent changed after' -and $fixtureCounters.reads -ge 2) { $created = $created.AddTicks(1) }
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
        'at limit' { $proc.CreationDate = $start.AddSeconds(5) }
        'at negative limit' { $proc.CreationDate = $start.AddSeconds(-5) }
        'outside limit' { $proc.CreationDate = $start.AddMilliseconds(5001) }
        'negative outside limit' { $proc.CreationDate = $start.AddMilliseconds(-5001) }
        'one tick over' { $proc.CreationDate = $start.AddSeconds(5).AddTicks(1) }
        'copied at limit' { $proc.CreationDate = $start.AddSeconds(5) }
        'copied over limit' { $proc.CreationDate = $start.AddMilliseconds(5001) }
        'copied nearer CIM' { $proc.CreationDate = $start.AddSeconds($start.Minute - $start.Second) }
        'copied seconds' { $proc.CreationDate = $start.AddTicks(7654321) }
        'UTC and ICT' { $proc.CreationDate = $fixtureTime.UtcDateTime.AddTicks(100) }
        'missing creation' { $proc.CreationDate = $null }
        'reused PID' { if ($fixtureCounters.reads -ge 2) { $proc.CreationDate = $start.AddTicks(1) } }
        'different start' { $proc.CreationDate = $start.AddMinutes(5) }
    }
    $proc
}
function Invoke-CimMethod {
    if ($scenario -eq 'denied owner') { return @{ReturnValue=2} }
    if ($scenario -eq 'owner changed after' -and $fixtureCounters.reads -ge 2) { return @{ReturnValue=0; Sid='S-1-5-18'} }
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
    $fixtureCounters = @{reads=0}
    $fixtureFolder = if ($scenario -eq 'nested task') { '\Lab\Utilities\' } else { '\' }
    $fixturePath = "$fixtureFolder$taskId"
    [IO.File]::WriteAllText($manifest, $content, [Text.UTF8Encoding]::new($scenario -ne 'no BOM'))
    $pin = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash
    if ($scenario -eq 'wrong pin') { $pin = '0' * 64 }
    $params = @{
        TaskName=$taskId; TaskPath=$fixtureFolder; Port=$portNumber; ReleaseRoot=$tree; ReleaseId='example'
        ManifestSha256=$pin; OutDir=$sandbox
    }
    if ($scenario -in 'demand','boot when demand expected') { $params.ExpectedStart = 'Demand' }
    if ($scenario -in 'boot','event demand when boot expected') { $params.ExpectedStart = 'Boot' }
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
        ($want -eq 0 -and ($fixtureCounters.reads -ne 2 -or $text -notmatch '(?m)^WINDOW_270S=UNKNOWN\s*$' -or
            $text -notmatch '(?m)^SWITCH=BLOCKED\s*$')) -or
        ($scenario -eq 'boot' -and $text -notmatch 'Start cause=Boot') -or
        ($scenario -eq 'demand' -and $text -notmatch 'Start cause=Demand') -or
        ($scenario -eq 'copied seconds' -and $text -notmatch 'CIM_SECONDS_FROM_MINUTES') -or
        ($scenario -eq 'wrong pin' -and $text -notmatch 'manifest SHA-256 mismatch')) {
        $script:failed++
        Write-Host "FAIL $scenario want=$want got=$actual reads=$($fixtureCounters.reads) $(($output | Select-Object -Last 1))"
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
    foreach ($case in 'copied seconds','copied at limit','demand','boot','unrelated history','nested task','UTC and ICT',
        'at limit','at negative limit','event at limit','event offset') { Test-Inspection $case 0 }
    foreach ($case in 'CIM info other task','missing CIM time','missing COM time','COM date zero','CIM wrong second',
        'CIM wrong minute','CIM wrong date','CIM wrong hour','copied with changed fraction',
        'outside limit','one tick over','negative outside limit','missing creation','registration path',
        'two tasks','disabled task','parallel launch policy','empty GUID','bad GUID','GUID changed after',
        'reused PID','parent changed after','COM changed after','principal changed after','XML changed after',
        'copied over limit','copied nearer CIM','boot missing cause','boot duplicate cause',
        'copied CIM changed after','owner changed after','listener changed after','task changed after',
        'event wrong path','event wrong PID','event wrong engine','event wrong GUID','event wrong activity',
        'event wrong provider','event no correlation','event second 129 contradicts','event missing EnginePID',
        'event time no zone','event late','event one tick early','event duplicate field',
        'event conflicting 129 GUID','event conflicting 129 activity','event wrong start GUID',
        'event reused PID in window','two start causes','missing events',
        'boot when demand expected','event demand when boot expected') { Test-Inspection $case 1 }
    foreach ($num in 100,110,129,200) {
        Test-Inspection "event missing $num" 1
        Test-Inspection "event duplicate $num" 1
    }
    Test-Inspection 'denied events' 2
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
