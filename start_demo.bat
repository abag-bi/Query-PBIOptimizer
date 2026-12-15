@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat
start "" /min python open_browser.py
python -m query_optimizer --demo
