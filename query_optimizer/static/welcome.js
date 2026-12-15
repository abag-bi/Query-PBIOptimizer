/* v9: benvenuto al primo avvio (solo se QOA non è stato configurato dal Setup): server, password, accesso dal telefono. */
(function () {
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  async function go() {
    let w; try { const r = await fetch('/api/welcome', {credentials: 'same-origin'}); if (!r.ok) return; w = await r.json(); } catch (e) { return; }
    if (!w.show || document.getElementById('updBox')) return;
    const b = document.createElement('div'); b.id = 'wlcBox';
    b.style.cssText = 'position:fixed;inset:0;z-index:99998;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.55)';
    b.innerHTML = `<div style="background:var(--panel,#171d25);color:var(--txt,#e6e9ee);border:1px solid var(--line,#2a3441);border-radius:14px;padding:22px 24px;width:min(480px,92vw)">
      <h3 style="margin:0 0 6px">Benvenuto in QOA</h3><p class="mut" style="margin:0 0 12px">Tre domande e sei pronto. Puoi cambiare tutto dopo nelle Impostazioni.</p>
      <label style="display:block;margin:8px 0">Server SQL da monitorare<br><input id="wlcSrv" value="${esc(w.server)}" style="width:100%"></label>
      <label style="display:block;margin:8px 0">Password della dashboard (almeno 8 caratteri, facoltativa)<br><input id="wlcPw" type="password" style="width:100%" autocomplete="new-password"></label>
      <label style="display:flex;gap:8px;align-items:center;margin:10px 0"><input id="wlcPh" type="checkbox"> Usa QOA anche dal telefono / da altri PC (crea il certificato HTTPS, serve la password)</label>
      <p id="wlcMsg" class="mut" style="min-height:18px"></p>
      <div style="display:flex;gap:8px;flex-wrap:wrap"><button id="wlcGo" style="background:var(--acc,#4f9cf9);color:#fff">Salva</button>
      <button id="wlcLater">Più tardi</button><button id="wlcNo">Non chiedere più</button></div></div>`;
    document.body.appendChild(b);
    const msg = t => { document.getElementById('wlcMsg').innerHTML = t; };
    document.getElementById('wlcLater').onclick = () => b.remove();
    document.getElementById('wlcNo').onclick = async () => { await fetch('/api/welcome', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: '{"action":"dismiss"}'}).catch(() => 0); b.remove(); };
    document.getElementById('wlcGo').onclick = async () => {
      const pw = document.getElementById('wlcPw').value, ph = document.getElementById('wlcPh').checked;
      if (pw && pw.length < 8) { msg('La password deve avere almeno 8 caratteri.'); return; }
      if (ph && !pw) { msg('Per il telefono serve una password.'); return; }
      msg('Salvo…');
      try {
        const r = await fetch('/api/welcome', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({action: 'apply', server: document.getElementById('wlcSrv').value, password: pw, phone: ph})});
        const j = await r.json(); if (!r.ok) throw new Error(j.detail || 'errore');
        msg('✔ ' + esc((j.log || []).join(' · ')) + '<br><b>Riavvia QOA</b> (icona → Esci, poi riaprilo) per usare le nuove impostazioni.');
        document.getElementById('wlcGo').remove(); document.getElementById('wlcLater').textContent = 'Chiudi'; document.getElementById('wlcNo').remove();
      } catch (e) { msg('✗ ' + esc(e.message)); }
    };
  }
  setTimeout(go, 1500);
})();
