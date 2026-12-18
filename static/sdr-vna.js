/* 软件无线电页 · 矢量网络分析仪：扫频设置、校准、幅度 / 相位 / 群时延 / 驻波比 / 史密斯圆图、标记、导出 */
(() => {
  'use strict';
  const L = window.Lab;
  const FORMATS = [
    { v: 'logmag', label: '对数幅度', unit: 'dB' }, { v: 'phase', label: '相位', unit: '°', vec: true },
    { v: 'gd', label: '群时延', unit: 'ns', vec: true }, { v: 'swr', label: '驻波比', unit: '', s11: true },
    { v: 'lin', label: '线性幅度', unit: '' }, { v: 'reim', label: '实部 / 虚部', unit: '', vec: true },
    { v: 'smith', label: '史密斯圆图', unit: '', vec: true },
  ];
  const POINTS = [51, 101, 201, 401, 801, 1601];
  const COLORS = { trace: '#f2c522', mem: '#5aa9e6', im: '#e8524a', mk: ['#3ec46d', '#e8524a', '#b28cff', '#ff9f43'] };
  const V = {
    el: null, st: null, meta: null, f: [], re: [], im: [], flags: [], vector: true, mode: 's21', calApplied: null,
    mem: null, markers: [], active: 0, raf: 0, visible: false, simDuts: null, simDut: null, drag: false,
    view: loadView(),
  };
  const q = (s) => V.el.querySelector(s);
  const qa = (s) => V.el.querySelectorAll(s);
  const MHz = (f) => (f / 1e6).toFixed(f % 1e5 ? 4 : 1).replace(/0+$/, '').replace(/\.$/, '');

  function loadView() {
    const d = { format: 'logmag', delay: 0, auto: true, min: -60, max: 10 };
    try { return { ...d, ...(JSON.parse(localStorage.getItem('sdr-vna-view') || 'null') || {}) }; } catch (_) { return d; }
  }
  function saveView() { try { localStorage.setItem('sdr-vna-view', JSON.stringify(V.view)); } catch (_) { /* ignore */ } }

  function template() {
    return `
    <div class="dev-layout">
      <div class="dev-main">
        <section class="card">
          <div class="card-head"><h2>矢量网络分析</h2>
            <div class="head-tools">
              <span class="vn-badge" data-vn-calbadge>未校准</span>
              <button type="button" class="btn btn-primary" data-vn="single">单次扫频</button>
              <button type="button" class="btn" data-vn="cont">连续</button>
              <button type="button" class="btn btn-ghost" data-vn="stop">停止</button>
            </div></div>
          <div class="sd-toolbar">
            <div class="seg" data-vn-formats>${FORMATS.map((x) => `<button type="button" data-v="${x.v}">${x.label}</button>`).join('')}</div>
            <label data-vn-delaybox>电延迟 <input type="text" data-vn-view="delay" class="vn-small" placeholder="0" spellcheck="false"> ns</label>
            <button type="button" class="chip" data-vn-chip="auto">自动量程</button>
            <span class="sd-range" data-vn-rangebox><input type="number" data-vn-view="min" step="5" aria-label="下限"> ~ <input type="number" data-vn-view="max" step="5" aria-label="上限"></span>
          </div>
          <div class="vn-plot"><canvas data-vn-plot></canvas><div class="sd-tip hidden" data-vn-tip></div></div>
          <div class="vn-progress"><div data-vn-prog></div></div>
          <div class="vn-status"><span data-vn-msg>—</span><span class="hint" data-vn-info style="margin:0"></span></div>
          <div class="btn-row vn-mkrow">
            <button type="button" class="btn btn-sm" data-vn="mk-add">＋ 标记</button>
            <button type="button" class="btn btn-sm" data-vn="mk-max">标记 → 最大</button>
            <button type="button" class="btn btn-sm" data-vn="mk-min">标记 → 最小</button>
            <button type="button" class="btn btn-sm btn-ghost" data-vn="mk-clear">清除标记</button>
            <span class="vn-gap"></span>
            <button type="button" class="btn btn-sm" data-export-plot="[data-vn-plot]">导出图像</button>
            <button type="button" class="btn btn-sm" data-vn="match">送到阻抗匹配</button>
            <button type="button" class="btn btn-sm" data-vn="mem">存为参考迹线</button>
            <button type="button" class="btn btn-sm btn-ghost" data-vn="mem-clear">清除参考</button>
            <button type="button" class="btn btn-sm" data-vn="exp-ts">导出 Touchstone</button>
            <button type="button" class="btn btn-sm btn-ghost" data-vn="exp-csv">导出 CSV</button>
          </div>
          <table class="vn-mk" data-vn-mk></table>
          <p class="hint">点击或拖动曲线放置当前标记。S11 的标记同时给出阻抗、驻波比与回波损耗；S21 在对数幅度下自动给出峰值与 −3 dB 带宽。</p>
        </section>
      </div>
      <aside class="dev-side">
        <section class="card">
          <div class="card-head"><h2>测量</h2><span class="hint" data-vn-ref style="margin:0"></span></div>
          <div class="seg seg-wide" data-vn-mode><button type="button" data-v="s21">S21 传输</button><button type="button" data-v="s11">S11 反射</button></div>
          <div class="form-row wide"><label>起始</label><div class="vn-unit"><input type="text" data-vn-p="start" spellcheck="false"><span>MHz</span></div></div>
          <div class="form-row wide"><label>终止</label><div class="vn-unit"><input type="text" data-vn-p="stop" spellcheck="false"><span>MHz</span></div></div>
          <div class="chip-row vn-spans">
            <button type="button" class="chip" data-vn-span="center">中心 / 跨度…</button>
            <button type="button" class="chip" data-vn-span="433">433 ISM</button><button type="button" class="chip" data-vn-span="915">915 ISM</button>
            <button type="button" class="chip" data-vn-span="2450">2.4G Wi-Fi</button><button type="button" class="chip" data-vn-span="5500">5G Wi-Fi</button>
            <button type="button" class="chip" data-vn-span="full">全频段</button>
          </div>
          <div class="form-row wide"><label>点数</label><select data-vn-p="points">${POINTS.map((n) => `<option value="${n}">${n}</option>`).join('')}</select></div>
          <div class="form-row wide"><label>中频带宽</label><select data-vn-p="ifbw"></select></div>
          <div class="form-row wide"><label>平均</label><select data-vn-p="avg">${[1, 2, 4, 8, 16].map((n) => `<option value="${n}">${n} 次</option>`).join('')}</select></div>
          <div class="form-row wide"><label>发射幅度</label><div class="vn-unit"><input type="number" data-vn-p="scale_db" min="-60" max="0" step="1"><span>dBFS</span></div></div>
          <div class="form-row wide"><label>发射衰减</label><div class="vn-unit"><input type="number" data-vn-p="tx_atten" min="0" max="89.75" step="1"><span>dB</span></div></div>
          <div class="form-row wide"><label>接收增益</label><div class="vn-unit"><input type="number" data-vn-p="rx_gain" step="1"><span>dB</span></div></div>
          <div class="form-row wide" data-vn-refgain><label>参考增益</label><div class="vn-unit"><input type="number" data-vn-p="ref_gain" step="1"><span>dB</span></div></div>
          <div class="form-row wide"><label>参考</label><select data-vn-p="ref">
            <option value="auto">自动（有 RX2 用 RX2）</option><option value="rx2">RX2（矢量）</option><option value="none">无（标量，只测幅度）</option></select></div>
          <p class="hint" data-vn-hint></p>
        </section>
        <section class="card">
          <div class="card-head"><h2>校准</h2><button type="button" class="btn btn-ghost btn-sm" data-vn="cal-clear">全部清除</button></div>
          <div data-vn-cal></div>
          <p class="hint" data-vn-calhint></p>
        </section>
        <section class="card hidden" data-vn-simcard>
          <div class="card-head"><h2>模拟被测件</h2></div>
          <div class="form-row wide"><label>接入</label><select data-vn-sim></select></div>
          <p class="hint">模拟器里没有真实接线：在这里选择接在端口上的东西。校准时依次选开路 / 短路 / 负载（或直通），再选被测件。</p>
        </section>
        <section class="card">
          <div class="card-head"><h2>接线</h2></div>
          <pre class="vn-wiring" data-vn-wiring></pre>
        </section>
      </aside>
    </div>`;
  }

  // ------------------------------------------------------------------
  // 状态渲染
  // ------------------------------------------------------------------
  function p() { return (V.st && V.st.params) || {}; }

  function render() {
    if (!V.el || !V.st) return;
    const st = V.st, P = p();
    V.mode = P.mode;
    qa('[data-vn-mode] button').forEach((b) => b.classList.toggle('active', b.dataset.v === P.mode));
    for (const k of ['start', 'stop']) { const e = q(`[data-vn-p="${k}"]`); if (document.activeElement !== e) e.value = MHz(P[k]); }
    for (const k of ['scale_db', 'tx_atten', 'rx_gain', 'ref_gain']) { const e = q(`[data-vn-p="${k}"]`); if (document.activeElement !== e) e.value = P[k]; }
    const pts = q('[data-vn-p="points"]');
    if (![...pts.options].some((o) => +o.value === P.points)) pts.insertAdjacentHTML('beforeend', `<option value="${P.points}">${P.points}</option>`);
    pts.value = P.points;
    const ifs = (V.meta && V.meta.ifbw_choices) || [100, 300, 1000, 3000, 10000];
    q('[data-vn-p="ifbw"]').innerHTML = [...new Set([...ifs, P.ifbw])].sort((a, b) => a - b)
      .map((v) => `<option value="${v}" ${v === P.ifbw ? 'selected' : ''}>${L.fmtSI(v, 'Hz', 3)}</option>`).join('');
    q('[data-vn-p="avg"]').value = P.avg;
    q('[data-vn-p="ref"]').value = P.ref;
    const g = V.meta && V.meta.gain_range;
    if (g) for (const k of ['rx_gain', 'ref_gain']) { const e = q(`[data-vn-p="${k}"]`); e.min = g[0]; e.max = g[1]; }
    q('[data-vn-refgain]').classList.toggle('hidden', !st.vector);
    q('[data-vn-ref]').textContent = st.vector ? '矢量（RX2 参考）' : '标量（只测幅度）';
    q('[data-vn-hint]').innerHTML = (st.rx2 ? '' : '<span class="warn-text">设备只有一路接收：只能测幅度。要测相位 / 史密斯圆图，固件须切到 2R2T（终端执行 <code>fw_setenv mode 2r2t; reboot</code>，板子要引出 RX2），并用功分器给 RX2 接参考。</span><br>')
      + `扫频时采样率 ${L.fmtSI(V.meta ? V.meta.fs : 3e6, 'S/s', 3)}、中频 ${L.fmtSI(V.meta ? V.meta.f_if : 375e3, 'Hz', 3)}，每点 ${st.block} 个采样；频率范围 ${V.meta ? `${MHz(V.meta.f_range[0])}–${MHz(V.meta.f_range[1])} MHz` : '—'}。`
      + '先看接收不过载：曲线顶部不超过约 −3 dB（未校准时），过载的点标红。';
    // 运行状态
    const run = st.running;
    q('[data-vn="single"]').disabled = run || !online();
    q('[data-vn="cont"]').disabled = run || !online();
    q('[data-vn="stop"]').disabled = !run;
    q('[data-vn-prog]').style.width = `${Math.round((st.progress || 0) * 100)}%`;
    q('[data-vn-prog]').parentElement.classList.toggle('on', run);
    q('[data-vn-msg]').textContent = st.message || (run ? '扫频中' : '就绪');
    q('[data-vn-msg]').className = st.state === 'error' ? 'warn-text' : '';
    q('[data-vn-info]').textContent = V.f.length ? `${V.f.length} 点 · 第 ${st.sweeps} 次扫频` : '';
    renderCal();
    renderFormats();
    renderWiring();
    renderSim();
    const dev = L.device('sdr');
    const txOk = dev && dev.extra && dev.extra.tx_enable;
    if (!txOk) q('[data-vn-msg]').innerHTML = '<span class="warn-text">发射未允许：在「接收机」页的「发射」卡片打开「允许发射」后才能扫频</span>';
  }

  function renderCal() {
    const st = V.st, P = p();
    const stds = (V.meta && V.meta.standards && V.meta.standards[P.mode]) || [];
    const lab = (V.meta && V.meta.std_label) || {};
    const text = { ok: '✓ 已测', interp: '✓ 插值', stale: '设置已变', none: '未测' };
    q('[data-vn-cal]').innerHTML = `<ul class="vn-cal">${stds.map((k) => {
      const c = (st.cal && st.cal[k]) || { state: 'none' };
      const opt = k === 'isolation' ? '（可选）' : '';
      return `<li class="${c.state}"><b>${lab[k] || k}${opt}</b><span>${text[c.state] || c.state}${c.state !== 'none' ? ` · ${c.points} 点` : ''}</span>
        <button type="button" class="btn btn-sm" data-vn-cal-do="${k}" ${st.running || !online() ? 'disabled' : ''}>测量</button>
        ${c.state !== 'none' ? `<button type="button" class="btn btn-ghost btn-sm" data-vn-cal-del="${k}" title="删除">×</button>` : ''}</li>`;
    }).join('')}</ul>`;
    q('[data-vn-calhint]').textContent = P.mode === 's11'
      ? '在电桥测试口依次接开路、短路、50 Ω 负载各扫一次（三项误差校准）；只测开路为响应校准。校准后再接被测件。'
      : '用直通线把两端口连起来测「直通」；要提高动态范围，两端口各接负载测「隔离」。校准后接被测件。';
    q('[data-vn-calhint]').textContent += ' 改功率、增益、中频带宽或参考方式后须重新校准；只改范围 / 点数时在原校准范围内插值。';
    const b = q('[data-vn-calbadge]');
    b.textContent = st.cal_applied ? `校准：${st.cal_applied}` : '未校准';
    b.classList.toggle('on', !!st.cal_applied);
  }

  function renderFormats() {
    qa('[data-vn-formats] button').forEach((b) => {
      const f = FORMATS.find((x) => x.v === b.dataset.v);
      const dis = (f.vec && !V.vector) || (f.s11 && V.mode !== 's11');
      b.disabled = dis;
      b.title = dis ? (f.s11 ? '只用于 S11' : '标量测量没有相位') : '';
      b.classList.toggle('active', b.dataset.v === fmt());
    });
    q('[data-vn-chip="auto"]').classList.toggle('active', V.view.auto);
    q('[data-vn-rangebox]').classList.toggle('sd-dim', V.view.auto);
    for (const k of ['min', 'max']) { const e = q(`[data-vn-view="${k}"]`); if (document.activeElement !== e) e.value = Math.round(V.view[k] * 100) / 100; }
    const dl = q('[data-vn-view="delay"]');
    if (document.activeElement !== dl) dl.value = V.view.delay || '';
    q('[data-vn-delaybox]').classList.toggle('sd-dim', !V.vector);
  }

  function renderWiring() {
    const vec = V.st && V.st.vector;
    q('[data-vn-wiring]').textContent = V.mode === 's11'
      ? (vec ? 'TX1 ─ 功分器 ─┬─ RX2（参考）\n               └─ 电桥 IN\n电桥 TEST ─ 被测件 / 校准件\n电桥 OUT（反射）─ RX1'
        : 'TX1 ─ 电桥 IN\n电桥 TEST ─ 被测件 / 校准件\n电桥 OUT（反射）─ RX1')
      : (vec ? 'TX1 ─ 功分器 ─┬─ RX2（参考）\n               └─ 被测件 ─ RX1'
        : 'TX1 ─ 被测件 ─ RX1\n（大信号器件中间串衰减器）');
    q('[data-vn-wiring]').textContent += '\n\n发射端口 TX1 与 RX1 间至少保证 RX1 不过载；\n测放大器时先在输入串足够的衰减。';
  }

  function renderSim() {
    const card = q('[data-vn-simcard]');
    card.classList.toggle('hidden', !V.simDuts);
    if (!V.simDuts) return;
    q('[data-vn-sim]').innerHTML = Object.entries(V.simDuts).map(([k, v]) => `<option value="${k}" ${k === V.simDut ? 'selected' : ''}>${L.esc(v)}</option>`).join('');
  }

  function fmt() {
    const f = FORMATS.find((x) => x.v === V.view.format) || FORMATS[0];
    if ((f.vec && !V.vector) || (f.s11 && V.mode !== 's11')) return 'logmag';
    return f.v;
  }

  // ------------------------------------------------------------------
  // 数据
  // ------------------------------------------------------------------
  function setTrace(t) {
    V.f = t.f || [];
    V.re = t.s ? t.s.re.slice() : [];
    V.im = t.s ? t.s.im.slice() : [];
    V.flags = t.flags || [];
    V.vector = t.vector !== undefined ? t.vector : V.vector;
    V.calApplied = t.cal_applied;
    requestDraw();
  }

  async function loadTrace() {
    try { setTrace(await L.api('/api/sdr/vna/trace')); } catch (_) { /* ignore */ }
  }

  function onPoints(d) {
    const P = p();
    if (d.i0 === 0 || V.f.length !== d.n) {
      const n = d.n;
      V.f = Array.from({ length: n }, (_, i) => (n > 1 ? P.start + (P.stop - P.start) * i / (n - 1) : P.start));
      if (d.i0 === 0 || V.re.length !== n) { V.re = new Array(n).fill(NaN); V.im = new Array(n).fill(NaN); V.flags = new Array(n).fill(0); }
      V.vector = V.st ? V.st.vector : V.vector;
    }
    for (let k = 0; k < d.re.length; k++) { V.re[d.i0 + k] = d.re[k]; V.im[d.i0 + k] = d.im[k]; V.flags[d.i0 + k] = d.flags[k]; }
    if (V.st) { V.st.progress = d.progress; q('[data-vn-prog]').style.width = `${Math.round(d.progress * 100)}%`; }
    requestDraw();
  }

  // 每点格式化后的值
  function values(re, im, f, format) {
    const n = re.length;
    const tau = (V.view.delay || 0) * 1e-9;
    const out = new Array(n);
    const ph = (i) => {
      let a = Math.atan2(im[i], re[i]) + 2 * Math.PI * f[i] * tau;
      a = ((a + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
      return a;
    };
    for (let i = 0; i < n; i++) {
      const m = Math.hypot(re[i], im[i]);
      if (!isFinite(m)) { out[i] = NaN; continue; }
      if (format === 'logmag') out[i] = 20 * Math.log10(Math.max(m, 1e-9));
      else if (format === 'lin') out[i] = m;
      else if (format === 'swr') out[i] = m >= 0.999 ? 99 : (1 + m) / (1 - m);
      else if (format === 'phase') out[i] = ph(i) * 180 / Math.PI;
      else out[i] = m;
    }
    if (format === 'gd') {
      const phs = []; let prev = null, acc = 0;
      for (let i = 0; i < n; i++) {
        let a = Math.atan2(im[i], re[i]);
        if (prev !== null) { let d = a - prev; while (d > Math.PI) d -= 2 * Math.PI; while (d < -Math.PI) d += 2 * Math.PI; acc += d; } else acc = a;
        prev = a; phs.push(acc);
      }
      const k = Math.max(1, Math.round(n / 100));                 // 孔径约 1% 跨度
      for (let i = 0; i < n; i++) {
        const a = Math.max(0, i - k), b = Math.min(n - 1, i + k);
        out[i] = b > a ? -(phs[b] - phs[a]) / (2 * Math.PI * (f[b] - f[a])) * 1e9 : NaN;
      }
    }
    return out;
  }

  // ------------------------------------------------------------------
  // 绘图
  // ------------------------------------------------------------------
  function requestDraw() {
    if (!V.visible || V.raf) return;
    V.raf = requestAnimationFrame(() => { V.raf = 0; draw(); });
  }

  function niceStep(span, n) {
    const raw = span / Math.max(2, n);
    const pw = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map((m) => m * pw).find((s) => s >= raw) || 10 * pw;
  }

  function draw() {
    const cv = q('[data-vn-plot]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const F = fmt();
    if (!V.f.length) {
      ctx.fillStyle = L.cssVar('--muted'); ctx.font = '13px system-ui, sans-serif'; ctx.textAlign = 'center';
      ctx.fillText(online() ? '设置好范围后点「单次扫频」' : '设备未连接', w / 2, h / 2); ctx.textAlign = 'left';
      renderMarkers(); return;
    }
    if (F === 'smith') drawSmith(ctx, w, h); else drawRect(ctx, w, h, F);
    renderMarkers();
  }

  function plotGeom(w, h) { return { x0: 48, y0: 8, x1: w - 10, y1: h - 22 }; }

  function drawRect(ctx, w, h, F) {
    const G = plotGeom(w, h);
    const grid = L.cssVar('--grid'), muted = L.cssVar('--muted');
    const f = V.f, fmin = f[0], fmax = f[f.length - 1];
    const series = F === 'reim' ? [[V.re.slice(), COLORS.trace], [V.im.slice(), COLORS.im]] : [[values(V.re, V.im, f, F), COLORS.trace]];
    let mem = null;
    if (V.mem && V.mem.f.length === f.length && F !== 'reim') mem = values(V.mem.re, V.mem.im, V.mem.f, F);
    let lo, hi;
    if (V.view.auto || V.autoFmt !== F) {
      const all = series.flatMap(([a]) => a).concat(mem || []).filter((v) => isFinite(v));
      if (F === 'phase') { lo = -180; hi = 180; } else if (all.length) {
        lo = Math.min(...all); hi = Math.max(...all);
        if (F === 'swr') { lo = 1; hi = Math.min(Math.max(hi * 1.1, 2), 20); }
        const pad = (hi - lo) * 0.08 || (F === 'logmag' ? 5 : 0.1);
        lo -= pad; hi += pad;
        if (F === 'logmag') { lo = Math.floor(lo / 5) * 5; hi = Math.ceil(hi / 5) * 5; }
      } else { lo = -60; hi = 10; }
      if (V.view.auto) { V.view.min = lo; V.view.max = hi; V.autoFmt = F; renderFormats(); }
    }
    lo = V.view.min; hi = V.view.max;
    if (!(hi > lo)) hi = lo + 1;
    const X = (fr) => G.x0 + (fr - fmin) / Math.max(1, fmax - fmin) * (G.x1 - G.x0);
    const Y = (v) => G.y1 - (v - lo) / (hi - lo) * (G.y1 - G.y0);
    V.geom = { G, X, Y, lo, hi, F };
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.beginPath();
    ctx.fillStyle = muted; ctx.font = `10.5px ${L.cssVar('--mono')}`;
    const ys = F === 'phase' ? 45 : niceStep(hi - lo, Math.floor((G.y1 - G.y0) / 36));
    const ylab = [];
    for (let v = Math.ceil(lo / ys) * ys; v <= hi + 1e-9; v += ys) { const y = Math.round(Y(v)) + 0.5; ctx.moveTo(G.x0, y); ctx.lineTo(G.x1, y); ylab.push([v, y]); }
    const xs = niceStep(fmax - fmin, Math.floor((G.x1 - G.x0) / 100));
    const xlab = [];
    for (let fr = Math.ceil(fmin / xs) * xs; fr <= fmax + 1; fr += xs) { const x = Math.round(X(fr)) + 0.5; ctx.moveTo(x, G.y0); ctx.lineTo(x, G.y1); xlab.push([fr, x]); }
    ctx.stroke();
    ctx.strokeStyle = L.cssVar('--border'); ctx.strokeRect(G.x0 + 0.5, G.y0 + 0.5, G.x1 - G.x0, G.y1 - G.y0);
    ctx.textAlign = 'right';
    const unit = (FORMATS.find((x) => x.v === F) || {}).unit;
    for (const [v, y] of ylab) ctx.fillText(Math.abs(ys) < 1 ? v.toFixed(ys < 0.1 ? 2 : 1) : `${Math.round(v * 10) / 10}`, G.x0 - 4, y + 3);
    ctx.textAlign = 'left'; ctx.fillText(unit, 4, G.y0 + 10);
    ctx.textAlign = 'center';
    const dec = xs >= 1e8 ? 0 : xs >= 1e7 ? 0 : xs >= 1e6 ? 1 : xs >= 1e5 ? 2 : 3;
    for (const [fr, x] of xlab) ctx.fillText((fr / 1e6).toFixed(dec), x, h - 7);
    ctx.textAlign = 'right'; ctx.fillText('MHz', G.x1, h - 7); ctx.textAlign = 'left';
    ctx.save(); ctx.beginPath(); ctx.rect(G.x0, G.y0, G.x1 - G.x0, G.y1 - G.y0); ctx.clip();
    if (mem) line(ctx, f, mem, X, Y, COLORS.mem, [4, 3]);
    for (const [arr, color] of series) line(ctx, f, arr, X, Y, color);
    ctx.fillStyle = '#e8524a';                                      // 过载点
    const main = series[0][0];
    V.flags.forEach((fl, i) => { if (fl === 1 && isFinite(main[i])) ctx.fillRect(X(f[i]) - 2, Y(main[i]) - 2, 4, 4); });
    // 标记
    V.markers.forEach((m, k) => {
      const i = nearest(m.f);
      if (i < 0 || !isFinite(main[i])) return;
      const x = X(f[i]), y = Y(main[i]);
      ctx.fillStyle = COLORS.mk[k % 4]; ctx.beginPath(); ctx.moveTo(x, y - 3); ctx.lineTo(x - 6, y - 13); ctx.lineTo(x + 6, y - 13); ctx.closePath(); ctx.fill();
      ctx.fillStyle = '#000'; ctx.font = `bold 9px ${L.cssVar('--mono')}`; ctx.textAlign = 'center'; ctx.fillText(`${k + 1}`, x, y - 6); ctx.textAlign = 'left';
      if (k === V.active) { ctx.strokeStyle = COLORS.mk[k % 4]; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(x + 0.5, G.y0); ctx.lineTo(x + 0.5, G.y1); ctx.stroke(); ctx.setLineDash([]); }
    });
    ctx.restore();
  }

  function line(ctx, f, arr, X, Y, color, dash) {
    ctx.beginPath(); let pen = false;
    for (let i = 0; i < arr.length; i++) {
      if (!isFinite(arr[i])) { pen = false; continue; }
      const x = X(f[i]), y = Y(arr[i]);
      if (pen) ctx.lineTo(x, y); else { ctx.moveTo(x, y); pen = true; }
    }
    ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.setLineDash(dash || []); ctx.stroke(); ctx.setLineDash([]);
  }

  function drawSmith(ctx, w, h) {
    const r = Math.min(w, h) / 2 - 16, cx = w / 2, cy = h / 2;
    const grid = L.cssVar('--grid'), muted = L.cssVar('--muted');
    const P = (g) => [cx + g[0] * r, cy - g[1] * r];
    ctx.save();
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, 2 * Math.PI); ctx.clip();
    ctx.strokeStyle = grid; ctx.lineWidth = 1;
    for (const R of [0.2, 0.5, 1, 2, 5]) { ctx.beginPath(); ctx.arc(cx + R / (1 + R) * r, cy, r / (1 + R), 0, 2 * Math.PI); ctx.stroke(); }
    for (const X of [0.2, 0.5, 1, 2, 5]) for (const s of [1, -1]) { ctx.beginPath(); ctx.arc(cx + r, cy - s * r / X, r / X, 0, 2 * Math.PI); ctx.stroke(); }
    ctx.beginPath(); ctx.moveTo(cx - r, cy); ctx.lineTo(cx + r, cy); ctx.stroke();
    ctx.restore();
    ctx.strokeStyle = L.cssVar('--border-strong') || grid; ctx.beginPath(); ctx.arc(cx, cy, r, 0, 2 * Math.PI); ctx.stroke();
    ctx.fillStyle = muted; ctx.font = `10px ${L.cssVar('--mono')}`; ctx.textAlign = 'center';
    for (const R of [0.2, 0.5, 1, 2, 5]) ctx.fillText(`${R}`, cx + (R - 1) / (R + 1) * r, cy - 3);
    ctx.textAlign = 'left';
    const tau = (V.view.delay || 0) * 1e-9;
    const pt = (i) => {
      const a = 2 * Math.PI * V.f[i] * tau, c = Math.cos(a), s = Math.sin(a);
      return [V.re[i] * c - V.im[i] * s, V.re[i] * s + V.im[i] * c];
    };
    if (V.mem && V.mem.f.length === V.f.length) {
      ctx.beginPath(); V.mem.re.forEach((re, i) => { const [x, y] = P([re, V.mem.im[i]]); if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
      ctx.strokeStyle = COLORS.mem; ctx.setLineDash([4, 3]); ctx.lineWidth = 1.4; ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.beginPath(); let pen = false;
    for (let i = 0; i < V.f.length; i++) {
      if (!isFinite(V.re[i])) { pen = false; continue; }
      const [x, y] = P(pt(i)); if (pen) ctx.lineTo(x, y); else { ctx.moveTo(x, y); pen = true; }
    }
    ctx.strokeStyle = COLORS.trace; ctx.lineWidth = 1.6; ctx.stroke();
    V.markers.forEach((m, k) => {
      const i = nearest(m.f); if (i < 0 || !isFinite(V.re[i])) return;
      const [x, y] = P(pt(i));
      ctx.fillStyle = COLORS.mk[k % 4]; ctx.beginPath(); ctx.arc(x, y, 4.5, 0, 2 * Math.PI); ctx.fill();
      ctx.fillStyle = L.cssVar('--ink'); ctx.font = `bold 10px ${L.cssVar('--mono')}`; ctx.fillText(`${k + 1}`, x + 6, y - 5);
    });
    V.geom = { smith: true, cx, cy, r, pt };
  }

  // ------------------------------------------------------------------
  // 标记
  // ------------------------------------------------------------------
  function nearest(fr) {
    const f = V.f; if (!f.length) return -1;
    if (f.length === 1) return 0;
    const i = Math.round((fr - f[0]) / (f[f.length - 1] - f[0]) * (f.length - 1));
    return Math.max(0, Math.min(f.length - 1, i));
  }

  function renderMarkers() {
    const tb = q('[data-vn-mk]');
    if (!V.markers.length || !V.f.length) { tb.innerHTML = ''; return; }
    const s11 = V.mode === 's11', vec = V.vector;
    const z0 = p().z0 || 50;
    const head = `<tr><th></th><th>频率</th><th>幅度</th>${vec ? '<th>相位</th>' : ''}${s11 ? `<th>驻波比</th><th>回波损耗</th>${vec ? '<th>阻抗</th><th>等效</th>' : ''}` : ''}</tr>`;
    const rows = V.markers.map((m, k) => {
      const i = nearest(m.f);
      const re = V.re[i], im = V.im[i], mag = Math.hypot(re, im);
      if (!isFinite(mag)) return '';
      const db = 20 * Math.log10(Math.max(mag, 1e-9));
      let cells = `<td>${MHz(V.f[i])} MHz</td><td>${db.toFixed(2)} dB</td>`;
      if (vec) cells += `<td>${(Math.atan2(im, re) * 180 / Math.PI).toFixed(1)}°</td>`;
      if (s11) {
        cells += `<td>${mag < 0.999 ? ((1 + mag) / (1 - mag)).toFixed(2) : '∞'}</td><td>${(-db).toFixed(2)} dB</td>`;
        if (vec) {
          const dr = (1 - re) ** 2 + im * im;
          const R = z0 * (1 - re * re - im * im) / dr, X = z0 * 2 * im / dr;
          const w = 2 * Math.PI * V.f[i];
          const eq = X >= 0 ? `L ${L.fmtSI(X / w, 'H', 3)}` : `C ${L.fmtSI(-1 / (w * X), 'F', 3)}`;
          cells += `<td>${R.toFixed(1)} ${X >= 0 ? '+' : '−'} j${Math.abs(X).toFixed(1)} Ω</td><td>${eq}</td>`;
        }
      }
      return `<tr class="${k === V.active ? 'active' : ''}" data-vn-mksel="${k}"><td><span class="vn-mkdot" style="background:${COLORS.mk[k % 4]}"></span>${k + 1}</td>${cells}</tr>`;
    }).join('');
    let extra = '';
    if (V.mode === 's21' && fmt() === 'logmag') {
      const db = values(V.re, V.im, V.f, 'logmag');
      let ip = -1; db.forEach((v, i) => { if (isFinite(v) && (ip < 0 || v > db[ip])) ip = i; });
      if (ip >= 0) {
        const thr = db[ip] - 3;
        let a = ip, b = ip;
        while (a > 0 && db[a] > thr) a--;
        while (b < db.length - 1 && db[b] > thr) b++;
        const okBw = db[a] <= thr && db[b] <= thr;
        const fa = V.f[a] + (V.f[a + 1] - V.f[a]) * (db[a] - thr) / ((db[a] - db[a + 1]) || 1);
        const fb = V.f[b - 1] + (V.f[b] - V.f[b - 1]) * (db[b - 1] - thr) / ((db[b - 1] - db[b]) || 1);
        extra = `<tr class="vn-sum"><td colspan="8">峰值 ${db[ip].toFixed(2)} dB @ ${MHz(V.f[ip])} MHz${okBw ? ` · −3 dB 带宽 ${L.fmtSI(fb - fa, 'Hz', 4)}（${MHz(fa)}–${MHz(fb)} MHz），中心 ${MHz((fa + fb) / 2)} MHz` : ''}</td></tr>`;
      }
    }
    tb.innerHTML = head + rows + extra;
  }

  function markerFromEvent(ev) {
    const cv = q('[data-vn-plot]');
    const rc = cv.getBoundingClientRect();
    const x = ev.clientX - rc.left, y = ev.clientY - rc.top;
    const g = V.geom; if (!g || !V.f.length) return null;
    if (g.smith) {
      let best = -1, bd = 1e9;
      for (let i = 0; i < V.f.length; i++) {
        const [gx, gy] = g.pt(i); const px = g.cx + gx * g.r, py = g.cy - gy * g.r;
        const d = (px - x) ** 2 + (py - y) ** 2; if (d < bd) { bd = d; best = i; }
      }
      return best >= 0 ? V.f[best] : null;
    }
    const { G } = g;
    const t = Math.max(0, Math.min(1, (x - G.x0) / (G.x1 - G.x0)));
    return V.f[0] + t * (V.f[V.f.length - 1] - V.f[0]);
  }

  function setActiveMarker(fr) {
    if (fr === null) return;
    if (!V.markers.length) { V.markers.push({ f: fr }); V.active = 0; } else V.markers[V.active].f = V.f[nearest(fr)];
    requestDraw();
  }

  function markerSearch(dir) {
    if (!V.f.length) return;
    const v = values(V.re, V.im, V.f, fmt() === 'smith' || fmt() === 'reim' ? 'logmag' : fmt());
    let best = -1; v.forEach((x, i) => { if (isFinite(x) && (best < 0 || (dir > 0 ? x > v[best] : x < v[best]))) best = i; });
    if (best >= 0) setActiveMarker(V.f[best]);
  }

  // ------------------------------------------------------------------
  // 操作
  // ------------------------------------------------------------------
  const online = () => L.isOnline('sdr');

  async function config(d) {
    try {
      const r = await L.post('/api/sdr/vna/config', d);
      V.st = r; render(); return r;
    } catch (e) { L.toast(e.message, 'error'); render(); return null; }
  }

  async function start(continuous, cal, btn) {
    const r = await L.run(btn, () => L.post('/api/sdr/vna/start', { continuous, cal }));
    if (r) { V.st = r; render(); }
  }

  async function load() {
    try {
      const r = await L.api('/api/sdr/vna', { timeout: 15000 });
      V.meta = r.meta; V.st = r; V.simDuts = r.sim_duts || null; V.simDut = r.sim_dut || null;
      V.vector = r.vector; V.mode = r.params.mode;
      render();
      await loadTrace();
    } catch (_) { /* 离线 */ }
  }

  function parseF(text) {
    const s = String(text || '').trim();
    if (/[GMkK]/.test(s)) return L.parseSI(s);
    const v = parseFloat(s); return isFinite(v) ? v * 1e6 : NaN;
  }

  async function quickSpan(k) {
    const m = V.meta; if (!m) return;
    const [a, b] = m.f_range;
    const spans = { 433: [400e6, 470e6], 915: [850e6, 980e6], 2450: [2.3e9, 2.6e9], 5500: [5.1e9, 5.9e9], full: [a, b] };
    let r = spans[k];
    if (k === 'center') {
      const c = parseF(prompt('中心频率（MHz）', MHz((p().start + p().stop) / 2)));
      const sp = parseF(prompt('跨度（MHz）', MHz(p().stop - p().start)));
      if (!isFinite(c) || !isFinite(sp) || sp <= 0) return;
      r = [c - sp / 2, c + sp / 2];
    }
    if (!r) return;
    const lo = Math.max(a, r[0]), hi = Math.min(b, r[1]);
    if (hi <= lo) { L.toast('超出当前调谐范围：在「接收机 → 设备信息 → 调谐范围」扩展到 70–6000 MHz', 'error'); return; }
    await config({ start: lo, stop: hi });
  }

  function download(fmtName) {
    const a = document.createElement('a');
    a.href = `/api/sdr/vna/export?fmt=${fmtName}`;
    a.download = '';
    document.body.appendChild(a); a.click(); a.remove();
  }

  function bind() {
    const el = V.el;
    el.addEventListener('click', async (e) => {
      const b = e.target.closest('[data-vn]');
      if (b) {
        const a = b.dataset.vn;
        if (a === 'match') {
          L.showView('calc');
          L.emit('open-smith', {source: 'vna', read: true, f: V.markers[V.active]?.f});
        } else if (a === 'single') start(false, null, b);
        else if (a === 'cont') start(true, null, b);
        else if (a === 'stop') { const r = await L.run(b, () => L.post('/api/sdr/vna/stop', {})); if (r) { V.st = r; render(); } }
        else if (a === 'cal-clear') { if (await L.confirm('清除当前测量方式的全部校准数据？', { title: '清除校准', ok: '清除' })) { const r = await L.run(b, () => L.post('/api/sdr/vna/cal/clear', { mode: p().mode })); if (r) { V.st = r; render(); loadTrace(); } } }
        else if (a === 'mk-add') { if (V.markers.length < 4) { V.markers.push({ f: V.f.length ? V.f[Math.floor(V.f.length / 2)] : 0 }); V.active = V.markers.length - 1; requestDraw(); } }
        else if (a === 'mk-clear') { V.markers = []; V.active = 0; requestDraw(); }
        else if (a === 'mk-max') markerSearch(1);
        else if (a === 'mk-min') markerSearch(-1);
        else if (a === 'mem') { if (V.f.length) { V.mem = { f: V.f.slice(), re: V.re.slice(), im: V.im.slice() }; requestDraw(); L.toast('已存为参考迹线（虚线）', 'ok'); } }
        else if (a === 'mem-clear') { V.mem = null; requestDraw(); }
        else if (a === 'exp-ts') download('touchstone');
        else if (a === 'exp-csv') download('csv');
        return;
      }
      const cd = e.target.closest('[data-vn-cal-do]');
      if (cd) { start(false, cd.dataset.vnCalDo, cd); return; }
      const cx = e.target.closest('[data-vn-cal-del]');
      if (cx) { const r = await L.run(cx, () => L.post('/api/sdr/vna/cal/clear', { mode: p().mode, name: cx.dataset.vnCalDel })); if (r) { V.st = r; render(); loadTrace(); } return; }
      const md = e.target.closest('[data-vn-mode] button');
      if (md) { await config({ mode: md.dataset.v }); loadTrace(); return; }
      const fm = e.target.closest('[data-vn-formats] button');
      if (fm) { V.view.format = fm.dataset.v; V.autoFmt = null; saveView(); renderFormats(); requestDraw(); return; }
      const ch = e.target.closest('[data-vn-chip="auto"]');
      if (ch) { V.view.auto = !V.view.auto; V.autoFmt = null; saveView(); renderFormats(); requestDraw(); return; }
      const sp = e.target.closest('[data-vn-span]');
      if (sp) { quickSpan(sp.dataset.vnSpan); return; }
      const ms = e.target.closest('[data-vn-mksel]');
      if (ms) { V.active = +ms.dataset.vnMksel; requestDraw(); }
    });
    el.addEventListener('change', async (e) => {
      const t = e.target;
      if (t.dataset.vnP) {
        const k = t.dataset.vnP;
        let v = t.value;
        if (k === 'start' || k === 'stop') { v = parseF(v); if (!isFinite(v)) { L.toast('频率格式不对（MHz，或带单位如 2.4G）', 'error'); render(); return; } }
        else if (k !== 'ref') v = +v;
        await config({ [k]: v });
        if (k === 'mode' || k === 'ref') loadTrace();
        return;
      }
      if (t.dataset.vnView) {
        const k = t.dataset.vnView;
        if (k === 'delay') V.view.delay = parseFloat(t.value) || 0;
        else { V.view[k] = +t.value; V.view.auto = false; }
        saveView(); renderFormats(); requestDraw(); return;
      }
      if (t.dataset.vnSim !== undefined) { V.simDut = t.value; config({ sim_dut: t.value }); }
    });
    el.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); e.target.blur(); } });
    const cv = q('[data-vn-plot]');
    cv.addEventListener('pointerdown', (ev) => { V.drag = true; cv.setPointerCapture(ev.pointerId); setActiveMarker(markerFromEvent(ev)); });
    cv.addEventListener('pointermove', (ev) => {
      if (V.drag) setActiveMarker(markerFromEvent(ev));
      const tip = q('[data-vn-tip]');
      const fr = markerFromEvent(ev);
      if (fr === null || !V.f.length) { tip.classList.add('hidden'); return; }
      const i = nearest(fr);
      const db = 20 * Math.log10(Math.max(Math.hypot(V.re[i], V.im[i]), 1e-9));
      tip.textContent = `${MHz(V.f[i])} MHz  ${isFinite(db) ? db.toFixed(2) + ' dB' : '—'}${V.vector && isFinite(V.re[i]) ? '  ' + (Math.atan2(V.im[i], V.re[i]) * 180 / Math.PI).toFixed(1) + '°' : ''}`;
      tip.classList.remove('hidden');
      const rc = cv.getBoundingClientRect();
      tip.style.left = `${Math.min(rc.width - 220, Math.max(4, ev.clientX - rc.left + 12))}px`;
    });
    const up = () => { V.drag = false; };
    cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up);
    cv.addEventListener('pointerleave', () => q('[data-vn-tip]').classList.add('hidden'));
    new ResizeObserver(() => requestDraw()).observe(q('.vn-plot'));
    L.on('theme', requestDraw);
  }

  window.SdrVna = {
    init(el) { V.el = el; el.innerHTML = template(); bind(); },
    show() { V.visible = true; if (!V.st || !V.meta) load(); else render(); requestDraw(); },
    hide() { V.visible = false; },
    reload: load,
    onEvent(name, data) {
      if (!V.el) return;
      if (name === 'vna_state') {
        const wasRun = V.st && V.st.running;
        V.st = data; V.vector = data.vector;
        if (V.visible) render();
        if (wasRun && !data.running) loadTrace();
      } else if (name === 'vna_points') onPoints(data);
      else if (name === 'device' && data.id === 'sdr') {
        if (data.state === 'online' && V.visible && !V.meta) load();
        if (V.visible) render();
      }
    },
  };
})();
