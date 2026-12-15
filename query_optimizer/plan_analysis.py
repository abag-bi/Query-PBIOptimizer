"""Compact summary of a SQL Server showplan XML: what matters for tuning, in a few KB instead of 100+ KB."""
from __future__ import annotations

import xml.etree.ElementTree as ET

NS = {"p": "http://schemas.microsoft.com/sqlserver/2004/07/showplan"}
SCANS = {"Table Scan", "Clustered Index Scan", "Index Scan", "Columnstore Index Scan"}


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


RELOP = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}RelOp"


def _relop_children(el):
    for c in el:
        if c.tag == RELOP:
            yield c
        else:
            yield from _relop_children(c)


def plan_tree(qp, max_nodes: int = 160) -> dict | None:
    """Operator tree of a QueryPlan element for the flame graph: op, subtree cost, own cost, rows, object, warning flag."""
    top = next(_relop_children(qp), None)
    if top is None:
        return None
    count = [0]

    def walk(r) -> dict:
        count[0] += 1
        obj = r.find(".//p:Object", NS)
        cost = _f(r.get("EstimatedTotalSubtreeCost"))
        kids = []
        if count[0] < max_nodes:
            kids = [walk(c) for c in _relop_children(r)]
        own = max(0.0, cost - sum(k["cost"] for k in kids))
        w = r.find("p:Warnings", NS)
        return {"op": r.get("PhysicalOp"), "cost": cost, "own": own, "rows": _f(r.get("EstimateRows")),
                "object": f"{obj.get('Table')}.{obj.get('Index')}" if obj is not None and obj.get("Table") else None,
                "warn": w is not None, "children": kids}
    return walk(top)


def summarize_plan(xml_text: str, top_ops: int = 8) -> dict:
    root = ET.fromstring(xml_text)
    out: dict = {"statements": []}
    for stmt in root.iterfind(".//p:StmtSimple", NS):
        qp = stmt.find("p:QueryPlan", NS)
        s: dict = {
            "text": (stmt.get("StatementText") or "")[:300],
            "estimated_rows": _f(stmt.get("StatementEstRows")),
            "subtree_cost": _f(stmt.get("StatementSubTreeCost")),
            "optimization_level": stmt.get("StatementOptmLevel"),
            "early_abort_reason": stmt.get("StatementOptmEarlyAbortReason"),
        }
        if qp is None:
            out["statements"].append(s)
            continue
        s["dop"] = qp.get("DegreeOfParallelism")
        s["non_parallel_reason"] = qp.get("NonParallelPlanReason")
        mg = qp.find("p:MemoryGrantInfo", NS)
        if mg is not None:
            s["memory_grant_kb"] = {k: mg.get(k) for k in ("RequestedMemory", "GrantedMemory", "MaxUsedMemory", "SerialRequiredMemory")}
        warnings = []
        for w in qp.iterfind(".//p:Warnings", NS):
            for child in w:
                tag = child.tag.split("}")[1]
                if tag == "PlanAffectingConvert":
                    warnings.append(f"implicit conversion ({child.get('ConvertIssue')}): {child.get('Expression')}")
                elif tag == "ColumnsWithNoStatistics":
                    cols = [c.get("Column") for c in child]
                    warnings.append(f"missing statistics on {', '.join(filter(None, cols))}")
                elif tag != "SpillToTempDb":  # reported separately below with its level
                    warnings.append(tag)
            if w.get("NoJoinPredicate") == "true":
                warnings.append("NoJoinPredicate (cartesian product risk)")
        for sp in qp.iterfind(".//p:SpillToTempDb", NS):
            warnings.append(f"spill to tempdb (level {sp.get('SpillLevel')})")
        s["warnings"] = sorted(set(warnings))
        mi = []
        for g in qp.iterfind(".//p:MissingIndexGroup", NS):
            idx = g.find("p:MissingIndex", NS)
            if idx is None:
                continue
            cols = {}
            for cg in idx.iterfind("p:ColumnGroup", NS):
                cols[cg.get("Usage")] = [c.get("Name") for c in cg]
            mi.append({"impact_pct": _f(g.get("Impact")), "table": f"{idx.get('Schema')}.{idx.get('Table')}", "database": idx.get("Database"), "columns": cols})
        s["missing_indexes"] = sorted(mi, key=lambda m: -m["impact_pct"])[:5]
        ops = []
        for r in qp.iterfind(".//p:RelOp", NS):
            obj = r.find(".//p:Object", NS)
            ops.append({
                "node": r.get("NodeId"), "op": r.get("PhysicalOp"), "cost": _f(r.get("EstimatedTotalSubtreeCost")),
                "est_rows": _f(r.get("EstimateRows")), "table_rows": _f(r.get("TableCardinality")),
                "object": f"{obj.get('Table')}.{obj.get('Index')}" if obj is not None and obj.get("Table") else None,
                "parallel": r.get("Parallel") == "1",
            })
        s["scans"] = [o for o in ops if o["op"] in SCANS][:top_ops]
        s["operators_by_cost"] = sorted(ops, key=lambda o: -o["cost"])[:top_ops]
        s["operator_count"] = len(ops)
        try:
            s["tree"] = plan_tree(qp)
        except Exception:  # noqa: BLE001
            s["tree"] = None
        out["statements"].append(s)
    out["statement_count"] = len(out["statements"])
    out["statements"] = out["statements"][:5]
    return out
