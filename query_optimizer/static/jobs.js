// "Analisi job": historical analysis of the SQL Agent jobs (separate from the real-time view).
// Globals shared with index.html: $, get, esc, fmtD, fmtN, fmtDT, charts, Chart, dlg
const jaDlg = $('jaDlg');
let JA = {rank: null, recs: null, prof: null, sort: {k: 'total_s', d: -1}, loaded: false, job: null, days: 30};
const fs = s => { if (s == null) return '–'; s = +s; if (s < 90) return s.toFixed(0) + ' s'; if (s < 5400) return (s / 60).toFixed(0) + ' min'; return (s / 3600).toFixed(1) + ' h'; };
const pctf = (v, plus) => v == null ? '–' : (plus && v > 0 ? '+' : '') + (v * 100).toFixed(0) + '%';
const big = n => n == null ? '–' : n >= 1e9 ? (n / 1e9).toFixed(1) + ' G' : n >= 1e6 ? (n / 1e6).toFixed(1) + ' M' : n >= 1e3 ? (n / 1e3).toFixed(0) + ' k' : String(Math.round(n));
const KIND = {failures: 'Errori', regression: 'Rallentamento', contention: 'Conflitto con altro job', variance: 'Durata instabile', blocker: 'Blocca altri',
  blocked: 'Bloccato da altri', wait: 'Attesa dominante', missing_index: 'Indice mancante', stale_stats: 'Statistiche obsolete', window: 'Fascia oraria', plan_regression: 'Piano peggiorato', ssis_failures: 'Errori SSIS', ssis_slow: 'SSIS lento'};

function showTab(t) {
  $('mainRT').style.display = t === 'rt' ? '' : 'none';
  $('mainJA').style.display = t === 'ja' ? '' : 'none';
  $('mainINC').style.display = t === 'inc' ? '' : 'none';
  $('mainDEP').style.display = t === 'dep' ? '' : 'none'; $('mainCAP').style.display = t === 'cap' ? '' : 'none';
  $('tabDEP').className = t === 'dep' ? 'on' : ''; $('tabCAP').className = t === 'cap' ? 'on' : '';
  $('mainPLN').style.display = t === 'pln' ? '' : 'none'; $('mainSRV').style.display = t === 'srv' ? '' : 'none';
  $('tabPLN').className = t === 'pln' ? 'on' : ''; $('tabSRV').className = t === 'srv' ? 'on' : '';
  $('tabRT').className = t === 'rt' ? 'on' : ''; $('tabJA').className = t === 'ja' ? 'on' : ''; $('tabINC').className = t === 'inc' ? 'on' : '';
  try { history.replaceState(null, '', t === 'ja' ? '#analisi-job' : t === 'inc' ? '#incidenti' : t === 'dep' ? '#dipendenze' : t === 'cap' ? '#capacita' : t === 'pln' ? '#piani' : t === 'srv' ? '#server' : location.pathname); } catch (e) {}
  if (t === 'ja') jaLoad(true);
  if (t === 'pln') plLoad();
  if (t === 'srv') srvLoad();
  if (t === 'dep') depLoad();
  if (t === 'cap') capLoad();
  if (t === 'inc') incLoad();
  else Object.values(charts).forEach(c => c.resize && c.resize());
}

async function jaLoad(soft) {
  if (soft && JA.loaded && Date.now() - JA.at < 60000) return;
  const days = +$('jaDays').value; JA.days = days;
  try {
    const [rank, recs, prof] = await Promise.all([get('/api/jobanalysis/ranking?days=' + days), get('/api/jobanalysis/recommendations?days=' + days), get('/api/jobanalysis/profile')]);
    JA.rank = rank; JA.recs = recs; JA.prof = prof; JA.loaded = true; JA.at = Date.now();
    jaRenderSync(rank.sync); jaRenderRecs(); jaRenderTable(); jaRenderProfile();
  } catch (e) { $('jaRecs').innerHTML = '<div class="empty">Impossibile caricare l\'analisi: ' + esc(e.message) + '</div>'; }
}

function jaRenderSync(s) {
  if (!s || !s.runs_total) {
    $('jaSync').innerHTML = '<span class="tag warn">in attesa dei primi dati</span> il monitor copia lo storico dei job entro un minuto dall\'avvio';
    return;
  }
  $('jaSync').innerHTML = `<span class="tag">${fmtN(s.runs_total)} esecuzioni · ${s.jobs} job</span><span class="tag">dal ${new Date(s.first_run * 1000).toLocaleDateString('it-IT')}</span>` +
    (s.ts ? `<span class="tag">copia aggiornata ${fmtD((Date.now() / 1000 - s.ts) * 1000)} fa</span>` : '') +
    (s.check ? (s.check.ok ? `<span class="tag save" title="Controllo del ${new Date(s.check.ts * 1000).toLocaleString('it-IT')}">allineato al server: ${fmtN(s.check.server_rows)} righe di storico negli ultimi ${s.check.window_days} gg</span>`
      : `<span class="tag warn" title="Righe nello storico del server che non abbiamo ancora copiato">mancano ${fmtN(s.check.missing)} righe rispetto al server: rilettura in corso</span>`) : '<span class="tag">controllo con il server in attesa</span>') +
    (s.resync_pending ? ' <span class="tag warn">rilettura dal server in corso…</span>' : ` <button onclick="jaResync()" title="Rilegge tutto lo storico dal server (msdb) e aggiunge le esecuzioni mancanti">↻ Rileggi storico dal server</button>`);
}

function jaRenderRecs() {
  const it = (JA.recs && JA.recs.items) || [];
  const f = ($('jaFilter').value || '').toLowerCase();
  const list = it.filter(r => !f || r.job.toLowerCase().includes(f));
  if (!list.length) { $('jaRecs').innerHTML = '<div class="empty">' + (it.length ? 'Nessun risultato per il filtro.' : 'Nessuna proposta: nel periodo scelto non emergono problemi evidenti (o lo storico è ancora corto).') + '</div>'; return; }
  $('jaRecs').innerHTML = list.slice(0, 60).map((r, i) => recRow(r, i)).join('');
}

// v9.2: nella lista una riga per proposta, i dettagli si aprono a richiesta
function recRow(r, i) {
  const gain = r.saving_min_week >= 1 ? (r.saving_min_week >= 90 ? (r.saving_min_week / 60).toFixed(1).replace('.', ',') + ' h' : r.saving_min_week.toFixed(0) + ' min') + ' / sett.' : '';
  const j = JSON.stringify(r.job).replace(/"/g, '&quot;');
  return `<details class="recrow ${r.severity}"${i === 0 ? ' open' : ''}><summary><span class="tag ${r.severity === 'critical' ? 'bad' : r.severity === 'warning' ? 'warn' : ''}">${esc(KIND[r.kind] || r.kind)}</span>
    <b>${esc(r.job)}</b><span class="rs">${esc(r.title)}</span>${gain ? `<span class="rg">≈ ${gain}</span>` : ''}<span class="rx" aria-hidden="true"></span></summary>
    <div class="rd"><div class="rw">${esc(r.why)}</div><div class="ra">Cosa fare: ${esc(r.action)}</div>
    ${r.sql ? `<details><summary class="mut">SQL proposto (da eseguire a mano)</summary><pre class="mono">${esc(r.sql)}</pre><button onclick="navigator.clipboard.writeText(${JSON.stringify(r.sql).replace(/"/g, '&quot;')})">copia</button></details>` : ''}
    <div style="margin-top:6px"><button onclick="jaOpen(${j})">Apri il job</button> <button onclick="fixDlg({target_kind:'job',target:${j},text:${JSON.stringify('Corretto: ' + r.title).replace(/"/g, '&quot;')}})">L'ho corretto, misura l'effetto</button></div></div></details>`;
}

function recHtml(r, withJob) {
  return `<div class="rec ${r.severity}"><div class="rt">${withJob ? `<a href="#" onclick="jaOpen(${JSON.stringify(r.job).replace(/"/g, '&quot;')});return false">${esc(r.job)}</a> · ` : ''}${esc(r.title)}</div>
    <div><span class="tag">${esc(KIND[r.kind] || r.kind)}</span>${r.saving_min_week >= 1 ? `<span class="tag save">risparmio atteso ≈ ${r.saving_min_week >= 90 ? (r.saving_min_week / 60).toFixed(1) + ' h' : r.saving_min_week.toFixed(0) + ' min'} / settimana</span>` : ''}</div>
    <div class="rw">${esc(r.why)}</div><div class="ra">➜ ${esc(r.action)}</div>
    ${r.sql ? `<details><summary class="mut">SQL proposto (da eseguire a mano)</summary><pre class="mono">${esc(r.sql)}</pre><button onclick="navigator.clipboard.writeText(${JSON.stringify(r.sql).replace(/"/g, '&quot;')})">copia</button></details>` : ''}</div>`;
}

function jaRenderTable() {
  if (!JA.rank) return;
  const f = ($('jaFilter').value || '').toLowerCase();
  const {k, d} = JA.sort;
  const withRec = new Set(((JA.recs && JA.recs.items) || []).map(r => r.job)), only = $('jaOnly').checked;
  const rows = JA.rank.jobs.filter(j => (!f || j.job.toLowerCase().includes(f)) && (!only || withRec.has(j.job))).sort((a, b) => ((a[k] ?? -1) > (b[k] ?? -1) ? 1 : -1) * d * (typeof a[k] === 'string' ? 1 : 1));
  const th = (key, lab, title) => `<th class="sortable${key === k ? '' : ''}" onclick="jaSort('${key}')" title="${title || ''}">${lab}${key === k ? (d < 0 ? ' ▼' : ' ▲') : ''}</th>`;
  $('jaTable').innerHTML = rows.length ? `<table><tr>${th('job', 'Job')}${th('runs', 'Esec.')}${th('total_s', 'Tempo totale', 'somma delle durate nel periodo')}${th('median_s', 'Mediana')}${th('p95_s', 'p95', '95% delle esecuzioni è più veloce di questo valore')}${th('trend_pct', 'Ultimi 7 gg', 'durata media ultimi 7 giorni rispetto ai precedenti')}${th('fail_rate', 'Fallimenti')}${th('outliers', 'Anomale', 'esecuzioni molto più lunghe del solito')}${th('overlap_share', 'In parallelo', 'quota di esecuzioni sovrapposte ad altri job')}${th('cpu_s', 'CPU/esec.')}${th('reads', 'Letture/esec.')}${th('blocked_s', 'Bloccato')}<th>Attesa principale</th><th>Ultima</th></tr>` +
    rows.map(j => {
      const tr = j.trend_pct;
      return `<tr class="clk" onclick='jaOpen(${JSON.stringify(j.job).replace(/'/g, '&#39;')})'><td>${esc(j.job)}${j.running_since ? ' <span class="tag warn">in corso</span>' : ''}${j.enabled === false ? ' <span class="tag">disabilitato</span>' : ''}</td>
        <td class="num">${j.runs}</td><td class="num">${fs(j.total_s)}</td><td class="num">${fs(j.median_s)}</td><td class="num">${fs(j.p95_s)}</td>
        <td class="num" style="color:${tr > 0.25 ? 'var(--crit)' : tr < -0.15 ? 'var(--ok)' : 'inherit'}">${pctf(tr, true)}</td>
        <td class="num" style="color:${j.fail_rate >= 0.2 ? 'var(--crit)' : 'inherit'}">${j.failed ? j.failed + ' (' + pctf(j.fail_rate) + ')' : '0'}</td>
        <td class="num">${j.outliers || 0}</td><td class="num">${pctf(j.overlap_share)}</td>
        <td class="num">${j.cpu_s != null ? fs(j.cpu_s) : '–'}</td><td class="num">${big(j.reads)}</td><td class="num">${j.blocked_s != null ? fs(j.blocked_s) : '–'}</td>
        <td>${esc(j.top_wait_label || '')}</td><td class="mut">${j.last_start ? fmtDT(j.last_start) : ''} ${j.last_status === 0 ? '<span class="tag bad">fallito</span>' : ''}</td></tr>`;
    }).join('') + '</table>' : '<div class="empty">Nessun job nel periodo scelto.</div>';
  jaRenderRecs();
}
function jaCsv() {
  if (!JA.rank) return;
  const cols = ['job', 'runs', 'ok', 'failed', 'fail_rate', 'total_s', 'avg_s', 'median_s', 'p95_s', 'max_s', 'trend_pct', 'outliers', 'overlap_share', 'cpu_s', 'reads', 'blocked_s', 'top_wait', 'last_start'];
  const q = v => v == null ? '' : '"' + String(v).replace(/"/g, '""') + '"';
  const csv = '\ufeff' + cols.join(';') + '\n' + JA.rank.jobs.map(j => cols.map(c => q(c === 'last_start' && j[c] ? new Date(j[c] * 1000).toISOString() : (typeof j[c] === 'number' ? String(Math.round(j[c] * 1000) / 1000).replace('.', ',') : j[c]))).join(';')).join('\n');
  const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([csv], {type: 'text/csv;charset=utf-8'})); a.download = 'analisi_job_' + JA.days + 'gg.csv'; a.click();
}
function jaSort(k) { JA.sort = {k, d: JA.sort.k === k ? -JA.sort.d : (k === 'job' ? 1 : -1)}; jaRenderTable(); }

function jaRenderProfile() {
  const p = JA.prof; if (!p) return;
  const w = p.jobs_running.weekday, c = p.cpu, mx = Math.max(...w, 0.5);
  const free = new Set(p.free_hours);
  $('jaProfile').innerHTML = `<div class="mut">Feriali · altezza/colore = job in parallelo (media), sotto: CPU media %. ⭐ = fasce più libere per spostare un job.</div><div class="hrs">` +
    w.map((v, h) => `<div title="${h}:00 · ${v} job in media · CPU ${c[h] ?? '–'}%" style="background:rgba(79,156,249,${0.15 + 0.85 * v / mx});${free.has(h) ? 'outline:2px solid var(--ok);' : ''}">${h}</div>`).join('') +
    `</div><div class="hrs" style="margin-top:2px">` + c.map(v => `<div style="height:16px;background:rgba(224,165,38,${v == null ? 0.05 : 0.1 + 0.9 * v / 100});color:#fff">${v == null ? '' : Math.round(v)}</div>`).join('') + `</div>
    <div class="mut" style="margin-top:6px">Fasce più libere: ${p.free_hours.map(h => '⭐ ' + String(h).padStart(2, '0') + ':00').join(' · ')}</div>`;
}

// ---------------------------------------------------------------- job detail
JA.stack = [];
function jaBack() { const p = JA.stack.pop(); if (p) jaOpen(p, true); }
function openJobAnalysis(job) { showTab('ja'); JA.stack = []; jaOpen(job, true); }
async function jaOpen(job, noPush) {
  if (!noPush && JA.job && jaDlg.open && JA.job !== job) JA.stack.push(JA.job);   // opened from inside a detail: allow "← Indietro"
  if (!jaDlg.open) JA.stack = [];
  JA.job = job;
  $('jaTitle').textContent = job; $('jaBack').style.display = JA.stack.length ? '' : 'none';
  try { history.replaceState(null, '', '#analisi-job/' + encodeURIComponent(job)); } catch (e) {}
  $('jaBody').innerHTML = '<div class="empty">Carico…</div>';
  if (!jaDlg.open) jaDlg.showModal();
  try {
    const d = await get('/api/jobanalysis/detail?days=' + JA.days + '&job=' + encodeURIComponent(job));
    JA.detail = d; jaRenderDetail(d);
  } catch (e) { $('jaBody').innerHTML = '<div class="empty">Dettaglio non disponibile: ' + esc(e.message) + '</div>'; }
}

function jaRenderDetail(d) {
  const ok = d.runs.filter(r => r.status === 1), fails = d.runs.filter(r => r.status === 0);
  const def = d.definition || {};
  const sched = (def.schedules || []).map(s => esc(s.text) + (s.next_run ? ` (prossima: ${fmtDT(s.next_run)})` : '')).join('<br>') || '<span class="mut">sconosciuta</span>';
  const r = d.resources || {};
  $('jaBody').innerHTML = `
  <h2 style="margin:8px 0 4px;font-size:16px">${esc(d.job)} ${d.running_since ? '<span class="tag warn">in corso da ' + fmtD((Date.now() / 1000 - d.running_since) * 1000) + '</span>' : ''} ${def.enabled === false ? '<span class="tag">disabilitato</span>' : ''}</h2>
  <div class="mut">${esc(def.description || '')} ${def.owner ? '· proprietario ' + esc(def.owner) : ''}</div>
  <div style="margin:8px 0"><span class="stat"><b>${d.runs.length}</b><span>esecuzioni (${d.days} gg)</span></span><span class="stat"><b>${fs(d.median_s)}</b><span>mediana</span></span><span class="stat"><b>${fs(d.p95_s)}</b><span>p95</span></span>
    <span class="stat"><b style="color:${fails.length ? 'var(--crit)' : 'inherit'}">${fails.length}</b><span>fallite</span></span><span class="stat"><b>${d.runs.filter(x => x.outlier).length}</b><span>anomale</span></span>
    <span class="stat"><b>${r.cpu_s != null ? fs(r.cpu_s) : '–'}</b><span>CPU / esec.</span></span><span class="stat"><b>${big(r.reads)}</b><span>letture / esec.</span></span><span class="stat"><b>${r.blocked_s != null ? fs(r.blocked_s) : '–'}</b><span>bloccato / esec.</span></span></div>
  <div class="btns" style="display:flex;gap:8px;flex-wrap:wrap;margin:6px 0">
    <button id="jaAna" style="background:var(--acc);color:#fff" onclick="jaAnalyze()">🧠 Analizza con Claude</button>
    <button onclick="fixDlg({target_kind:'job',target:JA.job})">✔ Ho fatto una modifica, misura l'effetto</button>
    <button onclick="jaPlans()">📐 Piani e statistiche (live)</button>
    <button onclick="navigator.clipboard.writeText('Analizza il job SQL Agent ${esc(d.job).replace(/'/g, '')} con il tool get_job_analysis e dimmi come migliorarlo.')">copia prompt per Claude Desktop</button></div>
  <div id="jaClaude">${claudeBox(d)}</div>
  ${d.recommendations.length ? '<h3>Cosa fare</h3>' + d.recommendations.map(x => recHtml(x, false)).join('') : ''}
  <h3>Storico esecuzioni <span class="mut" style="text-transform:none">una riga per esecuzione; clic su una riga per i passi</span></h3><div id="jaHist" class="mut">Carico…</div>
  <h3>Esecuzioni nel tempo <span class="mut" style="text-transform:none">(rosso = fallita, arancio = anomala; clic su un punto per i dettagli)</span></h3>
  <div class="chart" style="height:220px"><canvas id="jaChart"></canvas></div><div id="jaRun" class="mut" style="margin-top:6px"></div>
  <h3>Passi</h3>${stepsHtml(d)}
  <div class="chart" style="height:200px;margin-top:8px"><canvas id="jaStack"></canvas></div>
  <h3>Sovrapposizioni con altri job</h3>${overlapsHtml(d)}
  <h3>Risorse e attese <span class="mut" style="text-transform:none">(da campioni ogni 5 s, disponibili per le esecuzioni dopo l'attivazione del monitor)</span></h3>${resHtml(d)}
  <h3>Blocchi</h3>${blockHtml(d)}
  <h3>Integrazioni</h3>${integHtml(d)}
  <h3>Pianificazione e collegamenti</h3><div>${sched}</div>
  <div class="card" style="margin:8px 0"><h2>🔮 E se lo spostassi?</h2><div class="tools"><label>Nuovo orario di avvio <input type="time" id="jaSimT" value="${(def.schedules && def.schedules[0] && def.schedules[0].start) || '03:00'}"></label>
    <button onclick="jaSim()">Simula</button><span class="mut">stima dallo storico degli ultimi ${d.days} giorni</span></div><div id="jaSim"></div></div>
  <div class="mut" style="margin-top:4px">${d.started_by && d.started_by.length ? 'Avviato da: ' + d.started_by.map(esc).join(', ') + '. ' : ''}${d.starts_jobs && d.starts_jobs.length ? 'Avvia: ' + d.starts_jobs.map(esc).join(', ') + '.' : ''}</div>
  ${(def.steps || []).length ? '<details style="margin-top:6px"><summary class="mut">Comandi dei passi</summary>' + def.steps.map(s => `<div style="margin:6px 0"><b>${s.step_id}. ${esc(s.step_name)}</b> <span class="mut">${esc(s.subsystem || '')} · ${esc(s.database || '')}${(s.procedures || []).length ? ' · procedure: ' + s.procedures.map(esc).join(', ') : ''}</span><pre class="mono">${esc((s.command || '').slice(0, 1500))}</pre></div>`).join('') + '</details>' : ''}
  <div id="jaPlans"></div>`;
  jaChart(d); jaStackChart(d); jaHistLoad(d.job);
}

function integHtml(d) {
  const i = d.integrations || {}, q = i.querystore || {}, s = i.ssis;
  let h = '<div>';
  if (!q.checked) h += '<div class="mut">Query Store: non ancora controllato (la prima lettura avviene entro qualche minuto dall\'avvio e poi ogni 6 ore).</div>';
  else if (!q.enabled_dbs.length) h += '<div class="mut">Query Store: non è attivo su nessun database, quindi non posso confrontare i piani nel tempo. Si abilita per database con <code>ALTER DATABASE … SET QUERY_STORE = ON</code> (consuma poco spazio).</div>';
  else h += `<div class="mut">Query Store attivo su: ${q.enabled_dbs.map(esc).join(', ')}.</div>` + (q.regressions.length ? q.regressions.map(r => `<div class="act"><b>${esc(r.db)}.${esc(r.obj || '')}</b> piano ${r.slow_plan}: ${fs(r.slow_ms / 1000)} contro ${fs(r.best_ms / 1000)} con il piano ${r.best_plan} <span class="mut">(${r.slow_execs} esec., ultimo ${esc(r.last_seen)})</span><pre class="mono">${esc((r.stmt || '').slice(0, 400))}</pre></div>`).join('') : '<div class="mut">Nessuna regressione di piano per le procedure di questo job.</div>');
  if (s) {
    h += '<div style="margin-top:6px"><b>SSIS</b> ' + (s.available ? '' : `<span class="mut">catalogo non disponibile: ${esc(s.reason)}</span>`) + '</div>';
    if (s.available) h += Object.entries(s.packages).map(([p, st]) => st ? `<div class="act"><b>${esc(p)}</b> <span class="mut">${esc(st.folder || '')}/${esc(st.project || '')}</span> · ${st.runs} esec., ${st.failed} fallite, mediana ${fs(st.median_s)}, ultima ${esc(st.last_status)} (${esc(st.last_start)})
      ${(st.top_components || []).map(c => `<div class="mut">${pctf(c.share)} · ${esc(c.path)} (media ${fs(c.avg_s)})</div>`).join('')}${(st.last_errors || []).map(e => `<div class="tag bad">${esc(e.source || '')}: ${esc((e.message || '').slice(0, 200))}</div>`).join('')}</div>` : `<div class="mut">${esc(p)}: nessuna esecuzione nel catalogo (forse gira da file)</div>`).join('');
  }
  return h + '</div>';
}
async function jaSim() {
  const t = $('jaSimT').value, el = $('jaSim'); el.innerHTML = '<div class="empty">Calcolo…</div>';
  try {
    const r = await get('/api/jobanalysis/simulate?job=' + encodeURIComponent(JA.job) + '&days=' + JA.days + '&start=' + encodeURIComponent(t));
    const tab = l => l.length ? '<table><tr><th>Job</th><th>Giorni in parallelo</th><th>Minuti medi</th></tr>' + l.slice(0, 8).map(x => `<tr><td>${esc(x.job)}</td><td class="num">${x.days}</td><td class="num">${x.avg_overlap_min.toFixed(0)}</td></tr>`).join('') + '</table>' : '<div class="mut">nessuna sovrapposizione</div>';
    el.innerHTML = `<div style="margin:6px 0"><b>Avvio ${r.start}</b>: finisce alle ${r.ends_median}${r.next_day ? ' (giorno dopo)' : ''} (mediana) o alle ${r.ends_p95} (p95).
      <span class="tag ${r.proposed_overlap_days < r.current_overlap_days ? 'save' : r.proposed_overlap_days > r.current_overlap_days ? 'bad' : ''}">${esc(r.verdict)}: ${r.current_overlap_days} → ${r.proposed_overlap_days} giorni-sovrapposizione</span></div>
      <div class="grid2"><div><div class="mut">Oggi</div>${tab(r.current)}</div><div><div class="mut">Con il nuovo orario</div>${tab(r.proposed)}</div></div>
      <div class="mut">CPU media alle ore ${Object.entries(r.cpu_at_hours).map(([h, c]) => h + ':00 = ' + (c == null ? '–' : c + '%')).join(', ')}. ${esc(r.note)}</div>`;
  } catch (e) { el.innerHTML = '<div class="tag bad">' + esc(e.message) + '</div>'; }
}

function claudeBox(d) {
  const c = d.claude;
  const st = d.claude_state === 'running' || d.claude_state === 'queued' ? '<div class="mut">⏳ Claude sta analizzando… (può richiedere qualche minuto)</div>' : '';
  if (!c) return st || '<div class="mut">Claude non è ancora stato interpellato per questo job: parte solo se premi «Analizza con Claude».</div>';
  const acts = (d.claude_actions || []).map(a => `<div class="act"><b>${esc(a.label)}</b> <span class="mut">${esc(a.type)}</span><div>${esc(a.why)}</div>${a.sql ? `<pre>${esc(a.sql)}</pre><button onclick="navigator.clipboard.writeText(${JSON.stringify(a.sql).replace(/"/g, '&quot;')})">copia SQL</button>` : ''}</div>`).join('');
  return st + `<div class="card" style="margin:8px 0"><h2>🧠 Analisi Claude <span class="mut">${fmtDT(c.ts)} · ${esc(c.source || '')}</span></h2>
    ${c.root_cause ? `<div><b>Causa:</b> ${esc(c.root_cause)}</div>` : ''}${c.resolution ? `<div><b>Cosa fare:</b> ${esc(c.resolution)}</div>` : ''}
    <div class="mono" style="margin-top:6px">${esc(c.analysis)}</div>${acts}</div>`;
}

async function jaAnalyze() {
  const job = JA.job, b = $('jaAna');
  b.disabled = true; b.textContent = '⏳ Claude sta analizzando…';
  const r = await fetch('/api/jobanalysis/analyze?job=' + encodeURIComponent(job), {method: 'POST'});
  if (!r.ok) { const e = await r.json().catch(() => ({detail: r.status})); qoaAlert('Claude non disponibile: ' + (e.detail || e.error)); b.disabled = false; b.textContent = '🧠 Analizza con Claude'; return; }
  const poll = async () => {
    if (JA.job !== job || !jaDlg.open) return;
    const st = await get('/api/analyzer'); renderClaude(st);
    const j = st.jobs.find(x => x.key === 'job:' + job);
    if (j && j.status === 'done') { const d = await get('/api/jobanalysis/detail?days=' + JA.days + '&job=' + encodeURIComponent(job)); JA.detail = d; $('jaClaude').innerHTML = claudeBox(d); b.disabled = false; b.textContent = '🧠 Richiedi di nuovo'; return; }
    if (j && j.status === 'error') { $('jaClaude').innerHTML = '<div class="tag bad">Errore: ' + esc(j.error) + '</div>'; b.disabled = false; b.textContent = '🧠 Riprova'; return; }
    setTimeout(poll, 3000);
  };
  poll();
}

async function jaPlans() {
  const el = $('jaPlans'); el.innerHTML = '<div class="empty">Leggo piani e statistiche dal server…</div>';
  try {
    const p = await get('/api/jobanalysis/plans?job=' + encodeURIComponent(JA.job));
    if (p.error) { el.innerHTML = '<h3>Piani e statistiche</h3><div class="mut">' + esc(p.error) + '</div>'; return; }
    el.innerHTML = '<h3>Piani e statistiche (cumulativi dall\'ultima compilazione del piano)</h3>' +
      (p.note && !p.procedure_stats.length ? `<div class="mut">${esc(p.note)}</div>` : '') +
      (p.errors || []).map(e => `<div class="tag bad">${esc(e)}</div>`).join('') +
      (p.procedure_stats.length ? '<table><tr><th>Procedura</th><th>Esec.</th><th>CPU tot.</th><th>Tempo tot.</th><th>Letture logiche</th><th>Letture fisiche</th><th>Ultima</th><th>Max</th><th>Piano dal</th></tr>' +
        p.procedure_stats.map(x => `<tr><td>${esc(x.db)}.${esc(x.obj)}</td><td class="num">${fmtN(x.execution_count)}</td><td class="num">${fs(x.total_cpu_ms / 1000)}</td><td class="num">${fs(x.total_elapsed_ms / 1000)}</td><td class="num">${big(x.total_logical_reads)}</td><td class="num">${big(x.total_physical_reads)}</td><td class="num">${fs(x.last_elapsed_ms / 1000)}</td><td class="num">${fs(x.max_elapsed_ms / 1000)}</td><td>${esc(x.cached_time || '')}</td></tr>`).join('') + '</table>' : '') +
      (p.statements.length ? '<h3>Istruzioni più costose</h3>' + p.statements.map(s => `<div class="act"><b>${esc(s.db || '')}.${esc(s.obj || '')}</b> <span class="mut">${fmtN(s.execution_count)} esec. · ${fs(s.total_elapsed_ms / 1000)} · ${big(s.total_logical_reads)} letture · ${big(s.total_physical_reads)} fisiche${s.total_spills ? ' · spill ' + big(s.total_spills) : ''}</span>
        <pre class="mono">${esc(s.stmt || '')}</pre>${s.plan ? `<details><summary class="mut">riepilogo piano</summary><pre class="mono">${esc(JSON.stringify(s.plan, null, 1).slice(0, 3000))}</pre></details>` : ''}${s.plan_error ? '<div class="mut">' + esc(s.plan_error) + '</div>' : ''}</div>`).join('') : '');
  } catch (e) { el.innerHTML = '<div class="tag bad">' + esc(e.message) + '</div>'; }
}

function stepsHtml(d) {
  if (!d.steps.length) return '<div class="mut">Nessun dato sui passi nel periodo.</div>';
  return '<table><tr><th>#</th><th>Passo</th><th>Media</th><th>Mediana</th><th>p95</th><th>Max</th><th>Quota del tempo</th><th>Ultimi 7 gg</th><th>Errori</th></tr>' + d.steps.map(s => `<tr><td>${s.step_id}</td><td>${esc(s.name)}</td><td class="num">${fs(s.avg_s)}</td><td class="num">${fs(s.median_s)}</td><td class="num">${fs(s.p95_s)}</td><td class="num">${fs(s.max_s)}</td>
    <td><span class="share" style="width:${Math.round(s.share * 120)}px"></span> ${pctf(s.share)}</td><td class="num" style="color:${s.trend_pct > 0.25 ? 'var(--crit)' : 'inherit'}">${pctf(s.trend_pct, true)}</td>
    <td>${s.fails ? `<span class="tag bad">${s.fails}</span> <span class="mut">${esc(((s.last_error || {}).message || '').slice(0, 160))}</span>` : ''}</td></tr>`).join('') + '</table>';
}
function overlapsHtml(d) {
  if (!d.overlaps.length) return '<div class="mut">Nel periodo non si sovrappone ad altri job per più di un minuto.</div>';
  return '<table><tr><th>Job in parallelo</th><th>Volte</th><th>Durata insieme</th><th>Durata da solo</th><th>Differenza</th></tr>' + d.overlaps.map(o => `<tr><td><a href="#" onclick="jaOpen(${JSON.stringify(o.job).replace(/"/g, '&quot;')});return false">${esc(o.job)}</a></td><td class="num">${o.runs}</td><td class="num">${fs(o.median_with_s)}</td><td class="num">${fs(o.median_alone_s)}</td>
    <td class="num" style="color:${o.slowdown_pct > 0.3 ? 'var(--crit)' : 'inherit'}">${pctf(o.slowdown_pct, true)}</td></tr>`).join('') + '</table><div class="mut">Il confronto non prova la causa: due job possono slittare insieme per altri motivi (es. più dati).</div>';
}
function resHtml(d) {
  const r = d.resources;
  if (!r.runs_with_data) return '<div class="mut">Ancora nessun campione per questo job (il monitor raccoglie dalla sua attivazione).</div>';
  return `<div class="mut">${r.runs_with_data} esecuzioni con dati · database: ${(r.dbs || []).map(esc).join(', ')}</div>` +
    (r.waits.length ? '<table><tr><th>Attesa</th><th>Tipo</th><th>Tempo / esec.</th><th>Quota</th></tr>' + r.waits.map(w => `<tr><td>${esc(w.wait)}</td><td>${esc(w.label)}</td><td class="num">${fs(w.s)}</td><td><span class="share" style="width:${Math.round(w.share * 120)}px"></span> ${pctf(w.share)}</td></tr>`).join('') + '</table>' : '') +
    (r.objects.length ? '<div class="mut" style="margin-top:6px">Dove passa il tempo (quota dei campioni):</div><table>' + r.objects.map(o => `<tr><td class="mono">${esc(o.name)}</td><td class="num">${pctf(o.share)}</td></tr>`).join('') + '</table>' : '') +
    (d.statements.length ? '<details style="margin-top:6px"><summary class="mut">Istruzioni viste nei campioni</summary><table>' + d.statements.map(s => `<tr><td>${esc(s.db || '')}</td><td>${esc(s.obj || '')}</td><td class="mono">${esc((s.stmt || '').slice(0, 220))}</td><td class="num">${s.samples}×</td><td class="num">${fs(s.max_elapsed_ms / 1000)}</td><td class="num">${big(s.max_reads)}</td></tr>`).join('') + '</table></details>' : '');
}
function blockHtml(d) {
  const h = d.blocking_as_head, v = d.blocking_as_victim;
  if (!h.length && !v.length) return '<div class="mut">Nessun blocco registrato nel periodo.</div>';
  return (h.length ? '<div><b>Ha bloccato altri</b> (' + h.length + ')</div><table>' + h.map(b => `<tr class="clk" onclick="eventDetail(${b.id})"><td>${fmtDT(b.first_seen)}</td><td class="num">${fmtD(b.max_wait_ms)}</td><td class="num">${b.max_blocked} sessioni</td><td>${esc(b.root_cause || '')}</td></tr>`).join('') + '</table>' : '') +
    (v.length ? '<div style="margin-top:6px"><b>È stato bloccato da</b> (' + v.length + ')</div><table>' + v.map(b => `<tr class="clk" onclick="eventDetail(${b.id})"><td>${fmtDT(b.first_seen)}</td><td>${esc(b.head_program || '')} <span class="mut">${esc(b.head_login || '')}</span></td><td class="num">${fmtD(b.max_wait_ms)}</td></tr>`).join('') + '</table>' : '');
}

function jaChart(d) {
  const mk = f => d.runs.filter(f).map(r => ({x: r.start, y: r.dur_s / 60, r}));
  const okr = mk(r => r.status === 1 && !r.outlier), out = mk(r => r.outlier), bad = mk(r => r.status === 0), oth = mk(r => r.status !== 1 && r.status !== 0);
  const ds = [{label: 'ok', data: okr, backgroundColor: '#3fb27f'}, {label: 'anomale', data: out, backgroundColor: '#e0a526', pointRadius: 5},
    {label: 'fallite', data: bad, backgroundColor: '#e5534b', pointRadius: 5, pointStyle: 'triangle'}, {label: 'altro', data: oth, backgroundColor: '#8493a3'}];
  if (d.median_s) ds.push({type: 'line', label: 'mediana', data: [{x: d.now - d.days * 86400, y: d.median_s / 60}, {x: d.now, y: d.median_s / 60}], borderColor: '#4f9cf9', borderDash: [5, 4], pointRadius: 0, borderWidth: 1});
  if (d.p95_s) ds.push({type: 'line', label: 'p95', data: [{x: d.now - d.days * 86400, y: d.p95_s / 60}, {x: d.now, y: d.p95_s / 60}], borderColor: '#9b7cf6', borderDash: [2, 3], pointRadius: 0, borderWidth: 1});
  if (charts.jaChart) { charts.jaChart.destroy(); }
  charts.jaChart = new Chart($('jaChart'), {type: 'scatter', data: {datasets: ds}, options: {maintainAspectRatio: false, animation: false, parsing: false,
    scales: {x: {type: 'linear', min: d.now - d.days * 86400, max: d.now, ticks: {maxTicksLimit: 8, callback: v => new Date(v * 1000).toLocaleDateString('it-IT', {day: '2-digit', month: '2-digit'})}}, y: {beginAtZero: true, title: {display: true, text: 'minuti'}}},
    plugins: {legend: {labels: {boxWidth: 10}}, tooltip: {callbacks: {title: it => it.length ? fmtDT(it[0].parsed.x) : '', label: c => c.raw.r ? fs(c.raw.r.dur_s) + (c.raw.r.overlaps.length ? ' · con ' + c.raw.r.overlaps.join(', ') : '') : ''}}},
    onClick: (ev, els) => { if (!els.length) return; const r = els[0].element.$context.raw.r; if (r) jaRunInfo(r); }}});
}
function jaRunInfo(r) {
  $('jaRun').innerHTML = `<b>${fmtDT(r.start)}</b> → ${fmtDT(r.end)} · ${fs(r.dur_s)} · ${esc(r.status_text)}${r.invoked_by ? ' · avviato da ' + esc(r.invoked_by) : ''}${r.overlaps.length ? ' · in parallelo con <b>' + r.overlaps.map(esc).join(', ') + '</b>' : ''}` +
    (r.cpu_s != null ? ` · CPU ${fs(r.cpu_s)} · letture ${big(r.reads)} · bloccato ${fs(r.blocked_s)}${r.coverage != null && r.coverage < 0.6 ? ' <span class="tag warn">dati parziali (' + pctf(r.coverage) + ')</span>' : ''}` : ' · senza campioni di risorse') +
    (r.message ? `<div class="mono">${esc(r.message)}</div>` : '');
}
function jaStackChart(d) {
  const ids = [...new Set(d.step_stack.flatMap(r => Object.keys(r.steps)))].sort((a, b) => a - b);
  if (charts.jaStack) { charts.jaStack.destroy(); delete charts.jaStack; }
  if (!ids.length) { $('jaStack').parentElement.style.display = 'none'; return; }
  $('jaStack').parentElement.style.display = '';
  const names = Object.fromEntries(d.steps.map(s => [s.step_id, s.name]));
  charts.jaStack = new Chart($('jaStack'), {type: 'bar', data: {labels: d.step_stack.map(r => new Date(r.start * 1000).toLocaleDateString('it-IT', {day: '2-digit', month: '2-digit'}) + ' ' + new Date(r.start * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'})),
    datasets: ids.map((id, i) => ({label: id + '. ' + (names[id] || ''), data: d.step_stack.map(r => (r.steps[id] || 0) / 60), backgroundColor: PAL[i % PAL.length]}))},
    options: {maintainAspectRatio: false, animation: false, scales: {x: {stacked: true, ticks: {maxTicksLimit: 10}}, y: {stacked: true, title: {display: true, text: 'minuti per passo (ultime 60 esecuzioni)'}}}, plugins: {legend: {labels: {boxWidth: 10}}}}});
}
jaDlg.addEventListener('close', () => { JA.stack = []; JA.job = null; try { history.replaceState(null, '', '#analisi-job'); } catch (e) {} });
{ const m = /^#analisi-job(?:\/(.+))?$/.exec(location.hash); if (m) { showTab('ja'); if (m[1]) setTimeout(() => jaOpen(decodeURIComponent(m[1]), true), 400); } }

// ---- per-run history of a job (table with statistics, comparison with the normal duration, steps, linked incidents)
let JH = {data: null, filter: 'all', open: null};
async function jaHistLoad(job) {
  JH = {data: null, filter: 'all', open: null};
  try { JH.data = await get('/api/jobanalysis/runs?job=' + encodeURIComponent(job) + '&days=' + (JA.days || 30)); jaHistRender(); }
  catch (e) { $('jaHist').innerHTML = 'Impossibile caricare lo storico: ' + esc(e.message); }
}
const VERD = {'più lenta del normale': 'bad', 'più veloce del normale': 'save', 'nella norma': '', 'senza riferimento': ''};
function jaHistRender() {
  const d = JH.data, s = d.summary;
  let rows = d.runs;
  if (JH.filter === 'fail') rows = rows.filter(r => r.status === 0);
  if (JH.filter === 'slow') rows = rows.filter(r => r.verdict === 'più lenta del normale');
  const head = `<div class="tools"><span class="tag">${d.count} esecuzioni in ${d.days} gg</span><span class="tag save">${s.ok} ok</span><span class="tag ${s.failed ? 'bad' : ''}">${s.failed} fallite</span><span class="tag ${s.slow ? 'warn' : ''}">${s.slow} più lente del normale</span>
    <span class="tag">min ${fs(s.min_s)} · mediana ${fs(s.median_s)} · max ${fs(s.max_s)}</span>
    <label>Mostra <select onchange="JH.filter=this.value;jaHistRender()"><option value="all"${JH.filter === 'all' ? ' selected' : ''}>tutte</option><option value="fail"${JH.filter === 'fail' ? ' selected' : ''}>solo fallite</option><option value="slow"${JH.filter === 'slow' ? ' selected' : ''}>solo più lente del normale</option></select></label>
    <button onclick="jaHistCsv()">CSV</button></div>`;
  if (!rows.length) { $('jaHist').innerHTML = head + '<div class="empty">Nessuna esecuzione con questo filtro.</div>'; return; }
  $('jaHist').innerHTML = head + '<div class="scroll" style="max-height:420px"><table><tr><th>Inizio</th><th>Fine</th><th>Durata</th><th>Esito</th><th>Normale per quel giorno/ora</th><th>Differenza</th><th>Avviato da</th><th>CPU</th><th>Letture</th><th>Bloccato</th><th>In parallelo</th><th>Note</th></tr>' +
    rows.map(r => {
      const pct = r.vs_expected_pct, st = r.status === 1 ? 'save' : r.status === 0 ? 'bad' : 'warn';
      const notes = [r.failed_steps.length ? `<span class="tag bad">step falliti: ${r.failed_steps.map(x => esc(x.step_id + '. ' + x.name)).join(', ')}</span>` : '',
        ...r.incidents.map(i => `<a href="#" class="tag warn" onclick="jaHistInc(${i.id});return false" title="${esc(i.title)}">incidente #${i.id}</a>`)].join(' ');
      return `<tr class="clk" onclick="JH.open=JH.open===${r.id}?null:${r.id};jaHistRender()"><td>${fmtDT(r.start)}</td><td>${r.end ? fmtDT(r.end) : '–'}</td><td class="num"><b>${fs(r.dur_s)}</b></td>
        <td><span class="tag ${st}">${esc(r.status_text)}</span>${r.retries ? ` <span class="tag warn">${r.retries} retry</span>` : ''}</td>
        <td class="num">${r.expected_s != null ? fs(r.expected_s) + ` <span class="mut" title="${esc(r.basis)}, ${r.runs_basis} esecuzioni">ⓘ</span>` : '–'}</td>
        <td class="num">${pct == null ? '–' : `<span class="tag ${VERD[r.verdict]}">${pct > 0 ? '+' : ''}${(pct * 100).toFixed(0)}%</span>`}</td>
        <td>${esc(r.invoked_by || '')}</td><td class="num">${r.cpu_s != null ? fs(r.cpu_s) : '–'}</td><td class="num">${big(r.reads)}</td><td class="num">${r.blocked_s ? fs(r.blocked_s) : '–'}</td>
        <td>${r.overlaps.slice(0, 3).map(esc).join(', ')}${r.overlaps.length > 3 ? ' +' + (r.overlaps.length - 3) : ''}</td><td>${notes}</td></tr>` +
        (JH.open === r.id ? `<tr><td colspan="12" style="background:var(--bg)">${jaHistSteps(r)}</td></tr>` : '');
    }).join('') + '</table></div>';
}
function jaHistSteps(r) {
  const st = r.steps.length ? '<table><tr><th>Passo</th><th>Durata</th><th>Esito</th><th>Messaggio</th></tr>' + r.steps.map(x =>
    `<tr><td>${x.step_id}. ${esc(x.name)}</td><td class="num">${fs(x.dur_s)}</td><td><span class="tag ${x.status === 1 ? 'save' : x.status === 0 ? 'bad' : 'warn'}">${esc(x.status_text)}</span></td><td class="mut" style="font-size:12px">${esc((x.message || '').slice(0, 300))}</td></tr>`).join('') + '</table>'
    : '<div class="mut">Nessun dettaglio dei passi per questa esecuzione.</div>';
  return `<div style="padding:6px 8px">${r.message ? `<div style="color:var(--crit);margin-bottom:6px">${esc(r.message.slice(0, 500))}</div>` : ''}${st}
    ${r.overlaps.length ? `<div class="mut" style="margin-top:6px">In parallelo: ${r.overlaps.map(esc).join(', ')}</div>` : ''}</div>`;
}
function jaHistInc(id) { jaDlg.close(); showTab('inc'); incOpen(id); }
function jaHistCsv() {
  const d = JH.data, q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  const lines = [['inizio', 'fine', 'durata_s', 'esito', 'normale_s', 'differenza_pct', 'verdetto', 'avviato_da', 'cpu_s', 'letture', 'bloccato_s', 'in_parallelo', 'step_falliti'].join(';')].concat(d.runs.map(r =>
    [new Date(r.start * 1000).toISOString(), r.end ? new Date(r.end * 1000).toISOString() : '', r.dur_s, r.status_text, r.expected_s, r.vs_expected_pct == null ? '' : (r.vs_expected_pct * 100).toFixed(1), r.verdict, r.invoked_by, r.cpu_s, r.reads, r.blocked_s, r.overlaps.join(','), r.failed_steps.map(x => x.name).join(',')].map(q).join(';')));
  const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob(['\ufeff' + lines.join('\n')], {type: 'text/csv'})); a.download = 'storico_' + d.job + '.csv'; a.click();
}

async function jaResync() {
  const d = await qoaPrompt('Quanti giorni di storico rileggere dal server? (vuoto = quelli impostati, di solito 120)', '');
  if (d === null) return;
  const r = await post('/api/jobanalysis/resync', {days: +d || 0});
  $('jaSync').innerHTML += ' <span class="tag warn">' + esc(r.note || 'avviata') + '</span>';
  setTimeout(() => jaLoad(), 20000);
}
