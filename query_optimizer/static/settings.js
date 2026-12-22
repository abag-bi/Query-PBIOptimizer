// v9.3 - finestra Impostazioni: menu a sezioni, pagine brevi, opzioni tecniche in «Opzioni avanzate»,
// campi che compaiono solo quando servono, pulsante di prova in ogni pagina che ne ha uno.
// La descrizione dei campi arriva da /api/settings (query_optimizer/settings_schema.py).
let SET = null, SETG = 'home', SETDIRTY = {}, SETQ = '', SETADV = {}, SETERR = {};
const SET_ACTIONS = {
  conn: [{label: 'Prova la connessione', url: '/api/settings/test-sql'}],
  slack: [{label: 'Invia un messaggio di prova', url: '/api/notify/slack/test'}],
  teams: [{label: 'Invia un messaggio di prova', url: '/api/notify/test?channel=webhook'}],
  email: [{label: 'Invia un\'email di prova', url: '/api/notify/test?channel=email'}],
  push: [{label: 'Invia una notifica di prova', url: '/api/push/test'}],
  upd: [{label: 'Controlla ora', run: () => window.qoaCheckUpdate ? window.qoaCheckUpdate() : null}],
};
const CHANNEL_OF = {slack: 'slack', teams: 'webhook', email: 'email', push: 'push'};
const OFF_HINT = {
  slack: '<b>Slack è spento.</b> Attiva l\'interruttore e incolla l\'URL del webhook. Se non puoi creare app Slack, crea in Slack un flusso di Workflow Builder che parte «Da un webhook», con le variabili <code>text</code> e <code>link</code>, e incolla il suo URL.',
  teams: '<b>Teams è spento.</b> In un canale Teams scegli «Flussi di lavoro» → «Invia webhook avvisi a un canale» e incolla qui l\'URL che ti dà.',
  email: '<b>Email spenta.</b> Servono almeno un destinatario e il server di posta (per Office 365: smtp.office365.com, porta 587, STARTTLS).',
  push: '<b>Notifiche push spente.</b> Accendile qui, poi in ogni browser apri il menu in alto a destra e premi «Attiva notifiche». Sul telefono: scheda Altro.',
};

async function openSettings(page, key) {
  SET = await get('/api/settings'); SETDIRTY = {}; SETERR = {}; SETQ = '';
  if (page && (setGroup(page) || SET.pages[page])) SETG = page;
  if (!setGroup(SETG) && !SET.pages[SETG]) SETG = 'home';
  const f = key && setField(key);
  if (f && f.adv) SETADV[SETG] = true;
  if (!setDlg.open) setDlg.showModal();
  renderSetNav(); renderSet(); $('setBody').scrollTop = 0;
  if (key) setPoint(key);
}
// v9.5: dalla guida si arriva sull'impostazione giusta, evidenziata. Se è nascosta (dipende da un interruttore) indica l'interruttore.
function setPoint(key) {
  let row = $('r_' + key);
  if (!row) { const f = setField(key), dep = f && Object.keys(f.when || {}).find(k => $('r_' + k)); if (dep) row = $('r_' + dep); }
  if (!row) return;
  row.scrollIntoView({block: 'center'}); row.classList.add('point');
  const inp = row.querySelector('input,select,textarea'); if (inp) inp.focus({preventScroll: true});
  setTimeout(() => row.classList.remove('point'), 4000);
}
const setGroup = id => SET.groups.find(g => g.id === id);
const setField = k => { for (const g of SET.groups) { const f = g.fields.find(x => x.key === k); if (f) return f; } return null; };
const setTitle = id => (setGroup(id) || {}).title || SET.pages[id] || id;
const setGroupDirty = id => { const g = setGroup(id); return !!g && g.fields.some(f => f.key in SETDIRTY); };
function setVal(k) {
  if (k in SETDIRTY) { const d = SETDIRTY[k]; return d && typeof d === 'object' && !Array.isArray(d) && 'clear' in d ? {set: !d.clear} : d; }
  return SET.values[k];
}
function setFilled(v) {
  if (v && typeof v === 'object' && !Array.isArray(v) && 'set' in v) return v.set;
  return Array.isArray(v) ? v.length > 0 : v !== '' && v !== null && v !== undefined && v !== false;
}
function setShown(f) {
  if (f.hidden) return false;
  return Object.entries(f.when || {}).every(([k, want]) => {
    const cur = setVal(k);
    if (want === '*') return setFilled(cur);
    if (Array.isArray(want)) return want.includes(cur);
    return cur === want || String(cur) === String(want);
  });
}
const setDependsOn = k => SET.groups.some(g => g.fields.some(f => f.when && k in f.when));

// ---------------------------------------------------------------- menu
function renderSetNav() {
  const q = $('setQ'), keep = q ? q.value : SETQ, ch = SET.channels || {};
  const item = id => {
    const on = CHANNEL_OF[id] ? ch[CHANNEL_OF[id]] : null;
    return `<div class="si ${id === SETG && !SETQ ? 'on' : ''}" role="button" tabindex="0" data-page="${esc(id)}">${esc(setTitle(id))}`
      + (on === true ? '<span class="st on" title="attivo">attivo</span>' : '')
      + (setGroupDirty(id) ? '<span class="dot" title="modifiche non salvate"></span>' : '') + '</div>';
  };
  $('setNav').innerHTML = `<h2>Impostazioni</h2><input id="setQ" type="search" placeholder="Cerca…" value="${esc(keep)}" aria-label="Cerca nelle impostazioni">`
    + SET.menu.map(([t, ids]) => (t ? `<div class="sg">${esc(t)}</div>` : '') + ids.map(item).join('')).join('');
  $('setQ').addEventListener('input', e => setSearch(e.target.value));
  $('setNav').querySelectorAll('.si').forEach(el => {
    el.addEventListener('click', () => { SETQ = ''; SETG = el.dataset.page; renderSetNav(); renderSet(); $('setBody').scrollTop = 0; });
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); el.click(); } });
  });
  if (keep) { const e = $('setQ'); e.focus(); e.setSelectionRange(keep.length, keep.length); }
}
function renderSetNavDots() {
  document.querySelectorAll('#setNav .si').forEach(el => {
    const d = setGroupDirty(el.dataset.page), has = el.querySelector('.dot');
    if (d && !has) { const s = document.createElement('span'); s.className = 'dot'; s.title = 'modifiche non salvate'; el.appendChild(s); } else if (!d && has) has.remove();
  });
}
function setSearch(v) { SETQ = v.trim().toLowerCase(); renderSetNav(); renderSet(); }

// ---------------------------------------------------------------- campi
const UNIT_WORD = {s: 'secondi', ms: 'ms', '%': '%', MB: 'MB', ore: 'ore', giorni: 'giorni', minuti: 'minuti', secondi: 'secondi'};
function splitUnit(f) {
  // per i numeri l'unità tra parentesi va accanto alla casella; «0 = spento» diventa una nota
  const m = /\s*\(([^)]+)\)$/.exec(f.label);
  if (!m || (f.type !== 'int' && f.type !== 'float') || f.options) return {label: f.label, unit: '', note: ''};
  const [u, ...rest] = m[1].split(',').map(x => x.trim());
  return {label: f.label.slice(0, m.index), unit: UNIT_WORD[u] || u, note: rest.join(', ')};
}
function fieldHtml(f) {
  const v = setVal(f.key), id = 'f_' + f.key, opts = f.options, lu = splitUnit(f);
  let inp;
  if (f.type === 'bool') inp = `<label class="swt"><input type="checkbox" id="${id}" ${v ? 'checked' : ''}><span></span></label>`;
  else if (f.type === 'list' && opts) {
    const cur = Array.isArray(v) ? v : [];
    inp = `<div class="ticks" id="${id}">${opts.map(([val, lab]) => `<label><input type="checkbox" value="${esc(val)}" ${cur.includes(val) ? 'checked' : ''}> ${esc(lab)}</label>`).join('')}</div>`;
  } else if (opts || f.type === 'choice') {
    const list = opts || f.choices.map(c => [c, c || '(vuoto)']);
    inp = `<select id="${id}">${list.map(([val, lab]) => `<option value="${esc(val)}" ${String(val) === String(v) ? 'selected' : ''}>${esc(lab)}</option>`).join('')}</select>`;
  } else if (f.type === 'list') inp = `<textarea id="${id}" rows="3">${esc((v || []).join('\n'))}</textarea>`;
  else if (f.type === 'json') inp = `<textarea id="${id}" rows="3" class="mono">${esc(typeof v === 'string' ? v : JSON.stringify(v ?? [], null, 1))}</textarea>`;
  else if (f.type === 'secret') {
    const isSet = SET.values[f.key] && SET.values[f.key].set, clr = SETDIRTY[f.key] && SETDIRTY[f.key].clear;
    inp = `<input type="password" id="${id}" autocomplete="new-password" placeholder="${isSet && !clr ? '●●●●●●●● impostato · scrivi per cambiarlo' : 'non impostato'}" value="${typeof SETDIRTY[f.key] === 'string' ? esc(SETDIRTY[f.key]) : ''}">`
      + (isSet ? `<label class="mut clr"><input type="checkbox" data-clear="${esc(f.key)}" ${clr ? 'checked' : ''}> rimuovi</label>` : '');
  } else inp = `<input id="${id}" type="${f.type === 'str' ? 'text' : 'number'}" ${f.type === 'float' ? 'step="0.1"' : ''} ${f.min !== undefined ? `min="${f.min}"` : ''} ${f.max !== undefined ? `max="${f.max}"` : ''} ${f.placeholder ? `placeholder="${esc(f.placeholder)}"` : ''} value="${esc(v ?? '')}">` + (lu.unit ? `<span class="unit">${esc(lu.unit)}</span>` : '');
  const wide = f.type === 'json' || f.type === 'secret' || (f.type === 'list');
  return `<div class="srow ${wide ? 'full' : ''} ${f.key in SETDIRTY ? 'mod' : ''}" id="r_${f.key}" data-key="${esc(f.key)}"><div><label for="${id}" class="sl">${esc(lu.label)}<span class="chg">modificata</span>${f.restart ? ' <span class="pill demo" title="Si applica dopo il riavvio del monitor">dopo il riavvio</span>' : ''}</label>${f.help || lu.note ? `<div class="sh">${esc([f.help, lu.note && lu.note[0].toUpperCase() + lu.note.slice(1) + '.'].filter(Boolean).join(' '))}</div>` : ''}<div class="serr" id="e_${f.key}">${esc(SETERR[f.key] || '')}</div></div><div class="sc">${inp}</div></div>`;
}
function cardHtml(fs) {
  let out = '', last = null;
  for (const f of fs) {
    if ((f.sec || '') !== last && f.sec) out += `<div class="ssec">${esc(f.sec)}</div>`;
    last = f.sec || '';
    out += fieldHtml(f);
  }
  return `<div class="scard">${out}</div>`;
}
function bindFields(root) {
  root.querySelectorAll('.srow[data-key]').forEach(row => {
    const k = row.dataset.key, f = setField(k);
    if (!f) return;
    const el = row.querySelector('#f_' + CSS.escape(k));
    if (f.type === 'list' && f.options) {
      el.addEventListener('change', () => setChanged(k, [...el.querySelectorAll('input:checked')].map(i => i.value), true));
      return;
    }
    const read = () => f.type === 'bool' ? el.checked : el.value;
    el.addEventListener('input', () => setChanged(k, read(), false));
    el.addEventListener('change', () => setChanged(k, read(), true));
    const clr = row.querySelector('[data-clear]');
    if (clr) clr.addEventListener('change', () => setChanged(k, {clear: clr.checked}, true));
  });
}
function setChanged(k, value, committed) {
  const f = setField(k);
  if (f.type === 'secret' && typeof value === 'string' && !value.trim()) delete SETDIRTY[k];
  else SETDIRTY[k] = value;
  if (f.type === 'json' && typeof value === 'string') {
    try { JSON.parse(value || '[]'); delete SETERR[k]; } catch (e) { SETERR[k] = 'JSON non valido: ' + e.message; }
    const e = $('e_' + k); if (e) e.textContent = SETERR[k] || '';
  }
  const row = $('r_' + k); if (row) row.classList.add('mod');
  setBarUpdate(); renderSetNavDots();
  if (committed && setDependsOn(k) && !SETQ) renderSet(true);
}

// ---------------------------------------------------------------- pagine
function renderSet(keepScroll) {
  const b = $('setBody'), top = b.scrollTop;
  const page = !SETQ && SET.pages[SETG];
  $('setBar').style.display = page ? 'none' : '';
  if (SETQ) renderSearch(b);
  else if (SETG === 'home') renderHome(b);
  else if (SETG === 'access') renderAccess(b);
  else renderGroup(b, setGroup(SETG));
  if (keepScroll) b.scrollTop = top;
  setBarUpdate();
}
function renderGroup(b, g) {
  const fs = g.fields.filter(setShown), basic = fs.filter(f => !f.adv), adv = fs.filter(f => f.adv);
  const chOn = CHANNEL_OF[g.id] ? !!(SET.channels || {})[CHANNEL_OF[g.id]] || setGroupDirty(g.id) : true;
  const acts = chOn ? (SET_ACTIONS[g.id] || []) : [];
  const off = !chOn ? (OFF_HINT[g.id] || '') : '';
  b.innerHTML = `<div class="shead"><div><h3>${esc(g.title)}</h3><p class="sd">${esc(g.desc || '')}</p></div>`
    + (acts.length ? `<div class="sact">${acts.map((a, i) => `<button class="ghost" data-act="${i}">${esc(a.label)}</button>`).join('')}</div>` : '') + '</div>'
    + '<div id="setActMsg" class="smsg" role="status"></div>'
    + (g.id === 'upd' ? '<div id="updStatus" class="scard sinfo">Controllo…</div>' : '')
    + (g.id === 'web' ? '<div class="scard sinfo"><h4>App sul telefono</h4><p class="mut">Una pagina controlla rete, password e HTTPS e mostra i QR code da inquadrare col telefono.</p><p><a href="/m/setup" target="_blank" rel="noopener"><button class="ghost">Apri la guida con i QR</button></a></p></div>' : '')
    + (off ? `<div class="scard sinfo soff">${off}</div>` : '')
    + (basic.length ? cardHtml(basic) : '')
    + (adv.length ? `<details class="sadv" ${SETADV[g.id] ? 'open' : ''}><summary>Opzioni avanzate <span class="mut">(${adv.length})</span></summary>${cardHtml(adv)}</details>` : '')
    + (g.id === 'history' ? '<div id="histBox" class="scard sinfo"></div>' : '');
  bindFields(b);
  guideLinks(b, g.id);
  const det = b.querySelector('details.sadv'); if (det) det.addEventListener('toggle', () => { SETADV[g.id] = det.open; });
  b.querySelectorAll('[data-act]').forEach(btn => btn.addEventListener('click', () => setAction(g.id, acts[+btn.dataset.act], btn)));
  if (g.id === 'history') histRender();
  if (g.id === 'upd') updStatusRender();
}
function renderSearch(b) {
  const hits = SET.groups.map(g => ({g, fs: g.fields.filter(f => !f.hidden && (f.label + ' ' + (f.help || '') + ' ' + f.key).toLowerCase().includes(SETQ))})).filter(x => x.fs.length);
  const n = hits.reduce((a, x) => a + x.fs.length, 0);
  b.innerHTML = `<h3>Risultati per «${esc(SETQ)}»</h3><p class="sd">${n === 1 ? '1 impostazione trovata' : n + ' impostazioni trovate'}.</p>`
    + (hits.map(x => `<div class="sgt"><a href="#" data-page="${esc(x.g.id)}">${esc(x.g.title)} ›</a></div><div class="scard">${x.fs.map(fieldHtml).join('')}</div>`).join('') || '<div class="empty">Nessuna impostazione corrisponde.</div>') + '<p class="mut">Non la trovi? <a href="#" id="setGuide">Cerca nella guida «Come faccio a…»</a></p>';
  $('setGuide').addEventListener('click', e => { e.preventDefault(); window.guideOpen && guideOpen(SETQ); });
  bindFields(b);
  b.querySelectorAll('a[data-page]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); SETQ = ''; SETG = a.dataset.page; renderSetNav(); renderSet(); }));
}
// v9.5: in ogni pagina, le domande della guida che la riguardano
async function guideLinks(b, gid) {
  if (!window.guideData) return;
  const d = await guideData(), hits = d.items.filter(i => i.open.page === gid);
  if (!hits.length || SETG !== gid || SETQ) return;
  const p = document.createElement('p'); p.className = 'sguide';
  p.innerHTML = '<span class="mut">Come faccio a…</span> ' + hits.map(i => `<a href="#" data-g="${esc(i.id)}">${esc(i.q[0].toLowerCase() + i.q.slice(1))}</a>`).join('<span class="mut"> · </span>');
  b.querySelectorAll('.sguide').forEach(x => x.remove());
  b.querySelector('.shead').after(p);
  p.querySelectorAll('a').forEach(a => a.addEventListener('click', e => { e.preventDefault(); guideOpen('', a.dataset.g); }));
}
async function setAction(gid, a, btn) {
  const m = $('setActMsg');
  if (setGroupDirty(gid)) { m.innerHTML = '<span class="mut">Salvo le modifiche…</span>'; if (!await setSave()) { m.innerHTML = '<span class="bad">Correggi gli errori e riprova.</span>'; return; } }
  btn.disabled = true; m.innerHTML = '<span class="mut">' + esc(a.label) + '…</span>';
  try {
    if (a.run) { await a.run(); m.innerHTML = ''; updStatusRender(); return; }
    const r = await fetch(a.url, {method: 'POST'}), j = await r.json().catch(() => ({}));
    let ok = r.ok && j.ok !== false, txt = j.detail || '';
    if (a.url === '/api/push/test') { ok = j.sent > 0; txt = ok ? `Inviata a ${j.sent} ${j.sent === 1 ? 'dispositivo' : 'dispositivi'}.` : (j.subscriptions ? 'Invio non riuscito.' : 'Nessun browser o telefono iscritto: apri il menu in alto a destra e premi «Attiva notifiche».'); }
    m.innerHTML = `<span class="${ok ? 'good' : 'bad'}">${ok ? '✔ ' : '✖ '}${esc(txt || (ok ? 'Fatto.' : 'Errore'))}</span>`;
  } catch (e) { m.innerHTML = `<span class="bad">✖ ${esc(e.message)}</span>`; } finally { btn.disabled = false; }
}

function renderHome(b) {
  const v = SET.values, ch = SET.channels || {}, a = SET.auth || {};
  const yes = (on, t1, t0) => `<span class="pill ${on ? 'ok' : ''}">${esc(on ? t1 : t0)}</span>`;
  const link = (id, label) => `<a href="#" data-page="${id}">${esc(label)}</a>`;
  const chRow = (id, name, on) => `<tr><td>${link(id, name)}</td><td>${yes(on, 'attivo', 'spento')}</td></tr>`;
  b.innerHTML = `<div class="shead"><div><h3>Stato</h3><p class="sd">Come è configurato QOA in questo momento.</p></div>
      <div class="sact"><button class="ghost" id="hTest">Prova la connessione</button>${SET.supervised ? '<button class="ghost" id="hRestart">Riavvia il monitor</button>' : ''}</div></div>
    <div id="setActMsg" class="smsg" role="status"></div>
    <div class="hgrid">
      <div class="scard sinfo"><h4>QOA</h4><table>
        <tr><td>Versione</td><td><b>${esc(SET.version)}</b> <span id="hUpd" class="mut"></span></td></tr>
        <tr><td>Server SQL</td><td>${link('conn', v.server || '–')}${SET.demo ? ' <span class="pill demo">demo</span>' : ''}</td></tr>
        <tr><td>Avvio</td><td>${SET.supervised ? 'con riavvio automatico' : 'manuale'}</td></tr>
      </table></div>
      <div class="scard sinfo"><h4>Dove arrivano gli avvisi</h4><table>
        ${chRow('slack', 'Slack', ch.slack)}${chRow('teams', 'Teams', ch.webhook)}${chRow('email', 'Email', ch.email)}${chRow('push', 'Notifiche push', ch.push)}
      </table></div>
      <div class="scard sinfo"><h4>Accesso</h4><table>
        <tr><td>${link('access', 'Password')}</td><td>${yes(a.password, 'impostata', 'nessuna')}</td></tr>
        <tr><td>${link('web', 'Raggiungibile da')}</td><td>${['127.0.0.1', 'localhost', '::1'].includes(v.host) ? 'solo questo PC' : 'rete (' + esc(v.host) + ')'}</td></tr>
        <tr><td>${link('web', 'HTTPS')}</td><td>${yes(!!v.ssl_certfile, 'attivo', 'spento')}</td></tr>
        <tr><td>${link('users', 'Active Directory')}</td><td>${yes(!!v.auth_ldap_server, 'attivo', 'spento')}</td></tr>
      </table></div>
      <div class="scard sinfo"><h4>Integrazioni</h4><table>
        <tr><td>${link('claude', 'Claude')}</td><td>${yes(v.claude_backend !== 'off', v.claude_backend === 'off' ? '' : 'attivo', 'spento')}</td></tr>
        <tr><td>${link('pbi', 'Power BI')}</td><td>${yes(v.pbi_enabled, 'attivo', 'spento')}</td></tr>
        <tr><td>${link('ssas', 'SSAS')}</td><td>${yes((v.ssas_servers || []).length > 0, 'attivo', 'spento')}</td></tr>
        <tr><td>${link('history', 'Storico a lungo termine')}</td><td>${yes(v.history_backend !== 'off', v.history_backend === 'sqlserver' ? 'SQL Server' : 'file', 'spento')}</td></tr>
      </table></div>
    </div>
    <p class="mut sfoot">Configurazione: <span class="mono">${esc(SET.config_path)}</span></p>`;
  b.querySelectorAll('a[data-page]').forEach(x => x.addEventListener('click', e => { e.preventDefault(); SETG = x.dataset.page; renderSetNav(); renderSet(); }));
  $('hTest').addEventListener('click', e => setAction('home', {label: 'Provo la connessione', url: '/api/settings/test-sql'}, e.target));
  if ($('hRestart')) $('hRestart').addEventListener('click', restartMon);
  get('/api/update/gh').then(s => { const e = $('hUpd'); if (!e) return; e.innerHTML = s.available ? `· <a href="#" id="hUpdGo">disponibile la ${esc(s.latest)}</a>` : (s.enabled && s.latest ? '· aggiornata' : ''); const g = $('hUpdGo'); if (g) g.addEventListener('click', ev => { ev.preventDefault(); SETG = 'upd'; renderSetNav(); renderSet(); }); }).catch(() => {});
}
async function updStatusRender() {
  const box = $('updStatus'); if (!box) return;
  try {
    const s = await get('/api/update/gh');
    const when = s.last_check ? fmtDT(s.last_check) : 'mai';
    box.innerHTML = `<table><tr><td>Versione in uso</td><td><b>${esc(s.current || SET.version)}</b></td></tr>
      <tr><td>Ultima disponibile</td><td>${s.latest ? esc(s.latest) + (s.available ? ' <span class="pill ok">nuova</span>' : '') + (s.skipped ? ' <span class="mut">(saltata)</span>' : '') : '–'}</td></tr>
      <tr><td>Ultimo controllo</td><td>${esc(when)}${s.error ? ` <span class="bad">${esc(s.error)}</span>` : ''}</td></tr></table>`
      + (s.available ? '<p><button id="updNow" class="primary">Installa la ' + esc(s.latest) + '</button> <span class="mut">QOA si chiude, si aggiorna e riparte; questa pagina si ricarica da sola.</span></p>' : '');
    const n = $('updNow'); if (n) n.addEventListener('click', () => window.qoaCheckUpdate && window.qoaCheckUpdate());
  } catch (e) { box.innerHTML = '<span class="mut">Stato non disponibile (serve un account amministratore).</span>'; }
}

function renderAccess(b) {
  const has = SET.auth.password;
  b.innerHTML = `<div class="shead"><div><h3>Password e utenti</h3><p class="sd">La password condivisa e gli utenti con il loro ruolo.</p></div></div>
    <div class="scard sinfo"><h4>Password della dashboard</h4>
      <p class="mut">${has ? 'Impostata. Viene salvata solo in forma cifrata.' : 'Nessuna password: la dashboard si apre senza accesso, ma solo da questo PC.'}</p>
      <div class="pwgrid">${has ? '<label>Password attuale<input type="password" id="pwCur" autocomplete="current-password"></label>' : ''}
        <label>Nuova password (almeno 8 caratteri)<input type="password" id="pwNew" autocomplete="new-password"></label>
        <label>Ripeti la nuova password<input type="password" id="pwNew2" autocomplete="new-password"></label></div>
      <p><button class="primary" id="pwSave">${has ? 'Cambia password' : 'Imposta password'}</button> ${has ? '<button class="ghost bad" id="pwRemove">Rimuovi la password</button>' : ''}</p>
      <div id="pwMsg" role="status"></div></div>
    <div class="scard sinfo" id="usrBox"></div>`;
  $('pwSave').addEventListener('click', pwSave);
  if ($('pwRemove')) $('pwRemove').addEventListener('click', pwRemove);
  usrRender();
}

// ---------------------------------------------------------------- barra in basso
async function setClose() { if (Object.keys(SETDIRTY).length && !await qoaConfirm('Ci sono modifiche non salvate. Chiudere comunque?', 'Chiudi senza salvare')) return; setDlg.close(); }
async function setCancel() { SETDIRTY = {}; SETERR = {}; SET = await get('/api/settings'); renderSetNav(); renderSet(true); $('setMsg').textContent = 'Modifiche annullate.'; }
function setBarUpdate() {
  const n = Object.keys(SETDIRTY).length, bar = $('setBar'), errs = Object.keys(SETERR).length;
  bar.classList.toggle('dirty', n > 0);
  $('setSave').disabled = !n || errs > 0; $('setCancel').style.display = n ? '' : 'none';
  if (!n) return;
  const rst = Object.keys(SETDIRTY).filter(k => (setField(k) || {}).restart).length;
  $('setMsg').innerHTML = (n === 1 ? '1 modifica da salvare' : n + ' modifiche da salvare') + (rst ? ` · <span class="mut">${rst === 1 ? 'una vale' : rst + ' valgono'} dopo il riavvio</span>` : '') + (errs ? ' · <span class="bad">correggi il JSON</span>' : '');
}
async function setSave() {
  const body = {};
  for (const [k, v] of Object.entries(SETDIRTY)) body[k] = v;
  const r = await fetch('/api/settings', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('setMsg').innerHTML = `<span class="bad">${esc(j.detail || 'Errore nel salvataggio')}</span>`; return false; }
  SETDIRTY = {}; SETERR = {}; SET = await get('/api/settings'); renderSetNav(); renderSet(true);
  const rs = j.restart_required || [];
  $('setMsg').innerHTML = !j.changed.length ? 'Nessuna modifica.' : '✔ Salvato.' + (rs.length ? ` <b>${rs.length === 1 ? 'Una modifica vale' : rs.length + ' modifiche valgono'} dopo il riavvio.</b> ` + (SET.supervised ? '<button class="ghost" id="setRestart">Riavvia ora</button>' : 'Chiudi QOA e riaprilo.') : ' Già in uso.');
  const rb = $('setRestart'); if (rb) rb.addEventListener('click', restartMon);
  if (typeof loadSlow === 'function') loadSlow();
  if (typeof refresh === 'function') refresh();
  return true;
}
async function pwSave() {
  const n = $('pwNew').value;
  if (n !== $('pwNew2').value) { $('pwMsg').innerHTML = '<span class="bad">Le due password non coincidono.</span>'; return; }
  const r = await fetch('/api/settings/password', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({current: $('pwCur') ? $('pwCur').value : '', new: n})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('pwMsg').innerHTML = `<span class="bad">${esc(j.detail || 'Errore')}</span>`; return; }
  SET = await get('/api/settings'); renderSet(); $('pwMsg').innerHTML = '<span class="good">✔ Password salvata.</span>';
}
async function pwRemove() {
  if (!await qoaConfirm('Rimuovere la password? La dashboard si aprirà senza accesso da questo PC.')) return;
  const r = await fetch('/api/settings/password', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({current: $('pwCur').value, remove: true})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('pwMsg').innerHTML = `<span class="bad">${esc(j.detail || 'Errore')}</span>`; return; }
  SET = await get('/api/settings'); renderSet(); $('pwMsg').textContent = 'Password rimossa.';
}
async function restartMon() {
  const m = $('setActMsg') || $('setMsg'); m.textContent = 'Riavvio…';
  const r = await fetch('/api/settings/restart', {method: 'POST'}); const j = await r.json().catch(() => ({}));
  m.innerHTML = `<span class="${j.ok ? 'good' : 'bad'}">${esc(j.detail || 'Errore')}</span>`;
  if (j.ok) setTimeout(function w() { fetch('/api/health').then(r => r.ok ? location.reload() : setTimeout(w, 2000)).catch(() => setTimeout(w, 2000)); }, 3500);
}
