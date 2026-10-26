$ErrorActionPreference = 'Stop'

$experimentDir = 'C:\Users\USER\Desktop\OGC 2026\논문준비\_work\rev45_20261013\experiments'
$experimentPython = 'C:\Users\USER\miniconda3\python.exe'
$pipelineLog = Join-Path $experimentDir 'pipeline_v45.log'
$doneMarker = Join-Path $experimentDir 'PIPELINE_COMPLETE.json'
$failureMarker = Join-Path $experimentDir 'PIPELINE_FAILED.json'

Set-Location -LiteralPath $experimentDir

if (Test-Path -LiteralPath $doneMarker) {
    throw 'The v45 pipeline is already complete.'
}
if (Test-Path -LiteralPath $failureMarker) {
    throw 'A prior v45 pipeline failure marker exists; inspect it before retrying.'
}
if (Test-Path -LiteralPath $pipelineLog) {
    throw 'A v45 pipeline log already exists; do not overwrite execution provenance.'
}

function Write-LogLine {
    param([string]$Message)
    $line = '{0:o} {1}' -f (Get-Date), $Message
    Add-Content -LiteralPath $pipelineLog -Value $line -Encoding UTF8
}

function Invoke-ExperimentStep {
    param(
        [string]$Name,
        [string[]]$Arguments
    )
    Write-LogLine "START $Name"
    & $experimentPython -B @Arguments 2>&1 | Tee-Object -FilePath $pipelineLog -Append
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
    Write-LogLine "PASS $Name"
}

try {
    Invoke-ExperimentStep -Name 'full-180' -Arguments @('prepare_validation.py', 'full', '--suite', 'long', '--budget', '180')
    Invoke-ExperimentStep -Name 'smoke-600' -Arguments @('prepare_validation.py', 'smoke', '--suite', 'long', '--budget', '600')
    Invoke-ExperimentStep -Name 'full-600' -Arguments @('prepare_validation.py', 'full', '--suite', 'long', '--budget', '600')
    Invoke-ExperimentStep -Name 'analysis' -Arguments @('analyze_validation.py', 'long')
    $status = [ordered]@{
        status = 'COMPLETE'
        completed_at = (Get-Date).ToString('o')
        log = $pipelineLog
    }
    $status | ConvertTo-Json | Set-Content -LiteralPath $doneMarker -Encoding UTF8
    Write-LogLine 'PIPELINE COMPLETE'
}
catch {
    $status = [ordered]@{
        status = 'FAILED'
        failed_at = (Get-Date).ToString('o')
        error = $_.Exception.Message
        log = $pipelineLog
    }
    $status | ConvertTo-Json | Set-Content -LiteralPath $failureMarker -Encoding UTF8
    Write-LogLine ("PIPELINE FAILED: " + $_.Exception.Message)
    exit 1
}
