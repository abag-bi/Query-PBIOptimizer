/* v9: conferme, avvisi e richieste in stile app (niente finestre native del browser). Usate da tutte le pagine della dashboard SQL. */
(function () {
  const e = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  function box(inner, onclick) {
    // v9.5: <dialog> e non <div>: sopra un'altra finestra aperta (per esempio Impostazioni) un div resterebbe nascosto dietro
    const b = document.createElement('dialog');
    b.className = 'qoaModal';
    b.style.cssText = 'position:fixed;inset:0;width:100vw;height:100vh;max-width:none;max-height:none;margin:0;padding:0;border:0;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.55)';
    b.innerHTML = `<div style="background:var(--panel,#171d25);color:var(--txt,#e6e9ee);border:1px solid var(--line,#2a3441);border-radius:14px;padding:20px 22px;width:min(460px,92vw)">${inner}</div>`;
    b.onclick = ev => onclick(ev, b);
    // Esc = Annulla (o Ok se c'è solo quello)
    b.addEventListener('cancel', ev => { ev.preventDefault(); (b.querySelector('[data-v="0"]') || b.querySelector('[data-v="1"]')).click(); });
    document.body.appendChild(b); b.showModal();
    return b;
  }
  const btns = (ok, cancel) => `<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">${cancel ? `<button data-v="0">${e(cancel)}</button>` : ''}<button data-v="1" class="primary" style="background:var(--acc,#4f9cf9);color:#fff">${e(ok)}</button></div>`;
  window.qoaConfirm = (text, ok = 'Conferma') => new Promise(res => {
    const b = box(`<p style="margin:0">${e(text)}</p>` + btns(ok, 'Annulla'), (ev, b) => { const v = ev.target.dataset && ev.target.dataset.v; if (v != null || ev.target === b) { b.remove(); res(v === '1'); } });
    b.querySelector('[data-v="1"]').focus();
  });
  window.qoaAlert = (text) => new Promise(res => {
    const b = box(`<p style="margin:0;white-space:pre-wrap">${e(text)}</p>` + btns('Ok'), (ev, b) => { if ((ev.target.dataset && ev.target.dataset.v) || ev.target === b) { b.remove(); res(); } });
    b.querySelector('[data-v="1"]').focus();
  });
  window.qoaPrompt = (text, value = '', opts = {}) => new Promise(res => {
    const b = box(`<p style="margin:0 0 8px">${e(text)}</p><input type="${opts.password ? 'password' : 'text'}" value="${e(value)}" style="width:100%;box-sizing:border-box" ${opts.readonly ? 'readonly' : ''}>` + btns(opts.ok || 'Ok', opts.readonly ? null : 'Annulla'),
      (ev, b) => { const v = ev.target.dataset && ev.target.dataset.v; if (v != null || ev.target === b) { const x = b.querySelector('input').value; b.remove(); res(v === '1' ? x : null); } });
    const i = b.querySelector('input'); i.focus(); i.select();
    i.onkeydown = ev => { if (ev.key === 'Enter') b.querySelector('[data-v="1"]').click(); };
  });
})();
