#requires -Version 5.1
<#
.SYNOPSIS
  Nothing → ready: the local n8n (Docker Desktop) ↔ service (host) chain in one command.

.DESCRIPTION
  Reads .env.local (INGESTION_API_KEY, TEST_SENDER), recreates the n8n container
  on the persistent n8n_data volume, starts the service bound to 0.0.0.0 in the
  background, proves the container can reach it, exports the corpus attachments,
  posts one through /ingest/email in the exact n8n payload shape, then prints
  the manual Gmail/n8n steps with the strings to paste.

  The API key is read from .env.local and handed to the container (--env-file)
  and to child processes (their own environment). It is never printed and never
  set in this shell — so a regression run afterwards does not see it.

.EXAMPLE
  .\tools\local-up.ps1
  .\tools\local-down.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 8099,
    [string]$Vertical = 'remittance',
    [int]$HealthTimeoutSec = 60
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$EnvFile   = Join-Path $Root '.env.local'
$RulesFile = Join-Path $Root "config\verticals\$Vertical\rules.yaml"
$Workflow  = Join-Path $Root 'n8n\inbox-document-router.local.json'
$PidFile   = Join-Path $Root 'data\local-service.pid'
$SvcLog    = Join-Path $Root 'data\service.log'
$UpLog     = Join-Path $Root 'data\local-up.log'
$Container = 'n8n'
$Image     = 'docker.n8n.io/n8nio/n8n'

# ---------------------------------------------------------------- output ----
function Step([string]$n, [string]$text) { Write-Host "`n[$n] $text" -ForegroundColor Cyan }
function Pass([string]$m) { Write-Host "  PASS  $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "  WARN  $m" -ForegroundColor Yellow }
function Fail([string]$m, [string[]]$more = @()) {
    Write-Host "  FAIL  $m" -ForegroundColor Red
    foreach ($line in $more) { Write-Host "        $line" -ForegroundColor Red }
    exit 1
}
function Note([string]$m) { Write-Host "        $m" -ForegroundColor DarkGray }

# ---------------------------------------------------------------- helpers ---
function Read-EnvFile([string]$path) {
    # KEY=VALUE lines, # comments, blank lines. Tolerates a BOM and CRLF.
    $map = @{}
    foreach ($raw in [IO.File]::ReadAllLines($path)) {
        $line = $raw.Trim([char]0xFEFF).Trim()
        if (-not $line -or $line.StartsWith('#')) { continue }
        $i = $line.IndexOf('=')
        if ($i -lt 1) { continue }
        $map[$line.Substring(0, $i).Trim()] = $line.Substring($i + 1).Trim()
    }
    return $map
}

function New-RandomKey([int]$length) {
    # Alphanumeric, unbiased (rejection sampling over 62 symbols).
    $alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $out = New-Object System.Text.StringBuilder
    $b = New-Object byte[] 1
    while ($out.Length -lt $length) {
        $rng.GetBytes($b)
        if ($b[0] -lt 248) { [void]$out.Append($alphabet[$b[0] % 62]) }
    }
    return $out.ToString()
}

function Write-Utf8NoBom([string]$path, [string[]]$lines) {
    [IO.File]::WriteAllLines($path, $lines, (New-Object System.Text.UTF8Encoding($false)))
}

function Invoke-WithEnv([string]$file, [string[]]$arguments, [hashtable]$extraEnv) {
    # Run a child process with extra environment variables that exist ONLY in
    # that child. Returns @{ Output; ExitCode }.
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $file
    $psi.Arguments = ($arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = $Root
    $psi.EnvironmentVariables['PYTHONUTF8'] = '1'
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    foreach ($k in $extraEnv.Keys) { $psi.EnvironmentVariables[$k] = $extraEnv[$k] }
    $p = [System.Diagnostics.Process]::Start($psi)
    $out = $p.StandardOutput.ReadToEnd() + $p.StandardError.ReadToEnd()
    $p.WaitForExit()
    return @{ Output = $out; ExitCode = $p.ExitCode }
}

function Start-Detached([string]$python, [string[]]$arguments, [hashtable]$extraEnv, [string]$log) {
    # Background python (run_demo.py → uvicorn) with stdout+stderr in $log and
    # the extra env only in that tree. Returns run_demo.py's PID.
    #
    # Launched through a one-shot Python, not .NET Process.Start or cmd, on
    # purpose: .NET hands the child EVERY inheritable handle of this shell, so
    # anything piping local-up.ps1 (a log, a CI step) would never see EOF while
    # the service lives. Python's subprocess passes an explicit handle list.
    $launcher = @(
        'import subprocess, sys',
        "log = open(sys.argv[1], 'wb')",
        'flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP',
        'p = subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, creationflags=flags)',
        'print(p.pid)'
    ) -join '; '
    $r = Invoke-WithEnv $python (@('-c', $launcher, $log, $python) + $arguments) $extraEnv
    $procId = 0
    if ($r.ExitCode -ne 0 -or -not [int]::TryParse($r.Output.Trim(), [ref]$procId)) {
        Fail 'could not launch the service' ($r.Output -split "`r?`n" | Select-Object -Last 6)
    }
    return $procId
}

function Get-PortOwner([int]$port) {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $c) { return $null }
    $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
    if ($p) { return "$($p.ProcessName) (PID $($p.Id))" } else { return "PID $($c.OwningProcess)" }
}

function Test-Health([int]$port) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$port/health" -TimeoutSec 3
        return $r.Content
    } catch { return $null }
}

# ============================================================================
Write-Host "Inbox Document Router — local n8n ↔ service bring-up" -ForegroundColor White
Write-Host "root: $Root"

# ---------------------------------------------------------------- [a] -------
Step 'a' 'Preflight'

$dockerOk = $false
try { $v = docker version --format '{{.Server.Version}}' 2>$null; if ($LASTEXITCODE -eq 0 -and $v) { $dockerOk = $true } } catch {}
if ($dockerOk) { Pass "docker engine $v is running" }
else { Fail 'docker is not running' 'Start Docker Desktop, wait for the whale to settle, run this again.' }

$owner = Get-PortOwner $Port
if ($owner) {
    Fail "port $Port is in use by $owner" 'Stop it (tools\local-down.ps1 if it is a previous run of this), or pass -Port 8100.'
} else { Pass "port $Port is free" }

$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $cmd.Source } else { Fail 'no .venv and no python on PATH' 'python -m venv .venv; .venv\Scripts\pip install -r requirements.txt' }
}
$imp = Invoke-WithEnv $Python @('-c', "import fastapi, uvicorn, sqlalchemy, pdfplumber, httpx; print('ok')") @{}
if ($imp.ExitCode -eq 0 -and $imp.Output.Trim() -eq 'ok') { Pass "python: $Python (dependencies import)" }
else { Fail "python at $Python cannot import the service's dependencies" "$Python -m pip install -r requirements.txt" }

if (-not (Test-Path $EnvFile)) {
    $key = New-RandomKey 40
    Write-Utf8NoBom $EnvFile @(
        '# Local secrets for tools/local-up.ps1. Gitignored — never commit this file.',
        '# The service and the n8n container both get this value; n8n sends it as x-api-key.',
        "INGESTION_API_KEY=$key",
        '',
        '# The mailbox you send test mail FROM. local-up.ps1 writes it in place of',
        '# {{TEST_SENDER}} in config/verticals/remittance/rules.yaml and',
        '# n8n/inbox-document-router.local.json. Use a different mailbox from the',
        '# one n8n watches (see the checklist at the end of local-up).',
        'TEST_SENDER='
    )
    $key = $null
    Pass ".env.local created with a fresh 40-char INGESTION_API_KEY"
} else { Pass '.env.local present (left untouched)' }

$ignored = git check-ignore -q .env.local 2>$null; $isIgnored = ($LASTEXITCODE -eq 0)
if ($isIgnored) { Pass '.env.local is gitignored (git check-ignore)' }
else { Fail '.env.local is NOT gitignored' 'Add a line ".env.local" to .gitignore before going further.' }
if (git ls-files --error-unmatch .env.local 2>$null) { Fail '.env.local is tracked by git' 'git rm --cached .env.local' }

$cfg = Read-EnvFile $EnvFile
$ApiKey = $cfg['INGESTION_API_KEY']
$TestSender = $cfg['TEST_SENDER']
if (-not $ApiKey -or $ApiKey.Length -lt 20) { Fail 'INGESTION_API_KEY in .env.local is missing or too short (need 20+ chars)' }
Pass "INGESTION_API_KEY loaded ($($ApiKey.Length) chars — value not shown)"
if ($TestSender) { Pass "TEST_SENDER = $TestSender" }
else { Warn 'TEST_SENDER is empty in .env.local — placeholders stay, the probe uses the corpus sender. Fill it in and rerun.' }

# ---------------------------------------------------------------- [1] -------
Step '1' 'Placeholders in rules.yaml and the .local.json workflow'
$files = @($RulesFile, $Workflow)
foreach ($f in $files) {
    if (-not (Test-Path $f)) { Fail "missing $f" }
    $text = [IO.File]::ReadAllText($f)
    if ($TestSender -and $text.Contains('{{TEST_SENDER}}')) {
        [IO.File]::WriteAllText($f, $text.Replace('{{TEST_SENDER}}', $TestSender), (New-Object System.Text.UTF8Encoding($false)))
        Pass "$(Split-Path $f -Leaf): {{TEST_SENDER}} → $TestSender"
    } elseif ($text.Contains('{{TEST_SENDER}}')) {
        Warn "$(Split-Path $f -Leaf): {{TEST_SENDER}} still present (TEST_SENDER not set)"
    } else {
        Pass "$(Split-Path $f -Leaf): no {{TEST_SENDER}} left"
    }
    # Any other {{NAME}} token is a mistake; n8n expressions look like {{ $env.X }} and are excluded.
    $left = [regex]::Matches([IO.File]::ReadAllText($f), '\{\{[A-Z_]+\}\}') | ForEach-Object { $_.Value } | Sort-Object -Unique
    $left = @($left | Where-Object { $_ -ne '{{TEST_SENDER}}' })
    if ($left.Count) { Fail "$(Split-Path $f -Leaf) still has placeholders: $($left -join ', ')" }
}
Note 'GMAIL_CRED_ID is not a template token — it is the credential you pick in the n8n UI after import.'

# ---------------------------------------------------------------- [b] -------
Step 'b' "Recreate the $Container container (volume n8n_data keeps the Gmail credential)"
$existing = docker ps -a -q -f "name=^$Container$" 2>$null
if ($existing) {
    docker rm -f $Container | Out-Null
    if ($LASTEXITCODE -eq 0) { Pass "removed previous container $Container" } else { Fail "could not remove container $Container" }
} else { Note "no previous container named $Container" }

# --env-file hands the key over without it ever appearing on a command line.
$cid = docker run -d --name $Container -p 5678:5678 `
    --env-file $EnvFile `
    -e N8N_BLOCK_ENV_ACCESS_IN_NODE=false `
    -e N8N_DEFAULT_BINARY_DATA_MODE=default `
    -e "INGESTION_BASE_URL=http://host.docker.internal:$Port" `
    -e GENERIC_TIMEZONE=Asia/Karachi `
    -e TZ=Asia/Karachi `
    -v n8n_data:/home/node/.n8n `
    $Image
if ($LASTEXITCODE -ne 0 -or -not $cid) { Fail 'docker run failed (see the message above)' }
Pass "started $Container ($($cid.Substring(0,12))) → http://localhost:5678"

# ---------------------------------------------------------------- [c] -------
Step 'c' 'Container really has the key'
$inside = $null
for ($i = 0; $i -lt 10 -and -not $inside; $i++) {
    $inside = docker exec $Container printenv INGESTION_API_KEY 2>$null
    if (-not $inside) { Start-Sleep -Milliseconds 500 }
}
$insideBase = docker exec $Container printenv INGESTION_BASE_URL 2>$null
if ($inside -and ($inside.Trim() -ceq $ApiKey)) { Pass 'INGESTION_API_KEY inside the container: MATCH with .env.local' }
else { Fail 'INGESTION_API_KEY inside the container: MISMATCH (or missing)' 'Check .env.local has one INGESTION_API_KEY=... line with no quotes or spaces.' }
if ($insideBase -eq "http://host.docker.internal:$Port") { Pass "INGESTION_BASE_URL inside the container: $insideBase" }
else { Fail "INGESTION_BASE_URL inside the container is '$insideBase'" }
$inside = $null

# ---------------------------------------------------------------- [d] -------
Step 'd' "Start the service on 0.0.0.0:$Port in the background"
New-Item -ItemType Directory -Force (Join-Path $Root 'data') | Out-Null
$svcArgs = @('run_demo.py', '--serve-only', '--keep-data', '--bind', '0.0.0.0', '--port', "$Port", '--vertical', $Vertical)
$treePid = Start-Detached $Python $svcArgs @{ INGESTION_API_KEY = $ApiKey } $UpLog
Set-Content -Path $PidFile -Value $treePid -Encoding ascii
Pass "launched (run_demo.py PID $treePid → $PidFile)"
Note "run_demo output: $UpLog"
Note "uvicorn log:     $SvcLog"

# ---------------------------------------------------------------- [e] -------
Step 'e' "Wait for http://127.0.0.1:$Port/health"
$deadline = (Get-Date).AddSeconds($HealthTimeoutSec)
$health = $null
while (-not $health -and (Get-Date) -lt $deadline) {
    $health = Test-Health $Port
    if (-not $health) {
        if (-not (Get-Process -Id $treePid -ErrorAction SilentlyContinue)) { break }   # died early
        Start-Sleep -Milliseconds 700
    }
}
if ($health) {
    Pass "healthy: $health"
} else {
    Write-Host "  FAIL  no /health answer within $HealthTimeoutSec s" -ForegroundColor Red
    foreach ($log in @($UpLog, $SvcLog)) {
        if (Test-Path $log) {
            Write-Host "        --- last 30 lines of $log ---" -ForegroundColor Red
            Get-Content $log -Tail 30 | ForEach-Object { Write-Host "        $_" -ForegroundColor DarkGray }
        }
    }
    & (Join-Path $PSScriptRoot 'local-down.ps1') -KeepContainer | Out-Null
    exit 1
}

# ---------------------------------------------------------------- [f] -------
Step 'f' 'The test that matters: the container reaches the host service'
$fromContainer = docker exec $Container wget -qO- --timeout=5 "http://host.docker.internal:$Port/health" 2>$null
if ($LASTEXITCODE -eq 0 -and $fromContainer) {
    Pass "docker exec $Container wget http://host.docker.internal:$Port/health → $fromContainer"
} else {
    Fail "the container cannot reach http://host.docker.internal:$Port" @(
        'The service answers on 127.0.0.1 but not from Docker: this is almost always Windows Firewall',
        'blocking inbound connections to python.exe on the Docker/WSL virtual adapter.',
        '',
        'Allow it on Private networks only (PowerShell as Administrator):',
        "  New-NetFirewallRule -DisplayName 'Inbox Document Router :$Port' -Direction Inbound -Protocol TCP -LocalPort $Port -Profile Private -Action Allow",
        'or Windows Security → Firewall & network protection → Allow an app through firewall →',
        '  Change settings → Allow another app → .venv\Scripts\python.exe → tick Private only.',
        '',
        'If it is still refused, the Docker/WSL adapter may be on the Public profile — check',
        '  Get-NetConnectionProfile   and move "vEthernet (WSL)" to Private with',
        "  Set-NetConnectionProfile -InterfaceAlias 'vEthernet (WSL)' -NetworkCategory Private",
        'Then rerun this script (the service is still running; local-down.ps1 stops it).'
    )
}

# ---------------------------------------------------------------- [g] -------
Step 'g' 'Export the corpus attachments as real files'
$exp = Invoke-WithEnv $Python @('tools\export_corpus_attachments.py', '--vertical', $Vertical) @{}
if ($exp.ExitCode -ne 0) { Fail 'export failed' ($exp.Output -split "`n" | Select-Object -Last 8) }
$summary = ($exp.Output -split "`n" | Where-Object { $_ -match 'file\(s\) written' } | Select-Object -First 1).Trim()
Pass $summary

$exportRoot = Join-Path $Root "data\sample-attachments\$Vertical"
$pick = $null
foreach ($meta in (Get-ChildItem -Path $exportRoot -Recurse -Filter email.json | Sort-Object FullName)) {
    $j = Get-Content $meta.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
    if (@($j.attachments).Count -ge 2) { $pick = @{ Dir = $meta.DirectoryName; Json = $j }; break }
}
if (-not $pick) { Fail 'no exported email has two or more attachments' }
$PickDir = $pick.Dir; $PickId = $pick.Json.corpus_id; $PickSubject = $pick.Json.subject
$PickFiles = @($pick.Json.attachments | ForEach-Object { $_.filename })
Write-Host ''
Write-Host "  Use THIS folder for the first test email ($PickId):" -ForegroundColor White
Write-Host "    folder : $PickDir"
Write-Host "    subject: $PickSubject"
Write-Host "    attach : $($PickFiles -join ', ')"

# ---------------------------------------------------------------- [h] -------
Step 'h' 'Probe /ingest/email with the exact n8n payload shape (key sent as x-api-key)'
$probeArgs = @('tools\n8n_payload_probe.py', '--vertical', $Vertical, '--email', $PickId)
if ($TestSender) { $probeArgs += @('--from', $TestSender) }
$probe = Invoke-WithEnv $Python $probeArgs @{ INGESTION_API_KEY = $ApiKey; INGESTION_BASE_URL = "http://127.0.0.1:$Port" }
$lines = $probe.Output -split "`r?`n"
$http = ($lines | Where-Object { $_ -match '^HTTP \d+' } | Select-Object -First 1)
$statusLine = ($lines | Where-Object { $_ -match '^status=' } | Select-Object -First 1)
$gmailLine = ($lines | Where-Object { $_ -match '^gmail\.add_labels=' } | Select-Object -First 1)
if ($probe.ExitCode -eq 0 -and $http -match '^HTTP 200') {
    Pass "$http"
    Pass "$statusLine"
    Pass "$gmailLine"
    if ($statusLine -match 'status=rejected') {
        Warn "the service rejected the sender '$TestSender' — is it in intake.allowed_senders? POST /admin/reload-rules after editing rules.yaml."
    }
} else {
    Fail "probe did not get HTTP 200 ($http)" ($lines | Select-Object -Last 12)
}

# ---------------------------------------------------------------- [i] -------
$senderShown = if ($TestSender) { $TestSender } else { '<TEST_SENDER — fill it in .env.local and rerun>' }
Write-Host ''
Write-Host '============================================================================' -ForegroundColor White
Write-Host ' READY. Service on 0.0.0.0:' -NoNewline -ForegroundColor White; Write-Host "$Port" -ForegroundColor White
Write-Host " dashboard  http://127.0.0.1:$Port      n8n  http://localhost:5678" -ForegroundColor White
Write-Host " stop everything:  .\tools\local-down.ps1" -ForegroundColor White
Write-Host '============================================================================' -ForegroundColor White
Write-Host ''
Write-Host ' Manual steps (once per mailbox):' -ForegroundColor Cyan
Write-Host ''
Write-Host ' 1. Create the four Gmail labels in the WATCHED mailbox, spelled exactly:'
Write-Host '      Remittance/Processed'
Write-Host '      Remittance/Partial'
Write-Host '      Remittance/Needs-Review'
Write-Host '      Remittance/Failed'
Write-Host '    (Gmail → Settings → Labels → Create new label; nest the last part under "Remittance".)'
Write-Host ''
Write-Host ' 2. Import the workflow at http://localhost:5678  (Workflows → ⋯ → Import from File):'
Write-Host "      $Workflow"
Write-Host '    Then pick the Gmail credential on the trigger AND on all three Gmail nodes'
Write-Host '    (Label the thread · Mark read · Label for review). Both Slack nodes stay disabled.'
Write-Host ''
Write-Host ' 3. Label ids. Add a temporary Gmail node: Resource "Label", Operation "Get Many",'
Write-Host '    Return All on, Execute step. Copy the four ids into LABEL_IDS in the node'
Write-Host '    "Resolve Gmail label ids", one line per label, then delete the temporary node:'
Write-Host '      const LABEL_IDS = {'
Write-Host '        "Remittance/Processed":    "Label_…",'
Write-Host '        "Remittance/Partial":      "Label_…",'
Write-Host '        "Remittance/Needs-Review": "Label_…",'
Write-Host '        "Remittance/Failed":       "Label_…",'
Write-Host '      };'
Write-Host ''
Write-Host " 4. Send a test email FROM  $senderShown  to the watched mailbox with these attached:"
foreach ($f in $PickFiles) { Write-Host "      $(Join-Path $PickDir $f)" }
Write-Host "    subject: $PickSubject"
Write-Host '    In n8n press "Execute workflow" (manual) BEFORE activating it. Open the output of'
Write-Host '    "Build ingest payload": from must be a plain address string, and each'
Write-Host '    attachments[].content_base64 real base64 (a PDF starts "JVBERi0"), not empty and'
Write-Host '    not "filesystem-v2:…". Keep the trigger on Simplify OFF — Simplify ON never'
Write-Host '    downloads attachments. Then activate.'
Write-Host ''
Write-Host ' Gmail facts: addLabels wants label IDs, never names (that is what step 3 is for), and a' -ForegroundColor Yellow
Write-Host ' -label: clause naming a label that does not exist makes Gmail search return NOTHING —' -ForegroundColor Yellow
Write-Host ' so the shipped trigger query has no -label: exclusions; the service answers' -ForegroundColor Yellow
Write-Host ' status=duplicate on a replay instead. The local copy polls Read Status "both", so' -ForegroundColor Yellow
Write-Host ' sending from the watched mailbox itself also works.' -ForegroundColor Yellow
Write-Host ''
$ApiKey = $null
exit 0
