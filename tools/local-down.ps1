#requires -Version 5.1
<#
.SYNOPSIS
  Undo tools/local-up.ps1: stop the service by its recorded PID, remove the pid
  file, remove the n8n container. Safe to run twice; the n8n_data volume (Gmail
  credential, workflows) is never touched.

.EXAMPLE
  .\tools\local-down.ps1
  .\tools\local-down.ps1 -KeepContainer     # stop only the service
#>
[CmdletBinding()]
param(
    [int]$Port = 8099,
    [switch]$KeepContainer
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root 'data\local-service.pid'
$Container = 'n8n'

function Say([string]$m) { Write-Host "  $m" }

Write-Host "`n[1] Service" -ForegroundColor Cyan
if (Test-Path $PidFile) {
    $treePid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($treePid -and (Get-Process -Id $treePid -ErrorAction SilentlyContinue)) {
        # The recorded PID is run_demo.py, whose child is uvicorn; /T takes the whole tree.
        taskkill /PID $treePid /T /F | Out-Null
        Say "stopped process tree $treePid"
    } else {
        Say "PID $treePid from $PidFile is not running (already stopped)"
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Say "removed $PidFile"
} else {
    Say "no pid file ($PidFile) — nothing recorded to stop"
}

# Safety net: a python still listening on the port (e.g. the pid file was lost).
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    $p = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -match '^python') {
        taskkill /PID $p.Id /T /F | Out-Null
        Say "stopped $($p.ProcessName) (PID $($p.Id)) still listening on :$Port"
    } elseif ($p) {
        Say "port $Port is held by $($p.ProcessName) (PID $($p.Id)) — not ours, left alone"
    }
} else {
    Say "port $Port is free"
}

Write-Host "`n[2] n8n container" -ForegroundColor Cyan
if ($KeepContainer) {
    Say "-KeepContainer: leaving $Container running"
} else {
    $dockerUp = $false
    try { docker version --format '{{.Server.Version}}' 2>$null | Out-Null; $dockerUp = ($LASTEXITCODE -eq 0) } catch {}
    if (-not $dockerUp) {
        Say 'docker is not running — no container to remove'
    } else {
        $existing = docker ps -a -q -f "name=^$Container$" 2>$null
        if ($existing) {
            docker rm -f $Container | Out-Null
            if ($LASTEXITCODE -eq 0) { Say "removed container $Container (volume n8n_data kept)" }
            else { Say "could not remove container $Container" }
        } else {
            Say "no container named $Container"
        }
    }
}
Write-Host "`ndone`n"
exit 0
