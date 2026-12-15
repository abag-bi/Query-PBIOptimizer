@echo off
rem Impostazioni, password, diagnosi e servizio: un solo programma.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python manage.py %*
