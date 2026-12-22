/* v9.1: «Strumenti» dell'app telefono: le funzioni della dashboard desktop in versione da telefono.
   Usa le funzioni globali di m.html: $, esc, api, sheet, closeSheet, toast, ago, hm, dur, openBlock, S. */
'use strict';
// canOp() viene da m.html (operatore o amministratore)
const T = {view: null, cache: {}};
const TOOLS = [
  ['salute', '🩺', 'Stato di salute', 'Cosa richiede attenzione, da nascondere o silenziare'],
  ['incidenti', '🚨', 'Incidenti', 'Aperti e chiusi, catena degli eventi, registra come è andata'],
  ['blocchi', '⛓', 'Blocchi', 'Storico delle catene di blocco delle ultime ore'],
  ['job', '⏱', 'Analisi job', 'Durate, fallimenti e tendenza di ogni job SQL Agent'],
  ['previsioni', '🔮', 'Job in corso e previsioni', 'Quando finiranno i job che stanno girando'],
  ['pbi', '▮', 'Power BI', 'Dataset, refresh falliti, errori per causa, avvia un refresh'],
  ['brief', '☀', 'Riepilogo', 'Cosa è successo nelle ultime ore'],
  ['slo', '🎯', 'Obiettivi (SLO)', 'Rispettati o a rischio'],
  ['server', '🌐', 'Tutti i server', 'Stato di ogni istanza QOA'],
  ['silenzi', '🔕', 'Silenzi attivi', 'Avvisi messi a tacere, da riattivare'],
  ['guida', '❔', 'Come faccio a…', 'Attivare opzioni e gestire avvisi, telefono, job'],
  ['modifiche', '✔', 'Verifica modifiche', 'Le correzioni segnate e se hanno funzionato'],
  ['note', '✎', 'Annotazioni', 'Note sulla timeline (anche quelle dal telefono)'],
  ['claude', '🧠', 'Chiedi a Claude', 'Una domanda libera sul server: parte solo se premi Invia'],
];

function toolsHome() {
  T.view = null;
  $('#tl-body').innerHTML = `<div class="tlgrid">${TOOLS.map(([id, ic, t, s]) => `<button class="tl" data-tool="${id}"><span class="ic">${ic}</span><b>${esc(t)}</b><small>${esc(s)}</small></button>`).join('')}</div>
    <div class="card" style="margin-top:12px"><h2>🖥 Solo sulla dashboard completa</h2><div class="small mut">Grafici del tempo reale, timeline, heatmap, piani di esecuzione, capacità, dipendenze e impostazioni: su schermo piccolo sono poco leggibili.</div>
    <div class="btns"><a class="btn" href="/sql" style="text-align:center;text-decoration:none">Apri la dashboard completa</a></div></div>`;
  document.querySelectorAll('#tl-body [data-tool]').forEach(b => b.onclick = () => toolOpen(b.dataset.tool));
}

async function toolOpen(id, push = true) {
  const t = TOOLS.find(x => x[0] === id); if (!t) return toolsHome();
  T.view = id;
  $('#tl-body').innerHTML = `<div class="tlhead"><button class="btn" id="tl-back">‹ Strumenti</button><b>${t[1]} ${esc(t[2])}</b><button class="ibtn" id="tl-ref" aria-label="Aggiorna">⟳</button></div><div id="tl-view"><div class="empty"><span class="spin"></span></div></div>`;
  $('#tl-back').onclick = toolsHome; $('#tl-ref').onclick = () => toolOpen(id, false);
  window.scrollTo(0, 0);
  try { await VIEWS[id]($('#tl-view')); } catch (e) {
    if (e.message === 'login') return;
    $('#tl-view').innerHTML = `<div class="banner bad">Non disponibile: ${esc(e.message)}${!S.online ? ' (PC di QOA non raggiungibile)' : ''}</div>`;
  }
}

const SEVC = {critical: 'var(--crit)', warning: 'var(--warn)', info: 'var(--info)', crit: 'var(--crit)', warn: 'var(--warn)'};
const SEVW = {critical: 'grave', warning: 'attenzione', info: 'nota', crit: 'grave', warn: 'attenzione'};
const pill = (lv, txt) => `<span class="tag" style="color:${SEVC[lv] || 'var(--mut)'}">${esc(txt || SEVW[lv] || lv)}</span>`;

const VIEWS = {
  async salute(el) {
    const h = await api('/api/health/summary');
    el.innerHTML = `<div class="card"><h2>${pill(h.level, h.level === 'crit' ? 'grave' : h.level === 'warn' ? 'attenzione' : 'ok')} ${esc(h.headline)}</h2>
      ${(h.items || []).map((i, ix) => `<div class="row" style="display:block"><div>${pill(i.level, i.level === 'crit' ? 'grave' : i.level === 'warn' ? 'attenzione' : 'nota')} ${esc(i.text)}</div>
        <div class="btns" style="margin-top:6px"><button class="btn" data-sn="${ix}" data-h="4">🔕 4 h</button><button class="btn" data-sn="${ix}" data-h="24">24 h</button><button class="btn" data-sn="${ix}" data-h="168">7 giorni</button></div></div>`).join('') || '<div class="empty">Niente da guardare ✓</div>'}
      ${(h.hidden || []).length ? `<div class="btns"><button class="btn" id="hl-rest">Mostra di nuovo le ${h.hidden.length} voci nascoste</button></div>` : ''}</div>`;
    el.querySelectorAll('[data-sn]').forEach(b => b.onclick = async () => {
      const i = h.items[+b.dataset.sn];
      await api('/api/health/snooze', {method: 'POST', body: {key: i.key, marker: i.marker || 0, hours: +b.dataset.h, label: i.text}});
      toast('Nascosta: ricompare se succede qualcosa di nuovo'); toolOpen('salute', false);
    });
    const r = $('#hl-rest'); if (r) r.onclick = async () => { await api('/api/health/restore', {method: 'POST', body: {}}); toolOpen('salute', false); };
  },

  async incidenti(el) {
    const L = await api('/api/incidents');
    const open = L.filter(x => x.status === 'open'), closed = L.filter(x => x.status !== 'open');
    const row = x => `<div class="row" data-inc="${x.id}" style="cursor:pointer"><div class="main"><div class="t">${pill(x.severity)} ${esc(x.title)}</div>
      <div class="s">#${x.id} · ${ago(x.last_ts)} · ${x.n_events} eventi${x.outcome ? ' · ' + esc(x.outcome) : ''}</div></div><div class="n">›</div></div>`;
    el.innerHTML = `<div class="card"><h2>Aperti <span class="r">${open.length}</span></h2>${open.map(row).join('') || '<div class="empty">Nessun incidente aperto ✓</div>'}</div>
      <div class="card"><h2>Chiusi di recente <span class="r">${closed.length}</span></h2>${closed.slice(0, 30).map(row).join('') || '<div class="empty">Nessuno</div>'}</div>`;
    el.querySelectorAll('[data-inc]').forEach(r => r.onclick = () => incSheet(+r.dataset.inc));
  },

  async guida(el) {
    const d = await api('/api/guide');
    const row = i => `<details class="gd"><summary>${esc(i.q)}${i.on === true ? ' <span class="tag" style="color:var(--ok)">attivo</span>' : i.on === false ? ' <span class="tag">spento</span>' : ''}</summary><ol>${i.steps.map(s => `<li>${esc(s)}</li>`).join('')}</ol>${i.note ? `<div class="small mut">${esc(i.note)}</div>` : ''}</details>`;
    el.innerHTML = `<div class="card"><input type="text" id="gd-q" placeholder="Cerca, per esempio «Slack»"></div><div id="gd-l"></div><div class="small mut" style="padding:0 4px">Le impostazioni si cambiano dalla dashboard sul PC.</div>`;
    const draw = () => { const q = $('#gd-q').value.trim().toLowerCase(); $('#gd-l').innerHTML = d.groups.map(g => { const l = d.items.filter(i => i.group === g && (!q || (i.q + ' ' + i.words).toLowerCase().includes(q))); return l.length ? `<div class="card"><h2>${esc(g)}</h2>${l.map(row).join('')}</div>` : ''; }).join('') || '<div class="empty">Nessun risultato</div>'; };
    $('#gd-q').oninput = draw; draw();
  },

  async modifiche(el) {
    const L = await api('/api/fixes');
    el.innerHTML = `<div class="card">${L.map(a => `<div class="row" style="display:block"><div class="t">${esc(a.text)}</div><div class="s">${esc(a.target)} · ${ago(a.ts)}</div>
      <div class="small"><b style="color:${{migliorato: 'var(--ok)', peggiorato: 'var(--crit)'}[a.result.verdict] || 'var(--mut)'}">${esc(a.result.verdict)}</b> ${esc(a.result.text)}</div></div>`).join('') || '<div class="empty">Nessuna modifica segnata. Si segnano dal PC, in Cambiamenti, Registro modifiche.</div>'}</div>`;
  },

  async blocchi(el) {
    const L = await api('/api/blocking?hours=72');
    el.innerHTML = `<div class="card"><h2>Ultimi 3 giorni <span class="r">${L.length}</span></h2>${L.map(b => `<div class="row" data-blk="${b.id}" style="cursor:pointer">
      <div class="main"><div class="t">${esc(b.head_program || b.head_login || 'sessione ' + b.head_session)}</div>
      <div class="s">${ago(b.first_seen)} · ${b.max_blocked} bloccate${b.resolved_at ? '' : ' · <b style="color:var(--crit)">in corso</b>'}${b.has_analysis ? ' · analisi Claude' : ''}</div></div>
      <div class="n" style="color:var(--crit)">${dur((b.max_wait_ms || 0) / 1000)}</div></div>`).join('') || '<div class="empty">Nessun blocco ✓</div>'}</div>`;
    el.querySelectorAll('[data-blk]').forEach(r => r.onclick = () => openBlock(+r.dataset.blk));
  },

  async job(el) {
    const d = await api('/api/jobanalysis/ranking');
    const jobs = d.jobs || [];
    const draw = (q, sort) => {
      let L = jobs.filter(j => !q || j.job.toLowerCase().includes(q));
      L = L.sort(sort === 'fail' ? (a, b) => b.fail_rate - a.fail_rate : sort === 'trend' ? (a, b) => (b.trend_pct || 0) - (a.trend_pct || 0) : (a, b) => b.total_s - a.total_s);
      $('#jb-list').innerHTML = L.map(j => `<div class="row" data-job="${esc(j.job)}" style="cursor:pointer"><div class="main"><div class="t">${esc(j.job)}</div>
        <div class="s">${j.runs} esecuzioni · mediana ${dur(j.median_s)}${j.failed ? ` · <b style="color:var(--crit)">${j.failed} fallite</b>` : ''}</div></div>
        <div class="n" style="${(j.trend_pct || 0) > 20 ? 'color:var(--warn)' : ''}">${j.trend_pct != null ? (j.trend_pct > 0 ? '+' : '') + Math.round(j.trend_pct) + '%' : ''}</div></div>`).join('') || '<div class="empty">Nessun job</div>';
      document.querySelectorAll('#jb-list [data-job]').forEach(r => r.onclick = () => jobSheet(r.dataset.job));
    };
    el.innerHTML = `<input type="search" id="jb-q" placeholder="Cerca un job"><div class="chips" id="jb-s" style="margin-top:8px"><button class="chip on" data-v="tot">Più pesanti</button><button class="chip" data-v="fail">Più fallimenti</button><button class="chip" data-v="trend">In peggioramento</button></div>
      <div class="card"><h2>Ultimi ${d.days} giorni <span class="r">${jobs.length} job</span></h2><div id="jb-list"></div></div>`;
    let sort = 'tot';
    $('#jb-q').oninput = e => draw(e.target.value.toLowerCase(), sort);
    document.querySelectorAll('#jb-s .chip').forEach(c => c.onclick = () => { document.querySelectorAll('#jb-s .chip').forEach(x => x.classList.toggle('on', x === c)); sort = c.dataset.v; draw($('#jb-q').value.toLowerCase(), sort); });
    draw('', sort);
  },

  async previsioni(el) {
    const f = await api('/api/forecast');
    el.innerHTML = `<div class="card"><h2>Job in corso</h2>${(f.jobs || []).map(j => `<div class="row" style="display:block"><div class="t">${esc(j.job)}</div>
      <div class="s">avviato ${hm(j.start)} · in corso da ${dur(j.elapsed_s)}${j.median_s ? ' · di solito ' + dur(j.median_s) : ''}</div>
      ${j.eta ? `<div class="small">Fine prevista <b>${hm(j.eta)}</b>${j.eta_late ? ' (al più tardi ' + hm(j.eta_late) + ')' : ''}</div>` : ''}
      ${j.median_s ? `<div class="bar"><i class="${j.pct_of_median > 200 ? 'bad' : j.pct_of_median > 100 ? 'over' : ''}" style="width:${Math.min(100, j.pct_of_median || 0)}%"></i></div>` : ''}</div>`).join('') || '<div class="empty">Nessun job in esecuzione</div>'}</div>`;
  },

  async pbi(el) {
    const [o, errs] = await Promise.all([api('/api/pbi/overview?hours=24'), api('/api/pbi/errors').catch(() => [])]);
    const c = o.counts || {};
    if (!o.monitored) { el.innerHTML = '<div class="empty">Nessun dataset Power BI monitorato. Si configurano dalla dashboard completa.</div>'; return; }
    const ST = {Completed: ['ok', 'var(--ok)'], Failed: ['fallito', 'var(--crit)'], Unknown: ['in corso', 'var(--info)']};
    const ds = (o.datasets || []).slice().sort((a, b) => (a.status === 'Failed' ? -1 : 0) - (b.status === 'Failed' ? -1 : 0));
    el.innerHTML = `${!o.auth || !o.auth.ok ? `<div class="banner bad">Power BI non collegato: ${esc((o.auth || {}).why || 'accesso da rifare')}. Si rifà dalla dashboard completa (pagina Power BI).</div>` : ''}
      <div class="grid"><div class="tile ${c.Failed ? 'alert' : ''}"><div class="l">Falliti</div><div class="v">${c.Failed || 0}</div></div><div class="tile"><div class="l">Riusciti (24 h)</div><div class="v">${c.Completed || 0}</div></div></div>
      ${(errs || []).length ? `<div class="card"><h2>Errori per causa</h2>${errs.slice(0, 6).map(e => `<div class="row" style="display:block"><div class="t">${esc((e.hint || {}).title || e.code || 'Errore')}</div>
        <div class="s">${e.n} volte · ${e.datasets.length} dataset · ultima ${ago(e.last_ts)}</div>${(e.hint || {}).todo ? `<div class="small">${esc(e.hint.todo)}</div>` : ''}</div>`).join('')}</div>` : ''}
      <input type="search" id="pb-q" placeholder="Cerca un dataset"><div class="card" style="margin-top:8px"><h2>Dataset <span class="r">${ds.length}</span></h2><div id="pb-list"></div></div>`;
    const draw = q => { $('#pb-list').innerHTML = ds.filter(d => !q || (d.dataset_name + ' ' + d.workspace_name).toLowerCase().includes(q)).map(d => { const s = ST[d.status] || [d.status || '–', 'var(--mut)'];
      return `<div class="row" data-ds="${esc(d.dataset_id)}" style="cursor:pointer"><div class="main"><div class="t">${esc(d.dataset_name)}</div><div class="s">${esc(d.workspace_name)}${d.start_ts ? ' · ' + ago(d.start_ts) : ''}${d.fails_7d ? ' · ' + d.fails_7d + ' falliti in 7 gg' : ''}</div></div>
        <div class="n" style="color:${s[1]}">${esc(s[0])}</div></div>`; }).join('') || '<div class="empty">Nessun dataset</div>';
      document.querySelectorAll('#pb-list [data-ds]').forEach(r => r.onclick = () => pbiSheet(r.dataset.ds)); };
    $('#pb-q').oninput = e => draw(e.target.value.toLowerCase()); draw('');
  },

  async brief(el) {
    const b = await api('/api/v7/brief');
    const k = b.kpi || {};
    el.innerHTML = `<div class="small mut" style="margin-bottom:8px">Dalle ${hm(b.since)} di ${new Date(b.since * 1000).toLocaleDateString('it-IT', {weekday: 'long'})} a ora</div>
      <div class="grid"><div class="tile"><div class="l">Job</div><div class="v">${k.jobs ?? '–'}</div></div><div class="tile ${k.failed ? 'alert' : ''}"><div class="l">Falliti</div><div class="v">${k.failed ?? 0}</div></div>
      <div class="tile ${k.blocks ? 'warnb' : ''}"><div class="l">Blocchi</div><div class="v">${k.blocks ?? 0}</div></div><div class="tile"><div class="l">Incidenti</div><div class="v">${k.incidents ?? 0}</div></div></div>
      <div class="card"><h2>In breve</h2><ul class="steps">${(b.bullets || []).map(x => `<li>${esc(x)}</li>`).join('') || '<li>Notte tranquilla</li>'}${b.pbi && b.pbi.line ? `<li>${esc(b.pbi.line)}</li>` : ''}</ul></div>`;
  },

  async slo(el) {
    const d = await api('/api/v7/slo');
    const C = {ok: 'var(--ok)', risk: 'var(--warn)', breach: 'var(--crit)', bad: 'var(--crit)'};
    el.innerHTML = `<div class="card">${(d.items || []).map(s => `<div class="row"><div class="main"><div class="t">${esc(s.name)}</div><div class="s">${esc(s.note || '')}</div></div>
      <div class="n" style="color:${C[s.state] || 'var(--mut)'}">${s.value != null ? (+s.value).toFixed(s.value < 10 ? 1 : 0) : '–'} / ${esc(s.target)}</div></div>`).join('') || '<div class="empty">Nessun obiettivo</div>'}</div>`;
  },

  async server(el) {
    const d = await api('/api/fleet');
    el.innerHTML = d.servers.map(s => `<div class="card"><h2>${esc(s.name)} ${s.local ? '<span class="tag">questo</span>' : ''} <span class="r">${s.ok ? pill((s.summary || {}).level === 'crit' ? 'critical' : (s.summary || {}).level === 'warn' ? 'warning' : 'info', (s.summary || {}).headline || 'ok') : pill('critical', 'non raggiungibile')}</span></h2>
      ${((s.summary || {}).items || []).slice(0, 5).map(i => `<div class="small" style="margin:3px 0">• ${esc(i.text)}</div>`).join('')}
      ${s.url && !s.local ? `<div class="btns"><a class="btn" href="${esc(s.url)}/m/" style="text-align:center;text-decoration:none">Apri l'app di ${esc(s.name)}</a></div>` : ''}</div>`).join('');
  },

  async silenzi(el) {
    const L = await api('/api/silences');
    el.innerHTML = `<div class="card">${L.map(s => `<div class="row"><div class="main"><div class="t">${esc(s.kind || 'tutti')}${s.match ? ' · ' + esc(s.match) : ''}</div>
      <div class="s">fino alle ${hm(s.until)}${s.note ? ' · ' + esc(s.note) : ''}</div></div>${canOp() ? `<button class="btn" data-sid="${s.id}">Riattiva</button>` : ''}</div>`).join('') || '<div class="empty">Nessun silenzio attivo</div>'}</div>`;
    el.querySelectorAll('[data-sid]').forEach(b => b.onclick = async () => { await api('/api/silences/' + b.dataset.sid, {method: 'DELETE'}); toast('Avvisi riattivati'); toolOpen('silenzi', false); });
  },

  async note(el) {
    const L = await api('/api/annotations?minutes=10080');
    el.innerHTML = `<div class="btns" style="margin:0 0 10px"><button class="btn p" id="nt-add">✎ Nuova nota (registro del telefono)</button></div>
      <div class="card">${L.slice().reverse().map(n => `<div class="row" style="display:block"><div class="t">${esc(n.text || '')}</div><div class="s">${ago(n.ts)}${n.author ? ' · ' + esc(n.author) : ''}</div></div>`).join('') || '<div class="empty">Nessuna annotazione</div>'}</div>`;
    $('#nt-add').onclick = () => { go('registro'); const b = $('#rg-note'); if (b) b.click(); };
  },

  async claude(el) {
    el.innerHTML = `<div class="small mut" style="margin-bottom:8px">Claude legge i dati del server con strumenti di sola lettura e risponde. Parte solo quando premi Invia.</div>
      <textarea id="ck-q" placeholder="Es. perché stanotte il job GeneraCheckCliente è durato il doppio?"></textarea>
      <div class="btns"><button class="btn p" id="ck-go">Invia a Claude</button></div><div id="ck-out"></div>`;
    $('#ck-go').onclick = async () => {
      const q = $('#ck-q').value.trim(); if (!q) return;
      const out = $('#ck-out'); $('#ck-go').disabled = true; out.innerHTML = '<div class="box"><span class="spin"></span> Claude sta lavorando…</div>';
      try {
        const r = await api('/api/v7/ask', {method: 'POST', body: {question: q, view: 'app telefono'}});
        for (let i = 0; i < 150; i++) {
          await new Promise(ok => setTimeout(ok, 4000));
          const s = await api('/api/v7/ask/' + r.id);
          if (s.status === 'done') { const res = s.result || {}; out.innerHTML = `<div class="box"><h4>Risposta</h4><div class="md">${esc(res.analysis || res.answer || JSON.stringify(res))}</div></div>`; break; }
          if (s.status === 'error' || s.error) { out.innerHTML = `<div class="banner bad">${esc(s.error || 'errore')}</div>`; break; }
        }
      } catch (e) { out.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; }
      $('#ck-go').disabled = false;
    };
  },
};

// ---- v9.5: novità nella schermata «Ora» (le stesse della pagina iniziale sul PC)
function noiseCard(p) {
  const t = p.threshold, adm = S.role === 'admin';
  return `<div class="noise" data-case="${esc(p.case)}"><div>${esc(p.text)}</div><div class="btns" style="flex-wrap:wrap">${p.silence ? `<button class="btn p" data-n="silence">Silenzia solo questo caso (${p.silence.days} giorni)</button>` : ''}
    ${t && adm ? `<button class="btn" data-n="threshold">${t.value < t.current ? 'Abbassa' : 'Alza'} la soglia da ${esc(t.current)} a ${esc(t.value)}</button>` : ''}<button class="btn" data-n="dismiss">Lascia com'è</button></div>${t && adm ? `<div class="small mut">Soglia: ${esc(t.label)}</div>` : ''}</div>`;
}
function noiseWire(root, inSheet) {
  root.querySelectorAll('.noise').forEach(el => el.querySelectorAll('[data-n]').forEach(b => { b.onclick = async () => {
    try { const r = await api('/api/noise', {method: 'POST', body: {case: el.dataset.case, action: b.dataset.n}}); toast(r.detail); if (inSheet) closeSheet(); loadSummary(); } catch (e) { toast(e.message); }
  }; }));
}
let TODAY_SIG = '';
function renderToday() {
  const s = S.sum, el = $('#today'), wk = $('#week'); if (!el || !s) return;
  const op = canOp() && S.online, sig = JSON.stringify([s.recap, s.week, s.noise, s.fixes, op]);
  if (sig === TODAY_SIG) return; TODAY_SIG = sig;
  const r = s.recap, w = s.week;
  el.innerHTML = (r ? `<div class="card"><h2>💤 ${esc(r.title)}</h2>${r.bullets.map(b => `<div class="small" style="margin:5px 0">• ${esc(b)}</div>`).join('')}<div class="small mut" style="margin-top:6px">${esc(r.limits.join(' '))}</div>${op ? '<div class="btns"><button class="btn" id="rc-seen">Ho visto</button></div>' : ''}</div>` : '')
    + (s.fixes || []).map(a => `<div class="card"><h2>✔ Verifica conclusa: ${esc(a.result.verdict)}</h2><div class="small">${esc(a.text)} (${esc(a.target)})</div><div class="small mut">${esc(a.result.text)}</div>${op ? `<div class="btns"><button class="btn" data-fs="${a.id}">Ho visto</button></div>` : ''}</div>`).join('')
    + (op ? (s.noise || []).map(p => `<div class="card"><h2>🔕 Meno avvisi come questo?</h2>${noiseCard(p)}</div>`).join('') : '');
  wk.innerHTML = w && w.items.length ? `<div class="card"><h2>🎯 Da fare questa settimana</h2>${w.items.map((i, n) => `<details class="gd"><summary>${n + 1}. ${esc(i.title)}${i.min_week >= 1 ? ` <span style="color:var(--ok)">≈ ${dur(i.min_week * 60)} / sett.</span>` : ''}</summary><div class="small">${esc(i.why)}</div><div class="small" style="margin-top:6px"><b>Cosa fare.</b> ${esc(i.action)}</div></details>`).join('')}</div>` : '';
  noiseWire(el);
  const act = u => async () => { try { await api(u, {method: 'POST', body: {}}); loadSummary(); } catch (e) { toast(e.message); } };
  if ($('#rc-seen')) $('#rc-seen').onclick = act('/api/offline/seen');
  el.querySelectorAll('[data-fs]').forEach(b => { b.onclick = act('/api/fixes/' + b.dataset.fs + '/seen'); });
}

async function incSheet(id) {
  sheet('<div class="empty"><span class="spin"></span></div>');
  const x = await api('/api/incidents/' + id);
  sheet(`<h3>${pill(x.severity)} ${esc(x.title)}</h3><div class="meta">#${x.id} · dalle ${hm(x.first_ts)} · ${x.n_events} eventi · ${x.status === 'open' ? 'aperto' : 'chiuso'}</div>
    ${x.root_cause ? `<div class="box"><h4>Causa probabile</h4>${esc(x.root_cause)}</div>` : ''}
    <div class="box"><h4>Catena degli eventi</h4>${(x.chain || []).map(c => `<div class="small" style="margin:4px 0">${hm(c.ts)} ${pill(c.severity)} ${esc(c.message)}</div>`).join('')}</div>
    ${canOp() ? `<div class="box"><h4>Registra come è andata</h4>
      <select id="inc-out"><option>risolto</option><option>non risolto</option><option>falso allarme</option></select>
      <input type="text" id="inc-cause" placeholder="Causa (cosa era successo davvero)" style="margin-top:8px" value="${esc(x.cause_note || '')}">
      <input type="text" id="inc-act" placeholder="Azione (cosa hai fatto)" style="margin-top:8px" value="${esc(x.action_note || '')}">
      <div class="btns"><button class="btn p" id="inc-save">Salva</button></div></div>
      <div class="btns"><button class="btn" id="inc-h24">Nascondi 24 h</button><button class="btn" id="inc-h7">Nascondi 7 giorni</button></div>` : ''}`);
  if (x.outcome && $('#inc-out')) $('#inc-out').value = x.outcome;
  const sv = $('#inc-save');
  if (sv) sv.onclick = async () => {
    try { const r = await api('/api/incidents/' + id + '/resolve', {method: 'POST', body: {outcome: $('#inc-out').value, cause: $('#inc-cause').value, action: $('#inc-act').value}});
      toast('Salvato: al prossimo caso simile lo ritroverai');
      if (r.noise) { sheet(`<h3>Meno avvisi come questo?</h3>${noiseCard(r.noise)}`); noiseWire(document.querySelector('#sheet') || document, true); } else closeSheet(); if (T.view === 'incidenti') toolOpen('incidenti', false); loadSummary(); } catch (e) { toast(e.message); }
  };
  const hide = h => async () => { await api('/api/health/snooze', {method: 'POST', body: {key: 'inc:' + id, marker: x.last_ts, hours: h, label: 'Incidente #' + id}}); toast('Nascosto'); closeSheet(); };
  if ($('#inc-h24')) { $('#inc-h24').onclick = hide(24); $('#inc-h7').onclick = hide(168); }
}

async function jobSheet(job) {
  sheet('<div class="empty"><span class="spin"></span></div>');
  const d = await api('/api/jobanalysis/detail?job=' + encodeURIComponent(job));
  const runs = (d.runs || []).slice(-20).reverse();
  const mx = Math.max(1, ...runs.map(r => r.dur_s || 0));
  sheet(`<h3>${esc(job)}</h3><div class="meta">ultimi ${d.days} giorni · mediana ${dur(d.median_s)} · p95 ${dur(d.p95_s)}</div>
    <div class="box"><h4>Ultime esecuzioni</h4>${runs.map(r => `<div class="row"><div class="main"><div class="s">${new Date(r.start * 1000).toLocaleDateString('it-IT', {day: '2-digit', month: 'short'})} ${hm(r.start)}${r.status !== 1 ? ' · <b style="color:var(--crit)">' + esc(r.status_text || 'fallito') + '</b>' : ''}</div>
      <div class="bar"><i class="${r.status !== 1 ? 'bad' : r.outlier ? 'over' : ''}" style="width:${100 * (r.dur_s || 0) / mx}%"></i></div></div><div class="n">${dur(r.dur_s)}</div></div>`).join('')}</div>
    ${(d.steps || []).length > 1 ? `<div class="box"><h4>Passi</h4>${d.steps.map(s => `<div class="row"><div class="main"><div class="t">${esc(s.name)}</div><div class="s">${Math.round((s.share || 0) * 100)}% del tempo${s.fails ? ' · ' + s.fails + ' errori' : ''}</div></div><div class="n">${dur(s.median_s)}</div></div>`).join('')}</div>` : ''}
    ${(d.overlaps || []).length ? `<div class="box"><h4>Si rallenta quando gira insieme a</h4>${d.overlaps.slice(0, 4).map(o => `<div class="small">• ${esc(o.job)}: +${Math.round(o.slowdown_pct)}%</div>`).join('')}</div>` : ''}
    ${canOp() ? '<div class="btns"><button class="btn p" id="jb-ai">🧠 Analizza con Claude</button></div><div id="jb-ai-out"></div>' : ''}`);
  const b = $('#jb-ai');
  if (b) b.onclick = async () => {
    b.disabled = true; $('#jb-ai-out').innerHTML = '<div class="box"><span class="spin"></span> Claude sta analizzando: puoi chiudere, il risultato resta nella dashboard.</div>';
    try { await api('/api/jobanalysis/analyze?job=' + encodeURIComponent(job), {method: 'POST'}); } catch (e) { $('#jb-ai-out').innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; b.disabled = false; }
  };
}

async function pbiSheet(did) {
  sheet('<div class="empty"><span class="spin"></span></div>');
  const d = await api('/api/pbi/dataset/' + encodeURIComponent(did));
  const h = (d.history || []).slice(0, 15);
  const ds = d.dataset || {};
  const ST = {Completed: 'var(--ok)', Failed: 'var(--crit)', Unknown: 'var(--info)'};
  sheet(`<h3>${esc(ds.dataset_name)}</h3><div class="meta">${esc(ds.workspace_name)}${d.schedule && d.schedule.enabled ? ' · pianificato ' + esc((d.schedule.times || []).join(', ')) : ''}${d.p90_min ? ' · di solito entro ' + Math.round(d.p90_min) + ' min' : ''}</div>
    ${h[0] && h[0].status === 'Failed' ? `<div class="box"><h4>Ultimo errore</h4><div class="md small">${esc(h[0].error_message || h[0].error_code || '')}</div></div>` : ''}
    <div class="box"><h4>Ultimi refresh</h4>${h.map(r => `<div class="row"><div class="main"><div class="s">${new Date(r.start_ts * 1000).toLocaleDateString('it-IT', {day: '2-digit', month: 'short'})} ${hm(r.start_ts)} · ${esc(r.triggered_by || r.refresh_type || '')}</div></div>
      <div class="n" style="color:${ST[r.status] || 'var(--mut)'}">${r.end_ts ? dur(r.end_ts - r.start_ts) : 'in corso'}</div></div>`).join('') || '<div class="empty">Nessun refresh</div>'}</div>
    ${canOp() ? '<div class="btns"><button class="btn p" id="pb-ref">⟳ Avvia refresh adesso</button></div>' : ''}
    ${ds.web_url ? `<div class="btns"><a class="btn" href="${esc(ds.web_url)}" target="_blank" rel="noopener" style="text-align:center;text-decoration:none">Apri in Power BI</a></div>` : ''}`);
  const b = $('#pb-ref');
  if (b) b.onclick = async () => {
    b.disabled = true;
    try { await api('/api/pbi/dataset/' + encodeURIComponent(did) + '/refresh', {method: 'POST', body: {}}); toast('Refresh avviato'); b.textContent = '✔ Avviato'; }
    catch (e) { toast(e.message); b.disabled = false; }
  };
}
