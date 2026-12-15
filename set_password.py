"""Compatibilita': usa  python manage.py password"""
import subprocess, sys
from pathlib import Path
sys.exit(subprocess.call([sys.executable, str(Path(__file__).parent / "manage.py"), "password"]))
