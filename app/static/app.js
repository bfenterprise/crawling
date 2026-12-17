function csrf() { return document.querySelector('meta[name="csrf-token"]').content; }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function fmtTime(sec) { sec = Math.round(sec); const m = Math.floor(sec / 60), s = sec % 60; return m ? `${m}m ${s}s` : `${s}s`; }

function renderSummary(summary) {
  const box = document.getElementById('summary');
  if (!summary || !summary.overview) { box.innerHTML = ''; return; }
  const ov = summary.overview;
  let html = '<div class="card"><p class="eyebrow">Panoramica</p><h2>I numeri della scansione</h2><div class="stats">';
  for (const [k, label] of window.OVERVIEW.slice(0, 12)) {
    html += `<div><b>${esc(ov[k] ?? '–')}</b><span>${esc(label)}</span></div>`;
  }
  html += '</div></div><div class="card"><p class="eyebrow">Problemi</p><h2>Cosa sistemare</h2><div class="issues">';
  for (const issue of window.ISSUES) {
    const n = summary.issues[issue.key] ?? 0;
    html += `<div class="${n ? 'nonzero' : 'zero'}"><b>${n}</b>${esc(issue.label)}</div>`;
  }
  html += '</div><p class="muted">Il dettaglio di ogni problema è in un foglio dedicato del file Excel.</p></div>';
  box.innerHTML = html;
}

function initCrawlPage(id, maxPages) {
  const stopBtn = document.getElementById('stop-btn');
  stopBtn.addEventListener('click', async () => {
    if (!confirm('Fermare la scansione? Le pagine già scansionate verranno comunque salvate ed esportate.')) return;
    stopBtn.disabled = true;
    await fetch(`/crawls/${id}/stop`, { method: 'POST', headers: { 'X-CSRF-Token': csrf() } });
  });
  async function tick() {
    let data;
    try { data = await (await fetch(`/api/crawls/${id}/status`)).json(); } catch (e) { setTimeout(tick, 3000); return; }
    const st = document.getElementById('status');
    st.textContent = data.status_label; st.className = 'badge ' + data.status;
    const p = data.progress;
    if (p && data.active) {
      document.getElementById('live').hidden = false;
      document.getElementById('recent-card').hidden = false;
      for (const k of ['crawled', 'queued', 'discovered', 'errors', 'rate']) document.getElementById('p-' + k).textContent = p[k];
      document.getElementById('p-elapsed').textContent = fmtTime(p.elapsed);
      document.getElementById('p-phase').textContent = p.phase;
      document.getElementById('p-message').textContent = p.message || '';
      const total = Math.min(maxPages, Math.max(p.discovered, 1));
      document.getElementById('p-bar').style.width = Math.min(100, 100 * p.crawled / total) + '%';
      document.getElementById('p-recent').innerHTML = p.recent.map(r =>
        `<tr><td>${esc(r.status ?? r.status_text)}</td><td>${esc(r.ms ?? '')}</td><td class="url">${esc(r.url)}</td></tr>`).join('');
    }
    if (data.active) { setTimeout(tick, 1000); return; }
    document.getElementById('live').hidden = true;
    document.getElementById('recent-card').hidden = true;
    stopBtn.hidden = true;
    if (data.status === 'completed' || data.status === 'stopped') document.getElementById('download-btn').hidden = false;
    renderSummary(data.summary);
  }
  tick();
}

function initCompareForm() {
  const form = document.getElementById('compare-form');
  const btn = document.getElementById('compare-btn');
  const boxes = () => [...form.querySelectorAll('input[name="pick"]:checked')];
  form.addEventListener('change', () => {
    const picked = boxes();
    if (picked.length > 2) picked[0].checked = false;
    btn.disabled = boxes().length !== 2;
  });
  form.addEventListener('submit', () => {
    const [a, b] = boxes().map(x => x.value);
    form.a.value = a; form.b.value = b;
    boxes().forEach(x => x.disabled = true);
  });
}
