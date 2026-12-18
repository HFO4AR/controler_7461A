/* 信号源任意波：正弦叠加编辑器
   每个分量 = 频率（Hz 或谐波次数）+ 相对幅度（0~1）+ 相位（°）。
   - 频谱条：上下拖动条形改幅度，点选高亮对应行
   - 幅度 / 相位：滑块 + 旋钮式输入（滚轮、↑↓、拖动，见 knob.js）
   - 预览在浏览器里即时计算；停手约 250 ms 后由后端生成正式数据（含基频、提示） */
(() => {
  'use strict';
  const L = window.Lab;
  const COLORS = ['#f2c522', '#36b6e8', '#e8743b', '#5cc689', '#b67be8', '#e85d8f', '#4fd1c5', '#c9a227'];
  const MAX_SINES = 64;
  const POINTS = 4096;
  const MIN_PPC = 4;

  const TEMPLATES = [
    { label: '双音 1 kHz + 1.5 kHz', mode: 'hz', sines: [['1k', 1, 0], ['1.5k', 1, 0]] },
    { label: '三音互调 1 / 1.1 / 1.2 kHz', mode: 'hz', sines: [['1k', 1, 0], ['1.1k', 1, 0], ['1.2k', 1, 0]] },
    { label: '拍频 1 kHz + 1.05 kHz', mode: 'hz', sines: [['1k', 1, 0], ['1.05k', 1, 0]] },
    { label: '电网 50 Hz + 3/5/7 次谐波', mode: 'hz', sines: [['50', 1, 0], ['150', 0.15, 0], ['250', 0.1, 0], ['350', 0.05, 0]] },
    { label: '方波（前 7 个奇次谐波）', mode: 'harmonic', sines: [1, 3, 5, 7, 9, 11, 13].map((k) => [String(k), +(1 / k).toFixed(3), 0]) },
    { label: '三角波（前 5 个奇次谐波）', mode: 'harmonic', sines: [1, 3, 5, 7, 9].map((k, i) => [String(k), +(1 / k / k).toFixed(3), i % 2 ? 180 : 0]) },
    { label: '锯齿波（前 8 次谐波）', mode: 'harmonic', sines: [1, 2, 3, 4, 5, 6, 7, 8].map((k) => [String(k), +(1 / k).toFixed(3), 0]) },
    { label: '平顶正弦（基波 + 1/6 三次）', mode: 'harmonic', sines: [['1', 1, 0], ['3', 0.167, 0]] },
    { label: '尖顶正弦（基波 − 三次）', mode: 'harmonic', sines: [['1', 1, 0], ['3', 0.25, 180]] },
  ];

  const E = { box: null, host: null, sel: -1, timer: 0, seq: 0, local: null, drag: null };
  const cfg = () => E.host.cfg;

  function defaults(c) {
    if (!Array.isArray(c.sines) || !c.sines.length) c.sines = [{ f: '1k', a: '1', p: '0', on: true }, { f: '1.5k', a: '0.5', p: '0', on: true }];
    if (c.sineMode !== 'hz' && c.sineMode !== 'harmonic') c.sineMode = 'hz';
  }

  // ---------------------------------------------------------------- 计算
  function gcd(a, b) { while (b) [a, b] = [b, a % b]; return a; }

  // 与后端 arbwave.from_sines 相同的规则；返回 {samples, f0, mults, comps, error, note}
  function compute(points = 1024) {
    const c = cfg();
    const hz = c.sineMode === 'hz';
    const comps = [];
    for (const [i, s] of c.sines.entries()) {
      const f = hz ? L.parseSI(s.f) : parseFloat(s.f);
      const a = parseFloat(s.a), p = parseFloat(s.p) || 0;
      if (!(f > 0) || !isFinite(a)) return { error: `第 ${i + 1} 个分量的${!(f > 0) ? '频率' : '幅度'}无效`, bad: i };
      if (s.on !== false && a !== 0) comps.push({ i, f, a, p });
    }
    if (!comps.length) return { error: '没有启用的分量' };
    let f0 = null, mults;
    if (hz) {
      const ints = comps.map((x) => Math.round(x.f * 1000));
      const g = ints.reduce((acc, v) => gcd(acc, v), 0);
      f0 = g / 1000;
      mults = ints.map((v) => v / g);
    } else {
      mults = comps.map((x) => x.f);
    }
    const top = Math.max(...mults);
    if (top * MIN_PPC > POINTS) {
      return { error: hz ? `公共基频只有 ${L.fmtSI(f0, 'Hz', 4).trim()}，最高分量是它的 ${top} 倍，4096 点放不下。让频率比例简单些（如 1k 与 1.5k）`
        : `最高 ${top} 次谐波需要至少 ${top * MIN_PPC} 点`, f0, top };
    }
    const w = comps.map((x, k) => [2 * Math.PI * mults[k], x.a, x.p * Math.PI / 180]);
    const samples = new Array(points);
    for (let n = 0; n < points; n++) {
      const x = n / points;
      let v = 0;
      for (const [om, a, ph] of w) v += a * Math.sin(om * x + ph);
      samples[n] = v;
    }
    return { samples, f0, mults, comps, top };
  }

  // ---------------------------------------------------------------- 渲染
  function rowHtml(s, i) {
    const hz = cfg().sineMode === 'hz';
    const a = Math.min(1, Math.max(0, parseFloat(s.a) || 0));
    const p = parseFloat(s.p) || 0;
    return `
      <div class="sn-row ${s.on === false ? 'off' : ''} ${i === E.sel ? 'sel' : ''}" data-sn-i="${i}" style="--c:${COLORS[i % COLORS.length]}">
        <button type="button" class="sn-dot" data-sn-on title="${s.on === false ? '启用' : '静音'}这个分量" aria-label="启用 / 静音"></button>
        <div class="sn-f"><input type="text" data-sn-k="f" value="${L.esc(s.f)}" spellcheck="false" aria-label="频率"><span>${hz ? 'Hz' : '×'}</span></div>
        <div class="sn-ctl"><span>幅度</span><input type="range" min="0" max="1" step="0.001" value="${a}" data-sn-r="a" aria-label="幅度">
          <input type="text" data-sn-k="a" value="${L.esc(s.a)}" spellcheck="false" aria-label="幅度数值"></div>
        <div class="sn-ctl"><span>相位</span><input type="range" min="-180" max="180" step="1" value="${p}" data-sn-r="p" aria-label="相位">
          <input type="text" data-sn-k="p" value="${L.esc(s.p)}" spellcheck="false" aria-label="相位数值"><i>°</i></div>
        <span class="sn-vpp" data-sn-vpp></span>
        <button type="button" class="icon-btn icon-btn-sm" data-sn-del title="删除" aria-label="删除分量 ${i + 1}">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>`;
  }

  function render() {
    const c = cfg();
    E.box.innerHTML = `
      <div class="sn-head">
        <div class="seg" data-sn-mode><button type="button" data-v="hz" class="${c.sineMode === 'hz' ? 'active' : ''}">按频率（Hz）</button><button type="button" data-v="harmonic" class="${c.sineMode === 'harmonic' ? 'active' : ''}">按谐波次数</button></div>
        <select data-sn-tpl aria-label="模板"><option value="">模板…</option>${TEMPLATES.map((t, i) => `<option value="${i}">${L.esc(t.label)}</option>`).join('')}</select>
      </div>
      <div class="sn-spec"><canvas data-sn-spec></canvas></div>
      <div class="sn-rows" data-sn-rows>${c.sines.map(rowHtml).join('')}</div>
      <div class="btn-row sn-tools">
        <button type="button" class="btn btn-sm" data-sn="add">+ 添加分量</button>
        <button type="button" class="btn btn-ghost btn-sm" data-sn="equal">全部等幅</button>
        <button type="button" class="btn btn-ghost btn-sm" data-sn="zero">相位清零</button>
        <button type="button" class="btn btn-ghost btn-sm" data-sn="spread" title="按 Schroeder 公式设置相位，降低多音叠加的峰值因数">降低峰值</button>
      </div>
      <p class="hint sn-info" data-sn-info></p>
      <p class="hint" style="margin:0 0 6px">${c.sineMode === 'hz'
    ? '按实际频率填写；自动取各频率的公共基频作为任意波的重复频率并填入右侧「频率」，输出里每个分量就是填写的频率。'
    : '按基波的倍数填写（整数倍首尾才连续）；右侧「频率」是基波频率。'}
        幅度是相对值，总峰峰值由右侧「幅度」决定。点进输入框后滚轮 / ↑↓ 调光标那一位，拖动频谱条直接改幅度。</p>`;
    new ResizeObserver(() => drawSpec()).observe(E.box.querySelector('.sn-spec'));
    update(false);
  }

  function rowEl(i) { return E.box.querySelector(`[data-sn-i="${i}"]`); }

  // 数值变化后的轻量刷新：不重建输入框（保持焦点与光标）
  function update(remote = true) {
    E.local = compute(1024);
    const info = E.box.querySelector('[data-sn-info]');
    E.box.querySelectorAll('.sn-row').forEach((r) => r.classList.remove('bad'));
    if (E.local.error) {
      info.innerHTML = `<span class="warn-text">${L.esc(E.local.error)}</span>`;
      if (E.local.bad !== undefined && rowEl(E.local.bad)) rowEl(E.local.bad).classList.add('bad');
    } else {
      const { f0, top, comps } = E.local;
      const ppc = POINTS / top;
      info.innerHTML = `${comps.length} 个分量 · ${f0 !== null ? `基频 <b>${L.fmtSI(f0, 'Hz', 6)}</b> · 最高为基频的 ${top} 倍` : `最高 ${top} 次谐波`}`
        + ` · 峰值因数 ${crest(E.local.samples).toFixed(2)}`
        + (ppc < 16 ? ` · <span class="warn-text">最高分量每周期只有 ${Math.floor(ppc)} 点</span>` : '');
    }
    updateVpp();
    drawSpec();
    if (E.host.onPreview) E.host.onPreview(E.local.error ? null : E.local.samples);
    if (remote) schedule();
  }

  function crest(s) {
    let pk = 0, sq = 0;
    for (const v of s) { pk = Math.max(pk, Math.abs(v)); sq += v * v; }
    return sq ? pk / Math.sqrt(sq / s.length) : 0;
  }

  // 每个分量在输出端的大致峰峰值：总 Vpp ÷ 叠加波形的峰峰跨度 × 2a
  function updateVpp() {
    const vpp = L.parseSI(E.host.cfg.amp);
    const s = E.local && E.local.samples;
    let k = NaN;
    if (s && isFinite(vpp)) { const span = Math.max(...s) - Math.min(...s); if (span > 0) k = vpp / span; }
    cfg().sines.forEach((sn, i) => {
      const el = rowEl(i) && rowEl(i).querySelector('[data-sn-vpp]');
      if (!el) return;
      const a = parseFloat(sn.a);
      el.textContent = isFinite(k) && sn.on !== false && isFinite(a) ? `≈ ${L.fmtSI(2 * a * k, 'Vpp', 3)}` : '';
    });
  }

  // ---------------------------------------------------------------- 频谱条
  function specLayout(w) {
    const c = cfg();
    const hz = c.sineMode === 'hz';
    const fs = c.sines.map((s) => (hz ? L.parseSI(s.f) : parseFloat(s.f)));
    const fmax = Math.max(...fs.filter((f) => f > 0), 1e-12);
    return fs.map((f) => (f > 0 ? 18 + (f / fmax) * (w - 36) : null));
  }

  function drawSpec() {
    const cv = E.box && E.box.querySelector('[data-sn-spec]');
    if (!cv || !cv.offsetWidth) return;
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const top = 10, bot = h - 16;
    ctx.strokeStyle = L.cssVar('--grid'); ctx.lineWidth = 1;
    ctx.beginPath();
    for (const fr of [0, 0.5, 1]) { const y = Math.round(bot - fr * (bot - top)) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y); }
    ctx.stroke();
    const xs = specLayout(w);
    const hz = cfg().sineMode === 'hz';
    ctx.font = `10px ${L.cssVar('--mono')}`; ctx.textAlign = 'center';
    cfg().sines.forEach((s, i) => {
      const x = xs[i];
      if (x === null) return;
      const a = Math.min(1, Math.max(0, parseFloat(s.a) || 0));
      const col = COLORS[i % COLORS.length];
      const y = bot - a * (bot - top);
      ctx.globalAlpha = s.on === false ? 0.3 : 1;
      ctx.fillStyle = col;
      ctx.fillRect(Math.round(x) - (i === E.sel ? 4 : 3), y, i === E.sel ? 8 : 6, bot - y);
      ctx.beginPath(); ctx.arc(x, y, i === E.sel ? 5 : 4, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = L.cssVar('--muted');
      ctx.fillText(hz ? L.fmtSI(L.parseSI(s.f), '', 3).trim() : `${s.f}×`, x, h - 4);
      ctx.globalAlpha = 1;
    });
    ctx.textAlign = 'left';
  }

  function bindSpec() {
    E.box.addEventListener('pointerdown', (e) => {
      const cv = e.target.closest('[data-sn-spec]');
      if (!cv) return;
      const rect = cv.getBoundingClientRect();
      const xs = specLayout(rect.width);
      let best = -1, bd = 16;
      xs.forEach((x, i) => { if (x !== null && Math.abs(x - (e.clientX - rect.left)) < bd) { bd = Math.abs(x - (e.clientX - rect.left)); best = i; } });
      if (best < 0) return;
      select(best);
      E.drag = { i: best, rect };
      cv.setPointerCapture(e.pointerId);
      dragTo(e);
    });
    E.box.addEventListener('pointermove', (e) => { if (E.drag) dragTo(e); });
    const end = () => { if (E.drag) { E.drag = null; schedule(0); } };
    E.box.addEventListener('pointerup', end);
    E.box.addEventListener('pointercancel', end);
  }

  function dragTo(e) {
    const { i, rect } = E.drag;
    const top = 10, bot = rect.height - 16;
    let a = (bot - (e.clientY - rect.top)) / (bot - top);
    a = Math.round(Math.min(1, Math.max(0, a)) * 100) / 100;
    setField(i, 'a', String(a), true);
  }

  function select(i) {
    E.sel = i;
    E.box.querySelectorAll('.sn-row').forEach((r) => r.classList.toggle('sel', +r.dataset.snI === i));
    drawSpec();
  }

  // ---------------------------------------------------------------- 编辑
  function setField(i, k, v, syncInput) {
    const s = cfg().sines[i];
    if (!s) return;
    s[k] = v;
    const row = rowEl(i);
    if (row) {
      if (syncInput) { const inp = row.querySelector(`[data-sn-k="${k}"]`); if (inp && document.activeElement !== inp) inp.value = v; }
      const rg = row.querySelector(`[data-sn-r="${k}"]`);
      const x = parseFloat(v);
      if (rg && isFinite(x)) rg.value = k === 'a' ? Math.min(1, Math.max(0, x)) : x;
    }
    E.host.save();
    update();
  }

  function setAll(fn) { cfg().sines.forEach(fn); E.host.save(); render(); schedule(); }

  function schurPhase() {
    // Schroeder 相位：φk = −π k(k−1)/N（按分量顺序），等幅多音的峰值因数接近 √2
    const n = cfg().sines.length;
    setAll((s, k) => { s.p = String(Math.round(((-180 * k * (k + 1) / n) % 360 + 540) % 360 - 180)); });
  }

  function bind() {
    E.box.addEventListener('click', (e) => {
      const mb = e.target.closest('[data-sn-mode] button');
      if (mb) {
        if (cfg().sineMode === mb.dataset.v) return;
        const toHz = mb.dataset.v === 'hz';
        // 切换模式时按当前基频换算，波形不变
        const base = L.parseSI(E.host.cfg.freq) || 1000;
        const f0 = E.local && E.local.f0;
        cfg().sines.forEach((s) => {
          if (toHz) s.f = L.fmtSI((parseFloat(s.f) || 1) * base, '', 6).trim();
          else s.f = String(+((L.parseSI(s.f) || 0) / (f0 || base)).toFixed(4));
        });
        cfg().sineMode = mb.dataset.v;
        E.host.save(); render(); schedule(0);
        return;
      }
      const row = e.target.closest('[data-sn-i]');
      const i = row ? +row.dataset.snI : -1;
      if (e.target.closest('[data-sn-on]')) { const s = cfg().sines[i]; s.on = s.on === false; row.classList.toggle('off', !s.on); E.host.save(); update(); return; }
      if (e.target.closest('[data-sn-del]')) {
        if (cfg().sines.length <= 1) { L.toast('至少保留一个分量', 'info'); return; }
        cfg().sines.splice(i, 1); E.sel = -1; E.host.save(); render(); schedule(); return;
      }
      if (row) { select(i); return; }
      const b = e.target.closest('[data-sn]');
      if (!b) return;
      const c = cfg();
      if (b.dataset.sn === 'add') {
        if (c.sines.length >= MAX_SINES) { L.toast(`最多 ${MAX_SINES} 个分量`, 'info'); return; }
        const last = c.sines[c.sines.length - 1];
        const hz = c.sineMode === 'hz';
        const lf = hz ? L.parseSI(last.f) : parseFloat(last.f);
        const step = hz ? (E.local && E.local.f0) || lf : 1;
        const nf = isFinite(lf) ? lf + step : (hz ? 1000 : 1);
        c.sines.push({ f: hz ? L.fmtSI(nf, '', 6).trim() : String(+nf.toFixed(4)), a: '0.5', p: '0', on: true });
        E.sel = c.sines.length - 1;
        E.host.save(); render(); schedule();
        const f = rowEl(E.sel).querySelector('[data-sn-k="f"]'); f.focus(); f.select();
      } else if (b.dataset.sn === 'equal') setAll((s) => { s.a = '1'; });
      else if (b.dataset.sn === 'zero') setAll((s) => { s.p = '0'; });
      else if (b.dataset.sn === 'spread') schurPhase();
    });
    E.box.addEventListener('input', (e) => {
      const t = e.target;
      const row = t.closest('[data-sn-i]');
      if (!row) return;
      const i = +row.dataset.snI;
      if (t.dataset.snK) setField(i, t.dataset.snK, t.value, false);
      else if (t.dataset.snR) {
        const v = t.dataset.snR === 'a' ? String(+(+t.value).toFixed(3)) : String(Math.round(+t.value));
        setField(i, t.dataset.snR, v, true);
      }
    });
    E.box.addEventListener('focusin', (e) => { const row = e.target.closest('[data-sn-i]'); if (row) select(+row.dataset.snI); });
    E.box.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.snTpl !== undefined && t.value !== '') {
        const tp = TEMPLATES[+t.value];
        cfg().sineMode = tp.mode;
        cfg().sines = tp.sines.map(([f, a, p]) => ({ f: String(f), a: String(a), p: String(p), on: true }));
        E.sel = -1; E.host.save(); render(); schedule(0);
      }
    });
    E.box.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing && e.target.dataset.snK) { e.preventDefault(); schedule(0); }
    });
    bindSpec();
    if (window.Knob) {
      window.Knob.attach(E.box, '[data-sn-k]', {
        config: (inp) => ({ a: { min: 0, max: 1 }, p: { min: -180, max: 180, wrap: true }, f: { min: cfg().sineMode === 'hz' ? 0.001 : 0.01 } })[inp.dataset.snK],
      });
    }
  }

  // ---------------------------------------------------------------- 后端生成
  function schedule(ms = 250) {
    clearTimeout(E.timer);
    E.timer = setTimeout(generate, ms);
  }

  async function generate() {
    const c = cfg();
    const local = compute(16);
    if (local.error) return null;
    const hz = c.sineMode === 'hz';
    const sines = c.sines.filter((s) => s.on !== false).map((s) => ({ freq: hz ? L.parseSI(s.f) : parseFloat(s.f), amp: parseFloat(s.a), phase: parseFloat(s.p) || 0 }));
    const seq = ++E.seq;
    try {
      const r = await L.post('/api/awg/arb/generate', { sines, mode: c.sineMode, points: POINTS });
      if (seq !== E.seq) return null;          // 已有更新的请求
      r.source = `正弦叠加 ${sines.length} 个分量`;
      E.host.onResult(r);
      if (r.note) { const info = E.box.querySelector('[data-sn-info]'); if (info) info.innerHTML += ` · <span class="warn-text">${L.esc(r.note)}</span>`; }
      return r;
    } catch (err) {
      if (seq !== E.seq) return null;
      const info = E.box.querySelector('[data-sn-info]');
      if (info) info.innerHTML = `<span class="warn-text">${L.esc(err.message)}</span>`;
      return null;
    }
  }

  function mount(box, host) {
    E.host = host; E.sel = -1;
    defaults(host.cfg);
    const first = E.box !== box;
    E.box = box;
    render();
    if (first) bind();          // 同一个容器只绑定一次事件（切换来源时容器内容会被替换）
    schedule(0);
  }

  window.AwgSines = { mount, generate: () => { clearTimeout(E.timer); return generate(); }, ampChanged: () => { if (E.box && E.box.isConnected) updateVpp(); }, redraw: () => drawSpec() };
})();
