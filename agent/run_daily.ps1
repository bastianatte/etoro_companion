# Giro giornaliero del trader autonomo. Lanciato dall'Utilità di pianificazione di Windows.
# Log in logs\AAAA-MM-GG.log ; diario in journal\AAAA-MM-GG.md
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
# L'Utilità di pianificazione non carica il profilo: senza questo "python" apre l'alias del Microsoft Store
$conda = "$env:USERPROFILE\anaconda3"
$env:Path = "$conda;$conda\Library\mingw-w64\bin;$conda\Library\usr\bin;$conda\Library\bin;$conda\Scripts;$env:Path"
New-Item -ItemType Directory -Force "$root\logs" | Out-Null
$today = Get-Date -Format 'yyyy-MM-dd'
$log = "$root\logs\$today.log"

# il diario del giorno viene creato qui: l'agente può solo modificare file esistenti in journal/
New-Item -ItemType Directory -Force "$root\journal" | Out-Null
$diary = "$root\journal\$today.md"
if (-not (Test-Path $diary)) { "# Diario $today`n" | Out-File -Encoding utf8 $diary }

if (Test-Path "$root\STOP") {
    "$(Get-Date -Format s) File STOP presente: giro saltato." | Out-File -Append -Encoding utf8 $log
    # i grafici del giorno si creano comunque
    python -m trader.cli record 2>&1 | Out-File -Append -Encoding utf8 $log
    exit 0
}

# token di lunga durata per i lavori automatici (claude setup-token), salvato in .env
foreach ($line in Get-Content -Encoding utf8 "$root\.env") {
    if ($line -match '^\s*CLAUDE_CODE_OAUTH_TOKEN\s*=\s*(.+)$') { $env:CLAUDE_CODE_OAUTH_TOKEN = $Matches[1].Trim() }
}

$prompt = Get-Content -Raw -Encoding utf8 "$root\agent\DAILY_PROMPT.md"
$claude = "$env:USERPROFILE\.local\bin\claude.exe"

"=== $(Get-Date -Format s) inizio giro ===" | Out-File -Append -Encoding utf8 $log
& $claude -p "Esegui il giro giornaliero di oggi ($(Get-Date -Format 'yyyy-MM-dd'))." `
    --append-system-prompt $prompt `
    --permission-mode dontAsk `
    --allowedTools "WebSearch" "WebFetch" "Bash(python -m trader.cli:*)" "Read" "Glob" "Grep" "Edit(journal/**)" `
    --disallowedTools "Read(./.env)" "Read(**/.env)" `
    --no-session-persistence 2>&1 | Out-File -Append -Encoding utf8 $log
"=== $(Get-Date -Format s) fine giro (exit $LASTEXITCODE) ===" | Out-File -Append -Encoding utf8 $log

# istantanea del giorno + grafici (grafici\AAAA-MM-GG.html), indipendente dall'agente
python -m trader.cli record 2>&1 | Out-File -Append -Encoding utf8 $log
