/* 网页终端：SSH（默认登录 NanoSDR root@192.168.2.1）与 PlutoSDR 串口控制台。基于 xterm.js（本地 static/vendor）。 */
(() => {
  'use strict';
  const L = window.Lab;
  const T = {
    box: null, term: null, fit: null, sid: null, es: null, offset: 0, sessions: [], kind: 'ssh',
    sendQ: '', sending: false, retry: 0, console: null,
  };
  const q = (sel) => T.box.querySelector(sel);

  function template() {
    return `
      <div class="card-head"><h2>终端</h2>
        <div class="head-tools">
          <div class="seg" data-tm-kind><button type="button" data-v="ssh">SSH</button><button type="button" data-v="serial">串口控制台</button></div>
        </div></div>
      <div class="tm-conn" data-tm-for="ssh">
        <input type="text" data-tm-f="user" placeholder="root" style="width:90px" aria-label="用户名" spellcheck="false">
        <span class="tm-at">@</span>
        <input type="text" data-tm-f="host" placeholder="192.168.2.1" style="width:150px" aria-label="主机" spellcheck="false">
        <input type="password" data-tm-f="password" placeholder="密码（默认用连接设置里的）" style="width:200px" aria-label="密码" autocomplete="off">
        <button type="button" class="btn btn-primary btn-sm" data-tm="open">连接 SSH</button>
      </div>
      <div class="tm-conn hidden" data-tm-for="serial">
        <input type="text" data-tm-f="path" placeholder="/dev/ttyACM0" style="width:220px" aria-label="串口" spellcheck="false">
        <select data-tm-f="baud" aria-label="波特率">${[115200, 57600, 38400, 9600].map((b) => `<option value="${b}">${b}</option>`).join('')}</select>
        <button type="button" class="btn btn-primary btn-sm" data-tm="open">打开串口</button>
      </div>
      <div class="tm-tabs" data-tm-tabs></div>
      <div class="tm-screen" data-tm-screen><div class="tm-empty">还没有终端会话。SSH 默认登录 root@192.168.2.1（密码 analog）；串口控制台是板子 USB 口上的 PlutoSDR Serial Console（115200 8N1，打开后按回车出现 login）。</div></div>
      <p class="hint">终端运行在本机后台：关闭网页后会话仍保留，回来可继续；点标签上的 × 断开。复制：选中文字后 Ctrl+Shift+C；粘贴：Ctrl+Shift+V 或右键。</p>`;
  }

  function b64bytes(s) {
    const bin = atob(s);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function ensureTerm() {
    if (T.term) return true;
    if (!window.Terminal) { L.toast('终端组件（xterm.js）没有加载成功', 'error'); return false; }
    const scr = q('[data-tm-screen]');
    scr.innerHTML = '';
    T.term = new window.Terminal({
      fontFamily: 'ui-monospace, "JetBrains Mono", "Cascadia Mono", "Noto Sans Mono CJK SC", monospace',
      fontSize: 13, lineHeight: 1.15, cursorBlink: true, scrollback: 5000, allowProposedApi: false,
      theme: { background: '#0b0e13', foreground: '#d6dde6', cursor: '#f2c522', selectionBackground: '#3a4a63' },
    });
    if (window.FitAddon) { T.fit = new window.FitAddon.FitAddon(); T.term.loadAddon(T.fit); }
    T.term.open(scr);
    T.term.onData((d) => send(d));
    T.term.onResize(({ cols, rows }) => {
      if (T.sid) L.post(`/api/term/${T.sid}/resize`, { cols, rows }).catch(() => {});
    });
    T.term.attachCustomKeyEventHandler((e) => {
      if (e.type === 'keydown' && e.ctrlKey && e.shiftKey && (e.key === 'C' || e.key === 'c')) {
        const sel = T.term.getSelection();
        if (sel && navigator.clipboard) navigator.clipboard.writeText(sel).catch(() => {});
        return false;
      }
      if (e.type === 'keydown' && e.ctrlKey && e.shiftKey && (e.key === 'V' || e.key === 'v')) {
        if (navigator.clipboard) navigator.clipboard.readText().then((t) => t && send(t)).catch(() => {});
        return false;
      }
      return true;
    });
    scr.addEventListener('contextmenu', (e) => {
      if (!navigator.clipboard || !T.sid) return;
      e.preventDefault();
      const sel = T.term.getSelection();
      if (sel) navigator.clipboard.writeText(sel).catch(() => {});
      else navigator.clipboard.readText().then((t) => t && send(t)).catch(() => {});
    });
    new ResizeObserver(() => fit()).observe(scr);
    fit();
    return true;
  }

  function fit() {
    if (!T.fit || !T.box || T.box.offsetParent === null) return;
    try { T.fit.fit(); } catch (_) { /* ignore */ }
  }

  function send(d) {
    if (!T.sid) return;
    T.sendQ += d;
    if (!T.sending) flush();
  }

  async function flush() {
    T.sending = true;
    while (T.sendQ && T.sid) {
      const d = T.sendQ;
      T.sendQ = '';
      try { await L.post(`/api/term/${T.sid}/input`, { data: d }); } catch (e) {
        T.sendQ = '';
        if (T.term) T.term.write(`\r\n\x1b[31m[${e.message}]\x1b[0m\r\n`);
      }
    }
    T.sending = false;
  }

  function detach() {
    if (T.es) { T.es.close(); T.es = null; }
    T.sid = null;
  }

  function listen() {
    if (T.es) T.es.close();
    const sid = T.sid;
    const es = new EventSource(`/api/term/${sid}/stream?offset=${T.offset}`);
    T.es = es;
    es.addEventListener('data', (e) => {
      const d = JSON.parse(e.data);
      T.offset = d.o;
      T.retry = 0;
      T.term.write(b64bytes(d.d));
    });
    es.addEventListener('exit', (e) => {
      es.close();
      if (T.es === es) T.es = null;
      T.term.write(`\r\n\x1b[33m[${JSON.parse(e.data).text}]\x1b[0m\r\n`);
      refresh();
    });
    es.onerror = () => {          // 自己按偏移重连，避免 EventSource 从头重放
      es.close();
      if (T.es !== es || T.sid !== sid) return;
      T.es = null;
      T.retry = Math.min(T.retry + 1, 6);
      setTimeout(() => { if (T.sid === sid && !T.es) listen(); }, 500 * T.retry);
    };
  }

  function attach(sid) {
    if (!ensureTerm()) return;
    detach();
    T.sid = sid;
    T.offset = 0;
    T.term.reset();
    fit();
    L.post(`/api/term/${sid}/resize`, { cols: T.term.cols, rows: T.term.rows }).catch(() => {});
    listen();
    renderTabs();
    T.term.focus();
  }

  function renderTabs() {
    const box = q('[data-tm-tabs]');
    box.innerHTML = T.sessions.map((s) => `
      <div class="tm-tab ${s.id === T.sid ? 'active' : ''} ${s.alive ? '' : 'dead'}" data-tm-sid="${s.id}" role="button" tabindex="0">
        <span class="led ${s.alive ? 'online' : 'offline'}"></span><span>${L.esc(s.title)}</span>
        <button type="button" class="tm-x" data-tm-close="${s.id}" title="${s.alive ? '断开' : '移除'}" aria-label="断开">×</button>
      </div>`).join('');
  }

  async function refresh() {
    try {
      const d = await L.api('/api/term');
      T.sessions = d.sessions;
      T.console = d.console;
      const p = q('[data-tm-f="path"]');
      if (!p.value && d.console) p.value = d.console;
      renderTabs();
    } catch (_) { /* ignore */ }
  }

  function syncKind() {
    T.box.querySelectorAll('[data-tm-kind] button').forEach((b) => b.classList.toggle('active', b.dataset.v === T.kind));
    T.box.querySelectorAll('[data-tm-for]').forEach((el) => el.classList.toggle('hidden', el.dataset.tmFor !== T.kind));
  }

  async function open(btn) {
    if (!ensureTerm()) return;
    fit();
    const body = { kind: T.kind, cols: T.term.cols, rows: T.term.rows };
    if (T.kind === 'ssh') {
      const dev = L.device('sdr');
      const c = (dev && dev.conn) || {};
      body.host = q('[data-tm-f="host"]').value.trim() || (c.type === 'sim' ? '' : c.host) || '';
      body.user = q('[data-tm-f="user"]').value.trim() || c.ssh_user || 'root';
      const pw = q('[data-tm-f="password"]').value;
      if (pw) body.password = pw;
    } else {
      body.path = q('[data-tm-f="path"]').value.trim();
      body.baud = parseInt(q('[data-tm-f="baud"]').value, 10);
    }
    const r = await L.run(btn, () => L.post('/api/term/open', body, { timeout: 15000 }));
    if (!r) return;
    await refresh();
    attach(r.session.id);
  }

  function bind() {
    T.box.addEventListener('click', async (e) => {
      const kb = e.target.closest('[data-tm-kind] button');
      if (kb) { T.kind = kb.dataset.v; syncKind(); return; }
      const cl = e.target.closest('[data-tm-close]');
      if (cl) {
        e.stopPropagation();
        const sid = cl.dataset.tmClose;
        const s = T.sessions.find((x) => x.id === sid);
        if (s && s.alive) await L.post(`/api/term/${sid}/close`, {}).catch(() => {});
        if (T.sid === sid) detach();
        await refresh();
        if (!T.sid && T.term) T.term.reset();
        return;
      }
      const tab = e.target.closest('[data-tm-sid]');
      if (tab) { if (tab.dataset.tmSid !== T.sid) attach(tab.dataset.tmSid); else if (T.term) T.term.focus(); return; }
      const b = e.target.closest('[data-tm="open"]');
      if (b) open(b);
    });
    T.box.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.dataset.tmF) { e.preventDefault(); open(T.box.querySelector(`[data-tm-for="${T.kind}"] [data-tm="open"]`)); }
    });
  }

  function init(box) {
    T.box = box;
    box.innerHTML = template();
    syncKind();
    bind();
    refresh().then(() => {
      const alive = T.sessions.filter((s) => s.alive);
      if (alive.length) attach(alive[alive.length - 1].id);
    });
  }

  function syncDefaults() {
    const dev = L.device('sdr');
    if (!dev || !T.box) return;
    const c = dev.conn || {};
    const h = q('[data-tm-f="host"]'), u = q('[data-tm-f="user"]');
    if (!h.value && c.type !== 'sim') h.placeholder = c.host || '192.168.2.1';
    if (!u.value) u.placeholder = c.ssh_user || 'root';
  }

  function focus() {
    if (!T.box) return;
    T.box.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (T.sid && T.term) T.term.focus();
    else if (!T.sessions.some((s) => s.alive)) open(T.box.querySelector(`[data-tm-for="${T.kind}"] [data-tm="open"]`));
  }

  window.SdrTerm = { init, fit, focus, refresh, syncDefaults };
})();
