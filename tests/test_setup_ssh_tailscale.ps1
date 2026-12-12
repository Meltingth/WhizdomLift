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

# --- review round 4 --------------------------------------------------------
# from= exactly as sshd reads it (OpenSSH match.c / addrmatch.c): elements are not trimmed, only * and ? are
# wildcards, and an invalid network (mask too long for its family, host bits set) invalidates the whole list
foreach ($c in @(
        @('192.0.2.10,192.0.2.0/100', $false, 'an IPv4 mask over 32 (up to 128) invalidates the list'),
        @('fd7a:115c:a1e0::1/48,192.0.2.10', $false, 'IPv6 host bits set invalidate the list'),
        @('fd7a:115c:a1e0::/48,192.0.2.10', $true, 'a valid IPv6 network keeps the list valid (it never matches an IPv4 client)'),
        @('fd7a:115c:a1e0::/48', $false, '...and alone it admits no IPv4 client'),
        @('192.0.2.1`0', $false, 'a backquote is a plain character, not an escape'),
        @('192.0.2.10,foo[1]', $false, 'an element outside the modelled forms (a name) is not trusted: "not known to accept" (round 5)'),
        @('192.0.2.1[0]', $false, '...and they are not a character class'),
        @('192.0.2.10,192.0.2.0/200', $true, 'a mask over 128 makes the element plain text, not an error'),
        @('192.0.2.10,192.0.2/24', $false, 'a short-form address (Windows getaddrinfo reads it its own way) is not known'),
        @('192.0.2.10,192.0.2.010/32', $false, 'a zero-padded address (Windows reads it as octal) is not known'),
        @('192.0.2.10/abc', $false, 'an unparsable mask makes plain text: no match'),
        @('192.0.2.10,192.0.2.0/abc', $true, '...and does not invalidate the list'),
        @('192.0.2.*,!192.0.2.1?', $false, 'a negated wildcard refuses'),
        @('192.0.2.10/32', $true, 'a /32 network admits its one host'),
        @('0.0.0.0/0', $true, '/0 admits every IPv4 client'),
        @('*', $true, 'a bare * admits everyone'),
        @('!', $false, 'a lone ! is an empty element'))) {
    ok ((Test-FromAdmits $c[0] $P) -eq $c[1]) "from=`"$($c[0])`": $($c[2])"
}
# review round 5: only forms modelled exactly on OpenSSH 7.7 and 9.5 count as "admits"
$fullwidth24 = [string] [char] 0xFF12 + [char] 0xFF14
$thaiOne = [string] [char] 0x0E51
foreach ($c in @(
        @('192.0.2.0/024', $true, 'a zero-padded mask is read as a number (strtoul): /024 = /24'),
        @('192.0.2.10,192.0.2.0/024', $true, '...also after another element'),
        @('192.0.2.10/032', $true, '/032 = /32'),
        @('192.0.2.10,192.0.2.0/0000000000000024', $true, 'a long run of leading zeros is still /24'),
        @('192.0.2.10,192.0.2.10/+24', $false, 'a signed mask: 7.7 (this Gateway) reads +24 and voids the list, 9.5 reads text - not known'),
        @('192.0.2.0/+24', $false, '...either way it is not known to admit'),
        @('192.0.2.10,0xc0.0.2.10/24', $false, 'a hex address (Windows reads it) is not known'),
        @('192.0.2.10,3221225994', $false, 'a single-number address (Windows reads it) is not known'),
        @('192.0.2.10,x\', $false, 'a backslash is not known (staging refuses it anyway)'),
        @("192.0.2.10,192.0.2.0/$fullwidth24", $true, 'non-ASCII digits in a mask are plain text, as in sshd (strtoul reads none) - and do not throw'),
        @("192.0.2.1$thaiOne", $false, 'a Thai digit in the address is not known - and does not throw'),
        @('192.0.2.1', $false, 'a whole-address pattern must match whole (no prefix match)'),
        @('2.10', $false, '...and no suffix match'),
        @('192.0.2.10*', $true, 'a * matches the empty run'),
        @('fd7a:115c:a1e0:8000::/48,192.0.2.10', $false, 'IPv6 host bit right after the mask voids the list'),
        @('fd7a:115c:a1e0::/47,192.0.2.10', $true, 'IPv6 /47 with its last network bit set is still a valid network'),
        @('192.0.2.*/24,192.0.2.10', $true, 'a wildcard with a mask is plain text: valid list, no match'),
        @('192.0.2.10,192.0.2.0/24x', $true, 'a mask with trailing text is plain text in every version'))) {
    ok ((Test-FromAdmits $c[0] $P) -eq $c[1]) "from=`"$($c[0])`": $($c[2])"
}
ok (@((Get-KeyLines ('from="192.0.2.10,x\" ' + $k)).Errors).Count -eq 1) 'staging refuses a from= holding a backslash (sshd would drop the whole line)'
ok (@((Get-KeyLines ('from="192.0.2.10" ' + $k)).Keys).Count -eq 1) '...a plain from= still stages'

# who may drop a cached neighbour entry
ok (Test-FlushNeighbor $false $true $false) 'the elevated setup drops the cached entry of the peer'
ok (-not (Test-FlushNeighbor $true $true $false)) '-Check never does, even elevated'
ok (-not (Test-FlushNeighbor $false $false $false)) 'an unelevated setup does not (it is refused later)'
ok (-not (Test-FlushNeighbor $false $true $true)) 'nor a setup inside an SSH session (refused later with "nothing was changed")'
ok (@($NeighborFlushStates).Count -eq 6 -and $NeighborFlushStates -notcontains 'Permanent') 'every dynamic neighbour state, never Permanent'

# Confirm-LanLeg against a simulated neighbour cache: the cmdlets it calls are replaced by functions of the
# same name (from here to the end of the file). $L sits on $E, 192.0.2.30 on $W; the peer's cable is in $script:peerLeg.
$WL = '192.0.2.30'
$ifIndexOf = @{ 'Ethernet 4' = 3; 'Wi-Fi 2' = 7; 'Ethernet 9' = 11 }
function Remove-NetNeighbor {
    # like the real one: exact -InterfaceIndex; no -State = every state, Permanent included
    [CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
    param($IPAddress, $InterfaceIndex, $InterfaceAlias, $State, [switch] $PassThru)
    $states = if ($PSBoundParameters.ContainsKey('State')) { @($State | ForEach-Object { [string] $_ }) } else { @('Unreachable', 'Incomplete', 'Probe', 'Delay', 'Stale', 'Reachable', 'Permanent') }
    $script:log += [pscustomobject] @{ Cmd = 'remove'; IP = [string] $IPAddress; Index = $InterfaceIndex; ByAlias = $PSBoundParameters.ContainsKey('InterfaceAlias'); State = $states
                                       NoPrompt = ($PSBoundParameters.ContainsKey('Confirm') -and -not $PSBoundParameters['Confirm']) }
    if ($script:removeMode -eq 'throw') { throw 'Access is denied.' }
    if ($script:removeMode -eq 'error') { Write-Error -Message 'Access is denied.' -Category PermissionDenied; return }
    $hit = @($script:nb | Where-Object { (NbIp $_) -eq [string] $IPAddress -and $ifIndexOf[[string] $_.InterfaceAlias] -eq $InterfaceIndex -and $states -contains [string] $_.State })
    if (-not $hit.Count) { Write-Error -Message 'No matching MSFT_NetNeighbor objects found' -Category ObjectNotFound; return }
    $script:nb = @($script:nb | Where-Object { $hit -notcontains $_ })
    if ($PassThru) { $hit }
}
function Invoke-Native([string] $exe, [string[]] $arguments) {
    $script:log += [pscustomobject] @{ Cmd = 'ping'; Args = ($arguments -join ' ') }
    $src = $arguments[[array]::IndexOf($arguments, '-S') + 1]; $dst = $arguments[-1]
    $srcLeg = if ($src -eq $L) { $E } elseif ($src -eq $WL) { $W } else { '' }
    if ($script:peerUp -and $script:upPeers -contains $dst -and $srcLeg -eq $script:peerLeg) {   # a fresh ARP answer from that peer only
        $fresh = Nb $srcLeg 'D0-00-00-00-00-01' 'Reachable'; $fresh | Add-Member IPAddress $dst
        $script:nb = @(@($script:nb | Where-Object { -not ((NbIp $_) -eq $dst -and [string] $_.InterfaceAlias -eq $srcLeg) }) + @($fresh))
    }
    return @{ Code = 0; Out = '' }
}
function NbIp($n) { if ($n.PSObject.Properties['IPAddress']) { [string] $n.IPAddress } else { $P } }   # entries without one are the peer's
function Get-NetNeighbor { [CmdletBinding()] param($IPAddress, $AddressFamily) $script:polls++; return @($script:nb | Where-Object { (NbIp $_) -eq [string] $IPAddress }) }
function Start-Sleep {
    param([int] $Milliseconds)
    $script:sleeps++; $script:slept += $Milliseconds
    if ($script:revalidateAfter -gt 0 -and $script:sleeps -eq $script:revalidateAfter) {   # Windows re-checks a Stale line by itself
        $script:nb = @($script:nb | ForEach-Object { if ($_.State -eq 'Stale') { Nb $_.InterfaceAlias $_.LinkLayerAddress 'Reachable' } else { $_ } })
    }
}
function Reset-Net($entries, [bool] $up = $true, [string] $leg = $E, [int] $revalidateAfter = 0, [string] $removeMode = 'normal', $upPeers = @($P, '192.0.2.11')) {
    $script:nb = @($entries); $script:peerUp = $up; $script:peerLeg = $leg; $script:revalidateAfter = $revalidateAfter; $script:upPeers = @($upPeers)
    $script:removeMode = $removeMode; $script:log = @(); $script:sleeps = 0; $script:polls = 0; $script:slept = 0
}
function Leg([string] $alias = $E, [string] $local = $L, [switch] $Flush) { Confirm-LanLeg -PeerIp $P -Alias $alias -IfIndex $ifIndexOf[$alias] -LocalIp $local -Flush:$Flush -Polls 6 -WaitMs 0 }
$macE = 'D0-00-00-00-00-01'; $macW = '1C-00-00-00-00-02'

Reset-Net @((Nb $E $macE 'Stale'))
$res = Leg -Flush
ok ($res.Problem -eq '') 'setup, peer up: a fresh answer on the -LanLocal interface' $res.Problem
$rm = @($script:log | Where-Object { $_.Cmd -eq 'remove' })
ok ($rm.Count -eq 1 -and $rm[0].IP -eq $P -and $rm[0].Index -eq 3 -and -not $rm[0].ByAlias) 'the setup drops the peer entry on the -LanLocal interface only, chosen by index (an alias is a wildcard there)'
ok ($rm.Count -eq 1 -and $rm[0].NoPrompt) '...without a confirmation prompt (-Confirm:$false; Remove-NetNeighbor is ConfirmImpact High)'
ok ($rm.Count -eq 1 -and -not (Compare-Object @($rm[0].State) $NeighborFlushStates)) '...in every dynamic state and never Permanent'
$pg = @($script:log | Where-Object { $_.Cmd -eq 'ping' })
ok ($pg.Count -eq 1 -and $pg[0].Args -eq "-n 1 -w 1000 -S $L $P") 'one echo from -LanLocal to the peer' (@($pg | ForEach-Object { $_.Args }) -join ' | ')
ok (@($script:log | ForEach-Object { $_.Cmd }) -join ',' -eq 'remove,ping') 'the entry is dropped BEFORE the ping'

Reset-Net @((Nb $E $macE 'Reachable')) -up $false
$res = Leg -Flush
ok ($res.Problem -match 'did not answer ARP') 'setup, peer gone: an old Reachable cache line no longer passes (review round 3, D1)' $res.Problem
ok ($script:polls -ge 6 -and $script:sleeps -eq 6) '...after polling for the whole wait' "polls $($script:polls) sleeps $($script:sleeps)"

Reset-Net @((Nb $E $macE 'Reachable')) -up $false
$res = Leg
ok ($res.Problem -eq '' -and -not @($script:log | Where-Object { $_.Cmd -eq 'remove' }).Count) '-Check drops nothing and accepts a Reachable entry (fresh by definition)'
Reset-Net @((Nb $E $macE 'Stale')) -up $false -revalidateAfter 3
$res = Leg
ok ($res.Problem -eq '' -and $script:sleeps -eq 3) '-Check waits for a Stale entry to be confirmed' "sleeps $($script:sleeps) $($res.Problem)"
Reset-Net @((Nb $E $macE 'Stale')) -up $false
$res = Leg
ok ($res.Problem -match 'did not answer ARP' -and $res.Problem -notmatch 'resolves on') 'a Stale entry alone is not an answer (and it is on the -LanLocal leg: one cause)'
Reset-Net @((Nb $E $macE 'Permanent')) -up $false
$res = Leg -Flush
ok ($res.Problem -eq '' -and @($script:nb | Where-Object { $_.State -eq 'Permanent' }).Count -eq 1) "a static entry (the owner's pin) survives the flush and counts"
Reset-Net @((Nb $W $macW 'Reachable'), (Nb $E $macE 'Stale')) -up $false -revalidateAfter 3
$res = Leg
ok ($res.Problem -eq '' -and $script:sleeps -eq 3) '-Check keeps waiting for the -LanLocal leg even when another leg is already confirmed (round 5)' "sleeps $($script:sleeps) $($res.Problem)"
Reset-Net @() -up $false
$res = Confirm-LanLeg -PeerIp $P -Alias $E -IfIndex 3 -LocalIp $L
ok ($res.Problem -match 'within 10 s' -and $script:slept -eq 10000 -and $script:polls -ge 20) 'by default it waits 10 s in 20 polls before refusing' "slept $($script:slept) polls $($script:polls)"

# the two ways the answer can come from the wrong leg (review round 4, D2): never advise switching -LanLocal
Reset-Net @((Nb $W $macW 'Reachable')) -up $false -leg $E
$res = Leg -Flush
ok ($res.Problem -match "resolves on 'Wi-Fi 2'" -and $res.Problem -match "link on 'Ethernet 4' is down" -and $res.Problem -match 'not this machine''s address on the cable') 'correct -LanLocal, link down, a stranger holds the address on the other network: both causes named' $res.Problem
ok ($res.Problem -match 'do not switch -LanLocal' -and $res.Problem -notmatch 'check -LanLocal$') '...and it says not to switch -LanLocal'
ok ($res.Problem -match "if it is 'Wi-Fi 2', run again with that interface's address" -and $res.Problem -match "if it is 'Ethernet 4', wait for the link") '...each instruction names the right interface (round 5)'
ok (@($res.Legs) -contains $W) '...and lists the other leg'
Reset-Net @((Nb $E $macE 'Reachable')) -up $true -leg $E
$res = Leg $W $WL -Flush
ok ($res.Problem -match "resolves on 'Ethernet 4'" -and $res.Problem -match 'do not switch -LanLocal') 'wrong -LanLocal (the Wi-Fi address) with the peer cached on the Ethernet: same two-cause message' $res.Problem
ok ($res.Problem -match "if it is 'Ethernet 4', run again with that interface's address" -and $res.Problem -match "if it is 'Wi-Fi 2', wait for the link") '...mirrored instructions name the right interfaces'
Reset-Net @() -up $true -leg $E
$res = Leg $W $WL -Flush
ok ($res.Problem -match "is -LanLocal this machine's address on the cable" -and $res.Problem -match 'do not switch') 'wrong -LanLocal with nothing cached elsewhere: asks about -LanLocal, still no switching advice' $res.Problem
Reset-Net @((Nb $W $macW 'Stale')) -up $true -leg $E
$res = Leg -Flush
ok ($res.Problem -eq '' -and @($res.Legs).Count -eq 2) 'peer answers on the link while a stranger is cached on the other leg: accepted, both legs returned (the preflight warns)'

# a failed flush is not "nothing to flush"
Reset-Net @((Nb $E $macE 'Reachable')) -removeMode 'error'
$res = Leg -Flush
ok ($res.Problem -match 'could not drop the cached ARP entry' -and -not @($script:log | Where-Object { $_.Cmd -eq 'ping' }).Count) 'a flush that fails (other than not found) stops the check before the ping' $res.Problem
Reset-Net @((Nb $E $macE 'Reachable')) -removeMode 'throw'
$res = Leg -Flush
ok ($res.Problem -match 'could not drop the cached ARP entry') '...and so does one that throws' $res.Problem
Reset-Net @() -up $true
$res = Leg -Flush
ok ($res.Problem -eq '') 'no entry to drop (not found) is fine'

# firewall verdict labels against simulated firewall cmdlets (review round 4, D4)
function FwRule([string] $name, $remote, $local, $aliases, [string] $desc = '') {
    [pscustomobject] @{ Name = $name; DisplayName = $name; Profile = 'Any'; InstanceID = $name; Description = $desc
                        Remote = @($remote); Local = @($local); Aliases = @($aliases) }
}
function Get-NetFirewallProfile { param($PolicyStore) foreach ($n in 'Domain', 'Private', 'Public') { [pscustomobject] @{ Name = $n; Enabled = 'True'; DefaultInboundAction = 'Block' } } }
function Get-NetIPInterface { [CmdletBinding()] param($AddressFamily, $ConnectionState) @((If_ $E 'Disabled' 'Disabled'), (If_ $W 'Disabled' 'Disabled')) }
function Get-NetFirewallPortFilter { [CmdletBinding()] param([switch] $All, $PolicyStore, [Parameter(ValueFromPipeline = $true)] $InputObject)
    process { foreach ($r in $script:fw) { [pscustomobject] @{ InstanceID = $r.InstanceID; Protocol = 'TCP'; LocalPort = '22' } } } }
function Get-NetFirewallAddressFilter { [CmdletBinding()] param([switch] $All, $PolicyStore, [Parameter(ValueFromPipeline = $true)] $InputObject)
    process { foreach ($r in $script:fw) { [pscustomobject] @{ InstanceID = $r.InstanceID; RemoteAddress = $r.Remote; LocalAddress = $r.Local } } } }
function Get-NetFirewallApplicationFilter { [CmdletBinding()] param([switch] $All, $PolicyStore, [Parameter(ValueFromPipeline = $true)] $InputObject)
    process { foreach ($r in $script:fw) { [pscustomobject] @{ InstanceID = $r.InstanceID; Program = '%SystemRoot%\System32\OpenSSH\sshd.exe'; Package = '' } } } }
function Get-NetFirewallServiceFilter { [CmdletBinding()] param([switch] $All, $PolicyStore, [Parameter(ValueFromPipeline = $true)] $InputObject)
    process { foreach ($r in $script:fw) { [pscustomobject] @{ InstanceID = $r.InstanceID; Service = 'Any' } } } }
function Get-NetFirewallRule { [CmdletBinding()] param($PolicyStore, $Direction, $Action, $Enabled) $script:fw }
function Get-NetFirewallInterfaceFilter { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)] $InputObject) process { [pscustomobject] @{ InterfaceAlias = $InputObject.Aliases } } }
function Get-NetIPAddress { [CmdletBinding()] param($AddressFamily) @((Ifa $L $E 24), (Ifa $WL $W 24)) }
$want = @{ Peers = @($P); Locals = @($L); Aliases = @($E) }
$stock = FwRule 'OpenSSH-Server-In-TCP' @('100.64.0.0/255.192.0.0') @('Any') @('Any')
function Verdict($lanRule, $lanWant = $want) { $script:fw = @($stock, $lanRule); Get-FirewallVerdict $TR $lanWant }
function LanLine($v) { @($v.Lines | Where-Object { $_ -like "rule $LanRuleName *" }) -join ' | ' }

$v = Verdict (FwRule $LanRuleName @($P) @($L) @($E) $rec)
ok ($v.Ok -and (LanLine $v) -like '*-> exactly the LAN peer' -and @($v.LanPeers) -contains $P) 'exact LAN rule: accepted, reported, its peer listed' (LanLine $v)
foreach ($c in @(@(@($P, '192.0.2.50'), @($L), 'one more remote host'), @(@('203.0.113.50'), @($L), 'a different remote host'),
                 @(@('Any'), @($L), 'remote Any'), @(@('LocalSubnet'), @($L), 'remote LocalSubnet'),
                 @(@($P), @($L, $WL), 'a second local address'), @(@($P), @('Any'), 'local Any'))) {
    $v = Verdict (FwRule $LanRuleName $c[0] $c[1] @($E) $rec)
    ok (-not $v.Ok -and (LanLine $v) -match '-> OPEN BEYOND THE TAILNET AND THE LAN PEER') "widened by hand ($($c[2])): OPEN, not ready" (LanLine $v)
}
foreach ($c in @(@(@($E, $W), 'bound to the Wi-Fi as well'), @(@('Any'), 'not bound to an interface'))) {
    $v = Verdict (FwRule $LanRuleName @($P) @($L) $c[0] $rec)
    ok (-not $v.Ok -and (LanLine $v) -match '-> NOT EXACTLY THE LAN PEER') "binding changed ($($c[1])): NOT EXACTLY, not ready" (LanLine $v)
}
$v = Verdict (FwRule $LanRuleName @($P) @($L) @($E) $rec) @{ Peers = @(); Locals = @(); Aliases = @() }
ok ($v.Ok -and (LanLine $v) -like '*-> exactly the LAN peer') '-Check without -LanPeer: the record in the description decides' (LanLine $v)
$script:fw = @((FwRule 'OpenSSH-Server-In-TCP' @('Any') @('Any') @('Any')))
$v = Get-FirewallVerdict $TR $want
ok (-not $v.Ok -and ($v.Lines -join ' | ') -match 'OpenSSH-Server-In-TCP .*-> OPEN BEYOND THE TAILNET AND THE LAN PEER') 'the stock rule wide open: OPEN, not ready'

# D4 labels, the two alternatives the round-4 tests did not reach (review round 5)
$v = Verdict (FwRule $LanRuleName @($P) @($L, $WL) @($E, $W) (Format-LanRecord @($P) @($L, $WL) @($E, $W))) @{ Peers = @($P); Locals = @($L, $WL); Aliases = @($E, $W) }
ok (-not $v.Ok -and (LanLine $v) -match '-> OPEN BEYOND THE TAILNET AND THE LAN PEER \(it is for 2 local') 'a rule for both legs, even asked for and recorded: OPEN' (LanLine $v)
function Get-NetIPInterface { [CmdletBinding()] param($AddressFamily, $ConnectionState) @((If_ $E 'Disabled' 'Enabled'), (If_ $W 'Disabled' 'Disabled')) }
$v = Verdict (FwRule $LanRuleName @($P) @($L) @($E) $rec)
ok (-not $v.Ok -and (LanLine $v) -match '-> OPEN BEYOND THE TAILNET AND THE LAN PEER \(a weak-host/forwarding interface exists\)') 'with a forwarding interface even the exact LAN rule is OPEN' (LanLine $v)

# the whole LAN preflight (Invoke-LanPreflight): which run may drop the cache, and what refuses (review round 5)
function Addr([string] $ip, [string] $alias, [int] $idx, [int] $len) { [pscustomobject] @{ IPAddress = $ip; InterfaceAlias = $alias; InterfaceIndex = $idx; PrefixLength = $len } }
function Get-NetIPAddress { [CmdletBinding()] param($AddressFamily)
    @((Addr $L $E 3 24), (Addr $WL $W 7 24), (Addr '100.64.0.10' 'Tailscale' 9 32), (Addr '127.0.0.1' 'Loopback Pseudo-Interface 1' 1 8)) }
function Get-NetIPInterface { [CmdletBinding()] param($AddressFamily, $ConnectionState)
    @([pscustomobject] @{ InterfaceIndex = 3; InterfaceAlias = $E; InterfaceMetric = 35 }, [pscustomobject] @{ InterfaceIndex = 7; InterfaceAlias = $W; InterfaceMetric = 50 }) }
$script:routeMetricW = 256
function Get-NetRoute { [CmdletBinding()] param($AddressFamily, $PolicyStore)
    @([pscustomobject] @{ DestinationPrefix = '192.0.2.0/24'; InterfaceAlias = $E; InterfaceIndex = 3; RouteMetric = 256 },
      [pscustomobject] @{ DestinationPrefix = '192.0.2.0/24'; InterfaceAlias = $W; InterfaceIndex = 7; RouteMetric = $script:routeMetricW }) }
function Pre([bool] $check, [bool] $elev, [bool] $ssh, [string] $peer = $P, [string] $local = $L, [bool] $shared = $true) {
    Invoke-LanPreflight $peer $local $shared $TR $check $elev $ssh 6 0
}
function Cmds { @($script:log | ForEach-Object { $_.Cmd }) -join ',' }

Reset-Net @((Nb $E $macE 'Stale')) -up $true
$o = Pre $false $true $false
ok (-not @($o.Bad).Count -and $o.Dropped -and (Cmds) -eq 'remove,ping') 'elevated setup outside SSH: drops the cached entry, then pings, then accepts' ((@($o.Bad) -join ' | ') + ' / ' + (Cmds))
ok (@($script:log | Where-Object { $_.Cmd -eq 'remove' })[0].Index -eq 3) '...on the -LanLocal interface (index 3)'
ok (@($o.Aliases).Count -eq 1 -and $o.Aliases[0] -eq $E -and $o.Peers[0] -eq $P -and $o.Locals[0] -eq $L) '...and returns the peer, the local address and its interface'
ok (@($o.Warnings | Where-Object { $_ -match 'accepted by -AllowSharedSubnet' }).Count -eq 1) '...with the shared-subnet warning'
foreach ($c in @(@($true, $true, $false, '-Check, elevated'), @($true, $false, $false, '-Check, not elevated'),
                 @($false, $false, $false, 'setup, not elevated'), @($false, $true, $true, 'elevated setup inside SSH'))) {
    Reset-Net @((Nb $E $macE 'Reachable')) -up $true
    $o = Pre $c[0] $c[1] $c[2]
    ok (-not @($o.Bad).Count -and -not $o.Dropped -and (Cmds) -eq 'ping') "$($c[3]): drops nothing" ((@($o.Bad) -join ' | ') + ' / ' + (Cmds))
}
Reset-Net @((Nb $E $macE 'Reachable')) -up $false
$o = Pre $false $true $false
ok (@($o.Bad | Where-Object { $_ -match 'did not answer ARP' }).Count -eq 1 -and $o.Dropped) 'elevated setup, peer gone: the old Reachable line no longer passes (round 3, D1, through the main path)' (@($o.Bad) -join ' | ')
Reset-Net @((Nb $E $macE 'Stale')) -up $true
$o = Pre $false $true $false -shared $false
ok (@($o.Bad | Where-Object { $_ -match 'overlaps' }).Count -eq 1 -and (Cmds) -eq '' -and -not $o.Dropped) 'overlap without -AllowSharedSubnet: refused before any flush or ping' ((@($o.Bad) -join ' | ') + ' / ' + (Cmds))
Reset-Net @() -up $true
$o = Pre $false $true $false -peer '198.51.100.7'
ok (@($o.Bad | Where-Object { $_ -match 'not in the subnet of -LanLocal' }).Count -eq 1 -and (Cmds) -eq '') 'a peer off the -LanLocal subnet: refused, nothing flushed or pinged'
$o = Pre $false $true $false -local '192.0.2.99'
ok (@($o.Bad | Where-Object { $_ -match 'not an address of this machine' }).Count -eq 1 -and (Cmds) -eq '') '-LanLocal that is not this machine''s: refused'
$o = Pre $false $true $false -local '100.64.0.10'
ok (@($o.Bad | Where-Object { $_ -match 'not an address of this machine''s LAN interfaces' }).Count -eq 1) 'the Tailscale address is not a LAN address'
$o = Pre $false $true $false -local "$L,$WL"
ok (@($o.Bad | Where-Object { $_ -match 'exactly one address' }).Count -eq 1 -and (Cmds) -eq '') 'two -LanLocal addresses: refused'
$o = Invoke-LanPreflight $P '' $true $TR $false $true $false 6 0
ok (@($o.Bad | Where-Object { $_ -match 'go together' }).Count -eq 1) '-LanPeer without -LanLocal: refused'
Reset-Net @() -up $true
$o = Invoke-LanPreflight '' '' $false $TR $false $true $false 6 0
ok (-not @($o.Bad).Count -and -not @($o.Peers).Count -and (Cmds) -eq '') 'no LAN switches: nothing checked, nothing pinged'
Reset-Net @((Nb $W $macW 'Stale')) -up $true
$o = Pre $false $true $false
ok (-not @($o.Bad).Count -and @($o.Warnings | Where-Object { $_ -match "also resolves on Wi-Fi 2" }).Count -eq 1) 'a stranger cached on the other leg: accepted with a warning' (@($o.Warnings) -join ' | ')
$script:routeMetricW = 1
Reset-Net @() -up $true
$o = Pre $false $true $false
ok (-not @($o.Bad).Count -and @($o.Warnings | Where-Object { $_ -match "routes 192.0.2.10 via 'Wi-Fi 2'" }).Count -eq 1) 'Windows routing the peer via the Wi-Fi: reported, not refused' (@($o.Warnings) -join ' | ')
$script:routeMetricW = 256

# --- review round 6 -> fixes of round 7 --------------------------------------
# sshd reads an element of 64 bytes or more as text only (addr_pton_cidr's 64-byte buffer)
$e63 = '192.0.2.0/' + ('0' * 51) + '24'; $e64 = '192.0.2.0/' + ('0' * 52) + '24'
$h63 = '10.0.0.1/' + ('0' * 53) + '8'; $h64 = '10.0.0.1/' + ('0' * 54) + '8'
ok ($e63.Length -eq 63 -and $e64.Length -eq 64 -and $h63.Length -eq 63 -and $h64.Length -eq 64) 'boundary strings are 63 and 64 characters'
ok (Test-FromAdmits $e63 $P) 'a 63-character padded network is still a network: admits'
ok (-not (Test-FromAdmits $e64 $P)) 'at 64 characters it is plain text: no match'
ok (Test-FromAdmits "!$e64,$P" $P) '...so negating it refuses nobody (64 counted after the !)'
ok (-not (Test-FromAdmits "!$e63,$P" $P)) 'a 63-character network behind ! (64 with it) is still a network and refuses'
ok (-not (Test-FromAdmits "$h63,$P" $P)) 'host bits set at 63 characters void the list'
ok (Test-FromAdmits "$h64,$P" $P) '...at 64 characters it is text and the list stays valid'
foreach ($c in @(@('192.0.2.?', $false), @('?.0.2.10', $false), @('192.0.2.10?', $false), @('192.0.2.1??', $false), @('19?.0.2.1?', $true),
                 @('192.0.2.10,!198.51.100.7', $true), @('fd7a:115c:a1e0::5,192.0.2.10', $true), @('192.0.2.10,192.0.2.0/128', $false),
                 @('192.0.2.10,192.0.2.0/129', $true), @('fd7a:115c:a1e2::/47,192.0.2.10', $true), @('fd7a:115c:a1e1::/47,192.0.2.10', $false))) {
    ok ((Test-FromAdmits $c[0] $P) -eq $c[1]) "from=`"$($c[0])`" admits $P : $($c[1])"
}
foreach ($c in @(@('192.0.2.1?', $true), @('192.0.2.1', $false), @('*', $true), @('192.0.2.10*', $true), @('1*0', $true), @('1*9', $false),
                 @('*.2.10', $true), @('192.0.2.[1]0', $false), @('192.0.2.1`0', $false))) {
    ok ((Test-SshdWildcard $P $c[0]) -eq $c[1]) "wildcard '$($c[0])' on $P : $($c[1])"
}
ok (Test-SshdWildcard 'Host-A' 'host-?') 'wildcards compare case-insensitively (sshd lowercases host names)'
$sw = [Diagnostics.Stopwatch]::StartNew(); $res = Test-FromAdmits (('*' * 25) + '5') $P; $sw.Stop()
ok (-not $res -and $sw.Elapsed.TotalSeconds -lt 3) 'a run of * is answered at once' ("{0:0.00} s" -f $sw.Elapsed.TotalSeconds)
ok ((Get-FromElement (('*' * 25) + '5')).Kind -eq 'unknown') '...because a run of * is not modelled (7.7 and 9.5 differ), so it never reaches the regex'
foreach ($c in @(@('192.0.2.10**', $false), @('192.0.2.10*', $true), @('!1.2.3.4**,192.0.2.10', $false), @('192.0.2.1**', $false))) {
    ok ((Test-FromAdmits $c[0] $P) -eq $c[1]) "from=`"$($c[0])`" (round 8: '**' is not known) : $($c[1])"
}
$sw = [Diagnostics.Stopwatch]::StartNew(); $te = $null
try { $null = Test-SshdWildcard ('1' * 40) (('*1' * 20) + '5') } catch { $te = $_ }
$sw.Stop()
ok ($te -and ($te.Exception.ToString() -match 'RegexMatchTimeout|timed out|time-out') -and $sw.Elapsed.TotalSeconds -lt 5) 'the 1 s regex limit really stops a pathological match (it throws, it does not hang)' ("{0:0.00} s {1}" -f $sw.Elapsed.TotalSeconds, $(if ($te) { $te.Exception.GetType().Name }))
# non-ASCII digits: no throw anywhere an address is read
$thaiIp = "192.0.2.1$thaiOne"
foreach ($c in @(@('ConvertTo-IPv4Number', { $null -eq (ConvertTo-IPv4Number $thaiIp) }), @('Test-CanonicalIPv4', { -not (Test-CanonicalIPv4 $thaiIp) }),
                 @('Get-PrefixLength', { $null -eq (Get-PrefixLength $thaiOne) }), @('Test-InRange', { -not (Test-InRange $thaiIp '192.0.2.0/24') }),
                 @('Get-LanPeerProblems', { @(Get-LanPeerProblems @($thaiIp) $TR).Count -eq 1 }), @('Get-SingleHostIPv4', { $null -eq (Get-SingleHostIPv4 $thaiIp) }))) {
    $threw = $false; $good = $false
    try { $good = [bool] (& $c[1]) } catch { $threw = $true }
    ok ($good -and -not $threw) "$($c[0]) on a Thai digit: refused, no exception" $(if ($threw) { 'threw' })
}

# staging reads lines as sshd and ssh-keygen do (review round 6)
$nbsp = [string] [char] 0xA0
ok (@((Get-KeyLines ($nbsp + '# ' + $k)).Errors).Count -eq 1 -and @((Get-KeyLines ($nbsp + '# ' + $k)).Keys).Count -eq 0) 'a no-break space before # is refused, not taken as a comment'
ok (@((Get-KeyLines ('from="192.0.2.10"' + $nbsp + $k)).Errors).Count -eq 1) 'a no-break space as a separator is refused'
ok (@((Get-KeyLines ($nbsp + '# ' + $k)).Errors)[0] -match 'printable ASCII') '...with a message that says why'
ok (@((Get-KeyLines ("from=`"192.0.2.10`"`t" + $k)).Keys).Count -eq 1) 'a tab separator is fine (sshd accepts it)'
ok (@((Get-KeyLines ("  # a note`r`n`t" + $k + "  `r`n")).Keys).Count -eq 1) 'indented comments and trailing spaces are fine'
$fpK = 'SHA256:kmYcvdi2GkPeWxB6XLjrZB8JHsy2Hm8luHMFp9GMvqk'      # what ssh-keygen -lf prints for $k
ok ((Get-KeyFingerprint $k) -ceq $fpK -and (Get-KeyFingerprint $kf) -ceq $fpK) 'fingerprint computed as ssh-keygen prints it (with or without from=)' (Get-KeyFingerprint $k)
ok ((Test-StagedKeysRead @($k) "256 $fpK user@example-a (ED25519)") -eq '') 'ssh-keygen read the same key: accepted'
ok ((Test-StagedKeysRead @($kf, $g) ("256 $fpK user@example-a (ED25519)`r`n256 " + (Get-KeyFingerprint $g) + ' admin@example-b (ED25519)')) -eq '') 'two keys, both read: accepted'
ok ((Test-StagedKeysRead @($k) '256 SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA old-x (ED25519)') -match 'ssh-keygen read') 'one line each but different keys (the cancel-out): refused'
ok ((Test-StagedKeysRead @($k, $g) "256 $fpK user@example-a (ED25519)") -ne '') 'ssh-keygen read one of two key lines: refused'
ok ((Test-StagedKeysRead @() "256 $fpK user@example-a (ED25519)") -ne '') 'ssh-keygen read a key this script did not: refused'
ok ((Test-StagedKeysRead @('ssh-ed25519 AAAA%%%% x') '') -match 'base64') 'a key line that is not base64: refused, no exception'

# the preflight, round 6 findings
$script:addrList = @((Addr $L $E 3 24), (Addr $WL $W 7 24), (Addr '100.64.0.10' 'Tailscale' 9 32), (Addr '127.0.0.1' 'Loopback Pseudo-Interface 1' 1 8))
function Get-NetIPAddress { [CmdletBinding()] param($AddressFamily) $script:addrList }
$defaultAddrs = $script:addrList
Reset-Net @((Nb $E $macE 'Stale')) -up $true
$o = Pre $false $true $false
ok (@($o.Warnings).Count -eq 1 -and $o.Dropped) 'a clean run: the shared-subnet warning only, and the entry was dropped' (@($o.Warnings) -join ' | ')
Reset-Net @() -up $true
$o = Pre $false $true $false
ok (-not @($o.Bad).Count -and -not $o.Dropped) 'nothing cached: nothing dropped (the refusal header must not claim it)'
Reset-Net @((Nb $E $macE 'Reachable')) -removeMode 'error'
$o = Pre $false $true $false
ok (@($o.Bad | Where-Object { $_ -match "could not drop the cached ARP entry for 192.0.2.10 on 'Ethernet 4' \(" }).Count -eq 1 -and -not $o.Dropped) 'a failed flush: refused, and not reported as dropped' (@($o.Bad) -join ' | ')
$script:addrList = @($defaultAddrs[1], $defaultAddrs[0]) + @($defaultAddrs[2..3])     # Windows lists the Wi-Fi first
Reset-Net @((Nb $E $macE 'Stale')) -up $true
$o = Pre $false $true $false
ok (-not @($o.Bad).Count -and @($script:log | Where-Object { $_.Cmd -eq 'remove' })[0].Index -eq 3) 'Wi-Fi listed first: the flush still targets the -LanLocal interface (index 3)'
$script:addrList = $defaultAddrs
Reset-Net @((Nb $E $macE 'Reachable')) -up $true -leg $E
$o = Pre $false $true $false -local $WL
ok (@($script:log | Where-Object { $_.Cmd -eq 'remove' })[0].Index -eq 7 -and @($o.Bad | Where-Object { $_ -match "did not answer ARP on 'Wi-Fi 2'" -and $_ -match "the peer is on 'Ethernet 4'" }).Count -eq 1) 'the owner''s .102 mistake: flush on the Wi-Fi (index 7), two-cause refusal naming both legs' (@($o.Bad) -join ' | ')
$script:addrList = @((Addr $L $E 3 24), (Addr '198.51.100.30' $W 7 24)) + @($defaultAddrs[2..3])   # the link has a subnet of its own
Reset-Net @() -up $true
$o = Pre $false $true $false -shared $false
ok (-not @($o.Bad).Count -and -not @($o.Warnings | Where-Object { $_ -match 'overlap' }).Count) 'a subnet of its own: no -AllowSharedSubnet needed, no overlap warning' ((@($o.Bad) + @($o.Warnings)) -join ' | ')
$script:addrList = $defaultAddrs + @((Addr $L 'vEthernet (lab)' 12 24))                         # the same address on two interfaces
Reset-Net @() -up $true
$o = Pre $false $true $false
ok (@($o.Bad | Where-Object { $_ -match 'is held by 2 interfaces' }).Count -eq 1 -and (Cmds) -eq '') '-LanLocal held by two interfaces: refused before any flush or ping' (@($o.Bad) -join ' | ')
$script:addrList = $defaultAddrs
Reset-Net @() -up $true
foreach ($c in @(@('192.0.2.010', 'plain|canonical|dotted'), @($WL, 'own address'))) {
    Reset-Net @() -up $true
    $o = Pre $false $true $false -peer $c[0]
    ok (@($o.Bad | Where-Object { $_ -match $c[1] }).Count -ge 1 -and (Cmds) -eq '') "-LanPeer '$($c[0])': refused before any flush or ping" (@($o.Bad) -join ' | ')
}
$o = Invoke-LanPreflight '' $L $true $TR $false $true $false 6 0
ok (@($o.Bad | Where-Object { $_ -match 'go together' }).Count -eq 1) '-LanLocal without -LanPeer: refused'
Reset-Net @() -up $true
$o = Pre $false $true $false -peer "$P,192.0.2.11"
ok (-not @($o.Bad).Count -and (Cmds) -eq 'remove,ping,remove,ping') 'two peers: each gets its own flush and ping' ((@($o.Bad) -join ' | ') + ' / ' + (Cmds))
# D2 wording pinned to the right interfaces in the explanation as well (round 6 nit)
Reset-Net @((Nb $W $macW 'Reachable')) -up $false -leg $E
$res = Leg -Flush
ok ($res.Problem -match "\(the peer is on 'Wi-Fi 2'\)" -and $res.Problem -match "another device on 'Wi-Fi 2' holds") 'mirror case: the explanation names the other leg in both places' $res.Problem
# round 8: the neighbour cache is keyed by address - another host's answer is not the peer's
$other = Nb $E 'AA-00-00-00-00-09' 'Reachable'; $other | Add-Member IPAddress '192.0.2.99'
Reset-Net @($other) -up $false
$res = Leg -Flush
ok ($res.Problem -match 'did not answer ARP' -and @($script:nb | Where-Object { (NbIp $_) -eq '192.0.2.99' }).Count -eq 1) 'another host Reachable on the -LanLocal leg is no proof (and its entry is not dropped)' $res.Problem
Reset-Net @() -up $true -upPeers @($P)
$o = Pre $false $true $false -peer "$P,192.0.2.11"
ok (@($o.Bad | Where-Object { $_ -match '192\.0\.2\.11 did not answer ARP' }).Count -eq 1 -and @($o.Bad).Count -eq 1) 'two peers, the second down: each is checked on its own and only the second is refused' (@($o.Bad) -join ' | ')
ok (@((Get-KeyLines ($k + ' private key kept in the vault')).Keys).Count -eq 1) 'a comment that says "private key" is not a private key (round 8)'
ok (@((Get-KeyLines "-----BEGIN OPENSSH PRIVATE KEY-----`nb3BlbnNzaC1rZXk=`n-----END OPENSSH PRIVATE KEY-----").Errors)[0] -match 'PRIVATE key') '...the real armour still is'
$forgedRec = Format-LanRecord @('203.0.113.50') @($L) @($E)
$v = Verdict (FwRule $LanRuleName @('203.0.113.50') @($L) @($E) $forgedRec) @{ Peers = @(); Locals = @(); Aliases = @() }
ok (-not $v.Ok -and (LanLine $v) -match '-> OPEN BEYOND THE TAILNET AND THE LAN PEER \(the peer 203\.0\.113\.50 is not on the link') 'a forged record admitting an off-link host: OPEN, not "not exactly" (round 8)' (LanLine $v)
# D4: a hand-made rule without a record is NOT EXACTLY, not OPEN (round 6 nit)
$v = Verdict (FwRule $LanRuleName @($P) @($L) @($E) '') @{ Peers = @(); Locals = @(); Aliases = @() }
ok (-not $v.Ok -and (LanLine $v) -match '-> NOT EXACTLY THE LAN PEER \(no record') 'no record in the description: NOT EXACTLY, not ready' (LanLine $v)

# the main section itself: how it calls the preflight, and what it refuses first (parsed, not run)
$scriptAst = [Management.Automation.Language.Parser]::ParseFile((Resolve-Path (Join-Path $here '..\scripts\setup_ssh_tailscale.ps1')).Path, [ref] $null, [ref] $null)
$calls = @($scriptAst.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Invoke-LanPreflight' }, $true))
ok ($calls.Count -eq 1) 'the main section calls Invoke-LanPreflight exactly once'
function ArgOf([string] $name) {
    $els = $calls[0].CommandElements
    for ($i = 0; $i -lt $els.Count; $i++) {
        if ($els[$i] -is [Management.Automation.Language.CommandParameterAst] -and $els[$i].ParameterName -eq $name) {
            $a = if ($els[$i].Argument) { $els[$i].Argument } elseif ($i + 1 -lt $els.Count) { $els[$i + 1] } else { $null }
            if ($a) { return ($a.Extent.Text -replace '\s+', '') }
        }
    }
    return $null
}
ok ((ArgOf 'Check') -eq '([bool]$Check)' -and (ArgOf 'Elevated') -eq '([bool]$elevated)' -and (ArgOf 'InSsh') -eq '([bool]($env:SSH_CONNECTION-or$env:SSH_CLIENT))' -and $null -eq (ArgOf 'Polls') -and $null -eq (ArgOf 'WaitMs')) '...passing -Check, -Elevated and -InSsh by name from the real values' ("$(ArgOf 'Check') | $(ArgOf 'Elevated') | $(ArgOf 'InSsh')")
ok ((ArgOf 'LanPeer') -eq '$LanPeer' -and (ArgOf 'LanLocal') -eq '$LanLocal' -and (ArgOf 'AllowSharedSubnet') -eq '([bool]$AllowSharedSubnet)' -and (ArgOf 'TailnetRange') -eq '$TailnetRange') '...and the LAN switches unchanged'
$src = $scriptAst.Extent.Text
$at = $calls[0].Extent.StartOffset
$ifs = @($scriptAst.EndBlock.Statements | Where-Object { $_ -is [Management.Automation.Language.IfStatementAst] -and $_.Extent.EndOffset -lt $at })
function RefusalBefore([string] $cond) {
    @($ifs | Where-Object { ($_.Clauses[0].Item1.Extent.Text -replace '\s+', ' ') -eq $cond -and $_.Clauses[0].Item2.Extent.Text -match 'exit 1\s*\}\s*$' }).Count -eq 1
}
ok ((RefusalBefore '-not $Check -and -not $elevated') -and (RefusalBefore '-not $Check -and ($env:SSH_CONNECTION -or $env:SSH_CLIENT)')) 'an unelevated or in-SSH setup is refused (exit 1) before the preflight pings and waits'
$stagedCalls = @($scriptAst.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Test-StagedKeysRead' }, $true))
ok ($stagedCalls.Count -eq 1 -and ($stagedCalls[0].Extent.Text -replace '\s+', ' ') -eq 'Test-StagedKeysRead $r.Keys $fp.Out' -and $src -match [regex]::Escape('elseif ($differ) { $problems += ')) 'step 5 compares each staged file with what ssh-keygen read, and refuses on a difference'
$summaryFn = @($scriptAst.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Show-Summary' }, $true))[0]
ok (@($summaryFn.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Test-FromAdmits' }, $true)).Count -eq 1) 'the summary still checks every key''s from= against the LAN peer'
ok ($src -match [regex]::Escape("if (`$pre.Dropped) { Write-Host 'REFUSED - no setting was changed")) 'the refusal header claims a dropped entry only from Dropped'

Write-Host ''
Write-Host ("{0} checks, {1} failure(s)" -f $script:count, $script:fails)
if ($script:fails) { exit 1 } else { exit 0 }
