# Run the BRAIN email research archive with the read-only Gmail connector.
# This job never starts the simulation service, opens DuckDB, or submits alphas.
$ErrorActionPreference = 'Stop'

$candidates = @(
    $env:DSH_EMAIL_PYTHON,
    'C:\Users\victo\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
)
$python = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $python) {
    throw 'No Python interpreter found for the BRAIN email archive.'
}

$script = Join-Path $PSScriptRoot 'brain_email_archive.py'
$maxAttempts = 3
$output = @()
$code = 1
for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
    $output = & $python $script --max-new 40 --prune-non-research 2>&1
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        $output
        exit 0
    }
    if ($attempt -lt $maxAttempts) {
        [Console]::Error.WriteLine("BRAIN email archive attempt $attempt failed (exit $code); retrying in 20s.")
        Start-Sleep -Seconds 20
    }
}
$output
exit $code
