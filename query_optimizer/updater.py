"""Updates with rollback: install a new version from a release zip without touching configuration and data, keep a backup of the
running version, check the new one starts, and go back automatically (or on request) if it does not.

Never touched: config.json (and its .bak), data/, backups/, .venv/. Everything else is replaced, and files of the old version that
the new one no longer ships are removed (otherwise a removed module could shadow a new one)."""
from __future__ import annotations

import io
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

KEEP_TOP = {"config.json", "config.json.bak", "data", "backups", ".venv", "servers.json", ".git", "__pycache__", ".pytest_cache"}
CODE_EXT = {".py", ".js", ".html", ".css", ".bat", ".ps1", ".md", ".json", ".txt", ".sh", ".svg", ".png", ".ico", ".webmanifest"}
MAX_ZIP_MB = 80
_VER = re.compile(r'__version__\s*=\s*"([^"]+)"')


class UpdateError(Exception):
    pass


def _vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v))


def read_version(root: Path) -> str:
    p = Path(root) / "query_optimizer" / "__init__.py"
    m = _VER.search(p.read_text(encoding="utf-8")) if p.exists() else None
    return m.group(1) if m else "?"


def _is_kept(rel: Path) -> bool:
    return rel.parts[0] in KEEP_TOP or "__pycache__" in rel.parts


def code_files(root: Path) -> list[Path]:
    root = Path(root)
    out = []
    for p in root.rglob("*"):
        if p.is_file():
            rel = p.relative_to(root)
            if not _is_kept(rel) and (p.suffix.lower() in CODE_EXT):
                out.append(rel)
    return out


def inspect_zip(data: bytes | Path) -> dict:
    """Validate a release zip. Returns {version, prefix, names}. Raises UpdateError."""
    raw = data if isinstance(data, bytes) else Path(data).read_bytes()
    if len(raw) > MAX_ZIP_MB * 1048576:
        raise UpdateError(f"il file è troppo grande (oltre {MAX_ZIP_MB} MB)")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise UpdateError("non è un file zip valido") from None
    names = [n for n in z.namelist() if not n.endswith("/")]
    for n in names:
        if n.startswith("/") or ".." in Path(n).parts or re.match(r"^[A-Za-z]:", n):
            raise UpdateError(f"percorso non sicuro nello zip: {n}")
    init = [n for n in names if n.endswith("query_optimizer/__init__.py")]
    if len(init) != 1:
        raise UpdateError("lo zip non contiene il monitor (manca query_optimizer/__init__.py)")
    prefix = init[0][: -len("query_optimizer/__init__.py")]
    m = _VER.search(z.read(init[0]).decode("utf-8", "replace"))
    if not m:
        raise UpdateError("versione non trovata nello zip")
    for must in ("query_optimizer/app.py", "query_optimizer/collector.py"):
        if prefix + must not in names:
            raise UpdateError(f"lo zip è incompleto (manca {must})")
    return {"version": m.group(1), "prefix": prefix, "names": names, "raw": raw}


def backup(root: Path, with_db: bool = False) -> Path:
    """Zip of the running version + config.json (restored together on rollback). Kept in backups/, readable by the owner only."""
    root = Path(root)
    bdir = root / "backups"
    bdir.mkdir(exist_ok=True)
    name = f"qoa-{read_version(root)}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    path = bdir / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in code_files(root):
            z.write(root / rel, str(rel).replace("\\", "/"))
        for extra in ("config.json",):
            if (root / extra).exists():
                z.write(root / extra, extra)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    if with_db:
        for f in (root / "data").glob("monitor*.sqlite"):
            dst = bdir / f"{path.stem}-{f.name}"
            src, out = sqlite3.connect(f), sqlite3.connect(dst)
            with out:
                src.backup(out)
            src.close(); out.close()
    return path


def list_backups(root: Path) -> list[dict]:
    bdir = Path(root) / "backups"
    res = []
    for p in sorted(bdir.glob("qoa-*.zip"), reverse=True) if bdir.exists() else []:
        m = re.match(r"qoa-(.+?)-(\d{8}-\d{6})\.zip$", p.name)
        if m:
            res.append({"name": p.name, "version": m.group(1), "when": m.group(2), "size_mb": round(p.stat().st_size / 1048576, 1)})
    return res


def _install_tree(root: Path, files: dict[str, bytes]) -> None:
    """Replace the code with `files` (relative path -> content): stage first, then move; remove files the new tree no longer has."""
    root = Path(root)
    stage = Path(tempfile.mkdtemp(prefix="qoa-stage-", dir=root))
    try:
        for rel, content in files.items():
            t = stage / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(content)
        old = {str(p).replace("\\", "/") for p in code_files(root)}
        for rel in files:
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / rel, dst)
        for rel in old - set(files):
            try:
                (root / rel).unlink()
            except OSError:
                pass
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def smoke(root: Path, timeout: int = 90) -> tuple[bool, str]:
    """The new code must at least import (app, collector, every module the dashboard needs)."""
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, '.'); import query_optimizer.app"], cwd=str(root), capture_output=True, text=True, timeout=timeout)
    return r.returncode == 0, (r.stderr or r.stdout)[-400:]


EXE_MSG = "QOA gira come QOA.exe: il codice è dentro l'exe. Per aggiornare scarica il nuovo QOA.exe e sostituiscilo (config.json e data/ restano)."


def apply(root: Path, data: bytes | Path, force: bool = False, with_db: bool = False, check=smoke) -> dict:
    from .frozen import FROZEN
    if FROZEN:
        raise UpdateError(EXE_MSG)
    root = Path(root)
    info = inspect_zip(data)
    cur = read_version(root)
    if not force and _vkey(info["version"]) <= _vkey(cur):
        raise UpdateError(f"la versione nello zip ({info['version']}) non è più recente di quella installata ({cur})")
    bpath = backup(root, with_db)
    z = zipfile.ZipFile(io.BytesIO(info["raw"]))
    files = {}
    for n in info["names"]:
        rel = n[len(info["prefix"]):]
        if not rel or _is_kept(Path(rel)) or Path(rel).suffix.lower() not in CODE_EXT:
            continue
        files[rel] = z.read(n)
    _install_tree(root, files)
    ok, msg = check(root)
    if not ok:
        rollback(root, bpath.name)
        return {"ok": False, "rolled_back": True, "from": info["version"], "to": cur, "error": f"la nuova versione non parte, ripristinata la {cur}: {msg.strip()[-300:]}", "backup": bpath.name}
    return {"ok": True, "from": cur, "to": info["version"], "backup": bpath.name, "restart_required": True}


def rollback(root: Path, name: str | None = None) -> dict:
    from .frozen import FROZEN
    if FROZEN and name is None:
        raise UpdateError(EXE_MSG)
    root = Path(root)
    bs = list_backups(root)
    if not bs:
        raise UpdateError("nessun backup disponibile")
    pick = next((b for b in bs if b["name"] == name), None) if name else bs[0]
    if not pick or Path(pick["name"]).name != pick["name"]:
        raise UpdateError("backup non trovato")
    z = zipfile.ZipFile(root / "backups" / pick["name"])
    files = {n: z.read(n) for n in z.namelist() if not n.endswith("/") and n != "config.json" and Path(n).suffix.lower() in CODE_EXT and not _is_kept(Path(n))}
    before = read_version(root)
    _install_tree(root, files)
    return {"ok": True, "from": before, "to": read_version(root), "backup": pick["name"], "restart_required": True}
