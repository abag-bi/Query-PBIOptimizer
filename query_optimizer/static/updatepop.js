/* Avviso «nuova versione» (installa ora / più tardi / salta questa versione) e avanzamento dell'aggiornamento.
   v9.8: novità in elenco; barra con percentuale, velocità e tempo rimasto del download; installazione con percentuale stimata; esito chiaro.
   Incluso in index.html e pbi.html. Solo per gli amministratori (o se non c'è login). */
(function () {
  if (window.__qoaUpd) return; window.__qoaUpd = true;
  const j = (u, o) => fetch(u, Object.assign({credentials: 'same-origin', cache: 'no-store'}, o || {})).then(r => {
    if (!r.ok) { const e = new Error('errore ' + r.status); e.status = r.status; throw e; }
    return r.json();
  });
  const post = (u, b) => j(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const $ = id => document.getElementById(id);
  const mb = n => (n / 1048576).toLocaleString('it-IT', {maximumFractionDigits: 1, minimumFractionDigits: 1}) + ' MB';
  const secs = s => { s = Math.max(0, Math.round(s)); return s < 60 ? s + ' s' : Math.floor(s / 60) + ' min' + (s % 60 ? ' ' + (s % 60) + ' s' : ''); };
  const day = iso => {
    const d = new Date(iso), now = new Date(); if (isNaN(d)) return '';
    const yest = new Date(now); yest.setDate(now.getDate() - 1);
    if (d.toDateString() === now.toDateString()) return 'oggi';
    return d.toDateString() === yest.toDateString() ? 'ieri' : 'il ' + d.toLocaleDateString('it-IT', {day: 'numeric', month: 'long'});
  };
  let admin = null, open = false, timer = null;
  const css = document.createElement('style');
  css.textContent = `
  #updBox{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.6);font-size:13.5px;line-height:1.5}
  #updBox [hidden]{display:none!important}
  #updBox .c{background:var(--panel,#171d25);color:var(--txt,#e6e9ee);border:1px solid var(--line,#2a3441);border-radius:14px;width:min(520px,94vw);max-height:90vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 70px rgba(0,0,0,.55)}
  #updBox .hd{display:flex;gap:14px;align-items:center;padding:20px 22px 16px}
  #updBox .ic{flex:none;width:42px;height:42px;border-radius:12px;display:grid;place-items:center;background:var(--acc,#4f9cf9);color:#0b1220}
  #updBox .ic.ok{background:var(--ok,#4ade80)}#updBox .ic.bad{background:var(--crit,#f87171)}#updBox .ic svg{width:22px;height:22px}
  #updBox .tt{flex:1;min-width:0}#updBox h3{margin:0;font-size:18px;font-weight:600;line-height:1.3;color:inherit;text-transform:none;letter-spacing:0}
  #updBox .sub{color:var(--mut,#8b96a5);font-size:13px}
  #updBox .bd{padding:0 22px;overflow:auto}
  #updBox .lb{font-weight:600;margin:0 0 6px}
  #updBox ul{margin:0 0 14px;padding:12px 14px 12px 30px;background:var(--bg,#0f1419);border:1px solid var(--line,#2a3441);border-radius:10px;max-height:190px;overflow:auto;scrollbar-width:thin;scrollbar-color:var(--line,#2a3441) transparent}
  #updBox li{margin:3px 0;overflow-wrap:anywhere}#updBox li::marker{color:var(--acc,#4f9cf9)}
  #updBox p{margin:0;color:var(--mut,#8b96a5);font-size:13px}
  #updBox .ft{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:18px 22px 20px}#updBox .ft:empty{padding:0 0 22px}
  #updBox button{font:inherit;border-radius:9px;padding:8px 14px;min-height:38px;cursor:pointer;border:1px solid var(--line,#2a3441);background:var(--bg,#0f1419);color:inherit}
  #updBox button:hover{border-color:var(--mut,#8b96a5)}
  #updBox button.p{background:var(--acc,#4f9cf9);border-color:var(--acc,#4f9cf9);color:#0b1220;font-weight:600}
  #updBox button.l{background:none;border-color:transparent;color:var(--mut,#8b96a5);padding:8px 4px;margin-left:auto}#updBox button.l:hover{color:inherit;text-decoration:underline}
  [data-theme=light] #updBox :is(button.p,.ic){color:#fff}
  #updBox .now{display:flex;align-items:baseline;justify-content:space-between;gap:12px}#updBox .now span{font-weight:600}
  #updBox .now b{font-size:28px;font-weight:600;line-height:1.2;font-variant-numeric:tabular-nums}
  #updBox .now small{font-size:13px;font-weight:400;color:var(--mut,#8b96a5)}
  #updBox .updbar{height:10px;border-radius:99px;background:var(--line,#2a3441);overflow:hidden;margin:8px 0}
  #updBox .updbar i{display:block;height:100%;width:0;border-radius:99px;background:var(--acc,#4f9cf9);transition:width .6s linear}
  #updBox .updbar.ind i{width:30%;animation:updInd 1.4s ease-in-out infinite;transition:none}
  #updBox .updbar.ok i{background:var(--ok,#4ade80)}#updBox .updbar.bad i{background:var(--crit,#f87171)}
  @keyframes updInd{from{transform:translateX(-100%)}to{transform:translateX(340%)}}
  #updBox #updDet{font-variant-numeric:tabular-nums;min-height:20px;overflow-wrap:anywhere}
  #updBox .steps{display:flex;gap:8px 18px;flex-wrap:wrap;margin-top:16px;color:var(--mut,#8b96a5);font-size:13px}
  #updBox .steps span::before{content:"○";margin-right:6px}#updBox .steps .on{color:var(--txt,#e6e9ee);font-weight:600}#updBox .steps .on::before{content:"●";color:var(--acc,#4f9cf9)}
  #updBox .steps .done::before{content:"✓";color:var(--ok,#4ade80)}
  #updBox .e{color:var(--crit,#f87171)}
  @media (prefers-reduced-motion:reduce){#updBox .updbar.ind i{animation:none;width:100%;opacity:.45}#updBox .updbar i{transition:none}}`;
  document.head.appendChild(css);
  const svg = d => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
  const ICON = {up: svg('M12 19V5M5 12l7-7 7 7'), ok: svg('M5 12.5l4.5 4.5L19 7.5'), bad: svg('M12 6v8M12 18h.01')};

  function stop() { if (timer) { clearInterval(timer); timer = null; } }
  function close() { stop(); const b = $('updBox'); if (b) b.remove(); open = false; }
  function head(kind, title, sub) {
    $('updIc').className = 'ic ' + kind; $('updIc').innerHTML = ICON[kind]; $('updTitle').textContent = title; $('updSub').textContent = sub || '';
  }
  function frame(kind, title, sub, body, foot) {
    close(); open = true;
    const b = document.createElement('div'); b.id = 'updBox'; b.setAttribute('role', 'dialog'); b.setAttribute('aria-modal', 'true'); b.setAttribute('aria-labelledby', 'updTitle');
    b.innerHTML = `<div class="c"><div class="hd"><div id="updIc"></div><div class="tt"><h3 id="updTitle"></h3><div class="sub" id="updSub"></div></div></div>
      <div class="bd">${body}</div><div class="ft" id="updFoot">${foot}</div></div>`;
    document.body.appendChild(b); head(kind, title, sub);
    const p = b.querySelector('button.p'); if (p) p.focus();
  }

  /* Note di GitHub («## What's Changed», «* v9.7.0: titolo by @utente in https://…/pull/7», «**Full Changelog**…») → elenco leggibile. */
  function notes(text) {
    return String(text || '').split(/\r?\n/).map(l => l.trim())
      .filter(l => l && !/^#{1,6}\s/.test(l) && !/^\*\*Full Changelog\*\*/i.test(l))
      .map(l => l.replace(/^[*-]\s+/, '').replace(/\s+by\s+@\S+\s+in\s+https?:\/\/\S+$/, '').replace(/^(QOA\s+)?v?\d+(\.\d+)+\s*:\s*/i, '').replace(/\*\*(.+?)\*\*/g, '$1').replace(/`/g, ''))
      .filter(Boolean).map(l => l.charAt(0).toUpperCase() + l.slice(1));
  }

  function show(s) {
    const list = notes(s.notes);
    const sub = ['Stai usando la ' + s.current, s.published && day(s.published) ? 'pubblicata ' + day(s.published) : '',
      s.installable && s.size ? (s.downloaded ? 'già scaricata' : mb(s.size) + ' da scaricare') : ''].filter(Boolean).join(' · ');
    frame('up', 'Nuova versione di QOA: ' + s.latest, sub,
      (list.length ? `<div class="lb">Novità</div><ul>${list.map(l => `<li>${esc(l)}</li>`).join('')}</ul>` : '') +
      `<p>${s.installable ? 'QOA si chiude, si aggiorna e riparte da solo. Impostazioni e dati restano.' : 'Questa copia non può aggiornarsi da sola: scarica la nuova versione dalla pagina della Release.'}</p>`,
      `<button class="p" id="updGo">${s.installable ? 'Installa ora e riavvia' : 'Apri la pagina di download'}</button>
      <button id="updLater">Più tardi (24 h)</button><button class="l" id="updSkip">Salta questa versione</button>`);
    $('updGo').onclick = () => { if (s.installable) run(s); else window.open(s.url, '_blank'); };
    $('updLater').onclick = async () => { await post('/api/update/gh/later', {hours: 24}).catch(() => 0); close(); };
    $('updSkip').onclick = async () => { await post('/api/update/gh/skip', {version: s.latest}).catch(() => 0); close(); };
  }

  /* pct null = durata sconosciuta (barra che scorre). */
  function progress(step, label, pct, detail, about) {
    $('updLbl').textContent = label; $('updDet').textContent = detail || '';
    $('updPct').innerHTML = pct == null ? '' : (about ? '<small>circa</small> ' : '') + Math.floor(pct) + '%';
    const bar = $('updBar'); bar.className = 'updbar' + (pct == null ? ' ind' : ''); bar.firstElementChild.style.width = pct == null ? '' : pct + '%';
    if (pct == null) bar.removeAttribute('aria-valuenow'); else bar.setAttribute('aria-valuenow', Math.floor(pct));
    document.querySelectorAll('#updBox .steps span').forEach((e, i) => { e.className = i < step ? 'done' : i === step ? 'on' : ''; });
  }

  function run(s) {
    frame('up', 'Aggiorno QOA alla ' + s.latest, 'Stai usando la ' + s.current,
      `<div class="now"><span id="updLbl" aria-live="polite"></span><b id="updPct"></b></div>
      <div class="updbar" id="updBar" role="progressbar" aria-label="Avanzamento" aria-valuemin="0" aria-valuemax="100"><i></i></div><p id="updDet"></p>
      <div class="steps"><span>Scarico</span><span>Installo</span><span>Riavvio</span></div>`, '');
    const t0 = Date.now(), typical = s.typical_seconds || 60;
    let tInst = 0, down = false, back = 0, busy = false, ended = false;
    const end = () => { ended = true; stop(); };
    const fail = (msg, sub) => {
      end(); head('bad', 'Aggiornamento non riuscito', sub);
      $('updLbl').textContent = ''; $('updPct').textContent = ''; $('updBar').className = 'updbar bad'; $('updBar').firstElementChild.style.width = '100%';
      $('updDet').innerHTML = `<span class="e">${esc(msg)}</span>`; document.querySelector('#updBox .steps').hidden = true;
      $('updFoot').innerHTML = '<button class="p" id="updRetry">Riprova</button><button id="updClose">Chiudi</button>';
      $('updRetry').onclick = () => run(s); $('updClose').onclick = close;
    };
    const done = () => {
      end(); head('ok', 'QOA è aggiornato alla ' + s.latest, 'Completato in ' + secs((Date.now() - t0) / 1000));
      progress(3, 'Fatto', 100, 'Ricarico la pagina…'); $('updBar').className = 'updbar ok';
      try { sessionStorage.setItem('qoaUpdSeen', s.latest); } catch (e) { /* niente */ }
      setTimeout(() => location.reload(), 1500);
    };
    // Mentre il Setup lavora QOA è chiuso e non può dire a che punto è: percentuale stimata sulla durata abituale, ferma al 95%.
    const installing = () => {
      if (!tInst) tInst = Date.now();
      const el = (Date.now() - tInst) / 1000;
      progress(1, 'Installo la nuova versione', Math.min(95, el / typical * 90), `Da ${secs(el)}, ` + (el > typical * 1.5 ? 'ci sta mettendo più del solito.' : `di solito ${secs(typical)}. QOA resta chiuso per poco.`), true);
      if (el > 900) fail('QOA non risponde da 15 minuti. Riaprilo dal menu Start; i dettagli sono in data\\updates\\update.log.');
    };
    async function poll() {
      let st;
      try { st = await j('/api/update/gh'); } catch (e) {
        if (ended) return;
        if (e.status === 401 || e.status === 403) { end(); location.reload(); return; }   // riavviato: serve di nuovo il login
        down = true; back = 0; installing(); return;
      }
      if (ended) return;
      if (st.current === s.latest) { done(); return; }
      if (st.install_error) { fail(st.install_error, 'Resti sulla ' + st.current); return; }
      const lr = st.last_result;
      if (lr && !lr.ok && lr.ts * 1000 > t0 - 5000) {
        post('/api/update/gh/ack').catch(() => 0);
        fail('Motivo: ' + (lr.error || 'la nuova versione non è partita') + '. Dettagli in data\\updates\\setup.log.', lr.restored ? 'Ho rimesso la ' + st.current + ', che è quella in uso' : ''); return;
      }
      if (st.phase === 'downloading') {
        const d = st.download || {};
        if (d.active && d.total) {
          const left = d.bps ? (d.total - d.done) / d.bps : 0;
          progress(0, 'Scarico l\'aggiornamento', Math.min(100, d.done / d.total * 100), `${mb(d.done)} di ${mb(d.total)}` + (d.bps ? ` · ${mb(d.bps)}/s` : '') + (left >= 1 ? ` · mancano ${secs(left)}` : ''));
        } else progress(0, 'Controllo il file scaricato', null, '');
        return;
      }
      if (st.phase === 'installing') { installing(); return; }
      // QOA risponde con la versione di prima e non sta installando: aspetta l'esito del guardiano, poi si arrende
      if (!back) back = Date.now();
      if (Date.now() - back > 30000) { fail(down ? 'QOA è ripartito con la versione di prima. Dettagli in data\\updates\\update.log.' : 'Il Setup non è partito. Dettagli in data\\updates\\update.log.', 'Resti sulla ' + st.current); return; }
      progress(2, 'QOA è ripartito, controllo la versione', null, '');
    }
    progress(0, 'Preparo l\'aggiornamento', null, '');
    post('/api/update/gh/install').then(r => {
      if (!r.ok) throw new Error(r.error || 'errore');
      const go = async () => { if (busy) return; busy = true; try { await poll(); } finally { busy = false; } };
      timer = setInterval(go, 1000); go();
    }).catch(e => fail(e.message, 'Resti sulla ' + s.current));
  }

  async function tick(force) {
    if (open && !force) return;
    if (timer) return;                       // aggiornamento in corso in questa finestra
    try {
      if (admin === null) { const me = await j('/api/me'); admin = me.role === 'admin' || !me.auth; }
      if (!admin) { if (force === 'menu') info('bad', 'Serve un amministratore', 'Per installare l\'aggiornamento entra con un account amministratore.'); return; }
      const s = await j('/api/update/gh');
      const lr = s.last_result;
      if (lr) {
        post('/api/update/gh/ack').catch(() => 0);
        let seen = null; try { seen = sessionStorage.getItem('qoaUpdSeen'); sessionStorage.removeItem('qoaUpdSeen'); } catch (e) { /* niente */ }
        if (lr.ok) { if (seen !== lr.version) info('ok', 'QOA è aggiornato alla ' + lr.version, 'Impostazioni e dati sono rimasti come prima.'); return; }
        info('bad', 'Aggiornamento alla ' + lr.version + ' non riuscito', '<span class="e">' + esc(lr.error || '') + '</span> ' + (lr.restored ? 'Ho rimesso la versione precedente, che è quella in uso.' : '') + ' Dettagli in data\\updates\\setup.log.');
        return;
      }
      if (force === 'menu') {     // chiesta dall'icona vicino all'orologio: si apre anche se rimandata o saltata
        if (s.available) show(s); else info('ok', 'QOA è aggiornato', 'Stai usando la ' + esc(s.current) + '.');
        return;
      }
      if (force === true && s.available && !s.skipped) { show(s); return; }
      if (s.show_popup) { show(s); post('/api/update/gh/prompted', {version: s.latest}).catch(() => 0); }
    } catch (e) { /* offline o non configurato: niente popup */ }
  }
  function info(kind, title, html) {
    frame(kind, title, '', `<p>${html}</p>`, '<button class="p" id="updOk">Ok</button>');
    $('updOk').onclick = close;
  }
  window.qoaCheckUpdate = async () => {
    try {
      const s = await post('/api/update/gh/check');
      if (s.available) { show(s); return s; }
      if (s.error) info('bad', 'Non riesco a controllare', '<span class="e">' + esc(s.error) + '</span>');
      else if (!s.enabled) info('up', 'Controllo aggiornamenti spento', 'È spento o manca il repository (Impostazioni → Aggiornamenti).');
      else info('ok', 'QOA è aggiornato', 'Stai usando la ' + esc(s.current) + ', la versione più recente.');
      return s;
    } catch (e) { info('bad', 'Non riesco a controllare', 'Per controllare gli aggiornamenti serve un account amministratore.'); return null; }
  };
  // v9.2: aperta dalla notifica push «nuova versione» (?aggiorna=1): mostra subito l'avviso anche se era già stato visto
  const fromPush = /[?&]aggiorna=1/.test(location.search);
  // v9.9: aperta dal menu dell'icona (/sql#aggiorna). Si legge subito, prima che la navigazione riscriva l'indirizzo.
  const fromTray = location.hash === '#aggiorna';
  if (fromPush || fromTray) try { history.replaceState(null, '', location.pathname + (fromTray ? '' : location.hash)); } catch (e) { /* niente */ }
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', e => { if (e.data && e.data.type === 'open-notification' && /aggiorna=1/.test(e.data.url || '')) tick(true); });
  setTimeout(() => tick(fromTray ? 'menu' : fromPush), fromPush || fromTray ? 800 : 4000); setInterval(tick, 5 * 60 * 1000);
})();
