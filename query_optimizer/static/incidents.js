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
  $('incTitle').textContent = 'Incidente #' + id; $('incSub').textContent = ''; $('incChips').innerHTML = ''; $('incFoot').hidden = true;
  $('incBody').innerHTML = '<p class="mut">Carico…</p>'; if (!incDlg.open) { incDlg.showModal(); $('incBody').focus(); }
  let x; try { x = await get('/api/incidents/' + id); } catch (e) { $('incBody').innerHTML = mui.note(esc(e.message), 'warn'); return; }
  INC.cur = x;
  const RC = {bad: 'bad', warn: 'warn', save: 'ok'};
  $('incTitle').textContent = x.title;
  $('incSub').textContent = `Incidente #${x.id} · dal ${fmtDT(x.first_ts)}${x.status === 'open' ? ', ancora in corso' : ' al ' + fmtDT(x.last_ts)}`;
  $('incChips').innerHTML = mui.chip(sevL(x.severity), RC[SEVC[x.severity]]) + (x.outcome ? mui.chip(x.outcome, x.outcome === 'risolto' ? 'ok' : '') : '');
  const chain = '<ol class="mline">' + x.chain.map(c => `<li><span class="mut">${hm(c.ts)}</span><span>${mui.chip(c.role, RC[ROLEC[c.role]])}</span><span>${esc(c.message)}</span></li>`).join('') + '</ol>';
  const sim = x.similar.length ? '<h3>Già successo</h3>' + x.similar.map(s => `<div class="mitem"><div><b>${fmtDT(s.ts)}</b> <span class="mut">somiglianza ${(s.score * 100).toFixed(0)}%</span> ${s.outcome ? mui.chip(s.outcome, s.outcome === 'risolto' ? 'ok' : 'warn') : ''}
     <div>Causa: ${esc(s.cause_note || 'non annotata')}</div><div>Azione: ${esc(s.action_note || 'non annotata')}</div></div><button onclick="incOpen(${s.id})">Apri</button></div>`).join('') : '';
  const acts = x.actions.length ? '<h3>Azioni possibili</h3><p class="mut">Prima vedi l\'impatto, poi confermi.</p>' + x.actions.map((a, i) =>
    `<div class="mitem"><div><b>${esc(a.label)}</b>${a.why ? `<div class="mut">${esc(a.why)}</div>` : ''}</div><button ${a.enabled ? '' : 'disabled title="Accendila in Impostazioni, Azioni consentite"'} onclick="incAct(${i})">Prepara</button></div>`).join('') : '';
  const root = (x.chain.find(c => c.role === 'causa') || x.chain[0] || {}).kind || '';
  const ent = (() => { try { const e = typeof x.entities === 'string' ? JSON.parse(x.entities) : (x.entities || []); const m = e.find(v => /^(job|db):/.test(v)); return m ? m.replace(/^(job|db):/, '') : ''; } catch (_) { return ''; } })();
  $('incBody').innerHTML = mui.note(`<b>Causa probabile.</b> ${esc((x.root_cause || 'non ancora chiara').replace(/^Probabile causa: /, ''))}${x.suggestion ? `<p><b>Cosa fare.</b> ${esc(x.suggestion)}</p>` : ''}`, RC[SEVC[x.severity]]) +
    `<h3>Cosa è successo</h3>${chain}${acts}${incDiagHtml(x)}${sim}
    <h3>Come è andata</h3><p class="mut">Se lo annoti, al prossimo caso simile lo ritrovi qui.</p>
    <div class="mform"><label>Esito<select id="incOut"><option>risolto</option><option>non risolto</option><option>falso allarme</option></select></label>
    <label>Causa vera<input type="text" id="incCause" placeholder="Cosa era successo davvero" value="${esc(x.cause_note || '')}"></label>
    <label>Cosa hai fatto<input type="text" id="incAct" placeholder="Per esempio: spostato il job alle 04:00" value="${esc(x.action_note || '')}"></label></div>
    <p><span id="incSaved" class="mut" role="status"></span></p>`;
  $('incFoot').hidden = false;
  $('incFoot').innerHTML = `<select id="incHush" aria-label="Nascondi o silenzia"><option value="">Non mi serve…</option><option value="24">Nascondi per 24 ore</option><option value="168">Nascondi per 7 giorni</option>${root ? '<option value="sil">Silenzia avvisi come questo</option>' : ''}</select>
    <button onclick="incCopy(${x.id})" title="Testo pronto da incollare in chat o email">Copia riepilogo</button><span class="sp"></span><button class="primary" onclick="incSave(${x.id})">Salva l'esito</button>`;
  $('incHush').onchange = e => { const v = e.target.value; if (v === 'sil') { incDlg.close(); silenceDlg(root, ent); } else if (v) incHide(x.id, x.last_ts, +v); };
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
  const close = '<span class="sp"></span><button onclick="dlg.close()">Chiudi</button>';
  modal({title: 'Preparo l\'azione', size: 's', body: '<p class="mut">Calcolo l\'impatto…</p>'});
  const r = await post('/api/actions/request', {kind, params, incident_id: incident, reason: 'Richiesto dalla dashboard' + (incident ? ' (incidente #' + incident + ')' : '')});
  if (!r.ok) { modal({title: 'Azione non eseguibile', size: 's', body: mui.note(esc(r.reason || r.error), 'warn'), foot: close}); return; }
  window._actTok = r.token;
  const val = v => v == null ? '–' : typeof v === 'object' ? (Array.isArray(v) ? v.map(z => esc(typeof z === 'object' ? JSON.stringify(z) : String(z))).join('<br>') : Object.entries(v).map(([a, z]) => esc(a.replace(/_/g, ' ') + ': ' + (typeof z === 'object' ? JSON.stringify(z) : z))).join('<br>')) : esc(v === true ? 'sì' : v === false ? 'no' : String(v));
  modal({title: 'Confermi questa azione?', size: 'm', body: mui.kv(Object.entries(r.preview).map(([k, v]) => [k.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()), val(v)])) + `<p class="mut">Hai ${r.expires_in_sec} secondi per confermare. L'azione finisce nel registro e viene segnata sui grafici.</p>`,
    foot: '<span class="sp"></span><button onclick="dlg.close()">Annulla</button><button id="actGo" class="danger" onclick="incConfirm()">Conferma ed esegui</button>'});
}

async function incConfirm() {
  $('actGo').disabled = true;
  const r = await post('/api/actions/confirm', {token: window._actTok}), foot = '<span class="sp"></span><button onclick="dlg.close()">Chiudi</button>';
  const undo = r.undo ? `<p class="mut">Per annullare: nuova azione «${esc(r.undo.job)} alle ${esc(r.undo.to)}», con la stessa conferma.</p>` : '';
  modal(r.ok ? {title: 'Fatto' + (r.simulated ? ' (demo: simulato)' : ''), size: 's', body: mui.note(esc(r.note || 'Azione eseguita.'), 'ok') + undo + (r.next ? `<p class="mut">${esc(r.next)}</p>` : ''), foot} : {title: 'Azione non eseguita', size: 's', body: mui.note(esc(r.reason || r.error), 'warn'), foot});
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
