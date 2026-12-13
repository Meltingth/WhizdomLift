<#
.SYNOPSIS
    Does the Dell's Internet Connection Sharing (Wi-Fi -> Ethernet 192.168.1.100) really carry
    traffic to the Internet? Sends real packets from the Gateway's address on that link.

.DESCRIPTION
    Today the Gateway does not use the Dell as its gateway (its Ethernet 4 default gateway is
    192.168.1.1, which nobody answers on that cable), so the question "can a host on the Dell's
    shared link get out?" cannot be answered by looking at settings. This script answers it by
    sending real traffic:

      1. Adds a temporary route, for the test addresses only (default 1.1.1.1 and 8.8.8.8, /32
         each), with next hop = the Dell, on the interface that holds -Local. ActiveStore only:
         nothing is written to the persistent store, and a reboot removes it anyway.
      2. From -Local: ping each target, show which hop answers a TTL-1 probe (it must be the
         Dell), ask the Dell's DNS (192.168.1.100:53) to resolve a name, and fetch a page over HTTP
         by address.
      3. Removes the routes (in a finally block) and checks they are gone.

    It changes nothing else: no adapter, firewall, ICS or serial setting, and nothing touches the
    lift captures. Needs an elevated PowerShell (route changes). The routes live about 20 seconds.
    It refuses to start if a route for a target already exists, so it never overwrites or removes
    anything it did not add.

    Result: PASS only if ping replies came back AND the TTL-1 probe was answered by the Dell AND
    the HTTP fetch returned a status. Anything else prints FAIL with what was seen.

.PARAMETER Peer
    The Dell's address on the shared link. Default 192.168.1.100.

.PARAMETER Local
    This machine's address on that link. Default 192.168.1.99.

.PARAMETER Targets
    Comma-separated test addresses (a string: -File passes 'a,b' as one string). Default
    1.1.1.1,8.8.8.8.

.EXAMPLE
    # elevated PowerShell ("Run as administrator"):
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\test_dell_internet_sharing.ps1
#>
[CmdletBinding()]
param(
    [string] $Peer = '192.168.1.100',
    [string] $Local = '192.168.1.99',
    [string] $Targets = '1.1.1.1,8.8.8.8'
)
$ErrorActionPreference = 'Stop'

function Test-Ipv4([string] $s) { return ($s -match '^(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])){3}$') }

function Invoke-Native([string] $exe, [string[]] $arguments) {
    # Native tools such as nslookup print normal output on stderr; under -ErrorAction Stop PowerShell
    # turns that into a terminating error (it did, and hid the verdict). Return the text, never throw.
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { return ((& $exe @arguments 2>&1 | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { $_ } } | Out-String)) }
    finally { $ErrorActionPreference = $prev }
}

$targetList = @($Targets -split '[,\s]+' | Where-Object { $_ })
$problems = @()
foreach ($a in @($Peer, $Local) + $targetList) { if (-not (Test-Ipv4 $a)) { $problems += "not a plain IPv4 address: '$a'" } }
if ($targetList.Count -lt 1 -or $targetList.Count -gt 4) { $problems += 'give 1 to 4 test addresses' }
foreach ($t in $targetList) {
    if ($t -match '^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|0\.|2(2[4-9]|[3-5][0-9])\.)') { $problems += "$t is not a public address" }
    if ($t -eq $Peer -or $t -eq $Local) { $problems += "$t is one of the two machines" }
}
if ($problems.Count) { Write-Host 'REFUSED - nothing was changed:'; $problems | ForEach-Object { Write-Host "  - $_" }; exit 1 }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'NOT ELEVATED - nothing was changed.'
    Write-Host ('It would add a temporary route to {0} via {1} (on the interface holding {2}), test, and remove it.' -f ($targetList -join ', '), $Peer, $Local)
    Write-Host 'Open "Windows PowerShell" with "Run as administrator" and run it again.'
    exit 1
}

$mine = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Local -ErrorAction SilentlyContinue)
if ($mine.Count -ne 1) { Write-Host "REFUSED - nothing was changed: $Local must be held by exactly one interface here (found $($mine.Count))."; exit 1 }
$idx = [int] $mine[0].InterfaceIndex
$alias = [string] $mine[0].InterfaceAlias
foreach ($t in $targetList) {
    $have = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "$t/32" -ErrorAction SilentlyContinue)
    if ($have.Count) { Write-Host "REFUSED - nothing was changed: a route for $t/32 already exists; this script only adds and removes its own."; exit 1 }
}
$null = Invoke-Native 'ping.exe' @('-n', '1', '-w', '1000', '-S', $Local, $Peer)
$arp = @(Get-NetNeighbor -IPAddress $Peer -InterfaceIndex $idx -ErrorAction SilentlyContinue | Where-Object { $_.State -in 'Reachable', 'Stale', 'Permanent' })
if (-not $arp.Count) { Write-Host "REFUSED - nothing was changed: $Peer does not answer on '$alias' ($Local). Is the cable in and the Dell on?"; exit 1 }

Write-Host ("Gateway {0} on '{1}' -> Dell {2} -> Internet. Test addresses: {3}" -f $Local, $alias, $Peer, ($targetList -join ', '))
$added = @(); $results = @()
try {
    foreach ($t in $targetList) {
        New-NetRoute -DestinationPrefix "$t/32" -InterfaceIndex $idx -NextHop $Peer -RouteMetric 1 -PolicyStore ActiveStore | Out-Null
        $added += $t
    }
    Write-Host ('temporary route(s) added: ' + ($added -join ', '))

    foreach ($t in $targetList) {
        Write-Host ''
        Write-Host "== $t"
        $ping = Invoke-Native 'ping.exe' @('-S', $Local, '-n', '3', '-w', '2000', $t)
        $got = 0; if ($ping -match 'Received = (\d+)') { $got = [int] $Matches[1] }
        $ttl1 = Invoke-Native 'ping.exe' @('-S', $Local, '-i', '1', '-n', '1', '-w', '2000', $t)
        $hop = ''; if ($ttl1 -match 'Reply from ([0-9.]+): TTL expired') { $hop = $Matches[1] }
        # http first, then https: some addresses (8.8.8.8) answer only on 443
        $code = ''; $scheme = ''
        foreach ($sch in 'http', 'https') {
            $code = (Invoke-Native 'curl.exe' @('-s', '-o', 'NUL', '-w', '%{http_code}', '--interface', $Local, '--connect-timeout', '8', '--max-time', '12', "${sch}://$t/")).Trim()
            if ($code -match '^[1-5][0-9][0-9]$') { $scheme = $sch; break }
        }
        $http = [bool] $scheme
        Write-Host ("ping from {0}: {1}/3 replies" -f $Local, $got)
        Write-Host ("TTL-1 probe answered by: {0}  (the Dell is {1})" -f $(if ($hop) { $hop } else { 'nobody' }), $Peer)
        Write-Host ("HTTP GET {0}://{1}/ : {2}" -f $(if ($scheme) { $scheme } else { 'http(s)' }), $t, $(if ($http) { "status $code" } else { "no answer ($code)" }))
        $results += [pscustomobject] @{ Target = $t; Replies = $got; Hop = $hop; Http = $http }
    }

    Write-Host ''
    Write-Host "== DNS through the Dell (${Peer}:53)"
    $dnsOk = $false
    $ns = Invoke-Native 'nslookup.exe' @('www.example.com', $Peer)
    if ($ns -match 'Name:\s+\S+' -and $ns -match 'Address(es)?:\s+[0-9]') { $dnsOk = $true }
    Write-Host ('www.example.com via {0}: {1}' -f $Peer, $(if ($dnsOk) { 'resolved' } else { 'NOT resolved' }))
}
finally {
    foreach ($t in $added) { Remove-NetRoute -DestinationPrefix "$t/32" -InterfaceIndex $idx -NextHop $Peer -PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue }
    $left = @($added | Where-Object { @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "$_/32" -ErrorAction SilentlyContinue).Count })
    Write-Host ''
    if ($left.Count) { Write-Host ('WARNING: route(s) still present, remove with: ' + (($left | ForEach-Object { "Remove-NetRoute -DestinationPrefix $_/32 -Confirm:`$false" }) -join '; ')) }
    else { Write-Host 'temporary route(s) removed and checked.' }
}

$ok = @($results | Where-Object { $_.Replies -gt 0 -and $_.Hop -eq $Peer -and $_.Http }).Count
Write-Host ''
if ($results.Count -and $ok -eq $results.Count) {
    Write-Host ("PASS: traffic from {0} reached the Internet through the Dell ({1}) for every test address{2}." -f $Local, $Peer, $(if ($dnsOk) { ', and its DNS answers' } else { '; its DNS did not answer' }))
    exit 0
}
Write-Host ("FAIL: {0} of {1} test addresses worked end to end (ping + Dell as first hop + HTTP). See the lines above." -f $ok, $results.Count)
exit 2
