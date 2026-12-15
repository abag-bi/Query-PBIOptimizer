"""Dependency map: jobs -> procedures / SSIS packages -> tables, views and cubes, and the other way round ("who is hit if this breaks").

Sources: SQL Agent step definitions (EXEC calls, SSIS packages, sp_start_job, tables named in the step text), the server's own
dependency metadata (sys.sql_expression_dependencies, per database) and an optional manual cube->table map (`deps_cubes`).
sys.sql_expression_dependencies does not say read or write, so a link means "uses"; writes are only known where a step text
shows INSERT/UPDATE/MERGE/DELETE. Read-only: nothing here touches the server except the metadata query."""
from __future__ import annotations

import re
import time
from collections import deque

DEPS_SQL = """
SET NOCOUNT ON;
SELECT DB_NAME() AS db, OBJECT_SCHEMA_NAME(d.referencing_id) + '.' + OBJECT_NAME(d.referencing_id) AS src, o.type AS src_type,
       COALESCE(d.referenced_database_name, DB_NAME()) AS rdb,
       COALESCE(d.referenced_schema_name, 'dbo') + '.' + d.referenced_entity_name AS dst, ro.type AS dst_type
FROM sys.sql_expression_dependencies d
JOIN sys.objects o ON o.object_id = d.referencing_id AND o.is_ms_shipped = 0 AND o.type IN ('P','V','FN','IF','TF','TR')
LEFT JOIN sys.objects ro ON ro.object_id = d.referenced_id
WHERE d.referenced_entity_name IS NOT NULL AND d.referenced_server_name IS NULL;
"""

KIND_OF = {"P": "procedure", "V": "view", "FN": "function", "IF": "function", "TF": "function", "TR": "trigger", "U": "table"}
_TBL = re.compile(r"\b(FROM|JOIN|INTO|UPDATE|MERGE(?:\s+INTO)?|DELETE\s+FROM|TRUNCATE\s+TABLE)\s+((?:\[?[\w#@]+\]?\.){0,3}\[?[\w#@]+\]?)", re.I)
_WRITE = ("INTO", "UPDATE", "MERGE", "DELETE", "TRUNCATE")


def collect(conn, only: list | None = None, max_dbs: int = 30) -> dict:
    """`conn` must be dedicated (we issue USE [db])."""
    out: dict = {"ts": time.time(), "links": [], "errors": {}}
    cur = conn.cursor()
    cur.execute("SELECT name FROM sys.databases WHERE database_id > 4 AND state = 0 AND source_database_id IS NULL ORDER BY name")
    names = [r[0] for r in cur.fetchall() if not only or r[0] in only][:max_dbs]
    for db in names:
        try:
            cur.execute(f"USE [{db.replace(']', ']]')}]")
            cur.execute(DEPS_SQL)
            cols = [c[0] for c in cur.description]
            out["links"] += [dict(zip(cols, r)) for r in cur.fetchall()]
        except Exception as e:  # noqa: BLE001
            out["errors"][db] = f"{type(e).__name__}: {str(e)[:120]}"
    return out


def demo_links() -> dict:
    L = lambda db, s, st, rdb, d, dt: {"db": db, "src": s, "src_type": st, "rdb": rdb, "dst": d, "dst_type": dt}  # noqa: E731
    return {"ts": time.time(), "errors": {}, "links": [
        L("Amilon_DW_v4_0", "dbo.usp_Staging", "P", "Amilon_DW_v4_0", "stg.Voucher", "U"),
        L("Amilon_DW_v4_0", "dbo.usp_CaricaFactVoucher", "P", "Amilon_DW_v4_0", "stg.Voucher", "U"),
        L("Amilon_DW_v4_0", "dbo.usp_CaricaFactVoucher", "P", "Amilon_DW_v4_0", "dbo.FactVoucher", "U"),
        L("Amilon_DW_v4_0", "dbo.usp_AggiornaDimensioni", "P", "Amilon_DW_v4_0", "dbo.DimCliente", "U"),
        L("Amilon_Analisi", "dbo.GeneraCheckCliente", "P", "Amilon_DW_v4_0", "dbo.DimCliente", "U"),
        L("Amilon_Analisi", "dbo.GeneraCheckCliente", "P", "Amilon_Analisi", "dbo.CheckCliente", "U"),
        L("Amilon_Analisi", "dbo.usp_ExportZucchetti", "P", "Amilon_Analisi", "dbo.Vendite", "U"),
        L("Amilon_Analisi", "dbo.vw_VenditeMese", "V", "Amilon_Analisi", "dbo.Vendite", "U"),
    ]}


DEMO_CUBES = {"Amilon_Vendite": ["Amilon_DW_v4_0.dbo.FactVoucher", "Amilon_DW_v4_0.dbo.DimCliente"]}


def _nid(kind: str, name: str) -> str:
    return f"{kind}:{name.lower()}"


class Graph:
    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.out: dict[str, dict[str, str]] = {}    # src -> {dst: relation}
        self.inn: dict[str, dict[str, str]] = {}

    def node(self, kind: str, name: str, **extra) -> str:
        i = _nid(kind, name)
        n = self.nodes.setdefault(i, {"id": i, "kind": kind, "label": name})
        n.update({k: v for k, v in extra.items() if v is not None})
        return i

    def link(self, a: str, b: str, rel: str = "usa") -> None:
        if a == b:
            return
        self.out.setdefault(a, {}).setdefault(b, rel)
        self.inn.setdefault(b, {}).setdefault(a, rel)
        if rel == "scrive":
            self.out[a][b] = self.inn[b][a] = "scrive"

    def walk(self, start: str, fwd: bool, limit: int = 400) -> list[dict]:
        """Breadth-first: every node reachable from `start` (fwd = what it uses, else who uses it) with distance and the first step."""
        adj = self.out if fwd else self.inn
        seen, q, res = {start}, deque([(start, 0, None)]), []
        while q and len(res) < limit:
            cur, d, via = q.popleft()
            for nxt, rel in adj.get(cur, {}).items():
                if nxt in seen:
                    continue
                seen.add(nxt)
                res.append({**self.nodes[nxt], "distance": d + 1, "via": self.nodes[cur]["label"] if d else None, "relation": rel})
                q.append((nxt, d + 1, cur))
        return res

    def to_dict(self) -> dict:
        kinds: dict[str, int] = {}
        for n in self.nodes.values():
            kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
        return {"nodes": len(self.nodes), "edges": sum(len(v) for v in self.out.values()), "kinds": kinds}


def _table_name(raw: str, db: str) -> str | None:
    parts = [p.strip("[]") for p in raw.split(".")]
    if not parts[-1] or parts[-1].startswith(("#", "@")) or parts[-1].lower() in ("select", "values", "set", "where"):
        return None
    if len(parts) == 1:
        return f"{db or '?'}.dbo.{parts[0]}"
    if len(parts) == 2:
        return f"{db or '?'}.{parts[0]}.{parts[1]}"
    return ".".join(parts[-3:])


def build(defs: dict, sqldeps: dict | None, ssis: dict | None = None, cubes: dict | None = None) -> Graph:
    g = Graph()
    procs: dict[str, list[str]] = {}          # bare name -> node ids
    links = (sqldeps or {}).get("links") or []
    for l in links:
        sk = KIND_OF.get(l["src_type"], "procedure")
        sid = g.node(sk, f"{l['db']}.{l['src']}", db=l["db"])
        if sk in ("procedure", "view", "function"):
            procs.setdefault(l["src"].split(".")[-1].lower(), []).append(sid)
        dk = KIND_OF.get((l.get("dst_type") or "U").strip(), "table")
        did = g.node(dk, f"{l['rdb']}.{l['dst']}", db=l["rdb"])
        if dk in ("procedure", "view", "function"):
            procs.setdefault(l["dst"].split(".")[-1].lower(), []).append(did)
        g.link(sid, did)
    for jname, j in (defs or {}).items():
        jid = g.node("job", jname, enabled=j.get("enabled", True), schedules=[s.get("text") for s in j.get("schedules", []) if s.get("enabled")])
        for st in j.get("steps", []):
            db = st.get("database") or ""
            for p in st.get("procedures", []):
                hit = [i for i in procs.get(p.lower(), []) if not db or g.nodes[i].get("db", "").lower() == db.lower()] or procs.get(p.lower(), [])
                if hit:
                    for i in hit:
                        g.link(jid, i)
                else:
                    g.link(jid, g.node("procedure", f"{db}.dbo.{p}" if db else p, db=db or None))
            for pk in st.get("packages", []):
                g.link(jid, g.node("package", pk))
            if (st.get("subsystem") or "").upper() == "TSQL":
                for m in _TBL.finditer(st.get("command") or ""):
                    t = _table_name(m.group(2), db)
                    if t:
                        w = m.group(1).upper().startswith(_WRITE)
                        g.link(jid, g.node("table", t, db=t.split(".")[0]), "scrive" if w else "usa")
        for s in j.get("starts_jobs", []):
            g.link(jid, g.node("job", s), "avvia")
    for cname, tables in (cubes or {}).items():
        cid = g.node("cube", cname)
        for t in tables:
            g.link(cid, g.node("table", t, db=t.split(".")[0]))
    return g


def find(g: Graph, q: str = "", kind: str = "", limit: int = 60) -> list[dict]:
    q = (q or "").lower()
    res = [n for n in g.nodes.values() if (not kind or n["kind"] == kind) and q in n["label"].lower()]
    res.sort(key=lambda n: (-len(g.inn.get(n["id"], {})), n["label"]))
    return [{**n, "used_by": len(g.inn.get(n["id"], {})), "uses": len(g.out.get(n["id"], {}))} for n in res[:limit]]


def impact(g: Graph, node_id: str) -> dict | None:
    n = g.nodes.get(node_id)
    if not n:
        return None
    affected = g.walk(node_id, fwd=False)
    uses = g.walk(node_id, fwd=True)
    jobs = [a for a in affected if a["kind"] == "job"]
    shared = []
    if n["kind"] == "job":     # other jobs working on the same tables: the usual cause of overlaps and lock waits
        mine = {x["id"] for x in uses if x["kind"] == "table"}
        for other in g.nodes.values():
            if other["kind"] == "job" and other["id"] != node_id:
                common = mine & {x["id"] for x in g.walk(other["id"], fwd=True) if x["kind"] == "table"}
                if common:
                    shared.append({"job": other["label"], "tables": sorted(g.nodes[c]["label"] for c in common)[:6]})
    return {"node": n, "affects": affected, "depends_on": uses, "affected_jobs": [j["label"] for j in jobs],
            "affected_cubes": [a["label"] for a in affected if a["kind"] == "cube"], "shared_tables_with": shared}


def jobs_touching(g: Graph, label_part: str) -> list[str]:
    """Jobs that (directly or indirectly) use any table/procedure whose name contains `label_part`."""
    out: set[str] = set()
    for n in g.nodes.values():
        if label_part.lower() in n["label"].lower() and n["kind"] != "job":
            out |= {a["label"] for a in g.walk(n["id"], fwd=False) if a["kind"] == "job"}
    return sorted(out)


def graph_from_db(db, cfg=None) -> Graph:
    from . import job_history
    cubes = dict(getattr(cfg, "deps_cubes", {}) or {})
    if getattr(cfg, "demo", False) and not cubes:
        cubes = DEMO_CUBES
    return build(job_history.definitions(db), db.get_kv("deps"), db.get_kv("ssis"), cubes)
