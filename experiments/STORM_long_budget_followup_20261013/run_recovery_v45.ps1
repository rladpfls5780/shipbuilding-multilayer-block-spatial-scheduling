$ErrorActionPreference = 'Stop'

$experimentDir = 'C:\Users\USER\Desktop\OGC 2026\논문준비\_work\rev45_20261013\experiments'
$experimentPython = 'C:\Users\USER\miniconda3\python.exe'
$pipelineLog = Join-Path $experimentDir 'recovery_pipeline_v45.log'
$doneMarker = Join-Path $experimentDir 'PIPELINE_RECOVERY_COMPLETE.json'
$failureMarker = Join-Path $experimentDir 'PIPELINE_RECOVERY_FAILED.json'

Set-Location -LiteralPath $experimentDir

if (Test-Path -LiteralPath $doneMarker) {
    throw 'The v45 recovery pipeline is already complete.'
}
if (Test-Path -LiteralPath $failureMarker) {
    throw 'A prior v45 recovery failure marker exists; inspect it before another attempt.'
}
if (Test-Path -LiteralPath $pipelineLog) {
    throw 'A v45 recovery log already exists; do not overwrite recovery provenance.'
}

function Write-LogLine {
    param([string]$Message)
    $line = '{0:o} {1}' -f (Get-Date), $Message
    Add-Content -LiteralPath $pipelineLog -Value $line -Encoding UTF8
}

function Invoke-RecoveryStep {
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
    Invoke-RecoveryStep -Name 'resume-full-600' -Arguments @('resume_v45.py', 'run')
    Invoke-RecoveryStep -Name 'prespecified-analysis' -Arguments @('analyze_validation.py', 'long')
    Invoke-RecoveryStep -Name 'verify-recovery-and-analysis' -Arguments @('resume_v45.py', 'verify')
    $status = [ordered]@{
        status = 'COMPLETE'
        completed_at = (Get-Date).ToString('o')
        log = $pipelineLog
    }
    $status | ConvertTo-Json | Set-Content -LiteralPath $doneMarker -Encoding UTF8
    Write-LogLine 'RECOVERY PIPELINE COMPLETE'
}
catch {
    $status = [ordered]@{
        status = 'FAILED'
        failed_at = (Get-Date).ToString('o')
        error = $_.Exception.Message
        log = $pipelineLog
    }
    $status | ConvertTo-Json | Set-Content -LiteralPath $failureMarker -Encoding UTF8
    Write-LogLine ("RECOVERY PIPELINE FAILED: " + $_.Exception.Message)
    exit 1
}
