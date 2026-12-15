/* QOA v7: shell con menu a gruppi, pagina "Stato di salute", ricerca Ctrl+K, modalità sala controllo.
   Solo interfaccia: usa le API esistenti e lascia intatte tutte le schede della 6.x. */
(function () {
  'use strict';
  const GROUPS = [
    ['Ora', [['home', 'Stato di salute', '◉'], ['brief', 'Riepilogo mattutino', '☀'], ['slo', 'Obiettivi (SLO)', '◎'], ['rt', 'Tempo reale', '∿']]],
    ['Analisi', [['tl', 'Timeline', '≡'], ['ja', 'Analisi job', '☰'], ['cal', 'Calendario job', '▦'], ['heat', 'Heatmap e baseline', '▩'], ['diff', 'Cosa è cambiato', '⇄'],
                 ['deploy', 'Deploy e modifiche', '⚑'], ['cost', 'Costi per app', '€'], ['pln', 'Piani e indici', '⌗'], ['cap', 'Capacità e what-if', '▥'], ['dep', 'Dipendenze', '⌬']]],
    ['Incidenti', [['bl', 'Blocchi', '⛓'], ['inc', 'Incidenti', '⚠'], ['triage', 'Triage casi', '▤'], ['play', 'Playbook', '▶']]],
    ['Sistema', [['backup', 'Backup e manutenzione', '⛁'], ['srv', 'Server', '▣'], ['views', 'Viste salvate', '★'], ['report', 'Report e presentazione', '⎙'], ['audit', 'Audit di Claude', '⚙']]]
  ];
  const V = {};          // viste nuove: id -> {title, load(el), explain(), ctx()}
  const CLASSIC = new Set(['rt', 'ja', 'inc', 'dep', 'cap', 'pln', 'srv']);
  const HASH = {home: '#stato', rt: '#tempo-reale'};
  let CUR = 'home', homeTimer = null, homeChart = null;

  // ---------- menu laterale ----------
  function buildSide() {
    const side = document.createElement('nav');
    side.id = 'side'; side.setAttribute('aria-label', 'Sezioni');
    side.innerHTML = GROUPS.map(([g, items]) => `<div class="sg">${esc(g)}</div>` +
      items.map(([id, label, ic]) => `<button data-tab="${id}" onclick="showTab('${id}')"><span class="ic" aria-hidden="true">${ic}</span>${esc(label)}<span class="bd" id="bd-${id}"></span></button>`).join('')).join('') +
      `<div class="sg">Strumenti</div>
       <button onclick="v7.palette()"><span class="ic" aria-hidden="true">⌕</span>Cerca<span class="kb">Ctrl K</span></button>
       <button onclick="v7.claude()"><span class="ic" aria-hidden="true">✦</span>Pannello Claude</button>
       <button onclick="v7.sala()"><span class="ic" aria-hidden="true">▣</span>Sala controllo</button>`;
    document.body.insertBefore(side, document.body.firstChild);
    document.body.classList.add('v7');
  }
  function markSide() {
    document.querySelectorAll('#side button[data-tab]').forEach(b => b.classList.toggle('on', b.dataset.tab === CUR));
  }

  // ---------- showTab ----------
  const origShowTab = window.showTab;
  function hideNew() { document.querySelectorAll('main.v7v').forEach(m => { m.style.display = 'none'; }); $('mainHOME').style.display = 'none'; }
  function viewEl(id) {
    let el = $('v7v-' + id);
    if (!el) { el = document.createElement('main'); el.id = 'v7v-' + id; el.className = 'v7v'; el.style.display = 'none'; $('mainHOME').parentNode.insertBefore(el, $('mainHOME')); }
    return el;
  }
  window.showTab = function (t) {
    CUR = t; stopHomeTimer(); stopViewTimer();
    hideNew();
    if (t === 'home') {
      origShowTab('__home'); $('mainHOME').style.display = '';
      try { history.replaceState(null, '', '#stato'); } catch (e) {}
      homeLoad(); startHomeTimer();
    } else if (V[t]) {
      origShowTab('__home');
      const el = viewEl(t); el.style.display = '';
      try { history.replaceState(null, '', '#' + t); } catch (e) {}
      Promise.resolve(V[t].load(el)).catch(e => { el.innerHTML = '<div class="card"><div class="empty">Errore: ' + esc(e.message) + '</div></div>'; });
    } else {
      origShowTab(t);
      if (t === 'rt') { try { history.replaceState(null, '', location.hash && /^#z=/.test(location.hash) ? location.hash : '#tempo-reale'); } catch (e) {} }
      if (t === 'pln' && V.flame) V.flame.load($('mainPLN'));
    }
    if (t !== 'views') window.__v7prev = {tab: t, hash: location.hash || '#' + t};
    markSide(); panelUpdate();
  };
  let viewTimer = null;
  function startViewTimer(fn, ms) { stopViewTimer(); viewTimer = setInterval(() => { if (!document.hidden) fn(); }, ms); }
  function stopViewTimer() { if (viewTimer) clearInterval(viewTimer); viewTimer = null; }

  // ---------- pagina Stato di salute ----------
  const LV = {ok: ['ok', 'Tutto nella norma'], info: ['ok', 'Tutto nella norma'], warn: ['warn', 'Attenzione'], crit: ['crit', 'Serve attenzione']};
  function startHomeTimer() { stopHomeTimer(); homeTimer = setInterval(() => { if (CUR === 'home' && !document.hidden) homeLoad(); }, 10000); }
  function stopHomeTimer() { if (homeTimer) clearInterval(homeTimer); homeTimer = null; }

  async function homeLoad() {
    try {
      const [h, live, inc, met] = await Promise.all([
        get('/api/health/summary'), get('/api/live'), get('/api/incidents?days=2'), get('/api/metrics?minutes=480').catch(() => [])
      ]);
      renderHome(h, live, inc, met);
    } catch (e) { /* login redirect o server giù: riprova al prossimo giro */ }
  }

  function renderHome(h, live, inc, met) {
    const [cls, word] = LV[h.level] || LV.ok;
    const lm = (live && live.metrics) || {};
    $('hmLight').className = 'light ' + cls;
    $('hmWord').textContent = word;
    $('hmHead').textContent = h.headline;
    const blocked = lm.blocked_processes || 0;
    const k = (l, v, c) => `<div class="kpi ${c || ''}"><div class="l">${l}</div><div class="v">${v}</div></div>`;
    $('hmKpis').innerHTML =
      k('CPU SQL', fmtN(lm.cpu_sql) + '%', lm.cpu_sql >= 90 ? 'crit' : lm.cpu_sql >= 70 ? 'warn' : '') +
      k('Sessioni bloccate', fmtN(lm.blocked_processes), blocked > 0 ? 'crit' : '') +
      k('Richieste attive', fmtN(lm.active_requests)) +
      k('Job in esecuzione', fmtN(lm.running_jobs));
    const label = {crit: 'grave', warn: 'attenzione', info: 'nota'};
    $('hmItems').innerHTML = h.items.length ? h.items.map(i =>
      `<div class="rec ${i.level === 'crit' ? 'critical' : i.level === 'warn' ? 'warning' : ''}"><span class="tag ${i.level === 'crit' ? 'bad' : i.level === 'warn' ? 'warn' : ''}">${label[i.level] || ''}</span> ${esc(i.text)}
        <button onclick="showTab('${esc(i.target || 'rt')}')">Apri</button></div>`).join('')
      : '<div class="empty">Niente da segnalare: nessun incidente in corso, nessun job a rischio, nessun errore recente.</div>';
    const open = (inc || []).filter(x => x.status === 'open');
    $('hmInc').innerHTML = open.length ? open.slice(0, 6).map(x =>
      `<div class="rec ${x.severity === 'critical' ? 'critical' : 'warning'}"><b>${esc(x.title)}</b>
        <div class="mut">da ${fmtDT(x.first_ts)}${x.seen_before ? ' · già visto ' + x.seen_before + ' volte' : ''}</div>
        <button onclick="showTab('inc')">Apri gli incidenti</button></div>`).join('')
      : '<div class="empty">Nessun incidente aperto.</div>';
    const b = $('bd-inc'); if (b) b.textContent = open.length ? open.length : '';
    const bh = $('bd-home'); if (bh) bh.textContent = h.level === 'crit' ? '●' : h.level === 'warn' ? '●' : '';
    if (bh) bh.className = 'bd ' + (h.level === 'crit' ? 'crit' : 'warn');
    drawSpark(met);
    $('hmUpd').textContent = 'aggiornato alle ' + new Date().toLocaleTimeString('it-IT');
    const bar = $('salaClock'); if (bar) bar.textContent = new Date().toLocaleTimeString('it-IT');
  }

  function drawSpark(met) {
    const cv = $('hmChart');
    if (!cv || !window.Chart || !Array.isArray(met) || !met.length) return;
    const pts = met.filter((_, i) => i % Math.max(1, Math.floor(met.length / 240)) === 0).map(r => ({x: r.ts * 1000, y: r.cpu_sql}));
    if (homeChart) homeChart.destroy();
    const st = getComputedStyle(document.documentElement);
    homeChart = new Chart(cv, {
      type: 'line',
      data: {datasets: [{label: 'CPU SQL %', data: pts, borderColor: st.getPropertyValue('--acc').trim() || '#4f9cf9', borderWidth: 1.6, pointRadius: 0, tension: .2}]},
      options: {animation: false, maintainAspectRatio: false, parsing: false, scales: {x: {type: 'linear', ticks: {callback: v => new Date(v).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'}), maxTicksLimit: 8}}, y: {min: 0, max: 100}}, plugins: {legend: {display: false}}}
    });
  }

  // ---------- ricerca Ctrl+K ----------
  let palItems = [], palSel = 0, palDyn = [];
  function baseCommands() {
    const nav = []; GROUPS.forEach(([g, items]) => items.forEach(([id, label]) => nav.push({t: label, k: 'scheda', run: () => showTab(id)})));
    return nav.concat([
      {t: 'Impostazioni', k: 'comando', run: () => openSettings()},
      {t: 'Notifiche', k: 'comando', run: () => toggleNotif()},
      {t: 'Cambia tema (scuro, chiaro, automatico)', k: 'comando', run: () => cycleTheme()},
      {t: 'Sala controllo', k: 'comando', run: () => v7.sala()},
      {t: 'Report delle ultime 24 ore', k: 'comando', run: () => { location = '/api/export/report?hours=24'; }}
    ]);
  }
  async function palLoadDyn() {
    palDyn = [];
    try {
      const [rank, inc] = await Promise.all([get('/api/jobanalysis/ranking?days=30').catch(() => null), get('/api/incidents?days=30').catch(() => [])]);
      ((rank && rank.jobs) || []).forEach(j => palDyn.push({t: j.job, k: 'job', run: () => { showTab('ja'); setTimeout(() => jaOpen(j.job), 150); }}));
      (inc || []).slice(0, 40).forEach(x => palDyn.push({t: '#' + x.id + ' ' + x.title, k: 'incidente', run: () => { showTab('inc'); setTimeout(() => window.incOpen && incOpen(x.id), 150); }}));
    } catch (e) {}
    palRender();
  }
  function palRender() {
    const q = ($('palQ').value || '').trim().toLowerCase();
    const all = baseCommands().concat(palDyn);
    palItems = (q ? all.filter(i => i.t.toLowerCase().includes(q)) : all.slice(0, 12)).slice(0, 14);
    palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
    $('palList').innerHTML = palItems.length ? palItems.map((i, n) => `<button class="${n === palSel ? 'on' : ''}" data-n="${n}"><span>${esc(i.t)}</span><span class="mut">${esc(i.k)}</span></button>`).join('') : '<div class="empty">Nessun risultato.</div>';
  }
  function palGo(n) { const it = palItems[n]; if (!it) return; $('pal').close(); it.run(); }

  function buildPalette() {
    const d = document.createElement('dialog');
    d.id = 'pal'; d.className = 'dd';
    d.innerHTML = '<div class="dpad"><input type="search" id="palQ" placeholder="Cerca un job, un incidente, una scheda o un comando…" autocomplete="off" aria-label="Cerca"><div id="palList"></div><div class="mut" style="font-size:11px">↑ ↓ per scegliere · Invio per aprire · Esc per chiudere</div></div>';
    document.body.appendChild(d);
    $('palQ').addEventListener('input', () => { palSel = 0; palRender(); });
    $('palQ').addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') { palSel = Math.min(palItems.length - 1, palSel + 1); palRender(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { palSel = Math.max(0, palSel - 1); palRender(); e.preventDefault(); }
      else if (e.key === 'Enter') { palGo(palSel); e.preventDefault(); }
    });
    $('palList').addEventListener('click', e => { const b = e.target.closest('button[data-n]'); if (b) palGo(+b.dataset.n); });
  }
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); v7.palette(); }
  });

  // ---------- sala controllo ----------
  function sala(on) {
    const b = document.body;
    on = on === undefined ? !b.classList.contains('sala') : on;
    b.classList.toggle('sala', on);
    if (on) { showTab('home'); try { document.documentElement.requestFullscreen && document.documentElement.requestFullscreen(); } catch (e) {} }
    else { try { document.fullscreenElement && document.exitFullscreen(); } catch (e) {} }
  }

  // ---------- pannello Claude laterale ----------
  const GENERIC = {
    rt: 'Tutti i grafici in tempo reale. Trascina su un grafico per ingrandire; i riquadri rossi sono i blocchi, le righe tratteggiate le anomalie.',
    ja: 'Storico dei job: classifica, proposte di miglioramento e dettaglio per job.', inc: 'Incidenti: avvisi correlati raggruppati con la probabile causa.',
    dep: 'Mappa di cosa usa un oggetto e chi viene colpito se si ferma.', cap: 'Simulazioni sugli orari e crescita dei job.',
    pln: 'Piani di esecuzione, query peggiorate e indici.', srv: 'Stato di tutte le istanze monitorate.', home: 'Stato di salute del server.'
  };
  let panelOpen = false, panelHist = [];
  function ctxText() {
    const v = V[CUR];
    if (v && v.ctx) { try { return v.ctx(); } catch (e) {} }
    const hh = window.HEALTH;
    return (hh ? 'Stato: ' + hh.headline + '. ' + hh.items.map(i => i.text).join(' | ') : '').slice(0, 1800);
  }
  function label(id) { for (const [, items] of GROUPS) for (const [i, l] of items) if (i === id) return l; return id; }
  function panelUpdate() {
    if (!panelOpen) return;
    const v = V[CUR];
    $('clpWhere').textContent = label(CUR);
    $('clpExplain').textContent = (v && v.explain && v.explain()) || GENERIC[CUR] || '';
    const asks = (v && v.asks) || ['Cosa richiede attenzione adesso?', 'Spiegami questa schermata', 'È già successo nelle ultime settimane?'];
    $('clpAsks').innerHTML = asks.map(q => `<button data-q="${esc(q)}">${esc(q)}</button>`).join('');
  }
  function buildPanel() {
    const a = document.createElement('aside'); a.id = 'clp'; a.setAttribute('aria-label', 'Pannello Claude');
    a.innerHTML = `<div class="ch"><b>Claude</b><span class="mut">con la tua utenza, via MCP</span><button onclick="v7.claude(false)" aria-label="Chiudi">✕</button></div>
      <div class="mut up">Stai guardando: <span id="clpWhere"></span></div><div id="clpExplain" class="ex"></div>
      <div class="mut up">Domande suggerite</div><div id="clpAsks"></div><div id="clpLog"></div>
      <div class="cf"><textarea id="clpQ" rows="2" placeholder="Chiedi qualcosa su questa schermata" aria-label="Domanda a Claude"></textarea><button id="clpSend">Invia</button></div>
      <div class="mut" style="font-size:11px">Claude parte solo quando premi Invia. Usa solo strumenti in lettura.</div>`;
    document.body.appendChild(a);
    $('clpAsks').addEventListener('click', e => { const b = e.target.closest('button[data-q]'); if (b) { $('clpQ').value = b.dataset.q; $('clpQ').focus(); } });
    $('clpSend').onclick = clpSend;
  }
  async function clpSend() {
    const q = $('clpQ').value.trim(); if (!q) return;
    const log = $('clpLog'); const id = 'a' + Date.now();
    log.insertAdjacentHTML('afterbegin', `<div class="msg" id="${id}"><div class="q">${esc(q)}</div><div class="r mut">Claude sta lavorando…</div></div>`);
    $('clpQ').value = '';
    try {
      const r = await fetch('/api/v7/ask', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({question: q, view: label(CUR), context: ctxText()})});
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || r.status);
      for (let i = 0; i < 100; i++) {
        await new Promise(res => setTimeout(res, 3000));
        const s = await get('/api/v7/ask/' + j.id);
        if (s.status === 'done') { const x = s.result || {}; $(id).querySelector('.r').innerHTML = esc(x.analysis || '').replace(/\n/g, '<br>') + (x.resolution ? '<div class="mut" style="margin-top:6px"><b>Cosa fare:</b> ' + esc(x.resolution) + '</div>' : ''); return; }
        if (s.status === 'error') throw new Error(s.error || 'errore');
      }
      throw new Error('tempo scaduto');
    } catch (e) { $(id).querySelector('.r').innerHTML = '<span style="color:var(--crit)">' + esc(e.message) + '</span>'; }
  }

  window.v7 = {
    view(id, def) { V[id] = def; },
    el: viewEl, timer: startViewTimer, label, route() { routeHash(); },
    claude(on) { panelOpen = on === undefined ? !panelOpen : on; document.body.classList.toggle('clp-open', panelOpen); panelUpdate(); },
    ask(q) { v7.claude(true); $('clpQ').value = q; $('clpQ').focus(); },
    palette() { const d = $('pal'); if (!d.open) { d.showModal(); $('palQ').value = ''; palSel = 0; palRender(); palLoadDyn(); $('palQ').focus(); } },
    sala, home: homeLoad
  };

  // ---------- avvio ----------
  buildSide(); buildPalette(); buildPanel();
  function routeHash() {
    const h = location.hash;
    const legacy = h === '#analisi-job' || /^#analisi-job\//.test(h) || ['#incidenti', '#dipendenze', '#capacita', '#piani', '#server'].includes(h) || /^#z=/.test(h) || /notif=/.test(h);
    const id = h.replace(/^#/, '');
    if (h === '#tempo-reale' || /^#z=/.test(h)) showTab('rt');
    else if (V[id]) showTab(id);
    else if (!legacy || h === '' || h === '#stato') showTab('home');
    else { CUR = ({'#analisi-job': 'ja', '#incidenti': 'inc', '#dipendenze': 'dep', '#capacita': 'cap', '#piani': 'pln', '#server': 'srv'})[h.split('/')[0]] || 'rt'; markSide(); }
  }
  routeHash();
})();
