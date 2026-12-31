<#
.SYNOPSIS
  Inspect an installed Viewer without changing its files, permissions, task or processes.
.DESCRIPTION
  Provide a separately verified manifest SHA-256. The existing release has 34 files.
  Only the private report is written, in an existing directory outside Git and the
  releases. Its task XML, paths, command line and ACLs must stay private.

  Exit 0 = PASS, 1 = FAIL (evidence conflicts), 2 = BLOCKED (cannot establish evidence).
  Inspection alone does not authorize switching a release. Review the pinned launcher,
  module hashes, task XML and ACLs before considering a change.

  Run on the scheduler host. ExpectedStart can pin Boot or Demand and require
  event evidence even when both clocks agree. Auto also requires a unique
  event chain whenever the two last-run timestamps disagree.
#>
param(
    [Parameter(Mandatory)][string]$TaskName,
    [Parameter(Mandatory)][string]$ReleaseRoot,
    [Parameter(Mandatory)][string]$ReleaseId,
    [Parameter(Mandatory)][string]$ManifestSha256,
    [Parameter(Mandatory)][int]$Port,
    [Parameter(Mandatory)][string]$OutDir,
    [string]$TaskPath = '\',
    [ValidateRange(34,1024)][int]$ExpectedFileCount = 34,
    [ValidateSet('Auto','Demand','Boot')][string]$ExpectedStart = 'Auto'
)
$ErrorActionPreference = 'Stop'
$lines = [Collections.Generic.List[string]]::new()
function Record([string]$Message) { $lines.Add($Message) }

function Require([bool]$Valid, [string]$Reason) {
    if (-not $Valid) { throw [IO.InvalidDataException]::new($Reason) }
}

function Assert-OrdinaryItem($Item) {
    Require (-not ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) "Reparse point: $($Item.FullName)"
}

function Get-ExpectedFiles {
    # Pin the same bytes that will be parsed, including any UTF-8 BOM.
    [byte[]]$bytes = [IO.File]::ReadAllBytes($manifestPath)
    $digest = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($digest.ComputeHash($bytes)).Replace('-', '') }
    finally { $digest.Dispose() }
    Record "manifest $manifestPath SHA-256=$hash"
    Require ($hash -eq $ManifestSha256) 'manifest SHA-256 mismatch'

    # The framework JSON reader preserves the outer array and repeated keys.
    # ConvertFrom-Json alone can silently collapse duplicate names.
    Add-Type -AssemblyName System.Runtime.Serialization
    $doc = [xml]::new()
    try {
        $skip = if ($bytes[0] -eq 0xef -and $bytes[1] -eq 0xbb -and $bytes[2] -eq 0xbf) { 3 } else { 0 }
        $reader = [Runtime.Serialization.Json.JsonReaderWriterFactory]::CreateJsonReader(
            $bytes, $skip, ($bytes.Length - $skip), [Xml.XmlDictionaryReaderQuotas]::Max)
        try { $doc.Load($reader) } finally { $reader.Close() }
    } catch { Require $false "Invalid manifest JSON: $($_.Exception.Message)" }

    $list = $doc.DocumentElement
    if ($list.GetAttribute('type') -eq 'object') {
        $lists = @($list.ChildNodes | Where-Object { $_.LocalName -in 'files','entries' })
        Require ($lists.Count -eq 1) 'Missing or ambiguous manifest list'
        $list = $lists[0]
    }
    Require ($list.GetAttribute('type') -in 'array','object') 'Invalid manifest list'
    $expected = @{}
    foreach ($entry in $list.ChildNodes) {
        if ($list.GetAttribute('type') -eq 'array') {
            Require ($entry.GetAttribute('type') -eq 'object') 'Invalid manifest entry'
            $names = @($entry.ChildNodes | Where-Object { $_.LocalName -in 'file','path','name','relativePath' })
            $hashes = @($entry.ChildNodes | Where-Object { $_.LocalName -in 'sha256','hash' })
            Require ($names.Count -eq 1 -and $hashes.Count -eq 1 -and
                $names[0].GetAttribute('type') -eq 'string' -and
                $hashes[0].GetAttribute('type') -eq 'string') 'Missing or ambiguous path/hash'
            $name = $names[0].InnerText
            $sha = $hashes[0].InnerText
        } else {
            # Also accept the legacy files map. Non-XML names use the "item" attribute.
            Require ($entry.GetAttribute('type') -eq 'string') 'Expected path-to-hash map'
            $name = if ($entry.HasAttribute('item')) { $entry.GetAttribute('item') } else { $entry.LocalName }
            $sha = $entry.InnerText
        }
        $name = $name.Replace('/', '\')
        Require ($name -notmatch '[:\x00-\x1f]|(^|\\)(\.{0,2})(\\|$)|[. ](\\|$)') "Invalid relative name: $name"
        Require ($sha -match '\A[0-9a-f]{64}\z') "Invalid file SHA-256: $name"
        Require (-not $expected.ContainsKey($name)) "Duplicate manifest entry: $name"
        $expected[$name] = $sha
    }
    Require ($expected.Count -eq $ExpectedFileCount) "Manifest count $($expected.Count), expected $ExpectedFileCount"
    Require ($expected.ContainsKey('run_viewer.py')) 'Manifest lacks the launcher'
    return $expected
}

function Save-AclEvidence([string]$Path) {
    $sddl = (Get-Acl -LiteralPath $Path -ErrorAction Stop).Sddl
    if (-not $sddl) { throw "No ACL: $Path" }
    Record "SDDL $Path $sddl"
}

function Compare-ReleaseTree([string]$Directory, [hashtable]$Remaining) {
    foreach ($item in Get-ChildItem -LiteralPath $Directory -Force -ErrorAction Stop) {
        Assert-OrdinaryItem $item
        Save-AclEvidence $item.FullName
        if ($item.PSIsContainer) {
            Compare-ReleaseTree $item.FullName $Remaining
            continue
        }
        $key = $item.FullName.Substring($release.Length + 1)
        Require ($Remaining.ContainsKey($key)) "Unexpected file: $key"
        $actual = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256 -ErrorAction Stop).Hash
        if (-not $actual) { throw "Cannot hash $key" }
        Record "$key $($item.Length) $actual"
        Require ($actual -eq $Remaining[$key]) "File SHA-256 mismatch: $key"
        $Remaining.Remove($key)
    }
}

function Get-Instant($Value, [string]$Label) {
    # Schedule.Service returns local wall time without Kind. The inspector
    # runs on the scheduler host. Never treat a missing time as midnight.
    if ($Value -is [datetime]) {
        if ($Value.Kind -eq [DateTimeKind]::Unspecified) {
            $zone = [TimeZoneInfo]::Local
            Require (-not ($zone.IsInvalidTime($Value) -or $zone.IsAmbiguousTime($Value))) "Ambiguous $Label"
        }
        $Value = [datetimeoffset]::new($Value)
    }
    Require ($Value -is [datetimeoffset] -and $Value.Year -gt 1899) "Missing or invalid $Label"
    return $Value.ToUniversalTime()
}

function Test-StartTime([datetimeoffset]$Time, [datetimeoffset]$Born) {
    return [math]::Abs(($Time - $Born).Ticks) -le (5 * [timespan]::TicksPerSecond)
}

function Get-InstanceId($Value) {
    $id = [guid]::Empty
    Require ([guid]::TryParse([string]$Value, [ref]$id) -and $id -ne [guid]::Empty) 'Invalid instance GUID'
    return $id
}

function Test-StartEvents($Snapshot) {
    $channel = 'Microsoft-Windows-TaskScheduler/Operational'
    $provider = 'Microsoft-Windows-TaskScheduler'
    $query = @{
        LogName=$channel; ProviderName=$provider; Id=100,110,118,129,200
        # Include the boundary milliseconds in the query. The XML check
        # below enforces exactly 50,000,000 ticks, including fractional ms.
        StartTime=$Snapshot.Born.UtcDateTime.AddMilliseconds(-5001)
        EndTime=$Snapshot.Born.UtcDateTime.AddMilliseconds(5001)
    }
    try {
        $events = @(Get-WinEvent -FilterHashtable $query -ErrorAction Stop)
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { Require $false 'Missing start events' }
        throw
    }
    $found = @{}
    foreach ($event in $events) {
        # Use XML names, not localized descriptions or System/Execution's PID.
        $doc = [xml]$event.ToXml()
        $system = $doc.Event.System
        Require ($system.Provider.Name -ceq $provider -and $system.Channel -ceq $channel) 'Incorrect event source'
        $num = [int]$system.EventID
        Require ($num -in $query.Id) 'Unexpected event type'
        $fields = @{}
        foreach ($field in $doc.Event.EventData.Data) {
            $key = $field.GetAttribute('Name')
            Require ($key -and -not $fields.ContainsKey($key)) "Duplicate or unnamed event field ($num)"
            $fields[$key] = $field.InnerText
        }
        $links = @($fields.InstanceId, $fields.TaskInstanceId, $system.Correlation.ActivityID)
        $isCurrent = $false
        foreach ($link in $links) {
            $parsed = [guid]::Empty
            if ([guid]::TryParse([string]$link, [ref]$parsed) -and $parsed -eq $Snapshot.Guid) {
                $isCurrent = $true
            }
        }
        if ($fields.TaskName -ne $Snapshot.Path) {
            Require (-not $isCurrent) 'Instance associated with another task'
            continue
        }
        $rawTime = $system.TimeCreated.GetAttribute('SystemTime')
        Require ($rawTime -cmatch '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,7})?(?:Z|[+-]\d\d:\d\d)$') "Missing event zone or time ($num)"
        $at = [Xml.XmlConvert]::ToDateTimeOffset($rawTime).ToUniversalTime()
        if (-not (Test-StartTime $at $Snapshot.Born)) {
            Require (-not $isCurrent) "Current event outside start interval ($num)"
            continue
        }

        if ($num -eq 129) {
            # Creation events need not carry a GUID. Match the exact process
            # in the same task and time interval. A second match is ambiguous.
            if ($fields.ProcessID -cne [string]$Snapshot.Engine) {
                Require (-not $isCurrent) 'Conflicting process ID for this instance'
                continue
            }
            if ($system.Correlation.ActivityID) {
                Require ((Get-InstanceId $system.Correlation.ActivityID) -eq $Snapshot.Guid) 'Event 129 activity mismatch'
            }
        } else {
            $fieldName = if ($num -eq 200) { 'TaskInstanceId' } else { 'InstanceId' }
            $id = Get-InstanceId $fields[$fieldName]
            Require ((Get-InstanceId $system.Correlation.ActivityID) -eq $id) "Event activity mismatch ($num)"
            if ($id -ne $Snapshot.Guid) {
                Require (-not $isCurrent) "Conflicting instance fields ($num)"
                Require ($num -ne 200 -or $fields.EnginePID -cne [string]$Snapshot.Engine) 'PID used by another instance'
                continue
            }
            if ($num -eq 200) {
                Require ($fields.EnginePID -ceq [string]$Snapshot.Engine) 'Event engine PID mismatch'
            }
        }
        foreach ($name in 'InstanceId','TaskInstanceId') {
            if ($fields.ContainsKey($name)) {
                Require ((Get-InstanceId $fields[$name]) -eq $Snapshot.Guid) "Conflicting event instance ($num)"
            }
        }
        Require (-not $found.ContainsKey($num)) "Duplicate event $num for this instance"
        $found[$num] = $at
        $detail = switch ($num) {
            129 { "ProcessID=$($fields.ProcessID)" }
            200 { "TaskInstanceId=$id EnginePID=$($fields.EnginePID)" }
            default { "InstanceId=$id" }
        }
        Record "Event $num UTC=$($at.ToString('o')) path=$($Snapshot.Path) $detail"
    }
    foreach ($num in 100,129,200) { Require ($found.ContainsKey($num)) "Missing event $num for this instance" }
    Require ($found.ContainsKey(110) -xor $found.ContainsKey(118)) 'Start cause missing or ambiguous'
    $cause = if ($found.ContainsKey(110)) { 'Demand' } else { 'Boot' }
    Require ($ExpectedStart -eq 'Auto' -or $ExpectedStart -eq $cause) 'Unexpected start cause'
    Record "Start cause=$cause GUID=$($Snapshot.Guid)"
}

function Get-TaskSnapshot {
    $fullName = "$TaskPath$TaskName"
    $lookup = @{TaskName=$TaskName; TaskPath=$TaskPath; ErrorAction='Stop'}
    $tasks = @(Get-ScheduledTask @lookup)
    Require ($tasks.Count -eq 1) 'Expected exactly one task'
    $task = $tasks[0]
    Record "Task $($task.TaskPath)$($task.TaskName) state=$($task.State)"
    Require ($task.TaskPath -eq $TaskPath -and $task.TaskName -eq $TaskName -and
        $task.State -eq 'Running' -and $task.Settings.Enabled -eq $true -and
        $task.Settings.MultipleInstances -eq 'IgnoreNew') 'Task identity or state mismatch'
    $infos = @(Get-ScheduledTaskInfo @lookup)
    Require ($infos.Count -eq 1) 'Expected exactly one task info record'
    $info = $infos[0]
    Require ($info.TaskName -eq $TaskName -and $info.TaskPath -eq $TaskPath) 'Task info identity mismatch'
    $cim = Get-Instant $info.LastRunTime 'CIM last run time'
    Record "Last run $($info.LastRunTime) result=$($info.LastTaskResult) next=$($info.NextRunTime)"
    $xml = Export-ScheduledTask @lookup
    if (-not $xml -or ([xml]$xml).DocumentElement.LocalName -ne 'Task') { throw 'Task XML unavailable' }
    Record $xml

    $principal = $task.Principal
    $ownerSid = 'S-1-5-19'
    Require ($principal.UserId -in $ownerSid,'LOCAL SERVICE','NT AUTHORITY\LOCAL SERVICE' -and
        -not $principal.GroupId -and $principal.LogonType -eq 'ServiceAccount') 'Task principal mismatch'
    Require (@($task.Triggers).Count -eq 1) 'Expected one boot trigger'
    $boot = $task.Triggers[0]
    Require ($boot.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' -and $boot.Enabled -eq $true -and
        $boot.Delay -eq 'PT20S' -and $boot.Repetition.Interval -eq 'PT5M') 'Task trigger mismatch'
    Require (@($task.Actions).Count -eq 1) 'Expected one action'
    $action = $task.Actions[0]
    $exe = $action.Execute
    $argsExpected = '-I -B -S "' + $launcher + '"'
    Record "Execute $exe Arguments $($action.Arguments) WorkingDirectory $($action.WorkingDirectory)"
    Require ($exe -match '^[A-Z]:\\.*\\python\.exe$' -and $action.Arguments -ceq $argsExpected -and
        $action.WorkingDirectory -eq $release) 'Task action mismatch'

    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $registration = $scheduler.GetFolder('\').GetTask($fullName)
    Require ($registration.Path -ceq $fullName -and $registration.Enabled -eq $true -and
        $registration.State -eq 4) 'Registered task mismatch'
    $com = Get-Instant $registration.LastRunTime 'registered last run time'
    Record "Registered UTC=$($com.ToString('o')) CIM UTC=$($cim.ToString('o')) next=$($registration.NextRunTime)"
    if ($cim -ne $com) {
        # Only the observed seconds substitution is eligible for corroboration.
        # No rounding of either timestamp or nearest-source fallback.
        $local = $com.LocalDateTime
        $copied = $com.AddTicks([long]($local.Minute - $local.Second) * [timespan]::TicksPerSecond)
        Require ($cim -eq $copied) 'Unexplained CIM time difference'
    }
    $running = @($scheduler.GetRunningTasks(1) | Where-Object { $_.Path -eq $fullName })
    Require ($running.Count -eq 1) 'Expected one matching task instance'
    $instance = $running[0]
    $instanceId = Get-InstanceId $instance.InstanceGuid
    Record "Instance $($instance.Path) GUID=$instanceId action=$($instance.CurrentAction) engine=$($instance.EnginePID)"
    Require ($instance.Name -eq $TaskName -and $instance.State -eq 4 -and
        $instance.CurrentAction -eq $exe) 'Running task action mismatch'

    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop)
    Require ($listeners.Count -eq 1) 'Expected exactly one listener'
    $listener = $listeners[0]
    $procId = [int]$listener.OwningProcess
    Record "Listener $($listener.LocalAddress):$($listener.LocalPort) pid=$procId"
    Require ($listener.LocalAddress -eq '127.0.0.1' -and $listener.LocalPort -eq $Port -and
        $procId -gt 0 -and $instance.EnginePID -eq $procId) 'Listener or task engine mismatch'

    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction Stop
    Require (@($proc).Count -eq 1 -and $null -ne $proc) 'Expected one viewer process'
    $owner = Invoke-CimMethod -InputObject $proc -MethodName GetOwnerSid -ErrorAction Stop
    if (@($owner).Count -ne 1 -or $null -eq $owner.ReturnValue -or $owner.ReturnValue -ne 0 -or -not $owner.Sid) {
        throw 'Process owner unavailable'
    }
    Record "Process $($proc.ExecutablePath) owner=$($owner.Sid) session=$($proc.SessionId) started=$($proc.CreationDate)"
    Record "Command $($proc.CommandLine)"
    $commands = @('"' + $exe + '" ' + $argsExpected)
    if ($exe -notmatch '\s') { $commands += "$exe $argsExpected" }
    Require ($proc.ProcessId -eq $procId -and $proc.SessionId -eq 0 -and $owner.Sid -eq $ownerSid -and
        $proc.ExecutablePath -eq $exe -and $proc.CommandLine -cin $commands) 'Process identity mismatch'
    $born = Get-Instant $proc.CreationDate 'process creation time'
    Record "Process UTC=$($born.ToString('o'))"
    Require (Test-StartTime $com $born) 'Task start time mismatch'

    $schedule = Get-CimInstance Win32_Service -Filter "Name='Schedule'" -ErrorAction Stop
    $parentId = [int]$proc.ParentProcessId
    Require (@($schedule).Count -eq 1 -and $schedule.State -eq 'Running' -and $parentId -gt 0 -and
        $parentId -ne $procId -and $schedule.ProcessId -eq $parentId) 'Expected the scheduler service as parent'
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$parentId" -ErrorAction Stop
    Record "Scheduler parent $parentId started=$($parent.CreationDate)"
    Require (@($parent).Count -eq 1 -and $parent.ProcessId -eq $parentId) 'Missing scheduler process'
    $parentBorn = Get-Instant $parent.CreationDate 'scheduler creation time'
    Require ($parentBorn -le $born) 'Parent PID unavailable or reused'
    [pscustomobject]@{
        Path=$fullName; Guid=$instanceId; Engine=$procId; Born=$born; Registered=$com; Cim=$cim
        Parent=$parentId; ParentBorn=$parentBorn; Xml=$xml; Exe=$exe; Command=$proc.CommandLine
        Principal=$principal.UserId; Owner=$owner.Sid; Action=$instance.CurrentAction
        Directory=$action.WorkingDirectory; Address=$listener.LocalAddress; Port=$listener.LocalPort
    }
}

$out = $null
try {
    Record "Viewer inspection $(Get-Date -Format o)"
    Require ($ReleaseId -match '\A[A-Za-z0-9_-]+\z' -and $ManifestSha256 -match '\A[0-9a-f]{64}\z' -and
        $Port -ge 1 -and $Port -le 65535 -and $TaskName -notmatch '[\\/*?\[\]]' -and
        $TaskPath -match '\A\\(?:[^\\/*?\[\]]+\\)*\z') 'Invalid inspection parameters'
    $root = Get-Item -LiteralPath $ReleaseRoot -Force
    $dir = Get-Item -LiteralPath $OutDir -Force
    Require ($root -is [IO.DirectoryInfo] -and $dir -is [IO.DirectoryInfo]) 'Expected existing directories'
    Assert-OrdinaryItem $root
    for ($ancestor = $dir; $ancestor; $ancestor = $ancestor.Parent) {
        Assert-OrdinaryItem $ancestor
        Require ($ancestor.FullName -ne $root.FullName -and
            -not (Test-Path -LiteralPath (Join-Path $ancestor.FullName '.git'))) 'Report inside release tree or Git'
    }
    $out = Join-Path $dir.FullName ("viewer_release_inspect_" + [guid]::NewGuid().ToString('N') + '.txt')
    $release = Join-Path $root.FullName $ReleaseId
    $manifestPath = Join-Path $root.FullName "release-$ReleaseId.json"
    $launcher = Join-Path $release 'run_viewer.py'
    Assert-OrdinaryItem (Get-Item -LiteralPath $manifestPath -Force)
    $remaining = Get-ExpectedFiles
    $before = Get-TaskSnapshot
    Assert-OrdinaryItem (Get-Item -LiteralPath $release -Force)
    foreach ($path in $root.FullName, $manifestPath, $release) { Save-AclEvidence $path }
    Compare-ReleaseTree $release $remaining
    Require ($remaining.Count -eq 0) "Missing files: $($remaining.Keys -join ', ')"
    Record "Matched $ExpectedFileCount/$ExpectedFileCount files"
    Record 'Launcher for private import-order review:'
    Record (Get-Content -LiteralPath $launcher -Encoding UTF8 -Raw)
    if ($before.Cim -ne $before.Registered -or $ExpectedStart -ne 'Auto') {
        Test-StartEvents $before
    }
    $after = Get-TaskSnapshot
    foreach ($property in $before.PSObject.Properties) {
        Require ($property.Value -ceq $after.($property.Name)) "Identity changed during inspection: $($property.Name)"
    }
    if ($before.Cim -ne $before.Registered) { Record 'CIM_SECONDS_FROM_MINUTES confirmed by event XML' }
    $code = 0
} catch [IO.InvalidDataException] {
    Record $_.Exception.Message
    $code = 1
} catch {
    Record "Inspection incomplete: $($_.Exception.Message)"
    $code = 2
}

$status = @('PASS','FAIL','BLOCKED')[$code]
# No authoritative run list or exclusive launch control in this read-only probe.
# Identity PASS is separate from switch authorization, even with a next run time.
Record 'WINDOW_270S=UNKNOWN'
Record 'SWITCH=BLOCKED'
Record "RESULT=$status"
if ($out) {
    try {
        $stream = [IO.File]::Open($out, 'CreateNew', 'Write', 'None')
        try {
            $writer = [IO.StreamWriter]::new($stream, [Text.Encoding]::UTF8)
            try { foreach ($line in $lines) { $writer.WriteLine($line) } }
            finally { $writer.Dispose() }
        } finally { $stream.Dispose() }
    } catch { Write-Host 'RESULT=BLOCKED (cannot write private report)'; exit 2 }
    Write-Host "Private report: $out"
}
Write-Host "RESULT=$status"
exit $code
