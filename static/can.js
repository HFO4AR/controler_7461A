/* CAN 分析仪页：CANable（slcan / candleLight）、SocketCAN、模拟器 */
(() => {
  'use strict';
  const L = window.Lab;
  const F_EXT = 1, F_RTR = 2, F_FD = 4, F_BRS = 8, F_ERR = 32;
  const MAX_ROWS = 20000;
  const ROW_H = 22;
  const S = {
    el: null, visible: false, mode: 'ids', paused: false, follow: true,
    frames: [], skipped: 0, t0: null, ids: [], idsAt: 0, idsBusy: false, idsNow: 0,
    stats: null, caps: null, detected: null, filter: null, dir: '', timeMode: 'rel',
    scan: [], logs: [], perKey: '', logKey: '', raf: 0,
  };
  const q = (sel) => S.el.querySelector(sel);
  const esc = (s) => L.esc(s);
  const online = () => L.isOnline('can');

  const fmtId = (id, flags) => (flags & F_EXT ? id.toString(16).toUpperCase().padStart(8, '0') : id.toString(16).toUpperCase().padStart(3, '0'));
  const fmtData = (hex) => (hex || '').replace(/(..)(?=.)/g, '$1 ');
  const fmtRate = (b) => (!b ? '?' : b >= 1e6 ? `${b / 1e6} M` : `${+(b / 1e3).toFixed(3)} k`);
  const typeText = (flags) => (flags & F_ERR ? '错误' : flags & F_FD ? (flags & F_BRS ? 'FD·BRS' : 'FD') : flags & F_RTR ? '远程' : '数据') + (flags & F_EXT && !(flags & F_ERR) ? ' 扩展' : '');

  function template() {
    return `
    <div class="dev-page">
      ${L.deviceBar('can')}
      <div data-cn-cover class="offline-cover hidden"></div>
      <div class="dev-layout">
        <div class="dev-main">
          <section class="card cn-stats" data-cn-stats></section>
          <section class="card">
            <div class="card-head"><h2>报文</h2>
              <div class="head-tools cn-tools">
                <div class="seg" data-cn-mode><button type="button" data-v="ids" class="active">按 ID 汇总</button><button type="button" data-v="trace">实时流水</button></div>
                <input type="text" class="cn-filter" data-cn-filter placeholder="过滤 ID：100-1FF, 7E8, !0C9" title="逗号分隔；范围用 -；前加 ! 表示排除">
                <select data-cn-dir title="方向"><option value="">全部</option><option value="rx">接收</option><option value="tx">发送</option><option value="err">错误帧</option></select>
                <button type="button" class="btn btn-sm" data-cn="pause">暂停</button>
                <button type="button" class="btn btn-ghost btn-sm" data-cn="clear">清空</button>
                <a class="btn btn-ghost btn-sm" href="/api/can/export.csv" data-cn-export>导出 CSV</a>
              </div></div>
            <div class="cn-ids" data-cn-ids></div>
            <div class="cn-trace hidden" data-cn-trace>
              <div class="cn-trace-head"><span>#</span><span data-cn-timehdr title="点击切换：相对时间 / 绝对时间 / 与上一行间隔">时间 (s)</span><span>方向</span><span>ID</span><span>类型</span><span>DLC</span><span>数据</span></div>
              <div class="cn-trace-body" data-cn-body><div class="cn-trace-spacer" data-cn-spacer></div><div class="cn-trace-rows" data-cn-rows></div></div>
            </div>
            <p class="hint" data-cn-hint>点击某一行可把它的 ID 和数据填进右侧「发送」。数据字节变化后会高亮约 1 秒。</p>
          </section>
        </div>
        <aside class="dev-side sticky">
          <section class="card" data-cn-keep>
            <div class="card-head"><h2>设备</h2><button type="button" class="btn btn-ghost btn-sm" data-cn="scan">重新扫描</button></div>
            <div data-cn-scan><p class="hint">正在扫描…</p></div>
            <div class="btn-row"><button type="button" class="btn btn-ghost btn-sm" data-cn-use="auto">自动识别</button><button type="button" class="btn btn-ghost btn-sm" data-cn-use="sim">模拟器</button></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>总线</h2></div>
            <div class="form-row wide"><label>比特率</label><select data-cn-bus="bitrate"></select></div>
            <label class="switch-row"><input type="checkbox" class="switch" data-cn-bus="fd"> CAN FD</label>
            <div class="form-row wide hidden" data-cn-dbrow><label>数据段</label><select data-cn-bus="data_bitrate"></select></div>
            <label class="switch-row"><input type="checkbox" class="switch" data-cn-bus="listen_only"> 只听模式（不应答 ACK、不能发送）</label>
            <div class="btn-row"><button type="button" class="btn btn-primary" data-cn="bus">应用</button></div>
            <p class="hint" data-cn-capsHint></p>
          </section>
          <section class="card">
            <div class="card-head"><h2>发送</h2></div>
            <div class="form-row wide"><label>ID</label><input type="text" data-cn-tx="id" placeholder="十六进制，如 123" value="123" spellcheck="false"></div>
            <div class="form-row wide"><label>数据</label><input type="text" data-cn-tx="data" placeholder="11 22 33 44" value="11 22 33 44" spellcheck="false"></div>
            <div class="cn-flags">
              <label><input type="checkbox" data-cn-tx="ext"> 扩展帧</label>
              <label><input type="checkbox" data-cn-tx="rtr"> 远程帧</label>
              <label><input type="checkbox" data-cn-tx="fd"> FD</label>
              <label><input type="checkbox" data-cn-tx="brs"> BRS</label>
            </div>
            <div class="form-row wide hidden" data-cn-dlcrow><label>DLC</label><input type="number" min="0" max="8" value="8" data-cn-tx="dlc"></div>
            <div class="btn-row"><button type="button" class="btn btn-primary" data-cn="send">发送</button></div>
            <div class="cn-per-add">
              <div class="form-row wide"><label>周期</label><div class="num-input"><input type="number" min="1" value="100" data-cn-tx="period"><span class="unit">ms</span></div></div>
              <div class="form-row wide"><label>计数字节</label><select data-cn-tx="counter"><option value="">不自增</option>${[0, 1, 2, 3, 4, 5, 6, 7].map((i) => `<option value="${i}">第 ${i} 字节每次 +1</option>`).join('')}</select></div>
              <div class="btn-row"><button type="button" class="btn" data-cn="peradd">加入周期发送</button></div>
            </div>
            <p class="hint">回车即发送。终端里也可以输入 can-utils 写法：123#1122、18FEF100#00FF、123#R、123##1AABB（FD）。</p>
          </section>
          <section class="card">
            <div class="card-head"><h2>周期发送</h2><button type="button" class="btn btn-ghost btn-sm" data-cn="perclear">全部删除</button></div>
            <div data-cn-per><p class="hint">还没有周期发送的帧。</p></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>记录与回放</h2><button type="button" class="btn btn-sm" data-cn="rec">开始记录</button></div>
            <p class="hint" data-cn-recst>记录为 candump -l 格式（.log），可用 can-utils 的 canplayer、python-can 或 SavvyCAN 打开。</p>
            <div class="cn-replay-opts">
              <label><input type="checkbox" data-cn-rp="loop"> 循环</label>
              <label>速度 <select data-cn-rp="speed"><option value="0.5">0.5×</option><option value="1" selected>1×</option><option value="2">2×</option><option value="5">5×</option><option value="10">10×</option></select></label>
              <label>帧 <select data-cn-rp="dir"><option value="">全部</option><option value="R">仅接收</option><option value="T">仅发送</option></select></label>
            </div>
            <div data-cn-logs></div>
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
    syncTxFlags();
    setMode(S.mode);
  }

  function show() {
    S.visible = true;
    renderCover();
    loadStatus();
    loadScan();
    loadLogs();
    if (S.mode === 'ids') startIds();
    if (online() && !S.frames.length) loadFrames();
  }
  function hide() { S.visible = false; stopIds(); }

  function onEvent(ev, data) {
    if (ev === 'can_frames') {
      if (S.paused) return;
      for (const r of data.frames) S.frames.push(r);
      S.skipped += data.dropped || 0;
      if (S.frames.length > MAX_ROWS) S.frames.splice(0, S.frames.length - MAX_ROWS);
      if (S.t0 == null && S.frames.length) S.t0 = S.frames[0][1];
      if (S.visible && S.mode === 'trace') schedule();
    } else if (ev === 'can_stats') {
      S.stats = data;
      if (S.visible) { renderStats(); renderPeriodic(); renderRecord(); refreshIds(); }
    } else if (ev === 'can_cleared') {
      S.frames = []; S.skipped = 0; S.t0 = null; S.ids = [];
      if (S.visible) { renderIds(); schedule(); }
    } else if ((ev === 'device' && data.id === 'can') || ev === 'devices') {
      renderCover();
      if (S.visible && ev === 'device') loadStatus();
    }
  }

  function schedule() {
    if (S.raf) return;
    S.raf = requestAnimationFrame(() => { S.raf = 0; renderTrace(); });
  }

  // ------------------------------------------------------------------
  async function loadStatus() {
    try {
      const d = await L.api('/api/can/status');
      S.caps = d.caps; S.stats = d.stats; S.detected = d.detected;
      renderBus(d.device.conn);
      renderStats(); renderPeriodic(); renderRecord();
    } catch (_) { /* 忽略 */ }
  }

  async function loadFrames() {
    try {
      const d = await L.api('/api/can/frames?limit=5000');
      S.frames = d.frames; S.t0 = S.frames.length ? S.frames[0][1] : null;
      schedule();
    } catch (_) { /* 忽略 */ }
  }

  async function loadScan(btn) {
    const box = q('[data-cn-scan]');
    try {
      const d = await L.run(btn, () => L.api('/api/can/scan'));
      if (!d) return;
      S.scan = d.devices;
      const cur = (L.device('can') || {}).conn || {};
      box.innerHTML = S.scan.length ? S.scan.map((c, i) => {
        const where = c.kind === 'slcan' ? c.path : c.kind === 'socketcan' ? c.iface : '';
        const using = online() && ((c.kind === 'slcan' && S.detected && S.detected.path === c.path) || (c.kind === 'socketcan' && S.detected && S.detected.iface === c.iface));
        const link = c.link && c.link.kind === 'can' ? ` · ${c.link.up ? '已启用' : '未启用'}${c.link.bitrate ? ' ' + fmtRate(c.link.bitrate) : ''}${c.link.state ? ' ' + c.link.state : ''}` : '';
        return `<div class="cn-dev ${using ? 'using' : ''}">
          <div class="cn-dev-main"><strong>${esc(c.label)}</strong>
            <span class="mono">${esc(where)}${c.vid ? ` · ${esc(c.vid)}:${esc(c.pid)}` : ''}${c.fd ? ' · FD' : ''}${link}${c.accessible === false && c.kind === 'slcan' ? ' · 无权限' : ''}</span>
            ${c.hint ? `<span class="warn-text">${esc(c.hint)}</span>` : ''}</div>
          ${c.kind !== 'hint' ? `<button type="button" class="btn btn-sm ${using ? '' : 'btn-primary'}" data-cn-pick="${i}">${using ? '使用中' : '使用'}</button>` : ''}
        </div>`;
      }).join('') : `<p class="hint">没有发现 CANable。slcan 固件会出现 /dev/ttyACM*（用户需在 dialout 组），candleLight 固件会出现 can0 网卡。当前连接方式：${esc(cur.type === 'auto' ? '自动识别' : cur.type || '')}</p>`;
    } catch (e) { box.innerHTML = `<p class="hint warn-text">扫描失败：${esc(e.message)}</p>`; }
  }

  async function loadLogs() {
    try { const d = await L.api('/api/can/logs'); S.logs = d.logs; renderLogs(); } catch (_) { /* 忽略 */ }
  }

  // ID 汇总表跟着服务端每 0.5 s 一次的 can_stats 刷新，不另开定时器
  async function refreshIds() {
    if (!S.visible || S.mode !== 'ids' || S.paused || S.idsBusy || !online()) return;
    S.idsBusy = true;
    try { const d = await L.api('/api/can/ids'); S.ids = d.ids; S.idsNow = d.now; renderIds(); } catch (_) { /* 忽略 */ } finally { S.idsBusy = false; }
  }
  function startIds() { refreshIds(); }
  function stopIds() { /* 由 can_stats 驱动，无需停止 */ }

  // ------------------------------------------------------------------
  function parseFilter(text) {
    const inc = [], exc = [];
    for (let part of String(text || '').split(/[,，\s]+/)) {
      if (!part) continue;
      const neg = part.startsWith('!');
      if (neg) part = part.slice(1);
      const m = part.match(/^([0-9a-f]{1,8})(?:-([0-9a-f]{1,8}))?$/i);
      if (!m) continue;
      const a = parseInt(m[1], 16), b = m[2] ? parseInt(m[2], 16) : a;
      (neg ? exc : inc).push([Math.min(a, b), Math.max(a, b)]);
    }
    return inc.length || exc.length ? { inc, exc } : null;
  }
  function pass(id, flags, dir) {
    if (S.dir && dir !== S.dir) return false;
    const f = S.filter;
    if (!f || flags & F_ERR) return true;
    if (f.exc.some(([a, b]) => id >= a && id <= b)) return false;
    return !f.inc.length || f.inc.some(([a, b]) => id >= a && id <= b);
  }

  function renderIds() {
    const box = q('[data-cn-ids]');
    if (!box || S.mode !== 'ids') return;
    const rows = S.ids.filter((e) => pass(e.id, e.flags, S.dir === 'err' ? 'err' : e.dir));
    if (!rows.length) {
      box.innerHTML = `<p class="hint cn-empty">${online() ? '还没有收到报文。检查比特率是否与总线一致、CAN_H / CAN_L 接线和 120 Ω 终端电阻。' : '未连接。'}</p>`;
      return;
    }
    const now = S.idsNow || Date.now() / 1000;
    box.innerHTML = `<table class="cn-table"><thead><tr><th>ID</th><th>类型</th><th>DLC</th><th class="cn-data">数据</th><th>次数</th><th>周期</th><th>距今</th></tr></thead><tbody>${rows.map((e) => {
      const bytes = [];
      for (let k = 0; k * 2 < e.data.length; k++) {
        const hot = e.changed[k] && now - e.changed[k] < 1.0;
        bytes.push(`<span class="${hot ? 'hot' : ''}">${e.data.substr(k * 2, 2)}</span>`);
      }
      const ago = now - e.t;
      return `<tr data-cn-row="${fmtId(e.id, e.flags)}" data-ext="${e.flags & F_EXT ? 1 : 0}" data-fd="${e.flags & F_FD ? 1 : 0}" data-brs="${e.flags & F_BRS ? 1 : 0}" data-rtr="${e.flags & F_RTR ? 1 : 0}" data-data="${e.data}" data-dlc="${e.dlc}" class="${e.dir === 'tx' ? 'tx' : ''} ${ago > 2 && e.period && ago > e.period * 5 ? 'stale' : ''}">
        <td class="mono">${fmtId(e.id, e.flags)}</td><td>${typeText(e.flags)}${e.dir === 'tx' ? ' ↑' : ''}</td><td>${e.dlc}</td>
        <td class="cn-data mono">${bytes.join(' ')}</td><td class="mono">${e.count}</td>
        <td class="mono">${e.period != null ? (e.period * 1000).toFixed(e.period < 0.1 ? 1 : 0) + ' ms' : '—'}</td>
        <td class="mono">${ago < 60 ? ago.toFixed(1) + ' s' : Math.round(ago / 60) + ' 分'}</td></tr>`;
    }).join('')}</tbody></table>`;
  }

  function visibleFrames() {
    if (!S.filter && !S.dir) return S.frames;
    return S.frames.filter((r) => pass(r[3], r[4], r[2]));
  }

  function renderTrace() {
    if (S.mode !== 'trace' || !S.el) return;
    const rowsAll = visibleFrames();
    const body = q('[data-cn-body]');
    q('[data-cn-spacer]').style.height = `${rowsAll.length * ROW_H}px`;
    if (S.follow) body.scrollTop = body.scrollHeight;
    const first = Math.max(0, Math.floor(body.scrollTop / ROW_H) - 5);
    const n = Math.ceil(body.clientHeight / ROW_H) + 10;
    const slice = rowsAll.slice(first, first + n);
    const box = q('[data-cn-rows]');
    box.style.transform = `translateY(${first * ROW_H}px)`;
    const t0 = S.t0 || (rowsAll[0] && rowsAll[0][1]) || 0;
    box.innerHTML = slice.map((r, i) => {
      const [seq, t, dir, id, flags, dlc, data, note] = r;
      let ts;
      if (S.timeMode === 'abs') ts = new Date(t * 1000).toLocaleTimeString('zh-CN', { hour12: false }) + '.' + String(Math.floor((t % 1) * 1e3)).padStart(3, '0');
      else if (S.timeMode === 'delta') { const prev = rowsAll[first + i - 1]; ts = prev ? '+' + ((t - prev[1]) * 1000).toFixed(3) + ' ms' : '—'; }
      else ts = (t - t0).toFixed(6);
      const isErr = flags & F_ERR;
      return `<div class="cn-tr ${dir}" data-cn-row="${isErr ? '' : fmtId(id, flags)}" data-ext="${flags & F_EXT ? 1 : 0}" data-fd="${flags & F_FD ? 1 : 0}" data-brs="${flags & F_BRS ? 1 : 0}" data-rtr="${flags & F_RTR ? 1 : 0}" data-data="${data}" data-dlc="${dlc}">
        <span>${seq}</span><span>${ts}</span><span>${{ rx: '接收', tx: '发送', err: '错误' }[dir] || dir}</span>
        <span>${isErr ? '—' : fmtId(id, flags)}</span><span>${typeText(flags)}</span><span>${dlc}</span>
        <span class="cn-data">${isErr ? esc(note) : flags & F_RTR ? '（远程请求）' : fmtData(data)}</span></div>`;
    }).join('');
    const hint = q('[data-cn-hint]');
    hint.textContent = `显示 ${rowsAll.length} 帧（最多保留最近 ${MAX_ROWS} 帧）` + (S.skipped ? `；总线太快，网页略过了 ${S.skipped} 帧，记录文件和 CSV 导出不受影响` : '') + (S.paused ? '；已暂停' : '');
  }

  function renderStats() {
    const box = q('[data-cn-stats]');
    const st = S.stats;
    if (!box) return;
    if (!st) { box.innerHTML = ''; return; }
    const load = Math.min(100, st.bus_load || 0);
    const ctl = st.controller ? `<div><dt>控制器</dt><dd class="${/BUS-OFF|PASSIVE/.test(st.controller) ? 'bad' : /WARNING/.test(st.controller) ? 'warn' : ''}">${esc(st.controller)}${st.tec != null ? ` · TEC ${st.tec} / REC ${st.rec}` : ''}</dd></div>` : '';
    box.innerHTML = `<dl class="cn-kv">
      <div><dt>接收</dt><dd class="mono">${st.rx}</dd></div>
      <div><dt>发送</dt><dd class="mono">${st.tx}${st.tx_fail ? ` <span class="bad">失败 ${st.tx_fail}</span>` : ''}</dd></div>
      <div><dt>错误帧</dt><dd class="mono ${st.err ? 'bad' : ''}">${st.err}</dd></div>
      <div><dt>帧率</dt><dd class="mono">${st.rx_fps} / ${st.tx_fps} 帧/s</dd></div>
      <div><dt>ID 数</dt><dd class="mono">${st.ids}</dd></div>
      <div class="cn-load"><dt>总线负载 ≈ ${load.toFixed(1)}%</dt><dd><div class="progress"><span style="width:${load}%;${load > 70 ? 'background:var(--warn)' : ''}"></span></div></dd></div>
      ${ctl}</dl>`;
  }

  function renderBus(conn) {
    const caps = S.caps || { bitrates: [500000], dbitrates: [], fd: false };
    const br = q('[data-cn-bus="bitrate"]');
    if (document.activeElement !== br) {
      br.innerHTML = caps.bitrates.map((b) => `<option value="${b}" ${Number(conn.bitrate) === b ? 'selected' : ''}>${fmtRate(b)}bit/s</option>`).join('');
    }
    const db = q('[data-cn-bus="data_bitrate"]');
    db.innerHTML = caps.dbitrates.map((b) => `<option value="${b}" ${Number(conn.data_bitrate) === b ? 'selected' : ''}>${fmtRate(b)}bit/s</option>`).join('');
    const fd = q('[data-cn-bus="fd"]');
    fd.checked = !!conn.fd && caps.fd;
    fd.disabled = !caps.fd || !online();
    q('[data-cn-dbrow]').classList.toggle('hidden', !fd.checked);
    q('[data-cn-bus="listen_only"]').checked = !!conn.listen_only;
    const hw = S.detected ? S.detected.label : '';
    const be = { slcan: 'slcan 串口：只支持固件内置的几档比特率', socketcan: caps.can_set_bitrate ? 'SocketCAN：修改比特率需要 root（会尝试 sudo -n）' : 'SocketCAN 虚拟网卡：没有比特率', sim: '模拟器：带几个虚拟 ECU，发 7DF#02010C 可读转速' }[caps.backend] || '';
    q('[data-cn-capsHint]').textContent = [hw, be, caps.fd ? '支持 CAN FD' : '不支持 CAN FD'].filter(Boolean).join('；');
  }

  function renderPeriodic() {
    const box = q('[data-cn-per]');
    const list = (S.stats && S.stats.periodic) || [];
    const key = JSON.stringify(list.map((p) => [p.pid, p.enabled, p.period_ms, p.error, p.counter == null ? p.data : '']));
    const counts = () => list.forEach((p) => {
      const e = box.querySelector(`[data-cn-sent="${p.pid}"]`); if (e) e.textContent = p.sent;
      const d = box.querySelector(`[data-cn-perdata="${p.pid}"]`); if (d && !p.rtr) d.textContent = fmtData(p.data);
    });
    if (key === S.perKey) { counts(); return; }
    S.perKey = key;
    box.innerHTML = list.length ? list.map((p) => `
      <div class="cn-per ${p.enabled ? 'on' : ''}">
        <label class="cn-per-sw"><input type="checkbox" class="switch" data-cn-pertoggle="${p.pid}" ${p.enabled ? 'checked' : ''}></label>
        <div class="cn-per-main"><span class="mono">${fmtId(p.id, p.ext ? F_EXT : 0)}${p.fd ? ' FD' : ''}${p.rtr ? ' R' : ''} · <span data-cn-perdata="${p.pid}">${p.rtr ? 'DLC ' + p.dlc : fmtData(p.data)}</span></span>
          <span class="hint-inline">每 ${p.period_ms} ms · 已发 <b data-cn-sent="${p.pid}">${p.sent}</b>${p.counter != null ? ` · 字节 ${p.counter} 自增` : ''}</span>
          ${p.error ? `<span class="warn-text">${esc(p.error)}</span>` : ''}</div>
        <button type="button" class="btn btn-ghost btn-sm" data-cn-perdel="${p.pid}" title="删除">✕</button>
      </div>`).join('') : '<p class="hint">还没有周期发送的帧。</p>';
  }

  function renderRecord() {
    const rec = S.stats && S.stats.recording;
    const btn = q('[data-cn="rec"]');
    const active = rec && rec.active;
    btn.textContent = active ? '停止记录' : '开始记录';
    btn.classList.toggle('btn-warn', !!active);
    if (active) q('[data-cn-recst]').innerHTML = `<span class="cn-recdot"></span>正在记录 <span class="mono">${esc(rec.name)}</span> · ${rec.count} 帧`;
    const rp = S.stats && S.stats.replay;
    const key = JSON.stringify([active, rp && rp.running, rp && rp.name]);
    if (key !== S.logKey) { S.logKey = key; renderLogs(); }
    const prog = q('[data-cn-rpprog]');
    if (prog && rp && rp.running) prog.textContent = `${rp.done}/${rp.total}${rp.loops ? ` · 第 ${rp.loops + 1} 遍` : ''}`;
  }

  function renderLogs() {
    const box = q('[data-cn-logs]');
    if (!box) return;
    const rp = (S.stats && S.stats.replay) || {};
    box.innerHTML = S.logs.length ? `<div class="cn-logs">${S.logs.map((f) => `
      <div class="cn-log">
        <div class="cn-log-main"><span class="mono">${esc(f.name)}</span><span class="hint-inline">${(f.size / 1024).toFixed(1)} KB${f.recording ? ' · 记录中' : ''}${rp.running && rp.name === f.name ? ` · 回放中 <b data-cn-rpprog></b>` : ''}</span></div>
        <div class="cn-log-act">
          ${rp.running && rp.name === f.name ? `<button type="button" class="btn btn-warn btn-sm" data-cn="rpstop">停止</button>` : `<button type="button" class="btn btn-ghost btn-sm" data-cn-replay="${esc(f.name)}" ${f.recording || rp.running ? 'disabled' : ''}>回放</button>`}
          <a class="btn btn-ghost btn-sm" href="/api/can/logs/${encodeURIComponent(f.name)}/download">下载</a>
          <button type="button" class="btn btn-ghost btn-sm" data-cn-logdel="${esc(f.name)}" ${f.recording ? 'disabled' : ''}>删除</button>
        </div></div>`).join('')}</div>` : '<p class="hint">还没有记录文件。</p>';
  }

  function renderCover() {
    if (!S.el) return;
    const dev = L.device('can');
    const cov = q('[data-cn-cover]');
    const onl = online();
    S.el.querySelectorAll('.dev-side section:not([data-cn-keep]) input, .dev-side section:not([data-cn-keep]) select, .dev-side section:not([data-cn-keep]) button').forEach((e) => { e.disabled = !onl; });
    if (onl && S.caps) q('[data-cn-bus="fd"]').disabled = !S.caps.fd;
    if (onl) { cov.classList.add('hidden'); return; }
    cov.classList.remove('hidden');
    cov.innerHTML = `
      <strong>${dev && dev.state === 'connecting' ? '正在连接 CAN 分析仪…' : 'CAN 分析仪未连接'}</strong>
      <p>${esc(dev ? dev.message : '')}</p>
      <p>插上 CANable 即可：slcan 固件（1.0 / Pro / 2.0 / 2.5）走 USB 虚拟串口，candleLight 固件走 can0 网卡，「自动识别」都能找到。没有实物时可以用模拟器。</p>
      <div class="btn-row"><button type="button" class="btn btn-primary" data-devact="toggle" data-dev="can">连接</button>
      <button type="button" class="btn btn-ghost" data-devact="config" data-dev="can">连接设置</button></div>`;
  }

  // ------------------------------------------------------------------
  function txBody() {
    const v = (k) => q(`[data-cn-tx="${k}"]`);
    return { id: v('id').value.trim(), data: v('data').value, ext: v('ext').checked, rtr: v('rtr').checked,
      fd: v('fd').checked, brs: v('brs').checked, dlc: parseInt(v('dlc').value, 10) || 0 };
  }
  function syncTxFlags() {
    const v = (k) => q(`[data-cn-tx="${k}"]`);
    if (v('fd').checked) v('rtr').checked = false;
    v('brs').disabled = !v('fd').checked;
    if (!v('fd').checked) v('brs').checked = false;
    q('[data-cn-dlcrow]').classList.toggle('hidden', !v('rtr').checked);
    v('data').disabled = v('rtr').checked;
  }

  function fillTx(row) {
    if (!row.dataset.cnRow) return;
    const v = (k) => q(`[data-cn-tx="${k}"]`);
    v('id').value = row.dataset.cnRow;
    v('ext').checked = row.dataset.ext === '1';
    v('fd').checked = row.dataset.fd === '1';
    v('brs').checked = row.dataset.brs === '1';
    v('rtr').checked = row.dataset.rtr === '1';
    v('data').value = fmtData(row.dataset.data);
    v('dlc').value = row.dataset.dlc;
    syncTxFlags();
  }

  function setMode(mode) {
    S.mode = mode;
    S.el.querySelectorAll('[data-cn-mode] button').forEach((b) => b.classList.toggle('active', b.dataset.v === mode));
    q('[data-cn-ids]').classList.toggle('hidden', mode !== 'ids');
    q('[data-cn-trace]').classList.toggle('hidden', mode !== 'trace');
    if (mode === 'ids') { startIds(); q('[data-cn-hint]').textContent = '点击某一行可把它的 ID 和数据填进右侧「发送」。数据字节变化后会高亮约 1 秒。'; } else { stopIds(); S.follow = true; schedule(); }
  }

  function bind() {
    const el = S.el;
    el.addEventListener('click', async (e) => {
      const mb = e.target.closest('[data-cn-mode] button');
      if (mb) { setMode(mb.dataset.v); return; }
      const row = e.target.closest('[data-cn-row]');
      if (row) { fillTx(row); return; }
      if (e.target.closest('[data-cn-timehdr]')) {
        S.timeMode = { rel: 'abs', abs: 'delta', delta: 'rel' }[S.timeMode];
        q('[data-cn-timehdr]').textContent = { rel: '时间 (s)', abs: '时刻', delta: '间隔' }[S.timeMode];
        schedule(); return;
      }
      const pick = e.target.closest('[data-cn-pick]');
      if (pick) {
        const c = S.scan[+pick.dataset.cnPick];
        if (c) {
          const r = await L.run(pick, () => L.post('/api/can/use', { kind: c.kind, path: c.path, iface: c.iface }, { timeout: 20000 }), `已连接 ${c.label}`);
          if (r) { loadStatus(); loadScan(); }
        }
        return;
      }
      const use = e.target.closest('[data-cn-use]');
      if (use) {
        const r = await L.run(use, () => L.post('/api/can/use', { kind: use.dataset.cnUse }, { timeout: 20000 }), use.dataset.cnUse === 'sim' ? '已切换到模拟器' : '已连接');
        if (r) { loadStatus(); loadScan(); }
        return;
      }
      const pt = e.target.closest('[data-cn-perdel]');
      if (pt) { perAction({ action: 'remove', pid: +pt.dataset.cnPerdel }, pt); return; }
      const rp = e.target.closest('[data-cn-replay]');
      if (rp) {
        const g = (k) => q(`[data-cn-rp="${k}"]`);
        L.run(rp, () => L.post('/api/can/replay/start', { name: rp.dataset.cnReplay, loop: g('loop').checked, speed: parseFloat(g('speed').value), dir: g('dir').value }), '开始回放').then(loadStatus);
        return;
      }
      const ld = e.target.closest('[data-cn-logdel]');
      if (ld) {
        if (!(await L.confirm(`删除记录文件 ${ld.dataset.cnLogdel}？`, { ok: '删除' }))) return;
        const r = await L.run(ld, () => L.post(`/api/can/logs/${encodeURIComponent(ld.dataset.cnLogdel)}/delete`));
        if (r) { S.logs = r.logs; renderLogs(); }
        return;
      }
      const b = e.target.closest('[data-cn]');
      if (!b) return;
      switch (b.dataset.cn) {
        case 'pause':
          S.paused = !S.paused;
          b.textContent = S.paused ? '继续' : '暂停';
          b.classList.toggle('btn-primary', S.paused);
          if (!S.paused && S.mode === 'trace') loadFrames();
          schedule();
          break;
        case 'clear': L.run(b, () => L.post('/api/can/clear')); break;
        case 'scan': loadScan(b); break;
        case 'bus': {
          const g = (k) => q(`[data-cn-bus="${k}"]`);
          const body = { bitrate: +g('bitrate').value, fd: g('fd').checked, listen_only: g('listen_only').checked };
          if (g('fd').checked && g('data_bitrate').value) body.data_bitrate = +g('data_bitrate').value;
          const r = await L.run(b, () => L.post('/api/can/bus', body, { timeout: 20000 }), '总线设置已生效');
          if (r) { S.caps = r.caps; loadStatus(); }
          break;
        }
        case 'send': send(b); break;
        case 'peradd': {
          const body = { action: 'add', ...txBody(), period_ms: parseFloat(q('[data-cn-tx="period"]').value) };
          const c = q('[data-cn-tx="counter"]').value;
          if (c !== '') body.counter = +c;
          perAction(body, b, '已加入周期发送');
          break;
        }
        case 'perclear': perAction({ action: 'clear' }, b); break;
        case 'rec': {
          const active = S.stats && S.stats.recording && S.stats.recording.active;
          const r = await L.run(b, () => L.post(active ? '/api/can/record/stop' : '/api/can/record/start'), active ? '记录已保存' : '开始记录');
          if (r) { S.logs = r.logs; if (S.stats) S.stats.recording = r.recording; renderRecord(); renderLogs(); if (!active) q('[data-cn-recst]').textContent = '正在记录…'; else q('[data-cn-recst]').textContent = `已保存 ${r.recording.name}（${r.recording.count} 帧）`; }
          break;
        }
        case 'rpstop': L.run(b, () => L.post('/api/can/replay/stop'), '回放已停止').then(loadStatus); break;
        default: break;
      }
    });
    el.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.cnTx) syncTxFlags();
      if (t.dataset.cnBus === 'fd') q('[data-cn-dbrow]').classList.toggle('hidden', !t.checked);
      if (t.dataset.cnPertoggle) perAction({ action: 'update', pid: +t.dataset.cnPertoggle, enabled: t.checked }, null);
      if (t.dataset.cnDir !== undefined) { S.dir = t.value; renderIds(); schedule(); }
    });
    q('[data-cn-filter]').addEventListener('input', (e) => { S.filter = parseFilter(e.target.value); renderIds(); schedule(); });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing && (e.target.dataset.cnTx === 'id' || e.target.dataset.cnTx === 'data')) { e.preventDefault(); send(q('[data-cn="send"]')); }
    });
    const body = q('[data-cn-body]');
    body.addEventListener('scroll', () => {
      S.follow = body.scrollTop + body.clientHeight >= body.scrollHeight - ROW_H * 2;
      schedule();
    });
  }

  async function send(btn) {
    await L.run(btn, () => L.post('/api/can/send', txBody()));
  }

  async function perAction(body, btn, okMsg) {
    const r = await L.run(btn, () => L.post('/api/can/periodic', body), okMsg);
    if (r && S.stats) { S.stats.periodic = r.periodic; S.perKey = ''; renderPeriodic(); }
    return r;
  }

  L.registerView('can', { title: 'CAN 分析仪', mount, show, hide, onEvent });
})();
