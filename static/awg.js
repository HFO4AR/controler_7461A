/* 信号源页：普源 RIGOL DG1022U */
(() => {
  'use strict';
  const L = window.Lab;
  const COLORS = { 1: '#f2c522', 2: '#36b6e8' };
  const FUNC_ICON = {
    SIN: 'M1 7c2.5-8 5-8 7.5 0s5 8 7.5 0 3-5 4.5-4',
    SQU: 'M1 11V3h5v8h5V3h5v8h4',
    RAMP: 'M1 11l5-8 5 8 5-8 4 6',
    PULS: 'M1 11h3V3h3v8h6V3h3v8h4',
    NOIS: 'M1 7l2-3 1 6 2-8 1 7 2-4 2 5 1-6 2 4 1-2 2 3 2-2',
    DC: 'M1 5h20',
    USER: 'M1 9c2 0 3-6 5-6s2 8 4 8 2-5 4-5 2 3 3 3 2-2 4-2',
  };
  const S = { el: null, meta: null, settings: null, visible: false, form: { 1: {}, 2: {} } };
  const q = (sel) => S.el.querySelector(sel);
  const qa = (sel) => S.el.querySelectorAll(sel);
  const online = () => L.isOnline('awg');
  const busyTask = () => (L.device('awg') || {}).busy;

  // ------------------------------------------------------------------
  function chCard(n) {
    return `
      <section class="card ag-ch" data-agch="${n}" style="--chip:${COLORS[n]}">
        <div class="ag-ch-head">
          <span class="ag-ch-name">CH${n}</span>
          <span class="hint-inline" data-ag-sum></span>
          <button type="button" class="btn ag-out" data-ag="out">OFF</button>
        </div>
        <div class="ag-funcs" data-ag-funcs></div>
        <div class="ag-preview"><canvas data-ag-preview></canvas></div>
        <div class="ag-readout" data-ag-readout></div>
        <div class="ag-form">
          <div class="form-row"><label>频率</label><div class="num-input"><input type="text" data-f="freq" placeholder="例如 1k、2.5M（Hz）"></div></div>
          <div class="form-row"><label>幅度</label><div class="num-input"><input type="text" data-f="amp" placeholder="Vpp，例如 2 或 500m"></div></div>
          <div class="form-row"><label>偏置</label><div class="num-input"><input type="text" data-f="offset" placeholder="V"></div></div>
          <div class="form-row"><label>相位</label><div class="num-input"><input type="text" data-f="phase" placeholder="°">
            <div class="knob-chips">${[0, 90, 180, -90].map((v) => `<button type="button" data-ag-quick="phase:${v}">${v}°</button>`).join('')}</div></div></div>
          <div class="form-row" data-only="SQU,PULS"><label>占空比</label><div class="num-input"><input type="text" data-f="duty" placeholder="%（20~80）">
            <div class="knob-chips">${[25, 50, 75].map((v) => `<button type="button" data-ag-quick="duty:${v}">${v}%</button>`).join('')}</div></div></div>
          <div class="form-row" data-only="RAMP"><label>对称度</label><div class="num-input"><input type="text" data-f="symmetry" placeholder="%（0~100）"></div></div>
          <div class="form-row"><label>负载</label>
            <div class="seg" style="display:flex" data-ag-load><button type="button" data-v="INF" style="flex:1">高阻</button><button type="button" data-v="50" style="flex:1">50 Ω</button></div></div>
          <div class="btn-row" style="margin-top:4px">
            <button type="button" class="btn btn-primary" data-ag="apply">应用</button>
            <button type="button" class="btn btn-ghost" data-ag="revert">还原</button>
            <span class="dirty-tag hidden" data-ag-dirty>有未应用的修改</span>
            <label class="switch-row knob-live" title="滚轮 / ↑↓ / 拖动调整后约 0.35 秒自动发送到仪器"><input type="checkbox" class="switch" data-ag-live> 旋钮即时生效</label>
          </div>
        </div>
      </section>`;
  }

  function template() {
    return `
    <div class="dev-page">
      ${L.deviceBar('awg', { actions: '<button type="button" class="btn btn-ghost btn-sm" data-ag="refresh">回读设置</button>' })}
      <div data-ag-cover class="offline-cover hidden"></div>
      <div class="dev-layout">
        <div class="dev-main">
          <div class="ag-channels">${chCard(1)}${chCard(2)}</div>
          <section class="card" data-arb-card></section>
          <p class="hint" style="margin:0">频率、幅度可带单位前缀（k、M、m、u）。点进输入框后，<b>滚轮</b>或 <kbd>↑</kbd><kbd>↓</kbd> 调光标左边那一位（<kbd>Shift</kbd> 十倍），
            也可以按住输入框左右拖动；打开「旋钮即时生效」时停手即发送，否则按 <kbd>Enter</kbd> 或「应用」。界面显示仪器回读值。
            DG1022U 的 CH2 频率与幅度范围小于 CH1，超出时以仪器实际接受值为准。</p>
        </div>
        <aside class="dev-side">
          <section class="card">
            <div class="card-head"><h2>扫频（CH1）</h2><label class="switch-row" style="margin:0"><input type="checkbox" class="switch" data-sw="on"> 开启</label></div>
            <div class="form-row wide"><label>起始</label><input type="text" data-sw="start" placeholder="Hz"></div>
            <div class="form-row wide"><label>终止</label><input type="text" data-sw="stop" placeholder="Hz"></div>
            <div class="form-row wide"><label>扫描时间</label><input type="text" data-sw="time" placeholder="s"></div>
            <div class="form-row wide"><label>方式</label><div class="seg" style="display:flex" data-sw-spacing><button type="button" data-v="LIN" style="flex:1">线性</button><button type="button" data-v="LOG" style="flex:1">对数</button></div></div>
            <div class="btn-row"><button type="button" class="btn btn-sm" data-ag="sweep-apply">应用扫频参数</button></div>
            <p class="hint">信号源自身的连续扫频；需要逐点测量时请用「联合测量 → 波特图」。</p>
          </section>
          <section class="card">
            <div class="card-head"><h2>脉冲串（CH1）</h2><label class="switch-row" style="margin:0"><input type="checkbox" class="switch" data-bu="on"> 开启</label></div>
            <div class="form-row wide"><label>周期数</label><input type="number" min="1" max="50000" data-bu="ncycles"></div>
            <div class="form-row wide"><label>重复周期</label><input type="text" data-bu="period" placeholder="s，例如 10m"></div>
            <div class="btn-row"><button type="button" class="btn btn-sm" data-ag="burst-apply">应用</button><button type="button" class="btn btn-ghost btn-sm" data-ag="trigger">手动触发</button></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>操作</h2></div>
            <div class="btn-row" style="margin-top:0">
              <button type="button" class="btn btn-sm" data-ag="align" title="两个通道相位对齐 (PHAS:ALIGN)">相位对齐</button>
              <button type="button" class="btn btn-sm" data-ag="local" title="解除面板锁定">返回面板</button>
              <button type="button" class="btn btn-danger btn-sm" data-ag="alloff">关闭全部输出</button>
            </div>
            <p class="hint">「关闭全部输出」在联合测量运行时也可使用。</p>
          </section>
        </aside>
      </div>
    </div>`;
  }

  // ------------------------------------------------------------------
  function mount(el) {
    S.el = el;
    el.innerHTML = template();
    L.updateDeviceBars();
    L.api('/api/awg/meta').then((m) => {
      S.meta = m;
      qa('[data-ag-funcs]').forEach((box) => {
        box.innerHTML = m.funcs.map((f) => `<button type="button" class="ag-func" data-func="${f.code}" title="${L.esc(f.label)}">
          <svg viewBox="0 0 22 14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${FUNC_ICON[f.code] || ''}"/></svg>${L.esc(f.label)}</button>`).join('');
      });
      render();
    }).catch(() => {});
    bind();
    bindKnobs();
    L.on('theme', () => drawPreviews());
    const ro = new ResizeObserver(() => { if (S.visible) drawPreviews(); });
    qa('.ag-preview').forEach((p) => ro.observe(p));
    if (window.AwgArb) {
      window.AwgArb.init({ el, online, visible: () => S.visible,
        onSettings: (st) => { S.settings = st; render(); }, redrawChannels: () => drawPreviews() });
    }
  }


  function show() {
    S.visible = true;
    renderCover();
    if (online() && !S.settings) load(false);
    render();
    if (window.AwgArb) { window.AwgArb.refresh(); window.AwgArb.draw(); }
  }

  function hide() { S.visible = false; }

  function onEvent(ev, data) {
    if (ev === 'awg_settings') { S.settings = data; render(); }
    else if (ev === 'device' && data.id === 'awg') {
      renderCover();
      if (data.state === 'online' && !S.settings && S.visible) load(false);
    } else if (ev === 'devices') {
      renderCover();
      if (online() && !S.settings && S.visible) load(false);
    }
  }

  async function load(refresh) {
    try {
      const d = await L.api('/api/awg/settings' + (refresh ? '?refresh=1' : ''), { timeout: 20000 });
      S.settings = d.settings;
      S.form = { 1: {}, 2: {} };
      render();
      if (refresh) L.toast('已回读信号源设置', 'ok');
    } catch (e) { if (refresh) L.toast(e.message, 'error'); }
  }

  // ------------------------------------------------------------------
  function chState(n) {
    const cur = (S.settings && S.settings.channels[n]) || null;
    return cur ? { ...cur, ...S.form[n] } : null;
  }

  function render() {
    if (!S.el) return;
    const dis = !online() || !S.settings || !!busyTask();
    for (const n of [1, 2]) {
      const card = q(`[data-agch="${n}"]`);
      const cur = S.settings && S.settings.channels[n];
      const st = chState(n);
      card.querySelectorAll('button, input').forEach((el) => { el.disabled = dis && el.dataset.ag !== 'alloff'; });
      const out = card.querySelector('[data-ag="out"]');
      out.textContent = cur && cur.output ? 'ON' : 'OFF';
      out.classList.toggle('on', !!(cur && cur.output));
      card.querySelectorAll('.ag-func').forEach((b) => b.classList.toggle('active', !!st && b.dataset.func === st.func));
      card.querySelectorAll('[data-ag-load] button').forEach((b) => b.classList.toggle('active', !!st && b.dataset.v === st.load));
      card.querySelectorAll('[data-only]').forEach((row) => row.classList.toggle('hidden', !st || !row.dataset.only.split(',').includes(st.func)));
      const fmt = {
        freq: (v) => L.fmtSI(v, '', 7).trim(), amp: (v) => L.fmtSI(v, '', 4).trim(), offset: (v) => L.fmtSI(v, '', 4).trim(),
        phase: (v) => (v === null || v === undefined ? '' : String(+v.toFixed(2))), duty: (v) => (v == null ? '' : String(+(+v).toFixed(2))), symmetry: (v) => (v == null ? '' : String(+(+v).toFixed(2))),
      };
      card.querySelectorAll('[data-f]').forEach((inp) => {
        const k = inp.dataset.f;
        if (document.activeElement === inp) return;
        if (k in S.form[n]) return;
        inp.value = cur && cur[k] !== null && cur[k] !== undefined ? fmt[k](cur[k]) : '';
        inp.classList.remove('dirty');
      });
      card.querySelector('[data-ag-dirty]').classList.toggle('hidden', !Object.keys(S.form[n]).length);
      const fl = S.meta && cur ? (S.meta.funcs.find((f) => f.code === cur.func) || {}).label : '';
      card.querySelector('[data-ag-sum]').textContent = cur ? `${fl} · ${L.fmtSI(cur.freq, 'Hz', 6)} · ${L.fmtSI(cur.amp, 'Vpp', 4)}` : '';
      card.querySelector('[data-ag-readout]').innerHTML = cur ? `
        <div><span>频率</span><b>${L.fmtSI(cur.freq, 'Hz', 7)}</b></div>
        <div><span>幅度</span><b>${L.fmtSI(cur.amp, cur.unit === 'VRMS' ? 'Vrms' : 'Vpp', 4)}</b></div>
        <div><span>偏置</span><b>${L.fmtSI(cur.offset, 'V', 4)}</b></div>` : '<div><span>—</span><b>未连接</b></div>';
    }
    const sw = S.settings && S.settings.sweep;
    const bu = S.settings && S.settings.burst;
    qa('.dev-side input, .dev-side button').forEach((el) => { el.disabled = dis && el.dataset.ag !== 'alloff'; });
    if (sw) {
      q('[data-sw="on"]').checked = sw.on;
      setIdle(q('[data-sw="start"]'), L.fmtSI(sw.start, '', 6).trim());
      setIdle(q('[data-sw="stop"]'), L.fmtSI(sw.stop, '', 6).trim());
      setIdle(q('[data-sw="time"]'), L.fmtSI(sw.time, '', 4).trim());
      qa('[data-sw-spacing] button').forEach((b) => b.classList.toggle('active', b.dataset.v === sw.spacing));
    }
    if (bu) {
      q('[data-bu="on"]').checked = bu.on;
      setIdle(q('[data-bu="ncycles"]'), String(bu.ncycles));
      setIdle(q('[data-bu="period"]'), L.fmtSI(bu.period, '', 4).trim());
    }
    drawPreviews();
  }

  function setIdle(inp, v) { if (inp && document.activeElement !== inp) inp.value = v; }

  function renderCover() {
    if (!S.el) return;
    const dev = L.device('awg');
    const cov = q('[data-ag-cover]');
    const bt = busyTask();
    if (online() && !bt) { cov.classList.add('hidden'); render(); return; }
    cov.classList.remove('hidden');
    if (bt) {
      cov.innerHTML = `<strong>联合测量「${L.esc(bt)}」正在使用信号源</strong><p>任务结束后恢复手动控制；需要紧急关闭输出可用右侧「关闭全部输出」。</p>`;
    } else {
      cov.innerHTML = `
        <strong>${dev && dev.state === 'connecting' ? '正在连接信号源…' : 'DG1022U 未连接'}</strong>
        <p>${L.esc(dev ? dev.message : '')}</p>
        <p>DG1022U 只有 USB 接口：用 USB 线连接后面板 USB Device 口。设备暂时不在手边时，可在「连接设置」中切换到模拟器体验界面与联合测量。</p>
        <div class="btn-row"><button type="button" class="btn btn-primary" data-devact="toggle" data-dev="awg">连接</button>
        <button type="button" class="btn btn-ghost" data-devact="config" data-dev="awg">连接设置</button></div>`;
    }
    render();
  }

  // ------------------------------------------------------------------
  // 波形预览（按表单当前值，显示 2 个周期）
  // ------------------------------------------------------------------
  function shape(func, x, duty, sym) {
    if (func === 'SIN') return Math.sin(2 * Math.PI * x);
    if (func === 'SQU' || func === 'PULS') return x < duty / 100 ? 1 : -1;
    if (func === 'RAMP') { const s = Math.min(Math.max(sym / 100, 1e-6), 1 - 1e-6); return x < s ? -1 + 2 * x / s : 1 - 2 * (x - s) / (1 - s); }
    if (func === 'USER') { const u = (x - 0.5) * 12 * Math.PI; return u ? Math.sin(u) / u : 1; }
    if (func === 'NOIS') return (Math.random() * 2 - 1) * 0.8;
    return 0;
  }

  function drawPreviews() {
    if (!S.el || !S.visible) return;
    for (const n of [1, 2]) {
      const cv = q(`[data-agch="${n}"] [data-ag-preview]`);
      const { ctx, w, h } = L.fitCanvas(cv);
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = L.cssVar('--grid');
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let i = 1; i < 8; i++) { const x = Math.round(i * w / 8) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, h); }
      for (let j = 1; j < 4; j++) { const y = Math.round(j * h / 4) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y); }
      ctx.stroke();
      const st = chState(n);
      if (!st) continue;
      const amp = Math.max(1e-9, Math.abs(parseFloat(st.amp) || 0));
      const off = parseFloat(st.offset) || 0;
      const range = Math.max(amp / 2 + Math.abs(off), 1e-9) * 1.5;
      const yOf = (v) => h / 2 - v / range * (h / 2);
      ctx.strokeStyle = L.cssVar('--axis');
      ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(0, yOf(0)); ctx.lineTo(w, yOf(0)); ctx.stroke();
      ctx.setLineDash([]);
      const cur = S.settings.channels[n];
      ctx.strokeStyle = COLORS[n];
      ctx.globalAlpha = cur.output ? 1 : 0.45;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      const duty = parseFloat(st.duty) || 50, sym = parseFloat(st.symmetry) || 50, ph = (parseFloat(st.phase) || 0) / 360;
      for (let i = 0; i <= w; i++) {
        const x = ((i / w) * 2 + ph) % 1;
        const arbPrev = st.func === 'USER' && window.AwgArb ? window.AwgArb.currentPreview(n) : null;
        let u;
        if (arbPrev) {           // 已下载的任意波
          const pos = ((x + 1) % 1) * arbPrev.length, k = Math.floor(pos) % arbPrev.length;
          u = arbPrev[k] + (arbPrev[(k + 1) % arbPrev.length] - arbPrev[k]) * (pos - Math.floor(pos));
        } else u = shape(st.func, (x + 1) % 1, duty, sym);
        const v = st.func === 'DC' ? off : off + amp / 2 * u;
        const y = yOf(v);
        if (i === 0) ctx.moveTo(i, y); else ctx.lineTo(i, y);
      }
      ctx.stroke();
      ctx.globalAlpha = 1;
      ctx.fillStyle = L.cssVar('--muted');
      ctx.font = `11px ${L.cssVar('--mono')}`;
      ctx.textBaseline = 'top';
      ctx.fillText(cur.output ? '输出中' : '输出关闭（预览）', 8, 6);
      ctx.textAlign = 'right';
      ctx.fillText(`${L.fmtSI(parseFloat(st.freq), 'Hz', 5)} · ${st.func}`, w - 8, 6);
      ctx.textAlign = 'left';
    }
  }

  // ------------------------------------------------------------------
  async function setChannel(n, body, btn, okMsg) {
    const r = await L.run(btn, () => L.post(`/api/awg/channel/${n}`, body, { timeout: 20000 }), okMsg);
    if (r) {
      S.settings = r.settings;
      for (const k of Object.keys(body)) delete S.form[n][k];
      render();
    }
    return r;
  }

  function collect(n) {
    const out = {};
    for (const [k, v] of Object.entries(S.form[n])) {
      if (k === 'func' || k === 'load') { out[k] = v; continue; }
      const x = L.parseSI(v);
      if (!isFinite(x)) {
        const inp = q(`[data-agch="${n}"] [data-f="${k}"]`);
        if (inp) { inp.classList.add('invalid'); inp.focus(); setTimeout(() => inp.classList.remove('invalid'), 1500); }
        throw new Error(`CH${n} ${({ freq: '频率', amp: '幅度', offset: '偏置', phase: '相位', duty: '占空比', symmetry: '对称度' })[k] || k} 不是有效数字`);
      }
      out[k] = x;
    }
    return out;
  }

  function applyCh(n, btn, quiet = false) {
    let body;
    try { body = collect(n); } catch (e) { L.toast(e.message, 'error'); return null; }
    if (!Object.keys(body).length) { if (!quiet) L.toast('没有修改', 'info'); return null; }
    return setChannel(n, body, btn, quiet ? undefined : `CH${n} 已更新`).then((r) => {
      if (r) q(`[data-agch="${n}"]`).querySelectorAll('[data-f]').forEach((inp) => { if (!(inp.dataset.f in S.form[n])) inp.classList.remove('dirty'); });
      return r;
    });
  }

  // 旋钮式输入：范围按 DG1022U 的限制（幅度上限由仪器再按负载 / 通道检查）
  const KNOB_RANGE = {
    freq: { min: 1e-6, max: 20e6 }, amp: { min: 0.001, max: 20 }, offset: { min: -10, max: 10 },
    phase: { min: -180, max: 180, wrap: true }, duty: { min: 20, max: 80 }, symmetry: { min: 0, max: 100 },
  };
  const LIVE_KEY = 'awg-knob-live';
  function liveOn() { try { return localStorage.getItem(LIVE_KEY) !== '0'; } catch (_) { return true; } }

  function bindKnobs() {
    if (!window.Knob) return;
    qa('[data-ag-live]').forEach((cb) => { cb.checked = liveOn(); });
    const pending = { 1: null, 2: null };
    window.Knob.attach(q('.ag-channels'), '[data-f]', {
      config: (inp) => KNOB_RANGE[inp.dataset.f],
      commit: async (inp) => {
        if (!liveOn()) return;
        const n = parseInt(inp.closest('[data-agch]').dataset.agch, 10);
        if (pending[n]) { pending[n].again = true; return; }     // 上一次还没回来：结束后再发一次最新值
        pending[n] = { again: false };
        try { await applyCh(n, null, true); } finally {
          const again = pending[n].again;
          pending[n] = null;
          if (again) window.Knob && applyCh(n, null, true);
        }
      },
    });
    window.Knob.attach(q('.dev-side'), '[data-sw="start"], [data-sw="stop"], [data-sw="time"], [data-bu="period"]', {
      config: () => ({ min: 0 }),
    });
  }

  async function post(path, body, btn, okMsg) {
    const r = await L.run(btn, () => L.post(path, body, { timeout: 20000 }), okMsg);
    if (r) { S.settings = r.settings; render(); }
  }

  function bind() {
    S.el.addEventListener('click', (e) => {
      const card = e.target.closest('[data-agch]');
      const n = card ? parseInt(card.dataset.agch, 10) : null;
      const fb = e.target.closest('[data-func]');
      if (fb && n) { setChannel(n, { func: fb.dataset.func }, fb); return; }
      const qk = e.target.closest('[data-ag-quick]');
      if (qk && n) { const [k, v] = qk.dataset.agQuick.split(':'); setChannel(n, { [k]: +v }, qk); return; }
      const lb = e.target.closest('[data-ag-load] button');
      if (lb && n) { setChannel(n, { load: lb.dataset.v }, lb); return; }
      const sp = e.target.closest('[data-sw-spacing] button');
      if (sp) { post('/api/awg/sweep', { spacing: sp.dataset.v }, sp); return; }
      const b = e.target.closest('[data-ag]');
      if (!b) return;
      switch (b.dataset.ag) {
        case 'out': {
          const cur = S.settings && S.settings.channels[n];
          if (cur) setChannel(n, { output: !cur.output }, b, `CH${n} 输出${cur.output ? '关闭' : '打开'}`);
          break;
        }
        case 'apply': applyCh(n, b); break;
        case 'revert': S.form[n] = {}; render(); break;
        case 'refresh': L.busy(b, () => load(true)); break;
        case 'sweep-apply': {
          const body = {};
          for (const k of ['start', 'stop', 'time']) {
            const v = L.parseSI(q(`[data-sw="${k}"]`).value);
            if (!isFinite(v)) { L.toast('扫频参数需为数字', 'error'); return; }
            body[k] = v;
          }
          post('/api/awg/sweep', body, b, '扫频参数已更新');
          break;
        }
        case 'burst-apply': {
          const nc = parseInt(q('[data-bu="ncycles"]').value, 10);
          const per = L.parseSI(q('[data-bu="period"]').value);
          if (!(nc >= 1) || !isFinite(per)) { L.toast('脉冲串参数无效', 'error'); return; }
          post('/api/awg/burst', { ncycles: nc, period: per }, b, '脉冲串参数已更新');
          break;
        }
        case 'trigger': post('/api/awg/action', { name: 'trigger' }, b, '已发送触发'); break;
        case 'align': post('/api/awg/action', { name: 'align' }, b, '两通道相位已对齐'); break;
        case 'local': post('/api/awg/action', { name: 'local' }, b, '已返回面板控制'); break;
        case 'alloff': post('/api/awg/action', { name: 'all_off' }, b, '全部输出已关闭'); break;
        default: break;
      }
    });
    S.el.addEventListener('input', (e) => {
      const inp = e.target.closest('[data-f]');
      if (!inp) return;
      const n = parseInt(inp.closest('[data-agch]').dataset.agch, 10);
      S.form[n][inp.dataset.f] = inp.value;
      inp.classList.add('dirty');
      q(`[data-agch="${n}"] [data-ag-dirty]`).classList.remove('hidden');
      drawPreviews();
    });
    S.el.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing) return;
      const inp = e.target.closest('[data-f]');
      if (inp) { e.preventDefault(); applyCh(parseInt(inp.closest('[data-agch]').dataset.agch, 10), q(`[data-agch="${inp.closest('[data-agch]').dataset.agch}"] [data-ag="apply"]`)); }
    });
    S.el.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.agLive !== undefined) {
        try { localStorage.setItem(LIVE_KEY, t.checked ? '1' : '0'); } catch (_) { /* ignore */ }
        qa('[data-ag-live]').forEach((cb) => { cb.checked = t.checked; });
        return;
      }
      if (t.dataset.sw === 'on') post('/api/awg/sweep', { on: t.checked }, null, t.checked ? '扫频已开启' : '扫频已关闭');
      if (t.dataset.bu === 'on') post('/api/awg/burst', { on: t.checked }, null, t.checked ? '脉冲串已开启' : '脉冲串已关闭');
    });
  }

  L.registerView('awg', { title: '信号源', mount, show, hide, onEvent });
})();
