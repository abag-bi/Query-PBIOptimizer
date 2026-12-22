"""Ask Claude on demand (button in the dashboard): builds a prompt for an event/anomaly, lets Claude investigate with
the read-only monitoring tools, stores the structured diagnosis. Never triggered automatically. Two backends:

* cli - runs `claude -p` (Claude Code, uses your Claude login, no API key); the monitoring tools are attached
        through a temporary MCP config. Kill tools are explicitly denied.
* api - Anthropic Messages API with a local tool loop (needs ANTHROPIC_API_KEY, billed per token).
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import ROOT, Config
from .storage import Storage

log = logging.getLogger("qoa.analyzer")

# Read-only tools Claude may use when called by the monitor (no kill, no save: the app persists the result).
READ_TOOLS = [
    "get_live_snapshot", "list_blocking_events", "analyze_blocking_event", "find_similar_incidents", "get_anomalies",
    "get_anomaly", "get_metrics_history", "get_wait_stats", "get_request_history", "get_job_baselines", "get_deadlocks",
    "get_resource_snapshot", "get_io_history", "get_top_queries_window", "get_session_detail", "get_plan_summary",
    "get_top_queries", "get_job_history", "run_diagnostic_query",
    "get_job_ranking", "get_incidents", "get_dependency_impact", "get_schedule_whatif", "get_plan_findings", "get_job_analysis", "get_job_recommendations", "get_job_plans",
]
DENIED = ["request_kill_session", "confirm_kill_session", "save_analysis"]

SYSTEM = (
    "You are a senior SQL Server DBA assistant embedded in a monitoring tool for Amilon's data warehouse server (AMLSQLBI). "
    "Investigate the event using the provided read-only tools, gather concrete evidence (statements, waits, locks, job "
    "history, I/O, past similar incidents) and be concise. Never suggest destructive actions without stating the risk. "
    "Write in Italian. Object names stay as they are. Finish with ONLY a JSON object: "
    '{"analysis": "<what happened, why, evidence, 6-12 lines>", "root_cause": "<one line>", "resolution": "<one or two lines, concrete next steps>", '
    '"suggested_actions": [{"type": "kill_session", "session_id": <int>, "label": "<short>", "why": "<reason and risk>"} | '
    '{"type": "sql", "label": "<short>", "sql": "<T-SQL to run manually>", "why": "<reason and risk>"} | '
    '{"type": "note", "label": "<short>", "why": "<manual step, e.g. reschedule a job>"}]} '
    "suggested_actions has 0-4 items, most useful first. They are only PROPOSALS shown to the user as buttons; "
    "nothing is executed automatically. Propose kill_session only for a clear culprit and state the rollback risk in why. "
    "IMPORTANT: if the monitoring tools are not available (connection errors, timeouts, tool not found) do NOT write a diagnosis: "
    'finish with ONLY {"error": "tools_unavailable", "detail": "<the error you got>"}.'
)


def build_prompt(kind: str, item_id, reason: str = "") -> str:
    if kind == "ask":   # free question from the side panel: `reason` already holds the question and the screen context
        return reason + "\nReturn ONLY the JSON object described in your instructions."
    if kind == "job":
        steps = (f"Analyze the SQL Agent job {json.dumps(str(item_id))} and say what can be done to improve the situation. Start with "
                 f"get_job_analysis(job_name={json.dumps(str(item_id))}) (history, steps, overlaps, resources, rule-based recommendations), "
                 f"then get_job_plans for the procedures it runs (plans, cumulative stats, missing indexes) and, if useful, "
                 f"get_job_recommendations, get_wait_stats / get_top_queries_window and run_diagnostic_query (read-only) to verify. "
                 f"Cover: why it is slow or failing, which step/statement costs most, conflicts with other jobs (and a better schedule), "
                 f"concrete fixes (index, rewrite, statistics, batching) with expected saving. Do not repeat the rule-based text, verify it.")
    elif kind == "incident":
        steps = (f"Diagnose incident #{item_id}: call get_incidents(incident_id={item_id}) first (event chain, probable root cause, similar past "
                 f"incidents and what was done). Verify the probable root cause with the relevant tools for each cause event (analyze_blocking_event, "
                 f"get_job_analysis, get_wait_stats, get_top_queries_window, get_io_history, get_live_snapshot). For jobs involved call "
                 f"get_dependency_impact(node='job:<name>') to see which tables/cubes/jobs are affected, and get_schedule_whatif if a schedule "
                 f"change could avoid the overlap. Say whether the rule-based root cause is right, what the real cause is and what to do first. "
                 f"Be explicit about what you verified and what is only a hypothesis.")
    elif kind == "blocking":
        steps = (f"Analyze blocking event #{item_id}: call analyze_blocking_event(event_id={item_id}) first. If it lists similar "
                 f"past events with a root_cause, say whether this is the same pattern. Look at the head blocker (statement, job, "
                 f"get_job_baselines for its usual duration, get_session_detail if still open) and why victims wait.")
    else:
        steps = (f"Analyze anomaly #{item_id}: call get_anomaly(anomaly_id={item_id}) first, then use the most relevant tools "
                 f"(live snapshot, job baselines, resource snapshot, I/O history, top queries in window, deadlocks).")
    return f"{steps}\n{('Context: ' + reason) if reason else ''}\nReturn ONLY the JSON object described in your instructions."


def clean_actions(raw) -> list[dict]:
    out = []
    for a in (raw if isinstance(raw, list) else [])[:4]:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type", "note"))
        if t not in ("kill_session", "sql", "note"):
            continue
        item = {"type": t, "label": str(a.get("label") or t)[:80], "why": str(a.get("why", ""))[:400]}
        if t == "kill_session":
            try:
                item["session_id"] = int(a["session_id"])
            except Exception:  # noqa: BLE001
                continue
        if t == "sql":
            item["sql"] = str(a.get("sql", ""))[:4000]
            if not item["sql"].strip():
                continue
        out.append(item)
    return out


class ToolsUnavailable(RuntimeError):
    """Claude could not reach the monitoring tools: nothing to store as a diagnosis."""


_UNAVAILABLE = re.compile(r"CONNECT_TIMEOUT|server MCP .{0,40}(non risponde|errore di connessione|non raggiungibile)|"
                          r"MCP server .{0,60}(failed|not (connected|available)|timed? ?out)", re.I)


def parse_result(text: str) -> dict:
    """Extract {analysis, root_cause, resolution} from Claude's final text (tolerates code fences / prose)."""
    text = (text or "").strip()
    for cand in re.findall(r"\{.*\}", text, flags=re.S)[::-1][:2] + [text]:
        try:
            d = json.loads(re.sub(r"^```(?:json)?|```$", "", cand.strip(), flags=re.M).strip())
        except Exception:  # noqa: BLE001
            continue
        if isinstance(d, dict) and d.get("error") == "tools_unavailable":
            raise ToolsUnavailable(str(d.get("detail") or "strumenti di monitoraggio non disponibili"))
    if _UNAVAILABLE.search(text):
        raise ToolsUnavailable(text[:300])
    for cand in [text] + re.findall(r"\{.*\}", text, flags=re.S)[::-1]:
        cand = re.sub(r"^```(?:json)?|```$", "", cand.strip(), flags=re.M).strip()
        try:
            d = json.loads(cand)
            if isinstance(d, dict) and "analysis" in d:
                return {"analysis": str(d["analysis"]), "root_cause": str(d.get("root_cause", "")),
                        "resolution": str(d.get("resolution", "")), "actions": clean_actions(d.get("suggested_actions"))}
        except Exception:  # noqa: BLE001
            continue
    return {"analysis": text[:6000], "root_cause": "", "resolution": "", "actions": []}


_TYPES = {"int": "integer", "str": "string", "bool": "boolean", "float": "number"}


def tool_schemas(names: list[str]) -> tuple[list[dict], dict]:
    from . import mcp_server  # lazy: builds the MCP object and opens the DB
    schemas, fns = [], {}
    for n in names:
        fn = getattr(mcp_server, n)
        props, req = {}, []
        for p in inspect.signature(fn).parameters.values():
            ann = p.annotation if isinstance(p.annotation, str) else getattr(p.annotation, "__name__", "str")
            props[p.name] = {"type": _TYPES.get(ann, "string")}
            if p.default is inspect.Parameter.empty:
                req.append(p.name)
        schemas.append({"name": n, "description": (fn.__doc__ or n).strip()[:900],
                        "input_schema": {"type": "object", "properties": props, "required": req}})
        fns[n] = fn
    return schemas, fns


class ClaudeAnalyzer:
    def __init__(self, cfg: Config, db: Storage):
        self.cfg, self.db = cfg, db
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.jobs: dict[str, dict] = {}
        self._api_client = None  # injectable for tests
        self._auto_times: list[float] = []

    # ------------------------------------------------------------ optional automatic analysis (opt-in)
    def auto_enabled(self) -> bool:
        v = self.db.get_kv("auto_analyze")
        return bool(self.cfg.auto_analyze if v is None else v)

    def set_auto(self, on: bool) -> None:
        self.db.set_kv("auto_analyze", bool(on))
        self.db.audit("dashboard", "auto_analyze", None, {"enabled": bool(on)})

    def maybe_auto(self, a: dict, anomaly_id: int, event_id: int | None) -> dict:
        """Called for every new anomaly. Does nothing unless the user turned auto-analysis on. Guard rails: kind and
        severity filter, a per-hour budget, only one analysis in flight, never twice for the same item."""
        if not self.auto_enabled():
            return {"started": False, "why": "off"}
        order = {"info": 0, "warning": 1, "critical": 2}
        kinds = set(self.cfg.auto_analyze_kinds) | ({"job_regression", "job_failed"} if self.cfg.auto_analyze_jobs else set())
        if a["kind"] not in kinds or order.get(a["severity"], 0) < order.get(self.cfg.auto_analyze_min_severity, 1):
            return {"started": False, "why": "filtered"}
        if a["kind"] in ("job_regression", "job_failed") and a["details"].get("job") and not self.cfg.auto_analyze_jobs:
            return {"started": False, "why": "job analysis not enabled"}
        kind, item_id = ("blocking", event_id) if (a["kind"] == "blocking" and event_id) else ("anomaly", anomaly_id)
        if a["kind"] in ("job_regression", "job_failed") and a["details"].get("job"):
            kind, item_id = "job", a["details"]["job"]
            prev = self.db.get_kv(f"jobanalysis:{item_id}")
            if prev and time.time() - prev["ts"] < 86400:   # at most one automatic analysis per job per day
                return {"started": False, "why": "already analysed today"}
        if any(j["status"] in ("queued", "running") for j in self.jobs.values()):
            return {"started": False, "why": "busy"}
        if kind == "job":
            r = []
        elif kind == "blocking":
            r = self.db.query("SELECT analysis FROM blocking_events WHERE id=?", (item_id,))
        else:
            r = self.db.query("SELECT analysis FROM anomalies WHERE id=?", (item_id,))
        if r and r[0]["analysis"]:
            return {"started": False, "why": "already analysed"}
        now = time.time()
        self._auto_times = [t for t in self._auto_times if now - t < 3600]
        if len(self._auto_times) >= self.cfg.auto_analyze_max_per_hour:
            return {"started": False, "why": "hourly budget"}
        res = self.enqueue(kind, item_id, reason=f"Automatic analysis: {a['message']}", source="auto")
        if res.get("ok") and not res.get("already"):
            self._auto_times.append(now)
            self.db.audit("claude-analyzer", "auto_analysis_started", None, {"kind": kind, "id": item_id, "anomaly": a["kind"]})
            return {"started": True}
        return {"started": False, "why": res.get("error", "already")}

    def actions(self, kind: str, item_id) -> list[dict]:
        return self.db.get_kv(f"actions:{kind}:{item_id}") or []

    # ------------------------------------------------------------ backend discovery
    def _cli(self) -> str | None:
        if self.cfg.claude_cli_path and Path(self.cfg.claude_cli_path).exists():
            return self.cfg.claude_cli_path
        return shutil.which("claude") or shutil.which("claude.cmd") or shutil.which("claude.exe")

    def backend(self) -> tuple[str | None, str]:
        want = self.cfg.claude_backend
        if want == "off":
            return None, "disabled in config (claude_backend = off)"
        if want in ("auto", "cli") and self._cli():
            return "cli", f"Claude Code CLI: {self._cli()}"
        if want in ("auto", "api") and (os.environ.get("ANTHROPIC_API_KEY") or self._api_client):
            return "api", f"Anthropic API, model {self.cfg.claude_model}"
        return None, ("no backend available: install Claude Code (`claude` in PATH, then log in once) or set "
                      "ANTHROPIC_API_KEY (and `pip install anthropic`)")

    def status(self) -> dict:
        b, why = self.backend()
        return {"backend": b, "detail": why, "auto": self.auto_enabled(), "auto_per_hour": self.cfg.auto_analyze_max_per_hour, "mcp": self.mcp_state,
                "jobs": sorted(self.jobs.values(), key=lambda j: -j["queued"])[:15]}

    # ------------------------------------------------------------ queue
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="claude-analyzer", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._q.put(None)

    def enqueue(self, kind: str, item_id, reason: str = "", source: str = "manual") -> dict:
        key = f"{kind}:{item_id}"
        job = self.jobs.get(key)
        if job and job["status"] in ("queued", "running"):
            return {"ok": True, "already": True, "job": job}
        b, why = self.backend()
        if b is None:
            return {"ok": False, "error": why}
        self.jobs[key] = {"key": key, "kind": kind, "id": item_id, "status": "queued", "queued": time.time(),
                          "source": source, "backend": b, "error": None}
        self._q.put((kind, item_id, reason, source))
        self.start()
        return {"ok": True, "job": self.jobs[key]}

    # ------------------------------------------------------------ worker
    def _loop(self):
        while not self._stop.is_set():
            item = self._q.get()
            if item is None:
                break
            kind, item_id, reason, source = item
            job = self.jobs[f"{kind}:{item_id}"]
            job.update(status="running", started=time.time())
            try:
                if job["backend"] == "cli":
                    st = self.mcp_state if (self.mcp_state and self.mcp_state["ok"] and time.time() - self.mcp_state["ts"] < 120) else self.check_mcp()
                    if not st["ok"]:
                        raise ToolsUnavailable(f"Il server MCP dei dati non è raggiungibile ({st['error']}). {st.get('hint', '')}"
                                               + (f" Dettaglio: {st['stderr'][-300:]}" if st.get("stderr") else ""))
                result = self.analyze(kind, item_id, reason)
                self._store(kind, item_id, result, f"{source}-{job['backend']}")
                job.update(status="done", finished=time.time())
            except ToolsUnavailable as e:
                log.warning("analysis not run: %s", e)
                job.update(status="error", error=f"Analisi non eseguita: {str(e)[:600]}", finished=time.time())
            except Exception as e:  # noqa: BLE001
                log.exception("analysis failed")
                job.update(status="error", error=f"{type(e).__name__}: {str(e)[:300]}", finished=time.time())

    def analyze(self, kind: str, item_id: int, reason: str = "") -> dict:
        prompt = build_prompt(kind, item_id, reason)
        b, why = self.backend()
        if b == "cli":
            return parse_result(self._run_cli(prompt))
        if b == "api":
            return parse_result(self._run_api(prompt))
        raise RuntimeError(why)

    def _store(self, kind: str, item_id, r: dict, source: str):
        now = time.time()
        if kind == "job":
            self.db.set_kv(f"jobanalysis:{item_id}", {"ts": now, "source": source, "analysis": r["analysis"][:8000],
                                                       "root_cause": r["root_cause"][:500], "resolution": r["resolution"][:800]})
        elif kind == "ask":
            self.db.set_kv(f"ask:{item_id}", {"ts": now, "source": source, "analysis": r["analysis"][:8000], "root_cause": r["root_cause"][:500], "resolution": r["resolution"][:800]})
        elif kind == "incident":
            self.db.set_kv(f"incident_diag:{item_id}", {"ts": now, "source": source, "analysis": r["analysis"][:8000],
                                                        "root_cause": r["root_cause"][:500], "resolution": r["resolution"][:800]})
        elif kind == "blocking":
            self.db.execute("UPDATE blocking_events SET analysis=?, root_cause=?, resolution=?, analyzed_at=?, analysis_source=? WHERE id=?",
                            (r["analysis"][:6000], r["root_cause"][:500], r["resolution"][:500], now, source, item_id))
            self.db.execute("UPDATE anomalies SET analysis=?, analyzed_at=?, analysis_source=? WHERE blocking_event_id=?",
                            (f"{r['root_cause']} → {r['resolution']}".strip(" →") or r["analysis"][:400], now, source, item_id))
        else:
            self.db.execute("UPDATE anomalies SET analysis=?, analyzed_at=?, analysis_source=? WHERE id=?",
                            (r["analysis"][:6000], now, source, item_id))
        self.db.set_kv(f"actions:{kind}:{item_id}", r.get("actions", []))
        self.db.audit("claude-analyzer", "analysis_saved", None, {"kind": kind, "id": item_id, "source": source})

    # ------------------------------------------------------------ backend: Claude Code CLI
    # ------------------------------------------------------------ the MCP server the CLI starts for us
    def mcp_python(self) -> str:
        """Interpreter for the MCP server. The monitor usually runs as pythonw.exe (scheduled task, no console): a stdio MCP
        server needs real stdin/stdout, so it must be python.exe, otherwise the CLI waits 30 s and gives CONNECT_TIMEOUT."""
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            cand = exe.with_name("python.exe")
            if cand.exists():
                return str(cand)
        return str(exe)

    def mcp_command(self) -> tuple[list[str], dict]:
        cfg_file = os.environ.get("QOA_CONFIG") or self.cfg.config_path or str(ROOT / "config.json")
        from .frozen import FROZEN
        if FROZEN:   # QOA.exe mcp
            return [sys.executable, "mcp"], {"QOA_CONFIG": cfg_file, "QOA_MCP_COLLECTOR": "0"}
        code = f"import sys; sys.path.insert(0, {str(ROOT)!r}); from query_optimizer.mcp_server import main; main()"
        return [self.mcp_python(), "-c", code], {"QOA_CONFIG": cfg_file, "QOA_MCP_COLLECTOR": "0"}

    def check_mcp(self, timeout: float = 45.0) -> dict:
        """Start the MCP server exactly as the CLI would and perform the MCP `initialize` handshake. Returns
        {ok, seconds, python, error, stderr}. Cached in self.mcp_state."""
        cmd, env = self.mcp_command()
        t0 = time.time()
        res: dict = {"ok": False, "python": cmd[0], "seconds": None, "error": "", "stderr": "", "ts": t0}
        proc = None
        try:
            kw = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=str(Path(self.cfg.db_path).parent), env={**os.environ, **env}, **kw)
            req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "qoa-check", "version": "1"}}}
            line: list[bytes] = []
            reader = threading.Thread(target=lambda: line.append(proc.stdout.readline()), daemon=True)
            reader.start()
            proc.stdin.write((json.dumps(req) + "\n").encode())
            proc.stdin.flush()
            reader.join(timeout)
            res["seconds"] = round(time.time() - t0, 1)
            if not line or not line[0]:
                res["error"] = (f"il server MCP non ha risposto entro {timeout:.0f} s" if reader.is_alive()
                                else "il server MCP si è chiuso senza rispondere")
            else:
                try:
                    msg = json.loads(line[0].decode("utf-8", "replace"))
                    res["ok"] = "result" in msg
                    if not res["ok"]:
                        res["error"] = f"risposta MCP inattesa: {str(msg)[:200]}"
                except ValueError:
                    res["error"] = "risposta MCP non valida: " + line[0][:160].decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            res["error"] = f"{type(e).__name__}: {e}"
        finally:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(5)      # v9.5: senza attesa poll() poteva dire «ancora vivo» e l'errore andava perso
                    err = proc.stderr.read(2000).decode("utf-8", "replace")
                    res["stderr"] = err.strip()[-600:]
                except Exception:  # noqa: BLE001
                    pass
        if not res["ok"]:
            res["hint"] = self._mcp_hint(res)
        self.mcp_state = res
        return res

    def _mcp_hint(self, res: dict) -> str:
        e = (res.get("stderr") or "") + " " + (res.get("error") or "")
        from .frozen import FROZEN
        if FROZEN and ("ModuleNotFoundError" in e or "No module named" in e):
            return "Nell'exe manca un modulo: reinstalla QOA con l'ultimo Setup e segnala l'errore (stderr qui sotto)."
        if FROZEN and "non ha risposto" in e:
            return "Il server MCP (QOA.exe mcp) parte ma non risponde in tempo: controlla antivirus/EDR su QOA.exe e prova 'QOA.exe doctor'."
        if "ModuleNotFoundError" in e or "No module named" in e:
            return "Manca un modulo Python nell'ambiente che avvia l'MCP: esegui pip install -r requirements.txt nella cartella del monitor (pip install -r requirements.txt)."
        if "mcp" in e.lower() and "import" in e.lower():
            return "Il pacchetto 'mcp' non è installato nell'ambiente del monitor: pip install -r requirements.txt."
        if res.get("python", "").lower().endswith("pythonw.exe"):
            return "Il monitor gira con pythonw.exe e non esiste python.exe accanto: ricrea .venv (python -m venv .venv, poi pip install -r requirements.txt)."
        if "non ha risposto" in e:
            return ("Il server MCP parte ma non risponde in tempo: controlla antivirus/EDR sul processo python.exe della cartella del monitor "
                    "e che il file data/monitor.sqlite non sia bloccato; prova 'QOA.exe doctor' (o python manage.py doctor).")
        return "Controlla stderr qui sotto e prova a lanciare il comando MCP a mano (python manage.py doctor)."

    mcp_state: dict | None = None

    def _mcp_config(self) -> str:
        d = Path(self.cfg.db_path).parent
        d.mkdir(parents=True, exist_ok=True)
        f = d / "analyzer_mcp.json"
        cmd, env = self.mcp_command()
        f.write_text(json.dumps({"mcpServers": {"query-optimizer": {"command": cmd[0], "args": cmd[1:], "env": env}}}, indent=2), encoding="utf-8")
        return str(f)

    def _run_cli(self, prompt: str) -> str:
        cmd = [self._cli(), "-p", "--output-format", "json", "--mcp-config", self._mcp_config(), "--strict-mcp-config",
               "--allowedTools", ",".join(f"mcp__query-optimizer__{t}" for t in READ_TOOLS),
               "--disallowedTools", ",".join(f"mcp__query-optimizer__{t}" for t in DENIED) + ",Bash,Edit,Write",
               "--max-turns", str(self.cfg.claude_max_turns)]
        if cmd[0].lower().endswith((".cmd", ".bat")):
            # v9.5: claude installato con npm è un claude.cmd: cmd.exe interpreta < > | delle istruzioni. Passano da stdin.
            prompt = SYSTEM + "\n\n" + prompt
        else:
            cmd += ["--append-system-prompt", SYSTEM]
        cwd = Path(self.cfg.db_path).parent
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=self.cfg.claude_timeout_sec,
                              cwd=cwd, encoding="utf-8",
                              env={**os.environ, "MCP_TIMEOUT": str(self.cfg.mcp_start_timeout_sec * 1000), "MCP_TOOL_TIMEOUT": "120000"})
        if proc.returncode != 0:
            raise RuntimeError(f"claude CLI exit {proc.returncode}: {(proc.stderr or proc.stdout)[:400]}")
        try:
            out = json.loads(proc.stdout)
            if out.get("is_error"):
                raise RuntimeError(f"claude CLI error: {str(out.get('result'))[:400]}")
            return out.get("result", "")
        except json.JSONDecodeError:
            return proc.stdout

    # ------------------------------------------------------------ backend: Anthropic API
    def _run_api(self, prompt: str) -> str:
        client = self._api_client
        if client is None:
            import anthropic  # optional dependency
            client = anthropic.Anthropic()
        schemas, fns = tool_schemas(READ_TOOLS)
        messages = [{"role": "user", "content": prompt}]
        for _ in range(self.cfg.claude_max_turns):
            resp = client.messages.create(model=self.cfg.claude_model, max_tokens=4000, system=SYSTEM,
                                          tools=schemas, messages=messages)
            if resp.stop_reason != "tool_use":
                return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for blk in resp.content:
                if getattr(blk, "type", "") != "tool_use":
                    continue
                try:
                    if blk.name not in fns:
                        raise ValueError("tool not allowed")
                    out = json.dumps(fns[blk.name](**(blk.input or {})), default=str, ensure_ascii=False)[:30000]
                    results.append({"type": "tool_result", "tool_use_id": blk.id, "content": out})
                except Exception as e:  # noqa: BLE001
                    results.append({"type": "tool_result", "tool_use_id": blk.id, "is_error": True,
                                    "content": f"{type(e).__name__}: {e}"})
            messages.append({"role": "user", "content": results})
        raise RuntimeError("max_turns reached without a final answer")
