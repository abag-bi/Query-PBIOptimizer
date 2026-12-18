/* QOA v9.2: Tempo reale ridisegnato.
   Una barra (periodo, confronto, livelli), gruppi di grafici, menu ⋯ per grafico, pannello «Opzioni grafici»
   (grafici mostrati e ordine, colonne, altezza, scorciatoie) e sezioni sotto i grafici in tre schede.
   I 10 grafici e tutte le sezioni della 9.1 restano: cambia solo come si organizzano. */
(function () {
  'use strict';
  const KEY = 'qoaRt92';
  const IDS = ['cCpu', 'cBatch', 'cBlk', 'cMem', 'cPle', 'cWaitT', 'cTx', 'cDisk', 'cLog', 'cTemp'];
  const GROUPS = ['Carico', 'Memoria', 'Attese', 'Disco e log'];
  const DEF = {order: IDS.slice(), hidden: {}, pinned: {cCpu: 1, cBlk: 1}, cols: 'auto', tall: false, group: 'Tutti', cmp: '', tab: 'now'};
  const PRESETS = {
    'Panoramica': {hidden: {}, group: 'Tutti'},
    'Indagine blocchi': {hidden: {cMem: 1, cPle: 1, cDisk: 1, cLog: 1, cTemp: 1}, group: 'Tutti'},
    'Disco e memoria': {hidden: {cCpu: 1, cBatch: 1, cBlk: 1, cWaitT: 1, cTx: 1}, group: 'Tutti'},
    'Solo i fissati': null
  };
  const LAYERS_UI = [['band', 'Fascia normale', '#3fb27f'], ['incidents', 'Incidenti', '#e0a526'], ['blocks', 'Blocchi', '#e5534b'], ['anoms', 'Avvisi', '#f2c14e'], ['notes', 'Note e deploy', '#9b7cf6']];
  const CMPS = [['', 'Nessuno'], ['y', 'Ieri'], ['w', 'Sett. scorsa'], ['t', 'Tipico']];
  let S = load();

  function load() {
    let s = {};
    try { s = JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { s = {}; }
    const o = Object.assign({}, DEF, s);
    o.order = (o.order || []).filter(x => IDS.includes(x));
    IDS.forEach(x => { if (!o.order.includes(x)) o.order.push(x); });
    return o;
  }
  function save() { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) { /* storage pieno o bloccato */ } }
  const card = id => document.querySelector(`#rtCharts .rtc[data-c="${id}"]`);
  const title = id => { const c = card(id); return c ? c.querySelector('h2').textContent : id; };
  const groupOf = id => { const c = card(id); return c ? c.dataset.g : ''; };
  const resizeAll = () => requestAnimationFrame(() => Object.values(window.charts || {}).forEach(c => { try { c.resize(); } catch (e) { /* grafico nascosto */ } }));

  // ---------------------------------------------------------------- barra: periodo e confronto
  function renderSeg(box, items, cur, onPick) {
    box.innerHTML = items.map(([v, l]) => `<button type="button" data-v="${v}" class="${String(v) === String(cur) ? 'on' : ''}" aria-pressed="${String(v) === String(cur)}">${l}</button>`).join('');
    box.onclick = e => { const b = e.target.closest('button[data-v]'); if (b) onPick(b.dataset.v); };
  }
  function renderPeriod() {
    const sel = $('range');
    const opts = [...sel.options].map(o => [o.value, o.textContent]);
    renderSeg($('rtPer'), opts, sel.value, v => { sel.value = v; sel.dispatchEvent(new Event('change')); renderPeriod(); });
  }
  function renderCmp() {
    renderSeg($('rtCmp'), CMPS, S.cmp, v => { S.cmp = v; save(); applyCmp(); renderCmp(); window.loadSeries && loadSeries(); });
  }
  function applyCmp() { window.CMPMODE = S.cmp || 'y'; $('cmp').checked = !!S.cmp; if (!S.cmp) $('cmpHint').textContent = ''; }

  // ---------------------------------------------------------------- livelli e gruppi
  function renderLayers() {
    const box = $('rtLayers');
    box.innerHTML = '<span class="mut">Sui grafici</span>' + LAYERS_UI.map(([k, l, c]) =>
      `<button type="button" class="chip lay ${LAYERS[k] ? 'on' : ''}" data-layer="${k}" aria-pressed="${!!LAYERS[k]}"><i style="background:${c}"></i>${l}</button>`).join('');
    box.onclick = e => {
      const b = e.target.closest('button[data-layer]'); if (!b) return;
      const k = b.dataset.layer; LAYERS[k] = !LAYERS[k];
      try { localStorage.setItem('qoaLayers', JSON.stringify(LAYERS)); } catch (er) { /* ignora */ }
      if (k === 'band') loadSeries(); else Object.values(charts).forEach(c => c.$time && c.draw());
      renderLayers();
    };
  }
  function renderGroups() {
    const n = g => IDS.filter(id => groupOf(id) === g && !S.hidden[id]).length;
    $('rtGroups').innerHTML = [['Tutti', IDS.filter(id => !S.hidden[id]).length]].concat(GROUPS.map(g => [g, n(g)])).map(([g, c]) =>
      `<button type="button" class="chip ${S.group === g ? 'on' : ''}" data-g="${g}" aria-pressed="${S.group === g}">${g} <span class="n">${c}</span></button>`).join('');
    $('rtGroups').onclick = e => { const b = e.target.closest('button[data-g]'); if (b) { S.group = b.dataset.g; save(); applyLayout(); } };
  }

  // ---------------------------------------------------------------- disposizione dei grafici
  function colsNow() {
    if (S.cols !== 'auto') return +S.cols;
    const w = $('rtCharts').clientWidth || window.innerWidth;
    return w >= 1250 ? 4 : w >= 880 ? 3 : w >= 560 ? 2 : 1;
  }
  function applyLayout() {
    const grid = $('rtCharts'); if (!grid) return;
    const cols = Math.min(colsNow(), window.innerWidth < 700 ? 1 : 4);
    grid.style.setProperty('--rtc', cols);
    grid.classList.toggle('tall', !!S.tall);
    const ord = S.order.filter(id => S.pinned[id]).concat(S.order.filter(id => !S.pinned[id]));
    ord.forEach(id => { const c = card(id); if (c) grid.appendChild(c); });
    let shown = 0;
    ord.forEach(id => {
      const c = card(id); if (!c) return;
      const vis = !S.hidden[id] && (S.group === 'Tutti' || c.dataset.g === S.group);
      c.style.display = vis ? '' : 'none'; if (vis) shown++;
      c.classList.toggle('pin', !!S.pinned[id] && cols >= 3 && S.group === 'Tutti');
      c.classList.toggle('pinned', !!S.pinned[id]);
    });
    let empty = $('rtEmpty');
    if (!shown) {
      if (!empty) { empty = document.createElement('div'); empty.id = 'rtEmpty'; empty.className = 'card empty'; grid.appendChild(empty); }
      empty.innerHTML = 'Nessun grafico in questo gruppo. <button onclick="rtOpt(true)">Scegli i grafici</button>';
      empty.style.display = '';
    } else if (empty) empty.style.display = 'none';
    renderGroups(); resizeAll();
  }
  window.addEventListener('resize', () => { if (S.cols === 'auto') applyLayout(); });

  // ---------------------------------------------------------------- valore attuale nel titolo di ogni grafico
  const lastY = ds => { const d = ds && ds.data; if (!d) return null; for (let i = d.length - 1; i >= 0; i--) { const y = d[i] && d[i].y; if (y != null && !isNaN(y)) return y; } return null; };
  const isMain = ds => !ds.$band && !/^(ieri|settimana scorsa|tipico)/.test(ds.label || '');
  function rtValues() {
    const U = typeof UNITS !== 'undefined' ? UNITS : {};
    IDS.forEach(id => {
      const ch = (window.charts || {})[id], el = $('v-' + id); if (!el) return;
      if (!ch) { el.textContent = '–'; return; }
      const ds = ch.data.datasets.filter(isMain);
      let txt = '–';
      if (id === 'cBlk' && ds.length >= 2) txt = fmtN(lastY(ds[0])) + ' · ' + fmtN(lastY(ds[1]));
      else if (id === 'cMem' && ds.length >= 2) txt = fmtN(lastY(ds[0])) + ' / ' + fmtN(lastY(ds[1]));
      else if (id === 'cDisk' && ds.length >= 3) txt = fmtN((lastY(ds[0]) || 0) + (lastY(ds[1]) || 0)) + ' MB/s · ' + fmtN(lastY(ds[2])) + ' ms';
      else if (id === 'cWaitT') txt = fmtN(ds.reduce((a, d) => a + (lastY(d) || 0), 0));
      else if (ds.length) { const v = lastY(ds[0]); txt = v == null ? '–' : fmtN(v) + (U[id] || ''); }
      el.textContent = txt;
      el.title = id === 'cBlk' ? 'bloccate · attive' : id === 'cMem' ? 'totale / target (GB)' : id === 'cDisk' ? 'lettura+scrittura · latenza scrittura' : id === 'cWaitT' ? 'ms di attesa al secondo, top 5' : '';
    });
    const u = $('upd'), live = $('rtLive');
    if (live) live.textContent = (typeof REPLAY !== 'undefined' && REPLAY) ? 'Stai rivedendo il passato' : 'In diretta' + (u && u.textContent ? ' · ' + u.textContent : '');
  }
  window.rtValues = rtValues;

  // ---------------------------------------------------------------- menu ⋯ del grafico
  let popFor = null;
  function closePop() { const p = $('rtPop'); if (p) p.remove(); popFor = null; }
  window.rtMenu = function (ev, id) {
    ev.stopPropagation();
    if (popFor === id) return closePop();
    closePop(); popFor = id;
    const c = card(id), big = c.classList.contains('big');
    const p = document.createElement('div'); p.id = 'rtPop'; p.setAttribute('role', 'menu');
    p.innerHTML = `<button role="menuitem" data-a="big">${big ? 'Riduci' : 'Ingrandisci'}</button>
      <button role="menuitem" data-a="pin">${S.pinned[id] ? 'Togli dai fissati' : 'Fissa in alto'}</button>
      <button role="menuitem" data-a="csv">Esporta CSV</button>
      <button role="menuitem" data-a="hide" class="dang">Nascondi</button>`;
    document.body.appendChild(p);
    const r = ev.currentTarget.getBoundingClientRect();
    p.style.top = (r.bottom + window.scrollY + 4) + 'px';
    p.style.left = Math.max(8, r.right + window.scrollX - p.offsetWidth) + 'px';
    p.onclick = e => {
      const b = e.target.closest('button[data-a]'); if (!b) return;
      const a = b.dataset.a;
      if (a === 'big') { c.classList.toggle('big'); resizeAll(); }
      if (a === 'pin') { if (S.pinned[id]) delete S.pinned[id]; else S.pinned[id] = 1; save(); applyLayout(); }
      if (a === 'hide') { S.hidden[id] = 1; save(); applyLayout(); }
      if (a === 'csv') csv(id);
      closePop();
    };
    p.querySelector('button').focus();
  };
  document.addEventListener('click', e => { if (popFor && !e.target.closest('#rtPop')) closePop(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') { closePop(); if (optOpen) rtOpt(false); } });

  function csv(id) {
    const ch = (window.charts || {})[id]; if (!ch) return;
    const ds = ch.data.datasets.filter(d => !d.$band);
    const xs = [...new Set(ds.flatMap(d => (d.data || []).map(p => p.x)))].sort((a, b) => a - b);
    const maps = ds.map(d => new Map((d.data || []).map(p => [p.x, p.y])));
    const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
    const lines = [['ora'].concat(ds.map(d => d.label)).map(q).join(';')].concat(
      xs.map(x => [new Date(x * 1000).toLocaleString('it-IT')].concat(maps.map(m => m.has(x) && m.get(x) != null ? String(m.get(x)).replace('.', ',') : '')).map(q).join(';')));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(['\ufeff' + lines.join('\r\n')], {type: 'text/csv'}));
    a.download = 'qoa-' + title(id).replace(/[^\w]+/g, '-').toLowerCase().replace(/^-|-$/g, '') + '.csv';
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }

  // ---------------------------------------------------------------- pannello «Opzioni grafici»
  let optOpen = false, dragId = null;
  function buildOpt() {
    if ($('rtOpt')) return;
    const a = document.createElement('aside'); a.id = 'rtOpt'; a.setAttribute('aria-label', 'Opzioni grafici');
    document.body.appendChild(a);
    const sh = document.createElement('div'); sh.id = 'rtOptShade'; sh.onclick = () => rtOpt(false); document.body.appendChild(sh);
  }
  function renderOpt() {
    const a = $('rtOpt'); if (!a) return;
    const seg = (name, items, cur) => `<div class="seg" data-k="${name}">${items.map(([v, l]) => `<button type="button" data-v="${v}" class="${String(v) === String(cur) ? 'on' : ''}">${l}</button>`).join('')}</div>`;
    a.innerHTML = `<div class="oh"><h2>Opzioni grafici</h2><button class="ibtn" data-x="close" aria-label="Chiudi">✕</button></div>
      <div class="ob">
        <div class="os"><div class="ol">Vista</div><div class="chips">${Object.keys(PRESETS).map(k => `<button type="button" class="chip" data-p="${k}">${k}</button>`).join('')}</div></div>
        <div class="os"><div class="ol"><span>Grafici mostrati</span><span>${IDS.filter(id => !S.hidden[id]).length} su ${IDS.length} · trascina per riordinare</span></div>
          <ul class="olist">${S.order.map(id => `<li draggable="true" data-id="${id}"><span class="drag" aria-hidden="true">⋮⋮</span>
            <label><input type="checkbox" data-h="${id}" ${S.hidden[id] ? '' : 'checked'}> ${esc(title(id))}</label><small>${esc(groupOf(id))}${S.pinned[id] ? ' · fissato' : ''}</small>
            <span class="mv"><button type="button" data-up="${id}" aria-label="Sposta su">↑</button><button type="button" data-dn="${id}" aria-label="Sposta giù">↓</button></span></li>`).join('')}</ul></div>
        <div class="os"><div class="ol">Disposizione</div><div style="display:flex;gap:8px;flex-wrap:wrap">
          ${seg('cols', [['auto', 'Automatica'], [2, '2 colonne'], [3, '3 colonne'], [4, '4 colonne']], S.cols)}
          ${seg('tall', [['0', 'Compatti'], ['1', 'Alti']], S.tall ? '1' : '0')}</div></div>
        <div class="os"><div class="ol">Scorciatoie</div><dl class="keys">
          <dt>Trascina</dt><dd>ingrandisci un tratto</dd><dt>Doppio clic</dt><dd>torna all'intero periodo</dd><dt>Clic</dt><dd>rivedi quell'istante</dd>
          <dt>Maiusc + trascina</dt><dd>analizza il tratto</dd><dt>+ − ← → 0</dt><dd>zoom, sposta, intero periodo</dd><dt>Ctrl + clic</dt><dd>apri l'incidente in quel punto</dd><dt>T</dt><dd>cambia tema</dd></dl></div>
      </div>
      <div class="of"><button type="button" data-x="reset">Reimposta</button><button type="button" data-x="save">Salva come vista</button><span style="flex:1"></span><button type="button" class="primary" data-x="close">Fatto</button></div>`;
    a.onclick = async e => {
      const t = e.target;
      const x = t.closest('[data-x]'); if (x) {
        if (x.dataset.x === 'close') return rtOpt(false);
        if (x.dataset.x === 'reset') { const keep = {cmp: S.cmp, tab: S.tab}; S = Object.assign(JSON.parse(JSON.stringify(DEF)), keep); save(); applyLayout(); return renderOpt(); }
        if (x.dataset.x === 'save') return saveView();
      }
      const p = t.closest('[data-p]'); if (p) {
        const pr = PRESETS[p.dataset.p];
        if (pr) { S.hidden = Object.assign({}, pr.hidden); S.group = pr.group; } else { S.hidden = {}; IDS.forEach(id => { if (!S.pinned[id]) S.hidden[id] = 1; }); S.group = 'Tutti'; }
        save(); applyLayout(); return renderOpt();
      }
      const sg = t.closest('.seg[data-k] button'); if (sg) {
        const k = sg.parentNode.dataset.k, v = sg.dataset.v;
        if (k === 'cols') S.cols = v === 'auto' ? 'auto' : +v; else S.tall = v === '1';
        save(); applyLayout(); return renderOpt();
      }
      const up = t.closest('[data-up],[data-dn]'); if (up) {
        const id = up.dataset.up || up.dataset.dn, i = S.order.indexOf(id), j = i + (up.dataset.up ? -1 : 1);
        if (j >= 0 && j < S.order.length) { S.order.splice(i, 1); S.order.splice(j, 0, id); save(); applyLayout(); renderOpt(); }
      }
    };
    a.onchange = e => { const h = e.target.dataset.h; if (!h) return; if (e.target.checked) delete S.hidden[h]; else S.hidden[h] = 1; save(); applyLayout(); renderOpt(); };
    a.querySelectorAll('li[draggable]').forEach(li => {
      li.addEventListener('dragstart', () => { dragId = li.dataset.id; li.classList.add('drag-on'); });
      li.addEventListener('dragend', () => { li.classList.remove('drag-on'); dragId = null; });
      li.addEventListener('dragover', e => { e.preventDefault(); });
      li.addEventListener('drop', e => {
        e.preventDefault(); const to = li.dataset.id; if (!dragId || dragId === to) return;
        S.order.splice(S.order.indexOf(dragId), 1); S.order.splice(S.order.indexOf(to), 0, dragId); save(); applyLayout(); renderOpt();
      });
    });
  }
  window.rtOpt = function (on) {
    buildOpt(); optOpen = !!on;
    document.body.classList.toggle('rtopt-open', optOpen);
    if (optOpen) { renderOpt(); const b = $('rtOpt').querySelector('[data-x="close"]'); b && b.focus(); } else { const b = $('rtOptBtn'); b && b.focus(); }
  };

  // ---------------------------------------------------------------- vista salvata con la disposizione nel link
  const pack = () => btoa(unescape(encodeURIComponent(JSON.stringify({o: S.order, h: S.hidden, p: S.pinned, c: S.cols, t: S.tall ? 1 : 0, g: S.group, m: S.cmp, r: $('range').value}))));
  window.rtApplyPacked = function (b64) {
    try {
      const d = JSON.parse(decodeURIComponent(escape(atob(b64))));
      Object.assign(S, {order: d.o || S.order, hidden: d.h || {}, pinned: d.p || {}, cols: d.c || 'auto', tall: !!d.t, group: d.g || 'Tutti', cmp: d.m || ''});
      S = Object.assign(load(), S); save();
      if (d.r && $('range').value !== String(d.r)) { $('range').value = String(d.r); $('range').dispatchEvent(new Event('change')); }
      init();
    } catch (e) { /* link non valido: resta la disposizione locale */ }
  };
  async function saveView() {
    const name = await qoaPrompt('Nome della vista (es. Notte ETL)', '');
    if (!name || !name.trim()) return;
    const r = await fetch('/api/v7/views', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name.trim(), tab: 'rt', hash: '#tempo-reale;rt=' + pack()})});
    if (r.ok) qoaAlert('Vista «' + name.trim() + '» salvata: la ritrovi nella ricerca (Ctrl K) e in Viste salvate.');
    else qoaAlert('Non sono riuscito a salvare la vista.');
  }

  // ---------------------------------------------------------------- schede sotto i grafici
  function renderTabs() {
    document.querySelectorAll('#rtTabs button').forEach(b => { const on = b.dataset.p === S.tab; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
    document.querySelectorAll('#mainRT .rtpane').forEach(p => { p.hidden = p.dataset.p !== S.tab; });
    resizeAll();
  }
  function initTabs() {
    $('rtTabs').onclick = e => { const b = e.target.closest('button[data-p]'); if (b) { S.tab = b.dataset.p; save(); renderTabs(); } };
    renderTabs();
  }

  function init() {
    if (!$('rtCharts')) return;
    applyCmp(); renderPeriod(); renderCmp(); renderLayers(); applyLayout(); initTabs(); rtValues();
  }
  init();
  // il periodo può cambiare anche da un link (#z=…) o da una vista: tieni allineati i pulsanti
  $('range').addEventListener('change', renderPeriod);
  setInterval(() => { if ($('mainRT').style.display !== 'none') rtValues(); }, 4000);
  if (window.__rtPacked) { const p = window.__rtPacked; window.__rtPacked = null; window.rtApplyPacked(p); }
})();
