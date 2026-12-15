"""Blocking chain analysis built from a snapshot of dm_exec_requests (+ idle blockers)."""
from __future__ import annotations


def _node(row: dict) -> dict:
    return {
        "session_id": row["session_id"],
        "status": row.get("status"),
        "command": row.get("command"),
        "login_name": row.get("login_name"),
        "host_name": row.get("host_name"),
        "program_name": row.get("program_name"),
        "job_name": row.get("job_name"),
        "db": row.get("db"),
        "obj": row.get("obj"),
        "wait_type": row.get("wait_type"),
        "wait_time_ms": row.get("wait_time") or 0,
        "wait_resource": row.get("wait_resource"),
        "elapsed_ms": row.get("total_elapsed_time") or 0,
        "stmt": (row.get("stmt") or row.get("last_stmt") or "")[:1500],
        "open_transaction_count": row.get("open_transaction_count"),
        "children": [],
    }


def build_chains(requests: list[dict], idle_blockers: list[dict]) -> list[dict]:
    """Return one tree per head blocker. Each tree: head node with nested `children` (blocked sessions)."""
    nodes: dict[int, dict] = {}
    blocked_by: dict[int, int] = {}
    for r in requests:
        nodes[r["session_id"]] = _node(r)
        if (r.get("blocking_session_id") or 0) > 0:
            blocked_by[r["session_id"]] = r["blocking_session_id"]
    for b in idle_blockers:
        if b["session_id"] not in nodes:
            n = _node(b)
            n["status"] = b.get("status") or "sleeping"
            n["idle_blocker"] = True
            nodes[b["session_id"]] = n
    # blockers referenced but not found anywhere (system sessions) -> placeholder
    for blocker in set(blocked_by.values()):
        nodes.setdefault(blocker, _node({"session_id": blocker, "status": "unknown"}))

    for sid, blocker in blocked_by.items():
        if sid != blocker:
            nodes[blocker]["children"].append(nodes[sid])

    heads = [nodes[b] for b in set(blocked_by.values()) if b not in blocked_by or blocked_by.get(b) == b]
    chains = []
    for h in heads:
        total, max_wait, depth = _stats(h)
        chains.append({
            "head": h,
            "blocked_count": total - 1,
            "max_wait_ms": max_wait,
            "depth": depth,
        })
    chains.sort(key=lambda c: (c["max_wait_ms"], c["blocked_count"]), reverse=True)
    return chains


def _stats(node: dict, depth: int = 1, seen: set | None = None) -> tuple[int, int, int]:
    seen = seen or set()
    if node["session_id"] in seen:  # cycle (deadlock-in-progress) guard
        return 0, 0, depth
    seen.add(node["session_id"])
    total, max_wait, max_depth = 1, node["wait_time_ms"], depth
    for ch in node["children"]:
        t, w, d = _stats(ch, depth + 1, seen)
        total += t
        max_wait = max(max_wait, w)
        max_depth = max(max_depth, d)
    return total, max_wait, max_depth


def flatten(node: dict, level: int = 0) -> list[dict]:
    """Flat list (head first) with `level`, handy for tables and LLM summaries."""
    out = [{**{k: v for k, v in node.items() if k != "children"}, "level": level}]
    for ch in node["children"]:
        out.extend(flatten(ch, level + 1))
    return out


def _who(n: dict) -> str:
    return n.get("job_name") or n.get("program_name") or n.get("login_name") or f"sid{n['session_id']}"


def chain_signature(chain: dict) -> str:
    """Stable fingerprint of a blocking pattern: head -> sorted victims | wait types. Used to spot recurrences."""
    nodes = flatten(chain["head"])
    head = _who(nodes[0])
    victims = sorted({_who(n) for n in nodes[1:]})[:4]
    waits = sorted({n["wait_type"] for n in nodes[1:] if n.get("wait_type")})[:3]
    return f"{head} -> {' + '.join(victims)} | {','.join(waits)}"
