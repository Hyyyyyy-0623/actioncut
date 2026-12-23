param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ActionCutArgs
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$old = $env:PYTHONPATH
$env:PYTHONPATH = if ($old) { "$root;$old" } else { $root }
if (-not $env:ACTIONCUT_FFMPEG) {
    $cmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    if ($cmd) { $env:ACTIONCUT_FFMPEG = $cmd.Source }
}
if (-not $env:ACTIONCUT_FFPROBE) {
    $cmd = Get-Command ffprobe -ErrorAction SilentlyContinue
    if ($cmd) { $env:ACTIONCUT_FFPROBE = $cmd.Source }
}
$python = if ($env:ACTIONCUT_PYTHON) { $env:ACTIONCUT_PYTHON } else { "python" }
& $python -m actioncut @ActionCutArgs
exit $LASTEXITCODE

