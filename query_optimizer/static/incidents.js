// "Incidenti": grouped alerts with probable root cause, memory of past incidents, job forecast and guided actions.
// Every action goes request -> preview of the impact -> explicit confirm; nothing runs by itself.
const incDlg = $('incDlg');
let INC = {list: [], fc: null};
const post = async (u, b) => { const r = await fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)}); return r.json(); };
const SEVC = {critical: 'bad', warning: 'warn', info: ''};
const SEVL = {critical: 'grave', warning: 'attenzione', info: 'nota'};
window.sevL = s => SEVL[s] || s || '';
const ROLEC = {causa: 'bad', conseguenza: 'warn', correlato: ''};
const hm = t => t ? new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'}) : '–';
const dm = s => s == null ? '–' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';

async function incLoad() {
  try {
    const [list, fc, bl, log, pat] = await Promise.all([get('/api/incidents?days=' + $('incDays').value), get('/api/forecast'), get('/api/baselines/summary'), get('/api/actions/log?limit=30'), get('/api/incidents-patterns')]);
    INC.list = list; INC.fc = fc;
    $('incBase').innerHTML = bl.ready
      ? `<span class="tag save">baseline dinamica attiva</span><span class="tag">${bl.span_days.toFixed(1)} giorni di dati · ${bl.slots} fasce metriche · ${bl.job_slots} fasce job</span>`
      : `<span class="tag warn">baseline in costruzione</span> servono almeno 3 giorni di dati (ora ${(bl.span_days || 0).toFixed(1)}): finché non c'è, valgono le soglie classiche.`;
    incRenderForecast(); incRenderList(); incRenderLog(log); incRenderPatterns(pat);
  } catch (e) { $('incList').innerHTML = '<div class="empty">Impossibile caricare: ' + esc(e.message) + '</div>'; }
}

function incRenderForecast() {
  const j = (INC.fc && INC.fc.jobs) || [];
  if (!j.length) { $('incFc').innerHTML = '<div class="empty">Nessun job in esecuzione in questo momento.</div>'; return; }
  $('incFc').innerHTML = '<table><tr><th>Job</th><th>Avviato</th><th>In corso da</th><th>Fine prevista</th><th>Al peggio</th><th>Stato</th><th>Scadenza</th><th>Rimedi proposti</th></tr>' + j.map((x, i) => {
    const sc = x.status === 'oltre il normale' ? 'bad' : x.status === 'più lungo della mediana' ? 'warn' : '';
    const dl = x.deadline ? `${hm(x.deadline)} <span class="tag ${x.deadline_risk === 'probabile' ? 'bad' : x.deadline_risk === 'possibile' ? 'warn' : 'save'}">${x.deadline_risk}</span>` : '–';
    const rem = (x.remedies || []).map((r, k) => `<div style="margin:2px 0">${esc(r.text)} ${r.action ? `<button onclick="incAction(${i},${k})">${esc(r.action.label)}…</button>` : ''}</div>`).join('') || '<span class="mut">–</span>';
    return `<tr><td><b>${esc(x.job)}</b>${x.blocks_others ? ' <span class="tag bad">blocca altri</span>' : ''}</td><td>${hm(x.start)}</td><td>${dm(x.elapsed_s)}</td>
      <td>${x.eta ? '<b>' + hm(x.eta) + '</b>' + (x.eta_low ? `<div class="mut" style="font-size:11px">tra ${hm(x.eta_low)} e ${hm(x.eta_high)}</div>` : '') : '–'} ${relTag(x)}</td><td>${x.eta_late ? hm(x.eta_late) : '–'}</td>
      <td><span class="tag ${sc}">${esc(x.status)}</span><div class="mut" style="font-size:11px">${x.basis ? esc(x.basis) + ', ' + x.runs + ' esecuzioni' : esc(x.note || '')}</div></td><td>${dl}</td><td>${rem}</td></tr>`;
  }).join('') + '</table>';
}

function incRenderList() {
  const l = INC.list;
  if (!l.length) { $('incList').innerHTML = '<div class="empty">Nessun incidente nel periodo: gli avvisi correlati compariranno qui raggruppati.</div>'; return; }
  $('incList').innerHTML = '<table><tr><th>Quando</th><th>Gravità</th><th>Incidente</th><th>Eventi</th><th>Stato</th><th></th></tr>' + l.map(x => {
    const st = x.outcome ? `<span class="tag ${x.outcome === 'risolto' ? 'save' : x.outcome === 'falso allarme' ? '' : 'warn'}">${esc(x.outcome)}</span>` : x.status === 'open' ? '<span class="tag bad">in corso</span>' : '<span class="tag">chiuso, da annotare</span>';
    return `<tr class="clk" onclick="incOpen(${x.id})"><td>${fmtDT(x.first_ts)}</td><td><span class="tag ${SEVC[x.severity] || ''}">${esc(sevL(x.severity))}</span></td>
      <td><b>${esc(x.title)}</b><div class="mut" style="font-size:12px">${esc((x.root_cause || '').slice(0, 170))}</div></td><td>${x.n_events}</td><td>${st}${x.seen_before ? ` <span class="tag warn">già visto ${x.seen_before}×</span>` : ''}</td><td>›</td></tr>`;
  }).join('') + '</table>';
}

function incRenderLog(rows) {
  $('incLog').innerHTML = rows.length ? '<table><tr><th>Quando</th><th>Chi</th><th>Azione</th><th>Dettaglio</th></tr>' + rows.map(r =>
    `<tr><td>${fmtDT(r.ts)}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td><td class="mut" style="font-size:12px">${esc((r.detail || '').slice(0, 200))}</td></tr>`).join('') + '</table>'
    : '<div class="empty">Nessuna azione registrata.</div>';
}

async function incOpen(id) {
  $('incTitle').textContent = 'Incidente #' + id; $('incBody').innerHTML = '<p>Carico…</p>'; incDlg.showModal();
  const x = await get('/api/incidents/' + id); INC.cur = x;
  const chain = x.chain.map(c => `<div style="display:flex;gap:8px;align-items:flex-start;margin:4px 0"><span class="mut" style="min-width:64px">${hm(c.ts)}</span>
    <span class="tag ${ROLEC[c.role]}" style="min-width:78px;text-align:center">${c.role}</span><span>${esc(c.message)}</span></div>`).join('');
  const sim = x.similar.length ? `<h3>Memoria: casi simili</h3>` + x.similar.map(s => `<div class="rec"><div class="rt">#${s.id} · ${fmtDT(s.ts)} <span class="tag">somiglianza ${(s.score * 100).toFixed(0)}%</span> ${s.outcome ? `<span class="tag ${s.outcome === 'risolto' ? 'save' : 'warn'}">${esc(s.outcome)}</span>` : ''}</div>
     <div class="rw">Causa: ${esc(s.cause_note || 'n/d')}</div><div class="ra">Azione: ${esc(s.action_note || 'n/d')}</div></div>`).join('') : '';
  const acts = x.actions.length ? '<h3>Azioni proposte <span class="mut" style="text-transform:none">nessuna parte senza la tua conferma</span></h3>' + x.actions.map((a, i) =>
    `<div style="margin:6px 0"><button ${a.enabled ? '' : 'disabled'} onclick="incAct(${i})">${esc(a.label)}…</button> ${a.why ? `<span class="mut">${esc(a.why)}</span>` : ''}</div>`).join('') : '';
  const root = (x.chain.find(c => c.role === 'causa') || x.chain[0] || {}).kind || '';
  const ent = (() => { try { const e = typeof x.entities === 'string' ? JSON.parse(x.entities) : (x.entities || []); const m = e.find(v => /^(job|db):/.test(v)); return m ? m.replace(/^(job|db):/, '') : ''; } catch (_) { return ''; } })();
  const hush = `<div class="tools" style="margin:6px 0"><span class="mut">Non mi serve:</span>
    <button onclick="incHide(${x.id},${x.last_ts},24)" title="Lo toglie dallo stato in breve; ricompare se arrivano eventi nuovi">🙈 Nascondi 24 h</button>
    <button onclick="incHide(${x.id},${x.last_ts},168)">🙈 7 giorni</button>
    ${root ? `<button onclick="incDlg.close();silenceDlg('${esc(root)}','${esc(ent).replace(/'/g, '')}')" title="Niente più notifiche per questo tipo di avviso">🔕 Silenzia «${esc(kindL(root))}»${ent ? ' · ' + esc(ent) : ''}</button>` : ''}</div>`;
  $('incBody').innerHTML = `<p><span class="tag ${SEVC[x.severity]}">${esc(sevL(x.severity))}</span> <b>${esc(x.title)}</b> <span class="mut">${fmtDT(x.first_ts)} → ${fmtDT(x.last_ts)} · ${x.status === 'open' ? 'in corso' : 'chiuso'}</span></p>${hush}
    <div class="rec"><div class="rt">${esc(x.root_cause || '')}</div></div>
    ${x.suggestion ? `<div class="banner good">💡 ${esc(x.suggestion)}</div>` : ''}
    <h3>Catena degli eventi</h3>${chain}${sim}${acts}${incDiagHtml(x)}
    <h3>Registra come è andata</h3>
    <div class="tools"><label>Esito <select id="incOut"><option>risolto</option><option>non risolto</option><option>falso allarme</option></select></label></div>
    <p><input id="incCause" placeholder="Causa (cosa era successo davvero)" style="width:100%" value="${esc(x.cause_note || '')}"></p>
    <p><input id="incAct" placeholder="Azione (cosa hai fatto)" style="width:100%" value="${esc(x.action_note || '')}"></p>
    <p><button onclick="incSave(${x.id})" style="background:var(--acc);color:#fff">Salva nella memoria</button> <button onclick="incCopy(${x.id})" title="Testo pronto da incollare in chat o email">📋 Copia riepilogo</button> <span id="incSaved" class="mut"></span></p>`;
  if (x.outcome) $('incOut').value = x.outcome;
  incDiagPoll(x);
}

async function incHide(id, marker, hours) {
  await post('/api/health/snooze', {key: 'inc:' + id, marker, hours, label: 'Incidente #' + id});
  incDlg.close(); if (typeof loadHealth === 'function') loadHealth();
}

async function incSave(id) {
  const r = await post('/api/incidents/' + id + '/resolve', {outcome: $('incOut').value, cause: $('incCause').value, action: $('incAct').value});
  $('incSaved').textContent = r.outcome ? '✔ salvato: al prossimo caso simile lo ritroverai' : (r.detail || r.error || 'errore');
  if (r.noise && window.noiseHtml) { const b = document.createElement('div'); b.innerHTML = noiseHtml(r.noise); $('incSaved').closest('p').after(b); noiseBind(b, [r.noise]); b.scrollIntoView({block: 'nearest'}); }
  incLoad();
  if (typeof loadHealth === 'function') loadHealth();
}

function incAct(i) { const a = INC.cur.actions[i]; incActionDlg(a.kind, a.params, INC.cur.id); }
function incAction(i, k) { const a = INC.fc.jobs[i].remedies[k].action; incActionDlg(a.kind, a.kind === 'job_reschedule' ? {job: a.job, schedule: a.schedule, to: a.to} : {session_id: a.session_id}, null); }

async function incActionDlg(kind, params, incident) {
  $('dlgTitle').textContent = 'Azione guidata'; $('dlgBody').innerHTML = '<p>Calcolo l\'impatto atteso…</p>'; dlg.showModal();
  const r = await post('/api/actions/request', {kind, params, incident_id: incident, reason: 'Richiesto dalla dashboard' + (incident ? ' (incidente #' + incident + ')' : '')});
  if (!r.ok) { $('dlgBody').innerHTML = `<h3>⛔ Non eseguibile</h3><p>${esc(r.reason || r.error)}</p>`; return; }
  window._actTok = r.token;
  const rows = Object.entries(r.preview).map(([k, v]) => `<tr><td>${esc(k.replace(/_/g, ' '))}</td><td>${typeof v === 'object' ? '<code>' + esc(JSON.stringify(v)) + '</code>' : esc(String(v))}</td></tr>`).join('');
  $('dlgBody').innerHTML = `<h3>Confermi?</h3><table>${rows}</table><p class="mut">La conferma scade tra ${r.expires_in_sec}s. Viene registrata nell'audit e segnata sui grafici.</p>
    <p><button id="actGo" style="background:var(--crit);color:#fff" onclick="incConfirm()">Conferma ed esegui</button> <button onclick="dlg.close()">Annulla</button></p>`;
}

async function incConfirm() {
  $('actGo').disabled = true;
  const r = await post('/api/actions/confirm', {token: window._actTok});
  const undo = r.undo ? `<p class="mut">Per annullare: nuova azione «${esc(r.undo.job)} → ${esc(r.undo.to)}» (con la stessa conferma).</p>` : '';
  $('dlgBody').innerHTML = r.ok ? `<h3>✔ Eseguito${r.simulated ? ' (demo: simulato)' : ''}</h3><p>${esc(r.note || '')}</p>${undo}<p class="mut">${esc(r.next || '')}</p>` : `<h3>Non eseguito</h3><p>${esc(r.reason || r.error)}</p>`;
  incLoad();
}
if (location.hash === '#incidenti') showTab('inc');

function incRenderPatterns(p) {
  $('incPat').innerHTML = p.length ? p.map(x => `<div class="rec"><div class="rt">${esc(x.title)} <span class="tag warn">${x.count}×</span> <span class="mut">ultima ${fmtDT(x.last_ts)}</span></div>
    <div class="rw">${esc(x.hint)}</div>${x.last_action ? `<div class="ra">Ultima azione registrata: ${esc(x.last_action)}</div>` : ''}
    <button onclick="incOpen(${x.last_incident})">Apri l'ultimo</button></div>`).join('') : '<div class="empty">Nessun problema ricorrente negli ultimi 60 giorni.</div>';
}
async function incCopy(id) {
  const r = await get('/api/incidents/' + id + '/summary');
  try { await navigator.clipboard.writeText(r.text); $('incSaved').textContent = '✔ riepilogo copiato'; } catch (e) { qoaPrompt('Copia il riepilogo:', r.text, {readonly: true}); }
}

// ---- "Fine stimata": running jobs and queries with the estimated end, the range and how much to trust it
const RELC = {alta: 'save', media: 'warn', bassa: 'bad', nessuna: ''};
const relTag = x => x.reliability ? `<span class="tag ${RELC[x.reliability] || ''}" title="${esc((x.method || '') + ((x.eta_notes || x.notes || []).length ? ' · ' + (x.eta_notes || x.notes).join(' ') : ''))}">affidabilità ${esc(x.reliability)}</span>` : '';
const fmtRem = s => s == null ? '–' : s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';
async function etaLoad() {
  if ($('mainRT').style.display === 'none') return;
  try {
    const d = await get('/api/eta');
    const items = [...d.jobs.map(j => ({kind: 'job', label: j.job, elapsed_s: j.elapsed_s, eta: j.eta, eta_low: j.eta_low, eta_high: j.eta_high, reliability: j.reliability || (j.known ? '' : 'nessuna'),
      method: j.method || j.note, eta_notes: j.eta_notes, progress: j.progress, sid: j.session_id, step: j.step, status: j.status})),
      ...d.queries.map(q => ({...q, sid: q.session_id}))];
    if (!items.length) { $('etaBox').innerHTML = '<div class="empty">Nessun job o query lunga in esecuzione.</div>'; return; }
    $('etaBox').innerHTML = '<table><tr><th>Cosa</th><th>In corso da</th><th>Avanzamento</th><th>Fine stimata</th><th>Tra</th><th>Affidabilità</th><th>Come è stimata</th></tr>' + items.map(x => {
      const pr = x.progress != null ? Math.round(Math.min(1, x.progress) * 100) : null;
      return `<tr><td><span class="tag ${x.kind === 'job' ? '' : 'warn'}">${x.kind === 'job' ? 'job' : 'query'}</span> <b>${esc((x.label || '').slice(0, 70))}</b>${x.sid ? ` <span class="mut">sid ${x.sid}</span>` : ''}${x.step ? `<div class="mut" style="font-size:11px">passo ${x.step.step_id}${x.step.name ? ' «' + esc(x.step.name) + '»' : ''}</div>` : ''}</td>
        <td class="num">${fmtRem(x.elapsed_s)}</td>
        <td style="min-width:110px">${pr == null ? '–' : `<div style="background:var(--line);border-radius:4px;height:8px;width:100px;display:inline-block;vertical-align:middle"><div style="background:var(--acc);height:8px;border-radius:4px;width:${pr}px"></div></div> ${pr}%`}</td>
        <td>${x.eta ? '<b>' + hm(x.eta) + '</b>' + (x.eta_low ? `<div class="mut" style="font-size:11px">tra ${hm(x.eta_low)} e ${hm(x.eta_high)}</div>` : '') : '<span class="mut">non stimabile</span>'}</td>
        <td class="num">${x.eta ? fmtRem(x.eta - Date.now() / 1000) : '–'}</td><td>${relTag(x) || '–'}</td>
        <td class="mut" style="font-size:12px">${esc(x.method || '')}${(x.eta_notes || x.notes || []).map(n => `<div>• ${esc(n)}</div>`).join('')}</td></tr>`;
    }).join('') + '</table>';
  } catch (e) { $('etaBox').innerHTML = '<div class="empty">Stima non disponibile: ' + esc(e.message) + '</div>'; }
}
etaLoad(); setInterval(etaLoad, 10000);
