/* v9.9: pagina «Salute di QOA» (Server e manutenzione). Usa $, esc, get di index.html e v7.view di v7.js. */
(function () {
  'use strict';
  const css = document.createElement('style');
  css.textContent = `
.sc-head{display:flex;align-items:center;gap:16px;flex-wrap:wrap}.sc-head .sc-t{flex:1 1 320px;min-width:0}.sc-head .sc-h{font-size:22px;font-weight:700;overflow-wrap:anywhere}
.sc-row{display:grid;grid-template-columns:88px 1fr 52px;gap:8px;align-items:center;margin-top:4px;font-size:12px;color:var(--mut)}
.sc-track{position:relative;height:18px;border-radius:4px;overflow:hidden;background:transparent;border:1px solid var(--line)}
.sc-seg{position:absolute;top:0;bottom:0;min-width:2px}.sc-seg.on{background:var(--ok);min-width:0}.sc-seg.off{background:var(--mut)}
.sc-hours{display:flex;justify-content:space-between}.sc-key{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 5px 0 12px}
.sc-kv{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;margin:0}.sc-kv dt{color:var(--mut)}.sc-kv dd{margin:0;overflow-wrap:anywhere}
.sc-err{color:var(--crit);font-size:12px;overflow-wrap:anywhere}.sc-scroll{max-height:340px;overflow:auto}`;
  document.head.appendChild(css);

  const NA = '<span class="mut">non ancora disponibile</span>';
  const num = (x, d = 0) => x.toLocaleString('it-IT', {maximumFractionDigits: d});
  const size = b => b == null ? NA : b >= 1073741824 ? num(b / 1073741824, 1) + ' GB' : b >= 1048576 ? num(b / 1048576, 1) + ' MB' : num(b / 1024) + ' KB';
  const hm = t => new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'});
  const day = t => new Date(t * 1000).toLocaleDateString('it-IT', {weekday: 'short', day: '2-digit', month: '2-digit'});
  const when = t => t ? day(t) + ' ' + hm(t) : NA;
  const dur = s => { s = Math.max(0, s || 0); return s < 90 ? Math.round(s) + ' secondi' : s < 5400 ? Math.round(s / 60) + ' minuti' : s < 172800 ? num(s / 3600, 1) + ' ore' : num(s / 86400, 1) + ' giorni'; };
  const every = s => !s ? '' : s < 90 ? 'ogni ' + Math.round(s) + ' s' : s < 5400 ? 'ogni ' + Math.round(s / 60) + ' min' : 'ogni ' + num(s / 3600) + ' h';
  const secs = s => s < 0.001 ? 'meno di 1 millisecondo' : s < 1 ? Math.round(s * 1000) + ' millisecondi' : num(s, 1) + ' secondi';
  const bad = x => !x || x.unavailable;
  const card = (title, body) => `<div class="card"><h2>${title}</h2>${body}</div>`;
  const nd = '<div class="empty">Sezione non disponibile.</div>';
  const kv = l => `<dl class="sc-kv">${l.filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  let ROLE = null, last = null;

  function strip(c, now) {
    if (c.first_sample == null) return '<div class="empty">Non ancora disponibile: nessun dato salvato.</div>';
    const rows = [], d = new Date(now * 1000);
    for (let i = 0; i < 7; i++) {      // i giorni del calendario (con il cambio d'ora durano 23 o 25 ore)
      const a = new Date(d.getFullYear(), d.getMonth(), d.getDate() - i).getTime() / 1000;
      const b = new Date(d.getFullYear(), d.getMonth(), d.getDate() - i + 1).getTime() / 1000;
      const seg = (from, to, cls, tip) => to > from ? `<span class="sc-seg ${cls}" style="left:${(100 * (from - a) / (b - a)).toFixed(3)}%;width:${(100 * (to - from) / (b - a)).toFixed(3)}%" title="${esc(tip)}"></span>` : '';
      const lo = Math.max(a, c.first_sample), hi = Math.min(b, now);
      let h = seg(a, Math.min(b, c.first_sample), 'off', 'Nessun dato salvato');
      h += seg(lo, hi, 'on', day(a) + ': dati presenti');
      let missing = 0;
      c.gaps.forEach(g => { const x = Math.max(g.t0, lo), y = Math.min(g.t1, hi); if (y > x) { missing += y - x; h += seg(x, y, 'off', `Nessun dato ${span(g)} (${dur(g.dur_s)}): ${g.reason}`); } });
      const pct = hi > lo ? Math.floor(100 * (1 - missing / (hi - lo))) + '%' : '–';
      rows.push(`<div class="sc-row"><span>${day(a)}</span><span class="sc-track">${h}</span><span style="text-align:right">${pct}</span></div>`);
    }
    return rows.join('') + '<div class="sc-row"><span></span><span class="sc-hours"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></span><span></span></div>' +
      '<div class="mut" style="font-size:12px;margin-top:4px"><span class="sc-key" style="background:var(--ok);margin-left:0"></span>ci sono dati<span class="sc-key" style="background:var(--mut)"></span>nessun dato. Passa il mouse sul grigio per orari e motivo.</div>';
  }
  const span = g => day(g.t0) === day(g.t1) ? `dalle ${hm(g.t0)} ${g.ongoing ? 'a ora' : 'alle ' + hm(g.t1)}` : `da ${when(g.t0)} ${g.ongoing ? 'a ora' : 'a ' + when(g.t1)}`;

  function gapList(c) {
    if (!c.gaps.length) return `<div class="empty">${c.first_sample == null ? 'Non ancora disponibile.' : 'Nessuna interruzione negli ultimi 7 giorni.'}</div>`;
    return '<div class="sc-scroll"><table><tr><th>Quando</th><th>Durata</th><th>Motivo</th></tr>' + c.gaps.map(g =>
      `<tr><td style="white-space:nowrap">${day(g.t0)} ${hm(g.t0)} – ${g.ongoing ? '<span class="tag bad">in corso</span>' : (day(g.t0) === day(g.t1) ? '' : day(g.t1) + ' ') + hm(g.t1)}</td><td style="white-space:nowrap">${dur(g.dur_s)}</td><td>${esc(g.reason)}</td></tr>`).join('') + '</table></div>';
  }

  function reads(c, parts, now) {
    const cov = x => !x ? NA : num(x.pct, 1) + '% del tempo' + (x.partial ? ` <span class="mut">(dati solo da ${when(x.since)})</span>` : '');
    return kv([['Ultimo dato', c.last_sample ? when(c.last_sample) + ` <span class="mut">(${dur(now - c.last_sample)} fa)</span>` : NA],
      ['Ultime 24 ore', cov(c.coverage_24h)], ['Ultimi 7 giorni', cov(c.coverage_7d)],
      ['Durata di una lettura', c.fetch ? `di solito ${secs(c.fetch.median_s)}, la più lunga ${secs(c.fetch.max_s)} <span class="mut">(ultime ${c.fetch.n})</span>` : NA],
      ['Si legge ogni', num(c.poll_s) + ' secondi'],
      c.last_error ? ['Ultimo errore', `<span class="sc-err">${esc(c.last_error)}</span>`] : null]);
  }

  function checks(parts) {
    if (parts == null) return NA;
    if (!Array.isArray(parts)) return nd;
    if (!parts.length) return NA;
    return '<div class="sc-scroll"><table><tr><th>Controllo</th><th>Ultima riuscita</th><th>Prossima</th></tr>' + parts.map(p =>
      `<tr><td>${esc(p.name)}<div class="mut" style="font-size:11px">${every(p.every_s)}</div>${p.error ? `<div class="sc-err">Errore: ${esc(p.error)}</div>` : ''}</td>
        <td>${p.last_ok ? when(p.last_ok) : '<span class="mut">non ancora</span>'}</td><td>${p.next ? when(p.next) : '<span class="mut">–</span>'}</td></tr>`).join('') + '</table></div>';
  }

  function space(s) {
    if (bad(s)) return nd;
    const h = s.history;
    const grow = s.per_day_bytes == null ? NA : `circa ${size(s.per_day_bytes)} al giorno` +
      (s.full_bytes ? `. Con ${s.retention_days} giorni arriverà a circa ${size(s.full_bytes)}.` : '. I giorni da conservare sono pieni: non dovrebbe crescere molto.');
    return kv([['Dati di QOA', size(s.db_bytes) + (s.wal_bytes ? ` <span class="mut">+ ${size(s.wal_bytes)} in scrittura</span>` : '')],
      ['Storico lungo', !h ? 'spento' : h.kind === 'file' ? size(h.bytes) : 'su SQL Server <span class="mut">(spazio non misurato)</span>'],
      ['Log', size(s.log_bytes)], ['Crescita', grow],
      ['Giorni salvati', `${num(s.days_held, 1)} su ${s.retention_days} <span class="mut">(storico job: ${s.job_days})</span>`],
      ['Righe', `${num(s.rows.requests)} richieste, ${num(s.rows.waits)} attese, ${num(s.rows.metrics)} letture`]]);
  }

  function alerts(a) {
    if (bad(a)) return nd;
    const row = c => !c.configured ? '<span class="mut">non configurato</span>' : c.last_ts == null ? '<span class="mut">nessun invio da quando QOA è partito</span>'
      : (c.ok ? '<span class="tag save">inviato</span> ' : '<span class="tag bad">non partito</span> ') + when(c.last_ts) +
        (c.failed ? ` <span class="mut">(${c.failed} falliti sugli ultimi ${c.recent})</span>` : '') + (c.error ? `<div class="sc-err">${esc(c.error)}</div>` : '');
    const p = a.push;
    return kv(a.channels.map(c => [c.name, row(c)]).concat([['Notifiche push', !p.enabled ? 'spente' : p.available === false ? 'non disponibili' : p.devices === 1 ? '1 dispositivo' : p.devices + ' dispositivi']]));
  }

  function services(s) {
    const line = x => typeof x === 'string' ? esc(x) : NA;
    const u = s.update;
    const upd = bad(u) ? NA : `versione ${esc(u.version)}` + (!u.enabled ? '. Controllo aggiornamenti spento.' : !u.last_check ? '. Nessun controllo ancora fatto.'
      : `. Ultimo controllo ${when(u.last_check)}: ${u.error ? 'non riuscito (' + esc(u.error) + ')' : u.newer ? 'c\'è la ' + esc(u.latest) : 'sei aggiornato'}.`);
    return kv([['Power BI', line(s.pbi)], ['Claude', line(s.claude)], ['Aggiornamenti', upd]]);
  }

  function render(el, r) {
    const c = r.collection, lv = {ok: 'ok', warn: 'warn', crit: 'crit'}[r.level] || 'warn';
    const canAct = ROLE === 'operator' || ROLE === 'admin', admin = ROLE === 'admin';
    const scroll = [...el.querySelectorAll('.sc-scroll')].map(x => x.scrollTop);
    el.innerHTML = `<div class="phead"><div class="pt"><h1>Salute di QOA</h1><p>QOA sta raccogliendo i dati? Se no, da quando e perché.</p></div>
        <div class="pc"><button id="scRe" ${canAct ? '' : 'disabled title="Serve il ruolo operatore o amministratore"'}>Riapri la connessione</button>
        <button id="scDl" ${admin ? 'title="Configurazione senza password e ultimi log, in un file zip"' : 'disabled title="Serve il ruolo amministratore"'}>Scarica la diagnostica</button></div></div>
      <section class="card sc-head"><span class="light ${lv}"></span><div class="sc-t"><div class="sc-h">${esc(r.headline)}</div><div class="mut">aggiornato alle ${hm(r.now)}</div></div></section>` +
      (bad(c) ? card('Ultimi 7 giorni', nd) : `<section class="card"><h2>Ultimi 7 giorni</h2>${strip(c, r.now)}</section><section class="card"><h2>Interruzioni</h2>${gapList(c)}</section>`) +
      `<section class="grid2">${card('Letture dal server', bad(c) ? nd : reads(c, r.parts, r.now))}${card('Controlli periodici', checks(r.parts))}</section>
       <section class="grid2">${card('Spazio', space(r.space))}${card('Avvisi inviati', alerts(r.alerts))}</section>` + card('Altri servizi', services(r.services));
    el.querySelectorAll('.sc-scroll').forEach((x, i) => { x.scrollTop = scroll[i] || 0; });
    $('scRe').onclick = async () => {
      $('scRe').disabled = true;
      try {
        const res = await fetch('/api/selfcheck/reconnect', {method: 'POST'});
        const j = await res.json().catch(() => ({}));
        await qoaAlert(res.ok ? j.detail : 'Non riuscito: ' + (j.detail || j.error || res.status));
        setTimeout(() => load(el), 1500);
      } catch (e) { qoaAlert('Il programma di monitoraggio non risponde.'); }
      if ($('scRe')) $('scRe').disabled = false;
    };
    $('scDl').onclick = () => { location.href = '/api/selfcheck/export'; };
  }

  async function load(el) {
    if (ROLE == null) { try { const me = await get('/api/me'); ROLE = me.auth ? me.role : 'admin'; } catch (e) { /* riprova al prossimo giro */ } }
    last = await get('/api/selfcheck');
    render(el, last);
  }

  window.v7.view('self', {
    explain: () => last ? last.headline : 'Controlla se QOA sta raccogliendo i dati.',
    ctx: () => last && last.collection && last.collection.gaps ? `Salute di QOA: ${last.headline}. Interruzioni 7 giorni: ${last.collection.gaps.slice(0, 8).map(g => when(g.t0) + ' ' + dur(g.dur_s) + ' ' + g.reason).join('; ')}` : '',
    asks: ['Perché mancano dei dati?', 'Quanto spazio servirà?'],
    async load(el) {
      if (!el.firstChild) el.innerHTML = '<div class="card"><div class="empty">Controllo in corso…</div></div>';
      await load(el);
      window.v7.timer(() => load(el).catch(() => { /* server giù: resta l'ultima fotografia, il banner in alto lo dice */ }), 20000);
    }
  });
})();
