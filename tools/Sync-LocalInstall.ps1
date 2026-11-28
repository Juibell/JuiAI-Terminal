param([Parameter(Mandatory)][string]$Installation, [switch]$VerifyOnly)
$ErrorActionPreference = 'Stop'
$src = (Get-Item -LiteralPath (Split-Path $PSScriptRoot -Parent)).FullName
$dst = (Get-Item -LiteralPath $Installation).FullName
if ($dst -eq $src -or -not (Test-Path -LiteralPath (Join-Path $dst '05_Agent-Router/settings.json') -PathType Leaf)) {
    throw 'Select a separate, existing JuiAI installation.'
}
# One direction only. Model weights, user configuration and runtime state are never inputs.
$files = @(git -C $src -c core.quotepath=false ls-files)
if ($LASTEXITCODE -ne 0 -or -not $files) { throw 'Run this tool from a JuiAI Terminal release checkout.' }
$rootFiles = @('Build-ControlCenter.ps1','Initialize-Terminal.ps1','Launcher-Language.ps1','Start-Jui.ps1','Start-JuiAI.ps1','JuiAI-Terminal.cmd','README.md','README.zh-CN.md','02_Models/Dettato/Install-Dettato.ps1')
$count = 0
$different = @()
foreach ($f in $files) {
    if ($f -notin $rootFiles -and
        $f -notmatch '^15_Control-Center/([A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+\.(cs|xaml|ico|png|manifest|csproj|py|json)$' -and
        $f -notmatch '^05_Agent-Router/(pyproject\.toml|uv\.lock|[\w-]+\.py|(?:jui|tests)/[\w-]+\.py|plugins/[\w-]+\.mjs)$') { continue }
    $from = Join-Path $src $f
    $to = Join-Path $dst $f
    $count++
    if ((Test-Path -LiteralPath $to -PathType Leaf) -and
        (Get-FileHash -LiteralPath $to).Hash -eq (Get-FileHash -LiteralPath $from).Hash) { continue }
    $different += $f
    if (-not $VerifyOnly) {
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to))
        Copy-Item -LiteralPath $from -Destination $to
    }
}
if ($VerifyOnly -and $different.Count) { throw ("Different shared files: " + ($different -join ', ')) }
Write-Output ("Shared files checked: {0}; differences: {1}; verify only: {2}" -f $count,$different.Count,$VerifyOnly)
