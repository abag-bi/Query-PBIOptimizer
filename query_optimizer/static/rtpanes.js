/* v9.7: le tre schede sotto i grafici del Tempo reale (Adesso, Nel periodo, Problemi e storico).
   Regole comuni: ogni riquadro ha un titolo in chiaro; quelli senza niente da mostrare spariscono e diventano una riga «tutto a posto»;
   i numeri sono già tradotti (durate, milioni) e le attese spiegate a parole.
   Caricato prima dello script di index.html: $, esc, get, fmt*, LASTREQS, SORT... si usano solo quando le funzioni vengono chiamate. */
(function () {
  const dur = ms => { const s = Math.max(0, (ms || 0) / 1000); return s < 1 ? '< 1 s' : s < 60 ? Math.round(s) + ' s' : s < 3600 ? Math.floor(s / 60) + ' min' + (s < 600 && Math.round(s % 60) ? ' ' + Math.round(s % 60) + ' s' : '') : Math.floor(s / 3600) + ' h ' + Math.round(s % 3600 / 60) + ' min'; };
  const big = n => n == null ? '–' : n >= 1e9 ? (n / 1e9).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' mld' : n >= 1e6 ? (n / 1e6).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' mln' : Number(n).toLocaleString('it-IT', {maximumFractionDigits: 1});
  const WAITS = [[/^LCK_/, 'aspetta che un\'altra sessione liberi una tabella o delle righe'], [/^PAGEIOLATCH/, 'aspetta la lettura dei dati dal disco'], [/^(CXPACKET|CXCONSUMER|CXSYNC)/, 'i thread paralleli si aspettano tra loro: normale nelle query grandi'],
    [/^ASYNC_NETWORK_IO/, 'aspetta che il programma client legga i risultati'], [/^(WRITELOG|LOGBUFFER)/, 'aspetta la scrittura del log delle transazioni'], [/^RESOURCE_SEMAPHORE/, 'aspetta memoria per partire'],
    [/^SOS_SCHEDULER_YIELD/, 'aspetta il turno sulla CPU'], [/^PAGELATCH/, 'aspetta una pagina in memoria usata da altri'], [/^(OLEDB|PREEMPTIVE)/, 'aspetta un server collegato o il sistema operativo'], [/^WAITFOR/, 'è ferma per scelta (WAITFOR)'], [/^THREADPOOL/, 'aspetta un thread libero']];
  const waitText = w => (WAITS.find(([r]) => r.test(w || '')) || [0, ''])[1];
  window.qoaFmt = {dur, big, waitText};

  const REUSE = {ACTIVE_TRANSACTION: 'una transazione aperta impedisce di svuotarlo', LOG_BACKUP: 'per svuotarlo serve un backup del log', REPLICATION: 'la replica non ha ancora letto tutto',
    AVAILABILITY_REPLICA: 'una replica è in ritardo', ACTIVE_BACKUP_OR_RESTORE: 'c\'è un backup o un ripristino in corso', CHECKPOINT: 'si svuota al prossimo checkpoint'};
  const chip = (t, c, title) => `<span class="mchip ${c || ''}"${title ? ` title="${esc(title)}"` : ''}>${esc(t)}</span>`;
  const meter = (p, c, label) => `<span class="rmet ${c || ''}"><i><b style="width:${Math.max(0, Math.min(100, p))}%"></b></i><span>${label != null ? label : Math.round(p) + '%'}</span></span>`;
  const one = (s, n) => esc((s || '').replace(/\s+/g, ' ').trim().slice(0, n || 220));
  const js = v => esc(JSON.stringify(v)).replace(/'/g, '&#39;');
  const jobLink = j => `<button class="rl" onclick="openJobAnalysis(${js(j)})" title="Apri in Analisi job">${esc(j)}</button>`;
  const table = (cols, rows, cls) => `<table class="rtab ${cls || ''}"><thead><tr>${cols.map(c => Array.isArray(c) ? `<th class="${c[1]}">${c[0]}</th>` : `<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>`;
  const none = t => `<div class="empty">${t}</div>`;
  const hhmm = t => new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'});
  // «oggi 09:15», «ieri 08:00», «18 dic 12:00»
  function when(t) {
    const d = new Date(t * 1000), day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(), n = Math.round((day(new Date()) - day(d)) / 864e5);
    return (n === 0 ? 'oggi' : n === 1 ? 'ieri' : d.toLocaleDateString('it-IT', {day: 'numeric', month: 'short', ...(d.getFullYear() !== new Date().getFullYear() ? {year: 'numeric'} : {})})) + ' ' + hhmm(t);
  }
  const parse = s => s ? new Date(String(s).replace(' ', 'T')).getTime() / 1000 : null;

  // scrive solo se qualcosa è cambiato e lascia aperti i dettagli che l'utente ha aperto: l'aggiornamento automatico non disturba chi legge
  const last = {};
  function put(id, html) {
    const el = $(id); if (!el || last[id] === html) return;
    const open = new Set([...el.querySelectorAll('details[open][data-k]')].map(x => x.dataset.k));
    const act = document.activeElement, fk = act && el.contains(act) ? act.dataset.f : null, sc = el.scrollTop;
    last[id] = html; el.innerHTML = html; el.scrollTop = sc;
    el.querySelectorAll('details[data-k]').forEach(x => { if (open.has(x.dataset.k)) x.open = true; });
    if (fk) { const b = [...el.querySelectorAll('[data-f]')].find(x => x.dataset.f === fk); b && b.focus({preventScroll: true}); }
  }
  const show = (id, on) => { const e = $(id); if (e) e.hidden = !on; };
  const quiet = (id, l) => put(id, l.filter(Boolean).length ? `<span class="okd" aria-hidden="true">✓</span>${l.filter(Boolean).join(' ')}` : '');

  // ================================================================= ADESSO
  const N = {};
  function nowState() {
    show('sBlk', (N.chains || []).length > 0); show('sReq', LASTREQS.length > 0); show('sRun', (N.run || []).length > 0); show('sFail', (N.fails || []).length > 0);
    quiet('nowOk', [N.chains && !N.chains.length && 'Nessun blocco.', N.chains && !LASTREQS.length && 'Nessuna query in corso.', N.run && !N.run.length && 'Nessun job in esecuzione.', N.fails && !N.fails.length && 'Nessun job fallito.']);
    const b = $('tabNow'); if (b) b.innerHTML = (N.chains || []).length ? `<small class="bad" title="blocchi in corso">${N.chains.length}</small>` : '';
  }

  // chi blocca chi: usato qui e nella finestra di un blocco
  window.nodeHtml = function (n, head) {
    const who = n.job_name || n.obj || n.program_name || n.login_name || 'Sessione ' + n.session_id;
    return `<div class="n ${head ? 'h' : ''}"><div class="rbn"><button class="rl" data-f="blk${n.session_id}" onclick="sessionDetail(${n.session_id})">${esc(who)}</button>
      ${head ? chip('Causa il blocco', 'bad') : n.wait_type ? chip('Ferma da ' + dur(n.wait_time_ms), 'warn') : ''}${n.idle_blocker ? chip(n.open_transaction_count === 1 ? 'Inattiva con una transazione aperta' : `Inattiva con ${n.open_transaction_count} transazioni aperte`, 'bad') : ''}
      <span class="sp"></span>${killBtn(n.session_id)}</div>
      <div class="mut">${['Sessione ' + n.session_id, n.login_name, n.db, n.command, n.status].filter(Boolean).map(esc).join(' · ')}</div>
      ${n.wait_type ? `<div class="mut">${esc(n.wait_type)}${waitText(n.wait_type) ? ': ' + esc(waitText(n.wait_type)) : ''}${n.wait_resource ? ' · ' + esc(n.wait_resource) : ''}</div>` : ''}
      ${n.stmt ? `<div class="mono mut">${one(n.stmt)}</div>` : ''}${(n.children || []).map(c => nodeHtml(c, false)).join('')}</div>`;
  };
  window.renderChains = function (ch) {
    N.chains = ch;
    put('chains', ch.map(c => `<div class="rchain"><p><b>${esc(c.head.job_name || c.head.obj || c.head.program_name || c.head.login_name || 'Sessione ' + c.head.session_id)}</b> tiene ferm${c.blocked_count === 1 ? 'a una sessione' : 'e ' + c.blocked_count + ' sessioni'}, la più lunga da <b>${dur(c.max_wait_ms)}</b>.</p><div class="tree">${nodeHtml(c.head, true)}</div></div>`).join(''));
    nowState();
  };

  const RCOLS = [['job_name', 'Query'], ['login_name', 'Utente'], ['db', 'Database'], ['total_elapsed_time', 'In corso da', 'num'], ['cpu_time', 'Tempo di CPU', 'num'], ['logical_reads', 'Pagine lette', 'num'], ['wait_time', 'Cosa sta facendo'], ['session_id', 'Sessione', 'num']];
  window.sortReq = function (k) { SORT = SORT.k === k ? {k, d: -SORT.d} : {k, d: -1}; renderReqs(); };
  window.renderReqs = function (rs) {
    if (rs) LASTREQS = rs;
    rs = [...LASTREQS];
    const q = ($('rq').value || '').toLowerCase().trim();
    if (q) rs = rs.filter(r => [r.session_id, r.login_name, r.host_name, r.program_name, r.job_name, r.db, r.obj, r.command, r.stmt, r.wait_type].join(' ').toLowerCase().includes(q));
    const v = r => SORT.k === 'job_name' ? (r.job_name || r.obj || r.program_name || '') : r[SORT.k];
    rs.sort((a, b) => { const x = v(a), y = v(b); return (x == null ? -1 : y == null ? 1 : x > y ? 1 : x < y ? -1 : 0) * SORT.d; });
    const vict = {}; LASTREQS.forEach(r => { if (r.blocking_session_id > 0) vict[r.blocking_session_id] = (vict[r.blocking_session_id] || 0) + 1; });
    $('reqTitle').textContent = 'Query in corso' + (REPLAY ? ' (replay)' : '');
    $('reqN').textContent = rs.length === LASTREQS.length ? rs.length : `${rs.length} di ${LASTREQS.length}`;
    const doing = r => (vict[r.session_id] ? chip(vict[r.session_id] === 1 ? 'Blocca un\'altra sessione' : `Blocca altre ${vict[r.session_id]} sessioni`, 'bad') + ' ' : '') +
      (r.blocking_session_id > 0 ? `${chip('Bloccata dalla ' + r.blocking_session_id, 'bad')}<div class="rsub">da ${dur(r.wait_time)} · ${esc(r.wait_type || '')}</div>`
        : r.wait_type ? `In attesa da ${dur(r.wait_time)}<div class="rsub">${esc(r.wait_type)}${waitText(r.wait_type) ? ': ' + esc(waitText(r.wait_type)) : ''}</div>` : r.status === 'running' ? 'Sta lavorando' : esc(r.status || ''));
    put('reqs', rs.length ? table(RCOLS.map(([k, l, c]) => [`<button class="rsort" data-f="s${k}" onclick="sortReq('${k}')">${l}${SORT.k === k ? (SORT.d > 0 ? ' ▲' : ' ▼') : ''}</button>`, c || '']).concat([['', '']]),
      rs.map(r => `<tr class="${REPLAY ? '' : 'clk '}${r.blocking_session_id > 0 || vict[r.session_id] ? 'hot' : ''}" ${REPLAY ? '' : `onclick="if(!event.target.closest('button'))sessionDetail(${r.session_id})"`}>
        <td class="rq"><button class="rl" data-f="r${r.session_id}" ${REPLAY ? 'disabled' : `onclick="sessionDetail(${r.session_id})"`}>${esc(r.job_name || r.obj || r.program_name || 'Sessione ' + r.session_id)}</button><div class="rsub mono one" title="${esc((r.stmt || '').slice(0, 600))}">${one(r.stmt) || esc(r.command || '')}</div></td>
        <td>${esc(r.login_name || '')}<div class="rsub">${esc(r.host_name || '')}</div></td><td>${esc(r.db || '')}</td><td class="num"><b>${dur(r.total_elapsed_time)}</b></td><td class="num">${dur(r.cpu_time)}</td><td class="num">${big(r.logical_reads)}</td>
        <td class="rw">${doing(r)}</td><td class="num">${r.session_id}</td><td class="num">${killBtn(r.session_id)}</td></tr>`)) : none('Nessuna query corrisponde al filtro.'));
    nowState();
  };

  // job e query lunghe in corso: durata abituale e fine prevista nella stessa riga
  function renderRun() {
    if (!N.eta && !N.jobs) return;
    const e = N.eta || {jobs: [], queries: []}, items = [...e.jobs.map(j => ({...j, kind: 'job', label: j.job, sid: j.session_id, reliability: j.reliability || (j.known ? '' : 'nessuna'), method: j.method || j.note, notes: j.eta_notes})),
      ...(N.jobs || []).filter(r => !e.jobs.some(j => j.job === r.job)).map(r => ({...r, kind: 'job', label: r.job, sid: r.session_id})), ...e.queries.map(q => ({...q, kind: 'query', sid: q.session_id}))];
    N.run = items;
    $('runN').textContent = items.length || '';
    const REL = {alta: 'ok', media: '', bassa: 'warn', nessuna: ''};
    put('etaBox', items.length ? table(['Job o query', ['In corso da', 'num'], 'Di solito dura', 'Avanzamento', 'Fine prevista', 'Quanto fidarsi della previsione'], items.map(x => {
      const pr = x.progress != null ? Math.min(1, x.progress) * 100 : null, ratio = x.median_s ? x.elapsed_s / x.median_s : null, rem = x.eta ? x.eta - Date.now() / 1000 : null;
      return `<tr><td>${x.kind === 'job' ? jobLink(x.label) : x.sid ? `<button class="rl" onclick="sessionDetail(${x.sid})">${esc((x.label || '').slice(0, 90))}</button>` : esc(x.label || '')}
          <div class="rsub">${[x.kind === 'job' ? 'Job' : 'Query', x.sid ? 'sessione ' + x.sid : '', x.step ? 'passo ' + x.step.step_id + (x.step.name ? ' «' + x.step.name + '»' : '') : ''].filter(Boolean).map(esc).join(' · ')}</div></td>
        <td class="num"><b>${dur(x.elapsed_s * 1000)}</b></td>
        <td>${x.median_s ? dur(x.median_s * 1000) + (ratio >= 1.3 ? ' ' + chip(ratio.toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' volte tanto', ratio >= 2 ? 'bad' : 'warn') : '') + (x.p90_s ? `<div class="rsub">9 volte su 10 entro ${dur(x.p90_s * 1000)}</div>` : '') : '<span class="mut">non ancora noto</span>'}</td>
        <td>${pr == null ? '<span class="mut">non misurabile</span>' : meter(pr, 'acc')}</td>
        <td>${x.eta ? `<b>${hhmm(x.eta)}</b> <span class="mut">${rem > 60 ? 'tra ' + dur(Math.round(rem / 60) * 60000) : 'a momenti'}</span>${x.eta_low ? `<div class="rsub">fra le ${hhmm(x.eta_low)} e le ${hhmm(x.eta_high)}</div>` : ''}` : '<span class="mut">non stimabile</span>'}</td>
        <td class="rw">${x.reliability ? chip(x.reliability === 'nessuna' ? 'Nessuna base' : cap(x.reliability), REL[x.reliability]) : '–'}${x.method || (x.notes || []).length ? `<div class="rsub">${esc([x.method, ...(x.notes || [])].filter(Boolean).join('. '))}</div>` : ''}</td></tr>`;
    })) : '');
    nowState();
  }
  const cap = t => t ? t[0].toUpperCase() + t.slice(1) : '';
  let etaT = 0;
  window.etaLoad = async function () {
    if ($('mainRT').style.display === 'none') return;
    etaT = Date.now();
    try { N.eta = await get('/api/eta'); } catch (e) { N.eta = null; }
    renderRun();
  };

  let failAll = false;
  window.rtFails = () => { failAll = !failAll; renderFails(); };
  function renderFails() {
    const g = {}; (N.fails || []).forEach(f => { (g[f.job] = g[f.job] || []).push(f); });
    const l = Object.entries(g).map(([job, x]) => ({job, x, t: parse(x[0].run_start)})), day = new Date().toDateString(), cut = failAll ? l : l.slice(0, 6);
    put('fails', cut.length ? `<ul class="rlist">${cut.map(({job, x, t}) => `<li><span class="rdot ${new Date(t * 1000).toDateString() === day ? 'bad' : ''}" aria-hidden="true"></span><span class="gx">${jobLink(job)}${x.length > 1 ? `<div class="rsub">${x.length} volte; prima ancora ${esc(when(parse(x[1].run_start)))}</div>` : ''}</span><span class="rwhen">${esc(when(t))}</span></li>`).join('')}</ul>${l.length > 6 ? `<button class="rmore" onclick="rtFails()">${failAll ? 'Mostra meno' : `Mostra tutti (${l.length})`}</button>` : ''}` : '');
    nowState();
  }

  function renderRes(res) {
    $('resAge').textContent = res.ts ? 'letto alle ' + hhmm(res.ts) : '';
    if (!res.ts) { put('res', none('In attesa del primo campione…')); return; }
    const reuse = Object.fromEntries((res.log_reuse || []).map(x => [x.db, x.wait]));
    const logs = [...(res.log_pct || [])].sort((a, b) => b.pct_log_used - a.pct_log_used).slice(0, 5), tmp = (res.tempdb || []).filter(t => t.tempdb_mb >= 1).slice(0, 4), tx = (res.open_tx || []).slice(0, 4);
    const sid = (s, t) => `<button class="rl" onclick="sessionDetail(${s})">${esc(t)}</button>`, ten = n => n >= 1024 ? (n / 1024).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' GB' : fmtN(n) + ' MB';
    const of = s => { const r = LASTREQS.find(x => x.session_id === s); return r ? r.job_name || r.obj || r.program_name || '' : ''; };
    const g = (res.mem_grants || []).length;
    put('res', `<div class="rgrp"><div><h4>Quanto è pieno il log delle transazioni</h4>${logs.length ? `<ul class="rlist">${logs.map(x => { const p = x.pct_log_used, w = reuse[x.db]; return `<li><span class="gx">${esc(x.db)}${w && w !== 'NOTHING' ? `<div class="rsub" title="${esc(w)}">${esc(REUSE[w] || w)}</div>` : ''}</span>${meter(p, p >= 95 ? 'bad' : p >= 85 ? 'warn' : 'ok')}</li>`; }).join('')}</ul>` : none('Nessun dato')}</div>
      <div><h4>Transazioni rimaste aperte</h4>${tx.length ? `<ul class="rlist">${tx.map(t => `<li><span class="gx">${sid(t.session_id, t.program_name || t.login_name || 'Sessione ' + t.session_id)}<div class="rsub">${['Sessione ' + t.session_id, t.login_name, t.db].filter(Boolean).map(esc).join(' · ')}</div></span>${t.status === 'sleeping' ? chip('Inattiva', 'warn', 'Non sta eseguendo niente ma tiene aperta la transazione') : ''}<span class="rwhen">da ${dur(t.age_s * 1000)}</span></li>`).join('')}</ul>` : none('Nessuna.')}</div>
      <div><h4>Chi occupa tempdb</h4>${tmp.length ? `<ul class="rlist">${tmp.map(t => `<li><span class="gx">${sid(t.session_id, of(t.session_id) || 'Sessione ' + t.session_id)}${of(t.session_id) ? `<div class="rsub">Sessione ${t.session_id}</div>` : ''}</span><span class="rwhen">${ten(t.tempdb_mb)}</span></li>`).join('')}</ul>` : none('Nessuna sessione ne usa in modo rilevante.')}</div>
      <div><h4>Memoria</h4><ul class="rlist"><li><span class="gx">Query in coda per avere memoria</span><span class="rwhen ${g ? 'warn' : ''}">${g}</span></li><li><span class="gx">Versioni delle righe in tempdb<div class="rsub">version store</div></span><span class="rwhen">${ten(res.version_store_mb || 0)}</span></li></ul></div></div>`);
  }

  // ================================================================= NEL PERIODO
  const RANGE = {15: 'degli ultimi 15 minuti', 30: 'degli ultimi 30 minuti', 60: 'dell\'ultima ora', 360: 'delle ultime 6 ore', 1440: 'delle ultime 24 ore', 10080: 'degli ultimi 7 giorni'};
  const rng = () => RANGE[$('range').value] || 'del periodo scelto';
  function rangeNote() {
    put('perNote', `Dati ${rng()}. Il periodo si cambia in alto nella pagina.`);
    put('histNote', `Avvisi e blocchi ${rng()}.`);
  }
  let TQ = [];
  window.rtQuery = function (i) {
    const q = TQ[i]; if (!q) return;
    modal({title: q.obj || 'Query su ' + q.db, sub: esc(q.db || ''), size: 'l', body: mui.facts([['Esecuzioni', big(q.executions)], ['Tempo di CPU', dur(q.cpu_ms), dur(q.avg_cpu_ms) + ' in media'], ['Durata totale', dur(q.elapsed_ms)], ['Pagine lette', big(q.logical_reads)]]) + (q.stmt ? mui.code(q.stmt, 'Istruzione') : '')});
  };
  function renderTop(l) {
    TQ = l;
    const o = $('qorder').value, key = {cpu: 'cpu_ms', reads: 'logical_reads', elapsed: 'elapsed_ms'}[o], tot = l.reduce((a, q) => a + (q[key] || 0), 0) || 1;
    put('topq', l.length ? table(['Query', 'Database', `Quota ${{cpu: 'della CPU', reads: 'delle letture', elapsed: 'della durata'}[o]}`, ['Tempo di CPU', 'num'], ['Pagine lette', 'num'], ['Durata totale', 'num'], ['Esecuzioni', 'num']], l.map((q, i) =>
      `<tr class="clk" onclick="if(!event.target.closest('button'))rtQuery(${i})"><td class="rq"><button class="rl" data-f="q${i}" onclick="rtQuery(${i})">${esc(q.obj || 'Query senza nome')}</button><div class="rsub mono one">${one(q.stmt)}</div></td><td>${esc(q.db || '')}</td><td>${meter(q[key] / tot * 100, 'acc')}</td>
       <td class="num">${dur(q.cpu_ms)}</td><td class="num">${big(q.logical_reads)}</td><td class="num">${dur(q.elapsed_ms)}</td><td class="num">${big(q.executions)}</td></tr>`)) : none('Per il confronto servono almeno due letture: arrivano ogni 5 minuti.'));
  }
  window.renderWaits = function (l) {
    const top = Math.max(1, ...l.map(w => w.total_ms));
    put('waitBox', l.length ? `<ul class="rlist">${l.map(w => `<li><span class="gx">${esc(w.wait_type)}<div class="rsub">${esc(cap(waitText(w.wait_type)))}</div></span>${meter(w.total_ms / top * 100, 'acc', dur(w.total_ms))}</li>`).join('')}</ul>` : none('Nessuna attesa rilevante.'));
  };
  function renderIo(io, files) {
    const ms = (v, d) => `<span class="${v >= 100 ? 'rbad' : ''}">${v.toLocaleString('it-IT', {maximumFractionDigits: d})} ms</span>`, fl = files.filter(f => f.writes >= 100).slice(0, 6);
    put('io', (io.length ? table(['Database', ['Lettura', 'num'], ['Scrittura', 'num'], ['Scrittura, picco', 'num'], ['Operazioni', 'num']], io.slice(0, 8).map(x => `<tr><td>${esc(x.db)}</td><td class="num">${ms(x.avg_read_ms, 1)}</td><td class="num">${ms(x.avg_write_ms, 1)}</td><td class="num">${ms(x.peak_interval_write_ms, 0)}</td><td class="num">${big(x.reads + x.writes)}</td></tr>`)) : none('Dati in raccolta…')) +
      (fl.length ? `<details class="rdet" data-k="iof"><summary>Dettaglio per file, ultima lettura</summary>${table(['File', 'Tipo', ['Scritture', 'num'], ['Tempo per scrittura', 'num'], ['Dimensione media', 'num']], fl.map(f => `<tr><td>${esc(f.db)}.${esc(f.file)}<div class="rsub">${esc(f.drive || '')}</div></td><td>${esc(f.ftype || '')}</td><td class="num">${big(f.writes)}</td><td class="num">${ms(f.avg_write_ms, 0)}</td><td class="num">${f.avg_write_kb.toFixed(0)} KB</td></tr>`))}<p class="rsub">Il file di log lento è un problema vero. Un file dati lento a raffiche di solito è solo il checkpoint.</p></details>` : ''));
  }
  window.loadByUser = async function () {
    const r = +$('range').value, m = Math.min(r, 1440), by = $('bymode').value;
    try {
      const u = await get('/api/by-user?minutes=' + m + '&by=' + by), tot = u.reduce((a, x) => a + (x.cpu_ms || 0), 0);
      put('byNote', r > 1440 ? 'solo ultime 24 ore' : '');
      put('byuser', u.length ? table([{user: 'Utente', program: 'Applicazione o job', db: 'Database'}[by], 'Quota della CPU', ['Tempo di CPU', 'num'], ['Pagine lette', 'num'], ['Sessioni', 'num'], ['Tempo attivo', 'num'], ['Richiesta più lunga', 'num'], ['Tempo bloccato', 'num']], u.map(x =>
        `<tr><td>${esc(x.who)}${x.host ? `<div class="rsub">${esc(x.host)}</div>` : ''}</td><td>${meter(tot ? (x.cpu_ms || 0) / tot * 100 : 0, 'acc')}</td><td class="num">${dur(x.cpu_ms)}</td><td class="num">${big(x.reads)}</td><td class="num">${x.sessions}</td><td class="num">${dur(x.active_s * 1000)}</td><td class="num">${dur(x.longest_ms)}</td>
         <td class="num ${x.blocked_pct >= 20 ? 'rbad' : ''}">${x.blocked_pct ? x.blocked_pct + '%' : '–'}</td></tr>`)) : none('Nessuna attività nel periodo.'));
    } catch (e) { /* riprova al prossimo giro */ }
  };
  window.loadGantt = async function () {
    const M = Math.max(+$('range').value, 60), R1 = ZOOM ? ZOOM[1] : (SNOW || Date.now() / 1000), R0 = ZOOM ? ZOOM[0] : R1 - M * 60;
    try {
      const tl = await get('/api/jobs/timeline?' + (ZOOM ? Q() : 'minutes=' + M));
      if (!tl.length) { put('gantt', none('Nessun job in questo periodo.')); return; }
      const byJob = {}; tl.forEach(t => (byJob[t.job] = byJob[t.job] || []).push(t));
      const pos = t => Math.min(100, Math.max(0, (t - R0) / (R1 - R0) * 100));
      const ev = []; tl.forEach(t => { ev.push([Math.max(t.start, R0), 1], [t.end, -1]); }); ev.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      let cur = 0, st = null; const over = []; ev.forEach(([t, d]) => { const was = cur; cur += d; if (was < 2 && cur >= 2) st = t; if (was >= 2 && cur < 2 && st != null) { over.push([st, t]); st = null; } });
      const ov = over.filter(o => o[1] - o[0] > 30).map(o => `<div class="overlap" style="left:${pos(o[0])}%;width:${Math.max(.3, pos(o[1]) - pos(o[0]))}%" title="più job in parallelo"></div>`).join('');
      const long = R1 - R0 > 172800, tick = t => long ? new Date(t * 1000).toLocaleDateString('it-IT', {weekday: 'short', day: 'numeric'}) : hhmm(t);
      const axis = `<div class="glane gax"><div class="gl"></div><div class="gb">${[0, 25, 50, 75, 100].map(p => `<span style="left:${p}%">${tick(R0 + (R1 - R0) * p / 100)}</span>`).join('')}</div></div>`;
      put('gantt', '<div class="gantt">' + axis + Object.entries(byJob).map(([j, ts]) => `<div class="glane"><div class="gl" title="${esc(j)}">${jobLink(j)}</div><div class="gb">${ov}` +
        ts.map(t => `<div class="bar ${t.failed ? 'fail' : t.slow ? 'slow' : t.running ? 'run' : ''}${t.from_server ? ' srv' : ''}" style="left:${pos(t.start)}%;width:${Math.max(.3, pos(t.end) - pos(t.start))}%" title="${esc(j)}, dalle ${hhmm(t.start)}${t.running ? ', ancora in corso' : ' alle ' + hhmm(t.end)}: ${dur(t.duration_s * 1000)}${t.median_s ? ' (di solito ' + dur(t.median_s * 1000) + ')' : ''}${t.failed ? ', FALLITO' : ''}${t.from_server ? ', dallo storico del server' : ', sessione ' + t.session_id}"></div>`).join('') + '</div></div>').join('') + '</div>');
    } catch (e) { /* riprova al prossimo giro */ }
  };

  // ================================================================= PROBLEMI E STORICO
  const H = {}; let ANOM = [], anAll = false, anSeen = false;
  function histState() {
    show('sHist', (H.hist || []).length > 0); show('sDl', (H.dl || []).length > 0); show('sRecur', (H.recur || 0) > 0); show('sAnom', ANOM.length > 0);
    quiet('histOk', [H.anom && !ANOM.length && 'Nessun avviso nel periodo.', H.hist && !H.hist.length && 'Nessun blocco registrato nel periodo.', H.dl && !H.dl.length && 'Nessun deadlock.', H.recur === 0 && 'Nessun problema che si ripete negli ultimi 7 giorni.']);
  }
  window.rtAnom = k => { if (k === 'all') anAll = !anAll; else anSeen = !anSeen; renderAnom(); };
  window.rtAck = async function (key) {
    const g = groups().find(x => x.key === key); if (!g) return;
    await Promise.all(g.ids.map(id => fetch('/api/anomalies/' + id + '/ack', {method: 'POST'}))); loadAnom();
  };
  function groups() {        // lo stesso avviso ripetuto diventa una riga sola
    const g = {}; ANOM.forEach(a => { const k = a.key || a.kind + a.id, o = g[k]; if (o) { o.n++; if (!a.acknowledged) { o.ids.push(a.id); o.acknowledged = 0; } o.analysis = o.analysis || a.analysis; } else g[k] = {...a, key: k, n: 1, ids: a.acknowledged ? [] : [a.id]}; });
    const sev = {critical: 0, warning: 1, info: 2};
    return Object.values(g).sort((a, b) => (sev[a.severity] ?? 3) - (sev[b.severity] ?? 3) || b.ts - a.ts);
  }
  function renderAnom() {
    const all = groups(), todo = all.filter(a => !a.acknowledged), seen = all.length - todo.length, l = anSeen ? all : todo, cut = anAll ? l : l.slice(0, 8);
    $('anomN').textContent = todo.length || '';
    $('tabHist').innerHTML = todo.length ? `<small title="avvisi da vedere">${todo.length}</small>` : '';
    const match = a => { const d = a.details || {}; return d.job || d.head_program || d.db || d.dataset || ''; };
    put('anoms', (cut.length ? `<ul class="rlist ranom">${cut.map(a => { const busy = pending.has((a.blocking_event_id ? 'blocking:' : 'anomaly:') + (a.blocking_event_id || a.id)), k = js(a.key); return `<li class="${a.acknowledged ? 'seen' : ''}"><span class="rdot ${a.severity === 'critical' ? 'bad' : a.severity === 'warning' ? 'warn' : ''}" title="${{critical: 'critico', warning: 'da guardare', info: 'informazione'}[a.severity] || ''}"></span>
        <span class="gx"><b>${esc(a.title || kindL(a.kind))}</b><div>${esc(a.message)}</div>${a.analysis ? `<details class="rdet" data-k="an${esc(a.key)}"><summary>Diagnosi di Claude</summary><div class="pre">${esc(a.analysis)}</div></details>` : ''}</span>
        <span class="rwhen">${esc(when(a.ts))}${a.n > 1 ? `<div class="rsub">${a.n} volte</div>` : ''}</span>
        <span class="ract">${a.blocking_event_id ? `<button data-f="d${a.id}" onclick="eventDetail(${a.blocking_event_id})">Apri il blocco</button>` : ''}${a.analysis ? '' : `<button data-f="c${a.id}" ${busy ? 'disabled' : ''} onclick="analyze('${a.blocking_event_id ? 'blocking' : 'anomaly'}',${a.blocking_event_id || a.id});this.disabled=true;this.textContent='Sta analizzando…'">${busy ? 'Sta analizzando…' : 'Chiedi a Claude'}</button>`}
          ${a.acknowledged ? '' : `<button data-f="v${a.id}" onclick="rtAck(${k})">Segna come visto</button>`}
          <details class="rmenu" data-k="m${esc(a.key)}"><summary aria-label="Altre azioni">⋯</summary><div><button onclick="copyPrompt(${a.id},'${a.kind}',${a.blocking_event_id || 0})">Copia il prompt per Claude</button><button onclick="silenceDlg('${a.kind}',${js(match(a))})">Silenzia avvisi così</button></div></details></span></li>`; }).join('')}</ul>` : none('Li hai già visti tutti.')) +
      (l.length > 8 || seen ? `<div class="rfoot">${l.length > 8 ? `<button class="rmore" data-f="all" onclick="rtAnom('all')">${anAll ? 'Mostra meno' : `Mostra tutti (${l.length})`}</button>` : ''}${seen ? `<button class="rmore" data-f="seen" onclick="rtAnom('seen')">${anSeen ? 'Nascondi quelli già visti' : `Mostra anche i ${seen} già visti`}</button>` : ''}</div>` : ''));
    histState();
  }
  window.ack = async function (id) { await fetch('/api/anomalies/' + id + '/ack', {method: 'POST'}); loadAnom(); };
  window.copyPrompt = function (id, kind, ev) {
    const t = ev ? `Analizza il blocco #${ev} con il tool analyze_blocking_event del server MCP "query-optimizer": identifica la causa radice, la sessione head blocker, e proponi una soluzione.`
      : `Analizza l'anomalia #${id} (${kind}) con i tool del server MCP "query-optimizer" (get_anomaly, get_live_snapshot, get_metrics_history) e spiegami cosa sta succedendo.`;
    navigator.clipboard.writeText(t).then(() => qoaAlert('Prompt copiato: incollalo in Claude'));
  };
  window.loadAnom = async function () {
    const a = await get('/api/anomalies?minutes=' + $('range').value);
    MARKS.anoms = a.filter(x => x.severity !== 'info').map(x => ({t: x.ts, sev: x.severity, text: x.message || x.kind, kind: x.kind}));
    ANOM = a; H.anom = true; renderAnom();
    const h = await get('/api/blocking?minutes=' + $('range').value);
    MARKS.blocks = h.map(x => ({t0: x.first_seen, t1: x.resolved_at || x.last_seen}));
    Object.values(charts).forEach(c => { if (c.$time) c.draw(); });
    H.hist = h;
    put('hist', `<ul class="rlist">${h.map(x => `<li><span class="gx"><button class="rl" data-f="h${x.id}" onclick="eventDetail(${x.id})">${esc(x.head_program || x.head_login || 'Sessione ' + x.head_session)}</button><div class="rsub">${x.max_blocked === 1 ? 'una sessione ferma' : `fino a ${x.max_blocked} sessioni ferme`}, ${x.resolved_at ? 'durato' : 'in corso da'} ${dur(((x.resolved_at || x.last_seen) - x.first_seen) * 1000)}${x.seen_before ? `, già successo ${x.seen_before === 1 ? 'una volta' : x.seen_before + ' volte'}` : ''}</div></span>
      ${x.resolved_at ? '' : chip('In corso', 'bad')}${x.has_analysis ? chip('Diagnosi pronta', 'ok', x.root_cause || '') : ''}<span class="rwhen">${esc(when(x.first_seen))}</span></li>`).join('')}</ul>`);
    rangeNote(); histState();
  };
  window.loadRecurring = async function () {
    try {
      const r = await get('/api/recurring?days=7');
      H.recur = r.blocking.length + r.slow_jobs.length;
      put('recur', `<ul class="rlist">${r.blocking.map(b => `<li><span class="gx"><b>${esc(b.head)}</b> blocca ${esc(b.victims.join(', ') || 'altre sessioni')}<div class="rtip">${esc(b.suggestion)}</div>${b.root_cause ? `<div class="rsub">Causa nota: ${esc(b.root_cause)}${b.resolution ? '. Soluzione: ' + esc(b.resolution) : ''}</div>` : ''}<div class="rsub">L'ultima volta ${esc(when(b.last_seen))}</div></span>${chip(b.count + ' volte', 'warn')}<span class="ract"><button data-f="e${b.event_id}" onclick="eventDetail(${b.event_id})">Apri l'ultimo</button></span></li>`).join('')}
        ${r.slow_jobs.map(j => `<li><span class="gx">${jobLink(j.job)} dura più del solito<div class="rtip">${esc(j.suggestion)}</div></span>${chip(j.count + ' volte', 'warn')}</li>`).join('')}</ul>`);
      histState();
    } catch (e) { /* riprova al prossimo giro */ }
  };
  window.loadMaint = async function () {
    try {
      const m = await get('/api/maintenance');
      if (!m.ts) { put('maint', none('Il primo controllo arriva qualche minuto dopo l\'avvio, poi ogni 6 ore.')); return; }
      $('maintAge').textContent = 'controllo di ' + when(m.ts);
      const age = d => d ? (Date.now() / 1000 - parse(d)) / 86400 : null, txt = a => a == null ? 'mai' : a < 1 ? 'meno di un giorno fa' : a < 2 ? 'ieri' : Math.floor(a) + ' giorni fa';
      const dbs = (m.databases || []).map(d => { const f = age(d.last_full), full = d.recovery === 'FULL', g = full ? age(d.last_log) : null; return {...d, f, g, full, bf: f == null ? 'bad' : f > 7 ? 'warn' : '', bg: !full ? '' : g == null ? 'bad' : g > 1 ? 'warn' : ''}; });
      const w = d => (d.bf === 'bad' || d.bg === 'bad') ? 0 : d.bf || d.bg ? 1 : 2; dbs.sort((a, b) => w(a) - w(b) || a.db.localeCompare(b.db));
      const nb = dbs.filter(d => w(d) < 2).length, st = m.stale_stats || [], mi = m.missing_indexes || [], cell = (t, c) => c ? chip(t, c) : esc(t);
      put('maint', `<div class="rs2"><div><h4>Backup${dbs.length ? ' ' + (nb ? chip(nb === 1 ? '1 database da controllare' : nb + ' database da controllare', 'warn') : chip('A posto', 'ok')) : ''}</h4>${dbs.length ? `<div class="scroll">${table(['Database', 'Ultimo completo', 'Ultimo del log', 'Query Store'], dbs.map(d => `<tr><td>${esc(d.db)}<div class="rsub">recovery ${esc(d.recovery)}</div></td><td>${cell(txt(d.f), d.bf)}</td><td>${d.full ? cell(txt(d.g), d.bg) : '<span class="mut">non serve</span>'}</td><td>${d.query_store ? 'attivo' : '<span class="mut">spento</span>'}</td></tr>`))}</div><p class="rsub">In evidenza: completo più vecchio di 7 giorni, log più vecchio di un giorno, oppure mai fatto.</p>` : none('Nessun dato')}</div>
        <div><h4>Statistiche da aggiornare</h4>${st.length ? table(['Tabella', ['Righe', 'num'], ['Modificate', 'num'], 'Aggiornate'], st.slice(0, 8).map(x => `<tr><td>${esc(x.db)}.${esc(x.tbl)}</td><td class="num">${big(x.rows)}</td><td class="num">${big(x.mods)}</td><td>${esc(txt(age(x.last_updated)))}</td></tr>`)) : none('Nessuna.')}
        <h4>Indici suggeriti dal server</h4>${mi.length ? table(['Tabella e colonne', ['Miglioramento stimato', 'num'], ['Volte utile', 'num']], mi.slice(0, 6).map(x => `<tr><td>${esc(x.tbl)}<div class="rsub mono">${esc([x.equality_columns, x.inequality_columns].filter(Boolean).join(', '))}</div></td><td class="num">${(x.impact_pct || 0).toFixed(0)}%</td><td class="num">${big(x.uses)}</td></tr>`)) + '<p class="rsub">Sono suggerimenti: ogni indice in più rallenta le scritture, valuta prima di crearlo.</p>' : none('Nessuno.')}</div></div>
        ${Object.keys(m.errors || {}).length ? `<p class="rsub">Non ho potuto controllare: ${esc(Object.keys(m.errors).join(', '))}. Di solito mancano i permessi.</p>` : ''}`);
    } catch (e) { /* riprova al prossimo giro */ }
  };
  window.loadSsas = async function () {
    try {
      const m = await get('/api/ssas'), on = !!(m.servers && m.servers.length);
      show('ssasCard', on); if (!on) return;
      put('ssas', m.servers.map(s => `<h4>${esc(s.name)} ${s.ok ? chip('Raggiungibile', 'ok') : chip('Non raggiungibile', 'bad')}</h4>` + (s.error ? `<p class="mut">${esc(s.error)}</p>` :
        ((s.commands || []).length ? `<ul class="rlist">${s.commands.map(c => `<li><span class="gx"><span class="mono">${one(c.COMMAND_TEXT, 140)}</span><div class="rsub">Sessione ${esc(c.SESSION_SPID)} · CPU ${dur(c.COMMAND_CPU_TIME_MS)}</div></span><span class="rwhen">da ${dur(c.COMMAND_ELAPSED_TIME_MS)}</span></li>`).join('')}</ul>` : none('Nessun comando in corso.')) +
        ((s.jobs || []).length ? `<h4>Elaborazioni</h4><ul class="rlist">${s.jobs.map(j => `<li><span class="gx">${esc(j.JOB_DESCRIPTION || '')}</span><span class="rwhen">${esc(j.JOB_START_TIME || '')}</span></li>`).join('')}</ul>` : '') +
        `<p class="rsub">${(s.sessions || []).length === 1 ? 'Una sessione aperta' : (s.sessions || []).length + ' sessioni aperte'}${(s.warnings || []).length ? '. ' + esc(s.warnings.join('. ')) : ''}</p>`)).join(''));
    } catch (e) { /* riprova al prossimo giro */ }
  };

  // ================================================================= letture comuni
  window.loadSlow = async function () {
    const m = +$('range').value; rangeNote();
    get('/api/analyzer').then(renderClaude).catch(() => {});
    const each = (u, f) => get(u).then(f).catch(() => {});        // una lettura che fallisce non ferma le altre
    await Promise.all([
      each('/api/jobs', j => { N.jobs = j.running; N.fails = j.failures; renderRun(); renderFails(); }),
      each('/api/resources', async res => { renderRes(res); await each('/api/io?minutes=' + m, io => renderIo(io, res.io_files || [])); }),
      each('/api/deadlocks', d => { H.dl = d; put('dl', `<ul class="rlist">${d.map(x => `<li><span class="gx mono">${one(x.summary, 260)}</span><span class="rwhen">${esc(typeof x.ts === 'number' ? when(x.ts) : isNaN(parse(x.ts)) ? x.ts : when(parse(x.ts)))}</span></li>`).join('')}</ul>`); histState(); }),
      each('/api/top-queries/window?minutes=' + Math.max(m, 15) + '&order=' + $('qorder').value, renderTop)]);
  };
  setInterval(() => { if (typeof LASTREQS !== 'undefined' && Date.now() - etaT > 10000) etaLoad(); }, 2000);
  document.addEventListener('click', e => { document.querySelectorAll('.rmenu[open]').forEach(d => { if (!d.contains(e.target) || e.target.closest('.rmenu div button')) d.open = false; }); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') document.querySelectorAll('.rmenu[open]').forEach(d => { d.open = false; d.querySelector('summary').focus(); }); });
})();
