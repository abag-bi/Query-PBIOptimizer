"""v9.9: pagine della dashboard senza sorprese.

Il controllo vero in un browser è in tests/pages/check_pages.py (gira in CI, serve Playwright). Qui, senza browser e senza node:
ogni funzione chiamata negli script di una pagina deve essere definita da qualche parte. La 9.7.0 aveva tolto relTag
lasciando la chiamata in incidents.js, e la pagina Incidenti si rompeva solo con un job in corso."""
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).parent.parent / "query_optimizer" / "static"
# parole che precedono una parentesi senza essere chiamate, e funzioni che il browser ha già
KNOWN = set("""if for while switch catch function return typeof await async new of in delete void throw else do case yield super import instanceof
alert confirm prompt fetch setTimeout setInterval clearTimeout clearInterval requestAnimationFrame cancelAnimationFrame queueMicrotask
parseFloat parseInt isNaN isFinite Number String Boolean Array Object Date Math JSON Map Set WeakMap WeakSet Promise Error RegExp Symbol Intl
Blob File FileReader URL URLSearchParams Uint8Array Notification Event CustomEvent FormData AbortController TextDecoder TextEncoder Image
ResizeObserver MutationObserver IntersectionObserver EventSource WebSocket Audio Option BroadcastChannel
matchMedia getComputedStyle addEventListener removeEventListener dispatchEvent scrollTo scrollBy open close print focus
atob btoa escape unescape encodeURIComponent decodeURIComponent encodeURI decodeURI structuredClone Chart""".split())
IDENT = r"[A-Za-z_$][\w$]*"


def code_only(js: str) -> str:
    """Toglie commenti, testi e espressioni regolari; tiene il codice, anche quello dentro ${...}."""
    out, i, n = [], 0, len(js)
    stack = []          # profondità delle graffe per ogni ${ ancora aperto
    template = False
    while i < n:
        c = js[i]
        if template:
            if c == "\\":
                i += 2
            elif c == "`":
                template, i = False, i + 1
                out.append('""')
            elif js.startswith("${", i):
                template, i = False, i + 2
                stack.append(0)
                out.append(" ( ")
            else:
                i += 1
            continue
        if js.startswith("//", i):
            j = js.find("\n", i)
            i = n if j < 0 else j
        elif js.startswith("/*", i):
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "'\"":
            i += 1
            while i < n and js[i] != c and js[i] != "\n":
                i += 2 if js[i] == "\\" else 1
            i += 1
            out.append('""')
        elif c == "`":
            template, i = True, i + 1
        elif c == "/" and re.search(r"(^|[=(,:;!&|?{}\[+\-*%<>~^]|\breturn|\btypeof)\s*$", "".join(out[-12:])):
            i += 1
            cls = False
            while i < n and js[i] != "\n" and (cls or js[i] != "/"):
                if js[i] == "\\":
                    i += 1
                elif js[i] in "[]":
                    cls = js[i] == "["
                i += 1
            i += 1
            out.append("0")
        elif stack and c == "{":
            stack[-1] += 1
            out.append(c)
            i += 1
        elif stack and c == "}":
            if stack[-1] == 0:
                stack.pop()
                template = True
                out.append(" ) ")
            else:
                stack[-1] -= 1
                out.append(c)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def defined(code: str) -> set[str]:
    """Tutti i nomi che sembrano definiti: di manica larga, per non dare falsi allarmi."""
    names = set(re.findall(rf"\b(?:function\*?|class)\s+({IDENT})", code))
    names |= set(re.findall(rf"({IDENT})\s*(?:=(?![=>])|:)", code))                      # x = …, window.x = …, {x: …}
    names |= set(re.findall(rf"({IDENT})\s*=>", code))                                    # x => …
    groups = re.findall(r"\(((?:[^()]|\([^()]*\))*)\)\s*(?:=>|\{)", code)                 # parametri e metodi «x(a) {»
    groups += re.findall(r"\b(?:const|let|var)\s*[\[{]([^=;]*)[\]}]\s*(?:=|of\b|in\b)", code)   # destrutturazione
    for g in groups:
        names |= set(re.findall(IDENT, g))
    names |= set(re.findall(rf"(?<![\w$.])({IDENT})\s*\((?:[^()]|\([^()]*\))*\)\s*\{{", code))   # metodi abbreviati
    for decl in re.findall(r"\b(?:const|let|var)\s+([^;\n]*)", code):                     # const a = 1, b = 2
        names |= set(re.findall(rf"(?:^|,)\s*({IDENT})", decl))
    return names


def undefined_calls(sources: dict[str, str]) -> list[str]:
    codes = {name: code_only(src) for name, src in sources.items()}
    known = KNOWN.union(*(defined(c) for c in codes.values()))
    return sorted({f"{name}: {f}()" for name, c in codes.items()
                   for f in re.findall(rf"(?<![\w$.#])({IDENT})\(", c.replace("...", " ")) if f not in known})


def page_sources(page: str) -> dict[str, str]:
    """Gli script di una pagina: quelli dentro l'HTML e i file di /static che carica."""
    html = (STATIC / page).read_text(encoding="utf-8")
    out = {f"{page} (script {i})": s for i, s in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S))}
    for src in re.findall(r'<script src="([^"]+)"', html):
        name = src.rsplit("/", 1)[1]
        name = "m-tools.js" if src == "/m/tools.js" else name
        if name != "chart.umd.js":
            out[name] = (STATIC / name).read_text(encoding="utf-8")
    return out


@pytest.mark.parametrize("page", ["index.html", "pbi.html", "m.html"])
def test_every_called_function_exists(page):
    assert undefined_calls(page_sources(page)) == []


def test_the_static_check_sees_a_removed_function():
    src = {"a.js": "const list = l => l.map(x => `<b title=\"${esc(x)}\">${relTag(x)}</b>`);\nfunction esc(s) { return s.replace(/['(]/g, ''); }  // foo()"}
    assert undefined_calls(src) == ["a.js: relTag()"]
