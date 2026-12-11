# Tests for the pure helpers of scripts/setup_ssh_tailscale.ps1 - no elevation, changes nothing.
# Addresses are documentation values (100.64.0.x inside the tailnet range, 192.0.2.x TEST-NET-1)
# and the keys are synthetic: this repo is public, so no real machine's values belong here.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests\test_setup_ssh_tailscale.ps1
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $here '..\scripts\setup_ssh_tailscale.ps1')     # helpers only: the script returns when dot-sourced
$script:fails = 0; $script:count = 0
function ok($cond, [string] $name, $got = '') {
    $script:count++
    if ($cond) { Write-Host "ok   $name" } else { $script:fails++; Write-Host "FAIL $name   $got" }
}
$R = '100.64.0.0/10'

# --- addresses -------------------------------------------------------------
ok ((ConvertTo-IPv4Number '100.64.0.0') -eq 1681915904) 'IPv4 to number'
ok ($null -eq (ConvertTo-IPv4Number '100')) 'a bare number is not an address (IPAddress would read 0.0.0.100)'
ok ($null -eq (ConvertTo-IPv4Number '1.2.3.256')) 'octet over 255 refused'
ok ((Get-PrefixLength '255.192.0.0') -eq 10) 'dotted mask 255.192.0.0 = /10'
ok ((Get-PrefixLength '10') -eq 10) 'prefix 10'
ok ((Get-PrefixLength '255.255.255.255') -eq 32) 'host mask = /32'
ok ($null -eq (Get-PrefixLength '255.0.255.0')) 'non-contiguous mask refused'
foreach ($in in @('100.64.0.10', '100.64.0.20', '100.64.0.0', '100.127.255.255', '100.64.0.0/10',
                  '100.64.0.0/255.192.0.0', '100.64.0.10/32', '100.64.0.10/255.255.255.255',
                  '100.64.0.1-100.127.255.254')) {
    ok (Test-InRange $in $R) "inside the tailnet: $in"
}
foreach ($out in @('Any', 'LocalSubnet', 'DNS', '*', '', '192.0.2.10', '100.63.255.255', '100.128.0.0',
                   '100.0.0.0/8', '100.64.0.0/9', '0.0.0.0/0', '100.64.0.1-100.128.0.1', '100.127.0.0-100.64.0.0',
                   'fd7a:115c:a1e0::1', '10.0.0.0/255.0.0.0', 'garbage')) {
    ok (-not (Test-InRange $out $R)) "outside the tailnet: '$out'"
}
ok (Test-AllInRange @('100.64.0.20', '100.64.0.10') $R) 'all entries inside'
ok (-not (Test-AllInRange @('100.64.0.20', 'Any') $R)) 'one outside entry makes the rule open'
ok (-not (Test-AllInRange @() $R)) 'no entries is not "inside"'
$threw = $false; try { Test-InRange '1.2.3.4' 'nonsense' | Out-Null } catch { $threw = $true }
ok $threw 'a malformed range throws instead of answering'

# --- which rules reach sshd on 22 -------------------------------------------
ok (Test-ReachesSshd 'TCP' '22' 'Any') 'TCP 22 any program'
ok (Test-ReachesSshd 'TCP' @('80', '22') 'Any') 'TCP list containing 22'
ok (Test-ReachesSshd '6' '20-30' 'Any') 'protocol number 6, range over 22'
ok (Test-ReachesSshd 'Any' 'Any' 'Any') 'allow-everything rule'
ok (Test-ReachesSshd 'TCP' '22' '%SystemRoot%\system32\OpenSSH\sshd.exe') 'the stock OpenSSH rule (env-var path)'
ok (Test-ReachesSshd 'TCP' 'Any' 'C:\Windows\System32\OpenSSH\sshd.exe') 'any port for sshd.exe'
ok (-not (Test-ReachesSshd 'UDP' '22' 'Any')) 'UDP does not reach sshd'
ok (-not (Test-ReachesSshd 'TCP' '23' 'Any')) 'other port'
ok (-not (Test-ReachesSshd 'TCP' '23-80' 'Any')) 'range above 22'
ok (-not (Test-ReachesSshd 'TCP' 'Any' 'C:\Program Files\Tailscale\tailscaled.exe')) 'another program, any port'
ok (-not (Test-ReachesSshd 'TCP' @('RPC', 'RPCEPMap') 'Any')) 'RPC keywords'
ok (-not (Test-ReachesSshd 'ICMPv4' 'Any' 'Any')) 'ICMP'

# --- interfaces that make local-address scoping untrustworthy ---------------
function If_([string] $alias, [string] $weak, [string] $fwd) { [pscustomobject] @{ InterfaceAlias = $alias; WeakHostReceive = $weak; Forwarding = $fwd } }
$clean = @((If_ 'Ethernet 4' 'Disabled' 'Disabled'), (If_ 'Wi-Fi 2' 'Disabled' 'Disabled'), (If_ 'Tailscale' 'Disabled' 'Disabled'))
ok (@(Get-UntrustedInterfaces $clean).Count -eq 0) 'strong host everywhere -> nothing untrusted'
$u = @(Get-UntrustedInterfaces @((If_ 'Ethernet 4' 'Disabled' 'Enabled'), (If_ 'Wi-Fi 2' 'Disabled' 'Disabled')))
ok ($u.Count -eq 1 -and $u[0].InterfaceAlias -eq 'Ethernet 4') 'forwarding on a LAN interface makes it untrusted' ($u.InterfaceAlias -join ',')
$u = @(Get-UntrustedInterfaces @((If_ 'Wi-Fi 2' 'Enabled' 'Disabled')))
ok ($u.Count -eq 1) 'weak host receive on a LAN interface makes it untrusted'
$u = @(Get-UntrustedInterfaces @((If_ 'Tailscale' 'Enabled' 'Enabled'), (If_ 'Loopback Pseudo-Interface 1' 'Enabled' 'Enabled')))
ok ($u.Count -eq 0) "Tailscale's own adapter and loopback do not count"

# --- app-package and service scoping (first real run: ~30 Store-app rules) --
ok (-not (Test-ReachesSshd 'Any' 'Any' 'Any' 'S-1-15-2-1234567890-1-2-3-4-5-6')) 'a Store-app rule (package SID, any port) cannot reach sshd'
ok (-not (Test-ReachesSshd 'Any' 'Any' 'Any' 'S-1-15-2-1')) 'ALL APPLICATION PACKAGES does not cover unpackaged sshd'
ok (Test-ReachesSshd 'Any' 'Any' 'Any' '') 'empty package = no package scoping'
ok (-not (Test-ReachesSshd 'TCP' '22' 'Any' 'Any' 'Dnscache')) 'a rule for another service does not reach sshd'
ok (Test-ReachesSshd 'TCP' '22' 'Any' 'Any' 'sshd') 'a rule for the sshd service does'
ok (Test-ReachesSshd 'TCP' '22' 'Any' 'Any' '*') "'*' (every service) includes sshd"
ok (Test-PackageScoped 'S-1-15-2-99') 'package SID is scoped'
ok (-not (Test-PackageScoped 'Any') -and -not (Test-PackageScoped '')) 'Any / empty is not scoped'

# --- Tailscale IPv6 -----------------------------------------------------------
foreach ($in in @('fd7a:115c:a1e0::1234', 'fd7a:115c:a1e0:ab12::/64', 'FD7A:115C:A1E0::1', 'fd7a:115c:a1e0::/48',
                  'fd7a:115c:a1e0::1-fd7a:115c:a1e0::ff')) {
    ok (Test-InTailnet6 $in) "IPv6 inside the tailnet: $in"
}
foreach ($out in @('fd7a:115c:a1e1::1', 'fd7a:115c:a1e0::/40', 'fe80::1', '::1', '2001:db8::1', 'Any', '100.64.0.10',
                   'fd7a:115c:a1e0::1-fd7b::1', 'fd7a:115c:a1e0::/129', 'garbage:')) {
    ok (-not (Test-InTailnet6 $out)) "IPv6 outside the tailnet: '$out'"
}
ok (Test-AllInRange @('fd7a:115c:a1e0::5') $R) "Tailscale-In's IPv6 local address counts as tailnet"
ok (Test-AllInRange @('100.64.0.10', 'fd7a:115c:a1e0::5') $R) 'mixed v4/v6 tailnet addresses'
ok (-not (Test-AllInRange @('fd7a:115c:a1e0::5', 'fe80::1') $R)) 'one non-tailnet IPv6 address makes it open'

# --- staged keys -------------------------------------------------------------
$k = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA user@example-a'
$kf = 'from="100.64.0.20" ' + $k
$r = Get-KeyLines ($kf + "`r`n")
ok ($r.Keys.Count -eq 1 -and $r.Keys[0] -eq $kf -and -not $r.Errors.Count) 'from= pinned key accepted, CRLF stripped' ($r.Keys -join '|')
$r = Get-KeyLines ("# Dell`n`n" + $k + "`n")
ok ($r.Keys.Count -eq 1 -and -not $r.Errors.Count) 'comments and blank lines skipped'
$r = Get-KeyLines ('command="whoami" ' + $k)
ok ($r.Keys.Count -eq 0 -and $r.Errors.Count -eq 1) 'command= option refused (ssh-keygen -lf accepts it, so the script must)'
$r = Get-KeyLines ('no-pty ' + $k)
ok ($r.Keys.Count -eq 0 -and $r.Errors.Count -eq 1) 'other options refused'
$r = Get-KeyLines ('from="100.64.0.20 , x" ' + $k)
ok ($r.Keys.Count -eq 0) 'from= with spaces refused'
$r = Get-KeyLines "-----BEGIN OPENSSH PRIVATE KEY-----`nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU=`n-----END OPENSSH PRIVATE KEY-----`n"
ok ($r.Keys.Count -eq 0 -and $r.Errors[0] -match 'PRIVATE key') 'a private key is refused outright' ($r.Errors -join '|')
$r = Get-KeyLines ($k + "`n" + 'garbage line')
ok ($r.Keys.Count -eq 1 -and $r.Errors.Count -eq 1) 'a bad line is reported, not silently dropped'
$r = Get-KeyLines ('SSH-ED25519 ' + ($k -split ' ')[1])
ok ($r.Keys.Count -eq 0) 'key type is case-sensitive'
$r = Get-KeyLines ('ssh-ed25519 AAAA!!!notbase64 x')
ok ($r.Keys.Count -eq 0) 'non-base64 blob refused'
ok ((Get-KeyBlob $kf) -eq ($k -split ' ')[1]) 'blob read past from='
ok ((Get-KeyBlob $k) -eq ($k -split ' ')[1]) 'blob without options'

$g = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB admin@example-b'
$m = @(Merge-KeyLines @($g, $k) @($kf))
ok ($m.Count -eq 2 -and $m[0] -eq $g -and $m[1] -eq $kf) 're-staging a key replaces its line in place (adds from=)' ($m -join ' | ')
$m = @(Merge-KeyLines @() @($kf))
ok ($m.Count -eq 1) 'first key into an empty file'
$m = @(Merge-KeyLines @($g) @())
ok ($m.Count -eq 1 -and $m[0] -eq $g) 'nothing staged keeps existing keys'
$m = @(Merge-KeyLines @() @())
ok ($m.Count -eq 0) 'nothing at all -> no keys'

# --- sshd_config managed block ---------------------------------------------
$default = "# This is the sshd server system-wide configuration file.`r`n#Port 22`r`n#PubkeyAuthentication yes`r`n" +
           "#PasswordAuthentication yes`r`nAuthorizedKeysFile`t.ssh/authorized_keys`r`nSubsystem`tsftp`tsftp-server.exe`r`n`r`n" +
           "Match Group administrators`r`n       AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys`r`n"
$once = Set-ManagedBlock $default
$twice = Set-ManagedBlock $once
ok (Test-ManagedBlockFirst $once) 'block is first'
ok ($twice -ceq $once) 'applying it again changes nothing (idempotent)'
ok (([regex]::Matches($twice, [regex]::Escape($BlockBegin))).Count -eq 1) 'exactly one block after two runs'
ok ($once.EndsWith($default)) 'the original file follows untouched'
ok (-not ($once -replace "`r`n", '').Contains("`n")) 'CRLF file stays CRLF'
$lines = $once -split "`r`n"
$pa = [array]::IndexOf($lines, 'PasswordAuthentication no'); $mg = [array]::IndexOf($lines, 'Match Group administrators')
ok ($pa -ge 0 -and $pa -lt $mg) 'key-only settings come before the Match block' "$pa vs $mg"
$lf = Set-ManagedBlock ($default -replace "`r`n", "`n")
ok (-not $lf.Contains("`r")) 'LF file stays LF'
$moved = Set-ManagedBlock ("Port 22`r`n" + ($once -replace '^(?s).*?# <<< WhizdomLift\r\n', '') + ($BlockBegin + "`r`nPasswordAuthentication yes`r`n" + $BlockEnd + "`r`n"))
ok ((Test-ManagedBlockFirst $moved) -and -not $moved.Contains("`r`nPasswordAuthentication yes") -and $moved.Contains("`r`n#PasswordAuthentication yes")) 'a stale block lower down is removed (the stock commented line stays) and the fresh one put first'
ok (-not (Test-ManagedBlockFirst $default)) 'the stock file has no block'
foreach ($line in $BlockBody) { ok ($once.Contains($line + "`r`n")) "block carries: $line" }

# --- LAN peer (owner approved SSH over the LAN, 11 Dec) --------------------
# 192.0.2.10 = the peer, 192.0.2.20 = this machine on that link, 198.51.100.7 = someone else (documentation values)
$P = '192.0.2.10'; $L = '192.0.2.20'; $X = '198.51.100.7'
$TR = '100.64.0.0/10'     # not $R: PowerShell names are case-insensitive and $r holds a key result by now
ok ((Split-AddressList '192.0.2.10, 192.0.2.11').Count -eq 2) 'address list split on comma + space'
ok ((Split-AddressList '192.0.2.10 192.0.2.11').Count -eq 2) 'address list split on space'
ok ((Split-AddressList '').Count -eq 0) 'empty list'
ok (@(Split-AddressList $P).Count -eq 1 -and @(Split-AddressList $P)[0] -eq $P) 'one address'
foreach ($one in @($P, "$P/32", "$P/255.255.255.255", "$P-$P", " $P ")) {
    ok ((Get-SingleHostIPv4 $one) -eq $P) "single host: '$one'"
}
foreach ($many in @('192.0.2.0/24', '192.0.2.10/31', "$P-192.0.2.11", 'Any', 'LocalSubnet', '', '*', 'fd7a:115c:a1e0::1',
                    '192.0.2.256', '192.0.2', '0.0.0.0/0', '192.0.2.11-192.0.2.10')) {
    ok ($null -eq (Get-SingleHostIPv4 $many)) "not a single host: '$many'"
}
foreach ($c in @('192.0.2.10', '0.0.0.0', '255.255.255.255', '10.0.0.1')) { ok (Test-CanonicalIPv4 $c) "canonical: $c" }
foreach ($c in @('192.0.002.10', '192.0.2.010', '010.0.2.10', '192.0.2', ' 192.0.2.10', '192.0.2.10/32', '192.0.2.256', 'Any', '')) {
    ok (-not (Test-CanonicalIPv4 $c)) "not canonical: '$c'"
}
ok (@(Get-LanPeerProblems @($P) $TR).Count -eq 0) 'a plain LAN address is a fine peer'
ok (@(Get-LanPeerProblems @($P, $X) $TR).Count -eq 0) 'two plain peers'
foreach ($badPeer in @('100.64.0.5', '0.0.0.0', '255.255.255.255', '127.0.0.1', '224.0.0.1', '240.0.0.1', '192.0.2.0/24',
                       "$P/32", 'Any', '', 'garbage', "$P-$P", '192.0.2.010', '192.000.2.10')) {
    ok (@(Get-LanPeerProblems @($badPeer) $TR).Count -eq 1) "refused as -LanPeer: '$badPeer'" ((Get-LanPeerProblems @($badPeer) $TR) -join '|')
}

# which interface Windows reaches the peer through (two networks reuse one subnet here)
$E = 'Ethernet 4'; $W = 'Wi-Fi 2'
function Rt([string] $prefix, [string] $alias, [long] $metric) { [pscustomobject] @{ DestinationPrefix = $prefix; InterfaceAlias = $alias; Metric = $metric } }
$routes = @((Rt '0.0.0.0/0' $W 75), (Rt '0.0.0.0/0' $E 291), (Rt '192.0.2.0/24' $E 291), (Rt '192.0.2.0/24' $W 306),
            (Rt '192.0.2.20/32' $E 291), (Rt '100.64.0.0/10' 'Tailscale' 5), (Rt '::/0' $W 1))
ok ((Select-RouteInterface $P $routes) -eq $E) 'same /24 on both legs: the lower metric (Ethernet) wins'
ok ((Select-RouteInterface '203.0.113.9' $routes) -eq $W) 'internet goes by the default route with the lowest metric'
ok ((Select-RouteInterface '100.64.0.5' $routes) -eq 'Tailscale') 'tailnet address goes to Tailscale'
$r2 = @((Rt '192.0.2.0/24' $E 320), (Rt '192.0.2.0/24' $W 306))
ok ((Select-RouteInterface $P $r2) -eq $W) 'if the Wi-Fi metric is lower, the Wi-Fi leg wins (and the preflight refuses -LanLocal on Ethernet)'
$r3 = @((Rt '192.0.2.0/24' $E 300), (Rt '192.0.2.0/24' $W 300))
ok ($null -eq (Select-RouteInterface $P $r3)) 'two interfaces tie -> no answer'
$r4 = @((Rt '192.0.2.0/24' $E 300), (Rt '192.0.2.0/24' $E 300))
ok ((Select-RouteInterface $P $r4) -eq $E) 'duplicate routes on one interface are not a tie'
$r5 = $routes + @((Rt '192.0.2.0/24' 'Tailscale' 5))
ok ((Select-RouteInterface $P $r5) -eq 'Tailscale') 'a subnet route accepted from the tailnet would win (the preflight then refuses)'
$r6 = $routes + @((Rt '192.0.2.10/32' $W 306))
ok ((Select-RouteInterface $P $r6) -eq $W) 'a host route beats the /24'
ok ($null -eq (Select-RouteInterface $P @())) 'no routes -> no answer'
ok ($null -eq (Select-RouteInterface $P @((Rt '198.51.100.0/24' $E 1)))) 'no covering route -> no answer'

# the record kept in the managed rule's description
$rec = Format-LanRecord @($P) @($L) @($E)
ok ($rec -eq '[peer=192.0.2.10;local=192.0.2.20;interface=Ethernet 4]') 'record format' $rec
$back = Read-LanRecord ("Managed by scripts/setup_ssh_tailscale.ps1 (-LanPeer/-LanLocal) $rec Remove with: ...")
ok ($back -and @($back.Peers).Count -eq 1 -and $back.Peers[0] -eq $P -and $back.Locals[0] -eq $L -and $back.Aliases[0] -eq $E) 'record read back from inside the description'
$back2 = Read-LanRecord (Format-LanRecord @($P, $X) @($L) @($E))
ok (@($back2.Peers).Count -eq 2) 'record with two peers'
ok ($null -eq (Read-LanRecord 'Managed by somebody else')) 'no record -> $null'
ok ($null -eq (Read-LanRecord '')) 'empty description -> $null'
ok (Test-SameSet @($P, $X) @($X, $P)) 'same set, other order'
ok (Test-SameSet @('ethernet 4') @($E)) 'interface names compare case-insensitively'
ok (-not (Test-SameSet @($P) @($P, $X))) 'subset is not the same set'
ok (-not (Test-SameSet @() @())) 'empty sets are not "the same"'

# rule verdicts: only the managed rule, by name, exactly as asked for or as recorded
function Ifa([string] $ip, [string] $alias, [int] $len) { [pscustomobject] @{ IPAddress = $ip; InterfaceAlias = $alias; PrefixLength = $len } }
$ifs = @((Ifa $L $E 24), (Ifa '192.0.2.30' $W 24), (Ifa '100.64.0.10' 'Tailscale' 32))
function Ctx($peers, $locals, $aliases, $ruleAliases, [string] $desc, $addrs = $ifs) {
    @{ Peers = @($peers); Locals = @($locals); Aliases = @($aliases); RuleAliases = @($ruleAliases); Description = $desc; IfAddrs = @($addrs) }
}
$setup = Ctx @($P) @($L) @($E) @($E) $rec          # the setup run: asked for now, and recorded
$chk = Ctx @() @() @() @($E) $rec                # -Check without -LanPeer: the record decides
$G = '{2B88BD6C-0000-0000-0000-000000000000}'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @('100.64.0.0/255.192.0.0') @('Any') $TR 0) -eq 'tailnet-remote') 'stock rule narrowed to the tailnet'
ok ((Get-RuleVerdict $G @('Any') @('100.64.0.10') $TR 0) -eq 'tailscale-local') 'Tailscale-In: only to the Tailscale address'
ok ((Get-RuleVerdict $G @('Any') @('100.64.0.10') $TR 1) -eq 'open') 'Tailscale-In with a weak/forwarding interface is not trusted'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @('Any') @('Any') $TR 0) -eq 'open') 'stock rule wide open'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 $setup) -eq 'lan-peer') 'LAN rule exactly as asked for'
ok ((Get-LanRuleProblem @($P) @($L) $setup) -eq '') 'no problem reported for it'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 $chk) -eq 'lan-peer') '-Check without -LanPeer: the record matches'
ok ((Get-RuleVerdict $LanRuleName @("$P/255.255.255.255") @("$L/255.255.255.255") $TR 0 $setup) -eq 'lan-peer') 'as the firewall may print it (/255.255.255.255)'
$two = Ctx @($P, '192.0.2.11') @($L) @($E) @($E) (Format-LanRecord @($P, '192.0.2.11') @($L) @($E))
ok ((Get-RuleVerdict $LanRuleName @('192.0.2.11', $P) @($L) $TR 0 $two) -eq 'lan-peer') 'two peers, both asked for'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @() @() @() @($E) '')) -eq 'open') 'hand-made rule with no record, checked without -LanPeer'
ok ((Get-LanRuleProblem @($P) @($L) (Ctx @() @() @() @($E) '')) -match 'no record') '...and it says why'
ok ((Get-RuleVerdict $LanRuleName @($P, '192.0.2.50') @($L) $TR 0 $chk) -eq 'open') 'widened by hand: one more host on the segment (review finding)'
ok ((Get-RuleVerdict $LanRuleName @('203.0.113.50') @($L) $TR 0 $chk) -eq 'open') 'widened by hand: a public host'
$forged = Ctx @() @() @() @($E) (Format-LanRecord @('203.0.113.50') @($L) @($E))
ok ((Get-RuleVerdict $LanRuleName @('203.0.113.50') @($L) $TR 0 $forged) -eq 'open') 'record edited to match: a peer off the link is still refused'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L, '192.0.2.30') $TR 0 $chk) -eq 'open') 'widened by hand: the Wi-Fi address added as local'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @() @() @() @('Any') $rec)) -eq 'open') 'interface binding removed (Any)'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @() @() @() @() $rec)) -eq 'open') 'interface binding unreadable'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @() @() @() @($E, $W) $rec)) -eq 'open') 'bound to the Wi-Fi as well'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @() @() @() @($W) $rec)) -eq 'open') 'bound to the Wi-Fi instead'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @($P) @($L) @($E) @($E) $rec @((Ifa '192.0.2.30' $W 24)))) -eq 'open') 'the local address is no longer on this machine'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 (Ctx @($P) @($L) @($E) @($E) $rec @((Ifa $L $W 24)))) -eq 'open') 'the local address moved to another interface'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 1 $setup) -eq 'open') 'a weak-host/forwarding interface: a LAN address is not trusted'
ok ((Get-RuleVerdict $LanRuleName @($X) @($L) $TR 0 $setup) -eq 'open') 'admits someone not asked for'
ok ((Get-RuleVerdict $LanRuleName @($P) @($X) $TR 0 $setup) -eq 'open') 'scoped to a local address not asked for'
ok ((Get-RuleVerdict $LanRuleName @('Any') @($L) $TR 0 $setup) -eq 'open') 'from Any'
ok ((Get-RuleVerdict $LanRuleName @('192.0.2.0/24') @($L) $TR 0 $setup) -eq 'open') 'from a whole subnet'
ok ((Get-RuleVerdict $LanRuleName @('LocalSubnet') @($L) $TR 0 $setup) -eq 'open') 'from LocalSubnet'
ok ((Get-RuleVerdict $LanRuleName @($P) @('Any') $TR 0 $setup) -eq 'open') 'to any local address'
ok ((Get-RuleVerdict $LanRuleName @() @($L) $TR 0 $setup) -eq 'open') 'no remote address'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 $null) -eq 'open') 'no LAN context at all'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @($P) @($L) $TR 0 $setup) -eq 'open') 'the same scope in ANOTHER rule is not accepted (only the managed rule, by name)'
ok ((Get-RuleVerdict $LanRuleName.ToLowerInvariant() @($P) @($L) $TR 0 $setup) -eq 'open') 'a look-alike name in other case is not the managed rule'
$multi = Ctx @($P) @($L, '192.0.2.30') @($E, $W) @($E, $W) (Format-LanRecord @($P) @($L, '192.0.2.30') @($E, $W))
ok ((Get-RuleVerdict $LanRuleName @($P) @($L, '192.0.2.30') $TR 0 $multi) -eq 'open') 'both legs as local addresses, even when asked for and recorded (review round 2, 3a)'
ok ((Get-LanRuleProblem @($P) @($L, '192.0.2.30') $multi) -match 'one of each') '...and it says why'

# overlapping subnets, ARP legs, sshd from= patterns (review round 2)
ok (Test-PrefixOverlap '192.0.2.20/24' '192.0.2.30/24') 'same /24 on two legs overlaps'
ok (Test-PrefixOverlap '192.0.2.20/30' '192.0.2.0/24') 'a /30 inside the /24 overlaps'
ok (-not (Test-PrefixOverlap '192.0.2.21/30' '192.0.2.25/30')) 'neighbouring /30s do not overlap'
ok (-not (Test-PrefixOverlap '192.0.2.20/24' '198.51.100.7/24')) 'different networks do not overlap'
ok (-not (Test-PrefixOverlap '169.254.10.1/16' '192.0.2.20/24')) 'link-local on an idle card does not overlap'
ok (-not (Test-PrefixOverlap 'garbage' '192.0.2.20/24')) 'unparsable -> no overlap claimed'
function Nb([string] $alias, [string] $mac, [string] $state) { [pscustomobject] @{ InterfaceAlias = $alias; LinkLayerAddress = $mac; State = $state } }
$legs = @(Get-NeighborLegs @((Nb $E 'D0-00-00-00-00-01' 'Reachable'), (Nb $W '00-00-00-00-00-00' 'Unreachable')))
ok ($legs.Count -eq 1 -and $legs[0] -eq $E) 'peer resolves on the Ethernet only (the Wi-Fi lookup failed)' ($legs -join ',')
$legs = @(Get-NeighborLegs @((Nb $E 'D0-00-00-00-00-01' 'Stale'), (Nb $W '1C-00-00-00-00-02' 'Reachable')))
ok ($legs.Count -eq 2) 'two devices hold the address on two legs -> both listed'
ok (@(Get-NeighborLegs @((Nb $E '' 'Incomplete'))).Count -eq 0) 'incomplete lookup is not a leg'
ok (@(Get-NeighborLegs @((Nb $E '00-00-00-00-00-00' 'Reachable'))).Count -eq 0) 'all-zero MAC is not a leg'
ok (@(Get-NeighborLegs @()).Count -eq 0) 'no neighbour entries'
foreach ($c in @(@('192.0.2.10', $true), @('100.64.0.20,192.0.2.10', $true), @('192.0.2.0/24', $true), @('192.0.2.*', $true),
                 @('192.0.2.1?', $true), @('100.64.0.20', $false), @('192.0.2.0/24,!192.0.2.10', $false), @('!192.0.2.10,192.0.2.0/24', $false),
                 @('198.51.100.0/24', $false), @('', $false))) {
    ok ((Test-FromAdmits $c[0] $P) -eq $c[1]) "from=`"$($c[0])`" admits $P : $($c[1])"
}
# review round 3: a cache line is not an answer; malformed from= lists admit nobody
$stale = @((Nb $E 'D0-00-00-00-00-01' 'Stale'), (Nb $W '1C-00-00-00-00-02' 'Probe'), (Nb 'Ethernet 9' 'D0-00-00-00-00-03' 'Delay'))
ok (@(Get-NeighborLegs $stale -Confirmed).Count -eq 0) 'Stale / Probe / Delay are not confirmed answers'
ok (@(Get-NeighborLegs $stale).Count -eq 3) '...but they are listed as legs for the warning'
$conf = @(Get-NeighborLegs @((Nb $E 'D0-00-00-00-00-01' 'Reachable'), (Nb $W '1C-00-00-00-00-02' 'Stale')) -Confirmed)
ok ($conf.Count -eq 1 -and $conf[0] -eq $E) 'Reachable is a confirmed answer, the Stale leg is not' ($conf -join ',')
ok (@(Get-NeighborLegs @((Nb $E 'D0-00-00-00-00-01' 'Permanent')) -Confirmed).Count -eq 1) 'a static (Permanent) entry counts'
foreach ($c in @('192.0.2.10/24', '100.64.0.20,', ',192.0.2.10', '100.64.0.20,,192.0.2.10', '192.0.2.[1]0', '192.0.2.10/33')) {
    ok (-not (Test-FromAdmits $c $P)) "malformed from=`"$c`" admits nobody (sshd refuses the key)"
}
ok (Test-FromAdmits '192.0.2.8/29' $P) 'a CIDR without host bits still admits'
$r = Get-KeyLines ('from="100.64.0.20,192.0.2.10" ' + $k)
ok ($r.Keys.Count -eq 1 -and -not $r.Errors.Count) 'from= with the tailnet AND the LAN address accepted'
$m = @(Merge-KeyLines @($kf) @('from="100.64.0.20,192.0.2.10" ' + $k))
ok ($m.Count -eq 1 -and $m[0].StartsWith('from="100.64.0.20,192.0.2.10"')) 're-staging the peer key with its LAN address replaces the old from= line' ($m -join ' | ')

Write-Host ''
Write-Host ("{0} checks, {1} failure(s)" -f $script:count, $script:fails)
if ($script:fails) { exit 1 } else { exit 0 }
