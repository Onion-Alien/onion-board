# Installs VB-Audio Virtual Cable (free, donationware) from the official VB-Audio site.
#
# The driver isn't bundled in this repo: VB-Audio's licence doesn't allow redistributing
# it, so this script downloads the current pack from vb-audio.com, checks the setup
# program is really signed by VB-Audio, then runs it (Windows will ask for admin).
#
# VB-Audio says to restart after installing. Often the cable works straight away, so
# this checks instead of always asking: once setup has run it waits for the CABLE
# devices to come up healthy, and if Windows reports they need a restart (problem
# code 14) or they never appear, it first tries to wake them without one (restart
# the cable devices and the Windows audio services, then wait longer). Only if that
# fails too does it exit 3010 (the standard "restart required" code) and leave a
# marker the app reads until the PC has restarted. Never install over a cable that's
# waiting for a restart; VB-Audio wants a reboot between.
#
# Interactive, the script elevates itself once (one "Yes" on the Windows prompt) when it
# has something to install or wake. -Silent doesn't: Windows asks once for VB-Audio's own
# setup, and a cable that needs waking just reports "restart needed". Checking a working
# cable needs no admin.
#
# Usage:  powershell -ExecutionPolicy Bypass -File tools\packaging\installer\install-vbcable.ps1 [-Silent] [-Check]
#                    [-StatusFile <path>]
#   exit 0 = cable working, 3010 = restart needed, 1 = failed / cancelled,
#   2 = (-Check only) no cable installed
#   -StatusFile: each step writes "<step>|<text>" there (steps: download, install,
#   wake, check) so the app can show progress.
#   -Prefetch <dir>: only download and check the setup program into <dir> (no admin), then
#   leave "ready" (its path) or "failed" there. The installer starts this while the user
#   is still picking boxes, so Windows' permission box comes up the moment they click
#   Install. -From <dir>: use what -Prefetch left there (waits for it), else download.
param([switch]$Silent, [switch]$Check, [string]$StatusFile, [switch]$Elevated,
      [string]$Prefetch, [string]$From)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest much faster

function Pause-Exit($code) {
    Restore-AudioDefaults
    if (-not $Silent) { Read-Host "`nPress Enter to close" | Out-Null }
    exit $code
}

# Installing the cable often makes "CABLE Input" the default speakers (and "CABLE
# Output" the default mic), which silences the PC. The app never needs the cable to be
# the default, so remember the defaults before installing and put them back after.
# Windows' own IPolicyConfig (undocumented but stable since Vista) sets the default.
$audioDefaultsCs = @"
using System;
using System.Runtime.InteropServices;
namespace OnionBoardSetup {
    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice {
        [PreserveSig] int Activate();
        [PreserveSig] int OpenPropertyStore();
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    }
    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator {
        [PreserveSig] int EnumAudioEndpoints();
        [PreserveSig] int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice device);
    }
    [ComImport, Guid("F8679F50-850A-41CF-9C72-430F290290C8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPolicyConfig {
        [PreserveSig] int GetMixFormat();
        [PreserveSig] int GetDeviceFormat();
        [PreserveSig] int ResetDeviceFormat();
        [PreserveSig] int SetDeviceFormat();
        [PreserveSig] int GetProcessingPeriod();
        [PreserveSig] int SetProcessingPeriod();
        [PreserveSig] int GetShareMode();
        [PreserveSig] int SetShareMode();
        [PreserveSig] int GetPropertyValue();
        [PreserveSig] int SetPropertyValue();
        [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string id, int role);
    }
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator { }
    [ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")] class PolicyConfigClient { }
    public static class AudioDefaults {
        // flow: 0 = playback, 1 = recording. role: 0 = console, 1 = multimedia, 2 = communications
        public static string Get(int flow, int role) {
            IMMDevice device;
            var e = (IMMDeviceEnumerator)new MMDeviceEnumerator();
            if (e.GetDefaultAudioEndpoint(flow, role, out device) != 0 || device == null) return null;
            string id;
            return device.GetId(out id) == 0 ? id : null;
        }
        public static bool Set(string id, int role) {
            return ((IPolicyConfig)new PolicyConfigClient()).SetDefaultEndpoint(id, role) == 0;
        }
    }
}
"@

$savedDefaults = $null

function Save-AudioDefaults {
    try {
        Add-Type -TypeDefinition $audioDefaultsCs -ErrorAction Stop
        $script:savedDefaults = @(foreach ($flow in 0, 1) { foreach ($role in 0, 1, 2) {
            $id = [OnionBoardSetup.AudioDefaults]::Get($flow, $role)
            if ($id) { [pscustomobject]@{ Flow = $flow; Role = $role; Id = $id } }
        } })
    } catch { $script:savedDefaults = $null }   # never let this get in the way of installing
}

# VB-Cable's driver and endpoints ("CABLE Input (VB-Audio Virtual Cable)"). Not just
# "VB-Audio": Voicemeeter's devices are "VB-Audio Voicemeeter VAIO", and matching them
# said the cable was installed on a Voicemeeter PC that had none.
$CableName = "VB-Audio Virtual Cable"

# The cable's endpoint ids, in the same "{0.0.0.00000000}.{guid}" form the defaults use.
function Get-CableEndpointIds {
    @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $CableName -and $_.PNPClass -eq "AudioEndpoint" } |
        ForEach-Object { ($_.DeviceID -replace '^SWD\\MMDEVAPI\\', '').ToLower() })
}

# Only undoes a switch *to the cable*: any other change is the user's.
function Restore-AudioDefaults {
    if (-not $script:savedDefaults) { return }
    try {
        # Windows can switch a moment after the device appears, so check twice.
        foreach ($pass in 1, 2) {
            $cable = Get-CableEndpointIds
            foreach ($s in $script:savedDefaults) {
                $now = [OnionBoardSetup.AudioDefaults]::Get($s.Flow, $s.Role)
                if ($now -and $now -ne $s.Id -and $cable -contains $now.ToLower()) {
                    [OnionBoardSetup.AudioDefaults]::Set($s.Id, $s.Role) | Out-Null
                }
            }
            if ($pass -eq 1) { Start-Sleep -Seconds 2 }
        }
    } catch { }
}

function Say($step, $text) {
    Write-Host $text
    if ($StatusFile) {
        try { Set-Content -Path $StatusFile -Value "$step|$text" -Encoding utf8 } catch { }
    }
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

$marker = Join-Path $env:APPDATA "OnionBoard\cable-restart-pending"

# "ok": driver and its CABLE endpoints present and healthy. "restart": the driver is
# there but Windows hasn't finished with it. "missing": nothing installed.
function Get-CableState {
    $devs = @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $CableName })
    if (-not $devs) { return "missing" }
    if ($devs | Where-Object { $_.ConfigManagerErrorCode -eq 14 }) { return "restart" }
    # just uninstalled: the driver's own device is gone but its CABLE endpoints linger
    # until Windows restarts. Not working, and VB-Audio wants a reboot before reinstalling.
    if (-not ($devs | Where-Object { $_.PNPClass -ne "AudioEndpoint" })) { return "restart" }
    $endpoints = @($devs | Where-Object { $_.PNPClass -eq "AudioEndpoint" -and
                                           $_.ConfigManagerErrorCode -eq 0 })
    if (-not $endpoints) { return "restart" }
    return "ok"
}

function Exit-NeedsRestart {
    New-Item -ItemType Directory -Force -Path (Split-Path $marker) | Out-Null
    Set-Content -Path $marker -Value (Get-Date -Format o) -Encoding ascii
    Say "restart" "The virtual cable is installed, but Windows needs a restart to finish."
    Write-Host ""
    Write-Host "The virtual cable is installed. Windows needs a RESTART to finish" -ForegroundColor Yellow
    Write-Host "setting it up: restart your PC, then open Onion Board again." -ForegroundColor Yellow
    Pause-Exit 3010
}

function Exit-Working {
    Remove-Item $marker -ErrorAction SilentlyContinue
    Say "done" "The virtual cable is working."
    Write-Host ""
    Write-Host "Done - the virtual cable is working. No restart needed." -ForegroundColor Green
    Pause-Exit 0
}

# Setup returns before Windows has finished bringing the devices up, so poll a while.
function Wait-Cable($seconds) {
    $state = Get-CableState
    for ($i = 0; $i -lt $seconds / 2 -and $state -ne "ok"; $i++) {
        Start-Sleep -Seconds 2
        $state = Get-CableState
    }
    return $state
}

# Most cables that "need a restart" start working if their devices and the Windows
# audio services are restarted instead, so try that before asking for a reboot.
# Needs admin. Other sound cuts out for a moment while the audio service restarts.
function Wake-Cable {
    Say "wake" "Waking the cable up (your sound may cut out for a second)..."
    try { & pnputil.exe /scan-devices | Out-Null } catch { }
    # the cable's own devices; its CABLE Input / Output endpoints come back with them
    $devs = @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $CableName -and $_.PNPClass -ne "AudioEndpoint" })
    foreach ($d in $devs) {
        # /restart-device needs Windows 10 2004 or later; older ones just skip it
        try { & pnputil.exe /restart-device "$($d.DeviceID)" | Out-Null } catch { }
    }
    try {
        Restart-Service -Name AudioEndpointBuilder -Force   # also stops Windows Audio
        Start-Service -Name Audiosrv
    } catch {
        Write-Host "Couldn't restart the audio service: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    Say "check" "Checking the cable..."
    return Wait-Cable 30
}

$page = "https://vb-audio.com/Cable/"
$setupName = if ([Environment]::Is64BitOperatingSystem) { "VBCABLE_Setup_x64.exe" } else { "VBCABLE_Setup.exe" }

# The newest Windows driver pack from the official page, unpacked into $work: the setup
# program's path, once its signature checks out. Throws "<kind>|<message>" otherwise.
function Get-CableSetup($work) {
    $zipUrl = $null
    try {
        $html = (Invoke-WebRequest -Uri $page -UseBasicParsing).Content
        $packs = [regex]::Matches($html, 'https://download\.vb-audio\.com/Download_CABLE/VBCABLE_Driver_Pack(\d+)\.zip') |
            Sort-Object { [int]$_.Groups[1].Value } -Descending
        if ($packs.Count -gt 0) { $zipUrl = $packs[0].Value }
    } catch {
        Write-Host "Couldn't read $page ($($_.Exception.Message))" -ForegroundColor Yellow
    }
    if (-not $zipUrl) { $zipUrl = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip" }
    $zip = Join-Path $work "vbcable.zip"
    Write-Host "Downloading $zipUrl"
    try {
        Invoke-WebRequest -Uri $zipUrl -OutFile $zip -UseBasicParsing
    } catch {
        throw "download|Download failed: $($_.Exception.Message)"
    }
    Expand-Archive -Path $zip -DestinationPath $work -Force
    $exe = Get-ChildItem -Path $work -Recurse -Filter $setupName | Select-Object -First 1
    if (-not $exe) { throw "pack|Setup program $setupName not found in the pack." }
    Test-CableSignature $exe.FullName
    return $exe.FullName
}

# Only run it if it's genuinely signed by VB-Audio.
function Test-CableSignature($path) {
    $sig = Get-AuthenticodeSignature -FilePath $path
    $signer = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { "" }
    # the certificate's own name (an EV code-signing cert: VB-Audio's legal entity), not
    # just "contains Burel" anywhere in the subject
    $cn = if ($sig.SignerCertificate) { $sig.SignerCertificate.GetNameInfo("SimpleName", $false) } else { "" }
    if ($sig.Status -ne "Valid" -or $cn -notmatch "^(BUREL VINCENT|VB-Audio)\b") {
        throw "signature|Signature check FAILED ($($sig.Status); signer: $signer). Not running it."
    }
    Write-Host "Signature OK: $signer" -ForegroundColor Green
}

# Silent mode runs VB-Audio's setup as admin straight from a folder the user can write to
# (%TEMP%, or the installer's prefetch). Any program running as the user could drop a DLL
# beside the genuine setup between the signature check and the launch, and the admin box
# would still name VB-Audio. So before launching, lock the folder: the user (and the
# folder's owner) may only read and delete in it, every file and folder in it is held open
# so nothing can be written, renamed or swapped, only the pack's own kinds of files may be
# there, and the setup is checked again while it's held. Release-CablePack lets go.
$packLockCs = @"
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;
namespace OnionBoardSetup {
    public static class PackLock {
        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        static extern SafeFileHandle CreateFileW(string name, uint access, uint share,
            IntPtr sa, uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        static extern uint GetFinalPathNameByHandleW(SafeFileHandle h, StringBuilder path,
            uint size, uint flags);
        // read access, others may only read: no writing, renaming or deleting while held.
        // BACKUP_SEMANTICS lets it open folders too; OPEN_REPARSE_POINT opens a link itself.
        public static SafeFileHandle Hold(string path) {
            var h = CreateFileW(path, 0x80000000, 1, IntPtr.Zero, 3, 0x02000000 | 0x00200000, IntPtr.Zero);
            if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error(), path);
            return h;
        }
        public static string FinalPath(SafeFileHandle h) {
            var sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0 || n >= sb.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error());
            string p = sb.ToString();
            if (p.StartsWith(@"\\?\UNC\")) return @"\\" + p.Substring(8);
            if (p.StartsWith(@"\\?\")) return p.Substring(4);
            return p;
        }
    }
}
"@

# the only kinds of file a VB-Cable pack (and the prefetch's own notes) contains; nothing
# Windows would load as code next to the setup (.dll, .manifest, .local, ...)
$packKinds = @(".exe", ".sys", ".cat", ".inf", ".ico", ".txt", ".pdf", ".png", ".jpg",
               ".htm", ".html", ".rtf", ".zip", "")

$packHandles = @()

function Release-CablePack {
    foreach ($h in $script:packHandles) { try { $h.Dispose() } catch { } }
    $script:packHandles = @()
}

# Locks $dir as above and returns the full path of $exeName inside it to launch. Throws if
# anything is off; nothing stays held then.
function Protect-CablePack($dir, $exeName) {
    Add-Type -TypeDefinition $packLockCs -ErrorAction Stop
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $ownerRights = New-Object Security.Principal.SecurityIdentifier "S-1-3-4"   # caps the owner too
    # read, and delete afterwards (attributes too, which Remove-Item -Force clears first)
    $userRights = [Security.AccessControl.FileSystemRights]"ReadAndExecute, WriteAttributes, Delete, DeleteSubdirectoriesAndFiles"
    $full = [Security.AccessControl.FileSystemRights]::FullControl
    function New-Rules($sec, $inherit) {
        $sec.SetAccessRuleProtection($true, $false)
        $rules = @(@($me, $userRights), @($ownerRights, $userRights),
                   @((New-Object Security.Principal.SecurityIdentifier "S-1-5-32-544"), $full),   # Administrators
                   @((New-Object Security.Principal.SecurityIdentifier "S-1-5-18"), $full))      # SYSTEM
        foreach ($r in $rules) {
            $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
                $r[0], $r[1], $inherit, "None", "Allow")))
        }
        $sec
    }
    try {
        $root = Get-Item -LiteralPath $dir -Force
        if (-not $root.PSIsContainer) { throw "not a folder: $dir" }
        $items = @($root) + @(Get-ChildItem -LiteralPath $root.FullName -Recurse -Force)
        foreach ($i in $items) {
            if ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "link in the pack: $($i.FullName)" }
        }
        # lock first, so nothing new can appear; then hold what's there. Deepest first: a
        # locked folder passes its lock on to what's in it, and then that can't be changed.
        $order = @($items | Sort-Object { $_.FullName.Length } -Descending)
        foreach ($i in $order) {
            $want = if ($i.PSIsContainer) {
                New-Rules (New-Object Security.AccessControl.DirectorySecurity) "ContainerInherit,ObjectInherit"
            } else { New-Rules (New-Object Security.AccessControl.FileSecurity) "None" }
            # already locked (it can't be changed then, by anyone but an admin)
            $have = (Get-Acl -LiteralPath $i.FullName).GetSecurityDescriptorSddlForm("Access")
            if (($have -replace '^D:[A-Z]*', '') -eq ($want.GetSecurityDescriptorSddlForm("Access") -replace '^D:[A-Z]*', '') -and
                $have -match '^D:P') { continue }
            if ($i.PSIsContainer) { [IO.Directory]::SetAccessControl($i.FullName, $want) }
            else { [IO.File]::SetAccessControl($i.FullName, $want) }
        }
        foreach ($i in $items) { $script:packHandles += [OnionBoardSetup.PackLock]::Hold($i.FullName) }
        # everything there now is held, and nothing came in between
        $now = @($root) + @(Get-ChildItem -LiteralPath $root.FullName -Recurse -Force)
        if ($now.Count -ne $items.Count) { throw "the pack changed while it was being locked" }
        $exe = $null
        foreach ($i in $now) {
            if ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "link in the pack: $($i.FullName)" }
            if ($i.PSIsContainer) {
                if ($i.Name -like "*.local") { throw "unexpected folder in the pack: $($i.Name)" }
                continue
            }
            if ($packKinds -notcontains $i.Extension.ToLower()) { throw "unexpected file in the pack: $($i.Name)" }
            if ($i.Extension -eq ".exe") {
                Test-CableSignature $i.FullName
                if ($i.Name -eq $exeName -and -not $exe) { $exe = $i }
            }
        }
        if (-not $exe) { throw "setup program $exeName not found in the pack" }
        # launch by the real path of the held file, so no folder on the way can be swapped
        $idx = [array]::IndexOf(@($items | ForEach-Object { $_.FullName }), $exe.FullName)
        if ($idx -lt 0) { throw "setup program wasn't held" }
        return [OnionBoardSetup.PackLock]::FinalPath($script:packHandles[$idx])
    } catch {
        Release-CablePack
        throw
    }
}

if ($Check) {
    switch (Get-CableState) { "ok" { exit 0 } "restart" { exit 3010 } default { exit 2 } }
}

if ($Prefetch) {
    New-Item -ItemType Directory -Force -Path $Prefetch | Out-Null
    try {
        $path = Get-CableSetup $Prefetch
        Set-Content -Path (Join-Path $Prefetch "ready") -Value $path -Encoding utf8
        exit 0
    } catch {
        Set-Content -Path (Join-Path $Prefetch "failed") -Value "$($_.Exception.Message)" -Encoding utf8
        exit 1
    }
}

Write-Host "=== Virtual cable setup ===" -ForegroundColor Cyan

# Already installed?
$state = Get-CableState
if ($state -eq "ok") {
    Remove-Item $marker -ErrorAction SilentlyContinue
    Say "done" "A virtual cable is already installed and working."
    Pause-Exit 0
}

# Remember the defaults here, in the user's own (unelevated) process: the elevated copy
# could be a different admin account, whose defaults aren't the ones that matter.
if (-not $Elevated) { Save-AudioDefaults }

# Interactive: everything past here runs as admin, so ask once and carry on as the
# elevated copy. Silent (the installer and the setup wizard) stays unelevated and lets
# Windows ask for VB-Audio's own signed setup instead: the box then names "VB-Audio
# Virtual Cable Installer", and no PowerShell or console window shows up at all.
$admin = Test-Admin
if (-not $admin -and -not $Elevated -and -not $Silent) {
    Say "permission" "Waiting for you to click Yes..."
    $argv = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Elevated")
    if ($StatusFile) { $argv += @("-StatusFile", "`"$StatusFile`"") }
    try {
        $p = Start-Process "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList $argv -Verb RunAs -PassThru -Wait
    } catch {
        Say "cancelled" "Install was cancelled."
        Pause-Exit 1
    }
    Restore-AudioDefaults
    exit $p.ExitCode   # the elevated copy has already said everything (and paused)
}

if ($state -eq "restart") {
    # installed earlier and still waiting on Windows: wake it (needs admin), never
    # install over it
    if ($admin -and (Wake-Cable) -eq "ok") { Exit-Working }
    Exit-NeedsRestart
}

$exePath = $null
if ($From) {
    # the installer's -Prefetch, started a while ago: wait for it rather than download twice
    for ($i = 0; $i -lt 240 -and -not (Test-Path (Join-Path $From "ready")) -and
                  -not (Test-Path (Join-Path $From "failed")); $i++) { Start-Sleep -Milliseconds 500 }
    if (Test-Path (Join-Path $From "ready")) {
        # it sat in %TEMP%: lock it and check it all again (a fresh download if that fails)
        try { $exePath = Protect-CablePack $From $setupName }
        catch { Write-Host "Not using the early download: $($_.Exception.Message)" -ForegroundColor Yellow }
    }
}

$work = $null
if (-not $exePath) {
    Say "download" "Downloading the virtual cable..."
    # Elevated: a fresh folder only admins can write to, since the user's own %TEMP% would
    # let any program swap the setup exe (or plant a DLL) before it runs. Unelevated
    # (silent): a fresh random folder in %TEMP%, locked by Protect-CablePack before the
    # setup runs as admin.
    if ($admin) {
        $work = Join-Path $env:SystemRoot ("Temp\vbcable-" + [guid]::NewGuid())
        New-Item -ItemType Directory -Force -Path $work | Out-Null
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in "S-1-5-32-544", "S-1-5-18") {   # Administrators, SYSTEM
            $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
                (New-Object Security.Principal.SecurityIdentifier $sid), "FullControl",
                "ContainerInherit,ObjectInherit", "None", "Allow")))
        }
        Set-Acl -Path $work -AclObject $acl
    } else {
        $work = Join-Path $env:TEMP ("vbcable-" + [guid]::NewGuid())
        New-Item -ItemType Directory -Force -Path $work | Out-Null
    }
    try {
        $exePath = Get-CableSetup $work
        if (-not $admin) { $exePath = Protect-CablePack $work $setupName }
    } catch {
        $kind, $text = "$($_.Exception.Message)" -split "\|", 2
        if (-not $text) { $text = $kind }
        Write-Host $text -ForegroundColor Red
        if ($kind -eq "download") {
            Write-Host "Opening the download page instead - install it from there." -ForegroundColor Yellow
            Start-Process $page
        }
        Pause-Exit 1
    }
}

Write-Host ""
Say "install" "Installing the virtual cable..."
if (-not $Silent) { Write-Host "Click 'Install Driver' in the VB-Cable window." -ForegroundColor Cyan }
try {
    if ($Silent) {
        Start-Process -FilePath $exePath -ArgumentList "-i", "-h" -Verb RunAs -Wait
    } else {
        Start-Process -FilePath $exePath -Verb RunAs -Wait
    }
} catch {
    Release-CablePack
    Write-Host "Install was cancelled." -ForegroundColor Yellow
    Pause-Exit 1
}
Release-CablePack

if ($work) { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue }

Say "check" "Checking the cable..."
$state = Wait-Cable 20
if ($state -eq "ok") { Exit-Working }
if ($state -eq "missing" -and -not $Silent) {
    # interactive setup closed without clicking "Install Driver"
    Say "cancelled" "The cable didn't get installed."
    Write-Host "The cable didn't get installed. Run this again and click 'Install Driver'." -ForegroundColor Yellow
    Pause-Exit 1
}
if ($admin -and (Wake-Cable) -eq "ok") { Exit-Working }
Exit-NeedsRestart
