/* 示波器页 · FFT 频谱：连续原始采样（服务端计算），实时刷新、平均 / 峰值保持、缩放、标记、谐波与失真分析 */
(() => {
  'use strict';
  const L = window.Lab;
  const AVG = [['off', '关'], ['4', '指数 4'], ['16', '指数 16'], ['64', '指数 64']];
  const F = {
    el: null, opt: null, ctx: null, meta: null, on: false, frozen: false,
    data: null, avg: {}, hold: {}, key: '', view: null, m1: null, m2: null, drag: null, hover: null, raf: 0, lastT: 0, rateMs: 0, g: null,
  };
  const q = (s) => F.el.querySelector(s);
  const qa = (s) => F.el.querySelectorAll(s);

  function loadOpt() {
    const d = { ch: [1], window: 'hann', points: 0, unit: 'dbv', avg: 'off', hold: false, logx: false, auto: true, min: -120, max: 10 };
    try { return { ...d, ...(JSON.parse(localStorage.getItem('scope-fft') || 'null') || {}) }; } catch (_) { return d; }
  }
  function saveOpt() { try { localStorage.setItem('scope-fft', JSON.stringify(F.opt)); } catch (_) { /* ignore */ } }

  function template() {
    return `
      <div class="card-head"><h2>FFT 频谱</h2>
        <div class="head-tools">
          <span class="hint" data-ff-info style="margin:0"></span>
          <button type="button" class="btn btn-sm btn-ghost" data-ff="freeze" title="暂停画面更新（示波器照常运行）">冻结</button>
          <label class="switch-row" style="margin:0"><input type="checkbox" class="switch" data-ff-on> 实时 FFT</label>
        </div></div>
      <div class="sd-toolbar ff-toolbar">
        <span class="chip-row" data-ff-chs>${[1, 2, 3, 4].map((n) => `<button type="button" class="chip" data-ff-ch="${n}" style="--chip:${F.ctx.chColor(n)}"><span class="dot"></span>C${n}</button>`).join('')}</span>
        <label>窗 <select data-ff-o="window"></select></label>
        <label>点数 <select data-ff-o="points"></select></label>
        <label>单位 <select data-ff-o="unit"></select></label>
        <label>平均 <select data-ff-o="avg">${AVG.map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select></label>
        <button type="button" class="chip" data-ff-chip="hold">峰值保持</button>
        <button type="button" class="chip" data-ff-chip="logx">对数频率</button>
        <button type="button" class="chip" data-ff-chip="auto">自动量程</button>
        <span class="sd-range" data-ff-range><input type="number" data-ff-o="min" step="10" aria-label="下限"> ~ <input type="number" data-ff-o="max" step="10" aria-label="上限"></span>
      </div>
      <div class="ff-plot"><canvas data-ff-plot></canvas><div class="sd-tip hidden" data-ff-tip></div><div class="ff-empty" data-ff-empty></div></div>
      <div class="sc-mk" data-ff-mk></div>
      <div class="btn-row ff-btns">
        <button type="button" class="btn btn-sm" data-ff="pk">标记 → 峰值</button>
        <button type="button" class="btn btn-sm btn-ghost" data-ff="mclear">清除标记</button>
        <button type="button" class="btn btn-sm btn-ghost" data-ff="zall">全频</button>
        <button type="button" class="btn btn-sm btn-ghost" data-ff="reset">清除平均 / 保持</button>
        <span class="vn-gap"></span>
        <button type="button" class="btn btn-sm btn-ghost" data-ff="csv">导出 CSV</button>
      </div>
      <table class="vn-mk ff-ana" data-ff-ana></table>
      <div class="ff-harm" data-ff-harm></div>
      <p class="hint">FFT 用示波器存储中间一段<b>连续</b>的原始采样（不抽点，按示波器采样率），奈奎斯特 = 采样率 / 2，分辨率 = RBW。
        要看低频细节就加长时基或存储深度、加大点数；要看高频就让采样率足够高。谱线高度为正弦有效值（dBV = 20·lg Vrms）。
        失真分析用汉宁或布莱克曼-哈里斯窗；平顶窗幅度最准；矩形窗只适合整周期采样。滚轮缩放，拖动框选放大，Shift 拖动平移，单击放标记（Shift 第二个），双击回到全频。
        示波器运行中不能读数据，每次刷新都会让它停一下（与波形页相同）。</p>`;
  }

  // ------------------------------------------------------------------
  function renderControls() {
    const o = F.opt, m = F.meta;
    if (m) {
      q('[data-ff-o="window"]').innerHTML = Object.entries(m.windows).map(([k, v]) => `<option value="${k}" ${k === o.window ? 'selected' : ''}>${L.esc(v)}</option>`).join('');
      q('[data-ff-o="points"]').innerHTML = m.points.map((n) => `<option value="${n}" ${n === o.points ? 'selected' : ''}>${n === 0 ? '整屏（全部）' : n >= 1048576 ? '1M 点' : n / 1024 + 'k 点'}</option>`).join('');
      q('[data-ff-o="unit"]').innerHTML = Object.entries(m.units).map(([k, v]) => `<option value="${k}" ${k === o.unit ? 'selected' : ''}>${L.esc(v)}</option>`).join('');
    }
    q('[data-ff-o="avg"]').value = o.avg;
    q('[data-ff-on]').checked = F.on;
    qa('[data-ff-ch]').forEach((b) => b.classList.toggle('active', o.ch.includes(+b.dataset.ffCh)));
    for (const k of ['hold', 'logx', 'auto']) q(`[data-ff-chip="${k}"]`).classList.toggle('active', !!o[k]);
    q('[data-ff-range]').classList.toggle('sd-dim', o.auto);
    for (const k of ['min', 'max']) { const e = q(`[data-ff-o="${k}"]`); if (document.activeElement !== e) e.value = Math.round(o[k]); }
    q('[data-ff="freeze"]').textContent = F.frozen ? '继续' : '冻结';
    q('[data-ff="freeze"]').classList.toggle('active', F.frozen);
    renderEmpty();
  }

  function renderEmpty() {
    const e = q('[data-ff-empty]');
    const txt = !F.ctx.online() ? '示波器未连接'
      : !F.on ? '打开右上角「实时 FFT」开始'
        : !F.data ? '等待第一帧…（通道要打开，采集要完成）'
          : !Object.keys(F.data.channels).length ? (F.data.error || '所选通道没有数据：在示波器上打开该通道') : '';
    e.textContent = txt;
    e.classList.toggle('hidden', !txt);
  }

  // ------------------------------------------------------------------
  // 数据：平均 / 峰值保持在线性功率域做
  // ------------------------------------------------------------------
  // 显示点 i 覆盖频点 [i·step, (i+1)·step)，其中心频率；反过来由频率求显示点
  const fOf = (sp, i) => (i * sp.bin_step + (sp.bin_step - 1) / 2) * sp.f_step;
  const iOf = (sp, f) => Math.round((f / sp.f_step - (sp.bin_step - 1) / 2) / sp.bin_step);
  const toLin = (v, unit) => (unit === 'vrms' ? v * v : Math.pow(10, v / 10));
  const fromLin = (p, unit) => (unit === 'vrms' ? Math.sqrt(p) : 10 * Math.log10(Math.max(p, 1e-30)));

  function update(fft) {
    if (!F.on || F.frozen || !fft) return;
    const now = performance.now();
    if (F.lastT) F.rateMs = F.rateMs ? F.rateMs * 0.7 + (now - F.lastT) * 0.3 : now - F.lastT;
    F.lastT = now;
    const o = F.opt;
    for (const [k, sp] of Object.entries(fft.channels)) {
      const key = `${k}|${sp.n}|${sp.fs}|${sp.unit}|${sp.window}|${sp.n_bins}`;
      const vals = sp.values;
      const prev = F.avg[k];
      if (!prev || prev.key !== key || o.avg === 'off') {
        F.avg[k] = { key, lin: vals.map((v) => toLin(v, sp.unit)), n: 1 };
      } else {
        const N = +o.avg;
        prev.n = Math.min(prev.n + 1, N);
        const a = 1 / prev.n;
        for (let i = 0; i < vals.length; i++) prev.lin[i] += (toLin(vals[i], sp.unit) - prev.lin[i]) * a;
      }
      const h = F.hold[k];
      if (!h || h.key !== key) F.hold[k] = { key, lin: vals.map((v) => toLin(v, sp.unit)) };
      else for (let i = 0; i < vals.length; i++) { const p = toLin(vals[i], sp.unit); if (p > h.lin[i]) h.lin[i] = p; }
    }
    if (F.data && F.data.channels && fft.channels) {
      const a = Object.values(F.data.channels)[0], b = Object.values(fft.channels)[0];
      if (a && b && (a.fs !== b.fs || a.n !== b.n)) F.view = null;               // 采样率 / 点数变了：回到全频
    }
    F.data = fft;
    renderInfo();
    renderAnalysis();
    renderMarkers();
    renderEmpty();
    requestDraw();
  }

  function shown(k) {
    const sp = F.data.channels[k], o = F.opt;
    const avg = F.avg[k];
    const vals = avg && o.avg !== 'off' ? avg.lin.map((p) => fromLin(p, sp.unit)) : sp.values;
    return { sp, vals, hold: o.hold && F.hold[k] ? F.hold[k].lin.map((p) => fromLin(p, sp.unit)) : null };
  }

  function renderInfo() {
    const d = F.data;
    const sp = d && Object.values(d.channels)[0];
    q('[data-ff-info]').textContent = sp
      ? `采样率 ${L.fmtSI(sp.fs, 'S/s', 4)} · ${sp.n.toLocaleString()} 点 · RBW ${L.fmtSI(sp.rbw, 'Hz', 3)} · 0–${L.fmtSI(sp.fs / 2, 'Hz', 4)}${F.rateMs ? ` · ${(1000 / F.rateMs).toFixed(1)} 帧/s` : ''}${d.total > d.points ? `（取存储中间 ${(d.points / d.total * 100).toFixed(d.points / d.total < 0.01 ? 2 : 0)}%）` : ''}`
      : '';
  }

  const unitLabel = () => ({ dbv: 'dBV', dbm: 'dBm', vrms: 'V' })[F.opt.unit] || '';
  const fmtLv = (v) => (F.opt.unit === 'vrms' ? L.fmtSI(v, 'V', 4) : `${v.toFixed(2)} ${unitLabel()}`);

  function renderAnalysis() {
    const d = F.data;
    const rows = Object.entries((d && d.channels) || {}).filter(([, sp]) => sp.analysis);
    if (!rows.length) { q('[data-ff-ana]').innerHTML = ''; q('[data-ff-harm]').innerHTML = ''; return; }
    q('[data-ff-ana]').innerHTML = `<tr><th>通道</th><th>基波</th><th>电平</th><th>THD</th><th>SNR</th><th>SINAD</th><th>SFDR</th><th>ENOB</th></tr>`
      + rows.map(([k, sp]) => {
        const a = sp.analysis;
        return `<tr><td><span class="vn-mkdot" style="background:${sp.color}"></span>C${k}</td><td>${L.fmtSI(a.freq, 'Hz', 6)}</td>
          <td>${a.level.toFixed(2)} ${unitLabel()}（${L.fmtSI(a.vrms, 'Vrms', 4)}）</td>
          <td>${a.thd_pct !== null ? `${a.thd_pct < 0.01 ? a.thd_pct.toExponential(2) : a.thd_pct.toFixed(3)} %（${a.thd_db ?? '—'} dB）` : '—'}</td>
          <td>${a.snr_db} dB</td><td>${a.sinad_db} dB</td><td>${a.sfdr_dbc} dBc${a.spur_freq ? ` @ ${L.fmtSI(a.spur_freq, 'Hz', 4)}` : ''}</td><td>${a.enob}</td></tr>`;
      }).join('');
    const [k0, sp0] = rows[0];
    const hs = sp0.analysis.harmonics;
    q('[data-ff-harm]').innerHTML = hs.length ? `<span class="hint" style="margin:0">C${k0} 谐波：</span>${hs.map((h) => `<span class="ff-h"><b>${h.n}</b> ${L.fmtSI(h.freq, 'Hz', 4)} <i>${h.dbc} dBc</i></span>`).join('')}` : '';
  }

  // ------------------------------------------------------------------
  // 绘图
  // ------------------------------------------------------------------
  function requestDraw() {
    if (F.raf) return;
    F.raf = requestAnimationFrame(() => { F.raf = 0; draw(); });
  }

  function niceStep(span, n) {
    const raw = span / Math.max(2, n);
    const pw = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map((m) => m * pw).find((s) => s >= raw) || 10 * pw;
  }

  function fullSpan() {
    const sp = F.data && Object.values(F.data.channels)[0];
    return sp ? [F.opt.logx ? Math.max(sp.f_step, sp.fs / sp.n) : 0, sp.fs / 2] : null;
  }
  function viewSpan() {
    const fsn = fullSpan(); if (!fsn) return null;
    if (!F.view) return fsn;
    return [Math.max(fsn[0], F.view[0]), Math.min(fsn[1], F.view[1])];
  }

  function draw() {
    const cv = q('[data-ff-plot]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    F.g = null;
    if (!F.data || !Object.keys(F.data.channels).length) return;
    const V = viewSpan(); if (!V) return;
    const G = { x0: 50, y0: 8, x1: w - 10, y1: h - 22 };
    const o = F.opt, logx = o.logx && V[0] > 0;
    const X = logx ? (f) => G.x0 + (Math.log10(Math.max(f, V[0])) - Math.log10(V[0])) / (Math.log10(V[1]) - Math.log10(V[0])) * (G.x1 - G.x0)
      : (f) => G.x0 + (f - V[0]) / (V[1] - V[0]) * (G.x1 - G.x0);
    const Xinv = logx ? (x) => Math.pow(10, Math.log10(V[0]) + (x - G.x0) / (G.x1 - G.x0) * (Math.log10(V[1]) - Math.log10(V[0])))
      : (x) => V[0] + (x - G.x0) / (G.x1 - G.x0) * (V[1] - V[0]);
    const series = Object.keys(F.data.channels).map((k) => ({ k, ...shown(k) }));
    // 量程
    if (o.auto) {
      const vis = [];
      for (const s of series) {
        const i0 = Math.max(0, iOf(s.sp, V[0])), i1 = Math.min(s.vals.length, iOf(s.sp, V[1]) + 1);
        for (let i = i0; i < i1; i++) vis.push((s.hold || s.vals)[i]);
      }
      vis.sort((a, b) => a - b);
      if (vis.length) {
        if (o.unit === 'vrms') { o.min = 0; o.max = vis[vis.length - 1] * 1.1 || 1; } else {
          o.min = Math.floor((vis[Math.floor(vis.length * 0.05)] - 10) / 10) * 10;
          o.max = Math.ceil((vis[vis.length - 1] + 5) / 10) * 10;
          if (o.max - o.min < 40) o.min = o.max - 40;
        }
        for (const k of ['min', 'max']) { const e = q(`[data-ff-o="${k}"]`); if (document.activeElement !== e) e.value = o.unit === 'vrms' ? +o[k].toPrecision(3) : Math.round(o[k]); }
      }
    }
    const lo = o.min, hi = o.max > o.min ? o.max : o.min + 1;
    const Y = (v) => G.y1 - (Math.max(lo - 1e3, Math.min(hi + 1e3, v)) - lo) / (hi - lo) * (G.y1 - G.y0);
    F.g = { G, X, Xinv, V, Y, logx };
    const grid = L.cssVar('--grid'), muted = L.cssVar('--muted');
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.beginPath();
    ctx.fillStyle = muted; ctx.font = `10.5px ${L.cssVar('--mono')}`; ctx.textAlign = 'right';
    const ys = niceStep(hi - lo, Math.floor((G.y1 - G.y0) / 34));
    for (let v = Math.ceil(lo / ys) * ys; v <= hi + 1e-9; v += ys) {
      const y = Math.round(Y(v)) + 0.5; ctx.moveTo(G.x0, y); ctx.lineTo(G.x1, y);
      ctx.fillText(o.unit === 'vrms' ? L.fmtSI(v, '', 3) : `${Math.round(v)}`, G.x0 - 4, y + 3);
    }
    const xt = [];
    if (logx) {
      for (let e = Math.floor(Math.log10(V[0])); e <= Math.ceil(Math.log10(V[1])); e++) {
        for (const m of [1, 2, 5]) { const f = m * 10 ** e; if (f >= V[0] && f <= V[1]) xt.push(f); }
      }
    } else {
      const xs = niceStep(V[1] - V[0], Math.floor((G.x1 - G.x0) / 90));
      for (let f = Math.ceil(V[0] / xs) * xs; f <= V[1]; f += xs) xt.push(f);
    }
    for (const f of xt) { const x = Math.round(X(f)) + 0.5; ctx.moveTo(x, G.y0); ctx.lineTo(x, G.y1); }
    ctx.stroke();
    ctx.textAlign = 'center';
    for (const f of xt) ctx.fillText(L.fmtSI(f, '', 3).replace(' ', ''), X(f), h - 7);
    ctx.textAlign = 'right'; ctx.fillStyle = L.cssVar('--ink-2'); ctx.fillText('Hz', G.x1, h - 7);
    ctx.textAlign = 'left'; ctx.fillText(unitLabel(), 4, G.y0 + 10);
    ctx.strokeStyle = L.cssVar('--border'); ctx.strokeRect(G.x0 + 0.5, G.y0 + 0.5, G.x1 - G.x0, G.y1 - G.y0);
    ctx.save(); ctx.beginPath(); ctx.rect(G.x0, G.y0, G.x1 - G.x0, G.y1 - G.y0); ctx.clip();
    if (F.drag && F.drag.mode === 'box' && F.drag.x1 !== undefined) {
      const a = Math.min(F.drag.x0, F.drag.x1), b = Math.max(F.drag.x0, F.drag.x1);
      ctx.fillStyle = 'rgba(90, 169, 230, 0.18)'; ctx.fillRect(a, G.y0, b - a, G.y1 - G.y0);
    }
    const plot = (s, arr, alpha, dash) => {
      const i0 = Math.max(0, iOf(s.sp, V[0]) - 1), i1 = Math.min(arr.length, iOf(s.sp, V[1]) + 2);
      const cols = G.x1 - G.x0;
      ctx.beginPath();
      if (i1 - i0 > cols * 1.5) {                                   // 一列多点：每列取最大（峰值检波）
        let col = -1, mx = -Infinity, first = true;
        for (let i = i0; i < i1; i++) {
          const c = Math.floor(X(fOf(s.sp, i)));
          if (c !== col && col >= 0) { const y = Y(mx); if (first) { ctx.moveTo(col, y); first = false; } else ctx.lineTo(col, y); mx = -Infinity; }
          col = c; if (arr[i] > mx) mx = arr[i];
        }
        if (col >= 0 && isFinite(mx)) ctx.lineTo(col, Y(mx));
      } else {
        for (let i = i0; i < i1; i++) { const x = X(fOf(s.sp, i)), y = Y(arr[i]); if (i === i0) ctx.moveTo(x, y); else ctx.lineTo(x, y); }
      }
      ctx.strokeStyle = s.sp.color; ctx.globalAlpha = alpha; ctx.lineWidth = 1.2; ctx.setLineDash(dash || []); ctx.stroke();
      ctx.globalAlpha = 1; ctx.setLineDash([]);
    };
    for (const s of series) { if (s.hold) plot(s, s.hold, 0.45, [3, 3]); plot(s, s.vals, 1); }
    // 谐波位置（第一个有分析的通道）
    const s0 = series.find((s) => s.sp.analysis);
    if (s0) {
      const a = s0.sp.analysis;
      ctx.font = `bold 9.5px ${L.cssVar('--mono')}`; ctx.textAlign = 'center';
      const marks = [{ n: 1, freq: a.freq, lv: a.level }, ...a.harmonics.map((x) => ({ n: x.n, freq: x.freq, lv: a.level + x.dbc }))];
      for (const m of marks) {
        if (m.freq < V[0] || m.freq > V[1] || o.unit === 'vrms') continue;
        const x = X(m.freq), y = Y(m.lv) - 6;
        ctx.fillStyle = m.n === 1 ? s0.sp.color : L.cssVar('--muted');
        ctx.fillText(m.n === 1 ? 'F' : String(m.n), x, Math.max(G.y0 + 10, y));
      }
      ctx.textAlign = 'left';
    }
    for (const [k, f, color] of [['1', F.m1, '#3ec46d'], ['2', F.m2, '#b28cff']]) {
      if (f === null || f < V[0] || f > V[1]) continue;
      const x = X(f), v = valueAt(f);
      ctx.strokeStyle = color; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, G.y0); ctx.lineTo(Math.round(x) + 0.5, G.y1); ctx.stroke(); ctx.setLineDash([]);
      if (isFinite(v)) { const y = Y(v); ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(x, y - 3); ctx.lineTo(x - 6, y - 13); ctx.lineTo(x + 6, y - 13); ctx.closePath(); ctx.fill(); ctx.fillStyle = '#000'; ctx.font = `bold 9px ${L.cssVar('--mono')}`; ctx.textAlign = 'center'; ctx.fillText(k, x, y - 6); ctx.textAlign = 'left'; }
    }
    if (F.hover !== null && !F.drag) {
      ctx.strokeStyle = muted; ctx.setLineDash([3, 3]); ctx.beginPath(); const x = Math.round(X(F.hover)) + 0.5; ctx.moveTo(x, G.y0); ctx.lineTo(x, G.y1); ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.restore();
  }

  // 主通道（第一个）在频率 f 处的值：取 ±2 个显示点里的最大值
  function valueAt(f, k) {
    if (!F.data) return NaN;
    const key = k || Object.keys(F.data.channels)[0];
    if (!key || !F.data.channels[key]) return NaN;
    const { sp, vals } = shown(key);
    const i = iOf(sp, f);
    let v = -Infinity;
    for (let j = Math.max(0, i - 1); j <= Math.min(vals.length - 1, i + 1); j++) v = Math.max(v, vals[j]);
    return v;
  }

  function peakNear(f) {
    if (!F.data || !F.g) return f;
    const key = Object.keys(F.data.channels)[0];
    const { sp, vals } = shown(key);
    const span = (F.g.Xinv(F.g.X(f) + 6) - F.g.Xinv(F.g.X(f) - 6)) / 2;
    const a = Math.max(0, iOf(sp, f - span)), b = Math.min(vals.length - 1, iOf(sp, f + span));
    let best = Math.min(vals.length - 1, Math.max(0, iOf(sp, f)));
    for (let i = a; i <= b; i++) if (vals[i] > vals[best]) best = i;
    return fOf(sp, best);
  }

  function renderMarkers() {
    const box = q('[data-ff-mk]');
    const ms = [['1', F.m1], ['2', F.m2]].filter(([, f]) => f !== null);
    if (!ms.length || !F.data) { box.innerHTML = ''; return; }
    let html = ms.map(([k, f]) => { const v = valueAt(f); return `<span class="sc-mkitem m${k}"><b>M${k}</b> ${L.fmtSI(f, 'Hz', 6)} · ${isFinite(v) ? fmtLv(v) : '—'}</span>`; }).join('');
    if (F.m1 !== null && F.m2 !== null) {
      const d = valueAt(F.m2) - valueAt(F.m1);
      html += `<span class="sc-mkitem"><b>Δ</b> ${L.fmtSI(F.m2 - F.m1, 'Hz', 5)} · ${F.opt.unit === 'vrms' ? L.fmtSI(d, 'V', 4) : `${d.toFixed(2)} dB`}</span>`;
    }
    box.innerHTML = html;
  }

  function zoom(f, factor) {
    const V = viewSpan(), full = fullSpan(); if (!V) return;
    let a, b;
    if (F.g && F.g.logx) {
      const lf = Math.log10(f); a = 10 ** (lf - (lf - Math.log10(V[0])) * factor); b = 10 ** (lf + (Math.log10(V[1]) - lf) * factor);
    } else { a = f - (f - V[0]) * factor; b = f + (V[1] - f) * factor; }
    setView(a, b, full);
  }

  function setView(a, b, full = fullSpan()) {
    if (!full) return;
    const sp = Object.values(F.data.channels)[0];
    const minSpan = sp.f_step * 20;
    if (b - a < minSpan) { const c = (a + b) / 2; a = c - minSpan / 2; b = c + minSpan / 2; }
    a = Math.max(full[0], a); b = Math.min(full[1], b);
    F.view = b - a >= (full[1] - full[0]) * 0.999 ? null : [a, b];
    requestDraw();
  }

  function exportCsv() {
    if (!F.data || !Object.keys(F.data.channels).length) { L.toast('还没有 FFT 数据', 'info'); return; }
    const keys = Object.keys(F.data.channels);
    const ss = keys.map((k) => shown(k));
    const n = Math.max(...ss.map((s) => s.vals.length));
    const rows = [`# 示波器 FFT ${new Date().toLocaleString()}，窗 ${F.opt.window}，单位 ${unitLabel()}，平均 ${F.opt.avg}`,
      ['freq_hz', ...keys.map((k) => `C${k}_${unitLabel()}`)].join(',')];
    for (let i = 0; i < n; i++) {
      const f = fOf(ss[0].sp, i);
      rows.push([f.toFixed(3), ...ss.map((s) => (s.vals[i] !== undefined ? s.vals[i].toFixed(4) : ''))].join(','));
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([rows.join('\n') + '\n'], { type: 'text/csv' }));
    a.download = `scope_fft_${new Date().toISOString().replace(/[-:]/g, '').slice(0, 15)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  }

  // ------------------------------------------------------------------
  function bind() {
    const el = F.el;
    el.addEventListener('click', (e) => {
      const ch = e.target.closest('[data-ff-ch]');
      if (ch) {
        const n = +ch.dataset.ffCh, o = F.opt;
        o.ch = o.ch.includes(n) ? o.ch.filter((x) => x !== n) : [...o.ch, n].sort();
        if (!o.ch.length) o.ch = [n];
        saveOpt(); renderControls(); F.ctx.kick(); return;
      }
      const c = e.target.closest('[data-ff-chip]');
      if (c) { const k = c.dataset.ffChip; F.opt[k] = !F.opt[k]; if (k === 'hold') F.hold = {}; if (k === 'logx') F.view = null; saveOpt(); renderControls(); requestDraw(); return; }
      const b = e.target.closest('[data-ff]');
      if (!b) return;
      const a = b.dataset.ff;
      if (a === 'freeze') { F.frozen = !F.frozen; renderControls(); }
      else if (a === 'pk' && F.data) {
        const s0 = Object.values(F.data.channels)[0];
        F.m1 = s0 && s0.analysis ? s0.analysis.freq : F.m1; renderMarkers(); requestDraw();
      } else if (a === 'mclear') { F.m1 = F.m2 = null; renderMarkers(); requestDraw(); }
      else if (a === 'zall') { F.view = null; requestDraw(); }
      else if (a === 'reset') { F.avg = {}; F.hold = {}; requestDraw(); }
      else if (a === 'csv') exportCsv();
    });
    el.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.ffOn !== undefined) { F.on = t.checked; try { localStorage.setItem('scope-fft-on', F.on ? '1' : '0'); } catch (_) { /* ignore */ } F.data = null; F.avg = {}; F.hold = {}; renderControls(); requestDraw(); F.ctx.kick(); return; }
      const k = t.dataset.ffO; if (!k) return;
      if (k === 'min' || k === 'max') { F.opt[k] = +t.value; F.opt.auto = false; }
      else if (k === 'points') F.opt.points = +t.value;
      else F.opt[k] = t.value;
      if (k === 'avg') F.avg = {};
      saveOpt(); renderControls(); requestDraw();
      if (['window', 'points', 'unit'].includes(k)) { F.avg = {}; F.hold = {}; F.ctx.kick(); }
    });
    const cv = q('[data-ff-plot]');
    const fx = (ev) => { if (!F.g) return null; const r = cv.getBoundingClientRect(); const x = Math.max(F.g.G.x0, Math.min(F.g.G.x1, ev.clientX - r.left)); return { x, f: F.g.Xinv(x) }; };
    cv.addEventListener('wheel', (ev) => { const p = fx(ev); if (!p) return; ev.preventDefault(); zoom(p.f, ev.deltaY > 0 ? 1.35 : 1 / 1.35); }, { passive: false });
    cv.addEventListener('pointerdown', (ev) => {
      const p = fx(ev); if (!p) return;
      cv.setPointerCapture(ev.pointerId);
      F.drag = { mode: ev.shiftKey ? 'pan' : 'box', x0: p.x, cx: ev.clientX, moved: false, v: viewSpan(), shift: ev.shiftKey };
    });
    cv.addEventListener('pointermove', (ev) => {
      const p = fx(ev); const tip = q('[data-ff-tip]');
      if (!p) { tip.classList.add('hidden'); return; }
      const D = F.drag;
      if (D && Math.abs(ev.clientX - D.cx) > 4) D.moved = true;
      if (D && D.moved && D.mode === 'pan' && F.g) {
        const G = F.g.G, dx = ev.clientX - D.cx;
        if (F.g.logx) { const k = (Math.log10(D.v[1]) - Math.log10(D.v[0])) * dx / (G.x1 - G.x0); setView(10 ** (Math.log10(D.v[0]) - k), 10 ** (Math.log10(D.v[1]) - k)); }
        else { const df = -(dx / (G.x1 - G.x0)) * (D.v[1] - D.v[0]); setView(D.v[0] + df, D.v[1] + df); }
      } else if (D && D.moved) D.x1 = p.x;
      F.hover = p.f;
      const ks = F.data ? Object.keys(F.data.channels) : [];
      tip.textContent = D && D.moved && D.mode === 'box' ? `${L.fmtSI(F.g.Xinv(Math.min(D.x0, p.x)), 'Hz', 4)} – ${L.fmtSI(F.g.Xinv(Math.max(D.x0, p.x)), 'Hz', 4)}`
        : `${L.fmtSI(p.f, 'Hz', 5)}  ${ks.map((k) => { const v = valueAt(p.f, k); return `C${k} ${isFinite(v) ? fmtLv(v) : '—'}`; }).join('  ')}`;
      tip.classList.remove('hidden');
      const r = cv.getBoundingClientRect();
      tip.style.left = `${Math.min(r.width - 300, Math.max(4, ev.clientX - r.left + 12))}px`;
      requestDraw();
    });
    cv.addEventListener('pointerup', (ev) => {
      const D = F.drag; F.drag = null;
      if (!D) return;
      if (D.mode === 'box' && D.moved && D.x1 !== undefined && F.g) setView(F.g.Xinv(Math.min(D.x0, D.x1)), F.g.Xinv(Math.max(D.x0, D.x1)));
      else if (!D.moved) { const p = fx(ev); if (p) { const f = peakNear(p.f); if (D.shift) F.m2 = f; else F.m1 = f; renderMarkers(); } }
      requestDraw();
    });
    cv.addEventListener('dblclick', () => { F.view = null; requestDraw(); });
    cv.addEventListener('pointerleave', () => { F.hover = null; q('[data-ff-tip]').classList.add('hidden'); requestDraw(); });
    new ResizeObserver(() => requestDraw()).observe(q('.ff-plot'));
    L.on('theme', requestDraw);
  }

  window.ScopeFFT = {
    init(el, ctx) {
      F.el = el; F.ctx = ctx; F.opt = loadOpt();
      try { F.on = localStorage.getItem('scope-fft-on') === '1'; } catch (_) { F.on = false; }
      el.innerHTML = template();
      bind(); renderControls();
      L.api('/api/scope/fft/meta').then((m) => { F.meta = m; renderControls(); }).catch(() => {});
    },
    on: () => F.on,
    query() {
      if (!F.on) return '';
      const o = F.opt;
      const bins = Math.min(16384, Math.max(1024, Math.round((q('[data-ff-plot]').getBoundingClientRect().width || 1000) * 4)));
      return `&fft=1&fft_ch=${o.ch.join(',')}&fft_points=${o.points}&fft_win=${o.window}&fft_unit=${o.unit}&fft_bins=${bins}`;
    },
    update,
    refresh() { renderEmpty(); requestDraw(); },
  };
})();
