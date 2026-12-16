# Giro giornaliero del trader autonomo. Lanciato dall'Utilità di pianificazione di Windows.
# Log in logs\AAAA-MM-GG.log ; diario in journal\AAAA-MM-GG.md
# Exit code 1 = giro non riuscito (es. rete assente): l'Utilità di pianificazione lo riprova più tardi.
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
function Write-Log($msg) { "$(Get-Date -Format s) $msg" | Out-File -Append -Encoding utf8 $log }

# recupero di un giro perso (PC spento o in sospensione): mai nel weekend, mai due volte nello stesso giorno
if ((Get-Date).DayOfWeek -in 'Saturday', 'Sunday') { exit 0 }
if ((Test-Path $log) -and (Select-String -Path $log -Pattern 'fine giro \(exit 0\)' -Quiet)) { exit 0 }

# attende la rete fino a 10 minuti (dopo il risveglio dalla sospensione può servire qualche istante)
$online = $false
for ($i = 0; $i -lt 20; $i++) {
    try {
        [System.Net.Dns]::GetHostAddresses("public-api.etoro.com") | Out-Null
        [System.Net.Dns]::GetHostAddresses("api.anthropic.com") | Out-Null
        $online = $true; break
    } catch { Start-Sleep -Seconds 30 }
}
if (-not $online) {
    Write-Log "Rete non disponibile dopo 10 minuti: giro rimandato (nuovo tentativo automatico)."
    exit 1
}

# il diario del giorno viene creato qui: l'agente può solo modificare file esistenti in journal/
New-Item -ItemType Directory -Force "$root\journal" | Out-Null
$diary = "$root\journal\$today.md"
if (-not (Test-Path $diary)) { "# Diario $today`n" | Out-File -Encoding utf8 $diary }

if (Test-Path "$root\STOP") {
    Write-Log "File STOP presente: giro saltato."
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
$started = Get-Date

"=== $(Get-Date -Format s) inizio giro ===" | Out-File -Append -Encoding utf8 $log
& $claude -p "Esegui il giro giornaliero di oggi ($(Get-Date -Format 'yyyy-MM-dd')). Ora attuale: $(Get-Date -Format 'HH:mm') (ora italiana)." `
    --model opus --effort high --fallback-model sonnet `
    --append-system-prompt $prompt `
    --permission-mode dontAsk `
    --allowedTools "WebSearch" "WebFetch" "Bash(python -m trader.cli:*)" "Read" "Glob" "Grep" "Edit(journal/**)" `
    --disallowedTools "Read(./.env)" "Read(**/.env)" `
    --no-session-persistence 2>&1 | Out-File -Append -Encoding utf8 $log
$code = $LASTEXITCODE
"=== $(Get-Date -Format s) fine giro (exit $code) ===" | Out-File -Append -Encoding utf8 $log

# istantanea del giorno + grafici (grafici\AAAA-MM-GG.html), indipendente dall'agente
python -m trader.cli record 2>&1 | Out-File -Append -Encoding utf8 $log

if ($code -ne 0) { exit 1 }
exit 0
