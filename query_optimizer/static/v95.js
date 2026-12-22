/* QOA v9.5: guida «Come faccio a…», novità della pagina iniziale (riepilogo dopo una pausa, tre cose, meno rumore, verifiche)
   e finestra «Segna una modifica». I testi della guida arrivano da /api/guide (query_optimizer/guide.py). */
(function () {
  'use strict';
  const send = async (u, b) => { const r = await fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})}); const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || 'Errore ' + r.status); return j; };
  const mins = m => m >= 90 ? (m / 60).toFixed(1).replace('.', ',').replace(',0', '') + ' h' : Math.round(m) + ' min';

  // ------------------------------------------------------------ guida
  window.GUIDE = null;
  window.guideData = async fresh => { if (!window.GUIDE || fresh) window.GUIDE = await get('/api/guide'); return window.GUIDE; };
  const norm = s => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  const STOP = new Set(['come', 'faccio', 'fare', 'si', 'il', 'lo', 'la', 'le', 'gli', 'un', 'una', 'di', 'da', 'in', 'su', 'per', 'con', 'che', 'del', 'della', 'posso', 'voglio', 'al', 'ad', 'non', 'mi', 'sul', 'sulla', 'qoa', 'attivo', 'attivare', 'attiva', 'accendere', 'abilito', 'abilitare', 'imposto', 'impostare', 'uso', 'usare', 'avere']);
  function guideFind(items, q) {
    const ws = norm(q).split(/[^a-z0-9.]+/).filter(w => w && !STOP.has(w));
    if (!ws.length) return items;
    const stem = w => w.length > 5 ? w.slice(0, -2) : w;      // attivare/attiva, notifiche/notifica
    const r = items.map(i => { const t = norm(i.q), a = norm(i.words + ' ' + i.steps.join(' ')); return {i, n: ws.reduce((s, w) => s + (t.includes(stem(w)) ? 3 : a.includes(stem(w)) ? 1 : 0), 0)}; })
      .filter(x => x.n > 0).sort((x, y) => y.n - x.n);
    return r.filter(x => x.n * 2 >= r[0].n).map(x => x.i);
  }
  const goLabel = o => o.page ? 'Apri l\'impostazione' : o.act === 'push' ? 'Attiva le notifiche' : o.act === 'bell' ? 'Apri il campanello' : o.url ? 'Apri la pagina' : 'Portami lì';
  function guideGo(o) {
    $('gdDlg').close();
    if (o.page) return openSettings(o.page, o.key);
    if ($('setDlg').open) $('setDlg').close();
    if (o.tab) showTab(o.tab);
    else if (o.url) window.open(o.url, o.url.startsWith('/m/') ? '_blank' : '_self');
    else if (o.act === 'push') { if (typeof Notification !== 'undefined' && Notification.permission === 'denied') qoaAlert('Il browser ha bloccato le notifiche di QOA: riattivale dal lucchetto accanto all\'indirizzo, poi riprova.'); else enablePush(); }
    else if (o.act === 'bell') { if (!$('notif').classList.contains('open')) toggleNotif(); }
  }
  function guideRender(openId) {
    const q = $('gdQ').value, d = window.GUIDE, hits = guideFind(d.items, q), flat = !!q.trim();
    const row = i => `<details class="gdi" data-id="${esc(i.id)}" ${i.id === openId || (flat && hits.length === 1) ? 'open' : ''}><summary>${esc(i.q)}${i.on === true ? '<span class="pill ok">attivo</span>' : i.on === false ? '<span class="pill">spento</span>' : ''}</summary>
      <ol>${i.steps.map(s => `<li>${esc(s)}</li>`).join('')}</ol>${i.note ? `<p class="mut">${esc(i.note)}</p>` : ''}<p><button class="primary" data-go="${esc(i.id)}">${esc(goLabel(i.open))}</button></p></details>`;
    $('gdList').innerHTML = !hits.length ? '<div class="empty">Nessuna risposta per questa ricerca. Prova con una parola sola, per esempio «notifiche» o «job».</div>'
      : flat ? hits.slice(0, 8).map(row).join('') : d.groups.map(g => { const l = hits.filter(i => i.group === g); return l.length ? `<h4>${esc(g)}</h4>` + l.map(row).join('') : ''; }).join('');
    $('gdList').querySelectorAll('[data-go]').forEach(b => { b.onclick = () => guideGo(d.items.find(i => i.id === b.dataset.go).open); });
    const el = openId && $('gdList').querySelector(`[data-id="${CSS.escape(openId)}"]`);
    if (el) el.scrollIntoView({block: 'start'});
  }
  window.guideOpen = async function (q, id) {
    let d = $('gdDlg');
    if (!d) {
      d = document.createElement('dialog'); d.id = 'gdDlg'; d.className = 'dd';
      d.innerHTML = '<div class="dhead"><div class="dt"><b>Come faccio a…</b><div class="ds">Scrivi cosa vuoi fare: ti porto al punto giusto.</div></div><button class="x" id="gdX" title="Chiudi (Esc)" aria-label="Chiudi"></button></div><div class="dpad"><input type="search" id="gdQ" placeholder="Scrivi cosa vuoi fare, per esempio «avvisi su Slack»" aria-label="Cerca nella guida" autocomplete="off"><div id="gdList"></div></div>';
      document.body.appendChild(d);
      $('gdX').onclick = () => d.close(); $('gdQ').oninput = () => guideRender();
    }
    $('gdQ').value = q || '';
    if (!d.open) d.showModal();
    try { await window.guideData(true); guideRender(id); } catch (e) { $('gdList').innerHTML = '<div class="empty">Guida non disponibile: ' + esc(e.message) + '</div>'; }
    if (!id) $('gdQ').focus();
  };

  // ------------------------------------------------------------ meno rumore
  window.noiseHtml = p => `<div class="tcard noise" data-case="${esc(p.case)}"><div class="tt"><b>${esc(p.text)}</b><div class="mut">Vuoi avere meno avvisi come questo?</div></div>
    <div class="ta">${p.silence ? `<button class="${p.recommended === 'silence' ? 'primary' : ''}" data-n="silence">Silenzia solo questo caso (${p.silence.days} giorni)</button>` : ''}
      ${p.threshold ? `<button class="${p.recommended === 'threshold' ? 'primary' : ''}" data-n="threshold" title="${esc(p.threshold.label)}">Alza la soglia per tutti: da ${esc(p.threshold.current)} a ${esc(p.threshold.value)}</button>` : ''}
      <button data-n="dismiss">Lascia com'è</button></div>${p.threshold ? `<div class="mut tn">Soglia: ${esc(p.threshold.label)}</div>` : ''}</div>`.replace('Alza la soglia per tutti', p.threshold && p.threshold.value < p.threshold.current ? 'Abbassa la soglia per tutti' : 'Alza la soglia per tutti');
  window.noiseBind = (root, list) => root.querySelectorAll('.noise').forEach(el => el.querySelectorAll('[data-n]').forEach(b => {
    b.onclick = async () => {
      el.querySelectorAll('button').forEach(x => { x.disabled = true; });
      try { const r = await send('/api/noise', {case: el.dataset.case, action: b.dataset.n}); el.innerHTML = `<div class="tt good">✔ ${esc(r.detail)}</div>`; if (typeof loadSilences === 'function') loadSilences(); setTimeout(() => { LAST = ''; todayLoad(); }, 4000); }
      catch (e) { el.querySelectorAll('button').forEach(x => { x.disabled = false; }); qoaAlert(e.message); }
    };
  }));

  // ------------------------------------------------------------ pagina iniziale
  let LAST = '';
  const line = (when, what, extra) => `<div class="nrow"><span class="nt">${when}</span><div class="nn">${what}</div>${extra ? `<span class="ns mut">${extra}</span>` : ''}</div>`;
  const hhmm = t => new Date(t * 1000).toLocaleString('it-IT', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
  function recapHtml(r) {
    const det = r.failed.map(f => line(hhmm(f.ts), `<b>${esc(f.job)}</b> fallito${f.n > 1 ? ' ' + f.n + ' volte' : ''}${f.recovered ? ', poi riuscito' : ''}<div class="mut">${esc(f.message)}</div>`))
      .concat(r.slow.map(s => line(hhmm(s.ts), `<b>${esc(s.job)}</b> più lento del solito`, `${mins(s.dur_s / 60)} invece di ${mins(s.median_s / 60)}`)))
      .concat(((r.pbi || {}).failed || []).map(f => line(hhmm(f.ts), `<b>${esc(f.dataset)}</b> refresh fallito${f.recovered ? ', poi riuscito' : ''}<div class="mut">${esc(f.error)}</div>`)))
      .concat(r.queries.map(q => line('query', `<b>${esc(q.obj || 'query ' + q.query_id)}</b> su ${esc(q.db)}<div class="mut mono">${esc((q.stmt || '').slice(0, 140))}</div>`, `${q.execs} ${q.execs === 1 ? 'volta' : 'volte'}, max ${mins(q.max_ms / 60000)}`)))
      .concat(r.deadlocks.map(d => line(hhmm(d.ts), `Deadlock<div class="mut">${esc(d.summary || '')}</div>`)));
    return `<section class="card recap ${r.level}"><h2>${esc(r.title)} <button id="rcSeen">Ho visto</button></h2><ul>${r.bullets.map(b => `<li>${esc(b)}</li>`).join('')}</ul>
      ${det.length ? `<details><summary>Dettagli</summary>${det.join('')}</details>` : ''}<p class="mut">${esc(r.limits.join(' '))}</p></section>`;
  }
  function weekHtml(w) {
    if (!w.items.length) return w.hidden ? '<section class="card"><h2>Tre cose da fare questa settimana <button id="wkBack">Mostra quelle nascoste</button></h2><div class="empty">Hai già sistemato o scartato tutto quello che avevo da proporre.</div></section>' : '';
    return `<section class="card"><h2>${w.items.length === 3 ? 'Tre cose' : w.items.length === 2 ? 'Due cose' : 'Una cosa'} da fare questa settimana <span class="mut" style="text-transform:none">${w.min_week >= 1 ? 'in ordine di tempo risparmiato, in tutto circa ' + mins(w.min_week) + ' a settimana' : ''}</span></h2>
      ${w.items.map((i, n) => `<details class="wk"><summary><span class="wn">${n + 1}</span><span class="wt">${esc(i.title)}</span><span class="wg">${i.min_week >= 1 ? '≈ ' + mins(i.min_week) + ' / sett.' : '<span class="mut">tempo non stimabile</span>'}</span></summary>
        <div class="wb"><p>${esc(i.why)}</p><p><b>Cosa fare.</b> ${esc(i.action)}</p>${i.sql ? `<pre class="mono">${esc(i.sql)}</pre>` : ''}
        <div class="ta"><button class="primary" data-w="done" data-i="${n}">L'ho fatto</button>${i.sql ? `<button data-w="copy" data-i="${n}">Copia lo script</button>` : ''}<button data-w="open" data-i="${n}">${i.tab === 'ja' ? 'Apri il job' : 'Apri Piani e indici'}</button><button data-w="hide" data-i="${n}">Non mi interessa</button></div></div></details>`).join('')}</section>`;
  }
  function fixHtml(a) {
    const c = {migliorato: 'good', peggiorato: 'bad'}[a.result.verdict] || '';
    return `<div class="tcard" data-fix="${a.id}"><div class="tt"><b>Verifica conclusa: <span class="${c}">${esc(a.result.verdict)}</span></b> · ${esc(a.text)} <span class="mut">(${esc(a.target)})</span><div class="mut">${esc(a.result.text)}</div></div><div class="ta"><button data-fs>Ho visto</button></div></div>`;
  }
  window.todayLoad = async function () {
    const box = $('hmToday'), wk = $('hmWeek'); if (!box) return;
    let d; try { d = await get('/api/today'); } catch (e) { return; }
    const sig = JSON.stringify(d); if (sig === LAST) return;                                   // niente ridisegno ogni 10 s: chiuderebbe i dettagli aperti
    if (LAST && [box, wk].some(b => b.querySelector('details[open]') && b.contains(document.activeElement))) return;
    LAST = sig;
    box.innerHTML = (d.recap ? recapHtml(d.recap) : '') + d.fixes.map(fixHtml).join('') + d.noise.map(noiseHtml).join('');
    wk.innerHTML = weekHtml(d.week);
    noiseBind(box);
    const again = () => { LAST = ''; todayLoad(); };
    const act = (u, b) => send(u, b).then(again).catch(e => qoaAlert(e.message));
    if ($('rcSeen')) $('rcSeen').onclick = () => act('/api/offline/seen');
    if ($('wkBack')) $('wkBack').onclick = () => act('/api/week/restore');
    box.querySelectorAll('[data-fix] [data-fs]').forEach(b => { b.onclick = () => act('/api/fixes/' + b.closest('[data-fix]').dataset.fix + '/seen'); });
    wk.querySelectorAll('[data-w]').forEach(b => { b.onclick = () => {
      const i = d.week.items[+b.dataset.i];
      if (b.dataset.w === 'copy') navigator.clipboard.writeText(i.sql).then(() => { b.textContent = 'Copiato ✔'; }).catch(() => qoaPrompt('Copia lo script:', i.sql, {readonly: true}));
      else if (b.dataset.w === 'open') { if (i.tab === 'ja') { showTab('ja'); setTimeout(() => jaOpen(i.target), 150); } else showTab(i.tab); }
      else if (b.dataset.w === 'hide') act('/api/week/hide', {key: i.key, why: 'non interessa'});
      else fixDlg({text: 'Corretto: ' + i.title, target_kind: i.target_kind, target: i.target, week_key: i.key}, again);
    }; });
  };

  // ------------------------------------------------------------ segna una modifica
  const FK = {index: 'Indice', proc: 'Procedura o query', schedule: 'Orario di un job', stats: 'Statistiche', deploy: 'Deploy o rilascio', release: 'Deploy o rilascio', config: 'Configurazione', manual: 'Altro', action: 'Azione guidata'};
  window.fixKind = k => FK[k] || k;
  window.fixDlg = async function (p, done) {
    p = p || {};
    let d = $('fxDlg');
    if (!d) { d = document.createElement('dialog'); d.id = 'fxDlg'; d.className = 'dd'; document.body.appendChild(d); }
    const t = await get('/api/fixes/targets').catch(() => ({jobs: [], procs: []}));
    const now = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    d.innerHTML = `<div class="dhead"><div class="dt"><b>Segna una modifica</b><div class="ds">QOA confronta i tempi dei 14 giorni prima con quelli dopo e ti dice se è migliorato.</div></div><button class="x" type="button" id="fxX" title="Chiudi (Esc)" aria-label="Chiudi"></button></div><form class="dpad fxf" id="fxF">
      <label>Cosa hai cambiato<input id="fxT" maxlength="200" required value="${esc(p.text || '')}" placeholder="Per esempio: nuovo indice su Vendite"></label>
      <div class="fx2"><label>Tipo<select id="fxK">${['index', 'proc', 'schedule', 'stats', 'deploy', 'config', 'manual'].map(k => `<option value="${k}">${FK[k]}</option>`).join('')}</select></label>
        <label>Quando<input id="fxW" type="datetime-local" value="${now}" max="${now}"></label></div>
      <div class="fx2"><label>Dove si deve vedere l'effetto<select id="fxA"><option value="job">In un job</option><option value="proc">In una procedura</option><option value="">Su tutto il server</option></select></label>
        <label id="fxDl">Misura per<select id="fxD"><option value="3">3 giorni</option><option value="7" selected>7 giorni</option><option value="14">14 giorni</option><option value="30">30 giorni</option></select></label></div>
      <label id="fxNl"><span id="fxNt">Job</span><input id="fxN" list="fxL" autocomplete="off" value="${esc(p.target || '')}"><datalist id="fxL"></datalist></label>
      <div id="fxM" role="status"></div></form><div class="dfoot"><span class="sp"></span><button type="button" id="fxC">Annulla</button><button class="primary" type="submit" form="fxF">Salva e misura</button></div>`;
    const kind = () => $('fxA').value;
    const upd = () => { const k = kind(); $('fxNl').style.display = $('fxDl').style.display = k ? '' : 'none'; $('fxNt').textContent = k === 'proc' ? 'Procedura (Database.Nome)' : 'Job';
      $('fxL').innerHTML = (k === 'proc' ? t.procs : t.jobs).map(x => `<option value="${esc(x)}">`).join('');
      $('fxM').innerHTML = k === 'proc' && !t.procs.length ? '<span class="mut">Non ho ancora tempi di procedure: li leggo ogni mezz\'ora da quando è installata la 9.5.</span>' : k ? '' : '<span class="mut">Confronto generale di CPU, durata dei job e blocchi nelle 24 ore prima e dopo.</span>'; };
    $('fxA').value = p.target_kind || 'job'; $('fxA').onchange = () => { $('fxN').value = ''; upd(); }; upd();
    $('fxX').onclick = $('fxC').onclick = () => d.close();
    $('fxF').onsubmit = async e => {
      e.preventDefault();
      const ts = $('fxW').value ? new Date($('fxW').value).getTime() / 1000 : null, b = {text: $('fxT').value, kind: $('fxK').value, ts};
      try {
        if (kind()) await send('/api/fixes', {...b, target_kind: kind(), target: $('fxN').value.trim(), days: +$('fxD').value, week_key: p.week_key});
        else { await send('/api/v7/changes', {...b, kind: b.kind === 'proc' ? 'manual' : b.kind}); if (p.week_key) await send('/api/week/hide', {key: p.week_key, why: 'fatto'}); }
        d.close(); if (done) done();
        qoaAlert(kind() ? 'Segnata. Alla fine della misura trovi il risultato nella pagina iniziale. Intanto lo segui in Cambiamenti, Registro modifiche.' : 'Segnata. Il confronto è in Cambiamenti, Registro modifiche.');
      } catch (err) { $('fxM').innerHTML = `<span class="bad">${esc(err.message)}</span>`; }
    };
    if (!d.open) d.showModal();
  };

  window.guideData().catch(() => {});
  if ((location.hash || '#stato') === '#stato') todayLoad();
})();
