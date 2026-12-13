param(
    [string]$Python = "python",
    [string]$OutputDirectory = "dist",
    [switch]$Release
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') {
    throw 'Build the Windows executable on Windows.'
}

$Python = (Get-Command -Name $Python -CommandType Application | Select-Object -First 1).Source
$arguments = @((Join-Path $PSScriptRoot 'tools/package_windows.py'), $OutputDirectory)
if ($Release) { $arguments += '--release' }
& $Python @arguments
if ($LASTEXITCODE -ne 0) { throw "Windows build failed with exit code $LASTEXITCODE." }
