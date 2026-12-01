param(
    [string]$ReleaseName = "stt_app-win-x64",
    [string]$InstallerName = "stt_app-win-x64-setup",
    [switch]$SkipBundleBuild,
    [string]$CompilerPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "This installer build script is intended to run on Windows."
}

. (Join-Path $PSScriptRoot "_windows_release_bundle.ps1")

function Resolve-InnoSetupCompiler {
    param(
        [string]$OverridePath
    )

    if ($OverridePath) {
        if (-not (Test-Path $OverridePath)) {
            throw "Specified Inno Setup compiler was not found: $OverridePath"
        }
        return (Resolve-Path $OverridePath).Path
    }

    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) {
            return $candidate
        }
    }

    throw @"
Inno Setup compiler not found.

Install Inno Setup 6 and rerun this script, or pass -CompilerPath explicitly.
For example:
  choco install innosetup --no-progress -y
"@
}

$releaseRoot = Join-Path $repoRoot ("release\" + $ReleaseName)
if (-not $SkipBundleBuild) {
    Write-Host "==> Building Windows release bundle"
    & powershell.exe -ExecutionPolicy Bypass `
        -File (Join-Path $repoRoot "scripts\build_windows_release.ps1") `
        -ReleaseName $ReleaseName
    if ($LASTEXITCODE -ne 0) {
        throw "Release bundle build failed."
    }
}

$appExe = Join-Path $releaseRoot "stt_app.exe"
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {
    throw "Expected release bundle not found: $appExe. Run again without -SkipBundleBuild."
}

$manifestPath = Get-BundleManifestPath -BundleRoot $releaseRoot
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "Bundle manifest not found: $manifestPath. Run again without -SkipBundleBuild."
}

$version = Get-ProjectVersion -RepositoryRoot $repoRoot
$manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
if ($manifest.Version -cne $version) {
    throw "Staged bundle version '$($manifest.Version)' differs from project version '$version'. Run again without -SkipBundleBuild."
}
$actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $appExe).Hash
if ($manifest.ExecutableSha256 -cne $actualHash) {
    throw "Staged executable does not match the bundle manifest. Run again without -SkipBundleBuild."
}

$compiler = Resolve-InnoSetupCompiler -OverridePath $CompilerPath
$scriptPath = Join-Path $repoRoot "installer\windows\stt_app.iss"
$outputDir = Join-Path $repoRoot "release\installer"
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null

Write-Host "==> Compiling Inno Setup installer"
& $compiler `
    "/DMyAppVersion=$version" `
    "/DMyReleaseDir=$releaseRoot" `
    "/DMyOutputDir=$outputDir" `
    "/DMyOutputBaseFilename=$InstallerName" `
    $scriptPath
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compiler failed."
}

$installerPath = Join-Path $outputDir ($InstallerName + ".exe")
if (-not (Test-Path $installerPath)) {
    throw "Expected installer output not found: $installerPath"
}

Write-Host ""
Write-Host "Installer build complete:"
Write-Host "  Path: $installerPath"
