/* v9.9: «Perché il server è lento adesso?» nello Stato di salute. I dati arrivano da /api/now (whynow.py).
   Si aggiorna con il timer della pagina iniziale e riscrive solo se qualcosa è cambiato: niente sfarfallio. */
(function () {
  'use strict';
  const big = n => window.qoaFmt ? qoaFmt.big(n) : fmtN(n);
  const dur = s => s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toLocaleString('it-IT', {maximumFractionDigits: 1}) + ' h';
  const at = t => new Date(t * 1000).toLocaleTimeString('it-IT', {hour: '2-digit', minute: '2-digit'});
  let last = '';

  function culprit(c, i) {
    const who = [c.role === 'blocca' ? 'Blocca gli altri' : '', c.kind === 'job' ? 'Job' : 'Sessione ' + c.session_id, c.login, c.db, c.obj && c.obj !== c.label ? c.obj : ''].filter(Boolean);
    const nums = [c.cpu_share != null ? `CPU: ${c.cpu_share}% tra le sessioni viste` : '', c.reads ? `${big(c.reads)} pagine lette` : '',
      c.running ? `gira da ${dur(c.elapsed_s)}${c.usual_s ? ` (di solito ${dur(c.usual_s)})` : ''}` : 'ora non è più in corso', c.eta ? `fine verso le ${at(c.eta)}` : ''].filter(Boolean);
    return `<div class="hitem ${c.role === 'blocca' ? 'crit' : ''}"><div class="ht"><b>${esc(c.label)}</b> ${c.longer ? '<span class="tag warn">più lungo del solito</span>' : ''}
      <div class="mut">${esc(who.join(' · '))}</div><div class="mut">${esc(nums.join(' · '))}</div></div><button data-w="${i}">Apri</button></div>`;
  }

  function render(d) {
    const box = $('hmWhy'); if (!box) return;
    let html;
    if (d.state === 'calmo' || d.state === 'dati_vecchi') html = `<p class="whyq ${d.state === 'calmo' ? 'ok' : 'warn'}">${esc(d.headline)}</p>`;
    else html = `<div class="card whyc ${d.state === 'bloccato' ? 'crit' : 'warn'}"><h2>Perché il server è lento adesso?</h2><p class="whyh">${esc(d.headline)}</p>` +
      (d.facts.length ? `<ul>${d.facts.map(f => `<li>${esc(f.text)}</li>`).join('')}</ul>` : '') + d.top.map(culprit).join('') +
      (d.next ? `<p class="whyn"><b>Cosa fare.</b> ${esc(d.next)}</p>` : '') + '</div>';
    if (html === last) return;
    const had = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset.w : null;
    box.innerHTML = last = html;
    box.querySelectorAll('button[data-w]').forEach(b => { const c = d.top[+b.dataset.w]; b.onclick = () => (c.job ? openJobAnalysis(c.job) : sessionDetail(c.session_id)); });
    if (had != null) { const b = box.querySelector(`button[data-w="${had}"]`); if (b) b.focus(); }
  }

  window.whyLoad = async function () {
    try { render(await get('/api/now')); } catch (e) { console.warn(e); }      // al prossimo giro si riprova
  };
  if ($('mainHOME').style.display !== 'none') window.whyLoad();
})();
