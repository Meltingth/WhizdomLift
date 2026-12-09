<#
.SYNOPSIS
    Free space on C: on the WhizdomLift Gateway. Run ONCE from "Windows PowerShell" opened with
    "Run as administrator". Approved by the owner on 9 Dec 2026.

.DESCRIPTION
    Steps (each one independent; a failure in one does not stop the others):
      1. Turn hibernation off            -> deletes C:\hiberfil.sys (~3.4 GB), also turns off Fast Startup
      2. Move the page file to D:         -> C: keeps a fixed 256 MB page file, D: gets a system-managed one
                                             (~9 GB freed on C: AFTER THE NEXT REBOOT)
      3. Uninstall Docker Desktop and WSL (Docker's data disk was already deleted on 9 Dec)
      4. Uninstall Visual Studio Build Tools 2019 and the Windows 10 SDK 10.0.19041
      5. Uninstall Microsoft Copilot

    Touches nothing the lift capture uses: no file under D:\WhizdomLift, no COM port, no logger,
    not Python (C:\Python312), not the 'WhizdomLift captures' task. Also left alone on purpose: Edge,
    WebView2, Chrome, Git, Node.js, VS Code, AnyDesk, UltraViewer, SCADA, Wireshark/USBPcap/Npcap,
    Visual C++ runtimes.

    Every step reports what Windows holds afterwards (read back), not what was asked for (CLAUDE.md 6.16).
    Nothing reboots automatically. Reboot when convenient: capture comes back on its own about a minute
    after the automatic sign-in (proven by the 7 Nov 2026 power cut).

    A transcript is written next to this script.
#>
$ErrorActionPreference = 'Continue'

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'NOT ELEVATED - nothing was changed. Open "Windows PowerShell" with "Run as administrator" and run this again.'
    exit 1
}

$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$logDir = if ($PSScriptRoot) { $PSScriptRoot } else { 'D:\WhizdomLift\docs\ops' }
Start-Transcript -Path (Join-Path $logDir "cleanup_c_admin_$stamp.log") | Out-Null

function FreeC { [math]::Round((Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'").FreeSpace / 1GB, 2) }
function Head([string] $t) { Write-Host ''; Write-Host ('== ' + $t) }
$uninstKeys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
              'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
# Callers wrap it in @(...): a single match comes back as one object, whose .Count is $null on
# Windows PowerShell 5.1 - which made "is it still installed?" answer no while it still was.
function Installed([string] $pattern) {
    @(Get-ItemProperty $uninstKeys -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -match $pattern })
}
# Run an uninstaller and wait at most $mins minutes for it.
function Run([string] $exe, [string] $argLine, [int] $mins = 20) {
    if (-not (Test-Path -LiteralPath $exe)) { Write-Host "   (not found: $exe)"; return $null }
    Write-Host "   running: `"$exe`" $argLine"
    $p = Start-Process -FilePath $exe -ArgumentList $argLine -PassThru
    if (-not $p.WaitForExit($mins * 60 * 1000)) {
        Write-Host "   still running after $mins min - left running; check for a window waiting for input"
        return 'timeout'
    }
    Write-Host ('   exit code ' + $p.ExitCode)
    return $p.ExitCode
}
# Split an UninstallString into exe + arguments.
function SplitCmd([string] $s) {
    if ($s -match '^\s*"([^"]+)"\s*(.*)$') { return @($Matches[1], $Matches[2]) }
    if ($s -match '^\s*(\S+)\s*(.*)$') { return @($Matches[1], $Matches[2]) }
    return @($null, $null)
}

$result = [ordered]@{}
$free0 = FreeC
Write-Host ("C: free before: {0} GB" -f $free0)

Head 'capture before (read-only)'
Push-Location 'D:\WhizdomLift'
& 'C:\Python312\python.exe' capture_status.py --quiet
Pop-Location

# ------------------------------------------------------------------ 1. hibernation
Head '1. hibernation off'
try {
    powercfg.exe /hibernate off
    $gone = -not (Test-Path -LiteralPath 'C:\hiberfil.sys')
    $result['1 hibernation off'] = if ($gone) { 'OK - hiberfil.sys removed' } else { 'CHECK - hiberfil.sys still present' }
    Write-Host ('   ' + $result['1 hibernation off'])
} catch { $result['1 hibernation off'] = 'FAILED: ' + $_.Exception.Message; Write-Host ('   ' + $result['1 hibernation off']) }

# ------------------------------------------------------------------ 2. page file
Head '2. page file: C: fixed 256 MB, D: system managed (takes effect after reboot)'
try {
    $cs = Get-CimInstance Win32_ComputerSystem
    if ($cs.AutomaticManagedPagefile) { Set-CimInstance -InputObject $cs -Property @{ AutomaticManagedPagefile = $false } }
    Get-CimInstance Win32_PageFileSetting -ErrorAction SilentlyContinue | Remove-CimInstance
    New-CimInstance -ClassName Win32_PageFileSetting -Property @{ Name = 'C:\pagefile.sys'; InitialSize = [uint32]256; MaximumSize = [uint32]256 } | Out-Null
    New-CimInstance -ClassName Win32_PageFileSetting -Property @{ Name = 'D:\pagefile.sys'; InitialSize = [uint32]0; MaximumSize = [uint32]0 } | Out-Null
    # Read back what Windows will use at the next boot.
    $reg = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management').PagingFiles
    $auto = (Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile
    Write-Host ('   automatic management: ' + $auto)
    Write-Host ('   PagingFiles (registry): ' + ($reg -join ' | '))
    $ok = (-not $auto) -and ($reg -match '^C:\\pagefile\.sys 256 256$') -and ($reg -match '^D:\\pagefile\.sys 0 0$')
    $result['2 page file to D'] = if ($ok) { 'OK - REBOOT to apply' } else { 'CHECK - settings above are not as intended' }
    Write-Host ('   ' + $result['2 page file to D'])
} catch { $result['2 page file to D'] = 'FAILED: ' + $_.Exception.Message; Write-Host ('   ' + $result['2 page file to D']) }

# ------------------------------------------------------------------ 3. Docker Desktop + WSL
Head '3. Docker Desktop + WSL'
try {
    wsl.exe --shutdown 2>$null
    $distros = (wsl.exe -l -q 2>$null | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ })
    foreach ($d in $distros) {
        if ($d -like 'docker-desktop*') { Write-Host "   unregistering WSL distro $d"; wsl.exe --unregister $d 2>&1 | ForEach-Object { '   ' + ($_ -replace "`0", '') } }
    }
    Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^(Docker Desktop|com\.docker\..*|docker)$' } | Stop-Process -Force -ErrorAction SilentlyContinue
    if (@(Installed 'Docker Desktop').Count -gt 0) {
        [void](Run 'C:\Program Files\Docker\Docker\Docker Desktop Installer.exe' 'uninstall --quiet' 30)
    }
    $dockerLeft = @(Installed 'Docker Desktop').Count -gt 0
    if (-not $dockerLeft) {
        foreach ($p in "$env:USERPROFILE\AppData\Local\Docker", "$env:USERPROFILE\AppData\Roaming\Docker",
                       "$env:USERPROFILE\AppData\Roaming\Docker Desktop", 'C:\ProgramData\Docker',
                       'C:\ProgramData\DockerDesktop', 'C:\Program Files\Docker') {
            if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue; Write-Host "   removed leftover $p" }
        }
    }
    # WSL itself: only Docker's distro ever lived in it.
    $others = @(wsl.exe -l -q 2>$null | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ })
    if ($others.Count -eq 0) {
        Write-Host '   uninstalling WSL (no distro left)'
        wsl.exe --uninstall 2>&1 | ForEach-Object { '   ' + ($_ -replace "`0", '') }
    } else {
        Write-Host ('   WSL kept - distros still registered: ' + ($others -join ', '))
    }
    $wslLeft = (Get-AppxPackage -AllUsers -Name 'MicrosoftCorporationII.WindowsSubsystemForLinux' -ErrorAction SilentlyContinue) -or
               (@(Installed '^Windows Subsystem for Linux').Count -gt 0) -or (Test-Path -LiteralPath 'C:\Program Files\WSL\wsl.exe')
    $result['3 Docker Desktop'] = if ($dockerLeft) { 'CHECK - still installed (uninstall it from Settings > Apps)' } else { 'OK - removed' }
    $result['3 WSL'] = if ($wslLeft) { 'CHECK - still present (Settings > Apps > Windows Subsystem for Linux)' } else { 'OK - removed' }
    Write-Host ('   Docker: ' + $result['3 Docker Desktop'] + ' / WSL: ' + $result['3 WSL'])
} catch { $result['3 Docker Desktop'] = 'FAILED: ' + $_.Exception.Message; Write-Host ('   ' + $result['3 Docker Desktop']) }

# ------------------------------------------------------------------ 4. VS Build Tools 2019 + Windows SDK
Head '4. Visual Studio Build Tools 2019 + Windows 10 SDK'
try {
    $bt = 'C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools'
    if (@(Installed 'Visual Studio Build Tools 2019').Count -gt 0) {
        [void](Run 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\setup.exe' ("uninstall --installPath `"$bt`" --quiet --norestart") 30)
    }
    foreach ($sdk in (Installed '^Windows Software Development Kit')) {
        $exe, $rest = SplitCmd $sdk.UninstallString
        [void](Run $exe ($rest + ' /quiet /norestart') 30)
    }
    $btLeft = @(Installed 'Visual Studio Build Tools 2019').Count -gt 0
    $sdkLeft = @(Installed '^Windows Software Development Kit').Count -gt 0
    $result['4 VS Build Tools 2019'] = if ($btLeft) { 'CHECK - still installed' } else { 'OK - removed' }
    $result['4 Windows SDK'] = if ($sdkLeft) { 'CHECK - still installed' } else { 'OK - removed' }
    Write-Host ('   Build Tools: ' + $result['4 VS Build Tools 2019'] + ' / SDK: ' + $result['4 Windows SDK'])
} catch { $result['4 VS Build Tools 2019'] = 'FAILED: ' + $_.Exception.Message; Write-Host ('   ' + $result['4 VS Build Tools 2019']) }

# ------------------------------------------------------------------ 5. Copilot
Head '5. Microsoft Copilot'
try {
    foreach ($c in (Installed '^Copilot$|^Microsoft Copilot$')) {
        $exe, $rest = SplitCmd $c.UninstallString
        if ($rest -notmatch '--force-uninstall') { $rest += ' --force-uninstall' }
        [void](Run $exe $rest 15)
    }
    $cpLeft = @(Installed '^Copilot$|^Microsoft Copilot$').Count -gt 0
    $result['5 Copilot'] = if ($cpLeft) { 'CHECK - still installed (Settings > Apps > Copilot)' } else { 'OK - removed' }
    Write-Host ('   ' + $result['5 Copilot'])
} catch { $result['5 Copilot'] = 'FAILED: ' + $_.Exception.Message; Write-Host ('   ' + $result['5 Copilot']) }

# ------------------------------------------------------------------ summary
Head 'capture after (read-only)'
Push-Location 'D:\WhizdomLift'
& 'C:\Python312\python.exe' capture_status.py --quiet
Pop-Location

$free1 = FreeC
Head 'SUMMARY'
foreach ($k in $result.Keys) { Write-Host ('   {0,-24} {1}' -f $k, $result[$k]) }
Write-Host ''
Write-Host ("   C: free {0} GB -> {1} GB now (+{2} GB). The page file move frees ~9 GB more after the reboot." -f $free0, $free1, [math]::Round($free1 - $free0, 2))
Write-Host ''
Write-Host '   NEXT: reboot when convenient (capture returns by itself about a minute after the automatic sign-in).'
Write-Host '         Then ask Claude to check capture_status, the page file and free space.'
Stop-Transcript | Out-Null
exit 0
