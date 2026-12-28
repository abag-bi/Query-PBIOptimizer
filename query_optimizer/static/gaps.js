// Grafici nel tempo senza linee inventate: dove mancano i campioni (PC spento, raccolta ferma) la linea si interrompe
// e compare una fascia grigia «nessun dato». Va caricato dopo chart.umd.js e prima di chi disegna grafici.
(function () {
  const median = a => { const s = a.slice().sort((x, y) => x - y); return s[s.length >> 1] || 0; };

  // unit: 1 se l'asse x è in secondi, 1000 se in millisecondi.
  // $ref = serie di riferimento (ieri, fascia attesa): si spezza anche lei ma non dice se la raccolta era ferma.
  function qoaGaps(datasets, unit) {
    datasets.forEach(d => {
      const xs = (d.data || []).map(p => p.x);
      const max = Math.max(60 * unit, 3 * median(xs.slice(1).map((x, i) => x - xs[i])));
      d.spanGaps = max;       // numero: Chart.js unisce due punti solo se distano meno di così
      d.$gap = {max, first: xs[0], last: xs[xs.length - 1], n: xs.length,
                holes: xs.slice(1).map((x, i) => [xs[i], x]).filter(h => h[1] - h[0] > max)};
    });
    return datasets;
  }

  // Buchi del grafico, compresi quelli prima del primo campione e dopo l'ultimo.
  function holes(datasets, from, to) {
    let g = null;
    datasets.forEach(d => { if (d.$gap && !d.$ref && !d.$band && (!g || d.$gap.n > g.n)) g = d.$gap; });
    if (!g || g.n < 2) return [];
    const out = g.holes.slice();
    if (g.first - from > g.max) out.unshift([from, g.first]);
    if (to - g.last > g.max) out.push([g.last, to]);
    return out;
  }
  qoaGaps.holes = holes;
  window.qoaGaps = qoaGaps;

  if (window.Chart) Chart.register({id: 'qoaGaps', beforeDatasetsDraw(ch) {
    const x = ch.scales.x, a = ch.chartArea;
    if (!x || !a) return;
    const c = ch.ctx;
    c.save(); c.font = '11px system-ui'; c.textAlign = 'center'; c.textBaseline = 'middle';
    for (const [t0, t1] of holes(ch.data.datasets, x.min, x.max)) {
      const l = Math.max(a.left, x.getPixelForValue(t0)), r = Math.min(a.right, x.getPixelForValue(t1));
      if (r <= l) continue;
      c.fillStyle = '#8493a326'; c.fillRect(l, a.top, r - l, a.bottom - a.top);
      if (r - l >= 60) { c.fillStyle = '#8493a3'; c.fillText('nessun dato', (l + r) / 2, (a.top + a.bottom) / 2); }
    }
    c.restore();
  }});
})();
