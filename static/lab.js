/* 调试中心公共框架：页面切换、设备事件流、通用工具、连接设置、SCPI 终端、总览页 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const views = {};          // id → { title, mount, show, hide, onEvent, mounted, el }
  const listeners = {};      // event → [fn]
  const devices = {};        // id → 最新状态
  let current = null;
  let labSim = false;
  let jointState = null;

  // ------------------------------------------------------------------
  // 工具
  // ------------------------------------------------------------------
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function h(html) {
    const t = document.createElement('template');
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }

  const SI = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p']];
  function fmtSI(v, unit = '', digits = 4) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    if (v === 0) return '0 ' + unit;
    const a = Math.abs(v);
    let p = (unit === 'Hz' && a >= 1e12 ? [1e12, 'T'] : null) || SI.find(([m]) => a >= m * 0.9995) || SI[SI.length - 1];
    if (unit === '%' || unit === 'dB' || unit === '°') p = [1, ''];
    const x = v / p[0];
    const int = Math.floor(Math.log10(Math.abs(x) || 1)) + 1;
    const dec = Math.max(0, digits - Math.max(int, 1));
    return x.toFixed(dec) + ' ' + p[1] + unit;
  }

  // "1k" "2.5M" "100m" "10u" "1e-3" → 数值
  function parseSI(text) {
    if (typeof text === 'number') return text;
    const s = String(text || '').trim().replace(/\s+/g, '').replace(/(Hz|V|s|Ω|ohm|pp)$/i, '');
    const m = s.match(/^([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)([GMkKmuµnp]?)$/);
    if (!m) return NaN;
    const mul = { G: 1e9, M: 1e6, k: 1e3, K: 1e3, '': 1, m: 1e-3, u: 1e-6, 'µ': 1e-6, n: 1e-9, p: 1e-12 }[m[2]];
    return parseFloat(m[1]) * mul;
  }

  async function api(path, opts = {}) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), opts.timeout || 15000);
    try {
      const res = await fetch(path, { signal: ctrl.signal, ...opts });
      let data = null;
      const ct = res.headers.get('Content-Type') || '';
      if (ct.includes('json')) { try { data = await res.json(); } catch (_) { /* ignore */ } }
      if (!res.ok || (data && data.ok === false)) {
        const e = new Error((data && data.error) || `请求失败 (HTTP ${res.status})`);
        e.code = data && data.code;
        throw e;
      }
      return data;
    } catch (err) {
      if (err.name === 'AbortError') throw new Error('请求超时');
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }
  const post = (path, body, opts = {}) => api(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}), ...opts });

  function toast(msg, kind = 'info', ms = 3200) {
    const stack = $('toastStack');
    if (!stack) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (kind === 'error' ? 'error' : kind === 'ok' ? 'ok' : '');
    el.textContent = msg;
    const close = () => { el.classList.add('leaving'); setTimeout(() => el.remove(), 230); };
    el.addEventListener('click', close);
    stack.appendChild(el);
    while (stack.children.length > 4) stack.firstChild.remove();
    setTimeout(close, kind === 'error' ? Math.max(ms, 5000) : ms);
  }

  async function busy(btn, fn) {
    if (!btn) return fn();
    if (btn.classList.contains('is-busy')) return undefined;
    const was = btn.disabled;
    btn.classList.add('is-busy');
    btn.disabled = true;
    try { return await fn(); } finally { btn.classList.remove('is-busy'); btn.disabled = was; }
  }

  // 统一的出错提示
  async function run(btn, fn, okMsg) {
    try {
      const r = await busy(btn, fn);
      if (okMsg) toast(okMsg, 'ok');
      return r;
    } catch (e) {
      toast(e.message, 'error');
      return undefined;
    }
  }

  function confirmBox(text, { title = '确认操作', ok = '确认' } = {}) {
    return new Promise((resolve) => {
      const layer = $('confirmLayer');
      $('confirmTitle').textContent = title;
      $('confirmText').textContent = text;
      $('confirmOk').textContent = ok;
      layer.classList.remove('hidden');
      const done = (v) => {
        layer.classList.add('hidden');
        $('confirmOk').removeEventListener('click', yes);
        $('confirmCancel').removeEventListener('click', no);
        resolve(v);
      };
      const yes = () => done(true);
      const no = () => done(false);
      $('confirmOk').addEventListener('click', yes);
      $('confirmCancel').addEventListener('click', no);
    });
  }

  const isTyping = (el) => !!el && (['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) || el.isContentEditable);

  // 画布颜色从 CSS 变量取，主题切换后自动跟随
  function cssVar(name, el = document.documentElement) {
    return getComputedStyle(el).getPropertyValue(name).trim();
  }

  // 高 DPI 画布：返回 { ctx, w, h }（CSS 像素）
  function fitCanvas(canvas) {
    const r = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(r.width)), hh = Math.max(1, Math.round(r.height));
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(hh * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(hh * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h: hh };
  }

  // ------------------------------------------------------------------
  // 事件
  // ------------------------------------------------------------------
  function on(event, fn) { (listeners[event] = listeners[event] || []).push(fn); }
  function emit(event, data) {
    for (const fn of listeners[event] || []) {
      try { fn(data); } catch (e) { console.error(e); }
    }
    for (const v of Object.values(views)) {
      if (v.mounted && v.onEvent) {
        try { v.onEvent(event, data); } catch (e) { console.error(e); }
      }
    }
  }

  let es = null;
  function connectStream() {
    if (es) es.close();
    es = new EventSource('/api/center/stream');
    es.addEventListener('devices', (e) => {
      const d = JSON.parse(e.data);
      labSim = !!d.lab_sim;
      for (const st of d.devices) devices[st.id] = st;
      jointState = d.joint || null;
      emit('devices', d.devices);
      renderNavLeds();
      renderHub();
    });
    es.addEventListener('device', (e) => {
      const st = JSON.parse(e.data);
      const prev = devices[st.id];
      devices[st.id] = st;
      emit('device', st);
      if (!prev || prev.state !== st.state || prev.message !== st.message || prev.busy !== st.busy) {
        renderNavLeds();
        renderHub();
      } else if (st.id === 'dmm') {
        renderHubDmm();
      }
    });
    for (const name of ['scope_settings', 'awg_settings', 'logic_capture', 'logic_state', 'psu_status', 'psu_program',
      'sdr_status', 'sdr_settings', 'can_frames', 'can_stats', 'can_cleared', 'vna_state', 'vna_points', 'scan_state', 'scan_points',
      'joint_state', 'joint_point', 'joint_log']) {
      es.addEventListener(name, (e) => {
        const d = JSON.parse(e.data);
        if (name === 'joint_state') { jointState = d; renderHubJoint(); }
        emit(name, d);
      });
    }
    es.onerror = () => { /* EventSource 自动重连 */ };
  }

  // ------------------------------------------------------------------
  // 页面切换
  // ------------------------------------------------------------------
  const NAV = [
    { id: 'hub', label: '总览' },
    { id: 'dmm', label: '万用表', dev: 'dmm' },
    { id: 'scope', label: '示波器', dev: 'scope' },
    { id: 'awg', label: '信号源', dev: 'awg' },
    { id: 'logic', label: '逻辑分析仪', dev: 'logic' },
    { id: 'psu', label: '电源', dev: 'psu' },
    { id: 'sdr', label: '软件无线电', dev: 'sdr' },
    { id: 'can', label: 'CAN 分析仪', dev: 'can' },
    { id: 'joint', label: '联合测量' },
    { id: 'calc', label: '工程计算' },
  ];

  function registerView(id, def) {
    views[id] = { ...def, mounted: false, el: $('view-' + id) };
    if (current === id) showView(id, true);
  }

  function showView(id, force = false) {
    if (!$('view-' + id)) id = 'hub';
    if (current === id && !force) return;
    const prev = current;
    current = id;
    document.querySelectorAll('.view').forEach((el) => el.classList.toggle('hidden', el.id !== 'view-' + id));
    document.querySelectorAll('.nav-tab').forEach((b) => {
      const on = b.dataset.view === id;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    document.body.dataset.view = id;
    if (prev && views[prev] && views[prev].mounted && views[prev].hide && prev !== id) views[prev].hide();
    const v = views[id];
    if (v) {
      if (!v.mounted) {
        v.mounted = true;
        if (v.mount) v.mount(v.el);
      }
      if (v.show) v.show();
    }
    const nav = NAV.find((n) => n.id === id);
    document.title = (nav && id !== 'hub' ? nav.label + ' · ' : '') + '仪器调试中心';
    if (location.hash !== '#/' + id) history.replaceState(null, '', '#/' + id);
    // 万用表页的画布在隐藏期间尺寸为 0，切回时让它重新计算
    if (id === 'dmm') requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
  }

  function renderNav() {
    const bar = $('navTabs');
    bar.innerHTML = NAV.map((n) => `
      <button type="button" class="nav-tab" role="tab" data-view="${n.id}" aria-selected="false">
        ${n.dev ? `<span class="led nav-led" data-led="${n.dev}"></span>` : ''}<span>${n.label}</span>
      </button>`).join('');
    bar.addEventListener('click', (e) => {
      const b = e.target.closest('.nav-tab');
      if (b) showView(b.dataset.view);
    });
  }

  function ledClass(st) {
    if (!st) return 'offline';
    if (st.state === 'online' || st.state === 'local') return st.sim ? 'online sim' : 'online';
    if (st.state === 'connecting') return 'connecting';
    if (st.state === 'error') return 'error';
    return 'offline';
  }

  function renderNavLeds() {
    document.querySelectorAll('[data-led]').forEach((el) => {
      const st = devices[el.dataset.led];
      el.className = 'led nav-led ' + ledClass(st);
      el.title = st ? stateText(st) : '未知';
    });
  }

  function stateText(st) {
    if (!st) return '未知';
    const base = { online: '在线', local: '在线（面板控制）', connecting: '连接中', error: '连接失败', offline: '未连接' }[st.state] || st.state;
    return base + (st.sim ? '（模拟）' : '');
  }

  // ------------------------------------------------------------------
  // 连接设置对话框
  // ------------------------------------------------------------------
  const CONN_LABEL = { auto: '自动识别', socketcan: 'SocketCAN 网卡', net: 'USB 网卡 / 网络', lan: 'LAN 网口', usb: 'USB', serial: '串口', sim: '模拟器', sigrok: 'sigrok 设备', file: '仅导入文件', dslogic: 'DSLogic' };

  async function openConnDialog(devId) {
    const st = devices[devId];
    if (!st) return;
    if (devId === 'dmm') {
      toast('万用表固定使用 USB（/dev/usbtmc*），可在万用表页「释放/恢复控制」或重新连接', 'info');
      return;
    }
    const layer = $('connLayer');
    const c = st.conn || {};
    const types = st.conn_types || ['usb', 'sim'];
    const extra = st.conn_fields || [];
    $('connTitle').textContent = `${st.model} 连接设置`;
    $('connBody').innerHTML = `
      <div class="seg seg-wide" id="connType">
        ${types.map((t) => `<button type="button" data-type="${t}" class="${c.type === t ? 'active' : ''}">${CONN_LABEL[t] || t}</button>`).join('')}
      </div>
      <div class="conn-fields" data-for="lan">
        <div class="form-row"><label for="connHost">IP 地址</label>
          <input id="connHost" type="text" value="${esc(c.host || '')}" placeholder="192.168.6.167 或 http://192.168.6.167/welcome.php" autocomplete="off"></div>
        <div class="form-row"><label for="connPort">SCPI 端口</label>
          <input id="connPort" type="number" min="1" max="65535" value="${esc(c.port || 5025)}"></div>
        <p class="hint">鼎阳示波器原始 SCPI 套接字端口为 5025。可直接粘贴仪器网页地址，会自动取出 IP。</p>
      </div>
      <div class="conn-fields" data-for="usb">
        <div class="form-row"><label for="connUsb">USB 设备</label>
          <select id="connUsb"><option value="">自动识别（按厂商 VID）</option></select></div>
        <button type="button" class="btn btn-ghost btn-sm" id="connUsbScan">重新扫描 USB</button>
        <p class="hint" id="connUsbHint">需要内核 usbtmc 驱动，且当前用户可读写 /dev/usbtmc*。</p>
      </div>
      <div class="conn-fields" data-for="serial">
        <div class="form-row"><label for="connSerial">串口</label>
          <select id="connSerial"></select></div>
        <div class="form-row"><label for="connBaud">波特率</label>
          <select id="connBaud">${[9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600].map((b) => `<option value="${b}" ${Number(c.baud || 115200) === b ? 'selected' : ''}>${b}</option>`).join('')}</select></div>
        <button type="button" class="btn btn-ghost btn-sm" id="connSerialScan">重新扫描串口</button>
        <p class="hint" id="connSerialHint">8 数据位、无校验、1 停止位，SCPI 命令以换行结尾。波特率需与仪器 I/O 设置一致；串口速率低，实时波形请选 1k 点。</p>
      </div>
      <div class="conn-fields" data-for="sim">
        <p class="hint">模拟器在没有实物时提供完整界面与联合测量演示：信号源输出经虚拟 RC 低通接到示波器 C2。</p>
      </div>
      ${extra.map((f) => f.note ? `
      <div class="conn-fields" data-for="${f.for || ''}"><p class="hint">${esc(f.note)}</p></div>` : `
      <div class="conn-fields" data-for="${f.for || ''}">
        <div class="form-row"><label for="connX_${f.key}">${esc(f.label)}</label>
          ${f.options
            ? `<select id="connX_${f.key}" data-extra="${f.key}">${f.options.map((o) => `<option value="${esc(o.value)}" ${String(c[f.key] || '') === String(o.value) ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`
            : `<input id="connX_${f.key}" data-extra="${f.key}" type="${f.secret ? 'password' : 'text'}" autocomplete="off" value="${esc(c[f.key] || '')}" placeholder="${esc(f.placeholder || '')}">`}
        </div>
        ${f.hint ? `<p class="hint">${esc(f.hint)}</p>` : ''}
      </div>`).join('')}
      <label class="switch-row"><input type="checkbox" class="switch" id="connAuto" ${c.autoconnect ? 'checked' : ''}> 断线后自动重连</label>
      ${labSim ? '<p class="hint warn-text">当前以 LAB_SIM=1 启动：所有仪器强制使用模拟器，设置不会保存。</p>' : ''}
    `;
    let type = c.type || types[0];
    const syncType = () => {
      $('connBody').querySelectorAll('#connType button').forEach((b) => b.classList.toggle('active', b.dataset.type === type));
      $('connBody').querySelectorAll('.conn-fields').forEach((el) => {
        const f = el.dataset.for;
        el.classList.toggle('hidden', !!f && !f.split(',').includes(type));
      });
    };
    $('connType').addEventListener('click', (e) => {
      const b = e.target.closest('button');
      if (b) { type = b.dataset.type; syncType(); }
    });
    const scan = async () => {
      try {
        const d = await api('/api/center/usb');
        const sel = $('connUsb');
        const cur = c.usb_path || '';
        sel.innerHTML = '<option value="">自动识别（按厂商 VID）</option>' + d.devices.map((u) => {
          const isDmm = u.vid === '1334';
          const note = isDmm ? '（万用表专用）' : (u.accessible ? '' : '（无权限）');
          const dis = isDmm && u.path !== cur ? ' disabled' : '';
          return `<option value="${esc(u.path)}" ${u.path === cur ? 'selected' : ''}${dis}>${esc(u.path)} · ${esc(u.vendor)} ${esc(u.product || '')}${note}</option>`;
        }).join('');
        if (cur && !d.devices.some((u) => u.path === cur)) sel.insertAdjacentHTML('beforeend', `<option value="${esc(cur)}" selected>${esc(cur)}（未找到）</option>`);
        $('connUsbHint').textContent = d.devices.length ? `发现 ${d.devices.length} 个 USBTMC 设备。` : '没有发现 USBTMC 设备（未插入或没有 usbtmc 驱动）。';
      } catch (e) { $('connUsbHint').textContent = 'USB 扫描失败：' + e.message; }
    };
    $('connUsbScan').addEventListener('click', scan);
    const scanSerial = async () => {
      try {
        const d = await api('/api/center/serial');
        const cur = c.serial_path || '';
        const sel = $('connSerial');
        sel.innerHTML = d.ports.map((p) => `<option value="${esc(p.path)}" ${p.path === cur ? 'selected' : ''}>${esc(p.path)}${p.by_id ? ' · ' + esc(p.name) : ''}${p.accessible ? '' : '（无权限）'}</option>`).join('')
          || '<option value="">（没有发现串口）</option>';
        if (cur && !d.ports.some((p) => p.path === cur)) sel.insertAdjacentHTML('afterbegin', `<option value="${esc(cur)}" selected>${esc(cur)}（未找到）</option>`);
      } catch (e) { $('connSerialHint').textContent = '串口扫描失败：' + e.message; }
    };
    $('connSerialScan').addEventListener('click', scanSerial);
    syncType();
    scan();
    scanSerial();
    layer.classList.remove('hidden');
    $('connSave').onclick = () => run($('connSave'), async () => {
      const body = { type, autoconnect: $('connAuto').checked };
      if (type === 'lan') { body.host = $('connHost').value; body.port = parseInt($('connPort').value, 10) || 5025; }
      if (type === 'usb') body.usb_path = $('connUsb').value;
      if (type === 'serial') { body.serial_path = $('connSerial').value; body.baud = parseInt($('connBaud').value, 10); }
      $('connBody').querySelectorAll('[data-extra]').forEach((el) => { body[el.dataset.extra] = el.value; });
      await post(`/api/center/devices/${devId}/config`, body);
      layer.classList.add('hidden');
      try { await post(`/api/center/devices/${devId}/connect`, {}, { timeout: 20000 }); toast(`${st.model} 已连接`, 'ok'); } catch (e) { toast(`已保存，连接失败：${e.message}`, 'error'); }
    });
  }

  function closeLayer(id) { $(id).classList.add('hidden'); }

  // ------------------------------------------------------------------
  // SCPI 终端
  // ------------------------------------------------------------------
  const term = { dev: null, seq: 0, timer: 0, history: [], hpos: -1 };

  function openConsole(devId) {
    const st = devices[devId];
    term.dev = devId;
    term.seq = 0;
    $('termTitle').textContent = `SCPI 终端 · ${st ? st.model : devId}`;
    $('termLog').innerHTML = '';
    $('termLayer').classList.remove('hidden');
    $('termInput').focus();
    pullConsole();
    clearInterval(term.timer);
    term.timer = setInterval(pullConsole, 1000);
  }

  async function pullConsole() {
    if (!term.dev || $('termLayer').classList.contains('hidden')) { clearInterval(term.timer); return; }
    try {
      const d = await api(`/api/center/devices/${term.dev}/console?since=${term.seq}`);
      const log = $('termLog');
      const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
      for (const e of d.entries) {
        term.seq = Math.max(term.seq, e.seq);
        const time = new Date(e.t * 1000).toLocaleTimeString('zh-CN', { hour12: false });
        log.insertAdjacentHTML('beforeend', `<div class="term-line term-${e.dir}"><span class="term-t">${time}</span><span class="term-d">${{ tx: '→', rx: '←', err: '!' }[e.dir] || ''}</span><span class="term-x">${esc(e.text)}</span></div>`);
      }
      while (log.children.length > 400) log.firstChild.remove();
      if (stick) log.scrollTop = log.scrollHeight;
    } catch (_) { /* 忽略 */ }
  }

  async function sendConsole() {
    const inp = $('termInput');
    const cmd = inp.value.trim();
    if (!cmd || !term.dev) return;
    term.history.unshift(cmd);
    term.history = term.history.slice(0, 50);
    term.hpos = -1;
    inp.value = '';
    try {
      await post(`/api/center/devices/${term.dev}/scpi`, { command: cmd }, { timeout: 10000 });
    } catch (e) {
      $('termLog').insertAdjacentHTML('beforeend', `<div class="term-line term-err"><span class="term-t"></span><span class="term-d">!</span><span class="term-x">${esc(e.message)}</span></div>`);
    }
    pullConsole();
  }

  // ------------------------------------------------------------------
  // 设备卡片（总览页与各仪器页头部共用）
  // ------------------------------------------------------------------
  function connText(st) {
    if (!st) return '';
    const c = st.conn || {};
    if (st.id === 'dmm') return st.device_path || 'USB';
    if (c.type === 'lan') return `LAN ${c.host}:${c.port}`;
    if (c.type === 'net') return `网络 ${c.host}:${c.port}`;
    if (c.type === 'usb') return `USB ${c.usb_path || '自动识别'}`;
    if (c.type === 'serial') return `串口 ${c.serial_path || '?'} @ ${c.baud || 115200}`;
    if (c.type === 'sim') return '模拟器';
    if (c.type === 'auto') return '自动识别' + (st.extra && st.extra.hw ? ' · ' + st.extra.hw : '');
    if (c.type === 'socketcan') return `SocketCAN ${c.iface || '?'}`;
    return CONN_LABEL[c.type] || c.type || '';
  }

  function deviceBar(devId, { actions = '' } = {}) {
    return `
      <div class="devbar" data-devbar="${devId}">
        <span class="led" data-devled></span>
        <div class="devbar-main">
          <div class="devbar-title"><strong data-devmodel></strong><span class="devbar-vendor" data-devvendor></span></div>
          <div class="devbar-msg" data-devmsg></div>
        </div>
        <div class="devbar-actions">
          ${actions}
          <button type="button" class="btn btn-ghost btn-sm" data-devact="console" title="SCPI 终端">终端</button>
          <button type="button" class="btn btn-ghost btn-sm" data-devact="config">连接设置</button>
          <button type="button" class="btn btn-sm" data-devact="toggle">连接</button>
        </div>
      </div>`;
  }

  function updateDeviceBars() {
    document.querySelectorAll('[data-devbar]').forEach((bar) => {
      const st = devices[bar.dataset.devbar];
      if (!st) return;
      bar.querySelector('[data-devled]').className = 'led ' + ledClass(st);
      bar.querySelector('[data-devmodel]').textContent = st.model;
      bar.querySelector('[data-devvendor]').textContent = st.vendor + ' · ' + connText(st);
      const msg = st.state === 'online' && st.idn ? st.idn : st.message;
      bar.querySelector('[data-devmsg]').textContent = (st.busy ? `【占用中：${st.busy}】` : '') + (msg || '') + (st.warning ? ' ⚠ ' + st.warning : '');
      const t = bar.querySelector('[data-devact="toggle"]');
      const onl = st.state === 'online';
      const active = onl || st.state === 'local';
      t.textContent = active ? '断开' : st.state === 'connecting' ? '连接中…' : '连接';
      t.classList.toggle('btn-primary', !active);
      const cons = bar.querySelector('[data-devact="console"]');
      if (cons) {
        cons.disabled = st.kind === 'logic' || (!onl && st.kind !== 'sdr');
        if (st.kind === 'sdr') cons.title = 'SSH / 串口终端';
      }
    });
  }

  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-devact]');
    if (!b) return;
    const bar = b.closest('[data-devbar]');
    const devId = bar ? bar.dataset.devbar : b.dataset.dev;
    const st = devices[devId];
    const act = b.dataset.devact;
    if (act === 'config') openConnDialog(devId);
    else if (act === 'console') {
      if (st && st.kind === 'sdr') { showView('sdr'); emit('sdr-terminal', {}); } else openConsole(devId);
    }
    else if (act === 'open') showView(b.dataset.view || devId);
    else if (act === 'web') { if (st && st.extra && st.extra.web_url) window.open(st.extra.web_url, '_blank', 'noopener'); }
    else if (act === 'toggle') {
      if (!st) return;
      if ((st.state === 'online' || st.state === 'local') && devId !== 'dmm') {
        run(b, () => post(`/api/center/devices/${devId}/disconnect`), `${st.model} 已断开`);
      } else {
        run(b, () => post(`/api/center/devices/${devId}/connect`, {}, { timeout: 20000 }), `${st.model} 已连接`);
      }
    }
  });
  on('device', updateDeviceBars);
  on('devices', updateDeviceBars);

  // ------------------------------------------------------------------
  // 总览页
  // ------------------------------------------------------------------
  const HUB_CARDS = [
    { id: 'dmm', view: 'dmm', icon: 'dmm', desc: '6½ 位数字万用表 · USB USBTMC · 电压/电流/电阻/频率' },
    { id: 'scope', view: 'scope', icon: 'scope', desc: '4 通道 200 MHz 12-bit 示波器 · LAN 5025 / USB / 串口 · 协议解码' },
    { id: 'awg', view: 'awg', icon: 'awg', desc: '双通道 25 MHz 函数/任意波形发生器 · USB' },
    { id: 'logic', view: 'logic', icon: 'logic', desc: 'DSLogic Plus · 16 通道 · 最高 400 MHz · 150 种协议解码' },
    { id: 'psu', view: 'psu', icon: 'psu', desc: 'XY-SK120 数控升降压电源（0–36 V / 0–6 A，串口 Modbus）或固纬 GPD-3303S（2 × 0–32 V / 0–3.2 A + 固定 CH3，USB 虚拟串口），连接设置里选型号' },
    { id: 'can', view: 'can', icon: 'can', desc: 'CANable 全系列（1.0 / Pro / 2.0 / 2.5）自动识别 · slcan / candleLight · CAN 2.0 与 CAN FD · 收发 / 周期发送 / 记录回放' },
    { id: 'sdr', view: 'sdr', icon: 'sdr', desc: 'NanoSDR（Pluto 兼容）· AD9363 · 325–3800 MHz（可扩展 70–6000 MHz，10 MHz 起配上变频器）· 频谱 / 瀑布 / 监听 / SSH' },
  ];
  const ICONS = {
    dmm: '<rect x="5" y="2" width="14" height="20" rx="2"/><rect x="8" y="5" width="8" height="5" rx="1"/><circle cx="12" cy="16" r="2.5"/>',
    scope: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M5 14c2 0 2-6 4-6s2 8 4 8 2-5 4-5 1 2 2 2"/>',
    awg: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M5 12c1.5-4 3-4 4.5 0s3 4 4.5 0 3-4 4.5 0"/>',
    logic: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M5 9h3v-2h3v2h3v-2h5M5 15h4v2h4v-2h6"/>',
    psu: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M13 7l-3 5h4l-3 5"/>',
    can: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M3 10h3l2 4h3l2-4h3l2 4h3"/>',
    sdr: '<path d="M12 12v9M8.5 8.5a5 5 0 0 1 7 0M5.6 5.6a9 9 0 0 1 12.8 0"/><circle cx="12" cy="12" r="1.4"/>',
  };

  function renderHub() {
    updateDeviceBars();
    const grid = $('hubDevices');
    if (!grid) return;
    grid.innerHTML = HUB_CARDS.map((c) => {
      const st = devices[c.id];
      const onl = st && (st.state === 'online' || st.state === 'local');
      const web = st && st.extra && st.extra.web_url;
      return `
        <article class="card hub-dev ${onl ? 'is-online' : ''}" data-hubdev="${c.id}">
          <div class="hub-dev-head">
            <svg class="hub-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[c.icon]}</svg>
            <div class="hub-dev-title">
              <strong>${esc(st ? st.model : c.id)}</strong>
              <span>${esc(st ? st.vendor : '')}</span>
            </div>
            <span class="hub-state ${st ? ledClass(st) : 'offline'}"><span class="led ${st ? ledClass(st) : 'offline'}"></span>${esc(stateText(st))}</span>
          </div>
          <p class="hub-desc">${esc(c.desc)}</p>
          <dl class="hub-kv">
            <dt>连接</dt><dd>${esc(connText(st))}</dd>
            <dt>状态</dt><dd class="hub-msg">${esc(st ? (st.busy ? '占用中：' + st.busy : st.message) : '—')}</dd>
            ${st && st.idn ? `<dt>识别</dt><dd class="mono">${esc(st.idn)}</dd>` : ''}
            ${c.id === 'dmm' ? `<dt>读数</dt><dd class="mono" data-hubdmm>${esc(st && st.reading || '—')}</dd>` : ''}
            ${c.id === 'psu' && st && st.extra && st.extra.reading ? `<dt>输出</dt><dd class="mono">${esc(st.extra.reading)}${st.extra.output ? ` · ${esc(st.extra.mode || '')}` : ' · 关闭'}</dd>` : ''}
            ${c.id === 'sdr' && st && st.extra && st.extra.rx_lo && onl ? `<dt>接收</dt><dd class="mono">${(st.extra.rx_lo / 1e6).toFixed(3)} MHz · ${(st.extra.fs / 1e6).toFixed(2)} MS/s${st.extra.streaming ? ' · 接收中' : ''}</dd>` : ''}
            ${c.id === 'can' && st && st.extra && onl ? `<dt>总线</dt><dd class="mono">${st.extra.bitrate ? (st.extra.bitrate >= 1e6 ? st.extra.bitrate / 1e6 + ' Mbit/s' : Math.round(st.extra.bitrate / 100) / 10 + ' kbit/s') : '?'}${st.extra.fd ? ' / FD' : ''}${st.extra.listen_only ? ' · 只听' : ''}</dd>` : ''}
            ${c.id === 'scope' && st && st.extra && st.extra.trigger_status && onl ? `<dt>触发</dt><dd>${esc(st.extra.trigger_status)}</dd>` : ''}
          </dl>
          <div class="btn-row">
            <button type="button" class="btn btn-primary btn-sm" data-devact="open" data-dev="${c.id}" data-view="${c.view}">打开</button>
            ${c.id !== 'dmm' ? `<button type="button" class="btn btn-ghost btn-sm" data-devact="config" data-dev="${c.id}">连接设置</button>` : ''}
            <button type="button" class="btn btn-ghost btn-sm" data-devact="toggle" data-dev="${c.id}">${onl && c.id !== 'dmm' ? '断开' : (c.id === 'dmm' ? '重新连接' : '连接')}</button>
            ${web ? `<button type="button" class="btn btn-ghost btn-sm" data-devact="web" data-dev="${c.id}" title="${esc(web)}">仪器网页 ↗</button>` : ''}
          </div>
        </article>`;
    }).join('');
    const online = HUB_CARDS.filter((c) => devices[c.id] && ['online', 'local'].includes(devices[c.id].state)).length;
    $('hubSummary').textContent = `${online} / ${HUB_CARDS.length} 台在线` + (labSim ? ' · LAB_SIM 模拟模式' : '');
    renderHubJoint();
  }

  function renderHubDmm() {
    const el = document.querySelector('[data-hubdmm]');
    if (el && devices.dmm) el.textContent = devices.dmm.reading || '—';
  }

  function renderHubJoint() {
    const el = $('hubJoint');
    if (!el) return;
    const j = jointState;
    if (!j || !j.running) {
      el.innerHTML = `<p class="hint">当前没有运行中的联合测量任务。${j && j.last ? `上次：${esc(j.last.title)} · ${esc(j.last.message || '')}` : ''}</p>`;
      return;
    }
    const pct = j.total ? Math.round(j.done / j.total * 100) : 0;
    el.innerHTML = `
      <div class="hub-joint-run">
        <strong>${esc(j.title)}</strong><span class="mono">${j.done}/${j.total || '∞'}</span>
        <div class="progress"><span style="width:${pct}%"></span></div>
        <span class="hint-inline">${esc(j.message || '')}</span>
      </div>`;
  }

  // ------------------------------------------------------------------
  // 初始化
  // ------------------------------------------------------------------
  function init() {
    renderNav();
    // 终端
    $('termSend').addEventListener('click', sendConsole);
    $('termInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); sendConsole(); }
      else if (e.key === 'ArrowUp' && term.history.length) {
        term.hpos = Math.min(term.hpos + 1, term.history.length - 1);
        e.target.value = term.history[term.hpos]; e.preventDefault();
      } else if (e.key === 'ArrowDown') {
        term.hpos = Math.max(term.hpos - 1, -1);
        e.target.value = term.hpos >= 0 ? term.history[term.hpos] : ''; e.preventDefault();
      }
    });
    document.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', () => closeLayer(b.dataset.close)));
    ['connLayer', 'termLayer'].forEach((id) => $(id).addEventListener('click', (e) => { if (e.target.id === id) closeLayer(id); }));
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        for (const id of ['termLayer', 'connLayer']) {
          if (!$(id).classList.contains('hidden')) { closeLayer(id); e.stopPropagation(); return; }
        }
      }
      if (e.altKey && !e.ctrlKey && !e.metaKey && /^[1-9]$/.test(e.key)) {
        showView(NAV[parseInt(e.key, 10) - 1].id);
        e.preventDefault();
      }
    }, true);
    document.querySelectorAll('[data-goto]').forEach((b) => b.addEventListener('click', () => {
      showView(b.dataset.goto);
      if (b.dataset.recipe) emit('recipe', b.dataset.recipe);
    }));
    window.addEventListener('hashchange', () => showView((location.hash.match(/^#\/(\w+)/) || [])[1] || 'hub'));
    // 主题按钮（万用表页脚本里也监听同一个按钮，这里只广播事件）
    new MutationObserver(() => emit('theme', document.documentElement.dataset.theme))
      .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

    connectStream();
    api('/api/center/devices').then((d) => {
      labSim = !!d.lab_sim;
      for (const st of d.devices) devices[st.id] = st;
      jointState = d.joint || null;
      emit('devices', d.devices);
      renderNavLeds();
      renderHub();
    }).catch(() => {});
    showView((location.hash.match(/^#\/(\w+)/) || [])[1] || 'hub', true);
  }

  window.Lab = {
    $, h, esc, api, post, toast, busy, run, confirm: confirmBox, fmtSI, parseSI, isTyping, cssVar, fitCanvas,
    on, emit, registerView, showView, currentView: () => current,
    devices, device: (id) => devices[id], isOnline: (id) => !!devices[id] && devices[id].state === 'online',
    openConnDialog, openConsole, deviceBar, updateDeviceBars, stateText, ledClass,
    joint: () => jointState,
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
