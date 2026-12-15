# Registra il monitor come attivita' pianificata che parte ALL'AVVIO di Windows (anche senza login) con il TUO utente
# (necessario per l'autenticazione Windows verso SQL Server) e si riavvia da sola. Eseguire da PowerShell come amministratore.
param([string]$TaskName = "QueryOptimizerMonitor", [int]$Port = 8765, [string]$ExtraArgs = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $py)) { throw "Esegui prima setup.bat (manca .venv)." }
$cred = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" -Message "Password dell'utente con cui girera' il monitor (serve per l'accesso Windows a SQL Server)"
$arg = "supervisor.py --port $Port $ExtraArgs"
$action = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Attivita' '$TaskName' creata e avviata. Log: $root\data\monitor.log"
Write-Host "Stato: Get-ScheduledTask $TaskName | Get-ScheduledTaskInfo      Rimozione: .\uninstall_service.ps1"
