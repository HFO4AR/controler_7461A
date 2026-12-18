/* 示波器页：鼎阳 SDS824X HD */
(() => {
  'use strict';
  const L = window.Lab;
  const DEFAULT_ITEMS = ['pkpk', 'rms', 'mean', 'freq', 'period', 'duty'];
  const S = {
    el: null, meta: null, settings: null, wave: null, fromJoint: false,
    visible: false, live: true, rate: 1000, points: 2000, selCh: 1,
    items: loadItems(), timer: 0, fetching: false, hover: null, raf: 0, lastOk: 0,
    wheelAcc: 0, wheelTimer: 0,
    mode: loadPref('scope-mode', 'mirror'),   // 默认屏幕镜像（LAN 连接时） mirrorOps: loadPref('scope-mirror-ops', '1') === '1', mirrorSrc: '',
  };

  function loadPref(k, d) { try { return localStorage.getItem(k) || d; } catch (_) { return d; } }
  function savePref(k, v) { try { localStorage.setItem(k, v); } catch (_) { /* ignore */ } }
  const q = (sel) => S.el.querySelector(sel);
  const qa = (sel) => S.el.querySelectorAll(sel);

  function loadItems() {
    try {
      const v = JSON.parse(localStorage.getItem('scope-items') || 'null');
      if (Array.isArray(v) && v.length) return v;
    } catch (_) { /* ignore */ }
    return DEFAULT_ITEMS.slice();
  }
  function saveItems() { try { localStorage.setItem('scope-items', JSON.stringify(S.items)); } catch (_) { /* ignore */ } }

  const online = () => L.isOnline('scope');
  const busyTask = () => (L.device('scope') || {}).busy;
  const chColor = (n) => (S.meta && S.meta.colors[n]) || ['#f2c522', '#e85aa8', '#36b6e8', '#3fbf60'][n - 1];

  // ------------------------------------------------------------------
  function template() {
    return `
    <div class="dev-page">
      ${L.deviceBar('scope', { actions: `
        <button type="button" class="btn btn-ghost btn-sm" data-sc="web" title="在新窗口打开示波器自带网页">仪器网页 ↗</button>
        <button type="button" class="btn btn-ghost btn-sm" data-sc="shot">截图</button>` })}
      <div class="dev-layout">
        <div class="dev-main">
          <section class="card sc-screen-card">
            <div class="sc-toolbar">
              <button type="button" class="btn sc-run" data-sc="runstop">RUN</button>
              <button type="button" class="btn btn-sm" data-sc="single">SINGLE</button>
              <button type="button" class="btn btn-sm" data-sc="force" title="强制触发">FORCE</button>
              <button type="button" class="btn btn-sm" data-sc="autoset" title="自动设置 (AUTO SETUP)">AUTO SETUP</button>
              <span class="sc-status" data-sc-status>—</span>
              <div class="seg" data-sc-mode title="波形：网页读取数据自己绘制；屏幕镜像：直接显示示波器屏幕">
                <button type="button" data-v="wave">波形</button><button type="button" data-v="mirror">屏幕镜像</button>
              </div>
              <span class="flex-spacer"></span>
              <label class="switch-row sc-mirror-only" style="margin:0" title="打开后可直接在画面上点击、拖动来操作示波器">
                <input type="checkbox" class="switch" data-sc="mirrorops"> 允许操作</label>
              <label class="switch-row sc-wave-only" style="margin:0"><input type="checkbox" class="switch" data-sc="live" checked> 实时刷新</label>
              <select data-sc="rate" title="刷新间隔" class="sc-wave-only" style="width:auto">
                <option value="500">0.5 s</option><option value="1000" selected>1 s</option>
                <option value="2000">2 s</option><option value="5000">5 s</option>
              </select>
              <select data-sc="points" title="每通道读取点数" class="sc-wave-only" style="width:auto">
                <option value="1000">1k 点</option><option value="2000" selected>2k 点</option>
                <option value="5000">5k 点</option><option value="10000">10k 点</option>
              </select>
              <button type="button" class="btn btn-ghost btn-sm sc-wave-only" data-export-plot="[data-sc-canvas]">导出图像</button>
              <button type="button" class="btn btn-ghost btn-sm sc-wave-only" data-sc="csv" title="导出当前波形 CSV">CSV</button>
            </div>
            <div data-sc-cover class="offline-cover hidden"></div>
            <div class="sc-screen" data-sc-screenwrap>
              <canvas data-sc-canvas tabindex="0" aria-label="示波器波形"></canvas>
              <iframe data-sc-mirror class="hidden" title="示波器屏幕镜像" allow="fullscreen"></iframe>
            </div>
            <div class="sc-lanes hidden" data-sc-lanes><canvas data-sc-lanecanvas aria-label="协议解码结果"></canvas><div class="jt-tip hidden" data-sc-lanetip></div></div>
            <div class="sc-info" data-sc-info></div>
            <p class="hint sc-wave-only" style="margin:0">这台示波器运行中不能读取波形数据，网页每次刷新会让它停一下、读完立即继续运行。滚轮：调时基；Shift + 滚轮：调当前通道垂直档位；悬停查看各通道电压。</p>
            <p class="hint sc-mirror-only" style="margin:0">屏幕镜像直接显示示波器屏幕（经示波器自带的远程画面服务，端口 5900），不读取波形数据，不会让示波器暂停。打开「允许操作」后可以像触摸屏一样点击画面操作示波器。</p>
          </section>
          <section class="card sc-fft-card" data-ff-card></section>
          <section class="card sc-decode">
            <div class="card-head"><h2>协议解码</h2><span class="hint-inline" data-dec-count></span></div>
            <div data-dec-body><p class="hint">正在加载解码器列表…</p></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>测量</h2><button type="button" class="btn btn-sm" data-scope-impedance>阻抗扫频</button></div>
            <div class="sc-meas" data-sc-meas></div>
            <div class="chip-row sc-items" data-sc-items></div>
          </section>
        </div>
        <aside class="dev-side sticky">
          <section class="card">
            <div class="card-head"><h2>垂直 · 通道</h2></div>
            <div class="sc-ch-tabs" data-sc-chtabs></div>
            <div data-sc-chedit></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>水平 · 时基</h2></div>
            <div class="form-row wide"><label>时基</label>
              <div class="num-input"><select data-sc="tdiv"></select>
                <div class="step-btns"><button type="button" class="btn btn-sm" data-sc="tdiv-" title="更慢">◀</button><button type="button" class="btn btn-sm" data-sc="tdiv+" title="更快">▶</button></div></div></div>
            <div class="form-row wide"><label>延迟</label>
              <div class="num-input"><input type="text" data-sc="delay" placeholder="例如 0、-1m、20u（秒）">
                <button type="button" class="btn btn-sm" data-sc="delay0" title="归零">0</button></div></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>触发</h2></div>
            <div class="seg seg-wide" data-sc-trigmode>
              <button type="button" data-v="AUTO">自动</button><button type="button" data-v="NORMal">正常</button><button type="button" data-v="SINGle">单次</button>
            </div>
            <div class="form-row wide"><label>触发源</label><select data-sc="tsrc"></select></div>
            <div class="form-row wide"><label>边沿</label>
              <div class="seg" data-sc-slope style="width:100%;display:flex">
                <button type="button" data-v="RISing" style="flex:1">上升 ↑</button><button type="button" data-v="FALLing" style="flex:1">下降 ↓</button><button type="button" data-v="ALTernate" style="flex:1">双沿</button>
              </div></div>
            <div class="form-row wide"><label>电平</label>
              <div class="num-input"><input type="text" data-sc="tlevel" placeholder="V">
                <button type="button" class="btn btn-sm" data-sc="tlevel50" title="设为触发源波形的中间电平">50%</button></div></div>
            <div class="form-row wide"><label>耦合</label><select data-sc="tcoup"></select></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>采集</h2></div>
            <div class="form-row wide"><label>存储深度</label><select data-sc="mdepth"></select></div>
            <div class="form-row wide"><label>方式</label><select data-sc="acqtype">
              <option value="NORMal">普通</option><option value="PEAK">峰值检测</option><option value="AVERage">平均</option><option value="ERES">高分辨率</option></select></div>
            <div class="form-row wide" data-sc-avgrow><label>平均次数</label><select data-sc="avg"></select></div>
            <dl class="kv-grid" data-sc-acqinfo></dl>
            <p class="hint">四通道全开时 SDS824X HD 最大存储深度为 25M；单/双通道可到 100M/50M。</p>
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
    bind();
    L.api('/api/scope/meta').then((m) => { S.meta = m; renderStatic(); renderControls(); }).catch(() => {});
    if (window.ScopeDecode) {
      window.ScopeDecode.init({ el, geom, redraw: () => draw(), online, busy: busyTask,
        refresh: () => { loadSettings(false); setTimeout(() => { if (!S.fetching) fetchWave(); }, 50); } });
    }
    if (window.ScopeFFT) {
      window.ScopeFFT.init(q('[data-ff-card]'), { online, chColor, kick: () => { if (!S.fetching && S.visible) fetchWave(); } });
    }
    L.on('theme', () => draw());
    window.addEventListener('resize', () => { if (S.visible) draw(); });
    const ro = new ResizeObserver(() => { if (S.visible) draw(); });
    ro.observe(q('[data-sc-screenwrap]'));
  }

  function show() {
    S.visible = true;
    renderCover();
    if (online()) loadSettings(false);
    applyMode();
    loop();
  }
  function hide() {
    S.visible = false;
    clearTimeout(S.timer);
    setMirror(false);          // 离开页面时断开屏幕镜像，节省资源
  }

  // ------------------------------------------------------------------
  // 显示模式：波形 / 屏幕镜像
  // ------------------------------------------------------------------
  function mirrorAvailable() {
    const d = L.device('scope');
    return !!(d && d.conn && d.conn.type === 'lan' && d.conn.host);
  }

  function setMirror(on) {
    const fr = q('[data-sc-mirror]');
    const src = on ? `/scope/mirror?view_only=${S.mirrorOps ? 0 : 1}` : '';
    if (src === S.mirrorSrc) return;
    S.mirrorSrc = src;
    fr.src = src || 'about:blank';
  }

  // 实际生效的模式：选了屏幕镜像但当前不可用（未用 LAN 或设备信息还没到）时先按波形显示，不改用户的选择
  const mirrorOn = () => S.mode === 'mirror' && mirrorAvailable();

  function applyMode() {
    if (!S.el) return;
    const mirror = mirrorOn();
    qa('[data-sc-mode] button').forEach((b) => {
      b.classList.toggle('active', b.dataset.v === (mirror ? 'mirror' : 'wave'));
      if (b.dataset.v === 'mirror') {
        b.disabled = !mirrorAvailable();
        b.title = mirrorAvailable() ? '直接显示示波器屏幕' : '屏幕镜像需要 LAN 连接';
      }
    });
    S.el.querySelector('.sc-screen').classList.toggle('mirror', mirror);
    q('[data-sc-canvas]').classList.toggle('hidden', mirror);
    q('[data-sc-mirror]').classList.toggle('hidden', !mirror);
    qa('.sc-wave-only').forEach((el) => el.classList.toggle('hidden', mirror));
    qa('.sc-mirror-only').forEach((el) => el.classList.toggle('hidden', !mirror));
    q('[data-sc="mirrorops"]').checked = S.mirrorOps;
    const lanes = q('[data-sc-lanes]');
    if (lanes) lanes.classList.toggle('mirror-hidden', mirror);
    setMirror(mirror && S.visible);
    if (!mirror) { draw(); loop(); }
  }

  function onEvent(ev, data) {
    if (window.ScopeFFT && (ev === 'device' || ev === 'devices')) window.ScopeFFT.refresh();
    if (ev === 'scope_settings') { S.settings = data; renderControls(); }
    else if (ev === 'device' && data.id === 'scope') {
      renderCover();
      applyMode();
      if (data.state === 'online' && !S.settings && S.visible) loadSettings(false);
      updateStatus();
    } else if (ev === 'devices') {
      renderCover();
      applyMode();
      if (online() && !S.settings && S.visible) loadSettings(false);
    }
  }

  async function loadSettings(refresh) {
    try {
      const d = await L.api('/api/scope/settings' + (refresh ? '?refresh=1' : ''));
      S.settings = d.settings;
      renderControls();
    } catch (e) { if (refresh) L.toast(e.message, 'error'); }
  }

  // ------------------------------------------------------------------
  // 实时波形
  // ------------------------------------------------------------------
  const fftOn = () => !!(window.ScopeFFT && window.ScopeFFT.on());
  function loop() {
    clearTimeout(S.timer);
    // 屏幕镜像时不读波形；但打开了实时 FFT 仍要读数据
    if (!S.visible || document.hidden || (mirrorOn() && !fftOn())) { S.timer = setTimeout(loop, 1000); return; }
    // 刷新间隔不小于一次采集的时长（10 格 × 时基），慢时基下不频繁打扰示波器
    const tdiv = (S.settings && S.settings.timebase.scale) || (S.wave && S.wave.tdiv) || 0;
    const minGap = Math.min(5000, tdiv * 10 * 1200);
    const next = () => { S.timer = setTimeout(loop, S.live ? Math.max(S.rate, minGap) : 1000); };
    if (!online() || S.fetching || (!S.live && S.wave && !fftOn())) { next(); return; }
    fetchWave().finally(next);
  }

  async function fetchWave() {
    S.fetching = true;
    try {
      const fq = window.ScopeFFT ? window.ScopeFFT.query() : '';
      const pts = mirrorOn() ? 1000 : S.points;                    // 镜像模式下只为 FFT 读数据，波形少读点
      const d = await L.api(`/api/scope/waveform?channels=1,2,3,4&points=${pts}&live=1${fq}`, { timeout: fq ? 30000 : 12000 });
      if (d.waveform.fft && window.ScopeFFT) window.ScopeFFT.update(d.waveform.fft);
      if (d.waveform.waiting) {
        // 采集未完成：保留上一帧，只更新状态
        if (S.wave) S.wave.status = d.waveform.status; else S.wave = d.waveform;
        S.lastOk = Date.now();
        updateStatus();
        draw();
        return;
      }
      for (const [k, c] of Object.entries(d.waveform.channels)) if (c.pending) delete d.waveform.channels[k];
      S.wave = d.waveform;
      S.fromJoint = !!d.from_joint;
      S.lastOk = Date.now();
      updateStatus();
      renderMeasure();
      draw();
    } catch (e) {
      if (Date.now() - S.lastOk > 5000 && online()) {
        q('[data-sc-info]').innerHTML = `<span class="warn-text">读取波形失败：${L.esc(e.message)}</span>`;
      }
    } finally {
      S.fetching = false;
    }
  }

  // ------------------------------------------------------------------
  // 绘制
  // ------------------------------------------------------------------
  function geom() {
    const s = S.settings;
    const tdiv = (S.wave && S.wave.tdiv) || (s && s.timebase.scale) || 1e-3;
    const delay = (s && s.timebase.delay) || 0;
    return { tdiv, delay, left: delay - 5 * tdiv, span: 10 * tdiv };
  }

  function draw() {
    if (!S.el || !S.visible) return;
    const cv = q('[data-sc-canvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const grid = L.cssVar('--grid'), axis = L.cssVar('--axis'), muted = L.cssVar('--muted');
    const gx = 10, gy = 8;
    // 网格
    ctx.lineWidth = 1;
    ctx.strokeStyle = grid;
    ctx.setLineDash([2, 3]);
    ctx.beginPath();
    for (let i = 1; i < gx; i++) { const x = Math.round(i * w / gx) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, h); }
    for (let j = 1; j < gy; j++) { const y = Math.round(j * h / gy) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y); }
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.strokeStyle = axis;
    ctx.beginPath();
    const cx = Math.round(w / 2) + 0.5, cy = Math.round(h / 2) + 0.5;
    ctx.moveTo(cx, 0); ctx.lineTo(cx, h); ctx.moveTo(0, cy); ctx.lineTo(w, cy);
    for (let i = 0; i <= gx * 5; i++) { const x = Math.round(i * w / (gx * 5)) + 0.5; ctx.moveTo(x, cy - 3); ctx.lineTo(x, cy + 3); }
    for (let j = 0; j <= gy * 5; j++) { const y = Math.round(j * h / (gy * 5)) + 0.5; ctx.moveTo(cx - 3, y); ctx.lineTo(cx + 3, y); }
    ctx.stroke();
    ctx.strokeStyle = axis;
    ctx.strokeRect(0.5, 0.5, w - 1, h - 1);

    const g = geom();
    const xOf = (t) => (t - g.left) / g.span * w;
    const wave = S.wave;
    const chans = wave ? Object.keys(wave.channels).map(Number).sort() : [];
    // 触发位置（t = 0）
    const tx = xOf(0);
    if (tx >= 0 && tx <= w) {
      ctx.fillStyle = L.cssVar('--accent-current');
      ctx.beginPath(); ctx.moveTo(tx - 5, 0); ctx.lineTo(tx + 5, 0); ctx.lineTo(tx, 7); ctx.closePath(); ctx.fill();
    }
    // 波形
    for (const n of chans) {
      const c = wave.channels[n];
      const vals = c.values;
      if (!vals || !vals.length) continue;
      const yOf = (v) => h / 2 - (v + c.voffset) / c.vdiv * (h / gy);
      ctx.strokeStyle = chColor(n);
      ctx.lineWidth = 1.3;
      ctx.beginPath();
      const perPx = vals.length / w;
      if (perPx > 2) {
        // 每个像素列画最小-最大竖线，保留尖峰
        let col = -1, lo = 0, hi = 0;
        for (let i = 0; i < vals.length; i++) {
          const x = Math.floor(xOf(c.t0 + i * c.dt));
          const y = yOf(vals[i]);
          if (x !== col) {
            if (col >= 0) { ctx.moveTo(col + 0.5, lo); ctx.lineTo(col + 0.5, hi + 0.01); }
            col = x; lo = y; hi = y;
          } else { if (y < lo) lo = y; if (y > hi) hi = y; }
        }
        if (col >= 0) { ctx.moveTo(col + 0.5, lo); ctx.lineTo(col + 0.5, hi + 0.01); }
        // 连接相邻列，避免断续
        ctx.stroke();
        ctx.globalAlpha = 0.55;
        ctx.beginPath();
        for (let i = 0; i < vals.length; i += Math.max(1, Math.floor(perPx / 2))) {
          const x = xOf(c.t0 + i * c.dt), y = yOf(vals[i]);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.stroke();
        ctx.globalAlpha = 1;
      } else {
        for (let i = 0; i < vals.length; i++) {
          const x = xOf(c.t0 + i * c.dt), y = yOf(vals[i]);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      // 零电平标记
      const gy0 = Math.max(6, Math.min(h - 6, yOf(0)));
      ctx.fillStyle = chColor(n);
      ctx.beginPath(); ctx.moveTo(0, gy0 - 7); ctx.lineTo(14, gy0 - 7); ctx.lineTo(20, gy0); ctx.lineTo(14, gy0 + 7); ctx.lineTo(0, gy0 + 7); ctx.closePath(); ctx.fill();
      ctx.fillStyle = '#111';
      ctx.font = `700 10px ${L.cssVar('--mono')}`;
      ctx.textBaseline = 'middle';
      ctx.fillText(String(n), 5, gy0 + 0.5);
    }
    // 触发电平
    const s = S.settings;
    if (s && wave) {
      const src = (s.trigger.source || '').match(/^C(\d)$/);
      const c = src && wave.channels[src[1]];
      if (c) {
        const y = h / 2 - (s.trigger.level + c.voffset) / c.vdiv * (h / gy);
        if (y >= 0 && y <= h) {
          ctx.fillStyle = L.cssVar('--accent-current');
          ctx.beginPath(); ctx.moveTo(w, y - 6); ctx.lineTo(w - 9, y); ctx.lineTo(w, y + 6); ctx.closePath(); ctx.fill();
          ctx.strokeStyle = L.cssVar('--accent-current');
          ctx.globalAlpha = 0.35; ctx.setLineDash([4, 4]);
          ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
          ctx.setLineDash([]); ctx.globalAlpha = 1;
        }
      }
    }
    if (!wave || !chans.length) {
      ctx.fillStyle = muted;
      ctx.font = '13px system-ui, sans-serif';
      ctx.textAlign = 'center';
      const st = ((wave && wave.status) || '').toLowerCase();
      ctx.fillText(!online() ? '示波器未连接' : (st === 'arm' || st === 'ready') ? `等待示波器完成采集（状态 ${wave.status}）` : (wave ? '没有可显示的波形数据' : '正在读取波形…'), w / 2, h / 2 - 14);
      ctx.textAlign = 'left';
    }
    if (window.ScopeDecode) window.ScopeDecode.drawOverlay(ctx, w, h);
    // 悬停读数
    if (S.hover && wave && chans.length) {
      const hx = S.hover.x;
      ctx.strokeStyle = L.cssVar('--ink-2');
      ctx.globalAlpha = 0.5;
      ctx.beginPath(); ctx.moveTo(hx + 0.5, 0); ctx.lineTo(hx + 0.5, h); ctx.stroke();
      ctx.globalAlpha = 1;
      const t = g.left + hx / w * g.span;
      const lines = [`t = ${L.fmtSI(t, 's', 5)}`];
      for (const n of chans) {
        const c = wave.channels[n];
        const i = Math.round((t - c.t0) / c.dt);
        if (i >= 0 && i < c.values.length) lines.push([n, `C${n}  ${L.fmtSI(c.values[i], 'V', 4)}`]);
      }
      ctx.font = `12px ${L.cssVar('--mono')}`;
      const bw = 150, bh = lines.length * 17 + 10;
      let bx = hx + 12; if (bx + bw > w) bx = hx - bw - 12;
      const by = 10;
      ctx.fillStyle = L.cssVar('--panel');
      ctx.globalAlpha = 0.92;
      ctx.fillRect(bx, by, bw, bh);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = L.cssVar('--border-strong');
      ctx.strokeRect(bx + 0.5, by + 0.5, bw, bh);
      ctx.textBaseline = 'top';
      lines.forEach((ln, k) => {
        if (Array.isArray(ln)) { ctx.fillStyle = chColor(ln[0]); ctx.fillText(ln[1], bx + 8, by + 6 + k * 17); }
        else { ctx.fillStyle = L.cssVar('--ink'); ctx.fillText(ln, bx + 8, by + 6 + k * 17); }
      });
    }
    renderInfo();
    if (window.ScopeDecode) window.ScopeDecode.drawLanes();
  }

  function renderInfo() {
    const s = S.settings, wv = S.wave;
    if (!s) { q('[data-sc-info]').textContent = ''; return; }
    const parts = [
      `<span>时基 <b>${L.fmtSI(s.timebase.scale, 's/div', 3)}</b></span>`,
      `<span>延迟 <b>${L.fmtSI(s.timebase.delay, 's', 4)}</b></span>`,
      `<span>采样率 <b>${L.fmtSI((wv && wv.srate) || s.acquire.srate, 'Sa/s', 3)}</b></span>`,
      `<span>存储 <b>${L.fmtSI((wv && wv.total_points) || s.acquire.points, 'pts', 3)}</b></span>`,
    ];
    if (wv) {
      for (const [n, c] of Object.entries(wv.channels)) parts.push(`<span style="color:${chColor(n)}">C${n} <b style="color:inherit">${L.fmtSI(c.vdiv, 'V/div', 3)}</b></span>`);
      parts.push(`<span>更新 <b>${new Date(wv.t * 1000).toLocaleTimeString('zh-CN', { hour12: false })}</b></span>`);
    }
    if (S.fromJoint) parts.push('<span class="warn-text">联合测量进行中：显示任务最近一次采集</span>');
    q('[data-sc-info]').innerHTML = parts.join('');
  }

  // ------------------------------------------------------------------
  // 测量表
  // ------------------------------------------------------------------
  function renderStatic() {
    const m = S.meta;
    q('[data-sc-items]').innerHTML = m.measure_items.map((it) =>
      `<button type="button" class="chip ${S.items.includes(it.key) ? 'active' : ''}" data-item="${it.key}"><span class="dot"></span>${L.esc(it.label)}</button>`).join('');
    q('[data-sc="tdiv"]').innerHTML = m.tdiv_steps.map((v) => `<option value="${v}">${L.fmtSI(v, 's', 3)}/div</option>`).join('');
    q('[data-sc="tsrc"]').innerHTML = m.trig_sources.map((v) => `<option value="${v}">${v === 'EX5' ? 'EXT/5' : v === 'EX' ? 'EXT' : v === 'LINE' ? '市电' : v}</option>`).join('');
    q('[data-sc="tcoup"]').innerHTML = m.trig_couplings.map((v) => `<option value="${v}">${{ DC: 'DC', AC: 'AC', LFREJect: '低频抑制', HFREJect: '高频抑制' }[v] || v}</option>`).join('');
    q('[data-sc="mdepth"]').innerHTML = m.mdepths.map((v) => `<option value="${v}">${v}</option>`).join('');
    q('[data-sc="avg"]').innerHTML = m.avg_times.map((v) => `<option value="${v}">${v}</option>`).join('');
    renderChTabs();
  }

  function renderMeasure() {
    const box = q('[data-sc-meas]');
    if (!S.meta) return;
    const wv = S.wave;
    const chans = wv ? Object.keys(wv.channels).sort() : [];
    if (!chans.length) { box.innerHTML = '<p class="hint">没有波形数据。</p>'; return; }
    const items = S.meta.measure_items.filter((it) => S.items.includes(it.key));
    box.innerHTML = `<table><thead><tr><th>通道</th>${items.map((it) => `<th>${L.esc(it.label)}</th>`).join('')}</tr></thead><tbody>${
      chans.map((n) => {
        const m = wv.channels[n].measure || {};
        return `<tr><td><span class="sc-ch-tag" style="--chip:${chColor(n)}">C${n}</span></td>${items.map((it) =>
          `<td>${m[it.key] === null || m[it.key] === undefined ? '—' : L.fmtSI(m[it.key], it.unit, it.unit === '%' ? 3 : 4)}</td>`).join('')}</tr>`;
      }).join('')}</tbody></table>`;
  }

  // ------------------------------------------------------------------
  // 控件
  // ------------------------------------------------------------------
  function renderChTabs() {
    const s = S.settings;
    q('[data-sc-chtabs]').innerHTML = [1, 2, 3, 4].map((n) => {
      const on = s && s.channels[n] && s.channels[n].on;
      return `<button type="button" class="sc-ch-tab ${on ? 'on' : ''} ${S.selCh === n ? 'sel' : ''}" style="--chip:${chColor(n)}" data-ch="${n}" title="单击选择，双击开关通道">C${n}</button>`;
    }).join('');
  }

  function renderChEdit() {
    const s = S.settings;
    const box = q('[data-sc-chedit]');
    if (!s || !S.meta) { box.innerHTML = '<p class="hint">连接后显示通道设置。</p>'; return; }
    const n = S.selCh, c = s.channels[n];
    // 正在编辑同一通道的输入框时不重建，避免打断输入
    if (box.contains(document.activeElement) && box.dataset.ch === String(n) && document.activeElement.tagName === 'INPUT' && document.activeElement.type === 'text') return;
    box.dataset.ch = String(n);
    const steps = S.meta.vdiv_steps.slice();
    if (!steps.some((v) => Math.abs(v / c.scale - 1) < 1e-6)) steps.push(c.scale);
    steps.sort((a, b) => a - b);
    const probeOpts = [1, 10, 100, 1000];
    if (!probeOpts.includes(c.probe)) probeOpts.push(c.probe);
    box.innerHTML = `
      <div class="sc-ch-head">
        <span class="sc-ch-tag" style="--chip:${chColor(n)}">CH${n}</span>
        <label class="switch-row"><input type="checkbox" class="switch" data-chf="on" ${c.on ? 'checked' : ''}> 显示</label>
      </div>
      <div class="form-row wide"><label>档位</label>
        <div class="num-input"><select data-chf="scale">${steps.map((v) => `<option value="${v}" ${Math.abs(v / c.scale - 1) < 1e-6 ? 'selected' : ''}>${L.fmtSI(v, 'V', 3)}/div</option>`).join('')}</select>
          <div class="step-btns"><button type="button" class="btn btn-sm" data-chf="scale-" title="减小档位">−</button><button type="button" class="btn btn-sm" data-chf="scale+" title="增大档位">+</button></div></div></div>
      <div class="form-row wide"><label>偏移</label>
        <div class="num-input"><input type="text" data-chf="offset" value="${L.fmtSI(c.offset, '', 4).trim()}" placeholder="V">
          <button type="button" class="btn btn-sm" data-chf="offset0" title="归零">0</button></div></div>
      <div class="form-row wide"><label>耦合</label>
        <div class="seg" style="display:flex">${S.meta.couplings.map((v) => `<button type="button" style="flex:1" data-chf="coupling" data-v="${v}" class="${c.coupling === v ? 'active' : ''}">${v}</button>`).join('')}</div></div>
      <div class="form-row wide"><label>探头</label>
        <select data-chf="probe">${probeOpts.map((v) => `<option value="${v}" ${v === c.probe ? 'selected' : ''}>${v}X</option>`).join('')}</select></div>
      <label class="switch-row"><input type="checkbox" class="switch" data-chf="bwlimit" ${c.bwlimit === '20M' ? 'checked' : ''}> 20 MHz 带宽限制</label>
      <label class="switch-row"><input type="checkbox" class="switch" data-chf="invert" ${c.invert ? 'checked' : ''}> 反相</label>`;
  }

  function renderControls() {
    renderChTabs();
    renderChEdit();
    const s = S.settings;
    const dis = !s || !online() || !!busyTask();
    qa('.dev-side select, .dev-side input, .dev-side button, .sc-toolbar [data-sc="single"], .sc-toolbar [data-sc="force"], .sc-toolbar [data-sc="autoset"], .sc-toolbar [data-sc="runstop"]').forEach((el) => {
      if (!el.closest('[data-sc-chtabs]')) el.disabled = dis;
    });
    if (!s) return;
    const tsel = q('[data-sc="tdiv"]');
    if (tsel.options.length) {
      let best = 0, bd = Infinity;
      [...tsel.options].forEach((o, i) => { const d = Math.abs(Math.log(parseFloat(o.value) / s.timebase.scale)); if (d < bd) { bd = d; best = i; } });
      tsel.selectedIndex = best;
    }
    setIfIdle(q('[data-sc="delay"]'), L.fmtSI(s.timebase.delay, '', 4).trim());
    qa('[data-sc-trigmode] button').forEach((b) => b.classList.toggle('active', b.dataset.v === s.trigger.mode));
    qa('[data-sc-slope] button').forEach((b) => b.classList.toggle('active', b.dataset.v === s.trigger.slope));
    q('[data-sc="tsrc"]').value = s.trigger.source;
    q('[data-sc="tcoup"]').value = s.trigger.coupling;
    setIfIdle(q('[data-sc="tlevel"]'), L.fmtSI(s.trigger.level, '', 4).trim());
    const md = q('[data-sc="mdepth"]');
    if (![...md.options].some((o) => o.value === s.acquire.mdepth) && s.acquire.mdepth) md.insertAdjacentHTML('beforeend', `<option value="${L.esc(s.acquire.mdepth)}">${L.esc(s.acquire.mdepth)}</option>`);
    md.value = s.acquire.mdepth;
    q('[data-sc="acqtype"]').value = s.acquire.type;
    q('[data-sc-avgrow]').classList.toggle('hidden', s.acquire.type !== 'AVERage');
    if (s.acquire.type === 'AVERage' && s.acquire.type_arg) q('[data-sc="avg"]').value = String(parseInt(s.acquire.type_arg, 10));
    q('[data-sc-acqinfo]').innerHTML = `<dt>采样率</dt><dd>${L.fmtSI(s.acquire.srate, 'Sa/s', 3)}</dd><dt>采集点数</dt><dd>${L.fmtSI(s.acquire.points, 'pts', 3)}</dd>`;
    updateStatus();
    renderInfo();
  }

  function setIfIdle(inp, v) { if (inp && document.activeElement !== inp) inp.value = v; }

  function updateStatus() {
    if (!S.el) return;
    const dev = L.device('scope');
    const st = (S.wave && S.wave.status) || (dev && dev.extra && dev.extra.trigger_status) || (S.settings && S.settings.trigger.status) || '';
    const el = q('[data-sc-status]');
    el.textContent = online() ? (st || '—') : '离线';
    const low = st.toLowerCase();
    el.className = 'sc-status ' + (low.startsWith('stop') ? 'stop' : low.startsWith('trig') ? 'trig' : (low.startsWith('arm') || low.startsWith('ready')) ? 'wait' : '');
    const rb = q('[data-sc="runstop"]');
    const stopped = low.startsWith('stop');
    rb.textContent = stopped ? 'STOP' : 'RUN';
    rb.classList.toggle('is-stop', stopped && online());
    rb.classList.toggle('is-run', !stopped && online());
    rb.title = stopped ? '已停止，点击运行' : '运行中，点击停止';
  }

  function renderCover() {
    if (!S.el) return;
    const dev = L.device('scope');
    const cov = q('[data-sc-cover]');
    const bt = busyTask();
    if (online() && !bt) { cov.classList.add('hidden'); renderControls(); return; }
    if (bt) {
      cov.classList.remove('hidden');
      cov.innerHTML = `<strong>联合测量「${L.esc(bt)}」正在使用示波器</strong><p>下方显示任务最近一次采集的波形；设置修改在任务结束后恢复可用。</p>`;
      renderControls();
      return;
    }
    cov.classList.remove('hidden');
    const c = (dev && dev.conn) || {};
    cov.innerHTML = `
      <strong>${dev && dev.state === 'connecting' ? '正在连接示波器…' : '示波器未连接'}</strong>
      <p>${L.esc(dev ? dev.message : '')}</p>
      <p>当前方式：${c.type === 'lan' ? `LAN ${L.esc(c.host)}:${L.esc(c.port)}（示波器 Utility → I/O → LAN 中确认 IP，网页地址 http://${L.esc(c.host)}/welcome.php）` : c.type === 'usb' ? 'USB（后面板 USB Device 口）' : c.type === 'serial' ? `串口 ${L.esc(c.serial_path || '')} @ ${L.esc(c.baud || 115200)}` : '模拟器'}</p>
      <div class="btn-row"><button type="button" class="btn btn-primary" data-devact="toggle" data-dev="scope">连接</button>
      <button type="button" class="btn btn-ghost" data-devact="config" data-dev="scope">连接设置</button></div>`;
    renderControls();
  }

  // ------------------------------------------------------------------
  async function apply(changes) {
    try {
      const d = await L.post('/api/scope/settings', changes);
      S.settings = d.settings;
      renderControls();
      S.wave && setTimeout(() => { if (!S.fetching) fetchWave(); }, 60);
    } catch (e) {
      L.toast(e.message, 'error');
      renderControls();
    }
  }

  async function action(name, btn) {
    const r = await L.run(btn, () => L.post('/api/scope/action', { name }, { timeout: 20000 }));
    if (r) { S.settings = r.settings; renderControls(); if (!S.fetching) fetchWave(); }
  }

  function stepTdiv(dir) {
    const sel = q('[data-sc="tdiv"]');
    const i = Math.max(0, Math.min(sel.options.length - 1, sel.selectedIndex + dir));
    if (i !== sel.selectedIndex) { sel.selectedIndex = i; apply({ timebase: { scale: parseFloat(sel.value) } }); }
  }
  function stepVdiv(dir) {
    if (!S.settings || !S.meta) return;
    const steps = S.meta.vdiv_steps;
    const cur = S.settings.channels[S.selCh].scale;
    let i = steps.findIndex((v) => v >= cur * 0.999);
    if (i < 0) i = steps.length - 1;
    const exact = Math.abs(steps[i] / cur - 1) < 1e-6;
    const j = dir > 0 ? (exact ? i + 1 : i) : i - 1;
    if (j >= 0 && j < steps.length) apply({ channels: { [S.selCh]: { scale: steps[j] } } });
  }

  function parseNum(inp) {
    const v = L.parseSI(inp.value);
    if (!isFinite(v)) { inp.classList.add('invalid'); setTimeout(() => inp.classList.remove('invalid'), 1500); L.toast('请输入数字（可用 m、u、k 等单位前缀）', 'error'); return null; }
    return v;
  }

  function exportCsv() {
    const wv = S.wave;
    if (!wv || !Object.keys(wv.channels).length) { L.toast('没有波形可导出', 'error'); return; }
    const chans = Object.keys(wv.channels).sort();
    const c0 = wv.channels[chans[0]];
    const rows = ['time_s,' + chans.map((n) => `C${n}_V`).join(',')];
    for (let i = 0; i < c0.values.length; i++) {
      rows.push([(c0.t0 + i * c0.dt).toExponential(9), ...chans.map((n) => { const v = wv.channels[n].values[i]; return v === undefined ? '' : v; })].join(','));
    }
    const blob = new Blob([rows.join('\n')], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `SDS824XHD_${new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function openShot(btn) {
    if (!online()) { L.toast('示波器未连接', 'error'); return; }
    let layer = document.getElementById('scShotLayer');
    if (!layer) {
      layer = L.h(`<div id="scShotLayer" class="modal-layer hidden"><div class="modal modal-shot" role="dialog" aria-modal="true">
        <h3>示波器截图</h3><div data-shot-body></div>
        <div class="btn-row modal-actions"><a class="btn btn-ghost" data-shot-dl download>下载 PNG</a><button type="button" class="btn btn-primary" data-close="scShotLayer">关闭</button></div></div></div>`);
      document.body.appendChild(layer);
      layer.addEventListener('click', (e) => { if (e.target === layer || e.target.dataset.close) layer.classList.add('hidden'); });
    }
    const url = `/api/scope/screenshot?t=${Date.now()}`;
    const body = layer.querySelector('[data-shot-body]');
    body.innerHTML = '<p class="hint">正在从示波器读取屏幕…</p>';
    layer.querySelector('[data-shot-dl]').href = url + '&download=1';
    layer.classList.remove('hidden');
    L.busy(btn, () => new Promise((resolve) => {
      const img = new Image();
      img.className = 'sc-shot';
      img.onload = () => { body.innerHTML = ''; body.appendChild(img); if (img.naturalWidth < 10) body.insertAdjacentHTML('beforeend', '<p class="hint">模拟器只返回占位图片；连接实物后为真实屏幕截图。</p>'); resolve(); };
      img.onerror = () => { body.innerHTML = '<p class="hint warn-text">截图失败（示波器忙或不支持 :PRINt? PNG）。</p>'; resolve(); };
      img.src = url;
    }));
  }

  // ------------------------------------------------------------------
  function bind() {
    q('[data-scope-impedance]').onclick = () => {
      L.showView('calc');
      L.emit('open-smith', {source: 'scope'});
    };
    S.el.addEventListener('click', (e) => {
      const mb = e.target.closest('[data-sc-mode] button');
      if (mb) {
        S.mode = mb.dataset.v;
        savePref('scope-mode', S.mode);
        applyMode();
        return;
      }
      const b = e.target.closest('[data-sc], [data-ch], [data-chf], [data-item], [data-sc-trigmode] button, [data-sc-slope] button');
      if (!b || b.tagName === 'SELECT' || b.tagName === 'INPUT') return;
      if (b.dataset.item) {
        const k = b.dataset.item;
        S.items = S.items.includes(k) ? S.items.filter((x) => x !== k) : [...S.items, k];
        S.items = S.meta.measure_items.map((it) => it.key).filter((key) => S.items.includes(key));
        saveItems();
        b.classList.toggle('active');
        renderMeasure();
        return;
      }
      if (b.dataset.ch) { S.selCh = parseInt(b.dataset.ch, 10); renderChTabs(); renderChEdit(); return; }
      if (b.closest('[data-sc-trigmode]')) { apply({ trigger: { mode: b.dataset.v } }); return; }
      if (b.closest('[data-sc-slope]')) { apply({ trigger: { slope: b.dataset.v } }); return; }
      const f = b.dataset.chf;
      if (f) {
        if (f === 'scale-') stepVdiv(-1);
        else if (f === 'scale+') stepVdiv(1);
        else if (f === 'offset0') apply({ channels: { [S.selCh]: { offset: 0 } } });
        else if (f === 'coupling') apply({ channels: { [S.selCh]: { coupling: b.dataset.v } } });
        return;
      }
      switch (b.dataset.sc) {
        case 'runstop': {
          const st = ((S.wave && S.wave.status) || '').toLowerCase();
          action(st.startsWith('stop') ? 'run' : 'stop', b); break;
        }
        case 'single': action('single', b); break;
        case 'force': action('force', b); break;
        case 'autoset': action('autoset', b); break;
        case 'tdiv-': stepTdiv(1); break;
        case 'tdiv+': stepTdiv(-1); break;
        case 'delay0': apply({ timebase: { delay: 0 } }); break;
        case 'tlevel50': {
          const src = S.settings && (S.settings.trigger.source || '').match(/^C(\d)$/);
          const c = src && S.wave && S.wave.channels[src[1]];
          if (!c || !c.measure || c.measure.max === null) { L.toast('触发源通道没有波形', 'error'); break; }
          apply({ trigger: { level: (c.measure.max + c.measure.min) / 2 } });
          break;
        }
        case 'csv': exportCsv(); break;
        case 'shot': openShot(b); break;
        case 'web': {
          const dev = L.device('scope');
          const url = dev && dev.extra && dev.extra.web_url;
          if (url) window.open(url, '_blank', 'noopener');
          else L.toast('仪器网页只在 LAN 连接时可用', 'error');
          break;
        }
        default: break;
      }
    });
    S.el.addEventListener('dblclick', (e) => {
      const b = e.target.closest('[data-ch]');
      if (b && S.settings) {
        const n = parseInt(b.dataset.ch, 10);
        apply({ channels: { [n]: { on: !S.settings.channels[n].on } } });
      }
    });
    S.el.addEventListener('change', (e) => {
      const t = e.target;
      const f = t.dataset.chf;
      if (f === 'on' || f === 'invert') apply({ channels: { [S.selCh]: { [f]: t.checked } } });
      else if (f === 'bwlimit') apply({ channels: { [S.selCh]: { bwlimit: t.checked ? '20M' : 'FULL' } } });
      else if (f === 'scale' || f === 'probe') apply({ channels: { [S.selCh]: { [f]: parseFloat(t.value) } } });
      switch (t.dataset.sc) {
        case 'live': S.live = t.checked; loop(); break;
        case 'mirrorops':
          S.mirrorOps = t.checked;
          savePref('scope-mirror-ops', t.checked ? '1' : '0');
          if (mirrorOn()) { S.mirrorSrc = ''; setMirror(true); }
          break;
        case 'rate': S.rate = parseInt(t.value, 10); break;
        case 'points': S.points = parseInt(t.value, 10); fetchWave(); break;
        case 'tdiv': apply({ timebase: { scale: parseFloat(t.value) } }); break;
        case 'tsrc': apply({ trigger: { source: t.value } }); break;
        case 'tcoup': apply({ trigger: { coupling: t.value } }); break;
        case 'mdepth': apply({ acquire: { mdepth: t.value } }); break;
        case 'acqtype': apply({ acquire: { type: t.value, type_arg: t.value === 'AVERage' ? parseInt(q('[data-sc="avg"]').value, 10) : null } }); break;
        case 'avg': apply({ acquire: { type: 'AVERage', type_arg: parseInt(t.value, 10) } }); break;
        default: break;
      }
    });
    S.el.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing) return;
      const t = e.target;
      if (t.dataset.chf === 'offset') { const v = parseNum(t); if (v !== null) apply({ channels: { [S.selCh]: { offset: v } } }); }
      else if (t.dataset.sc === 'delay') { const v = parseNum(t); if (v !== null) apply({ timebase: { delay: v } }); }
      else if (t.dataset.sc === 'tlevel') { const v = parseNum(t); if (v !== null) apply({ trigger: { level: v } }); }
      else return;
      e.preventDefault();
    });
    S.el.addEventListener('focusout', (e) => {
      const t = e.target;
      if (!(t.dataset.chf === 'offset' || t.dataset.sc === 'delay' || t.dataset.sc === 'tlevel') || !S.settings) return;
      // 失焦时若改了值也应用
      const cur = t.dataset.chf === 'offset' ? S.settings.channels[S.selCh].offset : t.dataset.sc === 'delay' ? S.settings.timebase.delay : S.settings.trigger.level;
      const v = L.parseSI(t.value);
      if (isFinite(v) && Math.abs(v - cur) > Math.abs(cur) * 1e-6 + 1e-15) t.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    });
    const cv = q('[data-sc-canvas]');
    cv.addEventListener('mousemove', (e) => {
      const r = cv.getBoundingClientRect();
      S.hover = { x: e.clientX - r.left, y: e.clientY - r.top };
      if (!S.raf) S.raf = requestAnimationFrame(() => { S.raf = 0; draw(); });
    });
    cv.addEventListener('mouseleave', () => { S.hover = null; draw(); });
    cv.addEventListener('wheel', (e) => {
      if (!S.settings || !online() || busyTask()) return;
      e.preventDefault();
      S.wheelAcc += Math.sign(e.deltaY);
      clearTimeout(S.wheelTimer);
      const shift = e.shiftKey;
      S.wheelTimer = setTimeout(() => {
        const d = S.wheelAcc > 0 ? 1 : -1;
        S.wheelAcc = 0;
        if (shift) stepVdiv(d); else stepTdiv(d);
      }, 120);
    }, { passive: false });
  }

  L.registerView('scope', { title: '示波器', mount, show, hide, onEvent });
})();
