"""v9.9: apre ogni pagina di QOA in un browser vero (dati demo) e fallisce se qualcosa è rotto.

Non lo raccoglie pytest (il nome non inizia con test_). Uso:  python tests/pages/check_pages.py
Serve `pip install playwright` e `playwright install chromium` (oppure QOA_CHROMIUM = percorso di un Chromium)."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
# testi che, se visibili in pagina, sono sempre un errore
BAD_TEXT = re.compile(r"Impossibile caricare|is not defined|\bundefined\b|\bNaN\b|\[object Object\]")
# errori di console che non dicono niente in più: le risposte HTTP le controlliamo a parte
TRIVIAL = ("Failed to load resource", "favicon", "ERR_ABORTED", "ResizeObserver loop")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get_json(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # mai dal proxy di sistema
    with opener.open(url, timeout=10) as r:
        return json.loads(r.read())


def wait_job(base: str, proc: subprocess.Popen, seconds: float = 60) -> None:
    """Aspetta che il monitor demo abbia un job in corso, con la sua previsione: molte pagine cambiano proprio allora."""
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError("QOA si è chiuso all'avvio")
        try:
            if (get_json(base + "/api/live") or {}).get("jobs") and get_json(base + "/api/forecast")["jobs"]:
                return
        except Exception:  # noqa: BLE001 - non è ancora su
            pass
        time.sleep(0.5)
    raise RuntimeError("nessun job in corso entro %d secondi" % seconds)


class Watch:
    """Raccoglie i problemi di una scheda del browser. `where` dice quale pagina è aperta."""

    def __init__(self, page, problems: list[str]):
        self.page, self.problems, self.where, self.busy = page, problems, "avvio", set()
        page.on("pageerror", lambda e: self.add(f"errore JavaScript: {e}"))
        page.on("console", lambda m: m.type == "error" and not any(t in m.text for t in TRIVIAL) and self.add(f"errore in console: {m.text[:300]}"))
        page.on("request", lambda r: self.busy.add(r))
        page.on("requestfinished", lambda r: self.busy.discard(r))
        page.on("requestfailed", lambda r: self.busy.discard(r))
        page.on("response", lambda r: r.status >= 500 and self.add(f"HTTP {r.status} da {r.url.split('?')[0]}"))

    def add(self, text: str) -> None:
        line = f"{self.where}: {text}"
        if line not in self.problems:
            self.problems.append(line)

    def settle(self, quiet: float = 0.2, timeout: float = 6) -> None:
        """Aspetta che le chiamate siano finite (le pagine richiamano il server di continuo: basta una pausa breve)."""
        end, calm = time.time() + timeout, time.time()
        while time.time() < end:
            self.page.wait_for_timeout(50)
            if self.busy:
                calm = time.time()
            elif time.time() - calm >= quiet:
                return

    def check(self) -> None:
        self.settle()
        text = self.page.evaluate("document.body.innerText")
        for line in text.splitlines():
            if BAD_TEXT.search(line):
                self.add(f"testo visibile: {line.strip()[:200]}")


def open_page(context, problems, base, path, where):
    page = context.new_page()
    w = Watch(page, problems)
    w.where = where
    page.goto(base + path, wait_until="domcontentloaded")
    w.check()
    return page, w


def run_theme(browser, base: str, theme: str, problems: list[str]) -> int:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme=theme, service_workers="block")
    ctx.add_init_script(f"try{{localStorage.setItem('qoaTheme','{theme}')}}catch(e){{}}")
    count = 0

    page, w = open_page(ctx, problems, base, "/?scegli=1", f"[{theme}] scelta strumento")
    count += 1
    page.close()

    page, w = open_page(ctx, problems, base, "/sql", f"[{theme}] /sql")
    ids = page.evaluate("window.v7 && window.v7.pages ? window.v7.pages() : []")
    if not ids:
        w.add("il menu non dà l'elenco delle pagine (v7.pages)")
    for pid in ids:
        w.where = f"[{theme}] /sql pagina «{pid}»"
        page.evaluate("id => showTab(id)", pid)
        w.check()
        count += 1
    page.close()

    page, w = open_page(ctx, problems, base, "/pbi", f"[{theme}] /pbi")
    views = []
    for first in page.eval_on_selector_all("#side button[data-v]", "l => l.map(b => b.dataset.v)"):
        page.evaluate("v => PBI.show(v)", first)
        views += page.eval_on_selector_all("#main .tabs [data-t]", "l => l.map(b => b.dataset.t)") or [first]
    if not views:
        w.add("nessuna vista trovata nel menu Power BI")
    for v in views:
        w.where = f"[{theme}] /pbi vista «{v}»"
        page.evaluate("v => PBI.show(v)", v)
        w.check()
        count += 1
    page.close()

    page, w = open_page(ctx, problems, base, "/m/", f"[{theme}] /m/")
    for tab in page.eval_on_selector_all("nav button[data-tab]", "l => l.map(b => b.dataset.tab)"):
        w.where = f"[{theme}] /m/ scheda «{tab}»"
        page.click(f"nav button[data-tab='{tab}']")
        w.check()
        count += 1
    page.close()
    ctx.close()
    return count


def main() -> int:
    t0 = time.time()
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="qoa-pages-", ignore_cleanup_errors=True) as tmp:
        port = free_port()
        cfg = Path(tmp) / "config.json"
        cfg.write_text(json.dumps({"demo": True, "db_path": str(Path(tmp) / "demo.sqlite"), "port": port, "host": "127.0.0.1",
                                   "update_check": False, "history_backend": "off", "claude_backend": "off"}), encoding="utf-8")
        log = Path(tmp) / "qoa.log"
        with open(log, "wb") as out:
            proc = subprocess.Popen([sys.executable, "-m", "query_optimizer", "--config", str(cfg)], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                    env={**os.environ, "QOA_CONFIG": str(cfg)})
        base = f"http://127.0.0.1:{port}"
        count = 0
        try:
            wait_job(base, proc)
            with sync_playwright() as pw:
                exe = os.environ.get("QOA_CHROMIUM")
                browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
                for theme in ("dark", "light"):
                    count += run_theme(browser, base, theme, problems)
                browser.close()
        except Exception as e:  # noqa: BLE001 - anche il controllo che si rompe è un problema da dire
            problems.append(f"controllo interrotto: {type(e).__name__}: {str(e)[:400]}")
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if problems:
                print("--- ultime righe del log di QOA ---")
                print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
    print(f"Pagine aperte: {count} in {time.time() - t0:.0f} s")
    if problems:
        print(f"PROBLEMI ({len(problems)}):")
        for p in problems:
            print(" -", p)
        return 1
    print("Nessun problema.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
