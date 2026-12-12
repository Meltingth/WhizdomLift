<#
.SYNOPSIS
    Key-only SSH server on this machine, reachable over Tailscale only. Run ELEVATED to set up.
    -Check reports the current state, needs no elevation and changes nothing.

.DESCRIPTION
    Context. 11 Dec 2026 the owner asked for SSH between the Gateway and the Dell (PLATFORM_SERVER):
    both directions, keys only, over Tailscale only. Windows OpenSSH Server was not installed, and
    this machine's Claude session cannot elevate, so the server side is this script, run once by
    the owner from an elevated PowerShell. Running it again is safe: every step checks first.

    What it does, in this order. Each step is read back, and the summary reports what is actually
    there, not what was asked for (CLAUDE.md 6.16 / 6.19: "the command did not error" is not
    "the job is done").
      1. Installs the OpenSSH.Server Windows capability if sshd.exe is missing (Windows Update).
      2. Narrows inbound TCP 22 to -TailnetRange BEFORE sshd ever runs. Installing the capability
         creates the rule OpenSSH-Server-In-TCP open to every address, and Windows allow rules add
         up - a second, narrower rule restricts nothing - so that rule itself is narrowed. Then
         EVERY enabled inbound allow rule that can reach sshd on 22 is checked; one that admits a
         source outside the tailnet stops the script before sshd starts. A rule counts as
         tailnet-only when all its remote addresses are inside -TailnetRange, or all its LOCAL
         addresses are (traffic addressed to the Tailscale IP only arrives through the tunnel -
         Windows' strong host model). A LAN interface with weak host receive OR IP forwarding
         enabled accepts packets addressed to another local IP, so then local scoping is not
         trusted (forwarding point raised by the Dell session, 11 Dec). Tailscale's own Windows
         rule, which admits everything addressed to the Tailscale IP, is of the second kind; the
         tailnet policy filters that traffic. Tailscale's IPv6 range fd7a:115c:a1e0::/48 counts as
         tailnet too. Rules scoped to an app package (Store apps) or to another service cannot
         apply to sshd and are only counted (first real run, 11 Dec: ~30 Store-app rules and
         Tailscale's IPv6 rule stopped the setup before these two cases were understood).
      3. Starts sshd once so it creates C:\ProgramData\ssh with its own ACLs and host keys, and
         stops it again (a second or two, already tailnet-only). Skipped when the keys exist.
      4. Puts a managed block at the TOP of sshd_config - for each keyword sshd uses the first
         value it reads, so nothing further down can undo it - and validates with sshd -t; if
         that fails the previous file is put back and nothing is started. Sets DefaultShell to
         Windows PowerShell 5.1, like the Dell.
      5. Authorizes the public keys staged in -KeysFrom (default %USERPROFILE%\.ssh\peers\*.pub) in
         C:\ProgramData\ssh\administrators_authorized_keys - the file Windows OpenSSH reads for
         EVERY member of Administrators instead of ~\.ssh\authorized_keys - with an ACL of
         Administrators + SYSTEM only (sshd ignores the file otherwise). Keys already in the file
         are kept; a staged line with the same key replaces its old line. Refused outright: a
         private key staged by mistake, and any option other than from="...".
         No keys = sshd runs but nobody can log in.
      6. Sets sshd to Automatic, starts (or restarts) it, and prints the host key fingerprints to
         compare with the peer before it trusts this machine.

    Exit codes: 0 ready, everything verified (needs elevation) / 1 refused: not elevated, or an SSH
    session / 2 -Check without elevation: nothing wrong in what it could read, but the firewall,
    effective config and keys were not verified / 3 setup stopped (see FAIL) / 4 not ready /
    5 Windows needs a restart to finish installing OpenSSH.

    What it does NOT touch: the lift captures, any COM port, Tailscale or its policy.
    Refuses to run the setup inside an SSH session (step 6 restarts sshd, which would cut that
    session off half way). Every setup run writes a transcript: docs\ops\ssh_setup_<date>_<time>.txt

    LAN peer (-LanPeer / -LanLocal). Later on 11 Dec the owner connected the Gateway and the Dell
    by a direct Ethernet link and approved SSH over the LAN in both directions (record:
    docs/ops/2026-12-11_ssh_tailscale.md). With -LanPeer <peer IP> -LanLocal <this machine's IP
    on that link>, step 2 also keeps ONE extra rule, WhizdomLift-SSH-In-LAN: TCP 22 to sshd, from
    those peer addresses only, to those local addresses only, bound to the interface(s) holding
    them, edge traversal blocked, with what was asked for recorded in its description. It is
    removed and re-created on every run; if it then does not read back as exactly that, it is
    removed again (fail closed). Refused before any setting is changed: addresses that are not
    plain dotted decimal, more than one -LanLocal, a peer that does not answer ARP on the -LanLocal
    interface now (one ping from -LanLocal, then up to 10 s for a confirmed entry; the setup first
    drops the peer's cached dynamic entry on that interface so an old cache line cannot pass; a static
    entry is never dropped and counts as an answer - it is the owner's own pin - and -Check drops
    nothing), and - unless -AllowSharedSubnet -
    a -LanLocal whose subnet overlaps another interface's (here the building Wi-Fi and the
    Ethernet link reuse one /24, so no check can tell them apart for certain). Which interface
    Windows routes the peer through is reported, not used to decide: it follows metrics, and
    replies to the peer leave through the -LanLocal interface anyway (strong host send).
    The firewall check accepts that rule - only that rule, by name - when its addresses are single
    hosts equal to what was asked for (-LanPeer/-LanLocal, or the description record when they are
    not given), its interface binding reads back as the interface(s) holding the local address,
    the peer is on that link, and no interface has weak host receive or forwarding on. Anything
    else - including a rule widened by hand - is OPEN and stops the setup / fails -Check.
    Run without -LanPeer, the setup leaves an existing LAN rule alone (and checks it as above);
    remove it with: Remove-NetFirewallRule -Name WhizdomLift-SSH-In-LAN
    An IP filter on a shared LAN is not an identity (any device on the segment can claim the
    peer's address); the key is. Stage the peer's key with its LAN address in from= as well -
    the summary warns when no authorized key admits a LAN peer.

    Security note. Windows OpenSSH normally gives an administrator who logs in with a key a full
    administrator token - no UAC prompt. Whoever holds an authorized private key can therefore do
    anything on this machine an elevated console can. That is why each key is pinned with from=
    to its owner's address(es).

.PARAMETER Check
    Report only: no changes, no elevation needed. Without elevation some items read "needs
    elevation" (on this machine even reading the firewall rules does).

.PARAMETER KeysFrom
    Folder of *.pub files to authorize: one key per line, optionally preceded by from="...".
    Default: %USERPROFILE%\.ssh\peers

.PARAMETER TailnetRange
    Sources allowed to reach port 22 through OpenSSH-Server-In-TCP. Default 100.64.0.0/10 (Tailscale's range).

.PARAMETER LanPeer
    Single IPv4 address(es) of the LAN peer(s) allowed to reach port 22, comma-separated (a string,
    split by the script: -File passes '1,2' as one string - CLAUDE.md 6.19). Needs -LanLocal.

.PARAMETER LanLocal
    This machine's own IPv4 address on the link to the peer - exactly one. Needs -LanPeer.

.PARAMETER AllowSharedSubnet
    Required when the -LanLocal subnet overlaps another interface's subnet (on the Gateway the
    building Wi-Fi and the Ethernet link to the Dell both use one /24). Then no check can tell the
    legs apart for certain; the fix is a subnet of its own for the link. With this switch the owner
    accepts that, and the script still requires the peer to answer ARP on the -LanLocal interface.

.EXAMPLE
    # elevated PowerShell ("Run as administrator"):
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\setup_ssh_tailscale.ps1

.EXAMPLE
    # elevated, also allow the LAN peer (peer address, then this machine's address on that link):
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\setup_ssh_tailscale.ps1 -LanPeer 192.0.2.10 -LanLocal 192.0.2.20

.EXAMPLE
    # any PowerShell, changes nothing:
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\WhizdomLift\scripts\setup_ssh_tailscale.ps1 -Check
#>
[CmdletBinding()]
param(
    [switch] $Check,
    [string] $KeysFrom = '',
    [string] $TailnetRange = '100.64.0.0/10',
    [string] $LanPeer = '',
    [string] $LanLocal = '',
    [switch] $AllowSharedSubnet
)

# ------------------------------------------------------------------ settings
$BlockBegin = '# >>> WhizdomLift: key-only SSH over Tailscale - managed by scripts/setup_ssh_tailscale.ps1, edit the script'
$BlockEnd   = '# <<< WhizdomLift'
$BlockBody  = @(
    'PubkeyAuthentication yes',
    'PasswordAuthentication no',
    'ChallengeResponseAuthentication no',      # OpenSSH 8.1 name; 8.7+ also accepts it
    'AuthenticationMethods publickey',
    'PermitEmptyPasswords no',
    'MaxAuthTries 3',
    'AllowTcpForwarding no',
    'AllowAgentForwarding no'
)
# Effective values sshd -T must print once the block is in place.
$Expected = [ordered]@{
    'pubkeyauthentication'   = 'yes'
    'passwordauthentication' = 'no'
    'authenticationmethods'  = 'publickey'
    'permitemptypasswords'   = 'no'
    'allowtcpforwarding'     = 'no'
}
# One public key per line: optional from="..." (no spaces, no backslash - sshd reads \" as an escaped quote
# and throws the whole line away, review round 5), key type, base64, optional comment.
# Separators are space or tab only, as sshd and ssh-keygen read them (.NET \s would also take a no-break space).
$KeyPattern = '^(?:from="[^"\s\\]+"[ \t]+)?(?:ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa)[ \t]+[A-Za-z0-9+/]+={0,3}(?:[ \t]+[ -~]*)?$'
$PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$LanRuleName = 'WhizdomLift-SSH-In-LAN'      # the only rule the firewall check accepts for a LAN peer

# ------------------------------------------------------------------ pure helpers (tests dot-source this file)
function ConvertTo-IPv4Number([string] $ip) {
    if ($ip -notmatch '^[0-9]{1,3}(\.[0-9]{1,3}){3}$') { return $null }
    $parts = $ip.Split('.') | ForEach-Object { [int] $_ }
    if (@($parts | Where-Object { $_ -gt 255 }).Count) { return $null }
    return ([long] $parts[0] * 16777216) + ([long] $parts[1] * 65536) + ([long] $parts[2] * 256) + [long] $parts[3]
}

function Get-PrefixLength([string] $mask) {
    # '10' or '255.192.0.0' -> 10; $null when it is not a valid, contiguous mask.
    if ($mask -match '^[0-9]{1,2}$') { if ([int] $mask -le 32) { return [int] $mask } else { return $null } }
    $n = ConvertTo-IPv4Number $mask
    if ($null -eq $n) { return $null }
    for ($p = 0; $p -le 32; $p++) {
        $m = if ($p -eq 0) { [long] 0 } else { [long] 4294967296 - [long] [math]::Pow(2, 32 - $p) }
        if ($m -eq $n) { return $p }
    }
    return $null
}

function Test-InRange([string] $entry, [string] $range) {
    # True only when EVERY address $entry can stand for lies inside $range (a.b.c.d/n).
    # Keywords (Any, LocalSubnet, DNS, ...), IPv6 and anything unparsable count as outside.
    $rb, $rp = $range -split '/', 2
    $rbase = ConvertTo-IPv4Number $rb
    $rpre = Get-PrefixLength $rp
    if ($null -eq $rbase -or $null -eq $rpre) { throw "bad range '$range'" }
    $size = [long] [math]::Pow(2, 32 - $rpre)
    $lo = $rbase - ($rbase % $size)
    $hi = $lo + $size - 1
    $e = $entry.Trim()
    if ($e -match '^([0-9.]+)-([0-9.]+)$') {
        $a = ConvertTo-IPv4Number $Matches[1]; $b = ConvertTo-IPv4Number $Matches[2]
        if ($null -eq $a -or $null -eq $b -or $a -gt $b) { return $false }
        return ($a -ge $lo -and $b -le $hi)
    }
    if ($e -match '^([0-9.]+)/([0-9.]+)$') {
        $base = ConvertTo-IPv4Number $Matches[1]; $p = Get-PrefixLength $Matches[2]
        if ($null -eq $base -or $null -eq $p -or $p -lt $rpre) { return $false }
        return ($base -ge $lo -and $base -le $hi)
    }
    $n = ConvertTo-IPv4Number $e
    if ($null -eq $n) { return $false }
    return ($n -ge $lo -and $n -le $hi)
}

function Test-InTailnet6([string] $entry) {
    # True only when every address $entry stands for is inside Tailscale's IPv6 range
    # fd7a:115c:a1e0::/48: one address, a prefix of /48 or longer, or a range inside it.
    $prefix = [byte[]] (0xfd, 0x7a, 0x11, 0x5c, 0xa1, 0xe0)
    $in6 = {
        param([string] $a)
        $ip = $null
        if (-not [Net.IPAddress]::TryParse($a, [ref] $ip)) { return $false }
        if ($ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetworkV6) { return $false }
        $b = $ip.GetAddressBytes()
        for ($i = 0; $i -lt 6; $i++) { if ($b[$i] -ne $prefix[$i]) { return $false } }
        return $true
    }
    $e = $entry.Trim()
    if ($e -notmatch ':') { return $false }
    if ($e -match '^([0-9A-Fa-f:]+)-([0-9A-Fa-f:]+)$') { return ((& $in6 $Matches[1]) -and (& $in6 $Matches[2])) }
    if ($e -match '^([0-9A-Fa-f:]+)/([0-9]{1,3})$') { return ([int] $Matches[2] -ge 48 -and [int] $Matches[2] -le 128 -and (& $in6 $Matches[1])) }
    return (& $in6 $e)
}

function Test-InTailnet([string] $entry, [string] $range) {
    return ((Test-InRange $entry $range) -or (Test-InTailnet6 $entry))
}

function Test-AllInRange($entries, [string] $range) {
    $list = @($entries | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    if (-not $list.Count) { return $false }
    return (@($list | Where-Object { -not (Test-InTailnet $_ $range) }).Count -eq 0)
}

function Test-PortCovers22($localPorts) {
    foreach ($p in @($localPorts)) {
        $s = [string] $p
        if ($s -eq 'Any') { return $true }
        if ($s -match '^[0-9]+$' -and [int] $s -eq 22) { return $true }
        if ($s -match '^([0-9]+)-([0-9]+)$' -and [int] $Matches[1] -le 22 -and [int] $Matches[2] -ge 22) { return $true }
    }
    return $false
}

function Test-PackageScoped([string] $package) {
    # A rule scoped to an app package (an AppContainer SID, S-1-15-...) only applies to that
    # packaged app's processes - never to sshd, which is not packaged.
    return -not ($package -eq '' -or $package -eq 'Any')
}

function Test-ReachesSshd($protocol, $localPorts, [string] $program, [string] $package = 'Any', [string] $service = 'Any') {
    # Could an inbound allow rule with these filters admit a TCP connection to sshd on port 22?
    if (@('TCP', '6', 'Any') -notcontains [string] $protocol) { return $false }
    if (-not (Test-PortCovers22 $localPorts)) { return $false }
    if (Test-PackageScoped $package) { return $false }
    if (@('', 'Any', '*', 'sshd') -notcontains $service) { return $false }   # '*' = every service, sshd included
    return ($program -eq '' -or $program -eq 'Any' -or $program -like '*\sshd.exe')
}

function Split-AddressList([string] $text) {
    # '192.0.2.10, 192.0.2.11' or '192.0.2.10 192.0.2.11' -> two entries (a string parameter, CLAUDE.md 6.19)
    return @(([string] $text) -split '[,\s]+' | Where-Object { $_ -ne '' })
}

function Get-SingleHostIPv4([string] $entry) {
    # 'a.b.c.d', 'a.b.c.d/32', 'a.b.c.d/255.255.255.255' or 'a.b.c.d-a.b.c.d' -> 'a.b.c.d'; anything
    # that stands for more than one address (or none, or a keyword) -> $null.
    $e = ([string] $entry).Trim()
    $ip = ($e -split '[/-]', 2)[0]
    if ($null -eq (ConvertTo-IPv4Number $ip)) { return $null }
    if (Test-InRange $e "$ip/32") { return $ip }
    return $null
}

function Test-CanonicalIPv4([string] $ip) {
    # Plain dotted decimal without leading zeros: '192.0.2.10' yes; '192.0.002.10' / '192.0.2.010' no
    # (the firewall refuses zero-padded octets, and .NET reads them as octal - review of 11 Dec).
    if ($null -eq (ConvertTo-IPv4Number $ip)) { return $false }
    return ((@($ip.Split('.') | ForEach-Object { [string] [int] $_ }) -join '.') -ceq $ip)
}

function Get-LanPeerProblems($peers, [string] $range) {
    # Why these -LanPeer entries must be refused (empty = fine). Pure: no machine state.
    $problems = @()
    foreach ($p in @($peers)) {
        $ip = ([string] $p).Trim()
        if (-not (Test-CanonicalIPv4 $ip)) { $problems += "'$p' is not one plain IPv4 address (dotted decimal, no leading zeros)"; continue }
        $n = ConvertTo-IPv4Number $ip
        if (Test-InRange $ip $range) { $problems += "$ip is inside the tailnet range - it needs no LAN rule" }
        elseif ($n -eq 0 -or $n -eq 4294967295) { $problems += "$ip is not a host address" }
        elseif (Test-InRange $ip '127.0.0.0/8') { $problems += "$ip is loopback" }
        elseif (Test-InRange $ip '224.0.0.0/3') { $problems += "$ip is multicast/reserved" }
    }
    return $problems
}

function Select-RouteInterface([string] $ip, $routes) {
    # The interface Windows sends to $ip through: the IPv4 route with the longest prefix covering it,
    # then the lowest route + interface metric. $routes: objects with DestinationPrefix, InterfaceAlias and
    # Metric (RouteMetric + InterfaceMetric). $null when no route covers it or two interfaces tie.
    # Here the building Wi-Fi and the Ethernet link reuse one subnet, so only the metric decides.
    $best = $null; $bestLen = -1; $bestMetric = [long]::MaxValue; $tie = $false
    foreach ($r in @($routes)) {
        $prefix = [string] $r.DestinationPrefix
        if ($prefix -notmatch '^[0-9.]+/[0-9]{1,2}$') { continue }
        try { $covers = Test-InRange $ip $prefix } catch { continue }
        if (-not $covers) { continue }
        $len = [int] $prefix.Split('/')[1]; $m = [long] $r.Metric; $alias = [string] $r.InterfaceAlias
        if ($len -gt $bestLen -or ($len -eq $bestLen -and $m -lt $bestMetric)) { $best = $alias; $bestLen = $len; $bestMetric = $m; $tie = $false }
        elseif ($len -eq $bestLen -and $m -eq $bestMetric -and $alias -ne $best) { $tie = $true }
    }
    if ($tie) { return $null }
    return $best
}

function Format-LanRecord($peers, $locals, $aliases) {
    # What the setup asked for, kept in the managed rule's description so a later -Check without
    # -LanPeer can tell a hand-widened rule from the one that was written.
    return ('[peer={0};local={1};interface={2}]' -f (@($peers) -join ','), (@($locals) -join ','), (@($aliases) -join ','))
}

function Read-LanRecord([string] $description) {
    if ($description -notmatch '\[peer=([^;\]]*);local=([^;\]]*);interface=([^\]]*)\]') { return $null }
    $split = { param($t) @(([string] $t).Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' }) }
    return @{ Peers = @(& $split $Matches[1]); Locals = @(& $split $Matches[2]); Aliases = @(& $split $Matches[3]) }
}

function Test-SameSet($a, $b) {
    # Same non-empty set of strings (case-insensitive, order and duplicates ignored).
    $x = @(@($a) | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    $y = @(@($b) | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    if (-not $x.Count -or -not $y.Count) { return $false }
    return ((-not @($x | Where-Object { $y -notcontains $_ }).Count) -and (-not @($y | Where-Object { $x -notcontains $_ }).Count))
}

function Test-PrefixOverlap([string] $a, [string] $b) {
    # Do two IPv4 prefixes (a.b.c.d/n) share any address?
    $ra = $a -split '/', 2; $rb = $b -split '/', 2
    $na = ConvertTo-IPv4Number $ra[0]; $nb = ConvertTo-IPv4Number $rb[0]
    $pa = Get-PrefixLength $ra[1]; $pb = Get-PrefixLength $rb[1]
    if ($null -eq $na -or $null -eq $nb -or $null -eq $pa -or $null -eq $pb) { return $false }
    $sa = [long] [math]::Pow(2, 32 - $pa); $sb = [long] [math]::Pow(2, 32 - $pb)
    $loA = $na - ($na % $sa); $loB = $nb - ($nb % $sb)
    return ($loA -le ($loB + $sb - 1) -and $loB -le ($loA + $sa - 1))
}

function Get-NeighborLegs($neighbors, [switch] $Confirmed) {
    # Interfaces on which an address resolved to a real link-layer address (Get-NetNeighbor objects).
    # -Confirmed: only entries the peer has answered for just now (Reachable) or static ones - a Stale,
    # Delay or Probe entry is an old cache line, not an answer (review round 3).
    $resolved = if ($Confirmed) { @('Reachable', 'Permanent') } else { @('Reachable', 'Stale', 'Delay', 'Probe', 'Permanent') }
    return @(@($neighbors) | Where-Object { $resolved -contains [string] $_.State -and
             @('', '00-00-00-00-00-00', 'FF-FF-FF-FF-FF-FF') -notcontains [string] $_.LinkLayerAddress } |
             ForEach-Object { [string] $_.InterfaceAlias } | Sort-Object -Unique)
}

function Test-SshdWildcard([string] $text, [string] $pattern) {
    # OpenSSH match_pattern: '*' = any run of characters, '?' = one character, everything else literal
    # ('[', ']' and '`' too - PowerShell's -like would read those as wildcard syntax).
    # Get-FromElement never passes a run of '*' (7.7 and 9.5 read it differently - review round 8), so every
    # '.*' here is followed by a fixed character. The time limit is a backstop: a timeout throws, and
    # Test-FromAdmits then answers "not known".
    $rx = '^' + (([regex]::Escape($pattern)) -replace '\\\*', '.*' -replace '\\\?', '.') + '$'
    return [regex]::IsMatch($text, $rx, [Text.RegularExpressions.RegexOptions]::IgnoreCase, [TimeSpan]::FromSeconds(1))
}

function Get-FromElement([string] $pat) {
    # One element of a from= list (without its '!'), as sshd reads it - but only in the forms this script
    # can model exactly on both OpenSSH 7.7 (this Gateway) and 9.5:
    #   invalid  - sshd rejects the WHOLE list (empty element; IPv4 mask 33-128; host bits set, IPv4 or IPv6)
    #   addr4    - a plain dotted-decimal address
    #   net4     - a plain dotted-decimal network (Range = 'a.b.c.d/n')
    #   wild     - a wildcard made of digits, dots, * and ? (never parses as an address)
    #   nomatch  - valid, but never matches an IPv4 client (IPv6, mask over 128, a mask that is not a number)
    #   unknown  - anything else: Windows getaddrinfo reads short/hex/octal forms ('192.0.2', '0xc0.0.2.10',
    #              '192.0.2.010') as addresses, 7.7 reads a signed mask ('/+24') where 9.5 does not, and names,
    #              backslashes or non-ASCII digits are outside what is modelled (review round 5)
    if ($pat -eq '') { return @{ Kind = 'invalid' } }
    # sshd copies an element into a 64-byte buffer first; 64 bytes or more is never an address or a network,
    # only text - and text holding a '/' never equals an address (review round 6). Every modelled form is
    # ASCII, so .Length is the byte count; anything else is 'unknown' below anyway.
    if ($pat.Length -ge 64 -and $pat.Contains('/')) { return @{ Kind = 'nomatch' } }
    $slash = $pat.IndexOf('/')
    $addr = if ($slash -ge 0) { $pat.Substring(0, $slash) } else { $pat }
    $isV4 = Test-CanonicalIPv4 $addr
    $a6 = $null
    $isV6 = ($addr -match '^[0-9A-Fa-f:.]+$') -and $addr.Contains(':') -and [Net.IPAddress]::TryParse($addr, [ref] $a6) -and $a6.AddressFamily -eq 'InterNetworkV6'
    # A run of '*' is not modelled: 7.7's match_pattern skips one '*' and never lets '**' match the empty end
    # of the address, 9.5 skips the whole run (review round 8) - so the two versions answer differently.
    $isWild = ($addr -match '^[0-9.*?]+$') -and ($addr -match '[*?]') -and ($addr -notmatch '\*\*')
    if (-not ($isV4 -or $isV6 -or $isWild)) { return @{ Kind = 'unknown' } }
    if ($slash -lt 0) {
        if ($isV4) { return @{ Kind = 'addr4'; Addr = $addr } }
        if ($isV6) { return @{ Kind = 'nomatch' } }
        return @{ Kind = 'wild'; Pattern = $pat }
    }
    if ($isWild) { return @{ Kind = 'nomatch' } }                  # text with a '/': never equals an address
    $mask = $pat.Substring($slash + 1)
    if ($mask -match '^[+-]') { return @{ Kind = 'unknown' } }    # strtoul in 7.7 takes the sign, 9.5 refuses it
    if ($mask -notmatch '^[0-9]+$') { return @{ Kind = 'nomatch' } }   # not a number: plain text in every version
    $digits = $mask.TrimStart('0')
    $len = if ($digits.Length -gt 3) { 999 } elseif ($digits -eq '') { 0 } else { [int] $digits }
    if ($len -gt 128) { return @{ Kind = 'nomatch' } }            # sshd falls back to a text match
    if ($isV4) {
        $n = ConvertTo-IPv4Number $addr
        if ($len -gt 32 -or ($n % [long] [math]::Pow(2, 32 - $len)) -ne 0) { return @{ Kind = 'invalid' } }
        return @{ Kind = 'net4'; Range = ('{0}/{1}' -f $addr, $len) }
    }
    $b = $a6.GetAddressBytes()
    for ($i = $len; $i -lt 128; $i++) { if ($b[[math]::Floor($i / 8)] -band (1 -shl (7 - ($i % 8)))) { return @{ Kind = 'invalid' } } }
    return @{ Kind = 'nomatch' }                                  # a valid IPv6 network: never an IPv4 client
}

function Test-FromAdmits([string] $patterns, [string] $ip) {
    # Is sshd KNOWN to accept a key with from="$patterns" from the IPv4 client $ip? (OpenSSH match.c
    # match_host_and_ip + addrmatch.c addr_match_list, UseDNS no.) Elements are split on ',' and not
    # trimmed; a leading '!' negates and a negated match refuses; an invalid element refuses the key from
    # every address. When any element is outside what Get-FromElement models, the answer is $false: the
    # only thing that depends on it is the summary's WARNING, and "not known to accept" is the safe side.
    try {
        $hit = $false; $unknown = $false
        foreach ($el in ([string] $patterns).Split(',')) {
            $neg = $el.StartsWith('!'); $pat = if ($neg) { $el.Substring(1) } else { $el }
            $e = Get-FromElement $pat
            if ($e.Kind -eq 'invalid') { return $false }
            if ($e.Kind -eq 'unknown') { $unknown = $true; continue }
            $m = $false
            if ($e.Kind -eq 'addr4') { $m = ($e.Addr -eq $ip) }
            elseif ($e.Kind -eq 'net4') { $m = Test-InRange $ip $e.Range }
            elseif ($e.Kind -eq 'wild') { $m = Test-SshdWildcard $ip $e.Pattern }
            if ($m -and $neg) { return $false }
            if ($m) { $hit = $true }
        }
        return ($hit -and -not $unknown)
    } catch { return $false }
}

function Get-LanRuleProblem($remote, $local, $lan) {
    # '' when the managed LAN rule is exactly what was asked for, otherwise why it is not.
    # $lan: Peers / Locals / Aliases (asked for now; empty in -Check without -LanPeer, then the record
    # in Description is used), RuleAliases (the rule's interface filter, read back), Description,
    # IfAddrs (this machine's IPv4 addresses: IPAddress, InterfaceAlias, PrefixLength).
    if ($null -eq $lan) { return 'no LAN context' }
    $r = @(@($remote) | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    $l = @(@($local) | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    $rh = @($r | ForEach-Object { Get-SingleHostIPv4 $_ })
    $lh = @($l | ForEach-Object { Get-SingleHostIPv4 $_ })
    if (-not $r.Count -or -not $l.Count -or @(($rh + $lh) | Where-Object { $null -eq $_ }).Count) { return 'its addresses are not single IPv4 hosts' }
    $rec = Read-LanRecord ([string] $lan.Description)
    $peers  = @(if (@($lan.Peers).Count)   { $lan.Peers }   elseif ($rec) { $rec.Peers })
    $locals = @(if (@($lan.Locals).Count)  { $lan.Locals }  elseif ($rec) { $rec.Locals })
    $want   = @(if (@($lan.Aliases).Count) { $lan.Aliases } elseif ($rec) { $rec.Aliases })
    if (-not $peers.Count -or -not $locals.Count -or -not $want.Count) { return 'no record of what it should hold (not written by this script) - run the setup with -LanPeer/-LanLocal' }
    if ($locals.Count -ne 1 -or $want.Count -ne 1) { return ('it is for {0} local address(es) on {1} interface(s); one of each is allowed' -f $locals.Count, $want.Count) }
    if (-not (Test-SameSet $rh $peers)) { return ('it admits {0}, not the LAN peer {1}' -f ($rh -join ','), ($peers -join ',')) }
    if (-not (Test-SameSet $lh $locals)) { return ('it is scoped to local {0}, not {1}' -f ($lh -join ','), ($locals -join ',')) }
    $ra = @(@($lan.RuleAliases) | ForEach-Object { [string] $_ } | Where-Object { $_ -ne '' })
    if (-not $ra.Count -or $ra -contains 'Any') { return 'it is not bound to an interface' }
    if (-not (Test-SameSet $ra $want)) { return ('it is bound to {0}, not {1}' -f ($ra -join ','), ($want -join ',')) }
    foreach ($x in $lh) {
        if (-not @(@($lan.IfAddrs) | Where-Object { [string] $_.IPAddress -eq $x -and $want -contains [string] $_.InterfaceAlias }).Count) {
            return ('{0} is not an address of {1} now' -f $x, ($want -join ','))
        }
    }
    foreach ($p in $rh) {
        $onLink = @(@($lan.IfAddrs) | Where-Object { $lh -contains [string] $_.IPAddress -and $want -contains [string] $_.InterfaceAlias -and
                    (Test-InRange $p ('{0}/{1}' -f $_.IPAddress, $_.PrefixLength)) })
        if (-not $onLink.Count) { return ('the peer {0} is not on the link of {1}' -f $p, ($lh -join ',')) }
    }
    return ''
}

function Get-RuleVerdict([string] $name, $remote, $local, [string] $range, [int] $weakCount, $lan = $null) {
    # How an enabled inbound allow rule that reaches sshd on 22 is scoped:
    #   tailnet-remote   every remote address is inside the tailnet
    #   tailscale-local  every LOCAL address is the Tailscale one (trusted only with no weak/forwarding interface)
    #   lan-peer         the managed LAN rule (by name only), exactly as asked for (Get-LanRuleProblem), and
    #                    no weak/forwarding interface: an address on a shared LAN is not an identity
    #   open             anything else
    if (Test-AllInRange $remote $range) { return 'tailnet-remote' }
    if ((Test-AllInRange $local $range) -and $weakCount -eq 0) { return 'tailscale-local' }
    if ($name -ceq $LanRuleName -and $weakCount -eq 0 -and (Get-LanRuleProblem $remote $local $lan) -eq '') { return 'lan-peer' }
    return 'open'
}

function Get-UntrustedInterfaces($interfaces) {
    # Interfaces that would accept a packet addressed to ANOTHER local IP (the Tailscale one):
    # weak host receive, or forwarding (Windows applies the strong host model only to
    # non-forwarding interfaces). Tailscale's own adapter and loopback do not matter here.
    return @($interfaces | Where-Object {
        ([string] $_.WeakHostReceive -eq 'Enabled' -or [string] $_.Forwarding -eq 'Enabled') -and
        [string] $_.InterfaceAlias -notlike 'Tailscale*' -and [string] $_.InterfaceAlias -notlike 'Loopback*' })
}

function Get-KeyLines([string] $text) {
    # -> @{ Keys = lines that are clean public keys; Errors = why the others are not }
    $keys = @(); $errors = @()
    if ($text -cmatch '(?m)^[ \t]*-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----') {    # the armour, not a comment saying 'private key'
        return @{ Keys = @(); Errors = @('this is a PRIVATE key - stage only the .pub file, never the private key') }
    }
    foreach ($raw in ($text -split "\r?\n")) {
        # sshd and ssh-keygen skip only space and tab, and a line whose first other character is '#'.
        # .NET Trim() also strips a no-break space, so "NBSP#..." would be a comment here and a key line
        # to them (review round 6) - such characters are refused instead.
        $l = $raw.Trim(" `t`r".ToCharArray())
        if ($l -eq '' -or $l.StartsWith('#')) { continue }
        if ($l -match '[^\t\x20-\x7E]') {
            $errors += "a key line may hold only printable ASCII (a no-break space or similar reads differently to sshd): $(($l -replace '[^\x20-\x7E]', '?').Substring(0, [math]::Min(48, $l.Length)))"
            continue
        }
        if ($l -cmatch $KeyPattern) { $keys += $l }
        else {
            $show = if ($l.Length -gt 48) { $l.Substring(0, 48) + '...' } else { $l }
            $errors += "not a public key line (only from=`"...`" is allowed as an option): $show"
        }
    }
    return @{ Keys = $keys; Errors = $errors }
}

function Get-KeyBlob([string] $line) {
    $bare = $line -replace '^from="[^"]*"[ \t]+', ''
    return ($bare -split '[ \t]+')[1]
}

function Get-KeyFingerprint([string] $line) {
    # 'SHA256:...' exactly as ssh-keygen -lf prints it: base64 of SHA-256 over the key blob, no padding.
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return 'SHA256:' + [Convert]::ToBase64String($sha.ComputeHash([Convert]::FromBase64String((Get-KeyBlob $line)))).TrimEnd('=') }
    finally { $sha.Dispose() }
}

function Test-StagedKeysRead($keys, [string] $keygenOut) {
    # '' when ssh-keygen -lf read exactly the keys this script accepted from a staged file, else why not.
    # Counting is not enough: ssh-keygen exits 0 when ONE line is good and skips the rest, so a line it
    # cannot read and one this script skipped would cancel out (review round 6).
    try { $want = @(@($keys) | ForEach-Object { Get-KeyFingerprint $_ } | Sort-Object) }
    catch { return 'a key line does not decode as base64' }
    $got = @([regex]::Matches($keygenOut, 'SHA256:[A-Za-z0-9+/]+') | ForEach-Object { $_.Value } | Sort-Object)
    if (($want -join ' ') -ceq ($got -join ' ')) { return '' }
    return ('ssh-keygen read {0}, this script read {1}' -f $(if ($got.Count) { $got -join ', ' } else { 'nothing' }), $(if ($want.Count) { $want -join ', ' } else { 'nothing' }))
}

function Merge-KeyLines($existing, $staged) {
    # Existing lines first (in their order), then new ones; a staged line replaces the existing
    # line holding the same key, so changing a key's from= is a re-stage, not a hand edit.
    $byBlob = [ordered]@{}
    foreach ($l in @($existing)) { if ($l) { $byBlob[(Get-KeyBlob $l)] = $l } }
    foreach ($l in @($staged)) { if ($l) { $byBlob[(Get-KeyBlob $l)] = $l } }
    return @($byBlob.Values)
}

function Set-ManagedBlock([string] $text) {
    # The managed block goes first in the file; an older copy of it is removed.
    $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $pattern = '(?s)' + [regex]::Escape($BlockBegin) + '.*?' + [regex]::Escape($BlockEnd) + '[^\n]*\n?'
    $rest = [regex]::Replace($text, $pattern, '')
    $block = @($BlockBegin) + $BlockBody + @($BlockEnd)
    return (($block -join $nl) + $nl + $rest)
}

function Test-ManagedBlockFirst([string] $text) {
    $first = ($text -split "\r?\n" | Where-Object { $_.Trim() -ne '' } | Select-Object -First 1)
    return ($first -eq $BlockBegin)
}

# ------------------------------------------------------------------ system helpers (tests replace the
# cmdlets they call with their own functions of the same name)
function Invoke-Native([string] $exe, [string[]] $arguments) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # stderr lines arrive as ErrorRecords; keep their text, not PowerShell's error decoration
        $out = & $exe @arguments 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { $_ } } | Out-String
        return @{ Code = $LASTEXITCODE; Out = $out.Trim() }
    } finally { $ErrorActionPreference = $prev }
}

# Every neighbour state except Permanent: a static entry is the owner's own pin - never removed, and it counts.
$NeighborFlushStates = @('Unreachable', 'Incomplete', 'Probe', 'Delay', 'Stale', 'Reachable')

function Test-FlushNeighbor([bool] $check, [bool] $elevated, [bool] $inSsh) {
    # Only the setup proper drops a cache entry: -Check changes nothing, and a setup run inside an SSH
    # session is refused (main does that before the preflight; this guard stays for any other caller).
    return ((-not $check) -and $elevated -and (-not $inSsh))
}

function Confirm-LanLeg([string] $PeerIp, [string] $Alias, [uint32] $IfIndex, [string] $LocalIp, [switch] $Flush, [int] $Polls = 20, [int] $WaitMs = 500) {
    # Does the peer answer ARP on the -LanLocal interface NOW? @{ Problem = '' or why not; Legs = every
    # interface on which the address resolves, confirmed or not }. An old cache line proves nothing, so
    # with -Flush the cached dynamic entry on that interface is dropped first and the ping forces a fresh
    # ARP; without it (-Check) the cache must confirm within the wait (review round 3). The flush selects the
    # interface by index: -InterfaceAlias is a wildcard there ('Ethernet [4]' would miss itself and hit
    # 'Ethernet 4' - review round 5). A static (Permanent) entry is the owner's pin: kept, and it counts.
    $dropped = $false
    if ($Flush) {
        $rmErr = $null; $removed = @()
        try {
            $removed = @(Remove-NetNeighbor -IPAddress $PeerIp -InterfaceIndex $IfIndex -State $NeighborFlushStates -Confirm:$false -PassThru -ErrorAction SilentlyContinue -ErrorVariable rmErr)
        } catch { $rmErr = @($_) }
        # No dynamic entry to drop is fine (ObjectNotFound); anything else means the cache was not cleared.
        $real = @(@($rmErr) | Where-Object { $_ -and [string] $_.CategoryInfo.Category -ne 'ObjectNotFound' })
        if ($real.Count) {
            return @{ Problem = "could not drop the cached ARP entry for $PeerIp on '$Alias' ($($real[0].Exception.Message)) - an old cache line could then pass for an answer"; Legs = @(); Dropped = $false }
        }
        $dropped = [bool] @($removed | Where-Object { $_ }).Count
    }
    $null = Invoke-Native 'ping.exe' @('-n', '1', '-w', '1000', '-S', $LocalIp, $PeerIp)
    $confirmed = @()
    for ($t = 0; $t -lt $Polls; $t++) {
        $confirmed = @(Get-NeighborLegs @(Get-NetNeighbor -IPAddress $PeerIp -AddressFamily IPv4 -ErrorAction SilentlyContinue) -Confirmed)
        if ($confirmed -contains $Alias) { break }
        Start-Sleep -Milliseconds $WaitMs
    }
    $legs = @(Get-NeighborLegs @(Get-NetNeighbor -IPAddress $PeerIp -AddressFamily IPv4 -ErrorAction SilentlyContinue))
    if ($confirmed -contains $Alias) { return @{ Problem = ''; Legs = $legs; Dropped = $dropped } }
    $within = '{0:0.#} s' -f ($Polls * $WaitMs / 1000)
    $elsewhere = @($legs | Where-Object { $_ -ne $Alias })
    if ($elsewhere.Count) {
        # Either -LanLocal names the wrong interface, or the link is down and a stranger on the other
        # network holds the peer's address - the same thing from here (review round 4). Only the cable decides.
        $other = $elsewhere -join ','
        $problem = "-LanPeer $PeerIp did not answer ARP on '$Alias' (from $LocalIp) within $within, but the address resolves on '$other'. " +
                   "From here two causes look the same: -LanLocal is not this machine's address on the cable to the peer (the peer is on '$other'), " +
                   "or the peer's link on '$Alias' is down and another device on '$other' holds $PeerIp (that network reuses the subnet). " +
                   "Look at which interface the peer's cable is plugged into: if it is '$other', run again with that interface's address as -LanLocal; " +
                   "if it is '$Alias', wait for the link - do not switch -LanLocal to make this pass: the rule would then admit whoever holds $PeerIp on '$other'"
    } else {
        $problem = "-LanPeer $PeerIp did not answer ARP on '$Alias' (from $LocalIp) within ${within}: is the cable in and the peer switched on, and is -LanLocal " +
                   "this machine's address on the cable to the peer? If it is and the link is down, wait - do not switch to another address to make this pass"
    }
    return @{ Problem = $problem; Legs = $legs; Dropped = $dropped }
}

function Invoke-LanPreflight([string] $LanPeer, [string] $LanLocal, [bool] $AllowSharedSubnet, [string] $TailnetRange,
                             [bool] $Check, [bool] $Elevated, [bool] $InSsh, [int] $Polls = 20, [int] $WaitMs = 500) {
    # The -LanPeer / -LanLocal preflight, run before anything else, in -Check too (the firewall verdict uses it).
    # -> @{ Peers; Locals; Aliases (interface(s) holding -LanLocal); Bad (refusals - empty = go on); Warnings;
    #       Dropped (a cached ARP entry of the peer was really removed: only the elevated setup outside SSH does that) }
    $peers = @(Split-AddressList $LanPeer); $locals = @(Split-AddressList $LanLocal)
    $out = @{ Peers = $peers; Locals = $locals; Aliases = @(); Bad = @(); Warnings = @(); Dropped = $false }
    if ([bool] $peers.Count -ne [bool] $locals.Count) {
        $out.Bad = @('-LanPeer and -LanLocal go together (the peer address, and this machine''s address on that link)')
        return $out
    }
    if (-not $peers.Count) { return $out }
    $null = Test-InRange '100.64.0.1' $TailnetRange      # throws now on a malformed -TailnetRange
    $bad = @(Get-LanPeerProblems $peers $TailnetRange)
    $warnings = @()
    $mineObj = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                 Where-Object { [string] $_.InterfaceAlias -notlike 'Tailscale*' -and [string] $_.InterfaceAlias -notlike 'Loopback*' })
    $mine = @($mineObj | ForEach-Object { [string] $_.IPAddress })
    # The LAN rule is also bound to the interface(s) holding -LanLocal: two networks here reuse one
    # subnet (building Wi-Fi and the Ethernet link), so the address alone is not where a packet came in.
    $out.Aliases = @($mineObj | Where-Object { $locals -contains [string] $_.IPAddress } |
                     ForEach-Object { [string] $_.InterfaceAlias } | Sort-Object -Unique)
    foreach ($l in $locals) {
        $ip = ([string] $l).Trim()
        if (-not (Test-CanonicalIPv4 $ip)) { $bad += "-LanLocal '$l' is not one plain IPv4 address (dotted decimal, no leading zeros)" }
        elseif ($mine -notcontains $ip) { $bad += "-LanLocal $ip is not an address of this machine's LAN interfaces (have: $($mine -join ', '))" }
    }
    foreach ($p in $peers) { if ($mine -contains ([string] $p).Trim()) { $bad += "-LanPeer $p is this machine's own address" } }
    if ($locals.Count -ne 1) { $bad += '-LanLocal takes exactly one address: this machine''s address on the link to the peer' }
    elseif (@($out.Aliases).Count -gt 1) {
        # The rule would be bound to every interface holding it, but ARP is checked on one (review round 6).
        $bad += "-LanLocal $(([string] $locals[0]).Trim()) is held by $(@($out.Aliases).Count) interfaces ($($out.Aliases -join ', ')): it must name exactly one link"
    }
    # Which leg is the link to the peer. Here the building Wi-Fi and the Ethernet link reuse one /24, so
    # neither the subnet nor the route can tell them apart for certain (both follow configuration and
    # metrics). The peer must answer ARP on the -LanLocal interface, and an overlapping subnet needs the
    # owner's -AllowSharedSubnet. The route is reported only (review of 11 Dec, round 2).
    if (-not $bad.Count) {
        $localIp = ([string] $locals[0]).Trim()
        $localObj = @($mineObj | Where-Object { [string] $_.IPAddress -eq $localIp }) | Select-Object -First 1
        $alias = [string] $localObj.InterfaceAlias
        $mySubnet = '{0}/{1}' -f $localIp, $localObj.PrefixLength
        $overlap = @($mineObj | Where-Object { [string] $_.InterfaceAlias -ne $alias -and
                     (Test-PrefixOverlap ('{0}/{1}' -f $_.IPAddress, $_.PrefixLength) $mySubnet) } |
                     ForEach-Object { '{0} ({1}/{2})' -f $_.InterfaceAlias, $_.IPAddress, $_.PrefixLength } | Sort-Object -Unique)
        if ($overlap.Count -and -not $AllowSharedSubnet) {
            $bad += ("-LanLocal $mySubnet on '$alias' overlaps " + ($overlap -join ', ') + ': no check can tell these networks apart for certain. ' +
                     'Best: give the link its own subnet on both machines. To accept the overlap, add -AllowSharedSubnet (the peer must still answer ARP on ' + "'$alias').")
        } elseif ($overlap.Count) {
            $warnings += ("-LanLocal $mySubnet on '$alias' overlaps " + ($overlap -join ', ') + ' - accepted by -AllowSharedSubnet; a subnet of its own for the link is still the fix')
        }
        foreach ($p in $peers) {
            $peerIp = ([string] $p).Trim()
            if (-not (Test-InRange $peerIp $mySubnet)) { $bad += "-LanPeer $peerIp is not in the subnet of -LanLocal ($mySubnet)" }
        }
    }
    # Nothing is flushed or pinged for a run that is refused anyway (review round 5).
    if (-not $bad.Count) {
        $ifm = @{}
        foreach ($i in @(Get-NetIPInterface -AddressFamily IPv4 -ConnectionState Connected -ErrorAction SilentlyContinue)) { $ifm[[int] $i.InterfaceIndex] = $i }
        $routes = @(Get-NetRoute -AddressFamily IPv4 -PolicyStore ActiveStore -ErrorAction SilentlyContinue |
                    Where-Object { $ifm.ContainsKey([int] $_.InterfaceIndex) } |
                    ForEach-Object { [pscustomobject] @{ DestinationPrefix = [string] $_.DestinationPrefix; InterfaceAlias = [string] $_.InterfaceAlias
                                                         Metric = [long] $_.RouteMetric + [long] $ifm[[int] $_.InterfaceIndex].InterfaceMetric } })
        # The peer must answer on the -LanLocal interface NOW (Confirm-LanLeg): one echo from -LanLocal,
        # then up to 10 s for a confirmed answer. Only the setup proper drops the cached entry first.
        $flush = Test-FlushNeighbor $Check $Elevated $InSsh
        foreach ($p in $peers) {
            $peerIp = ([string] $p).Trim()
            $leg = Confirm-LanLeg -PeerIp $peerIp -Alias $alias -IfIndex ([uint32] $localObj.InterfaceIndex) -LocalIp $localIp -Flush:$flush -Polls $Polls -WaitMs $WaitMs
            if ($leg.Dropped) { $out.Dropped = $true }
            if ($leg.Problem) { $bad += $leg.Problem; continue }
            $legs = @($leg.Legs)
            if ($legs.Count -gt 1) { $warnings += "-LanPeer $peerIp also resolves on " + (@($legs | Where-Object { $_ -ne $alias }) -join ', ') + ' - another device holds that address on a network that reuses the subnet' }
            $via = Select-RouteInterface $peerIp $routes
            if ($via -ne $alias) {
                $warnings += ("Windows currently routes $peerIp via '" + $(if ($via) { $via } else { 'no single interface' }) +
                              "', not '$alias' (interface metrics). SSH from the peer to $localIp still works - replies leave through '$alias' - but this machine's own connections to $peerIp would not use the link")
            }
        }
    }
    $out.Bad = @($bad); $out.Warnings = @($warnings)
    return $out
}

function Get-FirewallVerdict([string] $range, $lanWant = @{}) {
    # $lanWant: Peers / Locals / Aliases asked for by -LanPeer/-LanLocal (empty arrays when not given).
    $lines = @(); $ok = $true; $lanRules = @(); $lanPeersSeen = @()
    foreach ($p in Get-NetFirewallProfile -PolicyStore ActiveStore) {
        $lines += ('profile {0}: enabled={1}, default inbound={2}' -f $p.Name, $p.Enabled, $p.DefaultInboundAction)
        if ([string] $p.Enabled -ne 'True' -or [string] $p.DefaultInboundAction -eq 'Allow') {
            $ok = $false; $lines += "   !! profile $($p.Name) lets inbound traffic in regardless of the rules"
        }
    }
    $weak = @(Get-UntrustedInterfaces (Get-NetIPInterface))     # IPv4 and IPv6 entries
    foreach ($w in $weak) {
        $lines += "   (interface $($w.InterfaceAlias) $($w.AddressFamily): weak host receive $($w.WeakHostReceive), forwarding $($w.Forwarding) - rules scoped only by local address are not trusted)"
    }
    $ports = @{}; foreach ($f in Get-NetFirewallPortFilter -All -PolicyStore ActiveStore) { $ports[$f.InstanceID] = $f }
    $addrs = @{}; foreach ($f in Get-NetFirewallAddressFilter -All -PolicyStore ActiveStore) { $addrs[$f.InstanceID] = $f }
    $apps  = @{}; foreach ($f in Get-NetFirewallApplicationFilter -All -PolicyStore ActiveStore) { $apps[$f.InstanceID] = $f }
    $svcs  = @{}; foreach ($f in Get-NetFirewallServiceFilter -All -PolicyStore ActiveStore) { $svcs[$f.InstanceID] = $f }
    $ifAddrs = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue)
    $hits = 0; $packaged = 0; $otherService = 0
    foreach ($r in Get-NetFirewallRule -PolicyStore ActiveStore -Direction Inbound -Action Allow -Enabled True) {
        $pf = $ports[$r.InstanceID]; $af = $addrs[$r.InstanceID]; $ap = $apps[$r.InstanceID]
        if (-not $pf) { $pf = $r | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue }          # slow path
        if (-not $af) { $af = $r | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue }
        if (-not $ap) { $ap = $r | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue }
        $sf = $svcs[$r.InstanceID]
        if (-not $sf) { $sf = $r | Get-NetFirewallServiceFilter -ErrorAction SilentlyContinue }
        if (-not $pf -or -not $af -or -not $ap -or -not $sf) {
            $ok = $false; $lines += "   !! rule $($r.Name): its filters could not be read"; continue
        }
        $pkg = [string] $ap.Package; $svc = [string] $sf.Service
        if (Test-ReachesSshd $pf.Protocol $pf.LocalPort ([string] $ap.Program)) {
            # Would reach 22 on protocol, port and program alone: say why it still does not.
            if (Test-PackageScoped $pkg) { $packaged++; continue }
            if (@('', 'Any', '*', 'sshd') -notcontains $svc) { $otherService++; continue }
        }
        if (-not (Test-ReachesSshd $pf.Protocol $pf.LocalPort ([string] $ap.Program) $pkg $svc)) { continue }
        $hits++
        $lan = $null; $bound = ''
        if ([string] $r.Name -ceq $LanRuleName) {
            # The managed LAN rule is also checked on what the address filter cannot show: the interface
            # it is bound to (read back, not what was asked for), and the record in its description.
            $inf = $r | Get-NetFirewallInterfaceFilter -ErrorAction SilentlyContinue
            $ruleAliases = if ($inf) { @($inf.InterfaceAlias) } else { @() }
            $bound = ' interface=' + $(if ($ruleAliases.Count) { $ruleAliases -join ',' } else { '(unreadable)' })
            $lan = @{ Peers = @($lanWant.Peers); Locals = @($lanWant.Locals); Aliases = @($lanWant.Aliases)
                      RuleAliases = $ruleAliases; Description = [string] $r.Description; IfAddrs = $ifAddrs }
        }
        $verdict = Get-RuleVerdict ([string] $r.Name) $af.RemoteAddress $af.LocalAddress $range $weak.Count $lan
        $how = switch ($verdict) {
            'tailnet-remote'  { 'remote inside the tailnet' }
            'tailscale-local' { 'only to the Tailscale address' }
            'lan-peer'        { 'exactly the LAN peer' }
            default           { if ($lan) { 'NOT EXACTLY THE LAN PEER' } else { 'OPEN BEYOND THE TAILNET AND THE LAN PEER' } }
        }
        if ($lan -and $verdict -eq 'open') {
            $why = if ($weak.Count) { 'a weak-host/forwarding interface exists' } else { Get-LanRuleProblem $af.RemoteAddress $af.LocalAddress $lan }
            # Who it admits decides the label: other sources -> open; only a binding/record/link mismatch -> not exact.
            $wide = $weak.Count -or ($why -match '^(its addresses are not single|it admits |it is scoped to local |it is for |the peer .* is not on the link)')
            $how = $(if ($wide) { 'OPEN BEYOND THE TAILNET AND THE LAN PEER' } else { 'NOT EXACTLY THE LAN PEER' }) + " ($why)"
        }
        $lines += ('rule {0} [{1}] profile={2} remote={3} local={4}{5} -> {6}' -f $r.Name, $r.DisplayName, $r.Profile,
                   (@($af.RemoteAddress) -join ','), (@($af.LocalAddress) -join ','), $bound, $how)
        if ($verdict -eq 'lan-peer') {
            $lanRules += ('from {0} to {1} on {2}' -f (@($af.RemoteAddress) -join ','), (@($af.LocalAddress) -join ','), (@($lan.RuleAliases) -join ','))
            $lanPeersSeen += @(@($af.RemoteAddress) | ForEach-Object { Get-SingleHostIPv4 $_ })
        }
        if ($verdict -eq 'open') { $ok = $false }
    }
    if ($packaged) { $lines += "($packaged rule(s) open on TCP 22 by port and program are scoped to an app package - they cannot apply to sshd)" }
    if ($otherService) { $lines += "($otherService rule(s) open on TCP 22 by port and program are scoped to another service - they cannot apply to sshd)" }
    if (-not $hits) { $lines += 'no enabled inbound allow rule reaches TCP 22 (sshd cannot be reached from any network)' }
    return @{ Ok = $ok; Hits = $hits; Lines = $lines; LanRules = $lanRules; LanPeers = $lanPeersSeen }
}

if ($MyInvocation.InvocationName -eq '.') { return }    # dot-sourced by the tests: helpers only

# ------------------------------------------------------------------ main
$ErrorActionPreference = 'Stop'
$root    = Split-Path -Parent $PSScriptRoot     # read in the body: empty in a 5.1 param default
if (-not $KeysFrom) { $KeysFrom = Join-Path $env:USERPROFILE '.ssh\peers' }
$sshDir  = Join-Path $env:ProgramData 'ssh'
$cfgPath = Join-Path $sshDir 'sshd_config'
$akPath  = Join-Path $sshDir 'administrators_authorized_keys'
$bin     = Join-Path $env:SystemRoot 'System32\OpenSSH'
$sshdExe = Join-Path $bin 'sshd.exe'
$keygen  = Join-Path $bin 'ssh-keygen.exe'
$ruleName = 'OpenSSH-Server-In-TCP'
$inv     = [Globalization.CultureInfo]::InvariantCulture   # this account's culture writes Buddhist years
$stamp   = (Get-Date).ToString('yyyyMMdd_HHmmss', $inv)
$script:transcribing = $false

function Step([string] $msg) { Write-Host ''; Write-Host "== $msg" }

function Stop-Here([string] $msg, [int] $code) {
    Write-Host ''
    Write-Host "FAIL: $msg"
    Write-Host 'Nothing after this point was done.'
    if ($script:transcribing) { Stop-Transcript | Out-Null }
    exit $code
}

function Show-Summary([bool] $elevated) {
    # Everything read back from the machine. Sets $script:summaryOk (never returned through the
    # pipeline: any stray output would turn a failed summary into a truthy array).
    Step 'Summary - read back from the machine'
    $script:summaryOk = $false
    $ok = $true; $notes = @()
    $installed = Test-Path -LiteralPath $sshdExe
    Write-Host ('sshd.exe installed:      {0}' -f $installed)
    if (-not $installed) { Write-Host 'NOT READY: OpenSSH Server is not installed.'; return }

    $svc = Get-Service sshd -ErrorAction SilentlyContinue
    if ($svc) {
        Write-Host ('service sshd:            {0}, start {1}' -f $svc.Status, $svc.StartType)
        if ([string] $svc.Status -ne 'Running') { $ok = $false; $notes += 'sshd is not running' }
        if ([string] $svc.StartType -ne 'Automatic') { $ok = $false; $notes += 'sshd does not start automatically' }
    } else { $ok = $false; $notes += 'no sshd service'; Write-Host 'service sshd:            missing' }

    $listen = @(Get-NetTCPConnection -LocalPort 22 -State Listen -ErrorAction SilentlyContinue)
    $owners = @($listen | ForEach-Object { (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName } | Sort-Object -Unique)
    Write-Host ('listening on TCP 22:     {0}' -f $(if ($listen.Count) { (@($listen | ForEach-Object { $_.LocalAddress }) -join ', ') + ' by ' + ($owners -join ',') } else { 'nothing' }))
    if (-not $listen.Count) { $ok = $false; $notes += 'nothing listens on TCP 22' }

    $script:lanSummary = ''
    if ($elevated) {
        $fw = Get-FirewallVerdict $TailnetRange $script:lanWant
        Write-Host 'firewall:'
        $fw.Lines | ForEach-Object { Write-Host "    $_" }
        if (-not $fw.Ok) { $ok = $false; $notes += 'a rule admits more than the tailnet and the LAN peer, or the LAN rule does not match its record (see firewall above)' }
        if (@($fw.LanRules).Count) { $script:lanSummary = ' and the LAN peer (' + (@($fw.LanRules) -join '; ') + ')' }
        if (@($script:lanPeers).Count -and -not @($fw.LanRules).Count) { $ok = $false; $notes += "-LanPeer was given but no $LanRuleName rule admits exactly it" }
    } else { Write-Host 'firewall:                needs elevation to read on this machine'; $notes += 'firewall not verified (no elevation)' }

    if (Test-Path -LiteralPath $cfgPath) {
        try {
            $text = [IO.File]::ReadAllText($cfgPath)
            $first = Test-ManagedBlockFirst $text
            Write-Host ('sshd_config block first: {0}' -f $first)
            if (-not $first) { $ok = $false; $notes += 'the key-only block is not at the top of sshd_config' }
        } catch { Write-Host 'sshd_config:             not readable without elevation'; $notes += 'sshd_config not verified (no elevation)' }
    } else { $ok = $false; $notes += 'no sshd_config yet'; Write-Host 'sshd_config:             missing' }

    if ($elevated) {
        # OpenSSH 7.7 (this Windows 10 build) refuses -T on a config with a Match block unless it is
        # told which connection to evaluate (second elevated run, 11 Dec). Settings outside Match do
        # not depend on it; the spec is the logged-on administrator from a tailnet address.
        $spec = 'user={0},host=localhost,addr=100.64.0.1' -f $env:USERNAME
        $t = Invoke-Native $sshdExe @('-T', '-C', $spec)
        if ($t.Code -ne 0) { $ok = $false; $notes += 'sshd -T failed'; Write-Host "sshd -T failed: $($t.Out)" }
        else {
            $eff = @{}
            foreach ($l in ($t.Out -split "\r?\n")) { $k, $v = $l.Trim() -split '\s+', 2; if ($k) { $eff[$k.ToLowerInvariant()] = $v } }
            foreach ($k in $Expected.Keys) {
                $have = $eff[$k]
                Write-Host ('effective {0,-24} {1}' -f $k, $have)
                if ($have -ne $Expected[$k]) { $ok = $false; $notes += "effective $k is '$have', not '$($Expected[$k])'" }
            }
        }
        $shell = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -ErrorAction SilentlyContinue).DefaultShell
        Write-Host ('DefaultShell:            {0}' -f $(if ($shell) { $shell } else { '(cmd.exe)' }))
        if (Test-Path -LiteralPath $akPath) {
            $acl = Get-Acl -LiteralPath $akPath
            $sids = @($acl.Access | ForEach-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } | Sort-Object -Unique)
            $aclOk = $acl.AreAccessRulesProtected -and (@(Compare-Object $sids @('S-1-5-18', 'S-1-5-32-544')).Count -eq 0)
            Write-Host ('authorized keys ACL:     {0} (owner {1}; {2})' -f $(if ($aclOk) { 'Administrators + SYSTEM only' } else { 'WRONG' }), $acl.Owner, ($sids -join ', '))
            if (-not $aclOk) { $ok = $false; $notes += 'administrators_authorized_keys has the wrong ACL - sshd will ignore it' }
            $fp = Invoke-Native $keygen @('-lf', $akPath)
            $n = @(($fp.Out -split "\r?\n") | Where-Object { $_ -match 'SHA256:' })
            Write-Host ('authorized keys:         {0}' -f $n.Count)
            $n | ForEach-Object { Write-Host "    $_" }
            foreach ($k in (Get-KeyLines ([IO.File]::ReadAllText($akPath))).Keys) {
                if ($k -match '^from="([^"]*)"') { Write-Host "    pinned from=$($Matches[1]): ...$((Get-KeyBlob $k).Substring((Get-KeyBlob $k).Length - 12))" }
                else { Write-Host "    NOT pinned (no from=): ...$((Get-KeyBlob $k).Substring((Get-KeyBlob $k).Length - 12))" }
            }
            if (-not $n.Count) { $ok = $false; $notes += 'no authorized keys - nobody can log in' }
            # Reachable is not the same as able to log in: say so when no key's from= admits a LAN peer.
            $akKeys = @((Get-KeyLines ([IO.File]::ReadAllText($akPath))).Keys)
            foreach ($peer in @($fw.LanPeers)) {
                $admits = @($akKeys | Where-Object { $_ -notmatch '^from="([^"]*)"' -or (Test-FromAdmits $Matches[1] $peer) })
                if (-not $admits.Count) { Write-Host "    WARNING: no authorized key is known to accept logins from the LAN peer $peer - list it in that key's from= as a plain address or network (dotted decimal) and run again" }
            }
        } else { $ok = $false; $notes += 'no administrators_authorized_keys - nobody can log in'; Write-Host 'authorized keys:         none' }
    } else { Write-Host 'effective config, keys:  need elevation'; $notes += 'effective config and keys not verified (no elevation)' }

    Write-Host 'host key fingerprints (send these to the peer to compare before it connects):'
    foreach ($pub in @(Get-ChildItem -LiteralPath $sshDir -Filter 'ssh_host_*_key.pub' -ErrorAction SilentlyContinue)) {
        $fp = Invoke-Native $keygen @('-lf', $pub.FullName)
        if ($fp.Code -eq 0) { Write-Host "    $($fp.Out)" }
        else { Write-Host "    $($pub.Name): readable only with elevation" }
    }
    Write-Host ''
    if ($ok -and $elevated) { Write-Host "READY: key-only sshd, reachable from the tailnet$($script:lanSummary) only, with the keys above authorized." }
    elseif ($ok) { Write-Host 'NO PROBLEM FOUND in what could be read without elevation - run elevated for the full check.' }
    else { Write-Host 'NOT READY:'; $notes | ForEach-Object { Write-Host "  - $_" } }
    if (-not $elevated -and $ok) { $notes | ForEach-Object { Write-Host "  - $_" } }
    $script:summaryOk = $ok
}

# ------------------------------------------------------------------ preflight
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$elevated = ([Security.Principal.WindowsPrincipal] $identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# A setup run that will be refused anyway stops before the LAN preflight pings and waits (review round 6).
if (-not $Check -and -not $elevated) {
    Write-Host 'NOT ELEVATED - nothing was changed.'
    Write-Host 'Open "Windows PowerShell" with "Run as administrator" and run this script again,'
    Write-Host 'or add -Check to only report the current state.'
    exit 1
}
if (-not $Check -and ($env:SSH_CONNECTION -or $env:SSH_CLIENT)) {
    Write-Host 'This is an SSH session - nothing was changed. Run the setup from the console or RDP:'
    Write-Host 'it may restart sshd, which would cut this session off half way. (-Check is fine here.)'
    exit 1
}

# -LanPeer / -LanLocal: checked before anything else, in -Check too (the firewall verdict uses them).
$pre = Invoke-LanPreflight -LanPeer $LanPeer -LanLocal $LanLocal -AllowSharedSubnet ([bool] $AllowSharedSubnet) -TailnetRange $TailnetRange `
                           -Check ([bool] $Check) -Elevated ([bool] $elevated) -InSsh ([bool] ($env:SSH_CONNECTION -or $env:SSH_CLIENT))
$script:lanPeers = @($pre.Peers)
$script:lanLocals = @($pre.Locals)
$script:lanAliases = @($pre.Aliases)
$script:lanWarnings = @($pre.Warnings)
if ($pre.Bad.Count) {
    if ($pre.Dropped) { Write-Host 'REFUSED - no setting was changed (only the peer''s cached ARP entry was dropped; Windows learns it again):' }
    else { Write-Host 'REFUSED - nothing was changed:' }
    $pre.Bad | ForEach-Object { Write-Host "  - $_" }
    exit 1
}

$script:lanWant = @{ Peers = $script:lanPeers; Locals = $script:lanLocals; Aliases = $script:lanAliases }
foreach ($w in $script:lanWarnings) { Write-Host "WARNING: $w" }

if ($Check) {
    Show-Summary $elevated | Out-Null
    if ($script:summaryOk -ne $true) { exit 4 }
    if ($elevated) { exit 0 } else { exit 2 }     # 2: nothing wrong seen, but not everything could be read
}
$null = Test-InRange '100.64.0.1' $TailnetRange      # throws now on a malformed -TailnetRange

$transcript = Join-Path $root ('docs\ops\ssh_setup_{0}.txt' -f $stamp)
Start-Transcript -Path $transcript | Out-Null
$script:transcribing = $true
Write-Host ('elevated as {0} on {1}; tailnet range {2}; keys from {3}' -f $identity.Name, $env:COMPUTERNAME, $TailnetRange, $KeysFrom)
if ($script:lanPeers.Count) { Write-Host ('LAN peer {0} -> this machine {1} on {2} (rule {3})' -f ($script:lanPeers -join ','), ($script:lanLocals -join ','), ($script:lanAliases -join ','), $LanRuleName) }
foreach ($w in $script:lanWarnings) { Write-Host "WARNING: $w" }        # again, now inside the transcript

# ------------------------------------------------------------------ 1. install
Step '1. OpenSSH Server'
if (Test-Path -LiteralPath $sshdExe) { Write-Host "already installed: $sshdExe" }
else {
    $cap = Get-WindowsCapability -Online | Where-Object { $_.Name -like 'OpenSSH.Server*' } | Select-Object -First 1
    if (-not $cap) { Stop-Here 'this Windows offers no OpenSSH.Server capability' 3 }
    Write-Host ('installing {0} (state {1}) from Windows Update - this can take a few minutes...' -f $cap.Name, $cap.State)
    try { $res = Add-WindowsCapability -Online -Name $cap.Name }
    catch { Stop-Here ('installation failed: ' + $_.Exception.Message + ' (if Windows Update is blocked on this machine, the capability cannot be added this way)') 3 }
    if (-not (Test-Path -LiteralPath $sshdExe) -or -not (Get-Service sshd -ErrorAction SilentlyContinue)) {
        if ($res.RestartNeeded) { Stop-Here 'Windows needs a restart to finish installing OpenSSH. NOT restarting - the lift captures run here. Restart when it suits you, then run this script again.' 5 }
        Stop-Here "installation reported success, but $sshdExe or the sshd service is still missing" 3
    }
    Write-Host ('installed: sshd.exe {0}' -f (Get-Item -LiteralPath $sshdExe).VersionInfo.FileVersion)
}
if (-not (Get-Service sshd -ErrorAction SilentlyContinue)) { Stop-Here 'sshd.exe is present but the sshd service is not' 3 }

# ------------------------------------------------------------------ 2. firewall
Step $(if ($script:lanPeers.Count) { "2. Firewall: TCP 22 from $TailnetRange and the LAN peer only" } else { "2. Firewall: TCP 22 from $TailnetRange only" })
$rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
if ($rule) {
    Set-NetFirewallRule -Name $ruleName -RemoteAddress $TailnetRange -Enabled True
    Write-Host "narrowed the existing rule $ruleName to remote $TailnetRange"
} else {
    New-NetFirewallRule -Name $ruleName -DisplayName 'OpenSSH SSH Server (sshd)' -Direction Inbound -Protocol TCP `
        -LocalPort 22 -Action Allow -Program $sshdExe -RemoteAddress $TailnetRange -Profile Any -Enabled True | Out-Null
    Write-Host "created $ruleName for remote $TailnetRange (the installation had not created one)"
}
$lanRule = Get-NetFirewallRule -Name $LanRuleName -ErrorAction SilentlyContinue
$lanWritten = $false
if ($script:lanPeers.Count) {
    # Removed and re-created, so the rule is exactly this whatever was edited into it by hand.
    try {
        if ($lanRule) { Remove-NetFirewallRule -Name $LanRuleName }
        New-NetFirewallRule -Name $LanRuleName -DisplayName 'WhizdomLift SSH from the LAN peer (sshd)' -Direction Inbound -Protocol TCP `
            -LocalPort 22 -Action Allow -Program $sshdExe -RemoteAddress $script:lanPeers -LocalAddress $script:lanLocals `
            -InterfaceAlias $script:lanAliases -Profile Any -EdgeTraversalPolicy Block -Enabled True `
            -Description ('Managed by scripts/setup_ssh_tailscale.ps1 (-LanPeer/-LanLocal) ' + (Format-LanRecord $script:lanPeers $script:lanLocals $script:lanAliases) +
                          ' Remove with: Remove-NetFirewallRule -Name ' + $LanRuleName) | Out-Null
        $lanWritten = $true
    } catch {
        $err = $_.Exception.Message
        $now = Get-NetFirewallRule -Name $LanRuleName -ErrorAction SilentlyContinue
        $state = if ($now) { "$LanRuleName is still there (the earlier rule was not removed) - it is checked again when this script runs next" }
                 elseif ($lanRule) { "no $LanRuleName exists now (the earlier one was removed), so SSH from the LAN peer is closed until this runs successfully" }
                 else { "no $LanRuleName exists" }
        Stop-Here ("could not write ${LanRuleName}: $err - read back: $state") 3
    }
    Write-Host ('{0} {1}: TCP 22 from {2} to {3} on {4} only' -f $(if ($lanRule) { 're-created' } else { 'created' }), $LanRuleName,
                ($script:lanPeers -join ','), ($script:lanLocals -join ','), ($script:lanAliases -join ','))
} elseif ($lanRule) {
    Write-Host "kept the existing $LanRuleName (no -LanPeer given) - remove it with: Remove-NetFirewallRule -Name $LanRuleName"
}
$fw = Get-FirewallVerdict $TailnetRange $script:lanWant
$fw.Lines | ForEach-Object { Write-Host "    $_" }
if ($lanWritten -and -not @($fw.LanRules).Count) {
    # Fail closed: a LAN rule that does not read back as exactly the peer is not left behind.
    Remove-NetFirewallRule -Name $LanRuleName -ErrorAction SilentlyContinue
    if (Get-NetFirewallRule -Name $LanRuleName -ErrorAction SilentlyContinue) {
        Stop-Here "$LanRuleName was written but does not read back as exactly the LAN peer (line above), and removing it FAILED - remove it by hand: Remove-NetFirewallRule -Name $LanRuleName. sshd was NOT (re)started." 3
    }
    Stop-Here "$LanRuleName was written but does not read back as exactly the LAN peer (line above) - it was removed again (read back: gone); sshd was NOT (re)started." 3
}
if (-not $fw.Ok) { Stop-Here 'a rule marked above admits more than the tailnet and the LAN peer, or the LAN rule no longer matches what was set up - sshd was NOT (re)started. Narrow or disable it (or rerun with -LanPeer/-LanLocal to rewrite the LAN rule), then run again.' 3 }

# ------------------------------------------------------------------ 3. first start
Step '3. Host keys and C:\ProgramData\ssh'
$wasRunning = [string] (Get-Service sshd).Status -eq 'Running'
if (Test-Path -LiteralPath (Join-Path $sshDir 'ssh_host_ed25519_key')) { Write-Host 'host keys already exist' }
else {
    Start-Service sshd
    Start-Sleep -Seconds 2
    if (-not $wasRunning) { Stop-Service sshd }    # stays down until the configuration below is validated
    if (-not (Test-Path -LiteralPath (Join-Path $sshDir 'ssh_host_ed25519_key'))) { Stop-Here 'sshd started but created no host keys' 3 }
    Write-Host 'sshd created its host keys and C:\ProgramData\ssh'
}

# ------------------------------------------------------------------ 4. sshd_config
Step '4. sshd_config: keys only'
if (-not (Test-Path -LiteralPath $cfgPath)) {
    $default = Join-Path $bin 'sshd_config_default'
    if (-not (Test-Path -LiteralPath $default)) { Stop-Here "neither $cfgPath nor $default exists" 3 }
    Copy-Item -LiteralPath $default -Destination $cfgPath
    Write-Host "created $cfgPath from sshd_config_default"
}
$before = [IO.File]::ReadAllText($cfgPath)
$after = Set-ManagedBlock $before
$backup = $null
if ($after -ceq $before) { Write-Host 'the managed block is already in place' }
else {
    $backup = "$cfgPath.before_$stamp"
    Copy-Item -LiteralPath $cfgPath -Destination $backup
    [IO.File]::WriteAllText($cfgPath, $after, (New-Object Text.UTF8Encoding $false))   # no BOM: sshd would read it as part of the first keyword
    Write-Host "wrote the managed block (the previous file is kept as $backup)"
}
$t = Invoke-Native $sshdExe @('-t')
if ($t.Code -ne 0) {
    if ($backup) { Copy-Item -LiteralPath $backup -Destination $cfgPath -Force; Write-Host 'put the previous sshd_config back' }
    Stop-Here ('sshd -t rejected the configuration: ' + $t.Out) 3
}
Write-Host 'sshd -t: the configuration is valid'
New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -Value $PowerShellExe -PropertyType String -Force | Out-Null
Write-Host "DefaultShell = $PowerShellExe"

# ------------------------------------------------------------------ 5. keys
Step '5. Authorized keys'
$staged = @(); $problems = @()
if (Test-Path -LiteralPath $KeysFrom) {
    foreach ($f in @(Get-ChildItem -LiteralPath $KeysFrom -Filter '*.pub' -File)) {
        $r = Get-KeyLines ([IO.File]::ReadAllText($f.FullName))
        foreach ($e in $r.Errors) { $problems += "$($f.Name): $e" }
        if (-not $r.Errors.Count) {
            $fp = Invoke-Native $keygen @('-lf', $f.FullName)       # the real parser must agree
            # ...on exactly the same keys (Test-StagedKeysRead)
            $differ = Test-StagedKeysRead $r.Keys $fp.Out
            if ($fp.Code -ne 0) { $problems += "$($f.Name): ssh-keygen cannot read it: $($fp.Out)" }
            elseif ($differ) { $problems += "$($f.Name): $differ" }
            else { $staged += $r.Keys; Write-Host "staged $($f.Name): $($fp.Out)" }
        }
    }
} else { Write-Host "no staging folder $KeysFrom" }
if ($problems.Count) {
    $problems | ForEach-Object { Write-Host "    !! $_" }
    Stop-Here 'a staged file is not a clean public key (above) - no key was authorized, sshd was not (re)started' 3
}
$existing = @()
if (Test-Path -LiteralPath $akPath) {
    $r = Get-KeyLines ([IO.File]::ReadAllText($akPath))
    if ($r.Errors.Count) {
        $r.Errors | ForEach-Object { Write-Host "    !! existing line: $_" }
        Stop-Here "$akPath has lines this script does not manage - fix them by hand first" 3
    }
    $existing = $r.Keys
}
$all = @(Merge-KeyLines $existing $staged)
if (-not $all.Count) {
    Write-Host 'no keys to authorize - sshd will run, but NOBODY can log in until a key is staged and this script runs again'
} else {
    $body = @("# managed by scripts/setup_ssh_tailscale.ps1 - stage keys in $KeysFrom and run it again") + $all
    [IO.File]::WriteAllText($akPath, (($body -join "`r`n") + "`r`n"), (New-Object Text.UTF8Encoding $false))
    $ic = Invoke-Native 'icacls.exe' @($akPath, '/inheritance:r', '/grant:r', '*S-1-5-32-544:F', '/grant:r', '*S-1-5-18:F')
    if ($ic.Code -ne 0) { Stop-Here ('icacls failed: ' + $ic.Out) 3 }
    Write-Host ('{0} key(s) in {1} ({2} kept, {3} staged); ACL set to Administrators + SYSTEM' -f $all.Count, $akPath, @($existing).Count, $staged.Count)
}

# ------------------------------------------------------------------ 6. service
Step '6. Service'
Set-Service -Name sshd -StartupType Automatic
if ([string] (Get-Service sshd).Status -eq 'Running') { Restart-Service sshd; Write-Host 'restarted sshd' }
else { Start-Service sshd; Write-Host 'started sshd' }
Start-Sleep -Seconds 2

Show-Summary $true | Out-Null
Write-Host ''
Write-Host "transcript: $transcript"
Stop-Transcript | Out-Null
if ($script:summaryOk -eq $true) { exit 0 } else { exit 4 }
