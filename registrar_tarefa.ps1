# =============================================================================
# registrar_tarefa.ps1
# Registra uma Tarefa Agendada do Windows para executar run_all.py
# nos horarios configurados (mesma funcao do Docker + SCHEDULE_TIMES).
#
# COMO USAR:
#   1. Abra o PowerShell como ADMINISTRADOR
#   2. Navegue até a pasta do projeto:
#        cd "C:\caminho\do\projeto"
#   3. Execute:
#        powershell -ExecutionPolicy Bypass -File registrar_tarefa.ps1
# =============================================================================

$NomeTarefa   = "OmieSupabase-ETL"
$Descricao    = "Executa os scripts de atualizacao de dados (substitui o Docker)"

# Pasta onde este script esta (= raiz do projeto)
$PastaProjeto = Split-Path -Parent $MyInvocation.MyCommand.Path

# Detecta o Python disponivel (venv local tem prioridade)
$CandidatosPython = @(
    (Join-Path $PastaProjeto ".venv\Scripts\python.exe"),
    (Join-Path $PastaProjeto "venv\Scripts\python.exe"),
    "python.exe"
)
$PythonExe = $null
foreach ($c in $CandidatosPython) {
    if (Test-Path $c -ErrorAction SilentlyContinue) {
        $PythonExe = $c
        break
    }
}
if (-not $PythonExe) {
    # Ultimo recurso: python no PATH (ignora stub do Windows Store)
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") {
        $PythonExe = $cmd.Source
    }
}
if (-not $PythonExe) {
    # Tenta localizacoes comuns de instalacao do Python
    $locais = @(
        "C:\Python311\python.exe",
        "C:\Python310\python.exe",
        "C:\Python39\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python39\python.exe"
    )
    foreach ($l in $locais) {
        if (Test-Path $l) { $PythonExe = $l; break }
    }
}
if (-not $PythonExe) {
    Write-Error "Python nao encontrado. Instale o Python em C:\Python311 ou crie um .venv na pasta do projeto."
    exit 1
}
if ($PythonExe -like "*WindowsApps*") {
    Write-Error "O Python detectado e o stub do Windows Store ($PythonExe) e nao funciona em tarefas agendadas. Instale o Python diretamente em python.org."
    exit 1
}

Write-Host "Python detectado: $PythonExe"

$ScriptPrincipal = Join-Path $PastaProjeto "run_all.py"
$Argumentos      = "`"$ScriptPrincipal`" --lookback-days 15 --delay-seconds 20"

# Horarios de execucao (edite conforme necessario)
$Horarios = @("06:30", "12:00")

# Remove tarefa anterior se existir
if (Get-ScheduledTask -TaskName $NomeTarefa -ErrorAction SilentlyContinue) {
    Write-Host "Removendo tarefa anterior '$NomeTarefa'..."
    Unregister-ScheduledTask -TaskName $NomeTarefa -Confirm:$false
}

# Monta os triggers (um por horario)
$Triggers = @()
foreach ($h in $Horarios) {
    $hora, $minuto = $h -split ":"
    $Triggers += New-ScheduledTaskTrigger -Daily -At "$($hora):$($minuto)"
}

# Acao: executa python run_all.py a partir da pasta do projeto
$Acao = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument $Argumentos `
    -WorkingDirectory $PastaProjeto

# Configuracoes: roda mesmo sem usuario logado, nao para se ficar em espera
$Settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -MultipleInstances IgnoreNew

# Tenta registrar como SYSTEM; se negar permissao, usa o usuario atual
$PrincipalSystem = New-ScheduledTaskPrincipal `
    -UserId "SYSTEM" `
    -LogonType ServiceAccount `
    -RunLevel Highest

$registrado = $false
try {
    Register-ScheduledTask `
        -TaskName $NomeTarefa `
        -Description $Descricao `
        -Trigger $Triggers `
        -Action $Acao `
        -Settings $Settings `
        -Principal $PrincipalSystem `
        -Force `
        -ErrorAction Stop | Out-Null
    $registrado = $true
    Write-Host "Modo: SYSTEM (roda mesmo sem usuario logado)" -ForegroundColor Green
} catch {
    Write-Warning "Nao foi possivel usar SYSTEM: $($_.Exception.Message)"
    Write-Host "Usando usuario atual: $env:USERDOMAIN\$env:USERNAME" -ForegroundColor Yellow
    $PrincipalUser = New-ScheduledTaskPrincipal `
        -UserId "$env:USERDOMAIN\$env:USERNAME" `
        -LogonType Interactive `
        -RunLevel Highest
    Register-ScheduledTask `
        -TaskName $NomeTarefa `
        -Description $Descricao `
        -Trigger $Triggers `
        -Action $Acao `
        -Settings $Settings `
        -Principal $PrincipalUser `
        -Force | Out-Null
    $registrado = $true
    Write-Host "Modo: usuario logado (requer que $env:USERNAME esteja conectado)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Tarefa '$NomeTarefa' registrada com sucesso!" -ForegroundColor Green
Write-Host "Horarios: $($Horarios -join ', ')" -ForegroundColor Cyan
Write-Host "Python: $PythonExe" -ForegroundColor Cyan
Write-Host "Projeto: $PastaProjeto" -ForegroundColor Cyan
Write-Host ""
Write-Host "Para testar agora (sem esperar o horario):"
Write-Host "  Start-ScheduledTask -TaskName '$NomeTarefa'" -ForegroundColor Yellow
Write-Host ""
Write-Host "Para remover a tarefa:"
Write-Host "  Unregister-ScheduledTask -TaskName '$NomeTarefa' -Confirm:`$false" -ForegroundColor Yellow
