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
$TR = '100.64.0.0/10'     # not $TR: PowerShell names are case-insensitive and $r holds a key result by now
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
ok (@(Get-LanPeerProblems @($P) $TR).Count -eq 0) 'a plain LAN address is a fine peer'
ok (@(Get-LanPeerProblems @($P, $X) $TR).Count -eq 0) 'two plain peers'
foreach ($badPeer in @('100.64.0.5', '0.0.0.0', '255.255.255.255', '127.0.0.1', '224.0.0.1', '240.0.0.1', '192.0.2.0/24',
                       "$P/32", 'Any', '', 'garbage', "$P-$P")) {
    ok (@(Get-LanPeerProblems @($badPeer) $TR).Count -eq 1) "refused as -LanPeer: '$badPeer'" ((Get-LanPeerProblems @($badPeer) $TR) -join '|')
}

# rule verdicts: only the managed rule, by name, from single hosts to single hosts
$G = '{2B88BD6C-0000-0000-0000-000000000000}'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @('100.64.0.0/255.192.0.0') @('Any') $TR 0) -eq 'tailnet-remote') 'stock rule narrowed to the tailnet'
ok ((Get-RuleVerdict $G @('Any') @('100.64.0.10') $TR 0) -eq 'tailscale-local') 'Tailscale-In: only to the Tailscale address'
ok ((Get-RuleVerdict $G @('Any') @('100.64.0.10') $TR 1) -eq 'open') 'Tailscale-In with a weak/forwarding interface is not trusted'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @('Any') @('Any') $TR 0) -eq 'open') 'stock rule wide open'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0) -eq 'lan-peer') 'LAN rule from one host to one host (-Check without -LanPeer)'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 0 @($P) @($L)) -eq 'lan-peer') 'LAN rule matching -LanPeer/-LanLocal'
ok ((Get-RuleVerdict $LanRuleName @("$P/255.255.255.255") @("$L/255.255.255.255") $TR 0 @($P) @($L)) -eq 'lan-peer') 'LAN rule as the firewall may print it (/255.255.255.255)'
ok ((Get-RuleVerdict $LanRuleName @($P, $X) @($L) $TR 0 @($P, $X) @($L)) -eq 'lan-peer') 'two listed peers'
ok ((Get-RuleVerdict $LanRuleName @($P) @($L) $TR 1) -eq 'lan-peer') 'LAN rule stays accepted with a weak interface: the remote single host is what binds it'
ok ((Get-RuleVerdict $LanRuleName @($X) @($L) $TR 0 @($P) @($L)) -eq 'open') 'LAN rule admitting someone not in -LanPeer'
ok ((Get-RuleVerdict $LanRuleName @($P, $X) @($L) $TR 0 @($P) @($L)) -eq 'open') 'LAN rule with one extra peer not in -LanPeer'
ok ((Get-RuleVerdict $LanRuleName @($P) @($X) $TR 0 @($P) @($L)) -eq 'open') 'LAN rule to a local address not in -LanLocal'
ok ((Get-RuleVerdict $LanRuleName @('Any') @($L) $TR 0) -eq 'open') 'LAN rule from Any'
ok ((Get-RuleVerdict $LanRuleName @('192.0.2.0/24') @($L) $TR 0) -eq 'open') 'LAN rule from a whole subnet'
ok ((Get-RuleVerdict $LanRuleName @('LocalSubnet') @($L) $TR 0) -eq 'open') 'LAN rule from LocalSubnet'
ok ((Get-RuleVerdict $LanRuleName @($P) @('Any') $TR 0) -eq 'open') 'LAN rule to any local address'
ok ((Get-RuleVerdict $LanRuleName @() @($L) $TR 0) -eq 'open') 'LAN rule with no remote address'
ok ((Get-RuleVerdict 'OpenSSH-Server-In-TCP' @($P) @($L) $TR 0) -eq 'open') 'single hosts in ANOTHER rule are not accepted (only the managed rule, by name)'
ok ((Get-RuleVerdict $LanRuleName.ToLowerInvariant() @($P) @($L) $TR 0) -eq 'open') 'a look-alike name in other case is not the managed rule'
$r = Get-KeyLines ('from="100.64.0.20,192.0.2.10" ' + $k)
ok ($r.Keys.Count -eq 1 -and -not $r.Errors.Count) 'from= with the tailnet AND the LAN address accepted'
$m = @(Merge-KeyLines @($kf) @('from="100.64.0.20,192.0.2.10" ' + $k))
ok ($m.Count -eq 1 -and $m[0].StartsWith('from="100.64.0.20,192.0.2.10"')) 're-staging the peer key with its LAN address replaces the old from= line' ($m -join ' | ')

Write-Host ''
Write-Host ("{0} checks, {1} failure(s)" -f $script:count, $script:fails)
if ($script:fails) { exit 1 } else { exit 0 }
