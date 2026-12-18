/* 软件无线电页 · 全景扫描：连续全频段扫描，放大分析（服务端全分辨率取数），扫描瀑布图，标记，收藏频段 / 导出 */
(() => {
  'use strict';
  const L = window.Lab;
  const RANGES = [
    { k: 'full', label: '全频段' }, { k: '70-1000', label: '70–1000 MHz', r: [70e6, 1000e6] },
    { k: '88-108', label: '调频广播', r: [87e6, 109e6] }, { k: '400-470', label: '400–470 MHz', r: [400e6, 470e6] },
    { k: '800-1000', label: '800–1000 MHz', r: [800e6, 1000e6] }, { k: '1-3', label: '1–3 GHz', r: [1e9, 3e9] },
    { k: '2.4', label: '2.4G ISM', r: [2.39e9, 2.5e9] }, { k: '3-6', label: '3–6 GHz', r: [3e9, 6e9] },
    { k: '5g', label: '5G Wi-Fi', r: [5.15e9, 5.85e9] },
  ];
  const TRACES = [
    { k: 'cur', label: '实时', color: '#f2c522' }, { k: 'hold', label: '峰值保持', color: '#e8524a' },
    { k: 'avg', label: '平均', color: '#3ec46d' }, { k: 'minh', label: '最小保持', color: '#5aa9e6' },
  ];
  const Z = {
    el: null, st: null, visible: false, onTune: null,
    v0: null, v1: null,                 // 显示窗口（null = 整个扫描范围）
    data: null, wf: null, bands: [], lut: null,
    traces: loadTraces(), m1: null, m2: null, drag: null, hover: null,
    busy: false, pending: false, wfBusy: false, lastFetch: 0, timer: 0, raf: 0, yr: null,
  };
  const q = (s) => Z.el.querySelector(s);
  const qa = (s) => Z.el.querySelectorAll(s);
  const online = () => L.isOnline('sdr');
  const MHz = (f, d) => (d !== undefined ? (f / 1e6).toFixed(d) : (f / 1e6).toFixed(f % 1e3 ? 6 : f % 1e5 ? 3 : 1).replace(/0+$/, '').replace(/\.$/, ''));

  function loadTraces() {
    try { const v = JSON.parse(localStorage.getItem('sdr-scan-traces') || 'null'); if (Array.isArray(v) && v.length) return v; } catch (_) { /* ignore */ }
    return ['cur', 'hold'];
  }
  function saveTraces() { try { localStorage.setItem('sdr-scan-traces', JSON.stringify(Z.traces)); } catch (_) { /* ignore */ } }

  function template() {
    return `
    <div class="dev-layout">
      <div class="dev-main">
        <section class="card">
          <div class="card-head"><h2>全景扫描</h2>
            <div class="head-tools">
              <span class="hint" data-sc-info style="margin:0"></span>
              <button type="button" class="btn btn-primary" data-sc="cont">连续扫描</button>
              <button type="button" class="btn" data-sc="once">扫描一次</button>
              <button type="button" class="btn btn-ghost" data-sc="stop">停止</button>
            </div></div>
          <div class="sd-toolbar">
            ${TRACES.map((t) => `<button type="button" class="chip" data-sc-trace="${t.k}" style="--chip:${t.color}"><span class="dot"></span>${t.label}</button>`).join('')}
            <button type="button" class="btn btn-sm btn-ghost" data-sc="reset" title="清除峰值 / 最小保持、平均与瀑布历史">清除保持</button>
            <span class="vn-gap"></span>
            <button type="button" class="btn btn-sm" data-sc="zin" title="放大（滚轮）">放大</button>
            <button type="button" class="btn btn-sm" data-sc="zout">缩小</button>
            <button type="button" class="btn btn-sm" data-sc="zall">全部</button>
            <button type="button" class="btn btn-sm" data-sc="scanview" title="只扫当前视图，可选更细的分辨率">扫描此视图</button>
          </div>
          <div class="vn-plot sc-plot"><canvas data-sc-plot></canvas><div class="sd-tip hidden" data-sc-tip></div></div>
          <div class="sc-nav"><canvas data-sc-nav></canvas></div>
          <div class="sc-wf"><canvas data-sc-wf></canvas><div class="sd-tip hidden" data-sc-wftip></div></div>
          <div class="vn-progress"><div data-sc-prog></div></div>
          <div class="vn-status"><span data-sc-msg>—</span><span class="hint" data-sc-view style="margin:0"></span></div>
          <div class="sc-mk" data-sc-mk></div>
          <p class="hint">滚轮放大 / 缩小（以光标为中心），拖动框选放大，按住 Shift 拖动或拖导航条平移；单击放标记 1，Shift+单击放标记 2，双击在接收机里收听。
            放大后数据直接取自扫描的全分辨率网格，最细到分辨率带宽。下方瀑布图每行是一次扫描（最新在上）。</p>
        </section>
        <section class="card">
          <div class="card-head"><h2>视图分析</h2>
            <div class="head-tools">
              <button type="button" class="btn btn-sm" data-sc="export">导出此视图数据</button>
            </div></div>
          <dl class="sd-kv sc-stats" data-sc-stats></dl>
          <table class="vn-mk" data-sc-peaks></table>
        </section>
      </div>
      <aside class="dev-side">
        <section class="card">
          <div class="card-head"><h2>扫描范围</h2></div>
          <div class="form-row wide"><label>起始</label><div class="vn-unit"><input type="text" data-sc-p="start" spellcheck="false"><span>MHz</span></div></div>
          <div class="form-row wide"><label>终止</label><div class="vn-unit"><input type="text" data-sc-p="stop" spellcheck="false"><span>MHz</span></div></div>
          <div class="chip-row vn-spans" data-sc-ranges>${RANGES.map((r) => `<button type="button" class="chip" data-sc-range="${r.k}">${r.label}</button>`).join('')}</div>
          <div class="form-row wide"><label>分辨率</label><select data-sc-p="fft"></select></div>
          <div class="form-row wide"><label>增益</label><div class="vn-unit"><input type="number" data-sc-p="gain" step="1"><span>dB</span></div></div>
          <div class="form-row wide"><label>每步平均</label><select data-sc-p="avg">${[1, 2, 4, 8].map((n) => `<option value="${n}">${n} 段</option>`).join('')}</select></div>
          <div class="form-row wide"><label>迹线平均</label><select data-sc-p="avg_sweeps">${[2, 4, 8, 16, 32].map((n) => `<option value="${n}">${n} 次扫描</option>`).join('')}</select></div>
          <p class="hint" data-sc-hint></p>
        </section>
        <section class="card">
          <div class="card-head"><h2>收藏频段</h2></div>
          <div class="form-row wide"><label>名称</label><input type="text" data-sc-bn placeholder="例如 对讲机 / 遥控器" maxlength="40"></div>
          <div class="form-row wide"><label>起止</label><div class="vn-unit sc-bandin"><input type="text" data-sc-bs spellcheck="false"><span>–</span><input type="text" data-sc-be spellcheck="false"><span>MHz</span></div></div>
          <div class="btn-row"><button type="button" class="btn btn-sm btn-primary" data-sc="bsave">保存频段</button>
            <button type="button" class="btn btn-sm btn-ghost" data-sc="bview">填入当前视图</button></div>
          <ul class="sc-bands" data-sc-bands></ul>
          <p class="hint">收藏的频段保存在 data/sdr/bands.json（同名覆盖），在图上标出。「看」放大到该频段，「扫」只扫该频段，「存」导出该频段的全分辨率数据（CSV）。</p>
        </section>
      </aside>
    </div>`;
  }

  // ------------------------------------------------------------------
  // 状态
  // ------------------------------------------------------------------
  function P() { return (Z.st && Z.st.params) || {}; }
  function dataSpan() { const d = Z.st && Z.st.data; return d ? [d.start, d.stop] : null; }
  function win() {
    const ds = dataSpan(); if (!ds) return null;
    let a = Z.v0 === null ? ds[0] : Z.v0, b = Z.v1 === null ? ds[1] : Z.v1;
    a = Math.max(ds[0], a); b = Math.min(ds[1], b);
    if (!(b > a)) { a = ds[0]; b = ds[1]; }
    return [a, b];
  }
  function zoomed() { const w = win(), ds = dataSpan(); return !!(w && ds && (w[0] > ds[0] + 1 || w[1] < ds[1] - 1)); }

  function render() {
    if (!Z.el || !Z.st) return;
    const st = Z.st, p = P();
    const [s, e] = st.span;
    for (const [k, v] of [['start', s], ['stop', e]]) { const el = q(`[data-sc-p="${k}"]`); if (document.activeElement !== el) el.value = MHz(v); }
    q('[data-sc-p="fft"]').innerHTML = (st.fft_choices || []).map((n) => `<option value="${n}" ${n === p.fft ? 'selected' : ''}>${L.fmtSI(st.fs / n, 'Hz', 3)}（${n} 点）</option>`).join('');
    const g = q('[data-sc-p="gain"]'); if (document.activeElement !== g) g.value = p.gain;
    q('[data-sc-p="avg"]').value = p.avg;
    q('[data-sc-p="avg_sweeps"]').value = p.avg_sweeps || 8;
    const full = p.start === null && p.stop === null;
    qa('[data-sc-range]').forEach((b) => {
      const r = RANGES.find((x) => x.k === b.dataset.scRange);
      b.classList.toggle('active', r.k === 'full' ? full : !!r.r && Math.abs(Math.max(r.r[0], st.full[0]) - s) < 1e3 && Math.abs(Math.min(r.r[1], st.full[1]) - e) < 1e3);
      b.disabled = st.running || (!!r.r && (r.r[1] < st.full[0] || r.r[0] > st.full[1]));
      b.title = !!r.r && (r.r[1] < st.full[0] || r.r[0] > st.full[1]) ? '超出当前调谐范围（接收机页「设备信息 → 调谐范围」可扩展到 70–6000 MHz）' : '';
    });
    qa('[data-sc-p]').forEach((x) => { x.disabled = st.running; });
    const bins = Math.ceil((e - s) / st.rbw);
    q('[data-sc-hint]').textContent = `全频段 = 当前调谐范围 ${MHz(st.full[0], 1)}–${MHz(st.full[1], 1)} MHz。每步 ${L.fmtSI(st.fs * 0.75, 'Hz', 3)}，共 ${st.steps} 步，`
      + `全分辨率 ${bins.toLocaleString()} 点。增益固定（手动），各步电平可直接比较；扫描期间接收机暂停，停止后恢复原参数。`;
    const run = st.running;
    q('[data-sc="once"]').disabled = run || !online();
    q('[data-sc="cont"]').disabled = run || !online();
    q('[data-sc="stop"]').disabled = !run;
    q('[data-sc="scanview"]').disabled = run || !zoomed();
    q('[data-sc-prog]').style.width = `${Math.round((st.progress || 0) * 100)}%`;
    q('[data-sc-prog]').parentElement.classList.toggle('on', run);
    q('[data-sc-msg]').textContent = st.message || (run ? '扫描中' : '就绪');
    q('[data-sc-msg]').className = st.state === 'error' ? 'warn-text' : '';
    q('[data-sc-info]').textContent = st.sweeps ? `${st.continuous ? '连续 · ' : ''}第 ${st.sweeps} 次${st.sweep_time ? ` · 每次 ${st.sweep_time} s` : ''}` : '';
    qa('[data-sc-trace]').forEach((b) => b.classList.toggle('active', Z.traces.includes(b.dataset.scTrace)));
    renderView();
  }

  function renderView() {
    const w = win(), d = Z.data;
    q('[data-sc-view]').textContent = w ? `视图 ${MHz(w[0], 3)}–${MHz(w[1], 3)} MHz · 跨度 ${L.fmtSI(w[1] - w[0], 'Hz', 4)}${d ? ` · 每点 ${L.fmtSI(d.res, 'Hz', 3)}` : ''}` : '';
    const st = d && d.stats;
    q('[data-sc-stats]').innerHTML = w && st ? [
      ['视图', `${MHz(w[0], 3)} – ${MHz(w[1], 3)} MHz`], ['跨度', L.fmtSI(w[1] - w[0], 'Hz', 4)],
      ['显示分辨率', `${L.fmtSI(d.res, 'Hz', 3)}（扫描 ${L.fmtSI(d.rbw, 'Hz', 3)}，${d.n_bins.toLocaleString()} 点）`],
      ['最大', `${st.max} dBFS @ ${MHz(st.max_f, 4)} MHz`], ['底噪（中位数）', `${st.floor} dBFS`],
      ['视图内总功率', `${st.power} dBFS`], ['已扫覆盖', `${Math.round(st.coverage * 100)}%`],
    ].map(([k, v]) => `<dt>${k}</dt><dd class="mono">${L.esc(v)}</dd>`).join('') : '<dd class="hint">扫描后显示。</dd>';
    renderPeaks();
    renderMarkers();
  }

  // ------------------------------------------------------------------
  // 取数
  // ------------------------------------------------------------------
  function plotCols() { const c = q('[data-sc-plot]'); return Math.max(200, Math.round(c.getBoundingClientRect().width - 54)); }

  function schedule(delay = 60) {
    clearTimeout(Z.timer);
    Z.timer = setTimeout(fetchView, delay);
  }

  async function fetchView(withWf = true) {
    if (!Z.visible || !dataSpan()) { requestDraw(); return; }
    if (Z.busy) { Z.pending = true; return; }
    Z.busy = true;
    const w = win();
    const nav = q('[data-sc-nav]').getBoundingClientRect().width | 0;
    const tr = [...new Set(['cur', ...Z.traces])].join(',');
    try {
      const r = await L.api(`/api/sdr/scan/view?start=${w[0]}&stop=${w[1]}&cols=${plotCols()}&traces=${tr}&overview=${Math.max(100, nav)}`);
      Z.data = r;
      Z.lastFetch = performance.now();
      renderView();
      requestDraw();
    } catch (_) { /* ignore */ }
    Z.busy = false;
    if (withWf) fetchWf();
    if (Z.pending) { Z.pending = false; fetchView(false); }
  }

  async function fetchWf() {
    if (Z.wfBusy || !dataSpan()) return;
    Z.wfBusy = true;
    const w = win();
    const cv = q('[data-sc-wf]'), r = cv.getBoundingClientRect();
    try {
      const d = await L.api(`/api/sdr/scan/waterfall?start=${w[0]}&stop=${w[1]}&cols=${plotCols()}&rows=${Math.max(20, Math.min(300, Math.round(r.height)))}`);
      const bin = atob(d.data || '');
      const u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      Z.wf = { ...d, u8 };
      requestDraw();
    } catch (_) { /* ignore */ }
    Z.wfBusy = false;
  }

  async function load() {
    try {
      Z.st = await L.api('/api/sdr/scan', { timeout: 15000 });
      render();
      fetchView();
    } catch (_) { /* 离线 */ }
    loadBands();
  }

  async function config(d) {
    try { Z.st = await L.post('/api/sdr/scan/config', d); render(); return true; } catch (e) { L.toast(e.message, 'error'); render(); return false; }
  }

  async function start(continuous, btn) {
    const r = await L.run(btn, () => L.post('/api/sdr/scan/start', { continuous }));
    if (r) { Z.st = r; render(); }
  }

  // ------------------------------------------------------------------
  // 收藏频段
  // ------------------------------------------------------------------
  async function loadBands() {
    try { Z.bands = (await L.api('/api/sdr/bands')).bands || []; } catch (_) { Z.bands = []; }
    renderBands();
  }

  function renderBands() {
    const ul = q('[data-sc-bands]');
    ul.innerHTML = Z.bands.length ? Z.bands.map((b, i) => `<li><div><b>${L.esc(b.name)}</b><span>${MHz(b.start, 3)}–${MHz(b.stop, 3)} MHz</span></div>
      <button type="button" class="btn btn-sm btn-ghost" data-sc-band="view" data-i="${i}" title="放大到该频段">看</button>
      <button type="button" class="btn btn-sm btn-ghost" data-sc-band="scan" data-i="${i}" title="只扫该频段">扫</button>
      <button type="button" class="btn btn-sm btn-ghost" data-sc-band="csv" data-i="${i}" title="导出该频段数据">存</button>
      <button type="button" class="btn btn-sm btn-ghost" data-sc-band="del" data-i="${i}" title="删除">×</button></li>`).join('')
      : '<li class="hint">还没有收藏的频段。放大到感兴趣的范围，填名称后保存。</li>';
    requestDraw();
  }

  function fillBandFromView() {
    const w = win(); if (!w) return;
    q('[data-sc-bs]').value = MHz(w[0], 4); q('[data-sc-be]').value = MHz(w[1], 4);
  }

  const parseF = (text) => { const s = String(text || '').trim(); return /[GMkK]/.test(s) ? L.parseSI(s) : parseFloat(s) * 1e6; };

  async function saveBand(btn) {
    const name = q('[data-sc-bn]').value.trim();
    if (!q('[data-sc-bs]').value) fillBandFromView();
    const a = parseF(q('[data-sc-bs]').value), b = parseF(q('[data-sc-be]').value);
    if (!name) { L.toast('先填频段名称', 'error'); q('[data-sc-bn]').focus(); return; }
    if (!isFinite(a) || !isFinite(b) || b <= a) { L.toast('起止频率不对（MHz，终止大于起始）', 'error'); return; }
    const r = await L.run(btn, () => L.post('/api/sdr/bands', { name, start: a, stop: b }), `已保存频段「${name}」`);
    if (r) { Z.bands = r.bands; renderBands(); q('[data-sc-bn]').value = ''; }
  }

  function download(url) {
    const a = document.createElement('a'); a.href = url; a.download = '';
    document.body.appendChild(a); a.click(); a.remove();
  }

  function exportRange(a, b, name) {
    if (!dataSpan()) { L.toast('还没有扫描数据', 'info'); return; }
    download(`/api/sdr/scan/export?start=${a}&stop=${b}&name=${encodeURIComponent(name || '')}`);
  }

  async function bandAction(act, i, btn) {
    const b = Z.bands[i]; if (!b) return;
    if (act === 'view') {
      const ds = dataSpan();
      if (!ds || b.stop < ds[0] || b.start > ds[1]) {
        L.toast('该频段不在当前扫描数据范围内，用「扫」扫描它', 'info'); return;
      }
      setWin(b.start, b.stop);
    } else if (act === 'scan') {
      const full = Z.st.full;
      if (!(await config({ start: Math.max(full[0], b.start), stop: Math.min(full[1], b.stop) }))) return;
      Z.v0 = Z.v1 = null;
      start(true, btn);
    } else if (act === 'csv') exportRange(b.start, b.stop, b.name);
    else if (act === 'del') {
      if (!(await L.confirm(`删除收藏频段「${b.name}」？`, { title: '删除频段', ok: '删除' }))) return;
      const r = await L.run(btn, () => L.post('/api/sdr/bands/delete', { name: b.name }));
      if (r) { Z.bands = r.bands; renderBands(); }
    }
  }

  // ------------------------------------------------------------------
  // 视图操作
  // ------------------------------------------------------------------
  function setWin(a, b) {
    const ds = dataSpan(); if (!ds) return;
    const minSpan = Math.max(((Z.data && Z.data.rbw) || 30e3) * 16, 20e3);
    let span = Math.max(minSpan, b - a);
    span = Math.min(span, ds[1] - ds[0]);
    let c = (a + b) / 2;
    c = Math.max(ds[0] + span / 2, Math.min(ds[1] - span / 2, c));
    Z.v0 = c - span / 2; Z.v1 = c + span / 2;
    if (Z.v0 <= ds[0] + 1 && Z.v1 >= ds[1] - 1) { Z.v0 = Z.v1 = null; }
    render(); requestDraw(); schedule();
  }

  function zoomAt(f, factor) {
    const w = win(); if (!w) return;
    const a = f - (f - w[0]) * factor, b = f + (w[1] - f) * factor;
    setWin(a, b);
  }

  function findPeaks() {
    const d = Z.data; if (!d || !d.traces.cur) return [];
    const db = d.traces.cur, n = db.length;
    const vals = db.filter((v) => v > -199).sort((a, b) => a - b);
    if (!vals.length) return [];
    const floor = vals[Math.floor(vals.length * 0.5)];
    const sep = Math.max(2, Math.round(n / 80));
    const cand = [];
    for (let i = 0; i < n; i++) {
      const v = db[i];
      if (!(v > floor + 8)) continue;
      let isMax = true;
      for (let j = Math.max(0, i - sep); j <= Math.min(n - 1, i + sep); j++) if (db[j] > v || (db[j] === v && j < i)) { isMax = false; break; }
      if (isMax) cand.push([v, i]);
    }
    cand.sort((a, b) => b[0] - a[0]);
    const fAt = (i) => d.start + (d.stop - d.start) * (i + 0.5) / n;
    return cand.slice(0, 12).map(([v, i]) => ({ f: fAt(i), db: v, snr: v - floor }));
  }

  function renderPeaks() {
    const pk = findPeaks();
    q('[data-sc-peaks]').innerHTML = pk.length
      ? '<tr><th>#</th><th>频率</th><th>电平</th><th>高出底噪</th><th></th></tr>' + pk.map((x, k) => `<tr><td>${k + 1}</td><td>${MHz(x.f, 4)} MHz</td><td>${x.db.toFixed(1)} dBFS</td><td>${x.snr.toFixed(1)} dB</td>
        <td class="sc-pkbtn"><button type="button" class="btn btn-sm btn-ghost" data-sc-pk="zoom" data-f="${x.f}">放大</button><button type="button" class="btn btn-sm btn-ghost" data-sc-pk="tune" data-f="${x.f}">收听</button></td></tr>`).join('')
      : `<tr><td class="hint">${Z.data ? '视图内没有明显高出底噪 8 dB 的信号' : '扫描后显示视图内最强的信号'}</td></tr>`;
  }

  function valueAt(f, key = 'cur') {
    const d = Z.data; if (!d || !d.traces[key]) return NaN;
    const arr = d.traces[key], n = arr.length;
    const i = Math.floor((f - d.start) / (d.stop - d.start) * n);
    const v = arr[Math.max(0, Math.min(n - 1, i))];
    return v > -199 && v < 199 ? v : NaN;
  }

  function renderMarkers() {
    const box = q('[data-sc-mk]');
    const ms = [['1', Z.m1], ['2', Z.m2]].filter(([, f]) => f !== null);
    if (!ms.length) { box.innerHTML = ''; return; }
    let html = ms.map(([k, f]) => {
      const v = valueAt(f), h = Z.traces.includes('hold') ? valueAt(f, 'hold') : NaN;
      return `<span class="sc-mkitem m${k}"><b>M${k}</b> ${MHz(f, 4)} MHz · ${isFinite(v) ? v.toFixed(1) : '—'} dBFS${isFinite(h) ? `（保持 ${h.toFixed(1)}）` : ''}</span>`;
    }).join('');
    if (Z.m1 !== null && Z.m2 !== null) {
      const dv = valueAt(Z.m2) - valueAt(Z.m1);
      html += `<span class="sc-mkitem"><b>Δ</b> ${L.fmtSI(Z.m2 - Z.m1, 'Hz', 4)} · ${isFinite(dv) ? dv.toFixed(1) : '—'} dB</span>`;
    }
    html += '<button type="button" class="btn btn-sm btn-ghost" data-sc="mtune">在接收机收听 M1</button><button type="button" class="btn btn-sm btn-ghost" data-sc="mclear">清除标记</button>';
    box.innerHTML = html;
  }

  // ------------------------------------------------------------------
  // 绘图
  // ------------------------------------------------------------------
  function buildLut() {
    const stops = [[0, [0, 0, 20]], [0.2, [0, 20, 120]], [0.45, [0, 150, 200]], [0.65, [40, 210, 80]],
      [0.82, [250, 220, 30]], [0.93, [250, 90, 20]], [1, [255, 255, 255]]];
    const lut = new Uint8Array(256 * 3);
    for (let i = 0; i < 256; i++) {
      const x = i / 255; let k = 0;
      while (k < stops.length - 2 && x > stops[k + 1][0]) k++;
      const [x0, c0] = stops[k], [x1, c1] = stops[k + 1];
      const t = (x - x0) / (x1 - x0);
      for (let c = 0; c < 3; c++) lut[i * 3 + c] = Math.round(c0[c] + (c1[c] - c0[c]) * t);
    }
    Z.lut = lut;
  }

  function requestDraw() {
    if (!Z.visible || Z.raf) return;
    Z.raf = requestAnimationFrame(() => { Z.raf = 0; draw(); drawNav(); drawWf(); });
  }

  function niceStep(span, n) {
    const raw = span / Math.max(2, n);
    const pw = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map((m) => m * pw).find((s) => s >= raw) || 10 * pw;
  }

  function geom(w, h) { return { x0: 46, y0: 8, x1: w - 8, y1: h - 22 }; }

  function draw() {
    const cv = q('[data-sc-plot]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const muted = L.cssVar('--muted'), grid = L.cssVar('--grid');
    const d = Z.data, W = win();
    if (!d || !d.traces || !d.traces.cur || !W) {
      ctx.fillStyle = muted; ctx.font = '13px system-ui, sans-serif'; ctx.textAlign = 'center';
      ctx.fillText(online() ? '点「连续扫描」扫出整个调谐范围的频谱' : '设备未连接', w / 2, h / 2); ctx.textAlign = 'left';
      Z.g = null; return;
    }
    const G = geom(w, h);
    const [a, b] = [d.start, d.stop];
    const all = [];
    for (const k of Z.traces) for (const v of d.traces[k] || []) if (v > -199 && v < 199) all.push(v);
    let lo = -110, hi = -10;
    if (all.length) {
      all.sort((x, y) => x - y);
      lo = Math.floor((all[Math.floor(all.length * 0.03)] - 8) / 10) * 10;
      hi = Math.ceil((all[all.length - 1] + 5) / 10) * 10;
      if (hi - lo < 40) hi = lo + 40;
    }
    Z.yr = [lo, hi];
    const X = (f) => G.x0 + (f - a) / (b - a) * (G.x1 - G.x0);
    const Y = (v) => G.y1 - (v - lo) / (hi - lo) * (G.y1 - G.y0);
    Z.g = { G, a, b, X };
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.beginPath();
    ctx.fillStyle = muted; ctx.font = `10.5px ${L.cssVar('--mono')}`; ctx.textAlign = 'right';
    const ys = hi - lo > 100 ? 20 : 10;
    for (let v = lo; v <= hi; v += ys) { const y = Math.round(Y(v)) + 0.5; ctx.moveTo(G.x0, y); ctx.lineTo(G.x1, y); ctx.fillText(`${v}`, G.x0 - 4, y + 3); }
    const xs = niceStep(b - a, Math.floor((G.x1 - G.x0) / 95));
    const ticks = [];
    for (let f = Math.ceil(a / xs) * xs; f <= b; f += xs) { const x = Math.round(X(f)) + 0.5; ctx.moveTo(x, G.y0); ctx.lineTo(x, G.y1); ticks.push([f, x]); }
    ctx.stroke();
    ctx.textAlign = 'left'; ctx.fillText('dBFS', 4, G.y0 + 10);
    ctx.textAlign = 'center';
    const dec = Math.max(0, Math.min(6, Math.ceil(-Math.log10(xs / 1e6) + 0.0001)));
    for (const [f, x] of ticks) ctx.fillText((f / 1e6).toFixed(dec), x, h - 7);
    ctx.textAlign = 'right'; ctx.fillStyle = L.cssVar('--ink-2'); ctx.fillText('MHz', G.x1, h - 7); ctx.textAlign = 'left';
    ctx.strokeStyle = L.cssVar('--border'); ctx.strokeRect(G.x0 + 0.5, G.y0 + 0.5, G.x1 - G.x0, G.y1 - G.y0);
    ctx.save(); ctx.beginPath(); ctx.rect(G.x0, G.y0, G.x1 - G.x0, G.y1 - G.y0); ctx.clip();
    // 收藏频段
    ctx.font = `10.5px system-ui, sans-serif`;
    Z.bandHits = [];
    for (const bd of Z.bands) {
      if (bd.stop < a || bd.start > b) continue;
      const x0 = Math.max(G.x0, X(bd.start)), x1 = Math.min(G.x1, X(bd.stop));
      ctx.fillStyle = 'rgba(178, 140, 255, 0.10)'; ctx.fillRect(x0, G.y0, Math.max(1, x1 - x0), G.y1 - G.y0);
      ctx.fillStyle = 'rgba(178, 140, 255, 0.85)'; ctx.fillRect(x0, G.y0, Math.max(1, x1 - x0), 3);
      if (x1 - x0 > 30) { ctx.fillText(bd.name, x0 + 3, G.y0 + 14, x1 - x0 - 6); }
    }
    // 框选
    if (Z.drag && Z.drag.mode === 'box' && Z.drag.f1 !== undefined) {
      const x0 = X(Math.min(Z.drag.f0, Z.drag.f1)), x1 = X(Math.max(Z.drag.f0, Z.drag.f1));
      ctx.fillStyle = 'rgba(90, 169, 230, 0.18)'; ctx.fillRect(x0, G.y0, x1 - x0, G.y1 - G.y0);
      ctx.strokeStyle = 'rgba(90, 169, 230, 0.8)'; ctx.strokeRect(x0 + 0.5, G.y0 + 0.5, x1 - x0, G.y1 - G.y0);
    }
    const n = d.traces.cur.length;
    const px = (i) => G.x0 + (i + 0.5) / n * (G.x1 - G.x0);
    for (const t of TRACES) {
      if (!Z.traces.includes(t.k) || !d.traces[t.k]) continue;
      const arr = d.traces[t.k];
      ctx.beginPath(); let pen = false;
      for (let i = 0; i < arr.length; i++) {
        const v = arr[i];
        if (!(v > -199 && v < 199)) { pen = false; continue; }
        if (pen) ctx.lineTo(px(i), Y(v)); else { ctx.moveTo(px(i), Y(v)); pen = true; }
      }
      ctx.strokeStyle = t.color; ctx.lineWidth = t.k === 'cur' ? 1.3 : 1.1; ctx.globalAlpha = t.k === 'cur' ? 1 : 0.85; ctx.stroke(); ctx.globalAlpha = 1;
    }
    // 标记
    for (const [k, f, color] of [['1', Z.m1, '#3ec46d'], ['2', Z.m2, '#b28cff']]) {
      if (f === null || f < a || f > b) continue;
      const x = X(f), v = valueAt(f);
      ctx.strokeStyle = color; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, G.y0); ctx.lineTo(Math.round(x) + 0.5, G.y1); ctx.stroke(); ctx.setLineDash([]);
      if (isFinite(v)) {
        const y = Y(v);
        ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(x, y - 3); ctx.lineTo(x - 6, y - 13); ctx.lineTo(x + 6, y - 13); ctx.closePath(); ctx.fill();
        ctx.fillStyle = '#000'; ctx.font = `bold 9px ${L.cssVar('--mono')}`; ctx.textAlign = 'center'; ctx.fillText(k, x, y - 6); ctx.textAlign = 'left';
      }
    }
    if (Z.hover !== null && !Z.drag) {
      ctx.strokeStyle = muted; ctx.setLineDash([3, 3]); ctx.beginPath();
      ctx.moveTo(Math.round(X(Z.hover)) + 0.5, G.y0); ctx.lineTo(Math.round(X(Z.hover)) + 0.5, G.y1); ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.restore();
  }

  function drawNav() {
    const cv = q('[data-sc-nav]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const ov = Z.data && Z.data.overview, W = win();
    if (!ov || !W) return;
    const vals = ov.db.filter((v) => v > -199);
    if (!vals.length) return;
    const lo = Math.min(...vals), hi = Math.max(...vals) + 1;
    const X = (f) => (f - ov.start) / (ov.stop - ov.start) * w;
    ctx.beginPath();
    ov.db.forEach((v, i) => { const x = (i + 0.5) / ov.db.length * w, y = h - 2 - (Math.max(lo, v) - lo) / (hi - lo) * (h - 4); if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
    ctx.strokeStyle = L.cssVar('--muted'); ctx.lineWidth = 1; ctx.stroke();
    for (const bd of Z.bands) { ctx.fillStyle = 'rgba(178, 140, 255, 0.7)'; ctx.fillRect(X(bd.start), 0, Math.max(1, X(bd.stop) - X(bd.start)), 2); }
    const x0 = X(W[0]), x1 = X(W[1]);
    ctx.fillStyle = 'rgba(90, 169, 230, 0.20)'; ctx.fillRect(x0, 0, Math.max(2, x1 - x0), h);
    ctx.strokeStyle = 'rgba(90, 169, 230, 0.9)'; ctx.strokeRect(x0 + 0.5, 0.5, Math.max(2, x1 - x0) - 1, h - 1);
    Z.navX = { X, w, ov };
  }

  function drawWf() {
    const cv = q('[data-sc-wf]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.fillStyle = '#000014'; ctx.fillRect(0, 0, w, h);
    const d = Z.wf, W = win(), G = Z.g && Z.g.G;
    if (!d || !d.rows || !W || !G) {
      ctx.fillStyle = '#7a8299'; ctx.font = '12px system-ui, sans-serif'; ctx.textAlign = 'center';
      ctx.fillText('扫描瀑布图：每完成一次扫描加一行（连续扫描时持续滚动）', w / 2, h / 2); ctx.textAlign = 'left';
      return;
    }
    const [lo, hi] = Z.yr || [-110, -10];
    const img = document.createElement('canvas');
    img.width = d.cols; img.height = d.rows;
    const c2 = img.getContext('2d'), id = c2.createImageData(d.cols, d.rows);
    for (let i = 0; i < d.cols * d.rows; i++) {
      const db = d.floor + d.u8[i] * d.step;
      const k = Math.max(0, Math.min(255, Math.round((db - lo) / (hi - lo) * 255))) * 3;
      id.data[i * 4] = Z.lut[k]; id.data[i * 4 + 1] = Z.lut[k + 1]; id.data[i * 4 + 2] = Z.lut[k + 2]; id.data[i * 4 + 3] = d.u8[i] ? 255 : 0;
    }
    c2.putImageData(id, 0, 0);
    // 与上方频谱同一横轴：瀑布数据的频率窗口可能和当前视图略有出入（放大中尚未刷新），按频率对齐
    const X = (f) => G.x0 + (f - W[0]) / (W[1] - W[0]) * (G.x1 - G.x0);
    const rowH = Math.max(1, h / Math.max(d.rows, h / 3));
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(img, 0, 0, d.cols, d.rows, X(d.start), 0, X(d.stop) - X(d.start), Math.min(h, rowH * d.rows));
    Z.wfGeom = { rowH, X };
  }

  // ------------------------------------------------------------------
  // 交互
  // ------------------------------------------------------------------
  function fAtPlot(ev) {
    if (!Z.g) return null;
    const cv = q('[data-sc-plot]'), r = cv.getBoundingClientRect();
    const { G, a, b } = Z.g;
    const t = Math.max(0, Math.min(1, (ev.clientX - r.left - G.x0) / (G.x1 - G.x0)));
    return a + t * (b - a);
  }

  function peakNear(f) {
    const d = Z.data; if (!d || !d.traces.cur) return f;
    const arr = d.traces.cur, n = arr.length;
    const i = Math.floor((f - d.start) / (d.stop - d.start) * n), k = 3;
    let best = i;
    for (let j = Math.max(0, i - k); j <= Math.min(n - 1, i + k); j++) if (arr[j] > (arr[best] ?? -Infinity)) best = j;
    return d.start + (d.stop - d.start) * (best + 0.5) / n;
  }

  function bindPlot() {
    const cv = q('[data-sc-plot]');
    cv.addEventListener('wheel', (ev) => {
      if (!Z.g) return;
      ev.preventDefault();
      zoomAt(fAtPlot(ev), ev.deltaY > 0 ? 1.35 : 1 / 1.35);
    }, { passive: false });
    cv.addEventListener('pointerdown', (ev) => {
      const f = fAtPlot(ev); if (f === null) return;
      cv.setPointerCapture(ev.pointerId);
      const W = win();
      Z.drag = { mode: ev.shiftKey || ev.button === 1 ? 'pan' : 'box', f0: f, x: ev.clientX, moved: false, w: W, shift: ev.shiftKey };
    });
    cv.addEventListener('pointermove', (ev) => {
      const f = fAtPlot(ev);
      const tip = q('[data-sc-tip]');
      if (f === null) { tip.classList.add('hidden'); return; }
      const D = Z.drag;
      if (D && Math.abs(ev.clientX - D.x) > 4) D.moved = true;
      if (D && D.moved && D.mode === 'pan') {
        const r = cv.getBoundingClientRect(), G = Z.g.G;
        const df = -(ev.clientX - D.x) / (G.x1 - G.x0) * (D.w[1] - D.w[0]);
        setWin(D.w[0] + df, D.w[1] + df);
        void r;
      } else if (D && D.moved) D.f1 = f;
      Z.hover = f;
      const v = valueAt(f), h = valueAt(f, 'hold');
      tip.textContent = D && D.moved && D.mode === 'box'
        ? `${MHz(Math.min(D.f0, f), 4)} – ${MHz(Math.max(D.f0, f), 4)} MHz（${L.fmtSI(Math.abs(f - D.f0), 'Hz', 3)}）`
        : `${MHz(f, 4)} MHz  ${isFinite(v) ? v.toFixed(1) : '—'} dBFS${Z.traces.includes('hold') && isFinite(h) ? `（保持 ${h.toFixed(1)}）` : ''}`;
      tip.classList.remove('hidden');
      const r = cv.getBoundingClientRect();
      tip.style.left = `${Math.min(r.width - 250, Math.max(4, ev.clientX - r.left + 12))}px`;
      requestDraw();
    });
    cv.addEventListener('pointerup', (ev) => {
      const D = Z.drag; Z.drag = null;
      if (!D) return;
      if (D.mode === 'box' && D.moved && D.f1 !== undefined) setWin(Math.min(D.f0, D.f1), Math.max(D.f0, D.f1));
      else if (!D.moved) {
        const f = peakNear(fAtPlot(ev));
        if (D.shift) Z.m2 = f; else Z.m1 = f;
        renderMarkers();
      }
      requestDraw();
    });
    cv.addEventListener('dblclick', (ev) => { const f = fAtPlot(ev); if (f !== null && Z.onTune) Z.onTune(peakNear(f)); });
    cv.addEventListener('pointerleave', () => { Z.hover = null; q('[data-sc-tip]').classList.add('hidden'); requestDraw(); });
    // 导航条：拖动窗口平移，点空白处居中
    const nav = q('[data-sc-nav]');
    const navF = (ev) => { const r = nav.getBoundingClientRect(); const n = Z.navX; return n ? n.ov.start + (ev.clientX - r.left) / r.width * (n.ov.stop - n.ov.start) : null; };
    nav.addEventListener('pointerdown', (ev) => {
      const f = navF(ev), W = win(); if (f === null || !W) return;
      nav.setPointerCapture(ev.pointerId);
      if (f < W[0] || f > W[1]) setWin(f - (W[1] - W[0]) / 2, f + (W[1] - W[0]) / 2);
      Z.navDrag = { f, w: win() };
    });
    nav.addEventListener('pointermove', (ev) => {
      const D = Z.navDrag; if (!D) return;
      const df = navF(ev) - D.f;
      setWin(D.w[0] + df, D.w[1] + df);
    });
    nav.addEventListener('pointerup', () => { Z.navDrag = null; });
    nav.addEventListener('wheel', (ev) => { ev.preventDefault(); const f = navF(ev); if (f !== null) zoomAt(f, ev.deltaY > 0 ? 1.35 : 1 / 1.35); }, { passive: false });
    // 瀑布图：悬停显示时间，滚轮缩放，单击放标记
    const wf = q('[data-sc-wf]');
    wf.addEventListener('pointermove', (ev) => {
      const tip = q('[data-sc-wftip]'), d = Z.wf, g = Z.wfGeom;
      if (!d || !d.rows || !g) { tip.classList.add('hidden'); return; }
      const r = wf.getBoundingClientRect();
      const row = Math.floor((ev.clientY - r.top) / g.rowH);
      const f = fAtPlot(ev);
      if (row < 0 || row >= d.rows || f === null) { tip.classList.add('hidden'); return; }
      const t = new Date(d.t[row] * 1000);
      tip.textContent = `${MHz(f, 4)} MHz · ${t.toLocaleTimeString()}（第 ${row + 1} 新）`;
      tip.style.left = `${Math.min(r.width - 230, Math.max(4, ev.clientX - r.left + 12))}px`;
      tip.style.top = `${Math.max(2, ev.clientY - r.top - 26)}px`;
      tip.classList.remove('hidden');
    });
    wf.addEventListener('pointerleave', () => q('[data-sc-wftip]').classList.add('hidden'));
    wf.addEventListener('wheel', (ev) => { if (!Z.g) return; ev.preventDefault(); zoomAt(fAtPlot(ev), ev.deltaY > 0 ? 1.35 : 1 / 1.35); }, { passive: false });
    wf.addEventListener('click', (ev) => { const f = fAtPlot(ev); if (f !== null) { if (ev.shiftKey) Z.m2 = f; else Z.m1 = f; renderMarkers(); requestDraw(); } });
    wf.addEventListener('dblclick', (ev) => { const f = fAtPlot(ev); if (f !== null && Z.onTune) Z.onTune(f); });
  }

  function bind() {
    const el = Z.el;
    el.addEventListener('click', async (e) => {
      const b = e.target.closest('[data-sc]');
      if (b) {
        const a = b.dataset.sc, W = win();
        if (a === 'once') start(false, b);
        else if (a === 'cont') start(true, b);
        else if (a === 'stop') { const r = await L.run(b, () => L.post('/api/sdr/scan/stop', {})); if (r) { Z.st = r; render(); } }
        else if (a === 'reset') { const r = await L.run(b, () => L.post('/api/sdr/scan/reset', {})); if (r) { Z.st = r; render(); fetchView(); } }
        else if (a === 'zin' && W) zoomAt(Z.m1 !== null && Z.m1 > W[0] && Z.m1 < W[1] ? Z.m1 : (W[0] + W[1]) / 2, 0.5);
        else if (a === 'zout' && W) zoomAt((W[0] + W[1]) / 2, 2);
        else if (a === 'zall') { Z.v0 = Z.v1 = null; render(); schedule(0); }
        else if (a === 'scanview' && W) {
          const span = W[1] - W[0];
          const fft = span < 5e6 ? 4096 : span < 50e6 ? 2048 : P().fft;      // 窄视图自动用更细的分辨率
          if (await config({ start: W[0], stop: W[1], fft })) { Z.v0 = Z.v1 = null; start(true, b); }
        } else if (a === 'export' && W) exportRange(W[0], W[1], '');
        else if (a === 'bsave') saveBand(b);
        else if (a === 'bview') fillBandFromView();
        else if (a === 'mclear') { Z.m1 = Z.m2 = null; renderMarkers(); requestDraw(); }
        else if (a === 'mtune' && Z.m1 !== null && Z.onTune) Z.onTune(Z.m1);
        return;
      }
      const tr = e.target.closest('[data-sc-trace]');
      if (tr) {
        const k = tr.dataset.scTrace;
        Z.traces = Z.traces.includes(k) ? Z.traces.filter((x) => x !== k) : [...Z.traces, k];
        if (!Z.traces.length) Z.traces = ['cur'];
        saveTraces(); render(); fetchView(false); return;
      }
      const rg = e.target.closest('[data-sc-range]');
      if (rg) {
        const r = RANGES.find((x) => x.k === rg.dataset.scRange);
        const ok = r.k === 'full' ? await config({ full: true })
          : await config({ start: Math.max(r.r[0], Z.st.full[0]), stop: Math.min(r.r[1], Z.st.full[1]) });
        if (ok) { Z.v0 = Z.v1 = null; if (online()) start(true, null); }
        return;
      }
      const bd = e.target.closest('[data-sc-band]');
      if (bd) { bandAction(bd.dataset.scBand, +bd.dataset.i, bd); return; }
      const pk = e.target.closest('[data-sc-pk]');
      if (pk) {
        const f = +pk.dataset.f;
        if (pk.dataset.scPk === 'tune') { if (Z.onTune) Z.onTune(f); } else { const W = win(); const sp = Math.max((W[1] - W[0]) / 20, 200e3); Z.m1 = f; setWin(f - sp / 2, f + sp / 2); }
      }
    });
    el.addEventListener('change', (e) => {
      const t = e.target;
      if (!t.dataset.scP) return;
      const k = t.dataset.scP;
      if (k === 'start' || k === 'stop') {
        const v = parseF(t.value);
        if (!isFinite(v)) { L.toast('频率格式不对（MHz，或带单位如 2.4G）', 'error'); render(); return; }
        config({ [k]: v });
      } else config({ [k]: +t.value });
    });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); if (e.target.dataset.scBn !== undefined) saveBand(q('[data-sc="bsave"]')); else e.target.blur(); }
    });
    bindPlot();
    new ResizeObserver(() => { requestDraw(); schedule(150); }).observe(q('.sc-plot'));
    L.on('theme', requestDraw);
  }

  window.SdrScan = {
    init(el, onTune) { Z.el = el; Z.onTune = onTune; el.innerHTML = template(); buildLut(); bind(); },
    show() { Z.visible = true; if (!Z.st) load(); else { render(); fetchView(); } if (!Z.bands.length) loadBands(); requestDraw(); },
    hide() { Z.visible = false; },
    running: () => !!(Z.st && Z.st.running),
    onEvent(name, data) {
      if (!Z.el) return;
      if (name === 'scan_state') {
        const prev = Z.st ? Z.st.sweeps : -1;
        const newGrid = !Z.st || !Z.st.data || !data.data || Z.st.data.n !== data.data.n || Z.st.data.start !== data.data.start;
        Z.st = data;
        if (newGrid) { Z.data = null; Z.wf = null; }
        if (Z.visible) { render(); if (data.sweeps !== prev || newGrid || !data.running) fetchView(); }
      } else if (name === 'scan_points') {
        if (Z.st) { Z.st.progress = data.progress; q('[data-sc-prog]').style.width = `${Math.round(data.progress * 100)}%`; }
        if (!Z.visible) return;
        if (!Z.st || !Z.st.data) { L.api('/api/sdr/scan').then((r) => { Z.st = r; render(); fetchView(); }).catch(() => null); return; }
        const W = win();
        if (W && data.f1 >= W[0] && data.f0 <= W[1] && performance.now() - Z.lastFetch > 300) fetchView(false);   // 扫到视图内才刷新
      } else if (name === 'device' && data.id === 'sdr' && Z.visible) {
        if (data.state === 'online' && !Z.st) load(); else render();
      }
    },
  };
})();
