/* 电源页：XY-SK120 数控升降压电源（串口 Modbus）/ 固纬 GPD-3303S 三路电源（USB 虚拟串口） */
(() => {
  'use strict';
  const L = window.Lab;
  const SERIES_SK = [
    { key: 'v', label: '电压', unit: 'V', color: '#f2c522', idx: 1 },
    { key: 'i', label: '电流', unit: 'A', color: '#36b6e8', idx: 2 },
    { key: 'p', label: '功率', unit: 'W', color: '#e85aa8', idx: 3 },
  ];
  const SERIES_GPD = [
    { key: 'v1', label: 'CH1 电压', unit: 'V', color: '#f2c522', idx: 1 },
    { key: 'i1', label: 'CH1 电流', unit: 'A', color: '#36b6e8', idx: 2 },
    { key: 'p1', label: 'CH1 功率', unit: 'W', color: '#e85aa8', idx: 3 },
    { key: 'v2', label: 'CH2 电压', unit: 'V', color: '#e8902a', idx: 4, dash: true },
    { key: 'i2', label: 'CH2 电流', unit: 'A', color: '#4fc28a', idx: 5, dash: true },
    { key: 'p2', label: 'CH2 功率', unit: 'W', color: '#a77ce8', idx: 6, dash: true },
  ];
  const TRACKS = [['indep', '独立'], ['series', '串联跟踪'], ['parallel', '并联跟踪']];
  const S = {
    el: null, visible: false, st: null, hist: [], win: 300, hidden: {}, prot: null, groups: null,
    raf: 0, hover: null, meta: null, layout: '', focusCh: 1,
  };
  const q = (sel) => S.el.querySelector(sel);
  const online = () => L.isOnline('psu');
  const isLocal = () => (L.device('psu') || {}).state === 'local';
  const busyTask = () => (L.device('psu') || {}).busy;
  const family = () => (L.device('psu') || {}).family || (S.st && S.st.family) || 'sk120';
  const isGpd = () => S.layout === 'gpd';
  const series = () => (isGpd() ? SERIES_GPD : SERIES_SK);

  function template() {
    return `
    <div class="dev-page">
      ${L.deviceBar('psu', { actions: '<button type="button" class="btn btn-ghost btn-sm hidden" data-ps="release">交还面板</button>' })}
      <div data-ps-cover class="offline-cover hidden"></div>
      <div class="dev-layout">
        <div class="dev-main">
          <section class="card" data-ps-outcard></section>
          <section class="card">
            <div class="card-head"><h2>趋势</h2>
              <div class="head-tools">
                <div class="jt-legend" data-ps-legend></div>
                <div class="seg" data-ps-win>
                  <button type="button" data-v="60">1 分</button><button type="button" data-v="300" class="active">5 分</button><button type="button" data-v="900">15 分</button>
                </div></div></div>
            <div class="ps-chart"><canvas data-ps-canvas></canvas><div class="jt-tip hidden" data-ps-tip></div></div>
          </section>
          <section class="card" data-pg-card></section>
        </div>
        <aside class="dev-side" data-ps-side></aside>
      </div>
    </div>`;
  }

  // -- SK120 -----------------------------------------------------------
  function outSK() {
    return `
      <div class="card-head"><h2>输出</h2>
        <div class="head-tools"><span class="ps-mode" data-ps-mode>—</span>
          <button type="button" class="btn ps-out" data-ps="out">输出 关</button></div></div>
      <div class="ps-prot hidden" data-ps-prot><span data-ps-prottext></span>
        <button type="button" class="btn btn-sm" data-ps="clear">清除保护</button></div>
      <div class="ps-big">
        <div class="ps-read ps-v"><span>电压</span><b data-ps-v>—</b><i>V</i></div>
        <div class="ps-read ps-i"><span>电流</span><b data-ps-i>—</b><i>A</i></div>
        <div class="ps-read ps-p"><span>功率</span><b data-ps-p>—</b><i>W</i></div>
      </div>
      <dl class="ps-sub" data-ps-sub></dl>`;
  }

  function sideSK() {
    return `
      <section class="card">
        <div class="card-head"><h2>设定</h2></div>
        <div class="form-row wide"><label>电压</label><div class="num-input"><input type="text" data-ps-set="voltage" placeholder="V（0–36）"></div></div>
        <div class="form-row wide"><label>限流</label><div class="num-input"><input type="text" data-ps-set="current" placeholder="A（0–6）"></div></div>
        <div class="chip-row" style="margin:4px 0 6px">${[3.3, 5, 9, 12, 15, 24].map((v) => `<button type="button" class="chip" data-ps-preset="${v}">${v} V</button>`).join('')}</div>
        <div class="btn-row"><button type="button" class="btn btn-primary" data-ps="apply">应用</button></div>
        <p class="hint">回车或「应用」写入电源，界面显示电源回读值。</p>
      </section>
      <section class="card">
        <div class="card-head"><h2>保护</h2><button type="button" class="btn btn-ghost btn-sm" data-ps="protload">读取</button></div>
        <div data-ps-protform><p class="hint">连接后读取保护参数。</p></div>
      </section>
      <section class="card">
        <div class="card-head"><h2>存储组</h2><button type="button" class="btn btn-ghost btn-sm" data-ps="groups">读取</button></div>
        <div class="ps-groups" data-ps-groups><p class="hint">M0 为当前工作参数；调用 M1–M9 会把该组参数装入当前。</p></div>
      </section>
      <section class="card">
        <div class="card-head"><h2>其它</h2></div>
        <label class="switch-row"><input type="checkbox" class="switch" data-ps-misc="lock"> 锁定面板按键</label>
        <label class="switch-row"><input type="checkbox" class="switch" data-ps-misc="buzzer"> 蜂鸣器</label>
        <div class="form-row wide"><label>背光</label><select data-ps-misc="backlight">${[0, 1, 2, 3, 4, 5].map((v) => `<option value="${v}">${v}</option>`).join('')}</select></div>
        <div class="form-row wide"><label>息屏</label><select data-ps-misc="sleep">${[0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((v) => `<option value="${v}">${v ? v + ' 分钟' : '不息屏'}</option>`).join('')}</select></div>
        <div class="form-row wide"><label>温度单位</label><select data-ps-misc="temp_unit"><option value="C">摄氏 ℃</option><option value="F">华氏 ℉</option></select></div>
        <p class="hint">「终端」里可直接读写寄存器：R 地址 [数量]、W 地址 值，例如 R 0x00 6。</p>
      </section>`;
  }

  // -- GPD-3303S -------------------------------------------------------
  function outGPD() {
    const ch = (n) => `
      <div class="ps-ch" data-ps-ch="${n}">
        <div class="ps-ch-head"><strong>CH${n}</strong><span class="ps-tag hidden" data-ps-main="${n}">主通道</span><span class="ps-mode" data-ps-chmode="${n}">—</span>
          <label class="switch-row ps-chout" title="软件开关：关 = 设定改为 0 V / 0 A（端子不断开），开 = 恢复原设定"><input type="checkbox" class="switch" data-ps-chout="${n}"><span data-ps-chouttxt="${n}">—</span></label></div>
        <div class="ps-softnote hidden" data-ps-softnote="${n}">软件关断（0 V），未断开输出</div>
        <div class="ps-big">
          <div class="ps-read ps-v"><span>电压</span><b data-ps-v="${n}">—</b><i>V</i></div>
          <div class="ps-read ps-i"><span>电流</span><b data-ps-i="${n}">—</b><i>A</i></div>
          <div class="ps-read ps-p"><span>功率</span><b data-ps-p="${n}">—</b><i>W</i></div>
        </div>
        <dl class="ps-sub" data-ps-chsub="${n}"></dl>
      </div>`;
    return `
      <div class="card-head"><h2>输出</h2>
        <div class="head-tools"><span class="ps-mode" data-ps-track>—</span>
          <button type="button" class="btn ps-out" data-ps="out" title="GPD-3303S 的输出键同时开关 CH1/CH2/CH3">输出 关</button></div></div>
      <div class="ps-chs">${ch(1)}${ch(2)}</div>
      <dl class="ps-sub hidden" data-ps-comb></dl>
      <p class="hint">CH3 为面板选档的 2.5 / 3.3 / 5 V、3 A 固定输出，不能远程设定或回读；「输出」同时开关三路。
        每路的「开 / 关」是软件开关：关时把设定改为 0 V / 0 A，端子并没有断开，负载侧有其它电源时不能当隔离用；关断后电压靠负载放电，轻载时下降较慢。</p>`;
  }

  function sideGPD() {
    const chSet = (n) => `
      <div class="ps-chset" data-ps-chset="${n}">
        <div class="ps-chset-head"><strong>CH${n}</strong><span class="hint-inline" data-ps-chnote="${n}"></span></div>
        <div class="form-row wide"><label>电压</label><div class="num-input"><input type="text" data-ps-set="voltage" data-ch="${n}" placeholder="V（0–32）"></div></div>
        <div class="form-row wide"><label>限流</label><div class="num-input"><input type="text" data-ps-set="current" data-ch="${n}" placeholder="A（0–3.2）"></div></div>
        <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" data-ps-apply="${n}">应用 CH${n}</button></div>
      </div>`;
    return `
      <section class="card">
        <div class="card-head"><h2>设定</h2></div>
        ${chSet(1)}${chSet(2)}
        <div class="chip-row" style="margin:4px 0 6px">${[1.8, 3.3, 5, 9, 12, 15, 24].map((v) => `<button type="button" class="chip" data-ps-preset="${v}">${v} V</button>`).join('')}</div>
        <p class="hint">预设电压填入最近点过的通道。回车或「应用」写入电源，界面显示回读值；分辨率 1 mV / 1 mA。</p>
      </section>
      <section class="card">
        <div class="card-head"><h2>工作模式</h2></div>
        <div class="seg seg-wide" data-ps-tracks>${TRACKS.map(([k, t]) => `<button type="button" data-ps-track-set="${k}">${t}</button>`).join('')}</div>
        <p class="hint">串联：CH1+CH2 最高 64 V；并联：最高 6.4 A。跟踪模式下 CH2 跟随 CH1，只能设定 CH1。</p>
      </section>
      <section class="card">
        <div class="card-head"><h2>上下电时序</h2></div>
        <div class="form-row wide"><label>顺序</label><select data-ps-seq="order">
          <option value="1,2">CH1 → CH2</option><option value="2,1">CH2 → CH1</option>
          <option value="1">只有 CH1</option><option value="2">只有 CH2</option></select></div>
        <div class="form-row wide"><label>间隔</label><div class="num-input"><input type="text" data-ps-seq="delay" value="100" placeholder="ms（0–5000）"></div></div>
        <label class="switch-row"><input type="checkbox" class="switch" data-ps-seq="master" checked> 同时开关总输出</label>
        <div class="btn-row"><button type="button" class="btn btn-sm" data-ps-seqrun="on">按时序上电</button>
          <button type="button" class="btn btn-sm" data-ps-seqrun="off">按时序下电</button></div>
        <p class="hint">上电：所列通道先置 0 V，打开总输出，再按顺序逐路恢复设定；下电按所选顺序逐路置 0 V，最后关总输出（下电通常选相反的顺序）。
          间隔是命令间隔，实际电压上升 / 下降还取决于负载，精度约几十毫秒。仅独立模式可用。</p>
      </section>
      <section class="card">
        <div class="card-head"><h2>存储</h2></div>
        <table class="ps-gtab"><tbody>${[1, 2, 3, 4].map((n) => `
          <tr><td class="mono">M${n}</td><td>
            <button type="button" class="btn btn-ghost btn-sm" data-ps-recall="${n}">调用</button>
            <button type="button" class="btn btn-ghost btn-sm" data-ps-store="${n}" title="把当前两路设定和工作模式存入 M${n}">保存</button></td></tr>`).join('')}
        </tbody></table>
        <p class="hint">存储内容不能远程读出，调用后以电源回读为准。调用会覆盖两路设定，软件关断随之取消；关断中保存会把 0 V 存进去。</p>
      </section>
      <section class="card">
        <div class="card-head"><h2>其它</h2></div>
        <label class="switch-row"><input type="checkbox" class="switch" data-ps-misc="buzzer"> 蜂鸣器</label>
        <p class="hint">连接后电源面板自动锁定（LOCK）；需要手动操作面板或校准时，点顶部「交还面板」会发送 LOCAL 并释放串口、暂停轮询（无需拔线）。「终端」里可直接发命令，例如 *IDN?、STATUS?、VOUT1?、ERR?、HELP?。</p>
      </section>`;
  }

  function applyLayout(force) {
    if (!S.el) return;
    const fam = family() === 'gpd' ? 'gpd' : 'sk120';
    if (!force && fam === S.layout) return;
    const changed = S.layout && S.layout !== fam;
    S.layout = fam;
    q('[data-ps-outcard]').innerHTML = fam === 'gpd' ? outGPD() : outSK();
    q('[data-ps-side]').innerHTML = fam === 'gpd' ? sideGPD() : sideSK();
    if (changed) { S.st = null; S.hist = []; S.prot = null; S.groups = null; S.hidden = {}; }
    renderLegend();
    renderCover();
    if (S.st) render();
  }

  // ------------------------------------------------------------------
  function mount(el) {
    S.el = el;
    el.innerHTML = template();
    applyLayout(true);
    L.updateDeviceBars();
    bind();
    L.on('theme', () => draw());
    new ResizeObserver(() => { if (S.visible) draw(); }).observe(q('.ps-chart'));
    if (window.PsuProgram) {
      window.PsuProgram.init({ el, online, visible: () => S.visible,
        busy: () => (L.device('psu') || {}).busy });
    }
  }

  function show() {
    S.visible = true;
    applyLayout();
    renderCover();
    if (online()) loadAll();
    if (window.PsuProgram) { window.PsuProgram.refresh(); window.PsuProgram.draw(); }
  }
  function hide() { S.visible = false; }

  function histRow(d) {
    if (d.channels) {
      const [a, b] = d.channels;
      return [d.t, a.vout, a.iout, a.power, b.vout, b.iout, b.power];
    }
    return [d.t, d.vout, d.iout, d.power];
  }

  function onEvent(ev, data) {
    if (window.PsuProgram) window.PsuProgram.onEvent(ev, data);
    if (ev === 'psu_status') {
      if ((data.family === 'gpd' ? 'gpd' : 'sk120') !== S.layout) applyLayout();
      S.st = data;
      S.hist.push(histRow(data));
      const cut = Date.now() / 1000 - 900;
      while (S.hist.length && S.hist[0][0] < cut) S.hist.shift();
      if (S.visible) { render(); if (!S.raf) S.raf = requestAnimationFrame(() => { S.raf = 0; draw(); }); }
    } else if ((ev === 'device' && data.id === 'psu') || ev === 'devices') {
      applyLayout();
      renderCover();
      if (online() && S.visible && !S.st) loadAll();
    }
  }

  async function loadAll() {
    try {
      const [st, h] = await Promise.all([L.api('/api/psu/status?refresh=1'), L.api('/api/psu/history?seconds=900')]);
      S.st = st.status;
      S.hist = h.history;
      render();
      draw();
      if (!isGpd()) loadProt();
    } catch (e) { /* 离线时忽略 */ }
  }

  async function loadProt(btn) {
    const r = await L.run(btn, () => L.api('/api/psu/protection'));
    if (r) { S.prot = r.protection; renderProt(); }
  }

  async function loadGroups(btn) {
    const r = await L.run(btn, () => L.api('/api/psu/groups', { timeout: 20000 }));
    if (r) { S.groups = r.groups; renderGroups(); }
  }

  // ------------------------------------------------------------------
  function renderCover() {
    if (!S.el) return;
    const dev = L.device('psu');
    const cov = q('[data-ps-cover]');
    const bt = busyTask();
    const loc = isLocal();
    const dis = !online() || !!bt;
    const relBtn = q('[data-ps="release"]');
    if (relBtn) {
      const showRel = isGpd() && (online() || loc);
      relBtn.classList.toggle('hidden', !showRel);
      relBtn.textContent = loc ? '恢复控制' : '交还面板';
      relBtn.title = loc ? '重新打开串口，恢复上位机远程控制' : '发送 LOCAL 解除面板 LOCK 并释放串口占用';
      relBtn.classList.toggle('btn-primary', loc);
      relBtn.classList.toggle('btn-ghost', !loc);
      relBtn.disabled = !!bt;
    }
    const chOn = (e) => { const c = S.st && S.st.channels && S.st.channels[parseInt(e.dataset.psChout, 10) - 1]; return !!(c && c.enabled); };
    S.el.querySelectorAll('.dev-side input, .dev-side select, .dev-side button, [data-ps="out"], [data-ps="clear"], [data-ps-chout]').forEach((e) => {
      // 联合测量中仍可关闭输出 / 软件关断某一路
      e.disabled = dis && !(online() && ((e.dataset.ps === 'out' && S.st && S.st.output) || (e.dataset.psChout && chOn(e))));
    });
    if (!dis && isGpd() && S.st) syncTrackLocks();
    if (online() && !bt) { cov.classList.add('hidden'); return; }
    cov.classList.remove('hidden');
    if (bt) { cov.innerHTML = `<strong>「${L.esc(bt)}」正在控制电源</strong><p>任务结束后恢复手动控制；可随时关闭输出。</p>`; return; }
    if (loc) {
      cov.innerHTML = `
        <strong>${L.esc(dev ? dev.model : '电源')} 已交还面板控制（LOCK 已解除）</strong>
        <p>上位机已发送 LOCAL 并释放串口、暂停后台轮询，现在可直接操作电源前面板（按键、旋钮、面板校准）。若面板 LOCK 灯仍亮，请长按面板 LOCK 键 2–3 秒。</p>
        <div class="btn-row"><button type="button" class="btn btn-primary" data-ps="resume">恢复控制</button>
        <button type="button" class="btn btn-ghost" data-devact="toggle" data-dev="psu">断开</button></div>`;
      return;
    }
    const model = dev ? dev.model : '电源';
    const how = isGpd()
      ? '用 USB 线连接 GPD-3303S 后面板的 USB 口（Linux 下一般是 /dev/ttyACM0，出厂 9600 波特），在「连接设置」里选择串口；没有实物时可切换到模拟器。'
      : '用 USB 转 TTL 串口线连接电源的通信口（默认 115200 波特、从机地址 1），在「连接设置」里选择串口；没有实物时可切换到模拟器。';
    cov.innerHTML = `
      <strong>${dev && dev.state === 'connecting' ? '正在连接电源…' : `${L.esc(model)} 电源未连接`}</strong>
      <p>${L.esc(dev ? dev.message : '')}</p>
      <p>${how}「连接设置」里的「电源型号」可在 XY-SK120 与固纬 GPD-3303S 之间切换。</p>
      <div class="btn-row"><button type="button" class="btn btn-primary" data-devact="toggle" data-dev="psu">连接</button>
      <button type="button" class="btn btn-ghost" data-devact="config" data-dev="psu">连接设置</button></div>`;
  }

  function syncTrackLocks() {
    const tracking = S.st && S.st.track && S.st.track !== 'indep';
    S.el.querySelectorAll('[data-ps-chset="2"] input, [data-ps-chset="2"] button').forEach((e) => { e.disabled = tracking; });
    S.el.querySelectorAll('[data-ps-chout], [data-ps-seqrun]').forEach((e) => { e.disabled = tracking; });
    const note = q('[data-ps-chnote="2"]');
    if (note) note.textContent = tracking ? `跟随 CH1（${S.st.track_text}）` : '';
    for (const c of S.st.channels || []) {
      const n = q(`[data-ps-chnote="${c.ch}"]`);
      if (n && !(tracking && c.ch === 2)) n.textContent = c.enabled ? '' : '软件关断中：设定会记下，打开时写入';
    }
  }

  function fmtTime(s) {
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, ss = s % 60;
    return `${h}:${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`;
  }

  const setIdle = (sel, v) => { const e = q(sel); if (e && document.activeElement !== e && !e.classList.contains('dirty')) e.value = v; };
  const modeText = (st, m) => (st.output ? (m === 'CC' ? '恒流 CC' : '恒压 CV') : '输出关闭');
  const modeCls = (st, m) => 'ps-mode ' + (st.output ? (m === 'CC' ? 'cc' : 'cv') : '');

  function render() {
    const st = S.st;
    if (!st || !S.el) return;
    if (isGpd()) { if (st.channels) renderGPD(st); return; }
    if (st.channels) return;
    q('[data-ps-v]').textContent = st.vout.toFixed(2);
    q('[data-ps-i]').textContent = st.iout.toFixed(3);
    q('[data-ps-p]').textContent = st.power.toFixed(2);
    const mode = q('[data-ps-mode]');
    mode.textContent = modeText(st, st.mode);
    mode.className = modeCls(st, st.mode);
    renderOutBtn(st);
    q('.ps-big').classList.toggle('off', !st.output);
    const pb = q('[data-ps-prot]');
    pb.classList.toggle('hidden', !st.protect);
    q('[data-ps-prottext]').textContent = st.protect ? `已触发：${st.protect_text}，输出已关闭` : '';
    const unit = st.temp_unit === 'F' ? '℉' : '℃';
    q('[data-ps-sub]').innerHTML = `
      <div><dt>设定电压</dt><dd>${st.vset.toFixed(2)} V</dd></div>
      <div><dt>设定限流</dt><dd>${st.iset.toFixed(3)} A</dd></div>
      <div><dt>输入电压</dt><dd>${st.vin.toFixed(2)} V</dd></div>
      <div><dt>容量</dt><dd>${st.ah.toFixed(3)} Ah</dd></div>
      <div><dt>能量</dt><dd>${st.wh.toFixed(3)} Wh</dd></div>
      <div><dt>输出时间</dt><dd>${fmtTime(st.time_s)}</dd></div>
      <div><dt>内部温度</dt><dd>${st.t_in.toFixed(1)} ${unit}</dd></div>
      <div><dt>外部温度</dt><dd>${st.t_ex ? st.t_ex.toFixed(1) + ' ' + unit : '—'}</dd></div>`;
    setIdle('[data-ps-set="voltage"]', st.vset.toFixed(2));
    setIdle('[data-ps-set="current"]', st.iset.toFixed(3));
    const mset = (k, v) => { const e = q(`[data-ps-misc="${k}"]`); if (!e || document.activeElement === e) return; if (e.type === 'checkbox') e.checked = !!v; else e.value = String(v); };
    if ('lock' in st) mset('lock', st.lock);
    if ('buzzer' in st) mset('buzzer', st.buzzer);
    if ('backlight' in st) mset('backlight', st.backlight);
    if ('sleep' in st) mset('sleep', st.sleep);
    if ('temp_unit' in st) mset('temp_unit', st.temp_unit);
    renderCover();
  }

  function renderOutBtn(st) {
    const out = q('[data-ps="out"]');
    out.textContent = st.output ? '输出 开' : '输出 关';
    out.classList.toggle('on', st.output);
  }

  function renderGPD(st) {
    const tr = q('[data-ps-track]');
    tr.textContent = st.track_text || '独立';
    tr.className = 'ps-mode' + (st.track !== 'indep' ? ' cc' : '');
    renderOutBtn(st);
    for (const c of st.channels) {
      const n = c.ch;
      q(`[data-ps-v="${n}"]`).textContent = c.vout.toFixed(3);
      q(`[data-ps-i="${n}"]`).textContent = c.iout.toFixed(3);
      q(`[data-ps-p="${n}"]`).textContent = c.power.toFixed(2);
      const m = q(`[data-ps-chmode="${n}"]`);
      m.textContent = modeText(st, c.mode);
      m.className = modeCls(st, c.mode);
      q(`[data-ps-ch="${n}"] .ps-big`).classList.toggle('off', !st.output);
      q(`[data-ps-ch="${n}"]`).classList.toggle('main', n === st.channel);
      q(`[data-ps-main="${n}"]`).classList.toggle('hidden', n !== st.channel);
      const sv = c.saved || c;
      const on = c.enabled !== false;
      const sw = q(`[data-ps-chout="${n}"]`);
      sw.checked = on;
      sw.closest('.ps-chout').classList.toggle('on', on);
      q(`[data-ps-chouttxt="${n}"]`).textContent = on ? '本路开' : '本路关';
      q(`[data-ps-ch="${n}"]`).classList.toggle('soft-off', !on);
      q(`[data-ps-softnote="${n}"]`).classList.toggle('hidden', on);
      q(`[data-ps-chsub="${n}"]`).innerHTML = `
        <div><dt>${on ? '设定电压' : '恢复后电压'}</dt><dd>${sv.vset.toFixed(3)} V</dd></div>
        <div><dt>${on ? '设定限流' : '恢复后限流'}</dt><dd>${sv.iset.toFixed(3)} A</dd></div>`;
      setIdle(`[data-ps-set="voltage"][data-ch="${n}"]`, sv.vset.toFixed(3));
      setIdle(`[data-ps-set="current"][data-ch="${n}"]`, sv.iset.toFixed(3));
    }
    const comb = q('[data-ps-comb]');
    if (st.combined) {
      const c = st.combined;
      comb.classList.remove('hidden');
      comb.innerHTML = `
        <div><dt>${L.esc(st.track_text)} 总电压</dt><dd>${c.vout.toFixed(3)} V</dd></div>
        <div><dt>总电流</dt><dd>${c.iout.toFixed(3)} A</dd></div>
        <div><dt>总功率</dt><dd>${c.power.toFixed(2)} W</dd></div>
        <div><dt>总设定</dt><dd>${c.vset.toFixed(2)} V / ${c.iset.toFixed(3)} A</dd></div>`;
    } else comb.classList.add('hidden');
    S.el.querySelectorAll('[data-ps-track-set]').forEach((b) => b.classList.toggle('active', b.dataset.psTrackSet === st.track));
    const bz = q('[data-ps-misc="buzzer"]');
    if (bz && document.activeElement !== bz) bz.checked = !!st.beep;
    renderCover();
  }

  const PROT_FIELDS = [
    ['ovp', '过压保护', 'V'], ['ocp', '过流保护', 'A'], ['opp', '过功率', 'W'], ['lvp', '输入欠压', 'V'],
    ['otp', '过温保护', '℃'], ['ohp_min', '时间上限', '分钟（0 不限）'], ['oah', '容量上限', 'Ah（0 不限）'], ['owh', '能量上限', 'Wh（0 不限）'],
  ];

  function renderProt() {
    const p = S.prot;
    if (!p || isGpd()) return;
    q('[data-ps-protform]').innerHTML = PROT_FIELDS.map(([k, label, unit]) =>
      `<div class="form-row wide"><label>${label}</label><input type="text" data-ps-prot="${k}" value="${p[k]}" placeholder="${unit}" title="${unit}"></div>`).join('') + `
      <label class="switch-row"><input type="checkbox" class="switch" data-ps-prot="ini" ${p.ini ? 'checked' : ''}> 上电自动打开输出</label>
      <div class="btn-row"><button type="button" class="btn btn-sm" data-ps="protsave">保存保护参数</button></div>
      <p class="hint">先设好过压保护再调高电压，否则会立即触发保护。</p>`;
  }

  function renderGroups() {
    const g = S.groups;
    if (!g || isGpd()) return;
    q('[data-ps-groups]').innerHTML = `<table class="ps-gtab"><tbody>${g.map((x) => `
      <tr><td class="mono">M${x.group}</td><td class="mono">${x.vset.toFixed(2)} V</td><td class="mono">${x.iset.toFixed(3)} A</td>
        <td>${x.group ? `<button type="button" class="btn btn-ghost btn-sm" data-ps-recall="${x.group}">调用</button>` : '<span class="hint-inline">当前</span>'}
        ${x.group ? `<button type="button" class="btn btn-ghost btn-sm" data-ps-store="${x.group}" title="把当前电压/限流存入此组">存入</button>` : ''}</td></tr>`).join('')}
      </tbody></table>`;
  }

  // ------------------------------------------------------------------
  function renderLegend() {
    q('[data-ps-legend]').innerHTML = series().map((s) => `<button type="button" class="chip ${S.hidden[s.key] ? '' : 'active'}" style="--chip:${s.color}" data-ps-series="${s.key}"><span class="dot"></span>${s.label}</button>`).join('');
  }

  function draw() {
    if (!S.el || !S.visible) return;
    const cv = q('[data-ps-canvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const now = Date.now() / 1000;
    const t0 = now - S.win;
    const SER = series();
    const width = SER[SER.length - 1].idx + 1;
    const pts = S.hist.filter((x) => x[0] >= t0 && x.length >= width);
    const pad = { l: 8, r: 8, t: 10, b: 22 };
    const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
    ctx.strokeStyle = L.cssVar('--grid');
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let i = 0; i <= 6; i++) { const x = Math.round(pad.l + pw * i / 6) + 0.5; ctx.moveTo(x, pad.t); ctx.lineTo(x, pad.t + ph); }
    for (let j = 0; j <= 4; j++) { const y = Math.round(pad.t + ph * j / 4) + 0.5; ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + pw, y); }
    ctx.stroke();
    ctx.fillStyle = L.cssVar('--muted');
    ctx.font = `11px ${L.cssVar('--mono')}`;
    ctx.textAlign = 'center';
    for (let i = 0; i <= 6; i++) ctx.fillText(`-${Math.round(S.win * (1 - i / 6))}s`, pad.l + pw * i / 6, h - 6);
    if (!pts.length) {
      ctx.fillText(online() ? '等待数据…' : isLocal() ? '已交还面板控制' : '电源未连接', w / 2, h / 2);
      return;
    }
    const X = (t) => pad.l + (t - t0) / S.win * pw;
    const labels = [];
    for (const s of SER) {
      if (S.hidden[s.key]) continue;
      let mx = 0;
      for (const p of pts) mx = Math.max(mx, p[s.idx]);
      const top = mx > 0 ? mx * 1.15 : 1;
      const Y = (v) => pad.t + ph - v / top * ph;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 1.6;
      ctx.setLineDash(s.dash ? [5, 3] : []);
      ctx.beginPath();
      pts.forEach((p, k) => { const x = X(p[0]), y = Y(p[s.idx]); if (k) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
      ctx.stroke();
      labels.push([s, top]);
    }
    ctx.setLineDash([]);
    ctx.textAlign = 'left';
    const colW = SER.length > 3 ? 130 : 150;
    labels.forEach(([s, top], k) => {
      const row = SER.length > 3 ? Math.floor(k / 3) : 0, col = SER.length > 3 ? k % 3 : k;
      ctx.fillStyle = s.color;
      ctx.fillText(`${s.label} 满格 ${L.fmtSI(top, s.unit, 3)}`, pad.l + 6 + col * colW, pad.t + 12 + row * 14);
    });
    const tip = q('[data-ps-tip]');
    if (S.hover) {
      const t = t0 + (S.hover.x - pad.l) / pw * S.win;
      let best = null, bd = Infinity;
      for (const p of pts) { const d = Math.abs(p[0] - t); if (d < bd) { bd = d; best = p; } }
      if (best) {
        const x = X(best[0]);
        ctx.strokeStyle = L.cssVar('--ink-2'); ctx.globalAlpha = 0.5;
        ctx.beginPath(); ctx.moveTo(x + 0.5, pad.t); ctx.lineTo(x + 0.5, pad.t + ph); ctx.stroke(); ctx.globalAlpha = 1;
        tip.innerHTML = `${new Date(best[0] * 1000).toLocaleTimeString('zh-CN', { hour12: false })}<br>` +
          SER.map((s) => `<span style="color:${s.color}">${s.label} ${best[s.idx].toFixed(s.unit === 'A' || isGpd() ? 3 : 2)} ${s.unit}</span>`).join('<br>');
        tip.classList.remove('hidden');
        tip.style.left = `${Math.min(w - tip.offsetWidth - 6, x + 12)}px`;
        tip.style.top = '14px';
      }
    } else tip.classList.add('hidden');
  }

  // ------------------------------------------------------------------
  async function post(path, b, btn, okMsg) {
    const r = await L.run(btn, () => L.post(path, b), okMsg);
    if (r && r.status) { S.st = r.status; render(); }
    return r;
  }

  function applySet(btn) {
    const v = L.parseSI(q('[data-ps-set="voltage"]').value);
    const a = L.parseSI(q('[data-ps-set="current"]').value);
    if (!isFinite(v) || !isFinite(a)) { L.toast('电压、限流需为数字', 'error'); return; }
    post('/api/psu/set', { voltage: v, current: a }, btn, '已写入电源').then(() => {
      S.el.querySelectorAll('[data-ps-set]').forEach((e) => e.classList.remove('dirty'));
    });
  }

  function applyChannel(n, btn) {
    const vi = q(`[data-ps-set="voltage"][data-ch="${n}"]`), ai = q(`[data-ps-set="current"][data-ch="${n}"]`);
    const v = L.parseSI(vi.value), a = L.parseSI(ai.value);
    if (!isFinite(v) || !isFinite(a)) { L.toast('电压、限流需为数字', 'error'); return; }
    post('/api/psu/set', { channel: n, voltage: v, current: a }, btn, `已写入 CH${n}`).then((r) => {
      if (r) { vi.classList.remove('dirty'); ai.classList.remove('dirty'); }
    });
  }

  function bind() {
    S.el.addEventListener('click', (e) => {
      const sr = e.target.closest('[data-ps-series]');
      if (sr) { S.hidden[sr.dataset.psSeries] = !S.hidden[sr.dataset.psSeries]; renderLegend(); draw(); return; }
      const wb = e.target.closest('[data-ps-win] button');
      if (wb) { S.win = parseInt(wb.dataset.v, 10); S.el.querySelectorAll('[data-ps-win] button').forEach((b) => b.classList.toggle('active', b === wb)); draw(); return; }
      const pr = e.target.closest('[data-ps-preset]');
      if (pr) {
        const i = isGpd() ? q(`[data-ps-set="voltage"][data-ch="${S.focusCh}"]`) : q('[data-ps-set="voltage"]');
        if (i && !i.disabled) { i.value = pr.dataset.psPreset; i.classList.add('dirty'); }
        return;
      }
      const ap = e.target.closest('[data-ps-apply]');
      if (ap) { applyChannel(parseInt(ap.dataset.psApply, 10), ap); return; }
      const sq = e.target.closest('[data-ps-seqrun]');
      if (sq) {
        const ms = L.parseSI(q('[data-ps-seq="delay"]').value);
        if (!isFinite(ms) || ms < 0 || ms > 5000) { L.toast('间隔需为 0–5000 ms', 'error'); return; }
        const on = sq.dataset.psSeqrun === 'on';
        const b = { on, order: q('[data-ps-seq="order"]').value.split(',').map(Number), delay: ms / 1000,
          master: q('[data-ps-seq="master"]').checked };
        L.run(sq, () => L.post('/api/psu/sequence', b, { timeout: 20000 }), on ? '上电时序完成' : '下电时序完成')
          .then((r) => { if (r && r.status) { S.st = r.status; render(); } });
        return;
      }
      const tk = e.target.closest('[data-ps-track-set]');
      if (tk) { post('/api/psu/track', { mode: tk.dataset.psTrackSet }, tk, `已切换为${tk.textContent}`); return; }
      const rc = e.target.closest('[data-ps-recall]');
      if (rc) {
        post(`/api/psu/groups/${rc.dataset.psRecall}/recall`, {}, rc, `已调用 M${rc.dataset.psRecall}`).then(() => { if (!isGpd()) loadGroups(); });
        return;
      }
      const so = e.target.closest('[data-ps-store]');
      if (so && S.st) {
        const b = isGpd() ? {} : { vset: S.st.vset, iset: S.st.iset };
        L.run(so, () => L.post(`/api/psu/groups/${so.dataset.psStore}`, b), `已存入 M${so.dataset.psStore}`).then((r) => { if (r && !isGpd()) loadGroups(); });
        return;
      }
      const b = e.target.closest('[data-ps]');
      if (!b) return;
      switch (b.dataset.ps) {
        case 'release': {
          const resuming = isLocal();
          L.run(b, () => L.post(resuming ? '/api/psu/resume' : '/api/psu/release', {}, resuming ? { timeout: 20000 } : {}),
            resuming ? '已恢复上位机控制' : '已交还面板控制，串口已释放')
            .then((r) => { if (r && r.status) { S.st = r.status; render(); } else renderCover(); });
          break;
        }
        case 'resume':
          L.run(b, () => L.post('/api/psu/resume', {}, { timeout: 20000 }), '已恢复上位机控制')
            .then((r) => { if (r && r.status) { S.st = r.status; render(); } else renderCover(); });
          break;
        case 'out': post('/api/psu/output', { on: !(S.st && S.st.output) }, b); break;
        case 'clear': post('/api/psu/clear_protect', {}, b, '保护已清除'); break;
        case 'apply': applySet(b); break;
        case 'protload': loadProt(b); break;
        case 'groups': loadGroups(b); break;
        case 'protsave': {
          const d = {};
          for (const [k] of PROT_FIELDS) {
            const v = L.parseSI(q(`[data-ps-prot="${k}"]`).value);
            if (!isFinite(v)) { L.toast('保护参数需为数字', 'error'); return; }
            d[k] = v;
          }
          d.ini = q('[data-ps-prot="ini"]').checked;
          L.run(b, () => L.post('/api/psu/protection', d), '保护参数已保存').then((r) => { if (r) { S.prot = r.protection; renderProt(); } });
          break;
        }
        default: break;
      }
    });
    S.el.addEventListener('focusin', (e) => { if (e.target.dataset && e.target.dataset.ch) S.focusCh = parseInt(e.target.dataset.ch, 10); });
    S.el.addEventListener('input', (e) => { if (e.target.dataset.psSet) e.target.classList.add('dirty'); });
    S.el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing && e.target.dataset.psSet) {
        e.preventDefault();
        if (e.target.dataset.ch) applyChannel(parseInt(e.target.dataset.ch, 10), q(`[data-ps-apply="${e.target.dataset.ch}"]`));
        else applySet(q('[data-ps="apply"]'));
      }
    });
    S.el.addEventListener('change', (e) => {
      const co = e.target.dataset.psChout;
      if (co) {
        const n = parseInt(co, 10);
        const on = e.target.checked;
        // 以电源回读为准：失败时 render() 会把开关拨回去
        post('/api/psu/channel_output', { channel: n, on }, e.target, on ? `CH${n} 已恢复设定` : `CH${n} 已置 0 V（软件关断）`)
          .then((r) => { if (!r) render(); });
        return;
      }
      const k = e.target.dataset.psMisc;
      if (!k) return;
      const v = e.target.type === 'checkbox' ? e.target.checked : (k === 'temp_unit' ? e.target.value : parseInt(e.target.value, 10));
      post('/api/psu/settings', { [k]: v }, null);
    });
    const cv = q('[data-ps-canvas]');
    cv.addEventListener('mousemove', (e) => { const r = cv.getBoundingClientRect(); S.hover = { x: e.clientX - r.left }; draw(); });
    cv.addEventListener('mouseleave', () => { S.hover = null; draw(); });
  }

  L.registerView('psu', { title: '电源', mount, show, hide, onEvent });
})();
