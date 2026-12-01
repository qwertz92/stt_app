function Get-ProjectVersion {
    param([string]$RepositoryRoot)

    $pyprojectPath = Join-Path $RepositoryRoot "pyproject.toml"
    $pyprojectText = Get-Content -Raw -LiteralPath $pyprojectPath
    $match = [regex]::Match($pyprojectText, '(?m)^version\s*=\s*"([^"]+)"')
    if (-not $match.Success) {
        throw "Unable to determine project version from $pyprojectPath"
    }
    return $match.Groups[1].Value
}

function Get-BundleManifestPath {
    param([string]$BundleRoot)

    # Keep build metadata beside the staging folder, outside the distributed bundle.
    return "$BundleRoot.bundle.json"
}
