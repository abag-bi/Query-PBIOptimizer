/* v9.6: finestre di dettaglio rifatte. Un solo modello (titolo, stato, contenuto, azioni in basso) per sessioni, blocchi, periodo,
   note, silenzi, kill e azioni guidate. Usa $, esc, get, fmt* di index.html. */
(function () {
  const post = (u, b) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})}).then(r => r.json());
  const chip = (t, c) => `<span class="mchip ${c || ''}">${esc(t)}</span>`;
  const facts = l => `<div class="mfacts">${l.filter(Boolean).map(([k, v, s, c]) => `<div class="mfact ${c || ''}"><span>${esc(k)}</span><b>${v}</b>${s ? `<small>${s}</small>` : ''}</div>`).join('')}</div>`;
  const kv = l => `<dl class="mkv">${l.filter(x => x && x[1] != null && x[1] !== '').map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  const note = (html, c) => `<div class="mnote ${c || ''}">${html}</div>`;
  const code = (sql, label) => `<div class="mcode"><div class="mch"><span>${esc(label)}</span><button data-copy>Copia</button></div><pre>${esc(sql)}</pre></div>`;
  const dur = ms => { const s = Math.max(0, (ms || 0) / 1000); return s < 1 ? '< 1 s' : s < 60 ? Math.round(s) + ' s' : s < 3600 ? Math.floor(s / 60) + ' min' + (s < 600 && Math.round(s % 60) ? ' ' + Math.round(s % 60) + ' s' : '') : Math.floor(s / 3600) + ' h ' + Math.round(s % 3600 / 60) + ' min'; };
  const big = n => n == null ? '–' : n >= 1e9 ? (n / 1e9).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' mld' : n >= 1e6 ? (n / 1e6).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' mln' : Number(n).toLocaleString('it-IT');
  window.mui = {chip, facts, kv, note, code, dur, big};

  /* finestra unica: {title, sub, chips, size: 's'|'m'|'l', body, foot} */
  window.modal = function (o) {
    dlg.className = 'dd m-' + (o.size || 'm');
    $('dlgTitle').textContent = o.title || '';
    $('dlgSub').innerHTML = o.sub || ''; $('dlgSub').hidden = !o.sub;
    $('dlgChips').innerHTML = o.chips || '';
    $('dlgBody').innerHTML = o.body || '';
    $('dlgFoot').innerHTML = o.foot || ''; $('dlgFoot').hidden = !o.foot;
    if (!dlg.open) { dlg.showModal(); if (!dlg.querySelector('[autofocus]')) $('dlgBody').focus({preventScroll: true}); }
    if (!o.keep) $('dlgBody').scrollTop = 0;
    return dlg;
  };
  const wait = (title, text) => modal({title, size: 's', body: `<p class="mut">${esc(text || 'Carico…')}</p>`});
  // copia e schede: valgono in ogni finestra
  document.addEventListener('click', e => {
    const c = e.target.closest('dialog [data-copy]');
    if (c) { const t = c.closest('.mcode').querySelector('pre').textContent; navigator.clipboard.writeText(t).then(() => { c.textContent = 'Copiato'; setTimeout(() => { c.textContent = 'Copia'; }, 1500); }).catch(() => qoaPrompt('Copia il testo:', t, {readonly: true})); return; }
    const b = e.target.closest('dialog .mtabs button'); if (b) mtab(b.closest('dialog'), b.dataset.mt);
  });
  window.mtab = (root, k) => {
    root.querySelectorAll('.mtabs button').forEach(b => { b.classList.toggle('on', b.dataset.mt === k); b.setAttribute('aria-selected', b.dataset.mt === k); });
    root.querySelectorAll('[data-mp]').forEach(p => { p.hidden = p.dataset.mp !== k; });
  };
  window.mtabs = l => `<div class="mtabs" role="tablist">${l.map(([k, t, n], i) => `<button role="tab" data-mt="${k}" class="${i ? '' : 'on'}" aria-selected="${!i}">${esc(t)}${n != null ? ` <small>${n}</small>` : ''}</button>`).join('')}</div>`;

  // ------------------------------------------------------------ dettaglio di una query del Tempo reale
  const WAITS = [[/^LCK_/, 'aspetta che un\'altra sessione liberi una tabella o delle righe'], [/^PAGEIOLATCH/, 'aspetta la lettura dei dati dal disco'], [/^(CXPACKET|CXCONSUMER|CXSYNC)/, 'i thread paralleli si aspettano tra loro: normale nelle query grandi'],
    [/^ASYNC_NETWORK_IO/, 'aspetta che il programma client legga i risultati'], [/^(WRITELOG|LOGBUFFER)/, 'aspetta la scrittura del log delle transazioni'], [/^RESOURCE_SEMAPHORE/, 'aspetta memoria per partire'],
    [/^SOS_SCHEDULER_YIELD/, 'aspetta il turno sulla CPU'], [/^PAGELATCH/, 'aspetta una pagina in memoria usata da altri'], [/^(OLEDB|PREEMPTIVE)/, 'aspetta un server collegato o il sistema operativo'], [/^WAITFOR/, 'è ferma per scelta (WAITFOR)'], [/^THREADPOOL/, 'aspetta un thread libero']];
  const cap = t => t ? t[0].toUpperCase() + t.slice(1) : '';
  const gb = pag => { const g = pag * 8 / 1048576; return g >= 1000 ? (g / 1024).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' TB' : g >= 1 ? Math.round(g) + ' GB' : Math.round(g * 1024) + ' MB'; };
  const waitText = w => (WAITS.find(([r]) => r.test(w || '')) || [0, ''])[1];
  const LM = {S: 'lettura', X: 'scrittura', U: 'aggiornamento', IS: 'intenzione di lettura', IX: 'intenzione di scrittura', SIX: 'lettura e scrittura', 'Sch-S': 'uso della struttura', 'Sch-M': 'modifica della struttura', BU: 'caricamento massivo'};
  const LR = {OBJECT: 'tabella', PAGE: 'pagine', KEY: 'righe', RID: 'righe', DATABASE: 'database', HOBT: 'indice', EXTENT: 'blocchi di pagine', METADATA: 'metadati', ALLOCATION_UNIT: 'spazio', APPLICATION: 'applicazione', FILE: 'file'};
  let S = null;
  const blockedBy = sid => LASTREQS.filter(r => r.blocking_session_id === sid);
  function sesRow() { const r = LASTREQS.find(x => x.session_id === S.sid); if (r) S.row = r; return r; }
  function sesTop() {
    const live = sesRow(), d = S.d || {}, s = (d.session || [])[0] || {}, q = (d.request || [])[0] || {}, r = {...s, ...q, ...(S.row || {})};
    const vict = blockedBy(S.sid), by = live && r.blocking_session_id > 0 ? r.blocking_session_id : 0, idle = !live && !!(d.session || []).length;
    const tx = s.open_transaction_count || 0;
    const chips = by ? chip('Bloccata', 'bad') : live ? chip(r.wait_type && !/^CX/.test(r.wait_type) ? 'In attesa' : 'In esecuzione', r.wait_type && !/^CX/.test(r.wait_type) ? 'warn' : 'ok') : idle ? chip('Nessuna query in corso', tx ? 'warn' : '') : chip('Conclusa');
    const go = (sid, t) => `<button data-sid="${sid}">${t}</button>`;
    let say = '';
    if (by) say = note(`<b>È ferma da ${dur(r.wait_time)} per colpa della sessione ${by}.</b> ${esc(cap(waitText(r.wait_type)))}${/^LCK_/.test(r.wait_type || '') ? '. Riparte da sola quando l\'altra finisce.' : ''}<div class="ta">${go(by, `Apri la sessione ${by}`)}</div>`, 'bad');
    else if (live && r.wait_type) say = note(`<b>${esc(r.wait_type)}</b>: ${esc(waitText(r.wait_type) || 'è in attesa di una risorsa')}, da ${dur(r.wait_time)}.`);
    else if (!live && idle && tx) say = note(`<b>Non sta eseguendo niente ma ha ${tx === 1 ? 'una transazione aperta' : tx + ' transazioni aperte'}.</b> Finché non la chiude può tenere bloccate le tabelle che ha toccato.`, 'warn');
    else if (!live) say = note('La query è finita mentre la guardavi. I numeri qui sotto sono gli ultimi letti.');
    if (vict.length) say += note(`<b>Sta bloccando ${vict.length === 1 ? 'una sessione' : vict.length + ' sessioni'}.</b> ${vict.slice(0, 5).map(v => esc(v.job_name || v.obj || v.program_name || v.login_name || '')).filter(Boolean).join(', ')}<div class="ta">${vict.slice(0, 5).map(v => go(v.session_id, `Apri la ${v.session_id}`)).join('')}</div>`, 'warn');
    $('dlgChips').innerHTML = chips;
    $('sesTop').innerHTML = say + facts([['Durata', dur(r.total_elapsed_time), r.start_time ? 'dalle ' + esc(String(r.start_time).slice(11, 16)) : ''], ['Tempo di CPU', dur(r.cpu_time), r.dop > 1 ? `su ${r.dop} thread` : ''],
      ['Dati letti', big(r.logical_reads), r.logical_reads ? `pagine, circa ${gb(r.logical_reads)}` : 'pagine'], r.writes ? ['Dati scritti', big(r.writes), 'pagine'] : null,
      r.granted_memory_kb ? ['Memoria riservata', big(Math.round(r.granted_memory_kb / 1024)) + ' MB'] : null, r.percent_complete > 0 ? ['Avanzamento', Math.round(r.percent_complete) + '%', r.estimated_completion_time ? 'mancano ' + dur(r.estimated_completion_time) : ''] : null,
      ['Database', esc(r.db || '–')]]);
    $('dlgBody').querySelectorAll('#sesTop [data-sid]').forEach(b => { b.onclick = () => sessionDetail(+b.dataset.sid); });
    return r;
  }
  function locksHtml(locks) {
    if (!locks) return '<p class="mut">Carico…</p>';
    if (!locks.length) return '<div class="empty">Questa sessione non tiene bloccato niente.</div>';
    const g = {};
    locks.forEach(l => { const k = [l.request_status !== 'GRANT', l.db, l.resource_type, l.request_mode].join('|'); (g[k] = g[k] || {...l, n: 0}).n++; });
    const rows = Object.values(g).sort((a, b) => (a.request_status === 'GRANT') - (b.request_status === 'GRANT') || b.n - a.n);
    return `<p class="mut">Cosa tiene occupato la sessione. «In attesa» è quello che la sta fermando.${locks.length >= 200 ? ' Sono mostrati i primi 200.' : ''}</p><div class="mscroll"><table><thead><tr><th>Stato</th><th>Database</th><th>Su cosa</th><th>Per fare</th><th class="num">Quanti</th></tr></thead><tbody>${rows.map(l =>
      `<tr><td>${l.request_status === 'GRANT' ? chip('Ottenuto', 'ok') : chip('In attesa', 'bad')}</td><td>${esc(l.db || '')}</td><td>${esc(LR[l.resource_type] || l.resource_type)}${l.n === 1 && l.resource_description ? ` <span class="mut mono">${esc(l.resource_description)}</span>` : ''}</td><td>${esc(LM[l.request_mode] || '')} <span class="mut">${esc(l.request_mode)}</span></td><td class="num">${l.n}</td></tr>`).join('')}</tbody></table></div>`;
  }
  window.sessionDetail = async function (sid) {
    const row = LASTREQS.find(r => r.session_id === sid) || null;
    const back = dlg.open && S && S.sid !== sid ? S.sid : null;
    S = {sid, row, d: null}; const mine = S, r = row || {};
    const off = !ALLOW_KILL || REPLAY;
    modal({title: r.job_name || r.obj || r.program_name || 'Sessione ' + sid, size: 'l', sub: 'Sessione ' + sid,
      body: `<div id="sesTop"></div>${mtabs([['q', 'Query'], ['l', 'Lock'], ['s', 'Chi la esegue']])}<div data-mp="q" id="sesQ"></div><div data-mp="l" id="sesL" hidden></div><div data-mp="s" id="sesS" hidden></div>`,
      foot: `${back ? `<button id="sesBack">Torna alla ${back}</button>` : ''}<button class="danger" id="sesKill" ${off ? 'disabled' : ''} title="${off ? 'Per usarlo accendi «Chiudi una sessione» in Impostazioni, Azioni consentite' : 'Prima vedi l\'impatto, poi confermi'}">Termina la sessione</button><span class="sp"></span>
        <button id="sesAsk">Chiedi a Claude</button><button class="primary" id="sesUpd">Aggiorna</button>`});
    if (back) $('sesBack').onclick = () => sessionDetail(back);
    $('sesKill').onclick = () => killStart(sid);
    $('sesUpd').onclick = () => load();
    $('sesAsk').onclick = () => { const x = S.row || {}; dlg.close(); v7.ask(`Analizza la sessione ${sid}${x.obj || x.job_name ? ' (' + (x.job_name || x.obj) + ')' : ''}: cosa sta facendo, perché dura e cosa conviene fare?`); };
    const paint = () => {
      const x = sesTop(), d = S.d || {}, buf = ((d.input_buffer || [])[0] || {}).event_info || '';
      const title = x.job_name || x.obj || x.program_name || 'Sessione ' + sid;
      $('dlgTitle').textContent = title; $('dlgSub').innerHTML = ['Sessione ' + sid, x.command, x.login_name].filter(Boolean).map(esc).join(' · '); $('dlgSub').hidden = false;
      $('sesQ').innerHTML = (x.stmt ? code(x.stmt, 'Istruzione in corso') : '') + (buf && buf.trim() !== (x.stmt || '').trim() ? code(buf, x.stmt ? 'Comando inviato dal programma' : 'Ultimo comando inviato') : '') || `<div class="empty">${S.d ? 'Il testo della query non è disponibile.' : 'Carico…'}</div>`;
      $('sesL').innerHTML = locksHtml(d.locks);
      $('sesS').innerHTML = kv([['Utente', esc(x.login_name || '')], ['Computer', esc(x.host_name || '')], ['Programma', esc(x.program_name || '')], ['Job', x.job_name ? `<a href="#" id="sesJob">${esc(x.job_name)}</a>` : ''], ['Procedura', esc(x.obj || '')], ['Database', esc(x.db || '')], ['Transazioni aperte', x.open_transaction_count != null ? String(x.open_transaction_count) : ''], ['Risorsa attesa', x.wait_resource ? `<span class="mono">${esc(x.wait_resource)}</span>` : '']]);
      if ($('sesJob')) $('sesJob').onclick = e => { e.preventDefault(); dlg.close(); openJobAnalysis(x.job_name); };
      const n = (d.locks || []).length, lb = $('dlgBody').querySelector('[data-mt=l]'); if (d.locks) lb.innerHTML = `Lock <small>${n >= 200 ? '200+' : n}</small>`;
    };
    const load = async () => {
      $('sesUpd').disabled = true;
      try { const d = await get('/api/session/' + sid); if (S !== mine || !dlg.open) return; S.d = d; paint(); }
      catch (e) { if (S !== mine || !dlg.open) return; S.d = {locks: []}; paint(); $('sesTop').insertAdjacentHTML('beforeend', note('Non riesco a leggere i dettagli dal server: ' + esc(e.message), 'warn')); }
      if ($('sesUpd')) $('sesUpd').disabled = false;
    };
    paint(); load();
  };
  // finché la finestra è aperta i numeri seguono il Tempo reale, senza altre letture dal server
  setInterval(() => { if (dlg.open && S && $('sesTop')) sesTop(); }, 3000);
  dlg.addEventListener('close', () => { S = null; });

  // ------------------------------------------------------------ termina una sessione
  const cancel = (t = 'Annulla') => `<span class="sp"></span><button onclick="dlg.close()">${t}</button>`;
  const fail = (title, r) => modal({title, size: 's', body: note(esc(r.reason || r.error || 'Errore'), 'warn'), foot: cancel('Chiudi')});
  window.killStart = async function (sid) {
    wait('Terminare la sessione ' + sid + '?', 'Controllo cosa succede se la chiudo…');
    const r = await post('/api/kill/request', {session_id: sid, reason: 'Richiesto dalla dashboard'});
    if (!r.ok) { fail('Non posso terminare la sessione ' + sid, r); if (r.log_mb) { $('dlgFoot').insertAdjacentHTML('afterbegin', '<button class="danger" id="kf">Forza comunque</button>'); $('kf').onclick = () => killForce(sid); } return; }
    const t = r.target; window._killTok = r.token;
    modal({title: 'Terminare la sessione ' + sid + '?', sub: esc((LASTREQS.find(x => x.session_id === sid) || {}).job_name || t.job_name || t.program_name || ''), size: 's',
      body: note(`<b>${esc(r.impact)}</b><br>${esc(r.rollback_estimate)}`, 'warn') + kv([['Utente', esc(t.login_name || '')], ['Computer', esc(t.host_name || '')], ['Database', esc(t.db || '')], ['Sta eseguendo', esc([t.command, t.status].filter(Boolean).join(', '))]]) +
        `<p class="mut">Hai ${r.expires_in_sec} secondi per confermare. L'azione finisce nel registro.</p>`,
      foot: cancel() + `<button class="danger" id="killGo">Termina la sessione</button>`});
    $('killGo').onclick = () => killConfirm(sid);
  };
  window.killForce = async function (sid) {
    const r = await post('/api/kill/request', {session_id: sid, reason: 'Richiesto dalla dashboard (forzato)', force: true});
    if (!r.ok) return fail('Non posso terminare la sessione ' + sid, r);
    window._killTok = r.token;
    modal({title: 'Forzare la chiusura della ' + sid + '?', size: 's', body: note(esc(r.rollback_estimate), 'bad'), foot: cancel() + '<button class="danger" id="killGo">Termina la sessione</button>'});
    $('killGo').onclick = () => killConfirm(sid);
  };
  window.killConfirm = async function (sid) {
    $('killGo').disabled = true;
    const r = await post('/api/kill/confirm', {token: window._killTok});
    if (r.ok) modal({title: 'Sessione ' + sid + ' terminata', size: 's', body: note(esc(r.note || 'Fatto.'), 'ok'), foot: cancel('Chiudi')}); else fail('Sessione non terminata', r);
    setTimeout(() => { typeof refresh === 'function' && refresh(); }, 1500);
  };

  // ------------------------------------------------------------ blocco
  window.eventDetail = async function (id) {
    let e, sim;
    if (!dlg.open) wait('Blocco #' + id);
    try { [e, sim] = await Promise.all([get('/api/blocking/' + id), get('/api/blocking/' + id + '/similar')]); } catch (x) { return fail('Blocco #' + id, {error: x.message}); }
    const h = e.worst_chain.head, who = h.job_name || h.program_name || h.login_name || 'sessione ' + h.session_id, end = e.resolved_at || Date.now() / 1000;
    const diag = e.analysis ? `<h3>Diagnosi di Claude</h3>${note(`${e.root_cause ? `<b>${esc(e.root_cause)}</b>` : ''}${e.resolution ? `<p><b>Cosa fare.</b> ${esc(e.resolution)}</p>` : ''}<details><summary>Analisi completa</summary><div class="pre">${esc(e.analysis)}</div></details><small class="mut">${fmtDT(e.analyzed_at)} · ${esc(e.analysis_source || '')}</small>`)}${actionsHtml(e.actions)}` : '';
    modal({title: 'Blocco #' + e.id, sub: 'causato da ' + esc(who), chips: e.resolved_at ? chip('Risolto', 'ok') : chip('Ancora attivo', 'bad'), size: 'l',
      body: facts([['Iniziato', fmtDT(e.first_seen)], ['Durata', dur((end - e.first_seen) * 1000)], ['Sessioni bloccate', e.max_blocked, 'al massimo'], ['Attesa più lunga', dur(e.max_wait_ms)]]) + diag +
        `<h3>Chi blocca chi</h3><div class="tree">${nodeHtml(e.worst_chain.head, true)}</div>` +
        (sim.length ? `<h3>Già successo</h3><div class="mscroll"><table><thead><tr><th>Quando</th><th>Durata</th><th>Causa</th><th>Soluzione</th></tr></thead><tbody>${sim.map(x => `<tr class="clk" data-ev="${x.id}"><td>${fmtDT(x.first_seen)}</td><td>${dur(((x.resolved_at || x.first_seen) - x.first_seen) * 1000)}</td><td>${esc(x.root_cause || '–')}</td><td>${esc(x.resolution || '–')}</td></tr>`).join('')}</tbody></table></div>` : ''),
      foot: `<button id="evRp">Rivedi il momento</button><button id="evEx">Esporta</button><button id="evCp" title="Da incollare in Claude Code">Copia comando per Claude</button><span class="sp"></span><span id="anaMsg" class="mut"></span><button class="primary" id="anaBtn">${e.analysis ? 'Analizza di nuovo' : 'Analizza con Claude'}</button>`});
    $('evRp').onclick = () => { dlg.close(); document.querySelectorAll('dialog[open]').forEach(d => d.close()); showTab('rt'); setReplay(e.first_seen + 30); };
    $('evEx').onclick = () => { location = '/api/export/incident/' + e.id; };
    $('evCp').onclick = ev => navigator.clipboard.writeText('/diagnose_blocking ' + e.id).then(() => { ev.target.textContent = 'Copiato'; });
    $('anaBtn').onclick = () => analyze('blocking', e.id);
    $('dlgBody').querySelectorAll('[data-ev]').forEach(t => { t.onclick = () => eventDetail(+t.dataset.ev); });
  };

  // ------------------------------------------------------------ periodo scelto su un grafico
  window.periodDlg = async function (t0, t1) {
    if (t1 - t0 < 5) return;
    wait('Periodo selezionato');
    let d; try { d = await get('/api/requests/period?t0=' + t0 + '&t1=' + t1); } catch (e) { return fail('Periodo selezionato', {error: e.message}); }
    const m = d.metrics || {}, R = d.requests, f = v => fmtN(v);
    const T = [['q', 'Query', R.length], ['b', 'Blocchi', d.blocking.length], ['a', 'Avvisi', d.anomalies.length]];
    modal({title: new Date(t0 * 1000).toLocaleString('it-IT', {day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit'}) + ' – ' + new Date(t1 * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'}), sub: 'Cosa è successo in ' + dur((t1 - t0) * 1000), size: 'l',
      body: facts([['CPU media', f(m.cpu_avg) + '%', 'massima ' + f(m.cpu_max) + '%', m.cpu_max >= 90 ? 'bad' : ''], ['Richieste al secondo', f(m.batch_avg), 'in media'], ['Sessioni bloccate', f(m.blocked_max), 'al massimo', m.blocked_max > 0 ? 'warn' : ''], ['Permanenza in memoria', f(m.ple_min) + ' s', 'minima (PLE)']]) + mtabs(T) +
        `<div data-mp="q">${R.length ? `<div class="mscroll"><table><thead><tr><th>Query</th><th>Utente</th><th>Database</th><th class="num">Durata</th><th class="num">CPU</th><th class="num">Letture</th><th>Attese</th></tr></thead><tbody>${R.map(r => `<tr><td><b>${esc(r.job_name || r.program_name || 'Sessione ' + r.session_id)}</b> ${r.blocked_ticks ? chip('bloccata', 'bad') : ''}<div class="mono mut one" title="${esc((r.stmt || '').slice(0, 600))}">${esc((r.stmt || '').slice(0, 140))}</div></td><td>${esc(r.login_name || '')}<div class="mut">${esc(r.host_name || '')}</div></td><td>${esc(r.db || '')}</td><td class="num">${dur(r.elapsed_ms)}</td><td class="num">${dur(r.cpu_time)}</td><td class="num">${big(r.reads)}</td><td class="mut">${esc(r.waits || '')}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">Nessuna query registrata in questo periodo.</div>'}</div>
        <div data-mp="b" hidden>${d.blocking.map(b => `<button class="mrow" data-ev="${b.id}"><b>Blocco #${b.id}</b><span>${esc(b.head_program || b.head_login || 'sessione ' + b.head_session)}</span><span class="mut">${b.max_blocked} bloccate</span></button>`).join('') || '<div class="empty">Nessun blocco in questo periodo.</div>'}</div>
        <div data-mp="a" hidden>${d.anomalies.map(a => `<div class="mrow"><span class="mut">${fmtT(a.ts)}</span><span><span class="sev ${a.severity}"></span>${esc(a.message)}</span><span class="mut">${esc(kindL(a.kind))}</span></div>`).join('') || '<div class="empty">Nessun avviso in questo periodo.</div>'}</div>`,
      foot: cancel('Chiudi') + '<button class="primary" id="pdRp">Rivedi quel momento</button>'});
    $('pdRp').onclick = () => { dlg.close(); setReplay((t0 + t1) / 2); };
    $('dlgBody').querySelectorAll('[data-ev]').forEach(b => { b.onclick = () => eventDetail(+b.dataset.ev); });
  };

  // ------------------------------------------------------------ nota sui grafici
  window.noteDlg = function () {
    const t = REPLAY || Date.now() / 1000, v = new Date((t - new Date().getTimezoneOffset() * 60) * 1000).toISOString().slice(0, 16);
    modal({title: 'Aggiungi una nota ai grafici', sub: 'Resta segnata nel punto giusto, così ricordi cosa è cambiato.', size: 's',
      body: `<form class="mform" id="noteF"><label>Cosa è successo<input type="text" id="noteTxt" maxlength="200" required placeholder="Per esempio: riavvio del server"></label><label>Quando<input type="datetime-local" id="noteWhen" value="${v}"></label></form><div id="noteList"></div>`,
      foot: cancel('Chiudi') + '<button class="primary" type="submit" form="noteF">Salva la nota</button>'});
    $('noteF').onsubmit = e => { e.preventDefault(); noteSave(); };
    $('noteTxt').focus(); noteList();
  };
  window.noteList = async function () {
    const n = await get('/api/annotations?minutes=10080'), el = $('noteList'); if (!el) return;
    el.innerHTML = n.length ? '<h3>Ultimi 7 giorni</h3>' + n.slice(-12).reverse().map(x => `<div class="mrow"><span class="mut">${fmtDT(x.ts)}</span><span>${esc(x.text)}</span><button data-nd="${x.id}">Elimina</button></div>`).join('') : '';
    el.querySelectorAll('[data-nd]').forEach(b => { b.onclick = () => noteDel(+b.dataset.nd); });
  };

  // ------------------------------------------------------------ silenzia
  window.silenceDlg = function (kind, match) {
    modal({title: 'Silenziare questi avvisi?', size: 's',
      body: `<p><b>${esc(kindL(kind))}</b>${match ? `, solo se riguarda <b>${esc(match)}</b>` : ': tutti gli avvisi di questo tipo'}.</p><div class="mpick" role="radiogroup" aria-label="Per quanto">${[[1, '1 ora'], [8, '8 ore'], [24, '24 ore'], [168, '7 giorni']].map(([h, l]) => `<label><input type="radio" name="silH" value="${h}" ${h === 24 ? 'checked' : ''}><span>${l}</span></label>`).join('')}</div>
        <p class="mut">Restano registrati, ma non mandano notifiche e non contano tra quelli da leggere.</p>`,
      foot: cancel() + '<button class="primary" id="silGo">Silenzia</button>'});
    $('silGo').onclick = async () => { await post('/api/silences', {kind, match, hours: +$('dlgBody').querySelector('[name=silH]:checked').value}); dlg.close(); loadSilences(); loadNotifs(); loadAnom(); loadHealth(); };
  };

  // ------------------------------------------------------------ stato in breve
  window.healthDlg = function () {
    const h = HEALTH; if (!h) return;
    const hid = h.hidden || [];
    modal({title: 'Stato in breve', sub: esc(h.headline), size: 'm',
      body: (h.items.map((i, ix) => `<div class="mitem ${i.level}"><div>${chip(i.level === 'crit' ? 'grave' : i.level === 'warn' ? 'attenzione' : 'nota', i.level === 'crit' ? 'bad' : i.level === 'warn' ? 'warn' : '')} ${esc(i.text)}</div><div class="ta">${i.target !== 'rt' ? `<button data-go="${esc(i.target)}">Apri</button>` : ''}<select data-sn="${ix}" aria-label="Nascondi per un po'"><option value="">Nascondi…</option><option value="4">per 4 ore</option><option value="24">per 24 ore</option><option value="168">per 7 giorni</option></select></div></div>`).join('') || note('Nessun incidente in corso, nessun job a rischio, nessun errore recente.', 'ok')) +
        (hid.length ? `<p class="mut">${hid.length === 1 ? 'Una voce nascosta' : hid.length + ' voci nascoste'}: ${hid.length === 1 ? 'ricompare' : 'ricompaiono'} se succede qualcosa di nuovo. <button class="lnk" id="hBack">Mostra tutto</button></p>` : '')});
    $('dlgBody').querySelectorAll('[data-go]').forEach(b => { b.onclick = () => { dlg.close(); showTab(b.dataset.go); }; });
    $('dlgBody').querySelectorAll('[data-sn]').forEach(s => { s.onchange = () => s.value && healthSnooze(+s.dataset.sn, +s.value); });
    if ($('hBack')) $('hBack').onclick = healthRestore;
  };
})();
