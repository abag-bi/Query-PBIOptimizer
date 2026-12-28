/* QOA v7: shell con menu a gruppi, pagina "Stato di salute", ricerca Ctrl+K, modalità sala controllo.
   Solo interfaccia: usa le API esistenti e lascia intatte tutte le schede della 6.x. */
(function () {
  'use strict';
  // v9.2: menu ridotto a 12 voci; le pagine accorpate diventano schede (HUBS) della stessa voce
  const GROUPS = [
    ['Ora', [['home', 'Stato di salute', 'pulse'], ['rt', 'Tempo reale', 'wave'], ['sum', 'Riepilogo e report', 'doc']]],
    ['Analisi', [['tl', 'Timeline', 'bars'], ['ja', 'Analisi job', 'list'], ['load', 'Carico e orari', 'grid'], ['chg', 'Cambiamenti', 'flag'],
                 ['pln', 'Piani e indici', 'tree'], ['dep', 'Dipendenze', 'nodes']]],
    ['Problemi', [['bl', 'Blocchi', 'lock'], ['inc', 'Incidenti', 'alert']]],
    ['Sistema', [['srvh', 'Server e manutenzione', 'server']]]
  ];
  const HUBS = {
    sum: [['brief', 'Stanotte'], ['slo', 'Obiettivi'], ['report', 'Report']],
    load: [['cal', 'Calendario'], ['heat', 'Heatmap e baseline'], ['cap', 'What-if e capacità'], ['cost', 'Costi per app']],
    chg: [['diff', 'Cosa è cambiato'], ['deploy', 'Registro modifiche']],
    bl: [['bl', 'Catene e grafo'], ['play', 'Playbook']],
    inc: [['inc', 'Elenco'], ['triage', 'Bacheca']],
    srvh: [['srv', 'Server'], ['backup', 'Backup e manutenzione'], ['self', 'Salute di QOA']]
  };
  // pagine raggiungibili dalla ricerca anche se non sono nel menu
  const EXTRA = [['views', 'Viste salvate'], ['audit', 'Audit di Claude'], ['brief', 'Riepilogo mattutino'], ['slo', 'Obiettivi (SLO)'], ['report', 'Report e presentazione'],
    ['cal', 'Calendario job'], ['heat', 'Heatmap e baseline'], ['cap', 'Capacità e what-if'], ['cost', 'Costi per app'], ['diff', 'Cosa è cambiato'], ['deploy', 'Deploy e modifiche'],
    ['play', 'Playbook'], ['triage', 'Triage casi'], ['srv', 'Server'], ['backup', 'Backup e manutenzione'], ['self', 'Salute di QOA']];
  const HUB_OF = {}; Object.entries(HUBS).forEach(([h, subs]) => subs.forEach(([id]) => { HUB_OF[id] = h; }));
  const HUB_LAST = {};
  const ICO = {
    pulse: '<path d="M3 12h4l2-6 4 12 2-6h6"/>', wave: '<path d="M3 15c3 0 3-6 6-6s3 6 6 6 3-6 6-6"/>', doc: '<path d="M7 3h7l4 4v14H7z"/><path d="M10 12h6M10 16h6"/>',
    bars: '<path d="M4 6h10M4 12h16M4 18h7"/>', list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>', grid: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M4 10h16M10 4v16"/>',
    flag: '<path d="M5 21V4h12l-2 4 2 4H5"/>', tree: '<circle cx="6" cy="6" r="2"/><circle cx="18" cy="12" r="2"/><circle cx="6" cy="18" r="2"/><path d="M8 6h4v12H8M12 12h4"/>',
    nodes: '<circle cx="5" cy="12" r="2"/><circle cx="19" cy="5" r="2"/><circle cx="19" cy="19" r="2"/><path d="M7 11l10-5M7 13l10 5"/>',
    lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>', alert: '<path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18h.01"/>',
    server: '<rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>', screen: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'
  };
  const ico = k => `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${ICO[k] || ''}</svg>`;
  const V = {};          // viste nuove: id -> {title, load(el), explain(), ctx()}
  const CLASSIC = new Set(['rt', 'ja', 'inc', 'dep', 'cap', 'pln', 'srv']);
  const HASH = {home: '#stato', rt: '#tempo-reale'};
  let CUR = 'home', homeTimer = null, homeChart = null;

  // ---------- menu laterale ----------
  function buildSide() {
    const side = document.createElement('nav');
    side.id = 'side'; side.setAttribute('aria-label', 'Sezioni');
    side.innerHTML = GROUPS.map(([g, items]) => `<div class="sg">${esc(g)}</div>` +
      items.map(([id, label, ic]) => `<button data-tab="${id}" onclick="showTab('${id}')">${ico(ic)}${esc(label)}<span class="bd" id="bd-${id}"></span></button>`).join('')).join('') +
      `<div class="sg">Strumenti</div>
       <button onclick="v7.palette()">${ico('search')}Cerca<span class="kb">Ctrl K</span></button>
       <button onclick="v7.sala()">${ico('screen')}Sala controllo</button>`;
    document.body.insertBefore(side, document.body.firstChild);
    document.body.classList.add('v7');
  }
  function markSide() {
    const top = HUB_OF[CUR] || CUR;
    document.querySelectorAll('#side button[data-tab]').forEach(b => b.classList.toggle('on', b.dataset.tab === top));
    hubBar();
  }

  // ---------- showTab ----------
  const origShowTab = window.showTab;
  function hideNew() { document.querySelectorAll('main.v7v').forEach(m => { m.style.display = 'none'; }); $('mainHOME').style.display = 'none'; }
  function viewEl(id) {
    let el = $('v7v-' + id);
    if (!el) { el = document.createElement('main'); el.id = 'v7v-' + id; el.className = 'v7v'; el.style.display = 'none'; $('mainHOME').parentNode.insertBefore(el, $('mainHOME')); }
    return el;
  }
  function hubBar() {
    let bar = $('hubBar');
    const h = HUB_OF[CUR];
    if (!h) { if (bar) bar.remove(); return; }
    if (!bar) { bar = document.createElement('div'); bar.id = 'hubBar'; bar.className = 'ptabs hubtabs'; bar.setAttribute('role', 'tablist'); }
    const vis = [...document.querySelectorAll('body > main')].find(m => m.style.display !== 'none');
    if (vis && bar.nextElementSibling !== vis) vis.parentNode.insertBefore(bar, vis);
    bar.innerHTML = `<span class="hubt">${esc(label(h))}</span>` + HUBS[h].map(([id, l]) => `<button role="tab" aria-selected="${id === CUR}" class="${id === CUR ? 'on' : ''}" onclick="showTab('${id}')">${esc(l)}</button>`).join('');
  }
  window.showTab = function (t) {
    if (HUBS[t] && !HUBS[t].some(([id]) => id === t)) t = HUB_LAST[t] || HUBS[t][0][0];
    if (HUB_OF[t]) HUB_LAST[HUB_OF[t]] = t;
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
      const [h, live, inc, met, eta, up] = await Promise.all([
        get('/api/health/summary'), get('/api/live'), get('/api/incidents?days=2'), get('/api/metrics?minutes=480').catch(() => []),
        get('/api/eta').catch(() => null), get('/api/upcoming?hours=8').catch(() => [])
      ]);
      if (window.todayLoad) todayLoad();
      if (window.whyLoad) whyLoad();
      renderHome(h, live, inc, met);
      renderNext(eta, up);
    } catch (e) { /* login redirect o server giù: riprova al prossimo giro */ }
  }

  function renderHome(h, live, inc, met) {
    const [cls, word] = LV[h.level] || LV.ok;
    const lm = (live && live.metrics) || {};
    $('hmLight').className = 'light ' + cls;
    $('hmWord').textContent = word;
    $('hmHead').textContent = h.headline === word ? '' : h.headline;
    const blocked = lm.blocked_processes || 0;
    const k = (l, v, c) => `<div class="kpi ${c || ''}"><div class="l">${l}</div><div class="v">${v}</div></div>`;
    $('hmKpis').innerHTML =
      k('CPU SQL', fmtN(lm.cpu_sql) + '%', lm.cpu_sql >= 90 ? 'crit' : lm.cpu_sql >= 70 ? 'warn' : '') +
      k('Sessioni bloccate', fmtN(lm.blocked_processes), blocked > 0 ? 'crit' : '') +
      k('Richieste attive', fmtN(lm.active_requests)) +
      k('Job in esecuzione', fmtN(lm.running_jobs));
    const label = {crit: 'grave', warn: 'attenzione', info: 'nota'};
    // v9.2: le voci uguali (stessa causa) diventano una riga sola con il numero di volte
    const grp = [];
    h.items.forEach(i => { const g = grp.find(x => x.text === i.text && x.target === i.target); if (g) { g.n++; if (i.level === 'crit') g.level = 'crit'; } else grp.push(Object.assign({n: 1}, i)); });
    const rank = {crit: 0, warn: 1, info: 2};
    grp.sort((a, b) => (rank[a.level] ?? 3) - (rank[b.level] ?? 3));
    $('hmItems').innerHTML = grp.length ? grp.map(i =>
      `<div class="hitem ${i.level}"><span class="tag ${i.level === 'crit' ? 'bad' : i.level === 'warn' ? 'warn' : ''}">${label[i.level] || ''}</span>
        <div class="ht">${esc(i.text)}${i.n > 1 ? ` <span class="hn">× ${i.n}</span>` : ''}</div>
        <button onclick="showTab('${esc(i.target || 'rt')}')">Apri</button></div>`).join('')
      : '<div class="empty">Niente da segnalare: nessun incidente in corso, nessun job a rischio, nessun errore recente.</div>';
    const open = (inc || []).filter(x => x.status === 'open');
    const b = $('bd-inc'); if (b) b.textContent = open.length ? open.length : '';
    const bh = $('bd-home'); if (bh) bh.textContent = h.level === 'crit' ? '●' : h.level === 'warn' ? '●' : '';
    if (bh) bh.className = 'bd ' + (h.level === 'crit' ? 'crit' : 'warn');
    drawSpark(met);
    $('hmUpd').textContent = 'aggiornato alle ' + new Date().toLocaleTimeString('it-IT');
    const bar = $('salaClock'); if (bar) bar.textContent = new Date().toLocaleTimeString('it-IT');
  }

  function renderNext(eta, up) {
    const box = $('hmInc'); if (!box) return;
    const hm = t => new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'});
    const run = ((eta && eta.jobs) || []).map(j => {
      const late = /oltre|lung|ritardo/i.test(j.status || '');
      const pct = j.median_s ? Math.min(100, Math.round(100 * (j.elapsed_s || 0) / j.median_s)) : 50;
      return `<div class="nrow"><span class="nt">${hm(j.start)}</span><div class="nn"><div>${esc(j.job)}</div><div class="nb"><i style="width:${pct}%;background:${late ? 'var(--warn)' : 'var(--acc)'}"></i></div></div>
        <span class="ns" style="color:${late ? 'var(--warn)' : 'var(--acc)'}">${late ? esc(j.status) : j.eta ? 'fine ≈ ' + hm(j.eta) : 'in corso'}</span></div>`;
    });
    const nxt = (up || []).map(u => `<div class="nrow"><span class="nt">${hm(u.start)}</span><div class="nn"><div>${esc(u.job)}</div><div class="mut" style="font-size:11px">${esc(u.schedule || '')}${u.estimated ? ' · orario stimato dalla pianificazione' : ''}</div></div><span class="ns mut">in arrivo</span></div>`);
    box.innerHTML = (run.length || nxt.length) ? (run.length ? '<div class="nsub">In corso</div>' + run.join('') : '') + (nxt.length ? '<div class="nsub">Nelle prossime 8 ore</div>' + nxt.join('') : '')
      : '<div class="empty">Nessun job in corso e nessuno pianificato nelle prossime 8 ore.</div>';
  }

  function drawSpark(met) {
    const cv = $('hmChart');
    if (!cv || !window.Chart || !Array.isArray(met) || !met.length) return;
    const pts = met.filter((_, i) => i % Math.max(1, Math.floor(met.length / 240)) === 0).map(r => ({x: r.ts * 1000, y: r.cpu_sql}));
    if (homeChart) homeChart.destroy();
    const st = getComputedStyle(document.documentElement);
    homeChart = new Chart(cv, {
      type: 'line',
      data: {datasets: qoaGaps([{label: 'CPU SQL %', data: pts, borderColor: st.getPropertyValue('--acc').trim() || '#4f9cf9', borderWidth: 1.6, pointRadius: 0, tension: .2}], 1000)},
      options: {animation: false, maintainAspectRatio: false, parsing: false, scales: {x: {type: 'linear', min: Date.now() - 8 * 3600000, max: Date.now(), ticks: {callback: v => new Date(v).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'}), maxTicksLimit: 8}}, y: {min: 0, max: 100}}, plugins: {legend: {display: false}}}
    });
  }

  // ---------- ricerca Ctrl+K ----------
  let palItems = [], palSel = 0, palDyn = [];
  function baseCommands() {
    const nav = []; GROUPS.forEach(([g, items]) => items.forEach(([id, label]) => nav.push({t: label, k: 'pagina', run: () => showTab(id)})));
    EXTRA.forEach(([id, l]) => nav.push({t: l, k: HUB_OF[id] ? 'in ' + label(HUB_OF[id]) : 'pagina', run: () => showTab(id)}));
    return nav.concat([
      ...((window.GUIDE && GUIDE.items) || []).map(i => ({t: i.q, w: i.words, k: 'come fare', run: () => guideOpen('', i.id)})),
      {t: 'Guida «Come faccio a…»', k: 'comando', run: () => guideOpen()},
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
    palItems = (q ? all.filter(i => i.t.toLowerCase().includes(q)).concat(all.filter(i => i.w && !i.t.toLowerCase().includes(q) && i.w.includes(q))) : all.slice(0, 12)).slice(0, 14);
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
  function label(id) { for (const [, items] of GROUPS) for (const [i, l] of items) if (i === id) return l; for (const [i, l] of EXTRA) if (i === id) return l; return id; }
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
      <div class="mut" style="font-size:11px">Claude parte solo quando premi Invia. Usa solo strumenti in lettura. <a href="#audit" onclick="showTab('audit');return false">Audit di Claude</a>: tutto quello che ha letto o proposto.</div>`;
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
    sala, home: homeLoad,
    // tutte le pagine del menu: le usa il controllo automatico (tests/pages/check_pages.py)
    pages() { return [...new Set([...GROUPS.flatMap(([, items]) => items.map(([id]) => id)), ...Object.values(HUBS).flatMap(subs => subs.map(([id]) => id)), ...EXTRA.map(([id]) => id)])]; }
  };

  // ---------- avvio ----------
  buildSide(); buildPalette(); buildPanel();
  function routeHash() {
    const h = location.hash;
    const legacy = h === '#analisi-job' || /^#analisi-job\//.test(h) || ['#incidenti', '#dipendenze', '#capacita', '#piani', '#server'].includes(h) || /^#z=/.test(h) || /notif=/.test(h);
    const id = h.replace(/^#/, '');
    const rtp = /^#tempo-reale;rt=([A-Za-z0-9+/=]+)$/.exec(h);
    if (rtp) { if (window.rtApplyPacked) window.rtApplyPacked(rtp[1]); else window.__rtPacked = rtp[1]; showTab('rt'); }
    else if (h === '#tempo-reale' || /^#z=/.test(h)) showTab('rt');
    else if (V[id]) showTab(id);
    else if (!legacy || h === '' || h === '#stato') showTab('home');
    else { CUR = ({'#analisi-job': 'ja', '#incidenti': 'inc', '#dipendenze': 'dep', '#capacita': 'cap', '#piani': 'pln', '#server': 'srv'})[h.split('/')[0]] || 'rt'; markSide(); }
  }
  routeHash();
})();
