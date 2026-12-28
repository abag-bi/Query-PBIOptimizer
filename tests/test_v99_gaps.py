"""Grafici senza linee inventate: soglia dei buchi (static/gaps.js) e attese a zero quando la raccolta girava."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from query_optimizer import analytics
from query_optimizer.storage import Storage

STATIC = Path(__file__).resolve().parents[1] / "query_optimizer" / "static"


@pytest.mark.skipif(not shutil.which("node"), reason="serve node")
def test_soglia_dei_buchi():
    js = """
    global.window = {}; require(process.argv[1]);
    const g = window.qoaGaps, pts = xs => xs.map(x => ({x, y: 1}));
    const fast = [0, 5, 10, 15, 75, 80, 200, 205];           // ogni 5 s: buco solo oltre 60 s
    const slow = [0, 60, 120, 180, 240, 360, 600, 660];      // ogni minuto: buco solo oltre 3 minuti
    const ds = g([{data: pts(fast)}, {data: pts(slow)}, {data: pts(fast.map(x => x * 1000))}], 1);
    const ms = g([{data: pts(fast.map(x => x * 1000))}], 1000);
    console.log(JSON.stringify({max: ds.map(d => d.spanGaps), fast: ds[0].$gap.holes, slow: ds[1].$gap.holes,
      ms: ms[0].$gap.holes, edges: g.holes([ds[0]], -500, 1000),
      ref: g.holes(g([{data: pts(fast), $ref: true}], 1), 0, 1000)}));
    """
    out = json.loads(subprocess.run(["node", "-e", js, str(STATIC / "gaps.js")], capture_output=True, text=True, check=True).stdout)
    assert out["max"][:2] == [60, 180]
    assert out["fast"] == [[80, 200]] and out["slow"] == [[360, 600]] and out["ms"] == [[80000, 200000]]
    assert out["edges"] == [[-500, 0], [80, 200], [205, 1000]]
    assert out["ref"] == []


def test_gaps_caricato_prima_dei_grafici():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index("/static/chart.umd.js") < html.index("/static/gaps.js") < html.index("function line(")


def test_attese_a_zero_se_la_raccolta_girava(tmp_path):
    db = Storage(str(tmp_path / "w.sqlite"))
    base = 1_700_000_000.0
    with db._lock, db.conn as c:
        for i in (0, 1, 2, 10):                     # buco vero fra il terzo e il quarto campione
            c.execute("INSERT INTO metrics(ts) VALUES(?)", (base + i * 60,))
        for i in (0, 10):
            c.execute("INSERT INTO waits(ts,wait_type,delta_ms,delta_tasks) VALUES(?,?,?,?)", (base + i * 60, "LCK_M_S", 500, 1))
    out = analytics.series_waits(db, 60, t0=base - 1, t1=base + 3600)
    values = out["series"]["LCK_M_S"]
    assert len(out["ts"]) == 4 and values[1:3] == [0.0, 0.0] and values[0] > 0 and values[3] > 0
