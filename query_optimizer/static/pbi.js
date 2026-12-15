/* QOA v8 · PBI Monitor (ex PBI Manager): interfaccia web della sezione Power BI.
   Prestazioni: una sola chiamata /api/pbi/overview con ETag (304 se nulla è cambiato), nessun ridisegno se i dati
   sono uguali, pausa quando la scheda non è visibile, grafici in SVG/CSS senza librerie, attività lunghe in background. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[c]);
  const enc = encodeURIComponent;
  async function api(u, opt) {
    const r = await fetch(u, opt);
    if (r.status === 401) { location = '/login'; throw new Error('login'); }
    if (r.status === 304) return null;
    const j = r.headers.get('content-type')?.includes('json') ? await r.json() : await r.text();
    if (!r.ok) throw new Error((j && j.detail) || ('HTTP ' + r.status));
    return j;
  }
  const post = (u, body) => api(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
  function toast(msg, err) { const t = $('toast'); t.textContent = msg; t.className = err ? 'err' : ''; t.style.display = 'block'; clearTimeout(t._h); t._h = setTimeout(() => { t.style.display = 'none'; }, err ? 7000 : 3500); }
  /* Finestre di conferma e di input in stile app (v8.1: al posto di confirm/prompt del browser).
     ask({title, html, ok, cancel, danger, input:{value, placeholder, suggestions}, choices:[{v, label, desc}]})
     → true / testo / valore scelto, oppure null se l'utente annulla (Esc, clic fuori, «Annulla»). */
  function ask(o) {
    return new Promise(res => {
      const d = $('ask'); let done = false;
      const fin = v => { if (done) return; done = true; d.close(); res(v); };
      d.classList.toggle('danger', !!o.danger);
      $('askT').textContent = o.title || 'Conferma';
      let body = o.html ? `<div class="msg">${o.html}</div>` : '';
      if (o.choices) body += o.choices.map((c, i) => `<label class="choice"><input type="radio" name="askc" value="${i}" ${i === (o.pick || 0) ? 'checked' : ''}><div><b>${esc(c.label)}</b><span>${esc(c.desc || '')}</span></div></label>`).join('');
      if (o.input) body += `<textarea id="askI" placeholder="${esc(o.input.placeholder || '')}">${esc(o.input.value || '')}</textarea>` +
        (o.input.suggestions ? `<div class="sug">${o.input.suggestions.map((x, i) => `<button type="button" data-s="${i}">${esc(x)}</button>`).join('')}</div>` : '');
      $('askB').innerHTML = body;
      $('askA').innerHTML = `${o.cancel === false ? '' : `<button class="ghost" id="askNo">${esc(o.cancel || 'Annulla')}</button>`}<button class="${o.danger ? 'danger' : o.pbi ? 'pbi' : 'pri'}" id="askOk">${esc(o.ok || 'Conferma')}</button>`;
      const val = () => o.input ? ($('askI').value.trim() || null) : o.choices ? o.choices[+(d.querySelector('input[name=askc]:checked') || {value: 0}).value].v : true;
      $('askOk').onclick = () => fin(val());
      if ($('askNo')) $('askNo').onclick = () => fin(null);
      d.oncancel = e => { e.preventDefault(); fin(null); };
      d.onclick = e => { if (e.target === d) fin(null); };
      d.querySelectorAll('.sug button').forEach(b => b.onclick = () => { $('askI').value = o.input.suggestions[+b.dataset.s]; $('askI').focus(); });
      d.onkeydown = e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey || !o.input)) { e.preventDefault(); fin(val()); } };
      d.showModal();
      setTimeout(() => (o.input ? $('askI') : o.danger && $('askNo') ? $('askNo') : $('askOk')).focus(), 30);
    });
  }
  async function task(id, onProg) {
    for (let i = 0; i < 1200; i++) {
      const t = await api('/api/pbi/task/' + id);
      if (t.status === 'done') return t.result;
      if (t.status === 'error') throw new Error(t.error);
      onProg && onProg(t.progress);
      await new Promise(r => setTimeout(r, i < 10 ? 500 : 1500));
    }
    throw new Error('tempo scaduto');
  }
  // ---------- formattazione ----------
  const now = () => Date.now() / 1000;
  function rel(ts) {
    if (!ts) return '—';
    const d = now() - ts, a = Math.abs(d);
    const s = a < 90 ? Math.round(a) + ' s' : a < 5400 ? Math.round(a / 60) + ' min' : a < 172800 ? Math.round(a / 3600) + ' h' : Math.round(a / 86400) + ' g';
    return d >= 0 ? s + ' fa' : 'tra ' + s;
  }
  const hm = ts => ts ? new Date(ts * 1000).toLocaleString('it-IT', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
  const dur = m => m == null ? '—' : m < 1 ? Math.round(m * 60) + ' s' : m < 90 ? (m < 10 ? m.toFixed(1) : Math.round(m)) + ' min' : (m / 60).toFixed(1) + ' h';
  const ST = {Completed: ['ok', 'Aggiornato'], Failed: ['crit', 'Fallito'], Disabled: ['crit', 'Disattivato'], Cancelled: ['warn', 'Annullato'], Unknown: ['run', 'In corso'],
    'Mai letto': ['', 'Mai letto'], Stale: ['', 'Sconosciuto'], Succeeded: ['ok', 'Riuscito'], Running: ['run', 'In esecuzione'], Retry: ['warn', 'Retry'], View: ['', 'Vista'],
    INFO: ['', 'info'], WARN: ['warn', 'attenzione'], ERROR: ['crit', 'errore'], SUCCESS: ['ok', 'ok']};
  const chip = s => { const x = ST[s] || ['', s || '—']; return `<span class="chip ${x[0]}">${esc(x[1])}</span>`; };
  function spark(v, w = 96, h = 22) {
    if (!v || v.length < 2) return '<span class="mut">—</span>';
    const mx = Math.max(...v), mn = Math.min(...v), r = mx - mn || 1;
    const pts = v.map((x, i) => `${(i / (v.length - 1) * (w - 4) + 2).toFixed(1)},${(h - 3 - (x - mn) / r * (h - 6)).toFixed(1)}`).join(' ');
    const last = v[v.length - 1], med = [...v].sort((a, b) => a - b)[v.length >> 1], hot = last > med * 1.5;
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="durate recenti"><polyline points="${pts}" fill="none" stroke="var(--acc)" stroke-width="1.5" stroke-linejoin="round"/>` +
      `<circle cx="${w - 2}" cy="${(h - 3 - (last - mn) / r * (h - 6)).toFixed(1)}" r="2.6" fill="${hot ? 'var(--warn)' : 'var(--acc)'}"/></svg>`;
  }
  const SLA = {ok: 'in tempo', wait: 'atteso', risk: 'a rischio', late: 'in ritardo', miss: 'mancata', off: 'non oggi'};
  const slaChip = x => x ? `<span class="sla ${x.state}" title="${esc(x.why)}">⏰ ${esc(x.deadline)} · ${SLA[x.state] || x.state}</span>` : '';
  function prog(r) {      // previsione di fine di un refresh in corso, dalla mediana delle durate
    if (!r.eta_ts) return `<span class="mut">in corso da ${dur((now() - r.start_ts) / 60)}</span>`;
    const tot = r.eta_ts - r.start_ts, done = now() - r.start_ts, p = Math.min(100, done / tot * 100), over = done > tot;
    return `<div class="prog ${over ? 'over' : ''}" title="${Math.round(done / tot * 100)}% della durata tipica"><i style="width:${p}%"></i></div>` +
      `<div class="mut" style="font-size:11px">${over ? `oltre la durata tipica (${dur(tot / 60)}) di ${dur((done - tot) / 60)}` : `fine prevista ${new Date(r.eta_ts * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'})} · mancano ~${dur((tot - done) / 60)}`}</div>`;
  }
  function ctxText(cx) {
    const L = [];
    if (cx.cpu_max != null) L.push(`CPU SQL massima ${Math.round(cx.cpu_max)}%`);
    cx.blocks.forEach(b => L.push(`blocco di ${(b.max_wait_ms / 60000).toFixed(1)} min con ${b.max_blocked} sessioni (testa: ${b.head_program || b.head_login || '?'})${b.root_cause ? ', causa ' + b.root_cause : ''}`));
    cx.jobs_failed.forEach(j => L.push(`job fallito ${j.job}: ${(j.message || '').slice(0, 140)}`));
    if (cx.deadlocks) L.push(`${cx.deadlocks} deadlock`);
    cx.incidents.forEach(i => L.push(`incidente #${i.id}: ${i.title}`));
    cx.tables_bad.forEach(t => L.push(`tabella ${t.database}.${t.schema}.${t.table}: job ${t.job} ${t.status}`));
    return L.join('\n');
  }
  function tipOn(el, html) {
    el.addEventListener('mousemove', e => { const t = $('tip'); t.innerHTML = html(); t.style.display = 'block'; t.style.left = Math.min(e.clientX + 14, innerWidth - 390) + 'px'; t.style.top = (e.clientY + 14) + 'px'; });
    el.addEventListener('mouseleave', () => { $('tip').style.display = 'none'; });
  }

  // ---------- stato ----------
  let OV = null, ETAG = '', CUR = 'home', TL_HOURS = 24, timer = null;
  const VIEWS = [
    ['Stato', [['home', 'Panoramica', '◉'], ['ds', 'Dataset', '▤'], ['tl', 'Timeline refresh', '≡'], ['err', 'Errori per causa', '⚠'], ['plan', 'Scadenze e orari', '⏰']]],
    ['Sorgenti', [['rs', 'Report Server', '▦'], ['ssas', 'Modello SSAS', '◈']]],
    ['Configurazione', [['map', 'Mapping tabelle → job', '⇄'], ['disc', 'Discovery SQL', '⌕'], ['log', 'Log', '☰'], ['set', 'Impostazioni', '⚙']]]
  ];
  function buildSide() {
    $('side').innerHTML = VIEWS.map(([g, it]) => `<div class="g">${g}</div>` + it.map(([id, l, ic]) =>
      `<button data-v="${id}"><span class="ic" aria-hidden="true">${ic}</span>${esc(l)}<span class="bd" id="bd-${id}" hidden></span></button>`).join('')).join('');
    $('side').querySelectorAll('button').forEach(b => b.onclick = () => show(b.dataset.v));
  }
  function show(v) {
    CUR = v; try { history.replaceState(null, '', '#' + v); } catch (e) {}
    $('side').querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === v));
    (R[v] || R.home)($('main'));
  }

  async function loadOverview(force) {
    try {
      const r = await fetch('/api/pbi/overview?hours=' + TL_HOURS, {headers: (!force && ETAG) ? {'If-None-Match': ETAG} : {}});
      if (r.status === 401) { location = '/login'; return false; }
      if (r.status === 304) return false;
      if (!r.ok) throw new Error('HTTP ' + r.status);
      ETAG = r.headers.get('ETag') || ''; OV = await r.json();
      header(); return true;
    } catch (e) { $('pollPill').className = 'pill crit'; $('pollPill').textContent = 'errore: ' + e.message; return false; }
  }
  function header() {
    const a = OV.auth || {}, p = OV.status || {};
    $('authPill').className = 'pill ' + (a.ok ? 'ok' : 'warn');
    $('authPill').textContent = a.ok ? ('Power BI · ' + (a.account || a.mode)) : 'Power BI non collegato';
    $('authPill').title = a.why || '';
    $('pollPill').className = 'pill ' + ((p.errors || []).length ? 'warn' : '');
    $('pollPill').textContent = p.ts ? 'letto ' + rel(p.ts) + (p.took_s != null ? ` (${p.took_s}s)` : '') : 'mai letto';
    $('pollPill').title = (p.errors || []).join('\n');
    const f = (OV.counts || {}).Failed || 0, b = $('bd-ds');
    if (b) { b.hidden = !f; b.textContent = f; }
    const sm = ((OV.sla || {}).miss || 0) + ((OV.sla || {}).late || 0), b2 = $('bd-plan');
    if (b2) { b2.hidden = !sm; b2.textContent = sm; }
  }
  async function tick() {
    if (document.hidden) return;
    const changed = await loadOverview();
    if (changed && ['home', 'ds', 'tl', 'ssas', 'plan'].includes(CUR)) R[CUR]($('main'), true);
  }

  // ---------- viste ----------
  const R = {};
  const head = (t, lead, right) => `<div class="row" style="justify-content:space-between;align-items:flex-start"><div><h2 class="t">${t}</h2><p class="lead">${lead || ''}</p></div><div class="row">${right || ''}</div></div>`;
  const skel = n => Array.from({length: n}, () => '<div class="skel"></div>').join('');

  R.home = function (el) {
    if (!OV) { el.innerHTML = skel(8); return; }
    const c = OV.counts, a = OV.auth || {};
    let warn = '';
    if (!a.ok) warn = `<div class="info" style="border-color:var(--warn);margin-bottom:14px"><b style="color:var(--warn)">Power BI non collegato.</b> ${esc(a.why || '')} <button class="pbi" onclick="PBI.show('set')">Vai a Impostazioni</button></div>`;
    else if (!OV.monitored) warn = `<div class="info" style="margin-bottom:14px">Nessun dataset monitorato. <button class="pbi" onclick="PBI.browse()">Carica i dataset da Power BI</button> oppure importa il vecchio PBI Manager da <a href="#set" onclick="PBI.show('set')">Impostazioni</a>.</div>`;
    const kpi = (l, v, s, col, go) => `<div class="kpi" style="--c:${col}" onclick="${go}"><div class="l"><i></i>${l}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;
    const att = [...OV.datasets.filter(r => r.sla && r.sla.state === 'miss').map(r => ({r, why: r.sla.why + (r.contact ? ` · referente ${r.contact}` : ''), k: 'crit', c: slaChip(r.sla)})),
      ...OV.failures.map(r => ({r, why: r.error || 'refresh fallito', k: 'crit'})),
      ...OV.datasets.filter(r => r.sla && ['risk', 'late'].includes(r.sla.state)).map(r => ({r, why: r.sla.why, k: 'warn', c: slaChip(r.sla)})),
      ...OV.running.filter(r => r.median_min && r.dur_min > 2 * r.median_min).map(r => ({r, why: `in corso da ${dur(r.dur_min)}, di solito ${dur(r.median_min)}`, k: 'warn'}))];
    const sl = OV.sla || {}, slT = Object.values(sl).reduce((a, b) => a + b, 0) - (sl.off || 0), slBad = (sl.miss || 0) + (sl.late || 0);
    el.innerHTML = head('Panoramica Power BI', `${OV.monitored} dataset monitorati su ${OV.known} conosciuti · ${OV.mappings} mapping tabelle → job` + (OV.demo ? ' · <b style="color:var(--warn)">dati dimostrativi</b>' : ''),
      `<button class="ghost" onclick="PBI.browse()">Carica da Power BI</button>`) + warn +
      `<div class="kpis">${kpi('Aggiornati', c.Completed, 'ultimo refresh riuscito', 'var(--ok)', "PBI.dsFilter('Completed')")}${kpi('Falliti', c.Failed, 'ultimo refresh fallito', 'var(--crit)', "PBI.dsFilter('Failed')")}` +
      `${kpi('In corso', c.Unknown, 'refresh in esecuzione', 'var(--run)', "PBI.dsFilter('Unknown')")}${kpi('Mai letti', c.Never + c.Other, 'senza storico o annullati', 'var(--mut)', "PBI.dsFilter('')")}` +
      (slT ? kpi('Scadenze di oggi', `${(sl.ok || 0)}/${slT}`, slBad ? `${slBad} mancate${sl.risk ? ' · ' + sl.risk + ' a rischio' : ''}` : sl.risk ? `${sl.risk} a rischio` : 'tutte in tempo o attese', slBad ? 'var(--crit)' : sl.risk ? 'var(--warn)' : 'var(--ok)', "PBI.show('plan')") : '') +
      `${kpi('Orchestrazione', OV.auto_orchestrate ? 'attiva' : 'manuale', OV.auto_orchestrate ? 'retry job + refresh automatici' : 'pipeline solo su richiesta', OV.auto_orchestrate ? 'var(--pbi)' : 'var(--mut)', "PBI.show('set')")}</div>` +
      `<div class="grid">
        <div class="card"><h3>Cosa richiede attenzione <span class="mut" style="text-transform:none;letter-spacing:0">${att.length || ''}</span></h3>${att.length ? `<table class="att"><tbody>${att.slice(0, 10).map(x =>
          `<tr class="clk" data-ds="${esc(x.r.dataset_id)}"><td style="width:118px">${x.c || chip(x.r.status)}</td><td style="width:38%"><b>${esc(x.r.dataset_name)}</b><div class="mut">${esc(x.r.workspace_name)} · ${rel(x.r.start_ts)}</div></td><td><div class="why ${x.k}" title="${esc(x.why)}">${esc(x.why)}</div></td></tr>`).join('')}</tbody></table>`
          : '<div class="empty">✓ Nessun refresh fallito o anomalo</div>'}</div>
        ${OV.running.length ? `<div class="card"><h3>In corso adesso <span class="mut" style="text-transform:none;letter-spacing:0">${OV.running.length}</span></h3><table class="att"><tbody>${OV.running.slice(0, 8).map(r =>
          `<tr class="clk" data-ds="${esc(r.dataset_id)}"><td style="width:45%"><b>${esc(r.dataset_name)}</b><div class="mut">${esc(r.workspace_name)} · partito ${rel(r.start_ts)}</div></td><td>${prog(r)}</td></tr>`).join('')}</tbody></table></div>` : ''}
        <div class="card"><h3>Esiti degli ultimi 15 giorni <span class="legend"><span><i style="background:var(--ok)"></i>riusciti</span><span><i style="background:var(--crit)"></i>falliti</span></span></h3><div id="daily"></div></div>
        <div class="card wide"><h3>Refresh delle ultime ${TL_HOURS} ore <button class="ghost" onclick="PBI.show('tl')">Apri la timeline</button></h3><div id="miniTl"></div></div>
        <div class="card"><h3>Attività recente <button class="ghost" onclick="PBI.show('log')">Tutto il log</button></h3>${logTable(OV.log, true)}</div>
        ${OV.rs ? `<div class="card"><h3>Report Server · report più lenti (24 h)</h3>${rsTable(OV.rs.reports.slice(0, 6), true)}</div>` : ''}
        ${OV.ssas ? `<div class="card"><h3>Modello SSAS</h3>${ssasSummary(OV.ssas)}</div>` : ''}
        ${OV.gateways && (OV.gateways.items || []).length ? `<div class="card"><h3>Gateway dati <span class="mut" style="text-transform:none;letter-spacing:0">letto ${rel(OV.gateways.ts)}</span></h3><table><tbody>${OV.gateways.items.map(g =>
          `<tr><td><b>${esc(g.name)}</b><div class="mut">${esc(g.type || '')}</div></td><td class="num">${g.status === 'Live' ? '<span class="chip ok">online</span>' : `<span class="chip crit">${esc(g.status)}</span>`}</td></tr>`).join('')}</tbody></table></div>` : ''}
      </div>`;
    daily($('daily'), OV.daily);
    timeline($('miniTl'), OV.timeline, OV.now - TL_HOURS * 3600, OV.now, 14);
    el.querySelectorAll('tr[data-ds]').forEach(tr => tr.onclick = () => openDs(tr.dataset.ds));
  };

  function daily(el, rows) {
    if (!rows.length) { el.innerHTML = '<div class="empty">Ancora nessuno storico</div>'; return; }
    const mx = Math.max(...rows.map(r => r.ok + r.ko), 1), W = 100 / rows.length;
    el.innerHTML = `<svg viewBox="0 0 100 46" preserveAspectRatio="none" style="width:100%;height:150px">` + rows.map((r, i) => {
      const hk = r.ko / mx * 40, ho = r.ok / mx * 40;
      return `<g data-i="${i}"><rect x="${i * W + W * .15}" y="${42 - ho - hk}" width="${W * .7}" height="${ho}" fill="var(--ok)" rx=".6"/><rect x="${i * W + W * .15}" y="${42 - hk}" width="${W * .7}" height="${hk}" fill="var(--crit)" rx=".6"/>` +
        `<rect x="${i * W}" y="0" width="${W}" height="46" fill="transparent"/></g>`;
    }).join('') + `</svg><div class="row mut" style="justify-content:space-between;font-size:10.5px"><span>${rows[0].day.slice(5)}</span><span>${rows[rows.length - 1].day.slice(5)}</span></div>`;
    el.querySelectorAll('g').forEach(g => { const r = rows[+g.dataset.i]; tipOn(g, () => `<b>${r.day}</b><br>${r.ok} riusciti · ${r.ko} falliti<br>${Math.round(r.min)} min di refresh in totale`); });
  }

  function timeline(el, items, t0, t1, maxLanes) {
    if (!items.length) { el.innerHTML = '<div class="empty">Nessun refresh nel periodo</div>'; return; }
    const by = {};
    items.forEach(x => { (by[x.dataset_id] = by[x.dataset_id] || {name: x.name, ws: x.ws, id: x.dataset_id, it: []}).it.push(x); });
    let lanes = Object.values(by).sort((a, b) => (a.ws || '').localeCompare(b.ws || '') || a.name.localeCompare(b.name));
    if (maxLanes && lanes.length > maxLanes) {
      const score = l => l.it.some(x => x.status === 'Failed') ? 0 : l.it.some(x => x.status === 'Unknown') ? 1 : 2;
      lanes = lanes.sort((a, b) => score(a) - score(b)).slice(0, maxLanes).sort((a, b) => (a.ws || '').localeCompare(b.ws || '') || a.name.localeCompare(b.name));
    }
    const pct = t => Math.max(0, Math.min(100, (t - t0) / (t1 - t0) * 100));
    const span = t1 - t0, step = span <= 6 * 3600 ? 3600 : span <= 26 * 3600 ? 3 * 3600 : span <= 3 * 86400 ? 6 * 3600 : 86400;
    let ticks = '';
    for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) {
      const d = new Date(t * 1000);
      ticks += `<span style="left:${pct(t)}%">${step >= 86400 ? d.toLocaleDateString('it-IT', {day: '2-digit', month: '2-digit'}) : d.toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'})}</span>`;
    }
    let ws = null, html = `<div class="axis"><span></span><div class="ticks">${ticks}</div></div><div class="tl">`;
    const all = [];
    for (const l of lanes) {
      if (!maxLanes && l.ws !== ws) { ws = l.ws; html += `<div class="ws">${esc(ws || '—')}</div>`; }
      html += `<div class="lane"><div class="n" title="${esc(l.name)}"><a href="#" data-ds="${esc(l.id)}" style="color:inherit;text-decoration:none">${esc(l.name)}</a>${maxLanes ? ` <small>${esc(l.ws || '')}</small>` : ''}</div><div class="track">`;
      for (const x of l.it) {
        const a = pct(x.start), b = pct(x.end); all.push(x);
        html += `<div class="b ${esc(x.status)}" data-k="${all.length - 1}" style="left:${a}%;width:${Math.max(.25, b - a)}%"></div>`;
      }
      html += '</div></div>';
    }
    html += `</div>`;
    el.innerHTML = html;
    const tl = el.querySelector('.tl'), nowx = pct(OV.now);
    if (nowx < 100) tl.insertAdjacentHTML('beforeend', `<div class="now" style="left:calc(220px + (100% - 220px) * ${nowx / 100})"></div>`);
    el.querySelectorAll('.b').forEach(b => { const x = all[+b.dataset.k]; tipOn(b, () => `<b>${esc(x.name)}</b> ${chip(x.status)}<br>${hm(x.start)} → ${x.status === 'Unknown' ? 'in corso' : hm(x.end)}<br>durata ${dur((x.end - x.start) / 60)}`); b.onclick = () => openDs(x.dataset_id); });
    el.querySelectorAll('a[data-ds]').forEach(a => a.onclick = e => { e.preventDefault(); openDs(a.dataset.ds); });
  }

  function logTable(rows, compact) {
    if (!rows || !rows.length) return '<div class="empty">Nessun evento</div>';
    return `<div class="scroll ${compact ? 's' : ''}"><table><thead><tr><th>Ora</th><th>Esito</th><th>Evento</th>${compact ? '' : '<th>Dataset</th><th>Tabella / job</th>'}<th>Messaggio</th></tr></thead><tbody>` +
      rows.map(r => `<tr><td class="mut" style="white-space:nowrap">${hm(r.ts)}</td><td>${chip(r.status)}</td><td class="mono">${esc(r.event_type)}${r.attempt ? ' #' + r.attempt : ''}</td>` +
        (compact ? '' : `<td>${esc(r.dataset_name || r.dataset_id || '')}</td><td>${esc([r.schema_name, r.table_name].filter(Boolean).join('.'))}${r.job_name ? `<div class="mut">${esc(r.job_name)}</div>` : ''}</td>`) +
        `<td title="${esc(r.message)}">${esc((r.message || '').slice(0, compact ? 110 : 400))}${r.actor ? ` <span class="mut">· ${esc(r.actor)}</span>` : ''}</td></tr>`).join('') + '</tbody></table></div>';
  }

  // ---------- Dataset ----------
  let DSF = {q: '', st: '', ws: '', sort: 'status'};
  const SEL = new Set();
  R.ds = function (el, refresh) {
    if (!OV) { el.innerHTML = skel(10); return; }
    const wss = [...new Set(OV.datasets.map(d => d.workspace_name))].sort();
    if (!refresh || !$('dsBody')) {
      el.innerHTML = head('Dataset monitorati', 'Stato dell\'ultimo refresh, durata rispetto alla mediana, ultimi 14 refresh. Clic su una riga per tabelle, job, storico e azioni.',
        `<button class="ghost" onclick="PBI.pick()">＋ Scegli dataset</button><button class="ghost" onclick="PBI.browse()">Carica da Power BI</button><a class="pill" href="/api/pbi/datasets.csv" style="text-decoration:none;padding:5px 11px" title="Stato di tutti i dataset monitorati in CSV (Excel)">⤓ CSV</a>`) +
        `<div class="filters"><input type="search" id="dsQ" placeholder="Filtra per nome o workspace…" style="min-width:240px" value="${esc(DSF.q)}">
         <div class="seg" id="dsSt">${[['', 'Tutti'], ['Failed', 'Falliti'], ['Unknown', 'In corso'], ['Completed', 'Aggiornati'], ['sla', 'Con scadenza']].map(([k, l]) => `<button data-k="${k}" class="${DSF.st === k ? 'on' : ''}">${l}</button>`).join('')}</div>
         <select id="dsWs"><option value="">Tutti i workspace</option>${wss.map(w => `<option ${DSF.ws === w ? 'selected' : ''}>${esc(w)}</option>`).join('')}</select>
         <span class="mut" id="dsCount"></span></div>
         <div class="card" style="padding:0"><div class="scroll" style="max-height:calc(100vh - 230px)"><table><thead><tr>
         <th style="width:28px"><input type="checkbox" id="dsAll" title="Seleziona tutti i visibili" aria-label="Seleziona tutti"></th><th class="s" data-s="status">Stato</th><th class="s" data-s="name">Dataset</th><th class="s hmob" data-s="ws">Workspace</th><th class="s" data-s="last">Ultimo refresh</th><th class="s num hmob" data-s="dur">Durata</th>
         <th class="hmob">Ultimi 14</th><th class="s num hmob" data-s="fails">Falliti 7g</th><th class="s hmob" data-s="sla">Scadenza</th><th></th></tr></thead><tbody id="dsBody"></tbody></table></div></div>
         <div id="bulkBar" role="toolbar" aria-label="Azioni sui dataset selezionati"><b id="bkN"></b><span class="sp"></span><button class="pbi" data-b="refresh">⟳ Refresh</button><button class="ghost" data-b="pipeline">▶ Pipeline</button>
           <button class="ghost" data-b="mute">🔕 Silenzia avvisi</button><button class="ghost" data-b="unmon">Smetti di monitorare</button><button class="ghost" data-b="clear">✕ Deseleziona</button></div>`;
      $('dsAll').onchange = e => { (DSF._rows || []).forEach(d => e.target.checked ? SEL.add(d.dataset_id) : SEL.delete(d.dataset_id)); dsRows(); };
      $('bulkBar').querySelectorAll('button').forEach(b => b.onclick = () => bulk(b.dataset.b));
      $('dsQ').oninput = e => { DSF.q = e.target.value; dsRows(); };
      $('dsWs').onchange = e => { DSF.ws = e.target.value; dsRows(); };
      $('dsSt').querySelectorAll('button').forEach(b => b.onclick = () => { DSF.st = b.dataset.k; $('dsSt').querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b)); dsRows(); });
      el.querySelectorAll('th.s').forEach(th => th.onclick = () => { DSF.sort = th.dataset.s; dsRows(); });
    }
    dsRows();
  };
  function dsRows() {
    const q = DSF.q.toLowerCase(), order = {Failed: 0, Disabled: 0, Unknown: 1, Cancelled: 2, 'Mai letto': 3, Completed: 4};
    let rows = OV.datasets.filter(d => (!q || (d.dataset_name + ' ' + d.workspace_name + ' ' + (d.contact || '')).toLowerCase().includes(q)) && (!DSF.ws || d.workspace_name === DSF.ws) &&
      (!DSF.st || d.status === DSF.st || (DSF.st === 'Failed' && d.status === 'Disabled') || (DSF.st === 'sla' && d.sla)));
    const so = {miss: 0, late: 1, risk: 2, wait: 3, ok: 4, off: 5};
    const key = {status: d => [order[d.status] ?? 3, -(d.start_ts || 0)], name: d => [d.dataset_name.toLowerCase()], ws: d => [d.workspace_name, d.dataset_name],
      last: d => [-(d.start_ts || 0)], dur: d => [-(d.dur_min || 0)], fails: d => [-d.fails_7d], sla: d => [d.sla ? so[d.sla.state] : 9, d.sla ? d.sla.deadline : '']}[DSF.sort];
    rows = rows.sort((a, b) => { const x = key(a), y = key(b); for (let i = 0; i < x.length; i++) { if (x[i] < y[i]) return -1; if (x[i] > y[i]) return 1; } return 0; });
    DSF._rows = rows;
    $('dsCount').textContent = `${rows.length} / ${OV.datasets.length}`;
    $('dsBody').innerHTML = rows.map(d => {
      const slow = d.median_min && d.dur_min > d.median_min * 1.5, run = d.status === 'Unknown' && !d.end_ts;
      return `<tr class="clk ${SEL.has(d.dataset_id) ? 'sel' : ''} ${d.muted_until ? 'muted' : ''}" data-ds="${esc(d.dataset_id)}"><td><input type="checkbox" data-sel="${esc(d.dataset_id)}" ${SEL.has(d.dataset_id) ? 'checked' : ''} aria-label="Seleziona ${esc(d.dataset_name)}"></td><td>${chip(d.status)}</td>
        <td><b>${esc(d.dataset_name)}</b>${d.muted_until ? ` <span title="Avvisi silenziati fino alle ${hm(d.muted_until)}">🔕</span>` : ''}${d.source === 'rs' ? ' <span class="pill">Report Server</span>' : ''}
          ${d.error ? `<div class="err" title="${esc(d.error)}">${esc(d.error)}</div>` : ''}${run ? `<div style="max-width:260px;margin-top:3px">${prog(d)}</div>` : ''}<div class="mut" style="font-size:11px;display:none" data-mob>${esc(d.workspace_name)}</div></td>
        <td class="mut hmob">${esc(d.workspace_name)}</td><td title="${hm(d.start_ts)}">${rel(d.start_ts)}</td>
        <td class="num hmob" ${slow ? 'style="color:var(--warn)" title="oltre 1,5× la mediana"' : ''}>${dur(d.dur_min)}${d.median_min ? `<div class="mut" style="font-size:11px">med. ${dur(d.median_min)}</div>` : ''}</td>
        <td class="hmob">${spark(d.spark)}</td><td class="num hmob" ${d.fails_7d ? 'style="color:var(--crit)"' : ''}>${d.fails_7d}/${d.runs_7d}</td><td class="hmob">${slaChip(d.sla)}</td>
        <td class="num">${d.source !== 'rs' ? `<button class="ghost" data-rf="${esc(d.dataset_id)}" title="Avvia il refresh in Power BI" aria-label="Refresh">⟳</button>` : ''}</td></tr>`;
    }).join('') || '<tr><td colspan="10" class="empty">Nessun dataset con questi filtri</td></tr>';
    $('dsBody').querySelectorAll('input[data-sel]').forEach(i => i.onchange = () => { i.checked ? SEL.add(i.dataset.sel) : SEL.delete(i.dataset.sel); i.closest('tr').classList.toggle('sel', i.checked); bulkBar(); });
    $('dsAll').checked = rows.length > 0 && rows.every(d => SEL.has(d.dataset_id));
    bulkBar();
    $('dsBody').querySelectorAll('tr[data-ds]').forEach(tr => tr.onclick = e => { if (e.target.closest('button,input')) return; openDs(tr.dataset.ds); });
    $('dsBody').querySelectorAll('button[data-rf]').forEach(b => b.onclick = () => refreshDs(b.dataset.rf));
  }

  function bulkBar() {
    const b = $('bulkBar'); if (!b) return;
    [...SEL].forEach(id => { if (!OV.datasets.some(d => d.dataset_id === id)) SEL.delete(id); });
    b.classList.toggle('on', SEL.size > 0); $('bkN').textContent = `${SEL.size} ${SEL.size === 1 ? 'dataset selezionato' : 'dataset selezionati'}`;
  }
  async function bulk(a) {
    const ids = [...SEL], names = ids.map(id => (OV.datasets.find(d => d.dataset_id === id) || {}).dataset_name || id);
    const list = `<div class="mut" style="max-height:140px;overflow:auto">${names.map(esc).join(' · ')}</div>`;
    if (a === 'clear') { SEL.clear(); dsRows(); return; }
    try {
      if (a === 'mute') {
        const h = await ask({title: `Silenziare gli avvisi di ${ids.length} dataset?`, html: 'Refresh falliti, lunghi, scadenze e pipeline di questi dataset restano registrati ma non mandano notifiche, email o Teams.' + list,
          choices: [{v: 4, label: '4 ore'}, {v: 24, label: '24 ore', desc: 'fino a domani'}, {v: 168, label: '7 giorni'}, {v: 0, label: 'Riattiva gli avvisi', desc: 'toglie il silenzio già impostato'}], pick: 1, ok: 'Conferma'});
        if (h == null) return;
        await post('/api/pbi/mute', {ids, hours: h}); toast(h ? `Avvisi silenziati per ${h} ore` : 'Avvisi riattivati');
      } else if (a === 'unmon') {
        if (!await ask({title: `Smettere di monitorare ${ids.length} dataset?`, html: 'Escono dal poller, dagli avvisi e da questa lista. Lo storico resta e puoi rimetterli da «Scegli dataset».' + list, ok: 'Smetti di monitorare', danger: true})) return;
        await post('/api/pbi/datasets/monitor', {ids, on: false}); SEL.clear(); toast('Dataset tolti dal monitoraggio');
      } else {
        const pl = a === 'pipeline';
        if (!await ask({title: pl ? `Pipeline su ${ids.length} dataset?` : `Refresh di ${ids.length} dataset?`, html: (pl ? 'Le pipeline girano una dopo l\'altra: controllo dei job, retry di quelli in errore e poi refresh.' :
          'I refresh partono subito in Power BI, uno dopo l\'altro. Attenzione alla capacità e al gateway se sono molti.') + list, ok: pl ? '▶ Esegui le pipeline' : '⟳ Avvia i refresh', pbi: true})) return;
        const {task: t} = await post('/api/pbi/bulk', {action: a, ids});
        toast(pl ? 'Pipeline in coda…' : 'Avvio dei refresh…');
        const r = await task(t, p => toast((pl ? 'Pipeline ' : 'Refresh ') + p));
        toast(`${r.ok} riusciti${r.errors.length ? `, ${r.errors.length} errori: ` + r.errors.map(e => e.error).slice(0, 2).join(' · ') : ''}`, !!r.errors.length);
      }
      await loadOverview(true); R[CUR]($('main'), true);
    } catch (e) { toast(e.message, true); }
  }

  async function refreshDs(id) {
    const d = (OV.datasets.find(x => x.dataset_id === id) || {}).dataset_name || id;
    if (!await ask({title: 'Avviare il refresh?', html: `Il refresh di <b>${esc(d)}</b> parte subito in Power BI, fuori dalla pianificazione. Lo stato si aggiorna da solo in questa pagina.`, ok: '⟳ Avvia il refresh', pbi: true})) return;
    try { await post(`/api/pbi/dataset/${enc(id)}/refresh`); toast('Refresh avviato: lo stato si aggiorna da solo'); setTimeout(() => loadOverview(true).then(() => R[CUR]($('main'), true)), 1500); }
    catch (e) { toast(e.message, true); }
  }

  // ---------- pannello dataset ----------
  let DS_OPEN = null;
  function closeDrawer() { $('drawer').classList.remove('open'); $('scrim').classList.remove('on'); DS_OPEN = null; }
  $('scrim').onclick = closeDrawer;
  addEventListener('keydown', e => { if (e.key === 'Escape' && DS_OPEN && !document.querySelector('dialog[open]')) closeDrawer(); });
  async function openDs(id) {
    DS_OPEN = id;
    $('drawer').classList.add('open'); $('scrim').classList.add('on'); $('drawer').focus({preventScroll: true});
    $('dh').innerHTML = `<div style="flex:1"><div class="skel" style="width:50%"></div></div><button class="ghost" onclick="PBI.close()">✕</button>`; $('db').innerHTML = skel(10);
    let d;
    try { d = await api('/api/pbi/dataset/' + enc(id)); } catch (e) { $('db').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
    if (DS_OPEN !== id) return;
    const m = d.dataset, h = d.history, last = h[0], svc = (m.source || 'service') === 'service';
    $('dh').innerHTML = `<div style="flex:1;min-width:0"><div class="dtitle">${esc(m.dataset_name || m.dataset_id)}</div><div class="mut">${esc(m.workspace_name)}${m.configured_by ? ' · proprietario ' + esc(m.configured_by) : ''}</div>
      <div class="row" style="margin-top:8px">${last ? chip(last.status) + ` <span class="mut">${rel(last.start_ts)}</span>` : chip('Mai letto')}${d.p90_min ? `<span class="pill">p90 ${dur(d.p90_min)}</span>` : ''}
      ${m.web_url ? `<a href="${esc(m.web_url)}" target="_blank" rel="noopener" class="pill" style="text-decoration:none">Apri in Power BI ↗</a>` : ''}</div></div>
      <button class="ghost" onclick="PBI.close()" aria-label="Chiudi">✕</button>`;
    const sched = d.schedule && d.schedule.enabled != null ? `${d.schedule.enabled ? 'Pianificato' : 'Pianificazione disattivata'}: ${(d.schedule.days || []).map(x => ({Monday: 'lun', Tuesday: 'mar', Wednesday: 'mer', Thursday: 'gio', Friday: 'ven', Saturday: 'sab', Sunday: 'dom'})[x] || x).join(', ')} alle ${(d.schedule.times || []).join(', ')}` : '';
    $('db').innerHTML = `<div class="row">${svc ? `<button class="pbi" id="aRf">⟳ Refresh ora</button><button class="ghost" id="aPl" title="Controlla i job delle tabelle collegate, rilancia quelli in errore con la retry policy, poi avvia il refresh">▶ Esegui pipeline</button>` : ''}
        <button class="ghost" id="aCl">✦ Chiedi a Claude</button><button class="ghost" id="aMute">${d.muted_until ? '🔔 Riattiva avvisi' : '🔕 Silenzia'}</button><button class="ghost" id="aMon">${m.monitored ? 'Smetti di monitorare' : 'Monitora'}</button></div>
      ${d.muted_until ? `<div class="info" style="margin-top:10px">🔕 Avvisi silenziati fino a ${hm(d.muted_until)}</div>` : ''}
      ${sched ? `<div class="info" style="margin-top:10px">🕑 ${esc(sched)}</div>` : ''}
      <div id="clOut"></div>
      <div class="sec">Scadenza e referente <button class="ghost" id="aMeta">✎ Modifica</button></div>
      <div class="info" id="metaBox">${d.meta && d.meta.deadline ? `${slaChip(d.sla)} <span style="margin-left:6px">${esc(d.sla ? d.sla.why : '')}</span>` : 'Nessuna scadenza: indica entro che ora i dati devono essere pronti e il monitor ti avvisa se è a rischio o mancata.'}
        ${d.meta && (d.meta.contact || d.meta.note) ? `<div style="margin-top:6px">${d.meta.contact ? '👤 ' + esc(d.meta.contact) : ''}${d.meta.note ? ` <span class="mut">· ${esc(d.meta.note)}</span>` : ''}</div>` : ''}</div>
      <div class="sec">Durata degli ultimi refresh <span class="legend"><span><i style="background:var(--ok)"></i>riuscito</span><span><i style="background:var(--crit)"></i>fallito</span><span><i style="background:var(--run)"></i>in corso</span></span></div><div id="hist"></div>
      ${last && last.error_message ? `<div class="sec">Ultimo errore</div><div class="info mono" style="color:var(--crit);white-space:pre-wrap">${esc(last.error_message)}</div>` : ''}
      ${last && last.start_ts ? `<div class="sec">Cosa succedeva su SQL Server durante l'ultimo refresh <button class="ghost" id="aCtx">Mostra</button></div><div id="ctxBox"></div>` : ''}
      ${svc ? `<div class="sec">Tabelle e job che alimentano il dataset <span class="row"><button class="ghost" id="aLoad">Carica tabelle e job</button><button class="ghost" id="aForce" title="Rilegge sorgenti e modello da Power BI (ignora la cache di 12 ore)">↻ Da Power BI</button><button class="ghost" id="aLink" title="Collega esplicitamente queste tabelle al dataset: la pipeline userà loro">Collega tutti al dataset</button></span></div><div id="tj"></div>` : ''}
      ${svc ? `<div class="sec">Catena di dipendenze: job → tabelle → dataset</div><div id="lin" class="card" style="padding:8px;overflow:auto"></div>` : ''}
      <div class="sec">Log del dataset</div>${logTable(d.log, true)}`;
    histChart($('hist'), h);
    $('aMeta').onclick = () => editMeta(m, d.meta || {});
    $('aMute').onclick = async () => {
      if (d.muted_until) { await post('/api/pbi/mute', {ids: [id], hours: 0}); toast('Avvisi riattivati'); }
      else { const hh = await ask({title: 'Silenziare gli avvisi di questo dataset?', html: `Refresh falliti, lunghi, scadenze e pipeline di <b>${esc(m.dataset_name)}</b> restano registrati ma non mandano notifiche.`,
        choices: [{v: 4, label: '4 ore'}, {v: 24, label: '24 ore'}, {v: 168, label: '7 giorni'}], pick: 1, ok: '🔕 Silenzia'}); if (hh == null) return;
        await post('/api/pbi/mute', {ids: [id], hours: hh}); toast(`Avvisi silenziati per ${hh} ore`); }
      await loadOverview(true); openDs(id);
    };
    if ($('aCtx')) $('aCtx').onclick = async () => { $('ctxBox').innerHTML = skel(3); try { renderCtx($('ctxBox'), await api(`/api/pbi/dataset/${enc(id)}/context`)); } catch (e) { $('ctxBox').innerHTML = `<div class="err">${esc(e.message)}</div>`; } };
    if (svc) {
      $('aRf').onclick = () => refreshDs(id);
      $('aPl').onclick = () => runPipeline(id);
      $('aLoad').onclick = () => loadTJ(id, false);
      $('aForce').onclick = () => loadTJ(id, true);
      $('aLink').onclick = async () => { try { const r = await post(`/api/pbi/dataset/${enc(id)}/link-all`); toast(`Collegate ${r.linked} tabelle/viste`); loadTJ(id, false); } catch (e) { toast(e.message, true); } };
      lineage($('lin'), m, d.tables_cache);
      if (d.tables_cache) renderTJ(id, d.tables_cache); else $('tj').innerHTML = '<div class="info">Premi «Carica tabelle e job»: legge i database sorgente, individua le tabelle del modello e lo stato dei job SQL Agent che le caricano.</div>';
    }
    $('aMon').onclick = async () => { await post('/api/pbi/datasets/monitor', {ids: [id], on: !m.monitored}); toast(m.monitored ? 'Non più monitorato' : 'Ora è monitorato'); await loadOverview(true); openDs(id); };
    $('aCl').onclick = () => askClaude(m, h, d);
  }
  function renderCtx(el, cx) {
    const items = [];
    if (cx.hint) items.push(`<div class="grp" style="margin:0 0 8px"><b>Probabile causa: ${esc(cx.hint.title)}</b><div class="todo">${esc(cx.hint.todo)}</div></div>`);
    const li = [];
    if (cx.cpu_max != null) li.push(`CPU di SQL Server al massimo <b>${Math.round(cx.cpu_max)}%</b>`);
    cx.blocks.forEach(b => li.push(`<span style="color:var(--crit)">Blocco</span> di ${(b.max_wait_ms / 60000).toFixed(1)} min, ${b.max_blocked} sessioni bloccate da <b>${esc(b.head_program || b.head_login || '?')}</b>${b.root_cause ? ' · ' + esc(b.root_cause) : ''}`));
    cx.jobs_failed.forEach(j => li.push(`<span style="color:var(--crit)">Job fallito</span> <b>${esc(j.job)}</b> ${hm(j.run_start)}${j.message ? ` <span class="mut">${esc(j.message.slice(0, 160))}</span>` : ''}`));
    if (cx.deadlocks) li.push(`<span style="color:var(--crit)">${cx.deadlocks} deadlock</span>`);
    cx.incidents.forEach(i => li.push(`Incidente <a href="/sql#incidents">#${i.id}</a> ${esc(i.title)}`));
    cx.tables_bad.forEach(t => li.push(`Tabella <b>${esc(t.schema)}.${esc(t.table)}</b>: job ${esc(t.job)} ${chip(t.status)}`));
    const others = cx.jobs.filter(j => j.status !== 0).slice(0, 6);
    el.innerHTML = items.join('') + `<div class="info"><div class="mut" style="margin-bottom:4px">Dalle ${hm(cx.t0)} alle ${hm(cx.t1)} (15 min prima dell'inizio, 5 dopo la fine)</div>` +
      (li.length ? `<ul class="ctx" style="margin:0;padding-left:18px">${li.map(x => `<li>${x}</li>`).join('')}</ul>` : '<div>✓ Nessun blocco, job fallito o incidente su SQL Server in quel periodo.</div>') +
      (others.length ? `<div class="mut" style="margin-top:6px">Job che giravano nello stesso momento: ${others.map(j => esc(j.job) + ' (' + dur(j.dur_s / 60) + ')').join(', ')}</div>` : '') + '</div>';
  }
  async function editMeta(m, meta) {
    $('dlgT').textContent = 'Scadenza e referente · ' + m.dataset_name;
    $('dlgB').innerHTML = `<div class="form">
      <label for="mDl">Aggiornato entro le</label><div><input id="mDl" type="time" value="${esc(meta.deadline || '')}"><div class="mut" style="font-size:11px;margin-top:2px">vuoto = nessuna scadenza. Il monitor avvisa se a rischio (in base alla durata tipica) o mancata.</div></div>
      <label for="mDy">Giorni</label><select id="mDy"><option value="weekdays" ${meta.days !== 'all' ? 'selected' : ''}>Solo feriali (lun-ven)</option><option value="all" ${meta.days === 'all' ? 'selected' : ''}>Tutti i giorni</option></select>
      <label for="mCt">Referente</label><input id="mCt" value="${esc(meta.contact || '')}" placeholder="chi avvisare se i dati non sono pronti">
      <label for="mNo">Note</label><textarea id="mNo" rows="3" placeholder="a cosa serve, chi lo usa, cosa fare se fallisce">${esc(meta.note || '')}</textarea></div>
      <div class="row" style="justify-content:flex-end;margin-top:14px"><span class="err" id="mErr"></span><button class="pri" id="mSave">Salva</button></div>`;
    $('dlg').showModal();
    $('mSave').onclick = async () => {
      try { await post(`/api/pbi/dataset/${enc(m.dataset_id)}/meta`, {deadline: $('mDl').value, days: $('mDy').value, contact: $('mCt').value, note: $('mNo').value});
        $('dlg').close(); toast('Salvato'); await loadOverview(true); openDs(m.dataset_id); } catch (e) { $('mErr').textContent = e.message; }
    };
  }
  function lineage(el, m, tj) {      // grafo job → tabelle → dataset, colorato con lo stato dei job
    if (!el) return;
    if (!tj || !tj.rows || !tj.rows.length) { el.innerHTML = '<div class="empty">Carica «Tabelle e job» per vedere da quali job dipende il dataset.</div>'; return; }
    const rows = tj.rows.slice(0, 40), jobs = [...new Set(rows.map(r => r.job || '(nessun job)'))];
    const col = st => ({Failed: 'var(--crit)', Cancelled: 'var(--warn)', Retry: 'var(--warn)', Running: 'var(--run)', Succeeded: 'var(--ok)', View: 'var(--mut)'})[st] || 'var(--mut)';
    const RH = 24, H = Math.max(rows.length, jobs.length) * RH + 10, W = 760, x1 = 8, w1 = 210, x2 = 290, w2 = 250, x3 = 600, w3 = 150;
    const jy = j => 5 + (jobs.indexOf(j) + .5) * (H - 10) / jobs.length, ty = i => 5 + (i + .5) * (H - 10) / rows.length, dy = H / 2;
    const jst = j => { const s = rows.filter(r => (r.job || '(nessun job)') === j).map(r => r.status); return s.includes('Failed') ? 'Failed' : s.includes('Running') ? 'Running' : s.includes('Retry') || s.includes('Cancelled') ? 'Retry' : s[0]; };
    const cut = (t, n) => t.length > n ? t.slice(0, n - 1) + '…' : t;
    let svg = `<svg class="lin" viewBox="0 0 ${W} ${H}" style="width:100%;min-width:620px;height:${H}px" role="img" aria-label="Dipendenze del dataset">`;
    rows.forEach((r, i) => { svg += `<path d="M${x1 + w1} ${jy(r.job || '(nessun job)')} C${x1 + w1 + 40} ${jy(r.job || '(nessun job)')} ${x2 - 40} ${ty(i)} ${x2} ${ty(i)}" style="stroke:${r.status === 'Failed' ? 'var(--crit)' : ''}"/>` +
      `<path d="M${x2 + w2} ${ty(i)} C${x2 + w2 + 30} ${ty(i)} ${x3 - 30} ${dy} ${x3} ${dy}"/>`; });
    jobs.forEach(j => { const st = jst(j); svg += `<g class="n" data-job="${esc(j)}"><title>${esc(j)} · clic: quali altri dataset dipendono da questo job</title><rect x="${x1}" y="${jy(j) - 10}" width="${w1}" height="20" fill="var(--panel2)" style="stroke:${col(st)}"/><circle cx="${x1 + 10}" cy="${jy(j)}" r="4" fill="${col(st)}"/><text x="${x1 + 20}" y="${jy(j) + 4}">${esc(cut(j, 30))}</text></g>`; });
    rows.forEach((r, i) => { svg += `<g><title>[${esc(r.database)}] ${esc(r.schema)}.${esc(r.table)} · ${esc(r.status)}</title><rect x="${x2}" y="${ty(i) - 9}" width="${w2}" height="18" rx="5" fill="var(--panel2)" stroke="var(--line)"/><text x="${x2 + 8}" y="${ty(i) + 4}">${esc(cut(r.schema + '.' + r.table, 36))}</text></g>`; });
    svg += `<g><rect x="${x3}" y="${dy - 14}" width="${w3}" height="28" rx="7" fill="var(--pbi)"/><text x="${x3 + 10}" y="${dy + 4}" style="fill:#1a1500;font-weight:600">${esc(cut(m.dataset_name || '', 21))}</text></g></svg>`;
    el.innerHTML = (tj.rows.length > 40 ? `<div class="mut" style="font-size:11px">prime 40 tabelle su ${tj.rows.length}</div>` : '') + svg +
      `<div class="legend" style="margin-top:4px"><span><i style="background:var(--ok)"></i>job riuscito</span><span><i style="background:var(--crit)"></i>in errore</span><span><i style="background:var(--run)"></i>in esecuzione</span><span><i style="background:var(--mut)"></i>vista / sconosciuto</span></div>`;
    el.querySelectorAll('g[data-job]').forEach(g => g.onclick = () => impact(g.dataset.job));
  }
  async function impact(job) {
    const r = await api('/api/pbi/impact?job=' + enc(job));
    await ask({title: 'Dataset che dipendono da ' + job, cancel: false, ok: 'Chiudi',
      html: r.length ? `Se il job <b>${esc(job)}</b> fallisce o è in ritardo, questi dataset leggono dati vecchi:<ul style="margin:8px 0 0;padding-left:18px">${r.map(x => `<li><b>${esc(x.name)}</b> <span class="mut">${esc(x.ws || '')} · ${x.tables.map(esc).join(', ')}</span></li>`).join('')}</ul><div class="mut" style="margin-top:8px;font-size:11.5px">Contano solo i dataset di cui hai già caricato «Tabelle e job».</div>`
        : `Nessun altro dataset noto legge tabelle di <b>${esc(job)}</b> (contano solo quelli di cui hai caricato «Tabelle e job»).`});
  }
  function histChart(el, h) {
    const v = h.slice(0, 40).reverse().filter(x => x.start_ts);
    if (!v.length) { el.innerHTML = '<div class="empty">Nessuno storico</div>'; return; }
    const ds = v.map(x => ((x.end_ts || now()) - x.start_ts) / 60), mx = Math.max(...ds, 1), W = 100 / v.length;
    el.innerHTML = `<svg viewBox="0 0 100 40" preserveAspectRatio="none" style="width:100%;height:130px">` + v.map((x, i) => {
      const hh = Math.max(.6, ds[i] / mx * 36), col = x.status === 'Completed' ? 'var(--ok)' : x.status === 'Unknown' ? 'var(--run)' : x.status === 'Cancelled' ? 'var(--warn)' : 'var(--crit)';
      return `<g data-i="${i}"><rect x="${i * W + W * .12}" y="${38 - hh}" width="${W * .76}" height="${hh}" fill="${col}" rx=".5"/><rect x="${i * W}" y="0" width="${W}" height="40" fill="transparent"/></g>`;
    }).join('') + '</svg>';
    el.querySelectorAll('g').forEach(g => { const i = +g.dataset.i, x = v[i]; tipOn(g, () => `${chip(x.status)} ${hm(x.start_ts)}<br>durata ${dur(ds[i])}${x.triggered_by && x.triggered_by !== 'service' ? '<br>avviato da ' + esc(x.triggered_by) : ''}${x.error_message ? '<br><span style="color:var(--crit)">' + esc(x.error_message.slice(0, 200)) + '</span>' : ''}`); });
  }
  async function loadTJ(id, force) {
    const el = $('tj'); el.innerHTML = `<div class="info" id="tjp">⏳ Avvio…</div>`;
    try {
      const {task: t} = await post(`/api/pbi/dataset/${enc(id)}/tables?force=${force ? 1 : 0}`);
      const r = await task(t, p => { const x = $('tjp'); if (x) x.textContent = '⏳ ' + (p || 'in corso') + '…'; });
      if (DS_OPEN === id) { renderTJ(id, r); const ds = (OV.datasets.find(x => x.dataset_id === id) || {dataset_name: ''}); lineage($('lin'), ds, r); }
    } catch (e) { el.innerHTML = `<div class="info" style="color:var(--crit)">${esc(e.message)}</div>`; }
  }
  function renderTJ(id, r) {
    const el = $('tj'); if (!el) return;
    const bad = r.rows.filter(x => ['Failed', 'Cancelled', 'Retry'].includes(x.status)).length;
    el.innerHTML = `<div class="info">${esc(r.info)} · aggiornato ${rel(r.ts)}${r.databases && r.databases.length ? ' · DB: ' + r.databases.map(esc).join(', ') : ''}${r.error ? `<br><span style="color:var(--warn)">${esc(r.error)}</span>` : ''}</div>` +
      (r.rows.length ? `<div class="row" style="margin:8px 0"><span class="mut">${r.rows.length} tabelle${bad ? ` · <b style="color:var(--crit)">${bad} con il job in errore</b>` : ''}</span></div>
      <div class="scroll s" style="max-height:380px"><table><thead><tr><th>Stato job</th><th>Tabella / vista</th><th>Job o procedura</th><th>Ultima esecuzione</th><th class="num">Durata</th><th></th></tr></thead><tbody>` +
        r.rows.map((x, i) => `<tr><td>${chip(x.status)}</td><td><span class="mut">[${esc(x.database)}]</span> ${esc(x.schema)}.<b>${esc(x.table)}</b>${x.linked ? ' <span class="pill" title="collegata esplicitamente">🔗</span>' : ''}</td>
          <td>${esc(x.job || '—')}<div class="mut" style="font-size:11px">${esc(x.job_type)}${x.auto_retry === 0 ? ' · retry manuale' : x.max_retries ? ' · retry ×' + x.max_retries : ''}</div>${x.status === 'Failed' && x.message ? `<div class="err" title="${esc(x.message)}">${esc(x.message)}</div>` : ''}</td>
          <td class="mut" style="white-space:nowrap">${x.running_since ? 'in corso dal ' + esc(x.running_since.slice(11, 16)) : esc((x.last_run || '—').slice(0, 16))}</td><td class="num">${x.dur_s != null ? dur(x.dur_s / 60) : '—'}</td>
          <td class="num" style="white-space:nowrap">${x.job_type === 'AGENT_JOB' && x.status !== 'Running' ? `<button class="ghost" data-job="${esc(x.job)}" title="Avvia il job SQL Agent">▶</button>` : ''}<button class="ghost" data-map="${i}" title="Modifica mapping e retry policy">✎</button></td></tr>`).join('') + '</tbody></table></div>' : '');
    el.querySelectorAll('button[data-job]').forEach(b => b.onclick = async () => {
      if (!await ask({title: 'Avviare il job SQL Agent?', html: `Il job <b>${esc(b.dataset.job)}</b> parte subito su SQL Server. Se è già in esecuzione non viene avviato una seconda volta.`, ok: '▶ Avvia il job'})) return;
      try { await post('/api/pbi/job/start', {job: b.dataset.job}); toast('Job avviato'); } catch (e) { toast(e.message, true); }
    });
    el.querySelectorAll('button[data-map]').forEach(b => b.onclick = () => { const x = r.rows[+b.dataset.map]; editMapping({mapping_id: x.mapping_id, database_name: x.database, schema_name: x.schema, table_name: x.table}, () => loadTJ(id, false)); });
  }
  async function runPipeline(id) {
    const force = await ask({title: 'Eseguire la pipeline?', html: 'La pipeline controlla i job SQL Agent che caricano le tabelle del dataset e rilancia quelli in errore con la loro retry policy. Poi:',
      choices: [{v: '1', label: 'Avvia sempre il refresh', desc: 'anche se qualche tabella non è pronta (come il pulsante del PBI Manager)'},
        {v: '0', label: 'Avvia il refresh solo se tutte le tabelle sono pronte', desc: 'se un job resta in errore il refresh non parte e lo trovi nel log'}], ok: '▶ Esegui la pipeline'});
    if (force == null) return;
    try {
      const {task: t} = await post(`/api/pbi/dataset/${enc(id)}/pipeline?force=${force}`);
      toast('Pipeline avviata: segui il log del dataset');
      const r = await task(t);
      toast(r.error ? 'Pipeline: ' + r.error : `Pipeline terminata: ${r.tables_ok}/${r.tables_checked} tabelle pronte, refresh ${r.refresh_status || (r.refresh_triggered ? 'avviato' : 'non avviato')}`, !!r.error);
      if (DS_OPEN === id) openDs(id);
    } catch (e) { toast(e.message, true); }
  }
  async function askClaude(m, h, d) {
    const out = $('clOut');
    const last = h[0] || {};
    const sug = last.status === 'Failed' ? ['Perché è fallito l\'ultimo refresh e cosa devo fare?', 'È colpa di un job SQL o di Power BI?', 'Come evito che si ripeta?']
      : ['Il refresh di questo dataset è nella norma? Cosa lo rallenta?', 'A che ora conviene pianificarlo?', 'Quali tabelle pesano di più sul refresh?'];
    const q = await ask({title: '✦ Chiedi a Claude', html: `Claude riceve lo storico dei refresh di <b>${esc(m.dataset_name)}</b>, i job collegati e cosa succedeva su SQL Server. Risponde solo perché lo chiedi tu.`,
      input: {value: sug[0], suggestions: sug}, ok: 'Chiedi', cancel: 'Annulla'});
    if (!q) return;
    let sqlctx = '';
    try { const cx = await api(`/api/pbi/dataset/${enc(m.dataset_id)}/context`); sqlctx = ctxText(cx); } catch (e) {}
    const tj = d.tables_cache ? d.tables_cache.rows.filter(x => x.status !== 'Succeeded' && x.status !== 'View').slice(0, 15).map(x => `${x.database}.${x.schema}.${x.table} → ${x.job} (${x.status}${x.message ? ': ' + x.message.slice(0, 120) : ''})`).join('\n') : '';
    const ctx = `Dataset Power BI «${m.dataset_name}» (workspace ${m.workspace_name}).\nUltimi refresh: ` + h.slice(0, 10).map(x => `${hm(x.start_ts)} ${x.status} ${dur(((x.end_ts || now()) - x.start_ts) / 60)}${x.error_message ? ' errore: ' + x.error_message.slice(0, 160) : ''}`).join('; ') +
      (d.p90_min ? `\nDurata p90: ${dur(d.p90_min)}.` : '') + (tj ? `\nJob/tabelle non OK:\n${tj}` : '') + (sqlctx ? `\nSQL Server durante l'ultimo refresh:\n${sqlctx}` : '') +
      (d.meta && d.meta.deadline ? `\nScadenza: deve essere aggiornato entro le ${d.meta.deadline}.` : '');
    claudeInto(out, q, 'Power BI · ' + m.dataset_name, ctx);
  }
  async function claudeInto(out, q, view, ctx) {
    out.innerHTML = '<div class="claude">✦ Claude sta analizzando…</div>';
    try {
      const j = await post('/api/v7/ask', {question: q, view, context: ctx});
      for (let i = 0; i < 120; i++) {
        await new Promise(r => setTimeout(r, 3000));
        const s = await api('/api/v7/ask/' + j.id);
        if (s.status === 'done') { const x = s.result || {}; out.innerHTML = `<div class="claude">${esc(x.analysis || '')}${x.resolution ? `\n\n<b>Cosa fare:</b> ${esc(x.resolution)}` : ''}</div>`; return; }
        if (s.status === 'error') throw new Error(s.error || 'errore');
      }
      throw new Error('tempo scaduto');
    } catch (e) { out.innerHTML = `<div class="claude" style="border-left-color:var(--crit)">${esc(e.message)}</div>`; }
  }

  // ---------- scelta dataset da monitorare ----------
  async function browse() {
    toast('Leggo workspace e dataset da Power BI…');
    try { const {task: t} = await post('/api/pbi/browse'); const r = await task(t, p => toast('Power BI: ' + (p || '…'))); toast(`Trovati ${r.datasets} dataset in ${r.workspaces} workspace`); await loadOverview(true); pick(); }
    catch (e) { toast(e.message, true); }
  }
  async function pick() {
    $('dlgT').textContent = 'Dataset da monitorare'; $('dlgB').innerHTML = skel(6); $('dlg').showModal();
    const all = await api('/api/pbi/datasets');
    const render = () => {
      const q = ($('pkQ')?.value || '').toLowerCase();
      $('pkB').innerHTML = all.filter(d => !q || (d.dataset_name + ' ' + d.workspace_name).toLowerCase().includes(q)).map(d =>
        `<tr><td><input type="checkbox" data-id="${esc(d.dataset_id)}" ${d.monitored ? 'checked' : ''}></td><td>${esc(d.dataset_name || d.dataset_id)}</td><td class="mut">${esc(d.workspace_name)}</td><td>${d.status ? chip(d.status) : ''}</td><td class="mut">${rel(d.start_ts)}</td></tr>`).join('');
    };
    $('dlgB').innerHTML = `<div class="filters"><input type="search" id="pkQ" placeholder="Filtra…" style="flex:1"><span class="mut">${all.length} dataset conosciuti</span></div>
      <div class="scroll" style="max-height:50vh"><table><thead><tr><th></th><th>Dataset</th><th>Workspace</th><th>Ultimo</th><th></th></tr></thead><tbody id="pkB"></tbody></table></div>
      <div class="row" style="margin-top:12px;justify-content:flex-end"><button class="ghost" id="pkNone">Nessuno</button><button class="ghost" id="pkAll">Tutti i visibili (tranne Usage Metrics)</button><button class="pri" id="pkSave">Salva</button></div>`;
    render(); $('pkQ').oninput = render;
    $('pkAll').onclick = () => $('pkB').querySelectorAll('input').forEach(i => { const d = all.find(x => x.dataset_id === i.dataset.id); i.checked = !/usage metrics/i.test(d.dataset_name || ''); });
    $('pkNone').onclick = () => $('pkB').querySelectorAll('input').forEach(i => { i.checked = false; });
    $('pkSave').onclick = async () => {
      const on = [], off = [];
      $('pkB').querySelectorAll('input').forEach(i => (i.checked ? on : off).push(i.dataset.id));
      await post('/api/pbi/datasets/monitor', {ids: on, on: true}); await post('/api/pbi/datasets/monitor', {ids: off, on: false});
      $('dlg').close(); toast(`${on.length} dataset monitorati`); await post('/api/pbi/poll'); setTimeout(async () => { await loadOverview(true); show(CUR); }, 1500);
    };
  }

  // ---------- Timeline ----------
  R.tl = function (el) {
    if (!OV) { el.innerHTML = skel(10); return; }
    el.innerHTML = head('Timeline dei refresh', 'Quando girano i refresh, quanto durano e quali si sovrappongono. In alto il carico CPU di SQL Server nello stesso periodo.',
      `<div class="seg" id="tlH">${[[6, '6 ore'], [24, '24 ore'], [48, '48 ore'], [168, '7 giorni']].map(([h, l]) => `<button data-h="${h}" class="${TL_HOURS === h ? 'on' : ''}">${l}</button>`).join('')}</div>`) +
      `<div class="card"><div class="legend" style="margin-bottom:8px"><span><i style="background:var(--ok)"></i>riuscito</span><span><i style="background:var(--crit)"></i>fallito</span><span><i style="background:var(--run)"></i>in corso</span><span><i style="background:var(--warn)"></i>annullato</span><span><i style="background:var(--pbi)"></i>adesso</span><span><i style="background:#8493a366"></i>refresh contemporanei</span><span><i style="background:var(--acc);height:2px"></i>CPU SQL</span></div>
       <div id="tlLoad"></div><div id="tlBody"></div></div>`;
    el.querySelectorAll('#tlH button').forEach(b => b.onclick = async () => { TL_HOURS = +b.dataset.h; await loadOverview(true); R.tl(el); });
    const t0 = OV.now - TL_HOURS * 3600;
    timeline($('tlBody'), OV.timeline, t0, OV.now, 0);
    concurrency($('tlLoad'), OV.timeline, t0, OV.now);
  };
  async function concurrency(el, items, t0, t1) {
    const N = 160, step = (t1 - t0) / N, c = new Array(N).fill(0);
    items.forEach(x => { for (let i = Math.max(0, Math.floor((x.start - t0) / step)); i <= Math.min(N - 1, Math.floor((x.end - t0) / step)); i++) c[i]++; });
    const mx = Math.max(...c, 1);
    let cpu = '';
    try {
      const m = await api(`/api/metrics?t0=${Math.round(t0)}&t1=${Math.round(t1)}`);
      if (m && m.length) cpu = `<polyline fill="none" stroke="var(--acc)" stroke-width=".6" points="${m.filter(r => r.cpu_sql != null).map(r => `${((r.ts - t0) / (t1 - t0) * 100).toFixed(2)},${(30 - r.cpu_sql / 100 * 28).toFixed(2)}`).join(' ')}"/>`;
    } catch (e) {}
    el.innerHTML = `<div class="axis"><span class="mut" style="font-size:11px">contemporanei (max ${mx}) · CPU</span><svg viewBox="0 0 100 30" preserveAspectRatio="none" style="width:100%;height:56px">` +
      c.map((v, i) => `<rect x="${i * 100 / N}" y="${30 - v / mx * 28}" width="${100 / N}" height="${v / mx * 28}" fill="#8493a366"/>`).join('') + cpu + '</svg></div>';
  }

  // ---------- Errori per causa ----------
  R.err = async function (el) {
    el.innerHTML = head('Errori per causa', 'I refresh falliti raggruppati per messaggio d\'errore (senza numeri, id e nomi variabili): quale problema si ripete, su quali dataset, e cosa fare.',
      `<div class="seg" id="erD">${[[7, '7 giorni'], [14, '14 giorni'], [30, '30 giorni']].map(([d, l]) => `<button data-d="${d}" class="${(R.err.d || 14) === d ? 'on' : ''}">${l}</button>`).join('')}</div>`) + `<div id="erB">${skel(8)}</div>`;
    el.querySelectorAll('#erD button').forEach(b => b.onclick = () => { R.err.d = +b.dataset.d; R.err(el); });
    let g;
    try { g = await api('/api/pbi/errors?days=' + (R.err.d || 14)); } catch (e) { $('erB').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
    if (!g.length) { $('erB').innerHTML = '<div class="card"><div class="empty">✓ Nessun refresh fallito nel periodo</div></div>'; return; }
    const tot = g.reduce((a, x) => a + x.n, 0);
    $('erB').innerHTML = `<div class="mut" style="margin-bottom:10px">${tot} refresh falliti in ${g.length} ${g.length === 1 ? 'gruppo' : 'gruppi'}</div>` + g.map((x, i) => `<div class="grp">
      <div class="row" style="justify-content:space-between;align-items:flex-start"><div style="flex:1;min-width:0"><b>${x.hint ? esc(x.hint.title) : 'Errore'}</b> <span class="pill crit">${x.n}×</span> <span class="pill">${x.datasets.length} dataset</span>
        <span class="mut" style="font-size:11.5px">dal ${hm(x.first_ts)} all'ultimo ${rel(x.last_ts)}</span></div><button class="ghost" data-cl="${i}">✦ Chiedi a Claude</button></div>
      <div class="sig" style="margin-top:6px" title="${esc(x.sample)}">${esc(x.signature)}</div>
      ${x.hint ? `<div class="todo">${esc(x.hint.todo)}</div>` : ''}
      <div class="row" style="margin-top:8px;gap:6px">${x.datasets.map(d => `<a href="#" class="pill" data-ds="${esc(d.dataset_id)}" style="text-decoration:none">${esc(d.name)} · ${d.n}</a>`).join('')}</div>
      <div id="erC${i}"></div></div>`).join('');
    $('erB').querySelectorAll('a[data-ds]').forEach(a => a.onclick = e => { e.preventDefault(); openDs(a.dataset.ds); });
    $('erB').querySelectorAll('button[data-cl]').forEach(b => b.onclick = async () => {
      const x = g[+b.dataset.cl];
      const q = await ask({title: '✦ Chiedi a Claude', html: `Claude riceve il messaggio d'errore, quante volte si è ripetuto e su quali dataset.`, input: {value: 'Qual è la causa di questo errore Power BI e come lo risolvo in modo definitivo?',
        suggestions: ['Qual è la causa di questo errore Power BI e come lo risolvo in modo definitivo?', 'Perché colpisce proprio questi dataset?', 'Serve intervenire sul gateway o su SQL Server?']}, ok: 'Chiedi'});
      if (!q) return;
      claudeInto($(`erC${b.dataset.cl}`), q, 'Power BI · errori', `Errore dei refresh Power BI ripetuto ${x.n} volte dal ${hm(x.first_ts)} su ${x.datasets.length} dataset (${x.datasets.map(d => d.name + ' ×' + d.n).join(', ')}).\nMessaggio: ${x.sample.slice(0, 1500)}${x.code ? '\nCodice: ' + x.code : ''}`);
    });
  };

  // ---------- Scadenze e orari ----------
  const DOW = ['lun', 'mar', 'mer', 'gio', 'ven', 'sab', 'dom'];
  R.plan = async function (el, refresh) {
    if (!OV) { el.innerHTML = skel(10); return; }
    const withSla = OV.datasets.filter(d => d.sla), so = {miss: 0, late: 1, risk: 2, wait: 3, ok: 4, off: 5};
    const slaHtml = withSla.length ? `<table><thead><tr><th>Dataset</th><th>Scadenza</th><th class="hmob">Situazione</th><th class="hmob">Referente</th></tr></thead><tbody>${withSla.sort((a, b) => so[a.sla.state] - so[b.sla.state] || a.sla.deadline.localeCompare(b.sla.deadline)).map(d =>
      `<tr class="clk" data-ds="${esc(d.dataset_id)}"><td><b>${esc(d.dataset_name)}</b><div class="mut">${esc(d.workspace_name)}</div></td><td>${slaChip(d.sla)}<div class="mut" style="font-size:11px">${d.sla.days === 'all' ? 'tutti i giorni' : 'feriali'}</div></td><td class="hmob">${esc(d.sla.why)}${d.status === 'Unknown' && !d.end_ts ? `<div style="max-width:240px;margin-top:4px">${prog(d)}</div>` : ''}</td><td class="hmob">${esc(d.contact || '')}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Nessuna scadenza impostata. Apri un dataset → «Scadenza e referente» per dire entro che ora i dati devono essere pronti.</div>';
    if (refresh && $('plSla')) { $('plSla').innerHTML = slaHtml; bindDs($('plSla')); return; }
    el.innerHTML = head('Scadenze e orari dei refresh', 'Entro quando ogni dataset deve essere pronto, e in quali ore i refresh si affollano: utile per spostare le pianificazioni nelle fasce libere.',
      `<div class="seg" id="plD">${[[14, '2 settimane'], [28, '4 settimane'], [56, '8 settimane']].map(([d, l]) => `<button data-d="${d}" class="${(R.plan.d || 28) === d ? 'on' : ''}">${l}</button>`).join('')}</div>`) +
      `<div class="grid"><div class="card wide"><h3>Scadenze di oggi</h3><div id="plSla">${slaHtml}</div></div>
       <div class="card wide"><h3>Mappa oraria dei refresh <span class="legend" style="text-transform:none;letter-spacing:0"><span>colore = minuti di refresh attivi per settimana</span><span><i style="background:var(--crit);border-radius:50%"></i>con fallimenti</span></span></h3><div id="plHm">${skel(6)}</div></div></div>`;
    bindDs($('plSla'));
    el.querySelectorAll('#plD button').forEach(b => b.onclick = () => { R.plan.d = +b.dataset.d; R.plan(el); });
    try { heat($('plHm'), await api('/api/pbi/heatmap?days=' + (R.plan.d || 28))); } catch (e) { $('plHm').innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  };
  function bindDs(root) { root.querySelectorAll('tr[data-ds]').forEach(tr => tr.onclick = () => openDs(tr.dataset.ds)); }
  function heat(el, h) {
    if (!h.n) { el.innerHTML = '<div class="empty">Ancora nessuno storico</div>'; return; }
    const mx = Math.max(...h.busy.flat(), 1);
    let g = '<div class="hm"><div></div>' + Array.from({length: 24}, (_, i) => `<div class="h"><span>${i}</span></div>`).join('');
    h.busy.forEach((row, d) => { g += `<div class="d">${DOW[d]}</div>` + row.map((v, hh) => { const a = v / mx;
      return `<div class="c ${h.fails[d][hh] ? 'f' : ''}" data-d="${d}" data-h="${hh}" style="background:${v ? `color-mix(in srgb,var(--pbi) ${Math.round(12 + a * 88)}%,var(--panel2))` : 'var(--panel2)'}"></div>`; }).join(''); });
    g += '</div>';
    const hh = x => String(x).padStart(2, '0') + ':00';
    el.innerHTML = g + `<div class="row" style="margin-top:12px;gap:18px"><div><span class="mut">Ore più affollate (feriali):</span> <b>${h.peak_hours.map(hh).join(', ')}</b></div>
      <div><span class="mut">Fasce più libere:</span> <b style="color:var(--ok)">${h.quiet_hours.map(hh).join(', ')}</b></div><div class="mut">${h.n} refresh in ${h.days} giorni</div></div>`;
    el.querySelectorAll('.c').forEach(c => { const d = +c.dataset.d, x = +c.dataset.h; tipOn(c, () => `<b>${DOW[d]} ${hh(x)}-${hh(x + 1)}</b><br>${h.starts[d][x]} refresh partiti in ${h.days} giorni<br>${h.busy[d][x]} min di refresh attivi a settimana${h.fails[d][x] ? `<br><span style="color:var(--crit)">${h.fails[d][x]} falliti</span>` : ''}`); });
  }

  // ---------- Report Server ----------
  function rsTable(rows, compact) {
    if (!rows || !rows.length) return '<div class="empty">Nessuna esecuzione registrata</div>';
    const mx = Math.max(...rows.map(r => r.avg_ms || 0), 1);
    return `<div class="scroll ${compact ? 's' : ''}"><table><thead><tr><th>Report</th><th class="num">Aperture</th>${compact ? '' : '<th class="num">Utenti</th>'}<th class="num">Media</th><th class="num">p95</th><th>Dati · elaborazione · rendering</th>${compact ? '' : '<th class="num">Lente</th><th class="num">Errori</th>'}</tr></thead><tbody>` +
      rows.map(r => { const t = (r.data_ms || 0) + (r.proc_ms || 0) + (r.render_ms || 0) || 1, w = (r.avg_ms || 0) / mx * 100;
        return `<tr><td>${esc(r.item)}</td><td class="num">${r.n}</td>${compact ? '' : `<td class="num">${r.users}</td>`}<td class="num">${((r.avg_ms || 0) / 1000).toFixed(1)} s</td><td class="num">${r.p95_ms != null ? (r.p95_ms / 1000).toFixed(1) + ' s' : '—'}</td>
        <td><div class="bar3" style="width:${Math.max(18, w)}%" title="dati ${Math.round(r.data_ms)} ms · elaborazione ${Math.round(r.proc_ms)} ms · rendering ${Math.round(r.render_ms)} ms"><i style="width:${r.data_ms / t * 100}%;background:var(--acc)"></i><i style="width:${r.proc_ms / t * 100}%;background:var(--pbi)"></i><i style="width:${r.render_ms / t * 100}%;background:var(--ok)"></i></div></td>
        ${compact ? '' : `<td class="num" ${r.slow ? 'style="color:var(--warn)"' : ''}>${r.slow}</td><td class="num" ${r.errors ? 'style="color:var(--crit)"' : ''}>${r.errors}</td>`}</tr>`; }).join('') + '</tbody></table></div>';
  }
  R.rs = async function (el) {
    el.innerHTML = head('Power BI Report Server', 'Report più lenti, dove va il tempo (recupero dati, elaborazione, rendering) e chi li usa. Dati da ExecutionLog3 del catalogo.',
      `<select id="rsH"><option value="24">24 ore</option><option value="168">7 giorni</option><option value="720">30 giorni</option></select>`) + `<div id="rsB">${skel(8)}</div>`;
    const load = async () => {
      const h = +$('rsH').value, r = await api('/api/pbi/reports?hours=' + h);
      if (!r.reports.length && !(OV && OV.rs)) { $('rsB').innerHTML = `<div class="info">Report Server non attivo o ancora senza dati. Attivalo da <a href="#set" onclick="PBI.show('set')">Impostazioni</a> (serve la lettura del database ReportServer).</div>`; return; }
      const mx = Math.max(...r.hourly.map(x => x.n), 1);
      $('rsB').innerHTML = `<div class="legend" style="margin-bottom:8px"><span><i style="background:var(--acc)"></i>recupero dati</span><span><i style="background:var(--pbi)"></i>elaborazione</span><span><i style="background:var(--ok)"></i>rendering</span></div>
        <div class="grid"><div class="card wide"><h3>Report</h3>${rsTable(r.reports)}</div>
        <div class="card"><h3>Aperture per ora</h3><svg viewBox="0 0 100 30" preserveAspectRatio="none" style="width:100%;height:120px">${r.hourly.map((x, i) => `<rect x="${i * 100 / r.hourly.length}" y="${30 - x.n / mx * 28}" width="${100 / r.hourly.length * .8}" height="${x.n / mx * 28}" fill="var(--acc)"/>`).join('')}</svg></div>
        <div class="card"><h3>Utenti più attivi</h3><table><tbody>${r.users.map(u => `<tr><td>${esc(u.user)}</td><td class="num">${u.n} aperture</td><td class="num mut">${(u.avg_ms / 1000).toFixed(1)} s medi</td></tr>`).join('')}</tbody></table></div></div>`;
    };
    $('rsH').onchange = load; load().catch(e => { $('rsB').innerHTML = `<div class="err">${esc(e.message)}</div>`; });
  };

  // ---------- SSAS ----------
  function ssasSummary(s) {
    if (!s || !s.servers) return '<div class="empty">SSAS non configurato</div>';
    return s.servers.map(v => `<div class="row" style="justify-content:space-between"><b>${esc(v.name)}</b>${v.ok ? '<span class="chip ok">raggiungibile</span>' : `<span class="chip crit">${esc(v.error || 'errore')}</span>`}</div>
      <div class="row mut" style="gap:16px;margin:6px 0 2px"><span>${(v.sessions || []).length} sessioni</span><span>${(v.commands || []).length} comandi in corso</span><span>${(v.jobs || []).length} job</span></div>` +
      (v.commands || []).slice(0, 4).map(c => `<div class="info mono" style="margin-top:6px">${esc((c.COMMAND_TEXT || '').slice(0, 140))}<br><span class="mut">sessione ${esc(c.SESSION_SPID)} · ${dur((c.COMMAND_ELAPSED_TIME_MS || 0) / 60000)}</span></div>`).join('')).join('<hr style="border:0;border-top:1px solid var(--line)">');
  }
  R.ssas = function (el) {
    const s = OV && OV.ssas;
    el.innerHTML = head('Modello tabulare SSAS', 'Sessioni, comandi e processing del modello che alimenta i report (stessi dati della scheda SSAS del monitor SQL Server).') +
      (!s ? `<div class="info">Nessun server SSAS configurato: aggiungilo in Impostazioni del monitor SQL Server, sezione «SSAS (opzionale)».</div>` :
        `<div class="grid">${s.servers.map(v => `<div class="card wide"><h3>${esc(v.name)} ${v.ok ? '<span class="chip ok">ok</span>' : `<span class="chip crit">${esc(v.error || '')}</span>`}</h3>
        <div class="sec">Comandi in corso</div><table><thead><tr><th>Sessione</th><th class="num">Durata</th><th class="num">CPU</th><th>Comando</th></tr></thead><tbody>${(v.commands || []).map(c => `<tr><td>${esc(c.SESSION_SPID)}</td><td class="num">${dur((c.COMMAND_ELAPSED_TIME_MS || 0) / 60000)}</td><td class="num">${dur((c.COMMAND_CPU_TIME_MS || 0) / 60000)}</td><td class="mono">${esc((c.COMMAND_TEXT || '').slice(0, 300))}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">nessuno</td></tr>'}</tbody></table>
        <div class="sec">Sessioni</div><table><thead><tr><th>Utente</th><th>Database</th><th class="num">Attiva da</th><th class="num">CPU</th><th>Ultimo comando</th></tr></thead><tbody>${(v.sessions || []).map(x => `<tr><td>${esc(x.SESSION_USER_NAME)}</td><td>${esc(x.SESSION_CURRENT_DATABASE)}</td><td class="num">${dur((x.SESSION_ELAPSED_TIME_MS || 0) / 60000)}</td><td class="num">${dur((x.SESSION_CPU_TIME_MS || 0) / 60000)}</td><td class="mono">${esc((x.SESSION_LAST_COMMAND || '').slice(0, 160))}</td></tr>`).join('') || '<tr><td colspan="5" class="empty">nessuna</td></tr>'}</tbody></table></div>`).join('')}</div>`);
  };

  // ---------- Mapping ----------
  R.map = async function (el) {
    el.innerHTML = head('Mapping tabelle → job', 'Quale job SQL Agent, procedura o vista aggiorna ogni tabella letta dai dataset, con la retry policy usata dalla pipeline.',
      `<button class="pri" onclick="PBI.editMapping({})">＋ Nuovo mapping</button>`) +
      `<div class="filters"><input type="search" id="mpQ" placeholder="Tabella, job, procedura o database…" style="min-width:300px"><span class="mut" id="mpN"></span></div><div class="card" style="padding:0"><div class="scroll" style="max-height:calc(100vh - 230px)" id="mpB">${skel(8)}</div></div>`;
    let h;
    const load = async () => {
      const rows = await api('/api/pbi/mappings?limit=3000&q=' + enc($('mpQ').value));
      $('mpN').textContent = rows.length + ' mapping' + (rows.length >= 3000 ? ' (primi 3000: filtra)' : '');
      $('mpB').innerHTML = `<table><thead><tr><th>Database</th><th>Tabella / vista</th><th>Tipo</th><th>Job o procedura</th><th>Retry</th><th>Note</th><th></th></tr></thead><tbody>` +
        rows.map((m, i) => `<tr class="clk" data-i="${i}"><td class="mut">${esc(m.database_name)}</td><td>${esc(m.schema_name)}.<b>${esc(m.table_name)}</b>${m.is_active ? '' : ' <span class="pill">disattivo</span>'}</td><td><span class="pill">${esc(m.job_type)}</span></td>
          <td>${esc(m.job_name || (m.proc_name ? m.proc_schema + '.' + m.proc_name : '—'))}</td><td class="mut">${m.max_retries != null ? (m.auto_retry ? `${m.max_retries}× ogni ${m.retry_delay_seconds}s ×${m.backoff_factor}` : 'manuale') : 'predefinita'}</td><td class="mut">${esc(m.notes || '')}</td>
          <td class="num"><button class="ghost danger" data-del="${m.mapping_id}">Elimina</button></td></tr>`).join('') + '</tbody></table>';
      $('mpB').querySelectorAll('tr[data-i]').forEach(tr => tr.onclick = e => { if (e.target.closest('button')) return; editMapping(rows[+tr.dataset.i], load); });
      $('mpB').querySelectorAll('button[data-del]').forEach(b => b.onclick = async () => { const x = rows.find(r => String(r.mapping_id) === b.dataset.del) || {};
        if (!await ask({title: 'Eliminare il mapping?', html: `Il mapping <b>${esc(x.schema_name)}.${esc(x.table_name)}</b> → ${esc(x.job_name || x.proc_name || 'vista')} viene eliminato con la sua retry policy. La pipeline non controllerà più questa tabella.`, ok: 'Elimina', danger: true})) return; await api('/api/pbi/mappings/' + b.dataset.del, {method: 'DELETE'}); load(); });
    };
    $('mpQ').oninput = () => { clearTimeout(h); h = setTimeout(load, 250); };
    load().catch(e => { $('mpB').innerHTML = `<div class="err">${esc(e.message)}</div>`; });
  };
  async function editMapping(m, after) {
    if (m.mapping_id && !m.job_type) { const r = await api('/api/pbi/mappings?limit=50&q=' + enc(m.table_name)); m = r.find(x => x.mapping_id === m.mapping_id) || m; }
    $('dlgT').textContent = m.mapping_id ? `Mapping ${m.schema_name}.${m.table_name}` : 'Nuovo mapping';
    const v = (k, d) => esc(m[k] ?? d ?? '');
    $('dlgB').innerHTML = `<div class="form">
      <label>Database</label><input id="fDb" value="${v('database_name')}"><label>Schema</label><input id="fSc" value="${v('schema_name', 'dbo')}"><label>Tabella o vista</label><input id="fTb" value="${v('table_name')}">
      <label>Tipo</label><select id="fTy">${['AGENT_JOB', 'STORED_PROC', 'VIEW'].map(t => `<option ${m.job_type === t ? 'selected' : ''}>${t}</option>`).join('')}</select>
      <label>Job SQL Agent</label><input id="fJb" value="${v('job_name')}"><label>Schema procedura</label><input id="fPs" value="${v('proc_schema', 'dbo')}"><label>Procedura</label><input id="fPn" value="${v('proc_name')}">
      <label>Attivo</label><input type="checkbox" id="fAc" ${m.is_active === 0 ? '' : 'checked'} style="justify-self:start">
      <label>Retry automatico</label><input type="checkbox" id="fAr" ${m.auto_retry === 0 ? '' : 'checked'} style="justify-self:start">
      <label>Tentativi massimi</label><input id="fMr" type="number" min="1" max="20" value="${v('max_retries', 3)}"><label>Attesa base (s)</label><input id="fRd" type="number" min="0" value="${v('retry_delay_seconds', 60)}">
      <label>Fattore di backoff</label><input id="fBf" type="number" step="0.1" min="1" value="${v('backoff_factor', 2)}"><label>Avvisa dal tentativo</label><input id="fAa" type="number" min="1" value="${v('alert_after_attempt', 1)}">
      <label>Note</label><input id="fNo" value="${v('notes')}"></div>
      <div class="row" style="justify-content:flex-end;margin-top:14px"><span class="err" id="fErr"></span><button class="pri" id="fSave">Salva</button></div>`;
    $('dlg').showModal();
    $('fSave').onclick = async () => {
      try {
        await post('/api/pbi/mappings', {database_name: $('fDb').value.trim(), schema_name: $('fSc').value.trim(), table_name: $('fTb').value.trim(), job_type: $('fTy').value,
          job_name: $('fJb').value.trim(), proc_schema: $('fPs').value.trim(), proc_name: $('fPn').value.trim(), is_active: $('fAc').checked ? 1 : 0, notes: $('fNo').value,
          auto_retry: $('fAr').checked ? 1 : 0, max_retries: +$('fMr').value, retry_delay_seconds: +$('fRd').value, backoff_factor: +$('fBf').value, alert_after_attempt: +$('fAa').value});
        $('dlg').close(); toast('Mapping salvato'); after && after();
      } catch (e) { $('fErr').textContent = e.message; }
    };
  }

  // ---------- Discovery ----------
  let DISC = null;
  R.disc = async function (el) {
    el.innerHTML = head('Discovery SQL', 'Trova da solo quali procedure scrivono quali tabelle, quali job SQL Agent le eseguono e quali viste ne dipendono. I database sono analizzati in parallelo.') +
      `<div class="grid"><div class="card"><h3>Database <span class="row"><button class="ghost" id="dcAll">Tutti</button><button class="ghost" id="dcNone">Nessuno</button></span></h3><input type="search" id="dcF" placeholder="Filtra database…" style="width:100%;margin-bottom:8px"><div class="scroll s" id="dcDbs">${skel(5)}</div>
        <div class="row" style="margin-top:10px"><button class="pbi" id="dcGo">⌕ Scopri</button><span class="mut" id="dcSt"></span></div></div>
        <div class="card"><h3>Come funziona</h3><div class="mut">1. sys.sql_expression_dependencies: procedure → tabelle lette e scritte<br>2. testo delle procedure: <span class="mono">SELECT/INSERT … INTO</span> (anche cross-database)<br>3. viste → tabelle base (anche vista su vista)<br>4. passi T-SQL dei job: <span class="mono">EXEC procedura</span><br><br>Il risultato è tabella/vista → procedura → job, da importare nei mapping.</div></div>
        <div class="card wide" id="dcRes" hidden></div></div>`;
    let dbs = [];
    try { dbs = await api('/api/pbi/databases'); } catch (e) { $('dcDbs').innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
    const sel = new Set(JSON.parse(localStorage.getItem('qoaPbiDiscDbs') || '[]'));
    const draw = () => { const f = $('dcF').value.toLowerCase(); $('dcDbs').innerHTML = dbs.filter(d => !f || d.toLowerCase().includes(f)).map(d => `<label style="display:flex;gap:7px;padding:2px 0"><input type="checkbox" value="${esc(d)}" ${sel.has(d) ? 'checked' : ''}>${esc(d)}</label>`).join('');
      $('dcDbs').querySelectorAll('input').forEach(i => i.onchange = () => { i.checked ? sel.add(i.value) : sel.delete(i.value); $('dcSt').textContent = sel.size + ' selezionati'; }); $('dcSt').textContent = sel.size + ' selezionati'; };
    draw(); $('dcF').oninput = draw;
    $('dcAll').onclick = () => { dbs.forEach(d => sel.add(d)); draw(); }; $('dcNone').onclick = () => { sel.clear(); draw(); };
    $('dcGo').onclick = async () => {
      if (!sel.size) return toast('Scegli almeno un database', true);
      localStorage.setItem('qoaPbiDiscDbs', JSON.stringify([...sel]));
      $('dcGo').disabled = true;
      try { const {task: t} = await post('/api/pbi/discovery', {databases: [...sel]}); DISC = await task(t, p => { $('dcSt').textContent = '⏳ ' + (p || 'analisi…'); }); discRes(); }
      catch (e) { toast(e.message, true); } finally { $('dcGo').disabled = false; $('dcSt').textContent = sel.size + ' selezionati'; }
    };
    if (DISC) discRes();
  };
  function discRes() {
    const el = $('dcRes'); el.hidden = false;
    const nuovi = DISC.rows.filter(r => !r.exists).length;
    el.innerHTML = `<h3>Risultato: ${DISC.rows.length} mapping (${nuovi} nuovi) <span class="row"><input type="search" id="drQ" placeholder="Filtra…"><button class="ghost" id="drSel">Seleziona i nuovi</button><button class="pri" id="drImp">Importa selezionati</button></span></h3>
      ${DISC.error ? `<div class="info" style="color:var(--warn)">${esc(DISC.error)}</div>` : ''}<div class="mut" style="margin-bottom:6px">${DISC.procs} dipendenze procedura→tabella · ${DISC.views} vista→tabella · ${DISC.jobs} job→procedura</div>
      <div class="scroll"><table><thead><tr><th></th><th>Database</th><th>Tabella / vista</th><th>Procedura</th><th>Job</th><th></th></tr></thead><tbody id="drB"></tbody></table></div>`;
    const draw = () => { const q = $('drQ').value.toLowerCase();
      $('drB').innerHTML = DISC.rows.map((r, i) => (!q || JSON.stringify(r).toLowerCase().includes(q)) ? `<tr><td><input type="checkbox" data-i="${i}" ${r._sel ? 'checked' : ''}></td><td class="mut">${esc(r.database)}</td><td>${esc(r.schema)}.<b>${esc(r.table)}</b> <span class="pill">${esc(r.kind)}</span></td><td>${esc(r.proc || '—')}</td><td>${esc(r.job || '—')}</td><td>${r.exists ? '<span class="pill">già presente</span>' : '<span class="chip ok">nuovo</span>'}</td></tr>` : '').join('');
      $('drB').querySelectorAll('input').forEach(i => i.onchange = () => { DISC.rows[+i.dataset.i]._sel = i.checked; }); };
    draw(); $('drQ').oninput = draw;
    $('drSel').onclick = () => { DISC.rows.forEach(r => { r._sel = !r.exists; }); draw(); };
    $('drImp').onclick = async () => { const rows = DISC.rows.filter(r => r._sel); if (!rows.length) return toast('Nessuna riga selezionata', true);
      let ov = false;
      if (rows.some(r => r.exists)) {
        const c = await ask({title: 'Alcuni mapping esistono già', html: `${rows.filter(r => r.exists).length} delle ${rows.length} righe selezionate hanno già un mapping.`,
          choices: [{v: 'skip', label: 'Importa solo i nuovi', desc: 'i mapping esistenti restano come sono (consigliato se li hai corretti a mano)'}, {v: 'over', label: 'Sovrascrivi anche gli esistenti', desc: 'job e procedura presi dalla Discovery'}], ok: 'Importa'});
        if (c == null) return; ov = c === 'over';
      }
      const r = await post('/api/pbi/discovery/import', {rows, overwrite: ov}); toast(`${r.imported} mapping importati`); rows.forEach(x => { x.exists = true; x._sel = false; }); draw(); };
  }

  // ---------- Log ----------
  R.log = function (el) {
    el.innerHTML = head('Log Power BI', 'Controlli, refresh, avvii di job, retry e pipeline: chi, cosa e con che esito.', `<a class="pill" href="/api/pbi/logs.csv" id="lgCsv" style="text-decoration:none">⤓ Esporta CSV</a>`) +
      `<div class="filters"><input type="search" id="lgQ" placeholder="Parola chiave, job, dataset…" style="min-width:260px"><select id="lgS"><option value="">Tutti gli esiti</option><option value="ERROR">Errori</option><option value="WARN">Attenzione</option><option value="SUCCESS">Riusciti</option><option value="INFO">Info</option></select><span class="mut" id="lgN"></span></div>
      <div class="card" style="padding:0" id="lgB">${skel(8)}</div>`;
    let h;
    const load = async () => {
      const qs = `q=${enc($('lgQ').value)}&status=${enc($('lgS').value)}`;
      $('lgCsv').href = '/api/pbi/logs.csv?' + qs;
      const rows = await api('/api/pbi/logs?limit=1000&' + qs);
      $('lgN').textContent = rows.length + ' eventi'; $('lgB').innerHTML = logTable(rows, false);
    };
    $('lgQ').oninput = () => { clearTimeout(h); h = setTimeout(load, 250); }; $('lgS').onchange = load; load();
  };

  // ---------- Impostazioni ----------
  R.set = async function (el) {
    el.innerHTML = head('Impostazioni Power BI', 'Accesso a Power BI, frequenza dei controlli, orchestrazione, Report Server e import dal vecchio PBI Manager.') + `<div id="stB">${skel(10)}</div>`;
    let s, st;
    try { [s, st] = await Promise.all([api('/api/settings'), api('/api/pbi/status')]); } catch (e) { $('stB').innerHTML = `<div class="err">${esc(e.message)} (le impostazioni richiedono il ruolo amministratore)</div>`; return; }
    const g = s.groups.find(x => x.id === 'pbi'), vals = s.values, a = st.auth || {};
    const field = f => { const v = vals[f.key], id = 'k_' + f.key;
      let inp = f.type === 'bool' ? `<input type="checkbox" id="${id}" ${v ? 'checked' : ''} style="justify-self:start">` :
        f.type === 'choice' ? `<select id="${id}">${f.choices.map(c => `<option ${c === v ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>` :
        f.type === 'secret' ? `<input type="password" id="${id}" placeholder="${v && v.set ? '•••••• (impostato: lascia vuoto per non cambiarlo)' : 'non impostato'}" autocomplete="new-password">` :
        f.type === 'list' ? `<input id="${id}" value="${esc((v || []).join(', '))}">` : `<input id="${id}" ${f.type === 'int' ? 'type="number"' : ''} value="${esc(v ?? '')}">`;
      return `<label for="${id}" title="${esc(f.help || '')}">${esc(f.label)}</label><div>${inp}${f.help ? `<div class="mut" style="font-size:11px;margin-top:2px">${esc(f.help)}</div>` : ''}</div>`; };
    $('stB').innerHTML = `<div class="grid">
      <div class="card"><h3>Accesso a Power BI</h3><div class="row" style="margin-bottom:10px">${a.ok ? `<span class="chip ok">collegato</span> <b>${esc(a.account || '')}</b>` : `<span class="chip warn">non collegato</span> <span class="mut">${esc(a.why || '')}</span>`}</div>
        <div class="row">${(vals.pbi_auth_mode || 'delegated') === 'delegated' ? `<button class="pbi" id="stLogin">Accedi con Microsoft</button>${a.ok ? '<button class="ghost" id="stOut">Esci</button>' : ''}` : ''}<button class="ghost" id="stTest">Prova connessione</button></div>
        <div id="stCode" style="margin-top:12px"></div>
        <div class="info" style="margin-top:12px">Modalità <b>delegated</b>: il monitor usa il tuo account Microsoft. Serve un'app Entra ID «public client» (App registrations → Authentication → Allow public client flows; API permissions → Power BI Service → Delegated). Il token resta in <span class="mono">data\\pbi_msal_cache.json</span> sul server.<br>
        Modalità <b>service_principal</b>: app con secret, abilitata nel portale di amministrazione di Power BI.</div></div>
      <div class="card"><h3>Importa dal PBI Manager</h3><div class="mut" style="margin-bottom:8px">Copia dataset, dataset monitorati, tabelle collegate, mapping, retry policy, storico refresh e log da <span class="mono">orchestrator.db</span>. Dal file <span class="mono">.env</span> accanto legge solo <span class="mono">MONITORED_DATASETS</span>, nessuna password.</div>
        <div class="row"><input id="lgPath" placeholder="C:\\…\\PBI_Manager\\orchestrator.db" style="flex:1;min-width:240px"><button class="pri" id="lgImp">Importa</button></div><div id="lgOut" class="mut" style="margin-top:8px"></div></div>
      <div class="card wide"><h3>Parametri</h3><div class="form">${g.fields.map(field).join('')}</div><div class="row" style="justify-content:flex-end;margin-top:14px"><span class="err" id="stErr"></span><button class="pri" id="stSave">Salva impostazioni</button></div></div></div>`;
    let saveOnly = false;
    $('stSave').onclick = async () => {
      const body = {};
      g.fields.forEach(f => { const e = $('k_' + f.key); if (!e) return;
        if (f.type === 'bool') body[f.key] = e.checked; else if (f.type === 'secret') { if (e.value) body[f.key] = e.value; }
        else if (f.type === 'int') body[f.key] = +e.value; else body[f.key] = e.value; });
      try { const r = await api('/api/settings', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}); toast(r.changed && r.changed.length ? 'Salvato: ' + r.changed.join(', ') : 'Nessuna modifica'); await loadOverview(true); if (!saveOnly) R.set(el); }
      catch (e) { $('stErr').textContent = e.message; throw e; }
    };
    $('stTest').onclick = async () => { try { const r = await post('/api/pbi/auth/test'); $('stCode').innerHTML = r.ok ? `<div class="info" style="border-color:var(--ok)">✓ Connessione riuscita: ${r.workspaces} workspace visibili</div>` : `<div class="info" style="border-color:var(--crit);color:var(--crit)">✕ ${esc(r.error || 'errore')}</div>`; } catch (e) { toast(e.message, true); } };
    if ($('stOut')) $('stOut').onclick = async () => { await post('/api/pbi/auth/logout'); toast('Uscito'); await loadOverview(true); R.set(el); };
    if ($('stLogin')) $('stLogin').onclick = async () => {
      try { saveOnly = true; try { await $('stSave').onclick(); } finally { saveOnly = false; }      // salva prima i parametri modificati (Client ID, tenant...): serve per il login
        const r = await post('/api/pbi/auth/device');
        $('stCode').innerHTML = `<div class="mut">Apri <a href="${esc(r.verification_uri)}" target="_blank" rel="noopener">${esc(r.verification_uri)}</a> e inserisci il codice:</div><div class="row" style="margin-top:6px"><span class="code">${esc(r.user_code)}</span><button class="ghost" id="cpy">Copia</button></div><div class="mut" id="lgWait" style="margin-top:6px">In attesa che tu completi l'accesso…</div>`;
        $('cpy').onclick = () => navigator.clipboard && navigator.clipboard.writeText(r.user_code).then(() => toast('Codice copiato'));
        for (let i = 0; i < 180; i++) { await new Promise(x => setTimeout(x, 3000)); const s2 = await api('/api/pbi/status');
          if (s2.auth.ok) { toast('Accesso a Power BI riuscito: leggo lo stato dei refresh…'); post('/api/pbi/poll').catch(() => {}); await loadOverview(true); R.set(el); setTimeout(() => loadOverview(true).then(() => header()), 4000); return; }
          if (s2.auth.flow_error) { $('lgWait').innerHTML = `<span style="color:var(--crit)">${esc(s2.auth.flow_error)}</span>`; return; } }
      } catch (e) { toast(e.message, true); }
    };
    $('lgImp').onclick = async () => { try { const r = await post('/api/pbi/import-legacy', {path: $('lgPath').value});
      $('lgOut').innerHTML = `✓ Importati: ${r.datasets} dataset (${r.monitored} monitorati), ${r.mappings} mapping, ${r.policies} retry policy, ${r.tables} tabelle collegate, ${r.refreshes} refresh, ${r.logs} righe di log.`; await loadOverview(true); }
      catch (e) { $('lgOut').innerHTML = `<span style="color:var(--crit)">${esc(e.message)}</span>`; } };
  };

  // ---------- ricerca rapida (Ctrl+K) ----------
  let PAL = [], PALI = 0, palH;
  function palOpen() {
    $('palQ').value = ''; palDraw(); $('pal').showModal(); setTimeout(() => $('palQ').focus(), 20);
  }
  function palItems(q, jobs) {
    const L = q.toLowerCase(), out = [];
    VIEWS.forEach(([g, it]) => it.forEach(([id, l, ic]) => { if (!L || l.toLowerCase().includes(L)) out.push({ic, t: l, k: 'sezione', go: () => show(id)}); }));
    if (OV) OV.datasets.filter(d => !L || (d.dataset_name + ' ' + d.workspace_name).toLowerCase().includes(L)).slice(0, L ? 30 : 8)
      .forEach(d => out.push({ic: '▤', t: d.dataset_name, s: d.workspace_name, k: (ST[d.status] || ['', d.status])[1], go: () => openDs(d.dataset_id)}));
    (jobs || []).forEach(j => out.push({ic: '⚙', t: j, s: 'job SQL Agent: quali dataset ne dipendono', k: 'job', go: () => impact(j)}));
    [['Aggiorna ora lo stato dei refresh', () => $('pollBtn').click()], ['Cambia tema', () => $('themeBtn').click()], ['Vai al monitor SQL Server', () => { location = '/sql'; }],
      ['Esporta i dataset in CSV', () => { location = '/api/pbi/datasets.csv'; }]].forEach(([t, go]) => { if (!L || t.toLowerCase().includes(L)) out.push({ic: '›', t, k: 'azione', go}); });
    return out.slice(0, 60);
  }
  function palDraw(jobs) {
    const q = $('palQ').value.trim();
    PAL = palItems(q, jobs); PALI = 0;
    $('palL').innerHTML = PAL.map((x, i) => `<li role="option" data-i="${i}" class="${i ? '' : 'on'}"><span aria-hidden="true">${x.ic}</span><span>${esc(x.t)}${x.s ? ` <span class="mut" style="font-size:11.5px">· ${esc(x.s)}</span>` : ''}</span><small class="k">${esc(x.k)}</small></li>`).join('') ||
      '<li class="mut">Nessun risultato</li>';
    $('palL').querySelectorAll('li[data-i]').forEach(li => li.onclick = () => palGo(+li.dataset.i));
    clearTimeout(palH);
    if (!jobs && q.length >= 3) palH = setTimeout(async () => {
      try { const m = await api('/api/pbi/mappings?limit=40&q=' + enc(q)); const js = [...new Set(m.map(x => x.job_name).filter(j => j && j.toLowerCase().includes(q.toLowerCase())))].slice(0, 8);
        if (js.length && $('palQ').value.trim() === q) palDraw(js); } catch (e) {}
    }, 250);
  }
  function palGo(i) { const x = PAL[i]; if (!x) return; $('pal').close(); x.go(); }
  $('palQ').oninput = () => palDraw();
  $('palQ').onkeydown = e => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); PALI = Math.max(0, Math.min(PAL.length - 1, PALI + (e.key === 'ArrowDown' ? 1 : -1)));
      $('palL').querySelectorAll('li').forEach((li, i) => li.classList.toggle('on', i === PALI)); $('palL').children[PALI]?.scrollIntoView({block: 'nearest'}); }
    else if (e.key === 'Enter') { e.preventDefault(); palGo(PALI); }
  };
  $('pal').onclick = e => { if (e.target === $('pal')) $('pal').close(); };
  $('palBtn').onclick = palOpen;
  addEventListener('keydown', e => {      // Ctrl+K o «/» apre la ricerca rapida
    if (((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') || (e.key === '/' && !/input|textarea|select/i.test(document.activeElement.tagName) && !document.querySelector('dialog[open]'))) {
      e.preventDefault(); if (!$('pal').open) palOpen();
    }
  });

  // ---------- avvio ----------
  function theme() { let t = 'dark'; try { t = localStorage.getItem('qoaTheme') || 'dark'; } catch (e) {}
    $('themeBtn').textContent = {dark: '🌙', light: '☀', auto: '◐'}[t] || '🌙';
    document.documentElement.dataset.theme = t === 'auto' ? (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark') : t; }
  $('themeBtn').onclick = () => { let t = 'dark'; try { t = localStorage.getItem('qoaTheme') || 'dark'; } catch (e) {} t = {dark: 'light', light: 'auto', auto: 'dark'}[t]; try { localStorage.setItem('qoaTheme', t); } catch (e) {} theme(); };
  $('pollBtn').onclick = async () => { $('pollBtn').disabled = true; try { const {task: t} = await post('/api/pbi/poll'); await task(t); await loadOverview(true); R[CUR]($('main'), true); toast('Stato aggiornato'); } catch (e) { toast(e.message, true); } finally { $('pollBtn').disabled = false; } };
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  window.PBI = {show, close: closeDrawer, browse, pick, editMapping, openDs, dsFilter: s => { DSF.st = s; show('ds'); }};
  theme(); buildSide();
  api('/api/status').then(s => { $('verPill').textContent = 'v' + s.version + (s.demo ? ' · demo' : ''); }).catch(() => {});
  const start = (location.hash || '#home').slice(1);
  show(R[start] ? start : 'home');
  loadOverview(true).then(() => R[CUR]($('main')));
  timer = setInterval(tick, 20000);
})();
