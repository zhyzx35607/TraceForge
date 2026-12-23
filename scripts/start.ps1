param([int]$Port = 8710, [string]$ProjectRoot = '')
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $taskRoot
if ($ProjectRoot) {
    $resolvedProject = (Resolve-Path -LiteralPath $ProjectRoot).Path
    $env:TRACEFORGE_ALLOWED_ROOTS = ConvertTo-Json -InputObject @($resolvedProject) -Compress
}
if (-not $env:TMPDIR) { $env:TMPDIR = [System.IO.Path]::GetTempPath() }
$runtime = Join-Path (Join-Path $env:TMPDIR 'traceforge-venv') 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $runtime)) {
    throw '请先按 README 在临时目录创建 traceforge-venv，并运行其 Scripts\python.exe -m pip install -e ".[dev]"'
}
& $runtime -X utf8 -m traceforge serve --port $Port
