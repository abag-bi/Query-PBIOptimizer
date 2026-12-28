/* QOA v7: viste nuove (timeline, blocchi, heatmap, flame graph, riepilogo, SLO, triage, playbook, calendario, confronto, deploy, costi, backup, viste, report, audit). */
(function () {
  'use strict';
  const DEFS = {};
  const V = (id, def) => { DEFS[id] = def; window.v7.view(id, def); };
  const C = {ok: '#3fb27f', warn: '#e0a526', crit: '#e5534b', acc: '#4f9cf9', pur: '#9b7cf6'};
  const DOW = ['Lun', 'Mar', 'Mer', 'Gio', 'Ven', 'Sab', 'Dom'];
  const hm = t => new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'});
  const dmy = t => new Date(t * 1000).toLocaleDateString('it-IT', {day: '2-digit', month: '2-digit'});
  const dur = s => { s = Math.max(0, s || 0); return s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1).replace('.', ',') + ' h'; };
  const post = async (u, b) => { const r = await fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})}); const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || r.status); return j; };
  const cap1 = x => x ? x.charAt(0).toUpperCase() + x.slice(1) : '';
  const head = (t, sub, extra) => `<div class="phead"><div class="pt"><h1>${t}</h1>${sub ? `<p>${cap1(sub)}</p>` : ''}</div><div class="pc">${extra || ''}</div></div>`;
  const askBtn = (q, txt) => `<button onclick="v7.ask(${esc(JSON.stringify(q)).replace(/'/g, '&#39;')})">${txt || '✦ Chiedi a Claude'}</button>`;
  const tag = (t, c) => `<span class="tag ${c || ''}">${esc(t)}</span>`;
  let last = {}; const CH = {};

  // =============================== TIMELINE ===============================
  const TL = {zoom: 1, hours: 12, end: null, cursor: null, data: null};
  V('tl', {
    explain: () => TL.data ? `Job, procedure e blocchi dalle ${hm(TL.data.t0)} alle ${hm(TL.data.t1)}. Il cursore a ${TL.cursor ? hm(TL.cursor) : '–'} mostra cosa girava in quel momento.` : '',
    ctx: () => TL.data ? `Timeline ${hm(TL.data.t0)}-${hm(TL.data.t1)}; job: ${TL.data.jobs.slice(0, 12).map(j => j.job + ' ' + hm(j.start) + '-' + hm(j.end) + (j.slow ? ' LENTO' : '')).join('; ')}; blocchi: ${TL.data.blocks.map(b => '#' + b.id + ' ' + hm(b.first_seen) + ' sessione ' + b.head_session).join('; ')}. Cursore: ${TL.cursor ? hm(TL.cursor) : ''}` : '',
    asks: ['Quali job si sovrappongono più spesso?', 'Cosa è successo attorno al cursore?', 'Perché i job sono lenti in questa fascia?'],
    async load(el) {
      if (!el.dataset.init) {
        el.dataset.init = 1;
        el.innerHTML = head('Timeline', 'job, procedure e blocchi · trascina il cursore per rivedere il passato',
          `<label>Intervallo <select id="tlH"><option value="2">2 ore</option><option value="6">6 ore</option><option value="12" selected>12 ore</option><option value="24">24 ore</option><option value="48">48 ore</option><option value="168">7 giorni</option></select></label>
           <button id="tlZm" title="Riduci">−</button><button id="tlZp" title="Ingrandisci">+</button><button id="tlNow">Fino a ora</button><button id="tlPrev">◀</button><button id="tlNext">▶</button>`) +
          '<section class="card"><div id="tlSvg" style="overflow:auto;max-height:72vh"></div><div id="tlSlider" style="margin-top:8px"></div></section><section class="grid2"><div class="card"><h2>Cosa girava al cursore</h2><div id="tlNowBox"></div></div><div class="card"><h2>Richieste in quel momento</h2><div id="tlReq" class="scroll"></div></div></section>';
        $('tlH').onchange = () => { TL.hours = +$('tlH').value; TL.cursor = null; this.fetch(); };
        $('tlZm').onclick = () => { TL.zoom = Math.max(.6, TL.zoom - .25); this.draw(); };
        $('tlZp').onclick = () => { TL.zoom = Math.min(4, TL.zoom + .25); this.draw(); };
        $('tlNow').onclick = () => { TL.end = null; TL.cursor = null; this.fetch(); };
        $('tlPrev').onclick = () => { TL.end = (TL.end || Date.now() / 1000) - TL.hours * 1800; TL.cursor = null; this.fetch(); };
        $('tlNext').onclick = () => { TL.end = Math.min(Date.now() / 1000, (TL.end || Date.now() / 1000) + TL.hours * 1800); TL.cursor = null; this.fetch(); };
      }
      await this.fetch();
    },
    async fetch() {
      const t1 = TL.end || Date.now() / 1000, t0 = t1 - TL.hours * 3600;
      TL.data = await get(`/api/v7/timeline?t0=${t0.toFixed(0)}&t1=${t1.toFixed(0)}`);
      if (!TL.cursor) TL.cursor = t1 - 60;
      this.draw();
    },
    lanes() {
      const d = TL.data, byJob = {};
      d.jobs.forEach(j => (byJob[j.job] = byJob[j.job] || []).push({a: j.start, b: j.end, col: j.failed ? C.crit : j.slow ? C.crit : j.running ? C.acc : C.ok, tip: `${j.job}: ${hm(j.start)}-${hm(j.end)} (${dur(j.duration_s)})${j.slow ? ' · più lungo del solito' : ''}${j.failed ? ' · fallito' : ''}`}));
      const lanes = Object.keys(byJob).sort((a, b) => byJob[a][0].a - byJob[b][0].a).map(n => ({name: n, kind: 'job', bars: byJob[n]}));
      const byP = {};
      d.procs.forEach(p => { const k = (p.db ? p.db + '.' : '') + p.obj; (byP[k] = byP[k] || []).push({a: p.start, b: p.end, col: C.pur, tip: `${k}: ${hm(p.start)}-${hm(p.end)} (sessione ${p.session_id})`}); });
      Object.keys(byP).slice(0, 14).forEach(k => lanes.push({name: k, kind: 'procedura', bars: byP[k]}));
      lanes.push({name: 'Blocchi', kind: 'eventi', bars: d.blocks.map(b => ({a: b.first_seen, b: Math.max(b.end, b.first_seen + 30), col: C.crit, tip: `Blocco #${b.id}: sessione ${b.head_session}, ${b.max_blocked} sessioni bloccate, fino a ${dur(b.max_wait_ms / 1000)}`, ev: b.id}))});
      return lanes;
    },
    draw() {
      const d = TL.data, lanes = this.lanes(), W = Math.max(900, ($('tlSvg').clientWidth || 1100) - 4), L = 220, RH = 26, H = 28 + lanes.length * RH;
      const x = t => L + (t - d.t0) / (d.t1 - d.t0) * (W - L - 10);
      let s = `<svg viewBox="0 0 ${W} ${H}" style="display:block;width:${Math.round(W * TL.zoom)}px;height:${Math.round(H * TL.zoom)}px" role="img" aria-label="Timeline">`;
      const step = TL.hours <= 6 ? 1800 : TL.hours <= 24 ? 3600 : TL.hours <= 48 ? 7200 : 43200;
      for (let t = Math.ceil(d.t0 / step) * step; t < d.t1; t += step) s += `<line x1="${x(t)}" x2="${x(t)}" y1="20" y2="${H}" stroke="var(--line)"/><text x="${x(t)}" y="14" font-size="10" fill="var(--mut)" text-anchor="middle">${TL.hours > 24 ? dmy(t) + ' ' : ''}${hm(t)}</text>`;
      d.incidents.forEach(i => { s += `<rect x="${x(Math.max(i.first_ts, d.t0))}" y="20" width="${Math.max(3, x(Math.min(i.last_ts, d.t1)) - x(Math.max(i.first_ts, d.t0)))}" height="${H - 20}" fill="${C.warn}" opacity=".10"><title>${esc(i.title)}</title></rect>`; });
      lanes.forEach((l, i) => {
        const y = 28 + i * RH;
        s += `<text x="4" y="${y + 15}" font-size="12" fill="var(--txt)">${esc(l.name.length > 32 ? l.name.slice(0, 31) + '…' : l.name)}</text><line x1="0" x2="${W}" y1="${y + RH - 1}" y2="${y + RH - 1}" stroke="var(--line)" opacity=".5"/>`;
        l.bars.forEach(b => { const x0 = x(Math.max(b.a, d.t0)), x1 = x(Math.min(b.b, d.t1)); s += `<rect x="${x0}" y="${y + 4}" width="${Math.max(3, x1 - x0)}" height="${RH - 8}" rx="3" fill="${b.col}" ${b.ev ? `style="cursor:pointer" onclick="v7views.openBlock(${b.ev})"` : ''}><title>${esc(b.tip)}</title></rect>`; });
      });
      s += `<line id="tlCur" x1="${x(TL.cursor)}" x2="${x(TL.cursor)}" y1="18" y2="${H}" stroke="var(--txt)" stroke-width="2"/></svg>`;
      $('tlSvg').innerHTML = s;
      $('tlSlider').innerHTML = `<label class="mut">Cursore: <b style="color:var(--txt);font-family:Consolas,monospace" id="tlTime">${dmy(TL.cursor)} ${hm(TL.cursor)}</b></label><input type="range" style="width:100%" min="${d.t0.toFixed(0)}" max="${d.t1.toFixed(0)}" step="60" value="${TL.cursor.toFixed(0)}" aria-label="Cursore temporale">`;
      $('tlSlider').querySelector('input').oninput = e => { TL.cursor = +e.target.value; this.cursor(lanes, x); };
      this.cursor(lanes, x);
    },
    cursor(lanes, x) {
      const d = TL.data, t = TL.cursor;
      const c = $('tlCur'); if (c) { c.setAttribute('x1', x(t)); c.setAttribute('x2', x(t)); }
      $('tlTime').textContent = dmy(t) + ' ' + hm(t);
      const on = []; lanes.forEach(l => l.bars.forEach(b => { if (b.a <= t && b.b >= t) on.push(`<div style="padding:5px 0;border-top:1px solid var(--line)"><span style="color:${b.col}">■</span> <b>${esc(l.name)}</b> <span class="mut">${esc(l.kind)} · ${hm(b.a)}-${hm(b.b)}</span></div>`); }));
      const m = d.cpu.reduce((p, r) => (!p || Math.abs(r.ts - t) < Math.abs(p.ts - t) ? r : p), null);
      $('tlNowBox').innerHTML = (m ? `<div class="mut">CPU ${fmtN(m.cpu)}% · sessioni bloccate ${fmtN(m.blocked)}</div>` : '') + (on.join('') || '<div class="empty">Nessun job o procedura in esecuzione.</div>');
      clearTimeout(TL.rq); TL.rq = setTimeout(async () => {
        try {
          const r = await get('/api/replay?ts=' + t.toFixed(0));
          const rows = (r.requests || []).slice(0, 12);
          $('tlReq').innerHTML = rows.length ? '<table class="tlreq"><tr><th>Sessione</th><th>Utente</th><th>Database</th><th>Attesa</th><th>Query</th></tr>' + rows.map(q => `<tr><td>${q.session_id}</td><td>${esc((q.login_name || '').split('\\').pop())}</td><td>${esc(q.db || '')}</td><td>${esc(q.wait_type || '–')}</td><td class="mono">${esc((q.stmt || q.obj || '').slice(0, 90))}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuna richiesta registrata.</div>';
        } catch (e) { $('tlReq').innerHTML = '<div class="empty">Nessun dato in quel momento (fuori dalla conservazione).</div>'; }
      }, 250);
    }
  });
  window.v7views = {openBlock(id) { BL.sel = id; showTab('bl'); }};

  // =============================== BLOCCHI (grafo) ===============================
  const BL = {sel: null, live: true, which: 'worst', events: [], chains: [], ev: null};
  V('bl', {
    explain: () => BL.chains.length && BL.live ? `Ora ci sono ${BL.chains.length} catene di blocco. Le frecce animate vanno da chi attende a chi blocca; il riquadro che pulsa è la testa della catena.` : 'Catena di blocco ricostruita dal monitor. Le frecce animate indicano chi attende chi.',
    ctx: () => { const ch = BL.live ? BL.chains : (BL.ev ? JSON.parse(JSON.stringify(BL.ev[BL.which === 'first' ? 'first_chain' : 'worst_chain'] || [])) : []); return 'Catene: ' + JSON.stringify(ch.map(c => flat(c.head))).slice(0, 1800); },
    asks: ['Perché la testa della catena tiene il lock così a lungo?', 'Conviene aspettare o killare la sessione di testa?', 'Trova blocchi simili già visti'],
    async load(el) {
      if (!el.dataset.init) {
        el.dataset.init = 1;
        el.innerHTML = head('Blocchi', 'grafo di chi blocca chi', '<span id="blBtns"></span>') + '<section class="grid2" style="grid-template-columns:minmax(260px,1fr) 3fr"><div class="card"><h2>Eventi</h2><div id="blList" class="scroll" style="max-height:600px"></div></div><div class="card"><h2 id="blTitle">Catena</h2><div id="blGraph" style="overflow:auto"></div><div id="blSide"></div></div></section>';
        el.addEventListener('click', e => { const b = e.target.closest('[data-ev]'); if (b) { BL.live = b.dataset.ev === 'live'; BL.sel = BL.live ? null : +b.dataset.ev; this.fetch(); } });
      }
      await this.fetch(); v7.timer(() => this.fetch(true), 5000);
    },
    async fetch() {
      const [live, evs] = await Promise.all([get('/api/live'), get('/api/blocking?minutes=10080')]);
      BL.chains = live.chains || []; BL.events = evs;
      if (BL.sel == null && !BL.chains.length && evs.length) { BL.sel = evs[0].id; BL.live = false; }
      if (BL.sel != null) BL.ev = await get('/api/blocking/' + BL.sel);
      this.list(); this.graph();
    },
    list() {
      $('blList').innerHTML = `<button data-ev="live" class="${BL.live ? 'on' : ''}" style="display:block;width:100%;text-align:left;margin-bottom:4px;min-height:34px">● In corso <b>${BL.chains.length}</b></button>` +
        (BL.events.length ? BL.events.slice(0, 60).map(e => `<button data-ev="${e.id}" class="${!BL.live && BL.sel === e.id ? 'on' : ''}" style="display:block;width:100%;text-align:left;margin-bottom:4px;min-height:34px">#${e.id} ${dmy(e.first_seen)} ${hm(e.first_seen)} · sid ${e.head_session} · ${e.max_blocked} bloccate ${e.resolved_at ? '' : '· <b style="color:var(--crit)">aperto</b>'}</button>`).join('') : '<div class="empty">Nessun blocco registrato.</div>');
    },
    graph() {
      const chains = BL.live ? BL.chains : (BL.ev ? (BL.which === 'first' ? BL.ev.first_chain : BL.ev.worst_chain) : []);
      $('blTitle').textContent = BL.live ? 'Catene in corso' : `Evento #${BL.sel} · ${BL.which === 'first' ? 'inizio' : 'momento peggiore'}`;
      $('blBtns').innerHTML = BL.live ? '' : `<button onclick="v7views.blWhich()">${BL.which === 'first' ? 'Mostra il momento peggiore' : 'Mostra l\'inizio'}</button>`;
      if (!chains.length) { $('blGraph').innerHTML = '<div class="empty">Nessun blocco in corso: il grafo compare appena ce n\'è uno.</div>'; $('blSide').innerHTML = ''; return; }
      const COLW = 230, ROWH = 86, nodes = [], edges = []; let row = 0;
      const place = (n, depth, parent) => { const me = {n, depth, row: 0}; nodes.push(me); if (parent) edges.push([parent, me]);
        if (!(n.children || []).length) { me.row = row++; } else { const kids = n.children.map(c => place(c, depth + 1, me)); me.row = (kids[0].row + kids[kids.length - 1].row) / 2; } return me; };
      chains.forEach(c => place(c.head, 0, null));
      const W = Math.max(...nodes.map(n => n.depth)) * COLW + 220, H = Math.max(1, row) * ROWH + 10;
      const pos = n => ({x: n.depth * COLW + 4, y: n.row * ROWH + 4});
      let svg = `<div style="position:relative;width:${W}px;height:${H}px"><svg width="${W}" height="${H}" style="position:absolute;inset:0">`;
      edges.forEach(([p, c]) => { const a = pos(p), b = pos(c); svg += `<path class="qflow" d="M${b.x},${b.y + 34} C${b.x - 40},${b.y + 34} ${a.x + 220 + 40},${a.y + 34} ${a.x + 220},${a.y + 34}" fill="none" stroke="${C.crit}" stroke-width="2"/>`; });
      svg += '</svg>';
      nodes.forEach(m => { const p = pos(m), n = m.n, headN = m.depth === 0;
        svg += `<div class="bn ${headN ? 'qpulse' : ''}" style="left:${p.x}px;top:${p.y}px;border-color:${headN ? C.crit : 'var(--line)'}" onclick="v7views.blNode(${n.session_id})"><div style="display:flex;justify-content:space-between"><b>sid ${n.session_id}</b><span style="color:${headN ? C.crit : C.warn};font-weight:700;font-size:11px">${headN ? 'BLOCCA' : 'ATTENDE'}</span></div>
          <div class="mono" style="font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(n.job_name || n.program_name || n.login_name || '')}</div>
          <div class="mut" style="font-size:11px">${esc(n.wait_type || n.status || '')} ${n.wait_time_ms ? dur(n.wait_time_ms / 1000) : ''} ${n.obj ? '· ' + esc(n.obj) : ''}</div></div>`; });
      svg += '</div>';
      $('blGraph').innerHTML = svg;
      BL.nodes = Object.fromEntries(nodes.map(m => [m.n.session_id, m.n]));
      const h = chains[0].head; this.node(h.session_id);
    },
    node(sid) {
      const n = (BL.nodes || {})[sid]; if (!n) return;
      const isHead = (BL.live ? BL.chains : (BL.ev ? (BL.which === 'first' ? BL.ev.first_chain : BL.ev.worst_chain) : [])).some(c => c.head.session_id === sid);
      $('blSide').innerHTML = `<div class="rec" style="margin-top:10px"><b>Sessione ${n.session_id}</b> ${isHead ? tag('testa', 'bad') : ''} <span class="mut">${esc(n.login_name || '')} · ${esc(n.host_name || '')} · ${esc(n.program_name || '')}</span>
        <div class="mut">db ${esc(n.db || '')} · attesa ${esc(n.wait_type || '-')} ${n.wait_time_ms ? dur(n.wait_time_ms / 1000) : ''} · in esecuzione da ${dur((n.elapsed_ms || 0) / 1000)}</div>
        <pre class="mono" style="margin:6px 0">${esc(n.stmt || '(testo non disponibile)')}</pre>
        <div class="btns" style="display:flex;gap:6px;flex-wrap:wrap">${!BL.live && BL.sel ? `<button onclick="v7views.blAnalyze(${BL.sel})">🧠 Analizza con Claude</button>` : askBtn(`Analizza il blocco in corso: la sessione ${n.session_id} (${n.job_name || n.program_name || n.login_name}) blocca altre sessioni. Perché tiene il lock e cosa conviene fare?`)}
        ${isHead && typeof killBtn === 'function' ? killBtn(n.session_id) : ''}</div>${BL.ev && BL.ev.analysis && !BL.live ? `<div class="rw" style="margin-top:8px"><b>Analisi salvata:</b> ${esc(BL.ev.analysis).replace(/\n/g, '<br>')}</div>` : ''}</div>`;
    },
    blWhich() { BL.which = BL.which === 'first' ? 'worst' : 'first'; DEFS.bl.graph(); },
    async blAnalyze(id) { try { await post('/api/analyze?kind=blocking&id=' + id); $('blSide').insertAdjacentHTML('beforeend', '<div class="mut">Claude sta analizzando: l\'analisi comparirà qui.</div>'); setTimeout(() => DEFS.bl.fetch(), 20000); } catch (e) { qoaAlert(e.message); } }
  });
  Object.assign(window.v7views, {blWhich: () => DEFS.bl.blWhich(), blNode: sid => DEFS.bl.node(sid), blAnalyze: id => DEFS.bl.blAnalyze(id)});
  function flat(n) { return {sid: n.session_id, who: n.job_name || n.program_name || n.login_name, wait: n.wait_type, wait_s: Math.round((n.wait_time_ms || 0) / 1000), obj: n.obj, kids: (n.children || []).map(flat)}; }

  // =============================== HEATMAP ===============================
  const HM = {data: null, days: 28};
  V('heat', {
    explain: () => { const a = HM.data && HM.data.cells.filter(c => c.anomaly); return HM.data ? (a.length ? `Fasce fuori dalla norma: ${a.slice(0, 4).map(c => DOW[c.dow] + ' ' + String(c.hour).padStart(2, '0') + ':00').join(', ')}.` : 'Nessuna fascia sopra la normalità appresa.') : ''; },
    ctx: () => HM.data ? 'CPU media per giorno e ora: ' + HM.data.cells.filter(c => c.avg > 50 || c.anomaly).slice(0, 25).map(c => `${DOW[c.dow]} ${c.hour}:00=${c.avg}%${c.anomaly ? '(anomalia, normale ' + c.p95 + ')' : ''}`).join('; ') : '',
    asks: ['Perché proprio quelle fasce sono più cariche?', 'Qual è l\'ora migliore per la manutenzione?', 'Mostrami le anomalie del mese'],
    async load(el) {
      if (!el.dataset.init) {
        el.dataset.init = 1;
        el.innerHTML = head('Heatmap e baseline', 'CPU media per giorno e ora · bordo arancio = oltre il tipico per quella fascia',
          `<label>Periodo <select id="hmD"><option value="7">7 giorni</option><option value="14">14 giorni</option><option value="28" selected>28 giorni</option><option value="60">60 giorni</option></select></label>`) +
          '<section class="card" style="overflow-x:auto"><div id="hmGrid" style="min-width:760px"></div><div id="hmNote" class="mut" style="margin-top:6px"></div></section><section class="card"><h2>Oggi contro la normalità <span class="mut" style="text-transform:none">fascia = intervallo atteso per giorno e ora</span></h2><div class="chart" style="height:220px"><canvas id="hmToday"></canvas></div></section>';
        $('hmD').onchange = () => { HM.days = +$('hmD').value; this.load(el); };
      }
      HM.data = await get('/api/v7/heatmap?days=' + HM.days);
      const g = {}; HM.data.cells.forEach(c => { g[c.dow + '_' + c.hour] = c; });
      let h = '<div style="display:flex;gap:3px;margin-left:44px;font-size:10px;color:var(--mut)">' + Array.from({length: 24}, (_, i) => `<span style="flex:1;text-align:center">${i % 3 === 0 ? String(i).padStart(2, '0') : ''}</span>`).join('') + '</div>';
      DOW.forEach((d, i) => { h += `<div style="display:flex;gap:3px;align-items:center;margin-top:3px"><span style="width:41px;font-size:12px;color:var(--mut)">${d}</span>` + Array.from({length: 24}, (_, k) => { const c = g[i + '_' + k]; const v = c ? c.avg : 0;
        return `<span title="${d} ${String(k).padStart(2, '0')}:00 · ${c ? 'CPU ' + c.avg + '% (picco ' + c.max + '%)' + (c.anomaly ? ' · oltre il tipico (' + c.p95 + '%)' : '') : 'nessun dato'}" style="flex:1;height:26px;border-radius:4px;background:${c ? `rgba(79,156,249,${(0.08 + v / 100 * 0.85).toFixed(2)})` : 'var(--bg)'};${c && c.anomaly ? 'box-shadow:inset 0 0 0 3px ' + C.warn : ''}"></span>`; }).join('') + '</div>'; });
      $('hmGrid').innerHTML = h;
      const span = HM.data.since ? Math.max(1, Math.round((Date.now() / 1000 - HM.data.since) / 86400)) : 0;
      $('hmNote').textContent = span < HM.days ? `La mappa si sta riempiendo: il monitor ha ${span} ${span === 1 ? 'giorno' : 'giorni'} di dati sui ${HM.days} del periodo scelto. Ogni giorno in più completa una riga; le caselle vuote non sono errori.` : '';
      const t1 = Date.now() / 1000, t0 = t1 - 86400;
      const [m, b] = await Promise.all([get(`/api/metrics?t0=${t0.toFixed(0)}&t1=${t1.toFixed(0)}`), get(`/api/baselines/band?metric=cpu_sql&t0=${t0.toFixed(0)}&t1=${t1.toFixed(0)}`).catch(() => [])]);
      if (HM.chart) HM.chart.destroy();
      const rows = Array.isArray(m) ? m : (m.metrics || []);
      HM.chart = new Chart($('hmToday'), {type: 'line', data: {datasets: qoaGaps([
        {label: 'atteso (alto)', data: b.map(p => ({x: p.ts * 1000, y: p.hi})), borderColor: 'transparent', backgroundColor: 'rgba(63,178,127,.18)', fill: '+1', pointRadius: 0, $ref: true},
        {label: 'atteso (basso)', data: b.map(p => ({x: p.ts * 1000, y: p.lo})), borderColor: 'transparent', pointRadius: 0, $ref: true},
        {label: 'CPU oggi', data: rows.filter((_, i) => i % Math.max(1, Math.floor(rows.length / 300)) === 0).map(r => ({x: r.ts * 1000, y: r.cpu_sql})), borderColor: C.acc, borderWidth: 1.6, pointRadius: 0}], 1000)},
        options: {animation: false, maintainAspectRatio: false, parsing: false, scales: {x: {type: 'linear', min: t0 * 1000, max: t1 * 1000, ticks: {callback: v => new Date(v).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'}), maxTicksLimit: 8}}, y: {min: 0, max: 100}}, plugins: {legend: {display: false}}}});
    }
  });

  // =============================== FLAME GRAPH (dentro Piani e indici) ===============================
  const FL = {sel: null};
  V('flame', {
    async load(main) {
      if ($('flameCard')) return;
      const sec = document.createElement('section'); sec.className = 'card'; sec.id = 'flameCard';
      sec.innerHTML = '<h2>Flame graph del piano <span class="mut" style="text-transform:none">larghezza = quota del costo stimato · clic su un blocco per il dettaglio</span></h2><div class="tools"><label>Job <select id="flJob"></select></label><label>Istruzione <select id="flStmt"></select></label></div><div id="flSvg" style="overflow-x:auto;margin-top:8px"></div><div id="flInfo"></div>';
      main.insertBefore(sec, main.children[1] || null);
      let jobs = []; try { jobs = ((await get('/api/jobanalysis/ranking?days=30')).jobs || []).map(j => j.job); } catch (e) {}
      $('flJob').innerHTML = '<option value="">scegli un job…</option>' + jobs.map(j => `<option>${esc(j)}</option>`).join('');
      $('flJob').onchange = async () => {
        $('flSvg').innerHTML = '<div class="empty">Carico i piani…</div>';
        const p = await get('/api/jobanalysis/plans?job=' + encodeURIComponent($('flJob').value));
        FL.items = []; (p.statements || []).forEach((s, i) => ((s.plan || {}).statements || []).forEach((q, k) => { if (q.tree) FL.items.push({label: `${s.obj || ''} · ${(s.stmt || q.text || '').slice(0, 60)}`, tree: q.tree}); }));
        $('flStmt').innerHTML = FL.items.map((x, i) => `<option value="${i}">${esc(x.label)}</option>`).join('');
        $('flStmt').onchange(); if (!FL.items.length) $('flSvg').innerHTML = '<div class="empty">Nessun piano con operatori disponibile per questo job (serve la cache dei piani sul server).</div>';
      };
      $('flStmt').onchange = () => { if (FL.items && FL.items[$('flStmt').value]) DEFS.flame.draw(FL.items[$('flStmt').value].tree); };
    },
    draw(tree) {
      const W = 1000, RH = 30, total = tree.cost || 1, rects = []; let maxd = 0;
      const walk = (n, x, w, d) => { maxd = Math.max(maxd, d); rects.push({n, x, w, d}); let cx = x; const kids = [...n.children].sort((a, b) => b.cost - a.cost); const sum = kids.reduce((s, k) => s + k.cost, 0) || 1; kids.forEach(k => { const kw = w * (k.cost / Math.max(sum, n.cost || sum)); walk(k, cx, kw, d + 1); cx += kw; }); };
      walk(tree, 0, W, 0);
      FL.rects = rects;
      let s = `<svg viewBox="0 0 ${W} ${(maxd + 1) * RH + 4}" style="display:block;width:100%;min-width:700px;height:auto">`;
      rects.forEach((r, i) => { const hot = r.n.own / total; const fill = r.n.warn ? C.warn : /Scan|Lookup/.test(r.n.op || '') ? '#c4553f' : `hsl(212,${45 + hot * 40}%,${40 - hot * 8}%)`;
        s += `<g style="cursor:pointer" onclick="v7views.flNode(${i})"><rect x="${r.x + 1}" y="${r.d * RH + 2}" width="${Math.max(1, r.w - 2)}" height="${RH - 3}" rx="3" fill="${fill}"><title>${esc(r.n.op)} · ${(100 * r.n.cost / total).toFixed(1)}% del costo</title></rect>${r.w > 60 ? `<text x="${r.x + 6}" y="${r.d * RH + 20}" font-size="11" fill="#fff">${esc((r.n.op || '').slice(0, Math.floor(r.w / 6.5)))}</text>` : ''}</g>`; });
      $('flSvg').innerHTML = s + '</svg>'; $('flInfo').innerHTML = '<div class="mut" style="margin-top:6px">Clic su un blocco per i dettagli. Arancio = avviso nel piano, rosso = scansione o lookup.</div>';
      this.node(rects.reduce((p, r) => (r.n.own > p.n.own ? r : p), rects[0]), total);
    },
    node(r, total) {
      const n = r.n, hints = {
        'Key Lookup': 'Per ogni riga torna alla tabella: valuta un indice con colonne incluse.', 'RID Lookup': 'Lookup su heap: valuta un indice con colonne incluse.',
        'Table Scan': 'Legge l\'intera tabella: manca un indice o il filtro non è sargable.', 'Clustered Index Scan': 'Legge tutto l\'indice: controlla filtri e stime.',
        'Sort': 'Ordinamento: se fa spill su tempdb serve più memoria o un indice già ordinato.', 'Hash Match': 'Join o aggregazione in memoria: stime di righe sbagliate possono sovradimensionarla.',
        'Nested Loops': 'Con molte righe esterne è lento: controlla le stime e l\'indice interno.'};
      const key = Object.keys(hints).find(k => (n.op || '').includes(k));
      $('flInfo').innerHTML = `<div class="rec ${n.warn ? 'warning' : ''}"><b>${esc(n.op)}</b> ${n.warn ? tag('avviso', 'warn') : ''} <span class="mut">${(100 * n.cost / total).toFixed(1)}% del costo · proprio ${(100 * n.own / total).toFixed(1)}% · ${fmtN(n.rows)} righe stimate ${n.object ? '· ' + esc(n.object) : ''}</span>${key ? `<div class="ra">➜ ${hints[key]}</div>` : ''}<div style="margin-top:6px">${askBtn(`Nel piano di esecuzione l'operatore ${n.op}${n.object ? ' su ' + n.object : ''} pesa il ${(100 * n.cost / total).toFixed(0)}% del costo. Cosa posso fare per ridurlo?`)}</div></div>`;
    }
  });
  window.v7views.flNode = i => { DEFS.flame.node(FL.rects[i], FL.rects[0].n.cost || 1); };

  // =============================== RIEPILOGO MATTUTINO ===============================
  const BR = {d: null, hours: 14};
  V('brief', {
    explain: () => BR.d ? BR.d.bullets.join(' ') : '', ctx: () => BR.d ? 'Riepilogo: ' + BR.d.bullets.join(' ') + ' KPI ' + JSON.stringify(BR.d.kpi) : '',
    asks: ['Scrivi il messaggio per Teams', 'Cosa devo controllare per prima cosa?', 'Confronta con la notte scorsa'],
    async load(el) {
      BR.d = await get('/api/v7/brief?hours=' + BR.hours); const d = BR.d, k = d.kpi;
      const t = (l, v, c) => `<div class="kpi ${c || ''}"><div class="l">${l}</div><div class="v">${v}</div></div>`;
      el.innerHTML = head('Riepilogo di stanotte', `dalle ${hm(d.since)} di ${dmy(d.since)} · generato dai dati, senza chiamare Claude`, `<label>Periodo <select id="brH"><option value="14">14 ore</option><option value="24">24 ore</option><option value="48">48 ore</option></select></label>`) +
        `<section class="kpis">${t('Job eseguiti', k.jobs)}${t('Job falliti', k.failed, k.failed ? 'warn' : '')}${t('Job lenti', k.late, k.late ? 'warn' : '')}${t('Blocchi', k.blocks, k.blocks ? 'crit' : '')}${t('Deadlock', k.deadlocks, k.deadlocks ? 'warn' : '')}${t('Anomalie', k.anomalies)}</section>
        <section class="card"><h2>In breve</h2><ul style="margin:0;padding-left:20px;line-height:1.7">${d.bullets.map(b => `<li>${esc(b)}</li>`).join('')}</ul></section>
        <section class="card"><h2>Obiettivi</h2>${d.slo.map(x => sloRow(x)).join('')}</section>
        <section class="card tools"><span style="flex:1">Invio a Teams, email o Slack secondo le impostazioni di notifica.</span><button id="brSend">Invia ora</button>${askBtn('Scrivi un commento breve al riepilogo di stanotte e dimmi cosa guardare per primo.', '✦ Commento di Claude')}<span id="brMsg"></span></section>`;
      $('brH').value = BR.hours; $('brH').onchange = () => { BR.hours = +$('brH').value; DEFS.brief.load(el); };
      $('brSend').onclick = async () => { try { const r = await post('/api/v7/brief/send?hours=' + BR.hours); const ch = Object.entries(r.channels || {}).filter(([, v]) => v).map(([k]) => k); $('brMsg').textContent = ch.length ? 'Inviato a: ' + ch.join(', ') : 'Nessun canale configurato (Impostazioni → Notifiche)'; } catch (e) { $('brMsg').textContent = e.message; } };
    }
  });
  const sloRow = (s, extra = '') => { const col = {ok: C.ok, risk: C.warn, miss: C.crit, nd: 'var(--mut)'}[s.state], w = s.target != null && s.value != null && s.type !== 'backup_full' && s.type !== 'deadlocks_per_day' ? Math.min(100, s.value) : (s.state === 'ok' ? 100 : 30);
    return `<div style="padding:8px 0;border-top:1px solid var(--line)"><div style="display:flex;justify-content:space-between;gap:8px"><b>${esc(s.name)}</b><span style="color:${col};font-weight:700;font-size:12px">${{ok: 'OK', risk: 'A RISCHIO', miss: 'MANCATO', nd: 'NESSUN DATO'}[s.state]}</span></div>
      <div style="height:8px;border-radius:4px;background:var(--bg);margin:4px 0"><div style="height:8px;border-radius:4px;width:${w}%;background:${col}"></div></div><div class="mut" style="font-size:12px">${esc(s.note || '')}</div>${extra}</div>`; };

  // =============================== SLO ===============================
  const SL = {d: null};
  V('slo', {
    explain: () => SL.d ? `${SL.d.items.filter(i => i.state === 'miss').length} obiettivi mancati, ${SL.d.items.filter(i => i.state === 'risk').length} a rischio.` : '',
    ctx: () => SL.d ? 'SLO: ' + SL.d.items.map(i => `${i.name}=${i.state} (${i.note})`).join('; ') : '',
    asks: ['Quali obiettivi conviene aggiungere?', 'Perché il margine dei job notturni cala?'],
    async load(el) {
      SL.d = await get('/api/v7/slo');
      el.innerHTML = head('Obiettivi di servizio', 'il semaforo dello stato di salute si basa su questi' + (SL.d.default ? ' · sono quelli predefiniti' : '')) +
        `<section class="card">${SL.d.items.map((s, i) => sloRow(s, `<button data-del="${i}" style="margin-top:6px">Rimuovi</button>`)).join('')}</section>
        <section class="card"><h2>Nuovo obiettivo</h2><div class="tools"><label>Tipo <select id="slT"><option value="job_end_by">Un job finisce entro un'ora</option><option value="job_success">Job riusciti (%)</option><option value="no_block_over">Nessun blocco lungo in orario d'ufficio</option><option value="backup_full">Backup full recente</option><option value="deadlocks_per_day">Deadlock al giorno</option></select></label>
        <input id="slN" placeholder="Nome" size="30"><input id="slJ" placeholder="Job (se serve)" size="22"><input id="slH" placeholder="Ora 06:00" size="8"><input id="slP" type="number" placeholder="Soglia" style="width:80px"><button id="slAdd">Aggiungi</button></div></section>`;
      const save = async items => { SL.d = await post('/api/v7/slo', {items}); DEFS.slo.load(el); };
      const cur = () => SL.d.items.map(({id, name, type, params}) => ({id, name, type, params}));
      el.querySelectorAll('[data-del]').forEach(b => b.onclick = () => { const a = cur(); a.splice(+b.dataset.del, 1); save(a); });
      $('slAdd').onclick = () => { const t = $('slT').value, p = {}; if (t === 'job_end_by') { p.job = $('slJ').value; p.time = $('slH').value || '06:00'; p.target = +$('slP').value || 95; } else if (t === 'job_success') p.target = +$('slP').value || 98; else if (t === 'deadlocks_per_day') p.max = +$('slP').value || 3; else if (t === 'backup_full') p.hours = +$('slP').value || 24;
        save(cur().concat([{id: 'u' + Date.now(), name: $('slN').value || $('slT').selectedOptions[0].text, type: t, params: p}])); };
    }
  });

  // =============================== TRIAGE ===============================
  const TR = {cases: []};
  V('triage', {
    explain: () => `${TR.cases.filter(c => c.triage === 'nuovo').length} casi nuovi, ${TR.cases.filter(c => c.triage === 'in_analisi').length} in analisi.`,
    ctx: () => 'Casi: ' + TR.cases.slice(0, 15).map(c => `#${c.id} ${c.triage} ${c.severity} ${c.title}`).join('; '),
    asks: ['Riassumi i casi nuovi', 'Cosa accomuna i casi aperti?'],
    async load(el) {
      TR.cases = await get('/api/v7/cases?days=30');
      const cols = [['nuovo', 'Nuovi'], ['in_analisi', 'In analisi'], ['risolto', 'Risolti'], ['ignorato', 'Ignorati']];
      el.innerHTML = head('Triage dei casi', 'trascina un caso da una colonna all\'altra') + '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px;align-items:start">' +
        cols.map(([k, n]) => { const L = TR.cases.filter(c => c.triage === k); return `<div class="card" data-col="${k}" style="min-height:140px"><h2>${n} <span>${L.length}</span></h2>${L.map(c => `<div class="rec ${c.severity}" draggable="true" data-id="${c.id}"><div style="display:flex;justify-content:space-between"><b>#${c.id}</b><span class="mut">${dmy(c.first_ts)} ${hm(c.first_ts)}</span></div><div>${esc(c.title)}</div>
          <div class="mut" style="font-size:11px">${c.seen_before ? 'già visto ' + c.seen_before + ' volte · ' : ''}${esc(c.assignee || 'non assegnato')}${c.ticket ? ' · ' + esc(c.ticket) : ''}</div>
          <div style="display:flex;gap:4px;margin-top:4px;flex-wrap:wrap"><button data-edit="${c.id}">Dettagli</button><button onclick="showTab('inc')">Apri</button></div></div>`).join('') || '<div class="empty">Vuoto</div>'}</div>`; }).join('') + '</div>';
      el.querySelectorAll('[draggable]').forEach(d => d.ondragstart = e => e.dataTransfer.setData('text/plain', d.dataset.id));
      el.querySelectorAll('[data-col]').forEach(c => { c.ondragover = e => e.preventDefault(); c.ondrop = async e => { e.preventDefault(); await post('/api/v7/cases/' + e.dataTransfer.getData('text/plain'), {triage: c.dataset.col}); DEFS.triage.load(el); }; });
      el.querySelectorAll('[data-edit]').forEach(b => b.onclick = () => { const c = TR.cases.find(x => x.id == b.dataset.edit);
        modal({title: c.title, sub: 'Caso #' + c.id, size: 's', body: (c.root_cause ? mui.note('<b>Causa probabile.</b> ' + esc(c.root_cause.replace(/^Probabile causa: /, ''))) : '') + `<div class="mform"><div class="two"><label>Assegnato a<input type="text" id="tcA" value="${esc(c.assignee || '')}"></label><label>Ticket<input type="text" id="tcT" value="${esc(c.ticket || '')}"></label></div><label>Note<textarea id="tcN" rows="4">${esc(c.triage_note || '')}</textarea></label></div>`,
          foot: '<span class="sp"></span><button onclick="dlg.close()">Annulla</button><button class="primary" id="tcS">Salva</button>'});
        $('tcS').onclick = async () => { await post('/api/v7/cases/' + c.id, {assignee: $('tcA').value, ticket: $('tcT').value, triage_note: $('tcN').value}); dlg.close(); DEFS.triage.load(el); }; });
    }
  });

  // =============================== PLAYBOOK ===============================
  const PB = {ev: null, step: 0, done: {}};
  V('play', {
    explain: () => PB.ev ? `Playbook per il blocco #${PB.ev.id}: segui i passi, ogni azione chiede conferma e finisce nel registro.` : 'Nessun blocco da gestire: il playbook parte da un blocco aperto o recente.',
    ctx: () => PB.ev ? `Playbook blocco #${PB.ev.id}, sessione di testa ${PB.ev.head_session}, passo ${PB.step + 1}` : '', asks: ['Conviene aspettare o killare la sessione di testa?'],
    async load(el) {
      const evs = await get('/api/blocking?minutes=10080');
      PB.ev = evs.find(e => !e.resolved_at) || evs[0] || null;
      if (!PB.ev) { el.innerHTML = head('Playbook · blocco su tabella') + '<div class="card"><div class="empty">Nessun blocco da gestire.</div></div>'; return; }
      const d = await get('/api/blocking/' + PB.ev.id), ch = (d.worst_chain || [])[0], hd = ch && ch.head;
      const steps = [
        ['Individua la testa della catena', hd ? `La sessione ${hd.session_id} (${hd.job_name || hd.program_name || hd.login_name}) blocca ${ch.blocked_count} sessioni.` : 'Testa non disponibile.', 'Vedi il grafo', () => { BL.sel = PB.ev.id; BL.live = false; showTab('bl'); }],
        ['Controlla la transazione', hd ? `In esecuzione da ${dur((hd.elapsed_ms || 0) / 1000)}${hd.obj ? ' su ' + hd.obj : ''}; attesa massima delle vittime ${dur((ch.max_wait_ms || 0) / 1000)}.` : '', 'Vedi la sessione', () => { if (hd && typeof killBtn !== 'undefined') { BL.sel = PB.ev.id; BL.live = false; showTab('bl'); } }],
        ['Chiedi a Claude cosa sta facendo', d.analysis ? 'Analisi già salvata: ' + (d.root_cause || d.analysis.slice(0, 140)) : 'Claude legge query, piano e wait e propone cosa fare. Parte solo se premi.', 'Analizza con Claude', async () => { await post('/api/analyze?kind=blocking&id=' + PB.ev.id); qoaAlert('Analisi avviata: ricarica tra qualche minuto.'); }],
        ['Decidi: aspettare o fermare', 'Il kill termina la sessione e fa rollback: la dashboard chiede conferma e mostra l\'impatto.', 'Apri la sessione di testa', () => { BL.sel = PB.ev.id; BL.live = false; showTab('bl'); }],
        ['Registra come è andata', 'Causa e azione vanno nell\'incidente e tra i casi simili.', 'Apri incidenti', () => showTab('inc')]];
      el.innerHTML = head(`Playbook · blocco #${PB.ev.id}`, PB.ev.resolved_at ? 'risolto' : 'in corso') + steps.map((s, i) => `<div class="card" style="display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap"><span style="width:32px;height:32px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:700;flex:none;background:${PB.done[i] ? C.ok : i === PB.step ? C.acc : 'var(--bg)'};color:#fff">${i + 1}</span><div style="flex:1 1 300px"><b>${s[0]}</b><div class="mut">${esc(s[1])}</div></div><button data-s="${i}">${s[2]}</button><button data-ok="${i}">Fatto</button></div>`).join('');
      el.querySelectorAll('[data-s]').forEach(b => b.onclick = () => steps[+b.dataset.s][3]());
      el.querySelectorAll('[data-ok]').forEach(b => b.onclick = () => { PB.done[+b.dataset.ok] = true; PB.step = +b.dataset.ok + 1; DEFS.play.load(el); });
    }
  });

  // =============================== CALENDARIO ===============================
  V('cal', {
    ctx: () => last.cal ? 'Coppie di job in conflitto: ' + last.cal.pairs.map(p => `${p.a}+${p.b} ${p.days} volte, ${p.avg_min} min${p.shared_tables.length ? ' stesse tabelle ' + p.shared_tables.join(',') : ''}`).join('; ') : '',
    explain: () => last.cal ? `${last.cal.pairs.filter(p => p.shared_tables.length).length} coppie di job si sovrappongono sulle stesse tabelle.` : '', asks: ['Proponi un calendario senza conflitti', 'Quali job possono spostarsi?'],
    async load(el) {
      const d = last.cal = await get('/api/v7/calendar?days=28'), g = {}; d.cells.forEach(c => { g[c.dow + '_' + c.hour] = c; });
      let h = '<div style="min-width:760px"><div style="display:flex;gap:3px;margin-left:44px;font-size:10px;color:var(--mut)">' + Array.from({length: 24}, (_, i) => `<span style="flex:1;text-align:center">${i % 3 === 0 ? String(i).padStart(2, '0') : ''}</span>`).join('') + '</div>';
      DOW.forEach((n, i) => { h += `<div style="display:flex;gap:3px;align-items:center;margin-top:3px"><span style="width:41px;font-size:12px;color:var(--mut)">${n}</span>` + Array.from({length: 24}, (_, k) => { const c = g[i + '_' + k]; const v = c ? c.avg : 0;
        return `<span title="${n} ${String(k).padStart(2, '0')}:00 · ${c ? v + ' job in media: ' + c.jobs.join(', ') : 'nessun job'}" style="flex:1;height:28px;border-radius:4px;background:${c ? `rgba(79,156,249,${Math.min(0.9, 0.2 + v * 0.22).toFixed(2)})` : 'var(--bg)'};${c && c.avg >= 2.5 ? 'box-shadow:inset 0 0 0 2px ' + C.crit : ''}"></span>`; }).join('') + '</div>'; });
      el.innerHTML = head('Calendario dei job', `settimana tipo dagli ultimi ${d.days} giorni`) + `<section class="card" style="overflow-x:auto">${h}</div><div class="mut" style="margin-top:6px">colore = job in media in esecuzione · bordo rosso = 3 o più insieme</div></section>
        <section class="card"><h2>Job che si sovrappongono</h2>${d.pairs.length ? '<table><tr><th>Job</th><th>Volte</th><th>Sovrapposizione media</th><th>Stesse tabelle</th></tr>' + d.pairs.map(p => `<tr><td>${esc(p.a)} + ${esc(p.b)}</td><td class="num">${p.days}</td><td class="num">${p.avg_min} min</td><td>${p.shared_tables.length ? tag(p.shared_tables.join(', '), 'bad') : '<span class="mut">–</span>'}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuna sovrapposizione ricorrente.</div>'}
        <div style="margin-top:8px">${askBtn('Guarda le sovrapposizioni tra i job e proponi un calendario migliore, usando il what-if sugli orari.', '✦ Chiedi un calendario migliore')} <button onclick="showTab('cap')">Simula uno spostamento</button></div></section>`;
    }
  });

  // =============================== CONFRONTO ===============================
  const DF = {d: null};
  V('diff', {
    explain: () => DF.d ? `${DF.d.diffs.length} differenze tra i due periodi.` : '', ctx: () => DF.d ? 'Differenze: ' + DF.d.diffs.slice(0, 15).map(x => `${x.type} ${x.what}: ${x.before}->${x.after}`).join('; ') + ` | CPU ${DF.d.a.cpu && DF.d.a.cpu.toFixed(0)} -> ${DF.d.b.cpu && DF.d.b.cpu.toFixed(0)}, blocchi ${DF.d.a.blocks} -> ${DF.d.b.blocks}` : '',
    asks: ['Qual è la causa più probabile?', 'Come torno alla situazione di prima?'],
    async load(el) {
      const now = Date.now() / 1000, day = 86400;
      const PRE = {yest: ['Oggi contro ieri (24 ore)', now - 2 * day, now - day, now - day, now], week: ['Ultimi 7 giorni contro i 7 precedenti', now - 14 * day, now - 7 * day, now - 7 * day, now], h6: ['Ultime 6 ore contro le 6 precedenti', now - 12 * 3600, now - 6 * 3600, now - 6 * 3600, now]};
      el.innerHTML = head('Cosa è cambiato', 'confronta due periodi e vedi le differenze che contano', `<label>Confronto <select id="dfP">${Object.entries(PRE).map(([k, v]) => `<option value="${k}">${v[0]}</option>`).join('')}</select></label>`) + '<div id="dfBody"></div>';
      const run = async () => { const p = PRE[$('dfP').value]; const d = DF.d = await get(`/api/v7/compare?a0=${p[1]}&a1=${p[2]}&b0=${p[3]}&b1=${p[4]}`);
        const k = (l, a, b, f) => `<div class="kpi"><div class="l">${l}</div><div class="v">${f(b)}</div><div class="mut">${a == null ? 'prima: nessun dato' : 'prima: ' + f(a)}</div></div>`; const n1 = x => x == null ? '–' : fmtN(x);
        $('dfBody').innerHTML = `<section class="kpis">${k('CPU media', d.a.cpu, d.b.cpu, x => n1(x) + '%')}${k('CPU picco', d.a.cpu_max, d.b.cpu_max, x => n1(x) + '%')}${k('Blocchi', d.a.blocks, d.b.blocks, n1)}${k('Deadlock', d.a.deadlocks, d.b.deadlocks, n1)}${k('Incidenti', d.a.incidents, d.b.incidents, n1)}</section>
          <section class="card"><h2>Differenze trovate</h2>${d.diffs.length ? '<table><tr><th>Tipo</th><th>Cosa</th><th>Prima</th><th>Dopo</th><th>Variazione</th></tr>' + d.diffs.map(x => `<tr><td>${esc(x.type)}</td><td>${esc(x.what)}</td><td class="num">${x.type === 'Durata job' ? dur(x.before) : fmtN(x.before)}</td><td class="num">${x.type === 'Durata job' ? dur(x.after) : fmtN(x.after)}</td><td class="num" style="color:${(x.change || 1) > 0 ? C.crit : C.ok}">${x.change == null ? '–' : (x.change > 0 ? '+' : '') + Math.round(x.change * 100) + '%'}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuna differenza rilevante.</div>'}<div style="margin-top:8px">${askBtn('Spiega le differenze tra i due periodi e dimmi la causa più probabile.', '✦ Spiega con Claude')}</div></section>`; };
      $('dfP').onchange = run; await run();
    }
  });

  // =============================== DEPLOY E MODIFICHE ===============================
  V('deploy', {
    ctx: () => last.ch ? 'Modifiche: ' + last.ch.slice(0, 10).map(c => `${dmy(c.ts)} ${c.kind} ${c.text}: ${c.verdict} (${c.detail})`).join('; ') : '', explain: () => last.ch ? `${last.ch.filter(c => c.verdict === 'peggiorato').length} modifiche su ${last.ch.length} hanno peggiorato le cose.` : '', asks: ['Annullo una delle modifiche che ha peggiorato?'],
    async load(el) {
      const ch = last.ch = await get('/api/v7/changes?days=21'), m = await get('/api/metrics?minutes=10080'); const rows = Array.isArray(m) ? m : (m.metrics || []);
      const pend = c => c.target && !c.done, col = v => v === 'peggiorato' ? C.crit : v === 'migliorato' ? C.ok : 'var(--mut)';
      el.innerHTML = head('Registro modifiche', 'segna cosa hai cambiato e QOA misura se è servito', '<button class="primary" id="dpNew">Segna una modifica</button>') +
        `<section class="card"><h2>Modifiche degli ultimi 21 giorni</h2>${ch.length ? '<table class="dptab"><tr><th>Quando</th><th>Cosa</th><th>Effetto</th></tr>' + ch.map(c => `<tr><td>${dmy(c.ts)} ${hm(c.ts)}</td>
          <td><b>${esc(c.text)}</b><div class="mut">${esc(window.fixKind(c.kind))}${c.target ? ' · misurata su ' + esc(c.target) : ' · misurata su tutto il server nelle 24 ore dopo'}</div></td>
          <td><b style="color:${col(c.verdict)}">${esc(c.verdict)}</b> <span class="mut">${esc(c.detail)}${pend(c) ? ' Fine della misura: ' + dmy(c.until) + '.' : ''}</span></td></tr>`).join('') + '</table>'
          : '<div class="estate"><b>Nessuna modifica segnata</b><p>Hai creato un indice, corretto una procedura o spostato un job? Premi «Segna una modifica»: QOA confronta i tempi prima e dopo e ti dice se è migliorato.</p></div>'}</section>
        <section class="card"><h2>CPU degli ultimi 7 giorni <span class="mut" style="text-transform:none">le righe viola sono le modifiche</span></h2><div class="chart" style="height:200px"><canvas id="dpC"></canvas></div></section>`;
      if (CH.dp) CH.dp.destroy();
      const t1 = Date.now(), t0 = t1 - 7 * 86400000;     // asse fisso: con pochi dati Chart.js inventava date lontane
      const sets = [{label: 'CPU', data: rows.filter((_, i) => i % Math.max(1, Math.floor(rows.length / 400)) === 0).map(r => ({x: r.ts * 1000, y: r.cpu_sql})), borderColor: C.acc, borderWidth: 1.4, pointRadius: 0}];
      const anns = {}; ch.forEach((c, i) => { anns['a' + i] = {type: 'line', xMin: c.ts * 1000, xMax: c.ts * 1000, borderColor: C.pur, borderWidth: 1.5}; });
      CH.dp = new Chart($('dpC'), {type: 'line', data: {datasets: qoaGaps(sets, 1000)}, options: {animation: false, maintainAspectRatio: false, parsing: false, scales: {x: {type: 'linear', min: t0, max: t1, ticks: {callback: v => dmy(v / 1000) + ' ' + hm(v / 1000), maxTicksLimit: 8}}, y: {min: 0, max: 100}}, plugins: {legend: {display: false}}},
        plugins: [{id: 'marks', afterDraw(c) { const x = c.scales.x; ch.forEach(a => { const px = x.getPixelForValue(a.ts * 1000); if (px >= x.left && px <= x.right) { c.ctx.save(); c.ctx.strokeStyle = C.pur; c.ctx.beginPath(); c.ctx.moveTo(px, c.chartArea.top); c.ctx.lineTo(px, c.chartArea.bottom); c.ctx.stroke(); c.ctx.restore(); } }); }}]});
      $('dpNew').onclick = () => fixDlg({}, () => DEFS.deploy.load(el));
    }
  });

  // =============================== COSTI ===============================
  const CO = {days: 7, by: 'program', d: null};
  V('cost', {
    ctx: () => CO.d ? 'Consumo CPU: ' + CO.d.rows.slice(0, 10).map(r => `${r.who} ${r.cpu_h}h ${r.share}% trend ${r.trend}`).join('; ') : '', explain: () => CO.d && CO.d.rows[0] ? `${CO.d.rows[0].who} consuma il ${CO.d.rows[0].share}% della CPU.` : '', asks: ['Cosa fa di diverso l\'applicazione con la crescita maggiore?'],
    async load(el) {
      const d = CO.d = await get(`/api/v7/costs?days=${CO.days}&by=${CO.by}`);
      el.innerHTML = head('Costo per applicazione e utente', 'CPU e letture dal campionamento delle richieste', `<label>Per <select id="coB"><option value="program">applicazione / job</option><option value="user">utente</option><option value="db">database</option></select></label><label>Periodo <select id="coD"><option value="1">24 ore</option><option value="3">3 giorni</option><option value="7">7 giorni</option></select></label>`) +
        `<section class="card">${d.rows.length ? '<table><tr><th>Chi</th><th>CPU (ore)</th><th>Letture</th><th>Quota CPU</th><th>Tendenza</th></tr>' + d.rows.map(r => `<tr><td>${esc(r.who)}</td><td class="num">${r.cpu_h}</td><td class="num">${fmtN(r.reads)}</td><td><span class="share" style="width:${Math.min(160, r.share * 1.6)}px"></span> ${r.share}%</td><td class="num" style="color:${r.trend > 0.2 ? C.crit : 'inherit'}">${r.trend == null ? '–' : (r.trend > 0 ? '+' : '') + Math.round(r.trend * 100) + '%'}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessun dato ancora.</div>'}</section>`;
      $('coB').value = CO.by; $('coD').value = CO.days; $('coB').onchange = $('coD').onchange = () => { CO.by = $('coB').value; CO.days = +$('coD').value; DEFS.cost.load(el); };
    }
  });

  // =============================== BACKUP E MANUTENZIONE ===============================
  V('backup', {
    ctx: () => last.mt ? 'Manutenzione: ' + JSON.stringify(last.mt).slice(0, 1500) : '', explain: () => last.mt && last.mt.ts ? 'Controllo ogni 6 ore: backup, statistiche obsolete e indici mancanti.' : '', asks: ['Scrivi lo script di backup per il database senza full'],
    async load(el) {
      const m = last.mt = await get('/api/maintenance'), res = await get('/api/resources').catch(() => ({}));
      if (!m.ts) { el.innerHTML = head('Backup e manutenzione') + '<div class="card"><div class="empty">Primo controllo in arrivo (alcuni minuti dall\'avvio, poi ogni 6 ore).</div></div>'; return; }
      const old = d => d ? Math.floor((Date.now() - new Date(d.replace(' ', 'T'))) / 86400000) + ' g fa' : '<b style="color:var(--crit)">mai</b>';
      el.innerHTML = head('Backup e manutenzione', 'controllo del ' + fmtDT(m.ts)) + `<section class="card"><h2>Backup</h2><table><tr><th>Database</th><th>Recovery</th><th>Ultimo full</th><th>Ultimo log</th><th>Query Store</th></tr>${(m.databases || []).map(d => `<tr><td>${esc(d.db)}</td><td>${esc(d.recovery)}</td><td>${old(d.last_full)}</td><td>${d.recovery === 'FULL' ? old(d.last_log) : '–'}</td><td>${d.query_store ? '✔' : '–'}</td></tr>`).join('')}</table></section>
        <section class="grid2"><div class="card"><h2>Statistiche obsolete</h2>${(m.stale_stats || []).length ? '<table><tr><th>Tabella</th><th>Righe</th><th>Modifiche</th><th>Agg.</th></tr>' + m.stale_stats.slice(0, 10).map(x => `<tr><td>${esc(x.db)}.${esc(x.tbl)}</td><td class="num">${fmtN(x.rows)}</td><td class="num">${fmtN(x.mods)}</td><td>${esc(x.last_updated || 'mai')}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuna ✔</div>'}</div>
        <div class="card"><h2>Indici mancanti (dal server)</h2>${(m.missing_indexes || []).length ? '<table><tr><th>Tabella</th><th>Colonne</th><th>Impatto</th></tr>' + m.missing_indexes.slice(0, 8).map(x => `<tr><td>${esc(x.tbl)}</td><td class="mono">${esc(x.equality_columns || x.inequality_columns || '')}</td><td class="num">${(x.impact_pct || 0).toFixed(0)}%</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuno</div>'}</div></section>
        <section class="card"><h2>Log transazioni</h2>${((res.log_pct || []).slice(0, 6)).map(x => `<div style="display:grid;grid-template-columns:160px 1fr 50px;gap:8px;align-items:center"><span>${esc(x.db)}</span><span style="height:8px;border-radius:4px;background:var(--bg)"><span style="display:block;height:8px;border-radius:4px;width:${Math.min(100, x.pct_log_used)}%;background:${x.pct_log_used >= 85 ? C.crit : x.pct_log_used >= 70 ? C.warn : C.ok}"></span></span><span>${x.pct_log_used}%</span></div>`).join('') || '<div class="empty">–</div>'}</section>`;
    }
  });

  // =============================== SERVER (rimane la scheda classica) / VISTE SALVATE ===============================
  V('views', {
    explain: () => 'Salva schermata, intervallo e livelli e condividi il link con i colleghi.', asks: [],
    async load(el) {
      const list = await get('/api/v7/views');
      el.innerHTML = head('Viste salvate', 'schermata, intervallo e livelli in un link') + `<section class="card"><div class="tools"><input id="vwN" placeholder="Nome della vista (es. Notte ETL)" size="34"><button id="vwS">Salva la schermata attuale</button></div></section>
        <section class="grid2">${list.map((v, i) => `<div class="card"><b>${esc(v.name)}</b><div class="mut">${esc(v.tab)} · ${new Date(v.ts * 1000).toLocaleDateString('it-IT')}</div><div style="margin-top:6px;display:flex;gap:6px"><button data-o="${i}">Apri</button><button data-c="${i}">Copia link</button><button data-d="${i}">Elimina</button></div></div>`).join('') || '<div class="card estate"><b>Nessuna vista salvata</b><p>Dal Tempo reale scegli grafici, periodo e livelli, poi «Opzioni grafici» → «Salva come vista». Le ritrovi qui e nella ricerca Ctrl K.</p><button onclick="showTab(\'rt\')">Vai al Tempo reale</button></div>'}</section>`;
      $('vwS').onclick = async () => { const n = $('vwN').value.trim(); if (!n) return; const prev = window.__v7prev || {tab: 'rt', hash: '#tempo-reale'}; await post('/api/v7/views', {name: n, tab: prev.tab, hash: prev.hash + (window.ZOOM ? '' : '')}); DEFS.views.load(el); };
      el.querySelectorAll('[data-o]').forEach(b => b.onclick = () => { const v = list[+b.dataset.o]; location.hash = v.hash; v7.route(); });
      el.querySelectorAll('[data-c]').forEach(b => b.onclick = () => { const v = list[+b.dataset.c]; const u = location.origin + location.pathname + v.hash; (navigator.clipboard ? navigator.clipboard.writeText(u) : Promise.reject()).then(() => { b.textContent = '✔ copiato'; }, () => qoaPrompt('Copia il link:', u, {readonly: true})); });
      el.querySelectorAll('[data-d]').forEach(b => b.onclick = async () => { await post('/api/v7/views', {name: list[+b.dataset.d].name, delete: true}); DEFS.views.load(el); });
    }
  });

  // =============================== REPORT ===============================
  V('report', {
    explain: () => 'Anteprima del report: stampalo in PDF o scaricalo in Markdown.', ctx: () => '', asks: ['Scrivi il commento al report della settimana'],
    async load(el) {
      const [b, s, inc, rec] = await Promise.all([get('/api/v7/brief?hours=168'), get('/api/v7/slo'), get('/api/incidents?days=7'), get('/api/jobanalysis/recommendations?days=30').catch(() => ({items: []}))]);
      el.innerHTML = head('Report e presentazione', 'ultimi 7 giorni', '<span class="noprint"><button onclick="window.print()">Stampa / PDF</button> <button onclick="location=\'/api/export/report?hours=168\'">Scarica Markdown</button> <button onclick="v7.sala(true)">Modalità presentazione</button></span>') +
        `<section class="card" id="rpDoc"><h2>AMLSQLBI · report settimanale</h2><div class="kpis"><div class="kpi"><div class="l">Incidenti</div><div class="v">${inc.length}</div></div><div class="kpi"><div class="l">Blocchi</div><div class="v">${b.kpi.blocks}</div></div><div class="kpi"><div class="l">Job falliti</div><div class="v">${b.kpi.failed}</div></div><div class="kpi"><div class="l">Obiettivi rispettati</div><div class="v">${s.items.filter(i => i.state === 'ok').length}/${s.items.length}</div></div></div>
        <h2 style="margin-top:14px">In breve</h2><ul>${b.bullets.map(x => `<li>${esc(x)}</li>`).join('')}</ul><h2>Obiettivi</h2>${s.items.map(x => sloRow(x)).join('')}<h2 style="margin-top:14px">Incidenti</h2>${inc.length ? '<table><tr><th>Quando</th><th>Gravità</th><th>Titolo</th><th>Esito</th></tr>' + inc.slice(0, 15).map(i => `<tr><td>${fmtDT(i.first_ts)}</td><td>${esc(window.sevL ? sevL(i.severity) : i.severity)}</td><td>${esc(i.title)}</td><td>${esc(i.outcome || i.status)}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuno.</div>'}
        <h2 style="margin-top:14px">Proposte di miglioramento</h2>${(rec.items || []).slice(0, 6).map(r => recHtml(r, true)).join('') || '<div class="empty">Nessuna.</div>'}</section>`;
    }
  });

  // =============================== AUDIT DI CLAUDE ===============================
  V('audit', {
    explain: () => 'Qui vedi ogni analisi avviata e ogni domanda fatta a Claude. Nulla parte senza una tua richiesta.', ctx: () => '', asks: [],
    async load(el) {
      const d = await get('/api/v7/audit/claude'), st = d.backend;
      el.innerHTML = head('Audit di Claude', 'tutto ciò che Claude ha letto, proposto o eseguito con la tua utenza') + `<section class="card"><div class="tools"><span>Backend: <b style="color:var(--txt)">${esc(st.backend || 'non disponibile')}</b></span><span>${esc(st.detail || '')}</span><span>Analisi automatica: <b style="color:var(--txt)">${st.auto ? 'attiva' : 'spenta'}</b></span></div></section>
        <section class="card"><h2>Registro</h2>${d.rows.length ? '<table><tr><th>Quando</th><th>Chi</th><th>Azione</th><th>Dettaglio</th></tr>' + d.rows.map(r => `<tr><td>${fmtDT(r.ts)}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td><td class="mono">${esc(String(r.detail || '').slice(0, 160))}</td></tr>`).join('') + '</table>' : '<div class="estate"><b>Nessuna richiesta a Claude finora</b><p>Le domande fatte dal pannello Claude e le analisi che avvii compaiono qui, con chi le ha chieste e cosa Claude ha letto.</p><button onclick="v7.claude(true)">Apri il pannello Claude</button></div>'}</section>
        <section class="card"><h2>Richieste in coda o recenti</h2>${(st.jobs || []).length ? '<table><tr><th>Cosa</th><th>Stato</th><th>Origine</th></tr>' + st.jobs.map(j => `<tr><td>${esc(j.key)}</td><td>${esc(j.status)}</td><td>${esc(j.source)}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessuna.</div>'}</section>
        <section class="card mut">Claude non viene mai chiamato dal monitor in automatico (salvo l'analisi automatica, spenta di default). I kill richiedono la tua conferma esplicita.</section>`;
    }
  });

  window.v7.route();
})();
