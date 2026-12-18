/* v8.6: avviso «nuova versione» con tre scelte (installa ora / più tardi / salta questa versione).
   Incluso in index.html e pbi.html. Solo per gli amministratori (o se non c'è login). */
(function () {
  if (window.__qoaUpd) return; window.__qoaUpd = true;
  const j = (u, o) => fetch(u, Object.assign({credentials: 'same-origin'}, o || {})).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); });
  const post = (u, b) => j(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  let admin = null, open = false;
  const css = document.createElement('style');
  css.textContent = `#updBox{position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.55)}
  #updBox .c{background:var(--panel,#171d25);color:var(--txt,#e6e9ee);border:1px solid var(--line,#2a3441);border-radius:14px;padding:22px 24px;width:min(460px,92vw);box-shadow:0 20px 60px rgba(0,0,0,.5)}
  #updBox h3{margin:0 0 4px;font-size:18px}#updBox p{margin:6px 0;color:var(--mut,#8b96a5);font-size:13px}
  #updBox pre{white-space:pre-wrap;max-height:130px;overflow:auto;background:var(--bg,#0f1419);border:1px solid var(--line,#2a3441);border-radius:8px;padding:8px 10px;font:12px/1.4 inherit;margin:8px 0}
  #updBox .b{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}#updBox button{font:inherit;font-size:13px;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;background:var(--line,#2a3441);color:inherit}
  #updBox button.p{background:var(--acc,#4f9cf9);color:#fff;font-weight:600}#updBox .e{color:var(--crit,#f87171)}`;
  document.head.appendChild(css);
  function close() { const b = document.getElementById('updBox'); if (b) b.remove(); open = false; }
  function show(s) {
    open = true; close(); open = true;
    const b = document.createElement('div'); b.id = 'updBox'; b.setAttribute('role', 'dialog'); b.setAttribute('aria-modal', 'true');
    b.innerHTML = `<div class="c"><h3>Nuova versione di QOA: ${esc(s.latest)}</h3><p>Stai usando la ${esc(s.current)}.</p>
      ${s.notes ? `<pre>${esc(s.notes)}</pre>` : ''}
      <p id="updMsg">${s.installable ? 'Se installi ora, QOA si chiude, si aggiorna e riparte da solo (impostazioni e dati restano).' : 'Questa copia non può aggiornarsi da sola: scarica la nuova versione dalla pagina della Release.'}</p>
      <div class="b">${s.installable ? '<button class="p" id="updGo">Installa ora e riavvia</button>' : `<button class="p" id="updOpen">Apri la pagina di download</button>`}
      <button id="updLater">Più tardi (24 h)</button><button id="updSkip">Salta questa versione</button></div></div>`;
    document.body.appendChild(b);
    const msg = t => { document.getElementById('updMsg').innerHTML = t; };
    document.getElementById('updLater').onclick = async () => { await post('/api/update/gh/later', {hours: 24}).catch(() => 0); close(); };
    document.getElementById('updSkip').onclick = async () => { await post('/api/update/gh/skip', {version: s.latest}).catch(() => 0); close(); };
    const o = document.getElementById('updOpen'); if (o) o.onclick = () => { window.open(s.url, '_blank'); };
    const g = document.getElementById('updGo');
    if (g) g.onclick = async () => {
      g.disabled = true; msg('Scarico l\'aggiornamento…');
      try { const r = await post('/api/update/gh/install'); if (!r.ok) throw new Error(r.error || 'errore'); } catch (e) { msg('<span class="e">Non riesco ad aggiornare: ' + esc(e.message) + '</span>'); g.disabled = false; return; }
      let down = false;
      const t = setInterval(async () => {
        try {
          const st = await j('/api/update/gh');
          if (st.install_error) { clearInterval(t); msg('<span class="e">Aggiornamento non riuscito: ' + esc(st.install_error) + '</span>'); g.disabled = false; return; }
          if (down && st.current === s.latest) { clearInterval(t); location.reload(); return; }
          msg(st.phase === 'installing' ? 'Installo… QOA si riavvia tra poco, questa pagina si ricarica da sola.' : 'Scarico l\'aggiornamento…');
        } catch (e) { down = true; msg('QOA si sta riavviando…'); }
      }, 2500);
    };
  }
  async function tick(force) {
    if (open && !force) return;
    try {
      if (admin === null) { const me = await j('/api/me'); admin = me.role === 'admin' || !me.auth; }
      if (!admin) return;
      const s = await j('/api/update/gh');
      const lr = s.last_result;
      if (lr) {
        post('/api/update/gh/ack').catch(() => 0);
        if (lr.ok) { info('Aggiornamento a ' + esc(lr.version) + ' completato.'); return; }
        info('<span class="e">Aggiornamento a ' + esc(lr.version) + ' non riuscito: ' + esc(lr.error || '') + '.</span> ' + (lr.restored ? 'Ho rimesso la versione precedente, che è quella in uso.' : '') + ' Dettagli in data\\updates\\setup.log.');
        return;
      }
      if (force && s.available && !s.skipped) { show(s); return; }
      if (s.show_popup) { show(s); post('/api/update/gh/prompted', {version: s.latest}).catch(() => 0); }
    } catch (e) { /* offline o non configurato: niente popup */ }
  }
  function info(html) {
    close(); open = true;
    const b = document.createElement('div'); b.id = 'updBox';
    b.innerHTML = `<div class="c"><h3>Aggiornamenti</h3><p>${html}</p><div class="b"><button class="p" id="updOk">Ok</button></div></div>`;
    document.body.appendChild(b); document.getElementById('updOk').onclick = close;
  }
  window.qoaCheckUpdate = async () => {
    try {
      const s = await post('/api/update/gh/check');
      if (s.available) { show(s); return s; }
      if (s.error) info('Non riesco a controllare: <span class="e">' + esc(s.error) + '</span>');
      else if (!s.enabled) info('Il controllo degli aggiornamenti è spento o manca il repository (Impostazioni → Aggiornamenti).');
      else info('Sei aggiornato: versione ' + esc(s.current) + '.');
      return s;
    } catch (e) { info('Non riesco a controllare gli aggiornamenti (serve un account amministratore).'); return null; }
  };
  // v9.2: aperta dalla notifica push «nuova versione» (?aggiorna=1): mostra subito l'avviso anche se era già stato visto
  const fromPush = /[?&]aggiorna=1/.test(location.search);
  if (fromPush) try { history.replaceState(null, '', location.pathname + location.hash); } catch (e) { /* niente */ }
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', e => { if (e.data && e.data.type === 'open-notification' && /aggiorna=1/.test(e.data.url || '')) tick(true); });
  setTimeout(() => tick(fromPush), fromPush ? 800 : 4000); setInterval(tick, 5 * 60 * 1000);
})();
