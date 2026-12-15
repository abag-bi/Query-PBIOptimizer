@echo off
rem Installa il monitor come servizio all'avvio di Windows (richiede PowerShell come amministratore).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_service.ps1"
pause
