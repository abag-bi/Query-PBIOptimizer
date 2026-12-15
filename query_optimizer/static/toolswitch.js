/* v8.4: selettore SQL Server / Power BI a due schede, uguale nelle due pagine.
   <div id="toolSwitch" data-active="sql|pbi"></div>
   Ogni scheda mostra lo stato dello strumento (così si vede cosa succede dall'altra parte senza cambiare pagina).
   Tasti: Alt+1 SQL Server, Alt+2 Power BI. */
(function () {
  const host = document.getElementById('toolSwitch');
  if (!host) return;
  const active = host.dataset.active || (location.pathname.startsWith('/pbi') ? 'pbi' : 'sql');
  const css = document.createElement('style');
  css.textContent = `
  #toolSwitch{display:flex;background:var(--bg,#0f1419);border:1px solid var(--line,#2a3441);border-radius:12px;padding:3px;gap:3px;flex:none}
  #toolSwitch a{display:flex;align-items:center;gap:9px;padding:4px 12px 4px 9px;border-radius:9px;border:1px solid transparent;text-decoration:none;color:var(--mut,#8b96a5);min-width:150px;box-sizing:border-box}
  #toolSwitch a:hover{background:var(--panel,#1a222d)}
  #toolSwitch a.on{color:var(--txt,var(--fg,#e6e9ee));cursor:default}
  #toolSwitch a.on.sql{background:rgba(79,156,249,.16);border-color:var(--acc,#4f9cf9)}
  #toolSwitch a.on.pbi{background:rgba(242,200,17,.14);border-color:var(--pbi,#f2c811)}
  #toolSwitch svg{width:18px;height:18px;flex:none}
  #toolSwitch .t{line-height:1.2;white-space:nowrap}#toolSwitch .t b{display:block;font-size:13px;font-weight:650}
  #toolSwitch .t small{font-size:11px;display:block;min-height:13px}
  #toolSwitch .ok{color:var(--ok,#34d399)}#toolSwitch .warn{color:var(--warn,#f5b041)}#toolSwitch .bad{color:var(--crit,#f87171)}#toolSwitch .mut{color:var(--mut,#8b96a5)}
  @media (max-width:860px){#toolSwitch a{min-width:0;padding:4px 8px}#toolSwitch .t small{display:none}}
  `;
  document.head.appendChild(css);
  const SQL_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="var(--acc,#4f9cf9)" stroke-width="1.8" aria-hidden="true"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg>';
  const PBI_ICON = '<svg viewBox="0 0 24 24" fill="var(--pbi,#f2c811)" aria-hidden="true"><rect x="3" y="11" width="4" height="10" rx="1"/><rect x="10" y="6" width="4" height="15" rx="1"/><rect x="17" y="2" width="4" height="19" rx="1"/></svg>';
  const tab = (id, href, icon, name) => `<a href="${href}" class="${id}${active === id ? ' on' : ''}" ${active === id ? 'aria-current="page"' : ''} data-tool="${id}" title="${name} (Alt+${id === 'sql' ? 1 : 2})">${icon}<span class="t"><b>${name}</b><small id="tsS_${id}" class="mut">…</small></span></a>`;
  host.setAttribute('role', 'navigation'); host.setAttribute('aria-label', 'Strumento');
  host.innerHTML = tab('sql', '/sql', SQL_ICON, 'SQL Server') + tab('pbi', '/pbi', PBI_ICON, 'Power BI');
  const set = (id, cls, text) => { const e = document.getElementById('tsS_' + id); if (e) { e.className = cls; e.textContent = text; } };
  const j = u => fetch(u, {credentials: 'same-origin'}).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); });
  async function refresh() {
    try {
      const h = await j('/api/health/summary'), n = (h.items || []).filter(i => i.level !== 'info').length;
      if (h.level === 'crit') set('sql', 'bad', '● serve attenzione');
      else if (n) set('sql', 'warn', '● ' + n + (n === 1 ? ' da guardare' : ' da guardare'));
      else set('sql', 'ok', '● nella norma');
    } catch (e) { set('sql', 'mut', ''); }
    try {
      const o = await j('/api/pbi/overview?hours=24'), c = o.counts || {};
      if (!o.monitored) set('pbi', 'mut', 'nessun dataset');
      else if (c.Failed) set('pbi', 'bad', '● ' + c.Failed + (c.Failed === 1 ? ' fallito' : ' falliti'));
      else if (c.Unknown) set('pbi', 'warn', '● ' + c.Unknown + ' in corso');
      else set('pbi', 'ok', '● tutto aggiornato');
    } catch (e) { set('pbi', 'mut', 'non configurato'); }
  }
  window.toolSwitchRefresh = refresh;
  refresh(); setInterval(refresh, 10000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  document.addEventListener('keydown', e => {
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === '1' && active !== 'sql') location = '/sql';
    if (e.key === '2' && active !== 'pbi') location = '/pbi';
  });
})();
