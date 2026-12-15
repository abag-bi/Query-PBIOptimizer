@echo off
cd /d "%~dp0"
python -m venv .venv
call .venv\Scripts\activate.bat
pip install -r requirements.txt
if not exist config.json copy config.example.json config.json
echo.
echo Setup completato. Avvia con start_dashboard.bat (o start_demo.bat per provarlo senza SQL Server).
pause
