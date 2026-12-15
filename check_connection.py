"""Diagnostica connessione SQL Server: prova varianti e dice quale funziona.
Uso:  .venv\\Scripts\\python.exe check_connection.py [server]"""
import sys, time
import pyodbc

server = sys.argv[1] if len(sys.argv) > 1 else "AMLSQLBI"
print("Driver installati:", [d for d in pyodbc.drivers() if "SQL Server" in d])
variants = []
for drv in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server"):
    if drv not in pyodbc.drivers():
        continue
    for enc in ("", "Encrypt=no;", "Encrypt=yes;", "Encrypt=optional;"):
        if drv.endswith("17 for SQL Server") and enc == "Encrypt=optional;":
            continue
        variants.append((drv, enc))
SETS = ("SET DEADLOCK_PRIORITY LOW", "SET LOCK_TIMEOUT 3000", "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
for drv, enc in variants:
    cs = f"DRIVER={{{drv}}};SERVER={server};Trusted_Connection=yes;TrustServerCertificate=yes;{enc}ConnectRetryCount=0;"
    tag = f"{drv.split()[2]} {enc or '(default)'}"
    try:
        c = pyodbc.connect(cs, autocommit=True, timeout=10)
        cur = c.cursor()
        cur.execute("SELECT @@SERVERNAME, SUSER_SNAME()")
        print(f"[OK ] {tag}: connessione e SELECT ok ->", tuple(cur.fetchone()))
        for s in SETS:
            try:
                cur.execute(s); print(f"      {s}: ok")
            except Exception as e:
                print(f"      {s}: ERRORE {str(e)[:120]}")
        for q in ("SELECT COUNT(*) FROM sys.dm_exec_requests", "SELECT TOP 1 cntr_value FROM sys.dm_os_performance_counters"):
            try:
                cur.execute(q); cur.fetchall(); print(f"      {q}: ok")
            except Exception as e:
                print(f"      {q}: ERRORE {str(e)[:160]}")
        c.close()
    except Exception as e:
        print(f"[ERR] {tag}: {str(e)[:200]}")
