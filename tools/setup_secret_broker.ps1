#Requires -RunAsAdministrator
<#
.SYNOPSIS
    One-time elevated setup for the isolated EXO Secret Broker (`exo-secrets`).

.DESCRIPTION
    Creates a locked-down standard (non-admin) Windows user `exo-secrets`,
    installs the broker code to an admin-owned read-only directory
    (`C:\Program Files\ExoSecretBroker\`), writes a SHA-256 manifest checked at
    startup, locks down broker data ACLs, exports the client SPKI pin file, and
    registers a windowless Scheduled Task that runs the broker with Python
    isolated flags (`-I -B -E -s`).

    Threat model: protects against unprivileged same-user agents running under
    your normal Windows account. SYSTEM and Administrators remain inside the
    trusted computing base (UAC blocks silent access from non-elevated agents).
    The generated account password is never printed or saved to disk.

.PARAMETER RepoRoot
    Path to the EXO checkout containing `exo\secrets_broker\`.
.PARAMETER PythonExe
    Path to a PQ-capable Python executable (defaults to `<RepoRoot>\.venv\Scripts\python.exe`).
.PARAMETER Port
    Loopback HTTPS port for the isolated broker (default 3099).
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$PythonExe = "",
    [int]$Port = 3099,
    [string]$BrokerUser = "exo-secrets"
)

$ErrorActionPreference = "Stop"

function Invoke-Icacls {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgsList)
    & icacls.exe @ArgsList | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "icacls failed (exit $LASTEXITCODE): icacls $($ArgsList -join ' ')"
    }
}

if (-not $PythonExe) {
    $venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        $PythonExe = $venvPy
    } else {
        throw "Could not find .venv\Scripts\python.exe. Pass -PythonExe explicitly (OpenSSL 3.5+ recommended for PQ TLS 1.3)."
    }
}
if (-not (Test-Path $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

$InstallDir = "C:\Program Files\ExoSecretBroker"
$DataDir    = "C:\ProgramData\ExoSecretBroker"
$PinDir     = "C:\ProgramData\ExoSecretBrokerClient"
$TempDir    = Join-Path $DataDir "tmp"
$TaskName   = "EXO-Isolated-Secret-Broker"
$SrcBroker  = Join-Path $RepoRoot "exo\secrets_broker"

if (-not (Test-Path $SrcBroker)) {
    throw "Source broker directory not found: $SrcBroker"
}

Write-Host "==> Checking Python / OpenSSL capability..."
& $PythonExe -I -B -E -s -c "import ssl, cryptography; print('Python OK:', ssl.OPENSSL_VERSION, 'cryptography', cryptography.__version__)"
if ($LASTEXITCODE -ne 0) {
    throw "Selected Python runtime lacks required cryptography/ssl modules."
}

# 1. Generate CSPRNG password in memory only (never printed or persisted).
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$pwBytes = New-Object byte[] 32
$rng.GetBytes($pwBytes)
$rng.Dispose()
$pwPlain = "Exo!" + [Convert]::ToBase64String($pwBytes) + "9a"
$securePw = ConvertTo-SecureString -String $pwPlain -AsPlainText -Force
$pwPlain = $null

$existing = Get-LocalUser -Name $BrokerUser -ErrorAction SilentlyContinue
if (-not $existing) {
    Write-Host "==> Creating standard local user '$BrokerUser' (non-admin)..."
    New-LocalUser -Name $BrokerUser -Password $securePw -Description "Isolated EXO Secret Broker (non-admin)" -PasswordNeverExpires -UserMayNotChangePassword | Out-Null
} else {
    Write-Host "==> Updating password for existing local user '$BrokerUser'..."
    Set-LocalUser -Name $BrokerUser -Password $securePw | Out-Null
}

# Ensure standard user is NOT in Administrators.
$adminMembers = (Get-LocalGroupMember -Group "Administrators" -ErrorAction SilentlyContinue).Name
if ($adminMembers -match "\\$BrokerUser$") {
    throw "Refusing to proceed: '$BrokerUser' must NOT be a member of Administrators."
}

# 2. Install broker code to admin-owned read-only directory (C1 mitigation).
Write-Host "==> Installing broker code to $InstallDir ..."
New-Item -ItemType Directory -Force -Path (Join-Path $InstallDir "exo\secrets_broker") | Out-Null
Set-Content -Path (Join-Path $InstallDir "exo\__init__.py") -Value "" -Encoding UTF8
Copy-Item -Force -Path (Join-Path $SrcBroker "*.py") -Destination (Join-Path $InstallDir "exo\secrets_broker\")

# Generate UTF-8 (NO BOM) SHA-256 manifest verified on startup.
$manifestLines = @()
Get-ChildItem -Path $InstallDir -Recurse -File -Filter "*.py" | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring($InstallDir.Length + 1).Replace("\", "/")
    $hash = (Get-FileHash -Path $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    $manifestLines += "$hash  $rel"
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $InstallDir "manifest.sha256"), ($manifestLines -join "`n") + "`n", $utf8NoBom)

# Lock down install dir: SYSTEM:F, Administrators:F, exo-secrets:RX (NO write/delete).
Invoke-Icacls $InstallDir "/inheritance:r"
Invoke-Icacls $InstallDir "/grant:r" "NT AUTHORITY\SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" "${BrokerUser}:(OI)(CI)RX"

# 3. Create locked-down private data dir + temp dir.
Write-Host "==> Securing private data dir $DataDir ..."
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
Invoke-Icacls $DataDir "/inheritance:r"
Invoke-Icacls $DataDir "/grant:r" "NT AUTHORITY\SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" "${BrokerUser}:(OI)(CI)F"

# Create client pin dir (writable by broker, read-only for normal users).
Write-Host "==> Securing client pin dir $PinDir ..."
New-Item -ItemType Directory -Force -Path $PinDir | Out-Null
Invoke-Icacls $PinDir "/inheritance:r"
Invoke-Icacls $PinDir "/grant:r" "NT AUTHORITY\SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" "${BrokerUser}:(OI)(CI)M" "BUILTIN\Users:(OI)(CI)RX"

# Ensure an empty broker-owned SSH config and known_hosts placeholder exist.
$emptySsh = Join-Path $DataDir "empty_ssh_config"
if (-not (Test-Path $emptySsh)) { Set-Content -Path $emptySsh -Value "" -NoNewline -Encoding ASCII }
$knownHosts = Join-Path $DataDir "known_hosts"
if (-not (Test-Path $knownHosts)) { Set-Content -Path $knownHosts -Value "" -NoNewline -Encoding ASCII }

# Note: if Python lives in a user-writable folder (like OneDrive), warn clearly!
if ($PythonExe -match "\\Users\\") {
    Write-Warning "PythonExe is inside a user profile ($PythonExe). For the strongest C1 boundary, copy/install a machine-owned Python + cryptography into C:\Program Files\Python314-PQ\ and re-run with -PythonExe."
}

# 4. Register windowless Scheduled Task (no schtasks /rp password leak!).
Write-Host "==> Registering Scheduled Task '$TaskName'..."
$launcherCmd = Join-Path $InstallDir "run_broker.cmd"
$serverScript = Join-Path $InstallDir "exo\secrets_broker\server.py"
$cmdLines = @(
    "@echo off",
    "set EXO_SECRET_BROKER_DIR=$DataDir",
    "set EXO_SECRET_BROKER_INSTALL_DIR=$InstallDir",
    "set EXO_BROKER_PIN_OUT_DIR=$PinDir",
    "set EXO_BROKER_REQUIRE_MANIFEST=1",
    "set TMP=$TempDir",
    "set TEMP=$TempDir",
    "set PYTHONDONTWRITEBYTECODE=1",
    "`"$PythonExe`" -I -B -E -s `"$serverScript`" --host 127.0.0.1 --port $Port --data-dir `"$DataDir`" --install-dir `"$InstallDir`""
)
Set-Content -Path $launcherCmd -Value ($cmdLines -join "`r`n") -Encoding ASCII
Invoke-Icacls $launcherCmd "/inheritance:r" "/grant:r" "NT AUTHORITY\SYSTEM:F" "BUILTIN\Administrators:F" "${BrokerUser}:RX"

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$launcherCmd`"" -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
$cred = New-Object System.Management.Automation.PSCredential("$env:COMPUTERNAME\$BrokerUser", $securePw)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null
$securePw.Dispose()
$cred = $null

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "  1. Start the broker task now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "  2. Read the one-time setup token (from an elevated PowerShell prompt):"
Write-Host "     Get-Content `"$DataDir\setup.token`""
Write-Host "  3. Open https://127.0.0.1:$Port/ , paste the setup token, set password + TOTP."
Write-Host "     (setup.token is deleted automatically after first-time setup completes.)"
Write-Host "  4. Populate $knownHosts with verified host keys (e.g. via ssh-keyscan from a trusted terminal)."
Write-Host "  5. SSH note: Windows' built-in OpenSSH ssh-agent runs under the calling user."
Write-Host "     Because '$BrokerUser' uses a generated non-interactive password, load SSH keys"
Write-Host "     via a one-time elevated task running as '$BrokerUser' or pass your own password"
Write-Host "     interactively when configuring a dedicated ssh-agent (with SSH_AUTH_SOCK set)."
Write-Host "  6. (Optional) Pin Main's client via EXO_SECRET_BROKER_PIN_FILE=$PinDir\broker-pin.json"
