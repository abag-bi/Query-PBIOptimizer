// v6.0: diagnosis with Claude from an incident, dependency map, capacity / what-if, long-term history settings.
const kindIcon = {job: '⏱', procedure: '⚙', table: '🗄', view: '👁', function: 'ƒ', package: '📦', cube: '🧊', trigger: '⚡'};
const kTag = k => `<span class="tag">${kindIcon[k] || ''} ${esc(k)}</span>`;
const rawPost = async (u, b) => { const r = await fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})}); const j = await r.json().catch(() => ({})); return {ok: r.ok, status: r.status, j}; };

// ---------------------------------------------------------------- 1) diagnosis with Claude (only on request)
function incDiagHtml(x) {
  const job = x.diagnosis_job, d = x.diagnosis;
  let body = '';
  if (job && (job.status === 'queued' || job.status === 'running')) {
    body = '<p>⏳ Claude sta analizzando l\'incidente (legge i dati in sola lettura, può servire qualche minuto)…</p>';
  } else {
    if (d) {
      const acts = (x.diagnosis_actions || []).map((a, i) => {
        if (a.type === 'kill_session') return `<div style="margin:6px 0"><button ${x.actions.some(z => z.kind === 'kill' && z.enabled) || true ? '' : 'disabled'} onclick="incDiagKill(${a.session_id})">${esc(a.label || 'Termina sessione ' + a.session_id)}…</button> <span class="mut">${esc(a.why || '')}</span></div>`;
        if (a.type === 'sql') return `<div style="margin:6px 0"><b>${esc(a.label)}</b> <span class="mut">da eseguire a mano: ${esc(a.why || '')}</span><pre style="white-space:pre-wrap;margin:4px 0">${esc(a.sql)}</pre></div>`;
        return `<div style="margin:6px 0">📝 <b>${esc(a.label)}</b> <span class="mut">${esc(a.why || '')}</span></div>`;
      }).join('');
      body = `<div class="rec"><div class="rt">${esc(d.root_cause || '')}</div><div style="white-space:pre-wrap;margin:6px 0">${esc(d.analysis)}</div><div class="ra">${esc(d.resolution || '')}</div>
        <div class="mut" style="font-size:12px">Analisi di Claude · ${fmtDT(d.ts)} · ${esc(d.source)}</div></div>${acts ? '<h3>Azioni suggerite da Claude <span class="mut" style="text-transform:none">solo proposte: ogni azione chiede anteprima e conferma</span></h3>' + acts : ''}`;
    }
    if (job && job.status === 'error') body += `<div class="banner bad">${esc(job.error || 'Analisi non riuscita')}</div>`;
    body += `<p><button onclick="incDiagGo(${x.id})">${d ? '↻ Rianalizza con Claude' : '🤖 Diagnosi con Claude'}</button> <span class="mut">Solo su tua richiesta. Claude legge i dati del monitor in sola lettura; non esegue nulla.</span></p>`;
  }
  return `<h3>Diagnosi con Claude</h3><div id="incDiag">${body}</div>`;
}
async function incDiagGo(id) {
  $('incDiag').innerHTML = '<p>Invio la richiesta…</p>';
  const r = await rawPost('/api/incidents/' + id + '/diagnose');
  if (!r.ok) { $('incDiag').innerHTML = `<div class="banner bad">${esc(r.j.detail || 'Richiesta non riuscita')}</div>`; return; }
  const x = await get('/api/incidents/' + id); INC.cur = x; $('incDiag').outerHTML = incDiagHtml(x).replace('<h3>Diagnosi con Claude</h3>', ''); incDiagPoll(x);
}
function incDiagPoll(x) {
  clearInterval(window._diagT);
  const job = x.diagnosis_job;
  if (!job || !(job.status === 'queued' || job.status === 'running')) return;
  window._diagT = setInterval(async () => {
    if (!incDlg.open || !$('incDiag')) { clearInterval(window._diagT); return; }
    try {
      const y = await get('/api/incidents/' + x.id);
      const st = y.diagnosis_job && y.diagnosis_job.status;
      if (st !== 'queued' && st !== 'running') { clearInterval(window._diagT); INC.cur = y; $('incDiag').parentElement.innerHTML = incDiagHtml(y); }
    } catch (e) { clearInterval(window._diagT); }
  }, 4000);
}
function incDiagKill(sid) { incActionDlg('kill', {session_id: sid}, INC.cur.id); }

// ---------------------------------------------------------------- 3) dependency map
async function depLoad() {
  try {
    const d = await get('/api/deps?q=' + encodeURIComponent($('depQ').value) + '&kind=' + $('depKind').value);
    const k = d.summary.kinds || {};
    $('depSum').innerHTML = d.summary.nodes ? `${d.summary.nodes} oggetti · ${d.summary.edges} collegamenti · ` + Object.entries(k).map(([a, n]) => `${n} ${a}`).join(', ') + (d.ts ? ` · letta ${fmtDT(d.ts)}` : '') +
      (Object.keys(d.errors || {}).length ? ` · <span class="tag warn">database non letti: ${Object.keys(d.errors).slice(0, 4).map(esc).join(', ')}</span>` : '') : 'La mappa si costruisce dopo la prima lettura delle definizioni dei job e delle dipendenze dal server.';
    $('depList').innerHTML = d.nodes.length ? '<table><tr><th>Oggetto</th><th>Tipo</th><th>Lo usano</th><th>Usa</th></tr>' + d.nodes.map(n =>
      `<tr class="clk" onclick="depOpen('${esc(n.id).replace(/'/g, '&#39;')}')"><td><b>${esc(n.label)}</b></td><td>${kTag(n.kind)}</td><td class="num">${n.used_by}</td><td class="num">${n.uses}</td></tr>`).join('') + '</table>' : '<div class="empty">Nessun oggetto trovato.</div>';
  } catch (e) { $('depList').innerHTML = '<div class="empty">Non disponibile: ' + esc(e.message) + '</div>'; }
}
async function depOpen(id) {
  $('depImpact').innerHTML = 'Carico…';
  const r = await get('/api/deps/impact?node=' + encodeURIComponent(id));
  const grp = (arr) => { const by = {}; arr.forEach(a => (by[a.kind] = by[a.kind] || []).push(a)); return Object.entries(by).map(([k, v]) => `<div style="margin:4px 0">${kTag(k)} ` + v.map(a => `<a href="#" onclick="depOpen('${esc(a.id).replace(/'/g, '&#39;')}');return false">${esc(a.label)}</a>${a.distance > 1 ? ` <span class="mut">(via ${esc(a.via || '')})</span>` : ''}`).join(' · ') + '</div>').join(''); };
  const n = r.node;
  $('depImpact').innerHTML = `<p>${kTag(n.kind)} <b>${esc(n.label)}</b>${(n.schedules || []).length ? ` <span class="mut">${esc(n.schedules.join('; '))}</span>` : ''}</p>
    <h3>Se si ferma o è in ritardo, sono coinvolti</h3>${r.affects.length ? grp(r.affects) : '<div class="mut">Nessuno dipende da questo oggetto (in base alle informazioni lette).</div>'}
    ${r.affected_cubes.length ? `<div class="banner warn">🧊 Cubi che resterebbero con dati vecchi: ${r.affected_cubes.map(esc).join(', ')}</div>` : ''}
    <h3>Da cosa dipende</h3>${r.depends_on.length ? grp(r.depends_on) : '<div class="mut">Nessuna dipendenza nota.</div>'}
    ${r.shared_tables_with.length ? '<h3>Job che lavorano sulle stesse tabelle</h3>' + r.shared_tables_with.map(s => `<div style="margin:4px 0"><b>${esc(s.job)}</b> <span class="mut">${s.tables.map(esc).join(', ')}</span></div>`).join('') + '<p class="mut">Se girano insieme possono rallentarsi o bloccarsi a vicenda.</p>' : ''}
    ${n.kind === 'job' ? `<p><button onclick="showTab('cap');$('wiJob').value='${esc(n.label).replace(/'/g, '&#39;')}'">🧮 Simula uno spostamento di orario</button></p>` : ''}
    <p class="mut" style="font-size:12px">«Usa» significa che l'oggetto lo richiama o lo cita: dal server non si ricava se lo legge o lo scrive, tranne dove il testo del passo lo dice.</p>`;
}

// ---------------------------------------------------------------- 5) capacity / what-if
const miniBars = (arr, max, colorFn) => '<div style="display:flex;gap:2px;align-items:flex-end;height:46px">' + arr.map((v, h) => `<div title="${String(h).padStart(2, '0')}:00 · ${v}" style="flex:1;background:${colorFn(v)};height:${Math.max(2, Math.round(46 * (v || 0) / (max || 1)))}px;border-radius:2px"></div>`).join('') + '</div>';
async function capLoad() {
  try {
    const [jobs, g] = await Promise.all([get('/api/deps?kind=job'), get('/api/capacity/growth')]);
    const cur = $('wiJob').value;
    $('wiJob').innerHTML = jobs.nodes.map(n => `<option>${esc(n.label)}</option>`).join('');
    if (cur) $('wiJob').value = cur;
    $('capGrow').innerHTML = g.jobs.length ? '<table><tr><th>Job</th><th>Ora</th><th>Per settimana</th><th>Tra 90 giorni</th><th>Crescita</th></tr>' + g.jobs.map(x =>
      `<tr><td><b>${esc(x.job)}</b></td><td class="num">${dm(x.now_s)}</td><td class="num">${x.per_week_s >= 0 ? '+' : ''}${Math.round(x.per_week_s / 60)} min</td><td class="num">${dm(x.in_90d_s)}</td><td><span class="tag ${x.growth_pct > 40 ? 'bad' : x.growth_pct > 15 ? 'warn' : ''}">${x.growth_pct > 0 ? '+' : ''}${x.growth_pct}%</span></td></tr>`).join('') + '</table>' : '<div class="empty">Servono almeno 4 settimane con più esecuzioni per job.</div>';
    const wd = g.profile.jobs_running.weekday, cpu = g.profile.cpu;
    $('capProf').innerHTML = `<div class="mut" style="font-size:12px">Job in esecuzione (media giorni feriali)</div>${miniBars(wd, Math.max(...wd, 1), v => 'var(--acc)')}
      <div class="mut" style="font-size:12px;margin-top:8px">CPU SQL media (%)</div>${miniBars(cpu.map(v => v || 0), 100, v => v > 70 ? 'var(--crit)' : v > 40 ? 'var(--warn,#d9a441)' : 'var(--ok,#3fb27f)')}
      <div class="mut" style="font-size:12px;margin-top:6px">Ore più libere: ${g.profile.free_hours.map(h => String(h).padStart(2, '0') + ':00').join(', ')}</div>`;
  } catch (e) { $('capGrow').innerHTML = '<div class="empty">Non disponibile: ' + esc(e.message) + '</div>'; }
}
async function wiRun() {
  $('wiOut').innerHTML = 'Simulo…';
  const r = await rawPost('/api/whatif', {job: $('wiJob').value, to: $('wiTo').value});
  if (!r.ok) { $('wiOut').innerHTML = `<div class="banner bad">${esc(r.j.detail || 'Errore')}</div>`; return; }
  const w = r.j, col = {migliora: 'save', peggiora: 'bad', attenzione: 'warn', invariato: ''}[w.verdict];
  const side = (x) => `<td class="num">${x.conflicts.length}</td><td class="num">${x.peak_concurrent} <span class="mut">(al peggio ${x.peak_concurrent_worst})</span></td><td class="num">${x.deadline_risks.length}</td><td>${x.job_runs.map(j => j.start + ' → ' + j.ends + ' (p90 ' + j.ends_p90 + ')').join('<br>')}</td>`;
  const bar = (x) => miniBars(x.profile, Math.max(...w.before.profile, ...w.after.profile, 1), v => v >= 3 ? 'var(--crit)' : v == 2 ? 'var(--warn,#d9a441)' : 'var(--acc)');
  $('wiOut').innerHTML = `<p><span class="tag ${col}">${esc(w.verdict)}</span> <b>${esc(w.job)}</b>: ${w.from.join(', ')} → ${w.to.join(', ')}</p>
    ${(w.started_by_jobs || []).length ? `<div class="banner warn">Questo job viene avviato anche da ${w.started_by_jobs.map(esc).join(', ')} (sp_start_job): spostare solo il suo orario potrebbe non bastare.</div>` : ''}
    <table><tr><th></th><th>Sovrapposizioni su stesse tabelle</th><th>Job in parallelo (picco)</th><th>Scadenze a rischio</th><th>Esecuzione del job</th></tr><tr><td><b>Prima</b></td>${side(w.before)}</tr><tr><td><b>Dopo</b></td>${side(w.after)}</tr></table>
    ${w.consumer_order.map(c => `<div class="banner warn">⚠ ${esc(c.job)} alle ${esc(c.starts)}: ${esc(c.note)}</div>`).join('')}
    ${w.after.conflicts.length ? '<h3>Sovrapposizioni dopo lo spostamento</h3>' + w.after.conflicts.map(c => `<div class="mut">${c.from} · ${c.jobs.map(esc).join(' + ')} su ${c.tables.map(esc).join(', ')}</div>`).join('') : ''}
    ${w.after.deadline_risks.map(d => `<div class="banner bad">Scadenza ${esc(d.job)} ${esc(d.deadline)}: fine ${esc(d.ends_median)} (p90 ${esc(d.ends_p90)}) → rischio ${esc(d.risk)}</div>`).join('')}
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:8px"><div><div class="mut" style="font-size:12px">Job in parallelo per ora, prima</div>${bar(w.before)}</div><div><div class="mut" style="font-size:12px">dopo</div>${bar(w.after)}</div></div>
    ${w.schedule ? `<p><button onclick="incActionDlg('job_reschedule',{job:'${esc(w.job).replace(/'/g, '&#39;')}',schedule:'${esc(w.schedule).replace(/'/g, '&#39;')}',to:'${w.to[0]}'},null)">Applica lo spostamento…</button> <span class="mut">anteprima e conferma, con audit</span></p>` : '<p class="mut">Per applicare lo spostamento serve un job con un solo orario giornaliero: fallo a mano in SQL Agent.</p>'}
    <p class="mut" style="font-size:12px">${esc(w.note)}</p>`;
}
async function wiSuggest() {
  $('wiOut').innerHTML = 'Calcolo…';
  const r = await get('/api/whatif/suggest?job=' + encodeURIComponent($('wiJob').value));
  $('wiOut').innerHTML = r.candidates.length ? `<p>Orari migliori per <b>${esc(r.job)}</b> (ora: ${(r.current || []).join(', ')}):</p><table><tr><th>Avvio</th><th>Punteggio</th><th>Sovrapposizioni</th><th>Scadenze</th><th>Ordine produttore/consumatore</th><th>Picco parallelo</th><th>CPU tipica</th><th>Fine (p90)</th><th></th></tr>` +
    r.candidates.map(c => `<tr><td><b>${c.start}</b></td><td class="num">${c.score}</td><td class="num">${c.conflicts}</td><td class="num">${c.deadline_risks}</td><td class="num">${c.consumer_issues}</td><td class="num">${c.peak_concurrent}</td><td class="num">${c.cpu_typical == null ? '–' : c.cpu_typical + '%'}</td><td>${c.ends_p90 || ''}</td><td><button onclick="$('wiTo').value='${c.start}';wiRun()">Simula</button></td></tr>`).join('') + `</table><p class="mut" style="font-size:12px">${esc(r.note)}</p>` : `<div class="empty">${esc(r.note || 'Nessun suggerimento.')}</div>`;
}

// ---------------------------------------------------------------- 7) long-term history (settings panel)
async function histRender() {
  const box = $('histBox'); if (!box) return;
  try {
    const s = await get('/api/archive/status');
    const t = s.target ? `${esc(s.target.kind === 'file' ? 'file' : 'SQL Server')}: <span class="mono">${esc(s.target.where)}</span>${s.target.size_mb != null ? ` (${s.target.size_mb} MB)` : ''}` : '–';
    const c = s.counts ? Object.entries(s.counts).map(([k, v]) => `${esc(k)}: ${v.toLocaleString('it-IT')}`).join(' · ') : '';
    box.innerHTML = `<h3>Stato</h3><table><tr><td>Archivio attivo</td><td><b>${esc(s.backend)}</b> → ${t}</td></tr><tr><td>Ultima copia</td><td>${s.last_sync ? fmtDT(s.last_sync) + ` (${s.last_rows} righe nuove)` : 'non ancora'}</td></tr>
      <tr><td>Righe archiviate (questo server)</td><td>${c || '–'}</td></tr>${s.error ? `<tr><td>Errore</td><td style="color:var(--crit)">${esc(s.error)}</td></tr>` : ''}</table>
      <p><button onclick="histCall('/api/archive/sync','Copio')">⟳ Copia ora</button>
      <button ${s.backend === 'file' ? 'disabled' : ''} onclick="histMigrate('file')">➜ Migra nel file e passa al file</button>
      <button ${s.backend === 'sqlserver' ? 'disabled' : ''} onclick="histMigrate('sqlserver')">➜ Migra in SQL Server e passa a SQL Server</button>
      <button onclick="histRestore()">⤓ Ripristina i job nel database di lavoro</button></p>
      <p class="mut" style="font-size:12px">La migrazione copia tutto nel nuovo archivio, confronta il numero di righe e solo se coincide cambia l'impostazione; il vecchio archivio non viene cancellato. Salva prima le modifiche a questa pagina (server, database, credenziali del nuovo archivio).</p><div id="histMsg"></div>`;
  } catch (e) { box.innerHTML = '<div class="mut">Stato non disponibile: ' + esc(e.message) + '</div>'; }
}
async function histCall(url, label) { $('histMsg').textContent = label + '…'; const r = await rawPost(url); $('histMsg').innerHTML = `<span style="color:${r.ok && r.j.ok !== false ? 'var(--ok,#3fb27f)' : 'var(--crit)'}">${esc(r.ok ? (r.j.ok === false ? r.j.error : 'Fatto.') : (r.j.detail || r.j.error || 'Errore'))}</span>`; histRender(); }
async function histMigrate(to) {
  if (!await qoaConfirm('Migrare tutto lo storico verso «' + (to === 'file' ? 'file' : 'SQL Server') + '» e passare a quello? Il vecchio archivio resta dov\'è.')) return;
  $('histMsg').textContent = 'Migro (può richiedere qualche minuto)…';
  const r = await rawPost('/api/archive/migrate', {to, switch: true});
  if (!r.ok) { $('histMsg').innerHTML = `<span style="color:var(--crit)">${esc(r.j.detail || r.j.error || 'Errore')}</span>`; return; }
  const rows = Object.entries(r.j.tables).map(([k, v]) => `${esc(k)} ${v.source} → ${v.target}`).join(' · ');
  $('histMsg').innerHTML = r.j.ok ? `<span style="color:var(--ok,#3fb27f)">✔ Migrazione completata${r.j.switched ? ' e archivio cambiato' : ''}.</span> <span class="mut">${rows}</span>` : `<span style="color:var(--crit)">Conteggi diversi: nulla è stato cambiato.</span> <span class="mut">${rows}</span>`;
  SET = await get('/api/settings'); histRender();
}
async function histRestore() {
  if (!await qoaConfirm('Rimettere nel database di lavoro le esecuzioni dei job presenti nell\'archivio e mancanti qui?')) return;
  const r = await rawPost('/api/archive/restore'); $('histMsg').innerHTML = r.ok ? `✔ ripristinate ${r.j.restored} righe` : `<span style="color:var(--crit)">${esc(r.j.error || 'Errore')}</span>`;
}
if (location.hash === '#dipendenze') showTab('dep'); else if (location.hash === '#capacita') showTab('cap');

// ---------------------------------------------------------------- 2) plans and indexes
const fmtMs = ms => ms == null ? '–' : ms < 1000 ? Math.round(ms) + ' ms' : ms < 90000 ? (ms / 1000).toFixed(1) + ' s' : (ms / 60000).toFixed(1) + ' min';
async function plLoad() {
  try {
    const d = await get('/api/plans');
    const qs = d.querystore || {};
    $('plReg').innerHTML = (d.regressions || []).length ? (d.regressions).map(r => `<div class="rec"><div class="rt">${esc(r.db)}.${esc(r.obj || 'query ' + r.query_id)} <span class="tag bad">${(r.slow_ms / Math.max(r.best_ms, 1)).toFixed(1)}× più lenta</span>
        <span class="mut">${fmtMs(r.slow_ms)} contro ${fmtMs(r.best_ms)} · ${r.slow_execs} esecuzioni · piano ${r.slow_plan} contro ${r.best_plan} · ultima ${esc(r.last_seen || '')}</span></div>
      ${r.diff ? '<ul style="margin:6px 0">' + r.diff.notes.map(n => `<li>${esc(n)}</li>`).join('') + '</ul>' : (r.diff_error ? `<div class="mut">Confronto dei piani non disponibile: ${esc(r.diff_error)}</div>` : '')}
      <details><summary class="mut">testo della query</summary><pre style="white-space:pre-wrap">${esc(r.stmt || '')}</pre></details>
      <div class="ra">Cosa provare: aggiornare le statistiche della tabella coinvolta (azione guidata), poi eventualmente forzare il piano migliore in Query Store: <code>EXEC sp_query_store_force_plan ${r.query_id}, ${r.best_plan};</code> <span class="mut">(da eseguire a mano, dopo averlo valutato)</span></div></div>`).join('')
      : `<div class="empty">Nessuna regressione di piano. ${(qs.off_dbs || []).length ? 'Query Store è spento su: ' + qs.off_dbs.map(esc).join(', ') + ' (senza Query Store non si possono confrontare i piani).' : ''}</div>`;
    const ix = d.indexes || {};
    const tbl = (rows, extra) => rows && rows.length ? '<table><tr><th>Indice</th><th>Dimensione</th><th>Scritture</th><th></th></tr>' + rows.map(r => `<tr><td><b>${esc(r.idx)}</b><div class="mut" style="font-size:11px">${esc(r.db)}.${esc(r.tbl)} (${esc(r.keycols || '')})${extra(r)}</div></td><td class="num">${r.size_mb >= 1024 ? (r.size_mb / 1024).toFixed(1) + ' GB' : Math.round(r.size_mb) + ' MB'}</td><td class="num">${(r.updates || 0).toLocaleString('it-IT')}</td>
      <td><button data-t="${esc(r.script)}" onclick="navigator.clipboard.writeText(this.dataset.t).then(()=>this.textContent='copiato')">Copia script</button></td></tr>`).join('') + '</table>' : '<div class="empty">Nessuno.</div>';
    const warn = ix.ts ? (ix.reliable ? '' : `<div class="banner warn">Il server è attivo da ${ix.uptime_days == null ? '?' : ix.uptime_days.toFixed(1)} giorni: i contatori d'uso si azzerano al riavvio, servono almeno 7 giorni per dire che un indice non serve.</div>`) : '<div class="mut">Analisi indici non ancora eseguita (si aggiorna ogni 12 ore).</div>';
    $('plUnused').innerHTML = warn + tbl(ix.unused, r => ` · letture: ${r.reads}`) + (ix.unused_mb ? `<div class="mut" style="margin-top:6px">Totale recuperabile: ${(ix.unused_mb / 1024).toFixed(1)} GB</div>` : '');
    $('plRed').innerHTML = tbl(ix.redundant, r => ` · coperto da ${esc(r.covered_by)}`);
    $('plMiss').innerHTML = (d.missing_indexes || []).length ? '<table><tr><th>Tabella</th><th>Uguaglianza</th><th>Disuguaglianza</th><th>Inclusi</th><th>Usi</th><th>Impatto</th></tr>' + d.missing_indexes.map(m => `<tr><td>${esc(m.tbl)}</td><td>${esc(m.equality_columns || '')}</td><td>${esc(m.inequality_columns || '')}</td><td>${esc(m.included_columns || '')}</td><td class="num">${m.uses}</td><td class="num">${(m.impact_pct || 0).toFixed(0)}%</td></tr>`).join('') + '</table><p class="mut" style="font-size:12px">Prima di creare un indice verifica che non ne esista uno simile e valuta il costo sulle scritture.</p>' : '<div class="empty">Nessun indice mancante rilevante.</div>';
  } catch (e) { $('plReg').innerHTML = '<div class="empty">Non disponibile: ' + esc(e.message) + '</div>'; }
}

// ---------------------------------------------------------------- 4) several servers
async function srvLoad() {
  try {
    const d = await get('/api/fleet');
    const LV = {ok: 'save', info: '', warn: 'warn', crit: 'bad'};
    $('srvBox').innerHTML = '<section class="grid2">' + d.servers.map(s => `<div class="card"><h2>${esc(s.name)} ${s.local ? '<span class="tag">questo</span>' : ''} ${s.ok ? `<span class="tag ${LV[(s.summary || {}).level] || ''}">${esc((s.summary || {}).headline || 'ok')}</span>` : '<span class="tag bad">non raggiungibile</span>'}</h2>
      ${s.error ? `<div class="banner bad">${esc(s.error)}</div>` : ''}
      <div class="mut" style="font-size:12px">${s.version ? 'v' + esc(s.version) : ''}${s.collector_age_sec != null ? ' · dati di ' + Math.round(s.collector_age_sec) + ' s fa' : ''}</div>
      ${((s.summary || {}).items || []).map(i => `<div style="margin:3px 0"><span class="tag ${LV[i.level] || ''}">${esc(i.level)}</span> ${esc(i.text)}</div>`).join('')}
      ${(s.incidents || []).length ? '<h3>Incidenti aperti</h3>' + s.incidents.map(i => `<div style="margin:3px 0"><span class="tag ${SEVC[i.severity] || ''}">${esc(i.severity)}</span> ${esc(i.title)} <span class="mut">${hm(i.last_ts)}</span></div>`).join('') : ''}
      ${s.url ? `<p><a href="${esc(s.url)}" target="_blank">↗ Apri la dashboard di ${esc(s.name)}</a></p>` : ''}</div>`).join('') + '</section>' +
      '<div id="srvEdit"></div>';
    srvEditLoad();
  } catch (e) { $('srvBox').innerHTML = '<div class="empty">Non disponibile: ' + esc(e.message) + '</div>'; }
}
// v9: elenco dei server SQL da monitorare (servers.json): QOA avvia un'istanza per ognuno e li mostra qui insieme
let SRVROWS = [];
async function srvEditLoad() {
  const box = $('srvEdit'); if (!box) return;
  if (ME.role !== 'admin') { box.innerHTML = ''; return; }
  try {
    const d = await get('/api/servers');
    SRVROWS = d.servers.length ? d.servers.map(s => ({...s})) : [{name: 'Principale', server: d.server || '', port: d.port}];
    srvEditRender(d);
  } catch (e) { box.innerHTML = ''; }
}
function srvEditRender(d) {
  const row = (s, i) => `<tr><td><input value="${esc(s.name)}" oninput="SRVROWS[${i}].name=this.value" style="width:120px"></td>
    <td><input value="${esc(s.server)}" oninput="SRVROWS[${i}].server=this.value" placeholder="es. AMLSQLBI" style="width:200px"></td>
    <td><input type="number" value="${esc(s.port)}" oninput="SRVROWS[${i}].port=+this.value" style="width:90px"></td>
    <td><button onclick="SRVROWS.splice(${i},1);srvEditRender()" title="Togli">✕</button></td></tr>`;
  $('srvEdit').innerHTML = `<div class="card" style="margin-top:14px"><h2>Server da monitorare</h2>
    <p class="mut">Con due o più server QOA avvia un'istanza per ciascuno (ognuna con la sua porta e il suo storico) e li vedi tutti qui. Con uno solo resta come oggi.</p>
    <table><tr><th>Nome</th><th>Server SQL</th><th>Porta dashboard</th><th></th></tr>${SRVROWS.map(row).join('')}</table>
    <p><button onclick="SRVROWS.push({name:'Server'+(SRVROWS.length+1),server:'',port:(Math.max(...SRVROWS.map(r=>+r.port||8764))+1)});srvEditRender()">+ Aggiungi server</button>
    <button style="background:var(--acc);color:#fff" onclick="srvEditSave()">Salva</button> <span id="srvMsg" class="mut"></span></p></div>`;
}
async function srvEditSave() {
  const m = $('srvMsg'); m.textContent = 'Salvo…';
  try {
    const r = await fetch('/api/servers', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({servers: SRVROWS})});
    const j = await r.json(); m.textContent = r.ok ? '✔ ' + j.note : '✗ ' + (j.detail || 'errore');
  } catch (e) { m.textContent = '✗ ' + e.message; }
}

// ---------------------------------------------------------------- 6) users and roles (settings) + who am I
let ME = {user: null, role: 'admin', auth: false};
async function meLoad() {
  try {
    ME = await get('/api/me');
    const lg = $('logout');
    if (ME.auth) { lg.style.display = ''; lg.textContent = 'esci' + (ME.user && ME.user !== 'shared' ? ` (${ME.user} · ${ME.role})` : ''); lg.title = 'Ruolo: ' + ME.role; }
    if (ME.role !== 'admin') document.querySelectorAll('button[onclick="openSettings()"]').forEach(b => b.style.display = 'none');
  } catch (e) {}
}
meLoad();
const ROLEL = {viewer: 'solo lettura', operator: 'operatore (azioni con conferma)', admin: 'amministratore'};
async function usrRender() {
  const b = $('setBody'); b.innerHTML = '<h3>👥 Utenti e ruoli</h3><p>Carico…</p>';
  try {
    const d = await get('/api/users');
    const roleSel = (id, cur) => `<select id="${id}">${d.roles.map(r => `<option value="${r}" ${r === cur ? 'selected' : ''}>${esc(ROLEL[r])}</option>`).join('')}</select>`;
    b.innerHTML = `<h3>👥 Utenti e ruoli</h3>
      <p class="mut">Ruoli: <b>solo lettura</b> guarda; <b>operatore</b> annota, chiede la diagnosi e propone azioni (ognuna con anteprima e conferma); <b>amministratore</b> cambia impostazioni, utenti, storico e aggiornamenti. Ogni azione registrata nell'audit porta il nome di chi l'ha fatta.
      ${d.ldap ? 'Il login di dominio (Active Directory) è attivo: gli utenti di dominio compaiono qui al primo accesso e il ruolo arriva dai gruppi (Impostazioni → Accesso: Windows/AD).' : 'Per usare Active Directory configura «Accesso: Windows/AD e ruoli» nelle impostazioni.'} ${d.sso ? 'Accesso Windows tramite proxy attivo.' : ''}</p>
      <table><tr><th>Utente</th><th>Origine</th><th>Ruolo</th><th>Ultimo accesso</th><th></th></tr>${d.users.map(u => `<tr><td><b>${esc(u.username)}</b>${u.disabled ? ' <span class="tag bad">disattivato</span>' : ''}</td><td>${u.source === 'local' ? 'locale' : 'Windows/AD'}</td>
        <td><select onchange="usrUpd('${esc(u.username).replace(/'/g, '&#39;')}',{role:this.value})">${d.roles.map(r => `<option value="${r}" ${r === u.role ? 'selected' : ''}>${esc(ROLEL[r])}</option>`).join('')}</select></td>
        <td class="mut">${u.last_login ? fmtDT(u.last_login) : '–'}</td>
        <td><button onclick="usrUpd('${esc(u.username).replace(/'/g, '&#39;')}',{disabled:${u.disabled ? 'false' : 'true'}})">${u.disabled ? 'Riattiva' : 'Disattiva'}</button>
        ${u.source === 'local' ? `<button onclick="usrPwd('${esc(u.username).replace(/'/g, '&#39;')}')">Nuova password</button>` : ''} <button style="color:var(--crit)" onclick="usrDel('${esc(u.username).replace(/'/g, '&#39;')}')">Elimina</button></td></tr>`).join('') || '<tr><td colspan="5" class="mut">Nessun utente: finora si entra con la password condivisa.</td></tr>'}</table>
      <h3>Nuovo utente</h3><p><input id="uNew" placeholder="nome utente"> <input id="uPw" type="password" placeholder="password (min. 8)"> ${roleSel('uRole', 'operator')} <button onclick="usrAdd(false)" style="background:var(--acc);color:#fff">Aggiungi locale</button></p>
      <p><input id="uAd" placeholder="account di dominio (es. mario.rossi)"> ${roleSel('uAdRole', 'viewer')} <button onclick="usrAdd(true)">Preassegna ruolo a un utente di dominio</button></p>
      <p class="mut" style="font-size:12px">Appena esiste almeno un utente, la pagina di accesso chiede «Utente» e password; lasciando vuoto l'utente vale ancora la password condivisa (amministratore).</p><div id="usrMsg"></div>
      <h3>Chi ha fatto cosa (ultimi 30 giorni)</h3><div id="usrAudit"></div>`;
    const a = await get('/api/audit/actors?days=30');
    $('usrAudit').innerHTML = a.length ? '<table><tr><th>Chi</th><th>Azioni registrate</th><th>Eseguite</th><th>Ultima</th></tr>' + a.map(x => `<tr><td><b>${esc(x.actor)}</b></td><td class="num">${x.n}</td><td class="num">${x.executed || 0}</td><td class="mut">${fmtDT(x.last_ts)}</td></tr>`).join('') + '</table>' : '<div class="mut">Nessuna azione registrata.</div>';
  } catch (e) { b.innerHTML = '<h3>👥 Utenti e ruoli</h3><div class="banner bad">' + esc(e.message) + '</div>'; }
}
async function usrCall(method, url, body) { const r = await fetch(url, {method, headers: {'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined}); const j = await r.json().catch(() => ({})); if (!r.ok) { $('usrMsg').innerHTML = `<span style="color:var(--crit)">${esc(j.detail || 'Errore')}</span>`; return false; } return true; }
async function usrAdd(ad) { const ok = await usrCall('POST', '/api/users', ad ? {username: $('uAd').value, role: $('uAdRole').value} : {username: $('uNew').value, password: $('uPw').value, role: $('uRole').value}); if (ok) usrRender(); }
async function usrUpd(u, b) { if (await usrCall('PUT', '/api/users/' + encodeURIComponent(u), b)) usrRender(); else usrRender().then(() => {}); }
async function usrPwd(u) { const p = await qoaPrompt('Nuova password per ' + u + ' (min. 8 caratteri):', '', {password: true}); if (p && await usrCall('PUT', '/api/users/' + encodeURIComponent(u), {password: p})) $('usrMsg').textContent = '✔ password cambiata'; }
async function usrDel(u) { if (await qoaConfirm('Eliminare l\'utente ' + u + '?') && await usrCall('DELETE', '/api/users/' + encodeURIComponent(u))) usrRender(); }

// ---------------------------------------------------------------- 7b) updates with rollback (settings > service)
async function updRender() {
  const box = $('updBackupBox'); if (!box) return;
  try {
    const d = await get('/api/update/backups');
    box.innerHTML = `<h3>⬆ Aggiornamento</h3><p class="mut">Scegli lo zip della nuova versione: viene salvato un backup di quella in uso (con la tua configurazione), controllato che la nuova si avvii e, se non parte, ripristinata la precedente. Configurazione e dati non vengono toccati. Dopo l'aggiornamento riavvia il monitor.</p>
      <p><input type="file" id="updFile" accept=".zip"> <button onclick="updGo()" style="background:var(--acc);color:#fff">Installa aggiornamento</button></p>
      ${d.backups.length ? '<table><tr><th>Backup</th><th>Versione</th><th>Dimensione</th><th></th></tr>' + d.backups.map(b => `<tr><td class="mono">${esc(b.name)}</td><td>${esc(b.version)}</td><td class="num">${b.size_mb} MB</td><td><button onclick="updBack('${esc(b.name)}')">Torna a questa versione</button></td></tr>`).join('') + '</table>' : '<div class="mut">Nessun backup ancora.</div>'}`;
  } catch (e) { box.innerHTML = ''; }
}
async function updGo() {
  const f = $('updFile').files[0]; if (!f) { $('svcMsg').textContent = 'Scegli prima lo zip.'; return; }
  $('svcMsg').textContent = 'Installo…';
  const r = await fetch('/api/update', {method: 'POST', headers: {'Content-Type': 'application/zip'}, body: f}); const j = await r.json().catch(() => ({}));
  $('svcMsg').innerHTML = !r.ok ? `<span style="color:var(--crit)">${esc(j.detail || 'Errore')}</span>` : j.ok ? `<span style="color:var(--ok,#3fb27f)">✔ ${esc(j.from)} → ${esc(j.to)} installata. Riavvia il monitor (pulsante sopra) per usarla.</span>` : `<span style="color:var(--crit)">${esc(j.error)}</span>`;
  updRender();
}
async function updBack(name) {
  if (!await qoaConfirm('Tornare alla versione del backup ' + name + '? Poi riavvia il monitor.')) return;
  const r = await fetch('/api/update/rollback', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name})}); const j = await r.json().catch(() => ({}));
  $('svcMsg').innerHTML = r.ok ? `<span style="color:var(--ok,#3fb27f)">✔ ripristinata la versione ${esc(j.to)}. Riavvia il monitor.</span>` : `<span style="color:var(--crit)">${esc(j.detail || 'Errore')}</span>`;
  updRender();
}
if (location.hash === '#piani') showTab('pln'); else if (location.hash === '#server') showTab('srv');
