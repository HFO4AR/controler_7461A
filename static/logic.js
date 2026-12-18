/* 逻辑分析仪页：与 DSView 功能对齐（见 docs/DSVIEW_PARITY.md）
 * 采集（单次/重复/循环/立即、进度、停止）、触发（简单/高级/串行）、设备选项、多光标、测量、搜索、
 * 通道颜色/排序/隐藏/分组、协议解码（区间、注释行显示）、文件（会话/导出/配置/截图）、快捷键。 */
(() => {
  'use strict';
  if (!window.Lab) return;
  const L = window.Lab;

  const COLORS = ['#e6b422', '#e8743b', '#d64d6f', '#a36fe0', '#3d8fe0', '#22aca0', '#5fb34a', '#9a988f',
    '#f2a3c0', '#7fc7ff', '#c9d65a', '#ff9f6e', '#b38cff', '#5ed6c5', '#e3c48f', '#8fa3b8'];
  const CUR_COLORS = ['#3d8fe0', '#e8743b', '#22aca0', '#d64d6f', '#a36fe0', '#c9a227', '#5fb34a', '#ff6fb0'];
  const ANN_COLORS = ['#3d8fe0', '#22aca0', '#e6b422', '#a36fe0', '#e8743b', '#5fb34a', '#d64d6f', '#4fb8e8',
    '#b9a63a', '#ff8f6e', '#9c7cf0', '#3fbfa8'];
  const LABEL_W = 116, RULER_H = 26, ANN_H = 22, PAD_R = 10, TRIG_ZONE = 24;
  const LS_KEY = 'lab-logic-stacks-v2';
  const LS_FMT = 'lab-logic-numfmt';
  const LS_VIEW = 'lab-logic-view-v1';
  // 触发条件字符（与 DSView 相同）
  const TRIG_CHARS = ['X', '0', '1', 'R', 'F', 'C'];
  const TRIG_LABEL = { X: '忽略', 0: '低', 1: '高', R: '上升沿', F: '下降沿', C: '任意沿' };
  const TRIG_ICON = { X: '', 0: '低', 1: '高', R: '↑', F: '↓', C: '↕' };
  const TRIG_CYCLE = ['X', 'R', 'F', 'C', '1', '0'];
  const STATE_TEXT = {
    idle: '空闲', waiting_trigger: '等待触发', capturing: '采集中', uploading: '上传中',
    done: '完成', stopped: '已停止', error: '出错',
  };

  const S = {
    root: null, meta: null, settings: null, cap: null, win: null,
    view: { start: 0, end: 1 }, hover: null, hoverRow: null,
    cursors: [], curSeq: 0, dragCursor: null,
    stacks: [], decMeta: null, decById: {}, engine: null, numFormat: 'hex', dec: null, tabRows: null,
    decRunSeq: 0, decWinSeq: 0, tabTimer: 0, measure: null, selected: null,
    visible: false, running: false, clientRepeat: false, keepAbort: true,
    status: null, pollTimer: 0,
    fetchSeq: 0, fetchTimer: 0, raf: 0, drag: null, layout: null, nameTimer: 0, decSeq: 0,
    trig: null, trigDirty: false, trigSupported: true,
    panel: 'trigger', vp: null, pulse: null, pulseTimer: 0, pulseSeq: 0,
    searchPat: {}, searchMark: null, searchSeq: 0,
    pairs: [], edgePair: [null, null], hiddenRows: new Set(), regionStacks: {},
    labelDrag: null, support: { pulse: null, edges: null, search: null, export: null, profile: null },
  };
  const $ = (sel) => S.root.querySelector(sel);
  const esc = L.esc;

  // ------------------------------------------------------------------
  // 显示设置（每个浏览器各自保存）
  // ------------------------------------------------------------------
  function defaultView() {
    return { colors: {}, order: [], hidden: [], groups: [], rowH: 34, font: 12, ruler: 'time',
      center: false, autoscroll: true, hoverMeasure: true };
  }
  function loadView() {
    try {
      const v = JSON.parse(localStorage.getItem(LS_VIEW) || 'null');
      if (v && typeof v === 'object') return { ...defaultView(), ...v };
    } catch (_) { /* 忽略 */ }
    return defaultView();
  }
  function saveView() {
    try { localStorage.setItem(LS_VIEW, JSON.stringify(S.vp)); } catch (_) { /* 忽略 */ }
  }

  // ------------------------------------------------------------------
  // 格式化
  // ------------------------------------------------------------------
  const sr = () => (S.cap ? S.cap.samplerate : 1);
  const t0 = () => (S.cap && S.cap.trigger_pos != null ? S.cap.trigger_pos : 0);
  const sampleTime = (s) => (s - t0()) / sr();
  const fmtT = (sec, d = 4) => L.fmtSI(sec, 's', d);
  const fmtPos = (s) => (S.vp.ruler === 'sample' ? fmtCount(Math.round(s)) + ' 点' : fmtT(sampleTime(s), 5));
  const hwColor = (hw) => (S.vp.colors[hw] || COLORS[hw % COLORS.length]);
  const chColor = (i) => hwColor(S.cap && S.cap.channels[i] ? S.cap.channels[i].hw : i);
  const curColor = (c) => CUR_COLORS[(c.id - 1) % CUR_COLORS.length];
  function fmtCount(n) {
    if (n >= 1e9) return +(n / 1e9).toFixed(3) + ' G';
    if (n >= 1e6) return +(n / 1e6).toFixed(3) + ' M';
    if (n >= 1e3) return +(n / 1e3).toFixed(3) + ' k';
    return String(n);
  }
  function niceStep(x) {
    const p = Math.pow(10, Math.floor(Math.log10(x)));
    const m = x / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
  }
  // 设备上所有通道（按硬件编号）；没有设置时退回采集里的通道
  function allChannels() {
    if (S.settings && S.settings.channels) return S.settings.channels.map((c) => ({ hw: c.index, name: c.name, enabled: c.enabled }));
    if (S.cap) return S.cap.channels.map((c) => ({ hw: c.hw, name: c.name, enabled: true }));
    return [];
  }
  const nChars = () => Math.max(1, ...allChannels().map((c) => c.hw + 1));
  const chName = (hw) => {
    const c = allChannels().find((x) => x.hw === hw);
    return c && c.name && c.name !== `D${hw}` ? `D${hw} ${c.name}` : `D${hw}`;
  };
  const capIndexOf = (hw) => (S.cap ? S.cap.channels.findIndex((c) => c.hw === hw) : -1);
  const notFound = (e) => /404|Not Found|不存在|未找到该接口/i.test(String(e && e.message));

  // ------------------------------------------------------------------
  // 页面结构
  // ------------------------------------------------------------------
  function mount(el) {
    S.root = el;
    S.vp = loadView();
    el.innerHTML = `
      <div class="dev-page lg-page">
        ${L.deviceBar('logic', { actions: '<button type="button" class="btn btn-ghost btn-sm" id="lgDevOptBtn" title="设备选项（O）">设备选项</button>' })}
        <div class="lg-banner hidden" id="lgBanner"></div>
        <div class="dev-layout">
          <div class="dev-main">
            <section class="card lg-wave-card">
              <div class="lg-toolbar">
                <button type="button" class="btn btn-primary lg-run" id="lgRun" title="开始 / 停止（S）">开始</button>
                <button type="button" class="btn btn-sm" id="lgInstant" title="立即采集，忽略触发（I）">立即采集</button>
                <select id="lgMode" title="采集方式" aria-label="采集方式">
                  <option value="single">单次</option><option value="repeat">重复</option><option value="loop">循环（滚动）</option>
                </select>
                <span class="lg-interval hidden" id="lgIntervalBox"><input type="number" id="lgInterval" min="0" step="0.1" value="1" aria-label="重复间隔"> 秒</span>
                <div class="lg-status" id="lgStatus"><div class="progress"><span id="lgProg" style="width:0%"></span></div><span id="lgStatusText">空闲</span></div>
                <span class="flex-spacer"></span>
                <div class="lg-menu-wrap">
                  <button type="button" class="btn btn-ghost btn-sm" id="lgFileBtn" aria-haspopup="true">文件 ▾</button>
                  <div class="lg-menu hidden" id="lgFileMenu" role="menu">
                    <button type="button" data-file="open">打开会话（.dsl / .sr / .csv / .vcd）…</button>
                    <button type="button" data-file="save">保存会话（.dsl）</button>
                    <div class="lg-menu-sep"></div>
                    <div class="lg-menu-title">导出波形</div>
                    <div class="lg-menu-row">
                      <select id="lgExpFmt" aria-label="导出格式"><option value="csv">CSV</option><option value="vcd">VCD</option><option value="sr">sigrok（.sr）</option><option value="dsl">DSView（.dsl）</option><option value="gnuplot">gnuplot</option></select>
                      <select id="lgExpRange" aria-label="导出范围"><option value="all">全部</option><option value="cursors">两个光标之间</option></select>
                      <button type="button" class="btn btn-sm" data-file="export">导出</button>
                    </div>
                    <div class="lg-menu-row"><label for="lgImpRate" class="hint-inline">CSV 采样率</label><input id="lgImpRate" type="text" placeholder="无时间列时，如 1M" autocomplete="off"></div>
                    <div class="lg-menu-sep"></div>
                    <button type="button" data-file="profile">保存 / 加载配置…</button>
                    <button type="button" data-file="profile-default">恢复默认配置</button>
                    <div class="lg-menu-sep"></div>
                    <button type="button" data-file="shot">截图（PNG）</button>
                  </div>
                </div>
                <div class="lg-menu-wrap">
                  <button type="button" class="btn btn-ghost btn-sm" id="lgViewBtn" aria-haspopup="true">显示 ▾</button>
                  <div class="lg-menu lg-menu-view hidden" id="lgViewMenu"></div>
                </div>
                <button type="button" class="icon-btn icon-btn-sm" id="lgKeysBtn" title="快捷键" aria-label="快捷键">?</button>
                <input type="file" id="lgFile" class="hidden" accept=".dsl,.sr,.csv,.txt,.vcd">
                <input type="color" id="lgColor" class="lg-color-input" tabindex="-1" aria-hidden="true">
              </div>
              <div class="lg-wavehead">
                <span class="hint-inline lg-capinfo" id="lgCapInfo">无数据</span>
                <span class="flex-spacer"></span>
                <div class="seg" role="group" aria-label="刻度">
                  <button type="button" data-ruler="time">时间</button><button type="button" data-ruler="sample">采样点</button>
                </div>
                <div class="seg" role="group" aria-label="缩放">
                  <button type="button" data-zoom="out" title="缩小（↓）">−</button>
                  <button type="button" data-zoom="in" title="放大（↑）">+</button>
                  <button type="button" data-zoom="fit" title="显示全部（双击波形）">全部</button>
                </div>
              </div>
              <div class="lg-canvas-wrap" id="lgWrap">
                <canvas id="lgCanvas" tabindex="0" aria-label="逻辑分析仪波形"></canvas>
                <div class="lg-empty" id="lgEmpty">
                  <strong>还没有采集数据</strong>
                  <span>连接设备后点「开始」（S），或在「文件」里打开会话 / 导入 CSV、VCD、.sr、.dsl 文件</span>
                </div>
                <div class="lg-tip hidden" id="lgTip"></div>
              </div>
              <div class="lg-cursorbar">
                <div class="lg-curlist" id="lgCurList"></div>
                <button type="button" class="btn btn-ghost btn-sm" id="lgCurAdd" title="在视图中央添加光标（也可双击刻度栏、Shift+单击波形）">＋ 光标</button>
                <button type="button" class="btn btn-ghost btn-sm" id="lgCurClear">清除光标</button>
                <button type="button" class="btn btn-ghost btn-sm" id="lgGoTrig">跳到触发点</button>
                <span class="lg-hovert">指针 <b class="lg-mono" id="lgHover">—</b></span>
              </div>
              <p class="hint">滚轮缩放 · 拖动平移 · 双击波形显示全部 · 双击刻度栏或 Shift+单击添加光标，拖动光标标签移动，右键光标标签删除 ·
                单击通道名右侧的触发标记切换简单触发，拖动通道名排序，右键通道名改颜色/隐藏</p>
            </section>
            <section class="card lg-table-card">
              <div class="card-head">
                <h2>解码数据</h2>
                <div class="head-tools">
                  <input type="search" id="lgTabQ" class="lg-tab-q" placeholder="筛选内容…" autocomplete="off" aria-label="筛选解码数据">
                  <span class="hint-inline" id="lgRowCount">0 条</span>
                  <button type="button" class="btn btn-ghost btn-sm" id="lgRowsCsv">导出 CSV</button>
                  <button type="button" class="btn btn-ghost btn-sm" id="lgRowsTxt">导出 TXT</button>
                </div>
              </div>
              <div class="lg-dec-msg hidden" id="lgDecMsg"></div>
              <div class="chip-row lg-tab-rows" id="lgTabRows"></div>
              <div class="table-wrap lg-table">
                <table>
                  <thead><tr><th>时间</th><th>解码器</th><th>行</th><th>内容</th><th>十六进制</th></tr></thead>
                  <tbody id="lgRows"><tr><td colspan="5" class="lg-muted">添加解码器后显示解码结果</td></tr></tbody>
                </table>
              </div>
              <div class="btn-row lg-tab-more hidden" id="lgTabMoreRow"><button type="button" class="btn btn-ghost btn-sm" id="lgTabMore">加载更多</button></div>
            </section>
          </div>
          <aside class="dev-side">
            <section class="card">
              <div class="card-head"><h2>采集设置</h2><span class="hint-inline" id="lgDur"></span></div>
              <div class="form-row"><label for="lgRate">采样率</label><select id="lgRate"></select></div>
              <div class="form-row"><label for="lgSamples">采样深度</label><select id="lgSamples"></select></div>
              <div class="lg-devopts hidden" id="lgDevOpts"></div>
              <div class="lg-trigsum" id="lgTrigSum"></div>
              <div class="lg-ch-head"><span>通道</span>
                <span class="lg-ch-tools"><button type="button" class="btn btn-ghost btn-sm" id="lgChAll">全部启用</button><button type="button" class="btn btn-ghost btn-sm" id="lgChNone">全部禁用</button></span></div>
              <div class="lg-ch-grid" id="lgChList"></div>
              <p class="hint" id="lgCapHint"></p>
            </section>

            <section class="card lg-tools">
              <div class="seg seg-wide lg-tabs" role="tablist">
                <button type="button" data-panel="trigger" title="触发（T）">触发</button>
                <button type="button" data-panel="measure" title="测量（M）">测量</button>
                <button type="button" data-panel="search" title="搜索（R）">搜索</button>
              </div>
              <div class="lg-panel" data-pane="trigger" id="lgTrigPane"></div>
              <div class="lg-panel hidden" data-pane="measure" id="lgMeasPane"></div>
              <div class="lg-panel hidden" data-pane="search" id="lgSearchPane"></div>
            </section>

            <section class="card lg-dec-card" id="lgDecCard">
              <div class="card-head"><h2>协议解码</h2>
                <div class="head-tools"><span class="hint-inline" id="lgDecCount"></span>
                  <button type="button" class="btn btn-sm btn-primary" id="lgDecodeAll">解码</button></div></div>
              <p class="hint lg-engine-msg" id="lgEngineMsg">正在加载解码器…</p>
              <div id="lgDecList" class="lg-dec-list"></div>
              <div class="lg-dec-pick">
                <input type="search" id="lgDecSearch" placeholder="搜索协议：uart、i2c、can、1-wire、usb…（D）" autocomplete="off" aria-label="搜索协议">
                <div class="lg-dec-results" id="lgDecResults"></div>
              </div>
              <div class="form-row lg-numfmt"><label for="lgNumFmt">数值格式</label>
                <select id="lgNumFmt"><option value="hex">十六进制</option><option value="dec">十进制</option><option value="oct">八进制</option><option value="bin">二进制</option><option value="ascii">ASCII</option></select></div>
              <p class="hint">点击搜索结果即添加；需要堆叠的协议会自动带上底层解码器。采集或导入后自动重新解码。</p>
            </section>
          </aside>
        </div>
        <div class="lg-ctx hidden" id="lgCtx" role="menu"></div>
        <div class="lg-pop hidden" id="lgKeys">
          <h3>快捷键（与 DSView 相同）</h3>
          <dl class="kbd-list">
            <dt><kbd>S</kbd></dt><dd>开始 / 停止采集</dd>
            <dt><kbd>I</kbd></dt><dd>立即采集（忽略触发）</dd>
            <dt><kbd>T</kbd></dt><dd>触发面板</dd>
            <dt><kbd>D</kbd></dt><dd>协议解码</dd>
            <dt><kbd>M</kbd></dt><dd>测量面板</dd>
            <dt><kbd>R</kbd></dt><dd>搜索面板</dd>
            <dt><kbd>O</kbd></dt><dd>设备选项</dd>
            <dt><kbd>PageUp</kbd> <kbd>PageDown</kbd></dt><dd>向前 / 向后翻一页</dd>
            <dt><kbd>←</kbd> <kbd>→</kbd></dt><dd>平移</dd>
            <dt><kbd>↑</kbd> <kbd>↓</kbd></dt><dd>放大 / 缩小</dd>
            <dt><kbd>Delete</kbd></dt><dd>删除最后一个光标</dd>
          </dl>
        </div>
        <div class="modal-layer hidden" id="lgDlg">
          <div class="modal lg-dlg" role="dialog" aria-modal="true" aria-labelledby="lgDlgTitle">
            <h3 id="lgDlgTitle"></h3>
            <div id="lgDlgBody"></div>
            <div class="btn-row modal-actions" id="lgDlgActions"></div>
          </div>
        </div>
      </div>`;
    bind();
    L.updateDeviceBars();
    loadDecoders();
    renderPanels();
    renderViewMenu();
    syncRulerSeg();
    init();
  }

  async function init() {
    try {
      S.meta = await L.api('/api/logic/meta');
      if (S.meta.capture_modes) $('#lgMode').innerHTML = S.meta.capture_modes.map((m) => `<option value="${esc(m.value)}">${esc(m.label)}</option>`).join('');
      fillRateDepth();
      loadDecoderMeta();
      await loadSettings();
      if (S.settings && S.cap == null) {
        const d = await L.api('/api/logic/settings');
        if (d.capture) await loadCapture(d.capture, true);
      }
      pollStatus(true);
    } catch (e) {
      L.toast('逻辑分析仪页面初始化失败：' + e.message, 'error');
    }
    updateBanner();
  }

  function fillRateDepth() {
    if (!S.meta) return;
    // 设备选项里如果给出了当前模式可用的采样率，以它为准
    const devRate = ((S.settings && S.settings.device_options) || []).find((o) => o.key === 'samplerate');
    const rates = devRate && devRate.options && devRate.options.length ? devRate.options.map((o) => +o.value) : S.meta.samplerates;
    $('#lgRate').innerHTML = rates.map((r) => `<option value="${r}">${L.fmtSI(r, 'Hz', 3)}</option>`).join('');
    const devDepth = ((S.settings && S.settings.device_options) || []).find((o) => o.key === 'samples');
    const counts = devDepth && devDepth.options && devDepth.options.length ? devDepth.options.map((o) => +o.value)
      : ((S.settings && S.settings.sample_counts) || S.meta.sample_counts);
    $('#lgSamples').innerHTML = counts.map((n) => `<option value="${n}">${fmtCount(n)}</option>`).join('');
  }

  // ------------------------------------------------------------------
  // 设置
  // ------------------------------------------------------------------
  async function loadSettings() {
    const d = await L.api('/api/logic/settings');
    S.settings = d.settings;
    fillRateDepth();
    renderSettings();
    if (d.capture && (!S.cap || S.cap.id !== d.capture.id)) await loadCapture(d.capture, true);
  }

  function renderSettings() {
    const s = S.settings;
    if (!s) return;
    const rate = $('#lgRate');
    if (![...rate.options].some((o) => +o.value === s.samplerate)) rate.insertAdjacentHTML('beforeend', `<option value="${s.samplerate}">${L.fmtSI(s.samplerate, 'Hz', 3)}</option>`);
    rate.value = String(s.samplerate);
    const smp = $('#lgSamples');
    if (![...smp.options].some((o) => +o.value === s.samples)) smp.insertAdjacentHTML('beforeend', `<option value="${s.samples}">${fmtCount(s.samples)}</option>`);
    smp.value = String(s.samples);
    $('#lgDur').textContent = '时长 ' + fmtT(s.samples / s.samplerate, 3);
    // 采集方式
    if (s.capture_mode) $('#lgMode').value = s.capture_mode;
    if (s.repeat_interval != null && document.activeElement !== $('#lgInterval')) $('#lgInterval').value = s.repeat_interval;
    $('#lgIntervalBox').classList.toggle('hidden', $('#lgMode').value !== 'repeat');
    // 通道
    const list = $('#lgChList');
    if (!list.contains(document.activeElement)) {
      list.innerHTML = s.channels.map((c) => `
        <label class="lg-ch" style="--ch:${hwColor(c.index)}">
          <input type="checkbox" data-chen="${c.index}" ${c.enabled ? 'checked' : ''} aria-label="启用 D${c.index}">
          <span class="lg-ch-id">D${c.index}</span>
          <input type="text" class="lg-ch-name" data-chname="${c.index}" value="${c.name === `D${c.index}` ? '' : esc(c.name)}" placeholder="命名…" maxlength="24" aria-label="D${c.index} 名称">
          <button type="button" class="lg-ch-color" data-chcolor="${c.index}" title="通道颜色" aria-label="D${c.index} 颜色"></button>
        </label>`).join('');
    }
    renderDevOpts($('#lgDevOpts'));
    // 触发
    S.trigSupported = !!(s.trigger && 'mode' in s.trigger);
    if (!S.trigDirty) S.trig = normTrig(s.trigger);
    renderTrigSummary();
    if (S.panel === 'trigger' && !$('#lgTrigPane').contains(document.activeElement)) renderTrigPane();
    if (S.panel === 'search' && !$('#lgSearchPane').contains(document.activeElement)) renderSearchPane();
    syncCaptureControls();
    if (!$('#lgDlg').classList.contains('hidden') && S.dlgKind === 'devopts') renderDevOptsDialog();
  }

  function renderDevOpts(box) {
    if (!box) return;
    const opts = ((S.settings && S.settings.device_options) || []).filter((o) => o.key !== 'samplerate' && o.key !== 'samples');
    box.classList.toggle('hidden', !opts.length);
    if (!opts.length) { box.innerHTML = ''; return; }
    if (box.contains(document.activeElement)) return;
    box.innerHTML = opts.map((o) => {
      const id = box.id + '_' + String(o.key).replace(/\W/g, '_');
      let ctl;
      if (o.type === 'select') {
        ctl = `<select id="${id}" data-devopt="${esc(o.key)}">${(o.options || []).map((x) => `<option value="${esc(x.value)}" ${String(x.value) === String(o.value) ? 'selected' : ''}>${esc(x.label)}</option>`).join('')}</select>`;
      } else if (o.type === 'bool') {
        ctl = `<label class="switch-row lg-sw"><input id="${id}" type="checkbox" class="switch" data-devopt="${esc(o.key)}" ${o.value ? 'checked' : ''}> ${o.value ? '开' : '关'}</label>`;
      } else {
        ctl = `<div class="num-input"><input id="${id}" type="number" step="any" data-devopt="${esc(o.key)}" value="${esc(o.value ?? '')}"${o.min != null ? ` min="${o.min}"` : ''}${o.max != null ? ` max="${o.max}"` : ''}>${o.unit ? `<span class="hint-inline">${esc(o.unit)}</span>` : ''}</div>`;
      }
      return `<div class="form-row"><label for="${id}" title="${esc(o.hint || '')}">${esc(o.label)}</label>${ctl}</div>`;
    }).join('');
  }

  function devOptChange(e) {
    const key = e.target.dataset.devopt;
    if (key === undefined) return;
    const o = ((S.settings && S.settings.device_options) || []).find((x) => String(x.key) === key);
    if (!o) return;
    let v = e.target.value;
    if (o.type === 'select') {
      const m = (o.options || []).find((x) => String(x.value) === v);
      if (m) v = m.value;
    } else if (o.type === 'bool') {
      v = e.target.checked;
    } else {
      v = parseFloat(v);
      if (!isFinite(v)) { L.toast(`${o.label} 需要数字`, 'error'); return; }
    }
    saveSettings({ device_options: { [key]: v } });
  }

  async function saveSettings(patch) {
    try {
      const d = await L.post('/api/logic/settings', patch);
      S.settings = d.settings;
      fillRateDepth();
      renderSettings();
      return true;
    } catch (e) {
      L.toast(e.message, 'error');
      loadSettings().catch(() => {});
      return false;
    }
  }

  function online() {
    const st = L.device('logic');
    return !!st && st.state === 'online';
  }

  function syncCaptureControls() {
    const st = L.device('logic');
    const on = online();
    const fileMode = st && st.conn && st.conn.type === 'file';
    const busy = st && st.busy;
    $('#lgRun').disabled = !S.running && (!on || fileMode || !!busy);
    $('#lgInstant').disabled = S.running || !on || fileMode || !!busy;
    let hint = '';
    if (busy) hint = '联合测量正在使用逻辑分析仪。';
    else if (!st) hint = '';
    else if (fileMode) hint = '当前为「仅导入文件」模式，可在连接设置中切换到 DSLogic、sigrok 设备或模拟器。';
    else if (!on) hint = '设备未连接：' + (st.message || '');
    else if (st.sim) hint = `模拟器（16 通道）：D0 UART 115200、D1/D2 I²C、D3–D6 SPI、D7 1 kHz、D8 PWM 20 kHz、D9–D12 4 位计数器、D13 100 kHz、D14 50 Hz；单次最长 ${S.meta ? S.meta.sim_max_duration : 2} 秒。`;
    $('#lgCapHint').textContent = hint;
    updateRunUI();
  }

  function updateBanner() {
    const st = L.device('logic');
    const el = $('#lgBanner');
    if (!el || !st) return;
    const ex = st.extra || {};
    if (st.conn && st.conn.type === 'sigrok' && ex.sigrok_available === false) {
      el.innerHTML = `<strong>需要 sigrok-cli</strong><span>${esc(S.meta ? S.meta.install_hint : '未找到 sigrok-cli')}</span>
        <button type="button" class="btn btn-sm" data-devact="config">连接设置</button>`;
      el.classList.remove('hidden');
    } else {
      el.classList.add('hidden');
    }
  }

  // ------------------------------------------------------------------
  // 采集控制（异步采集 + 状态；后端不支持时退回同步采集）
  // ------------------------------------------------------------------
  function updateRunUI() {
    const b = $('#lgRun');
    if (!b) return;
    b.textContent = S.running ? '停止' : '开始';
    b.classList.toggle('btn-danger', S.running);
    b.classList.toggle('btn-primary', !S.running);
    const st = S.status;
    const p = st && st.progress != null ? Math.max(0, Math.min(1, st.progress)) : (S.running ? null : 0);
    const prog = $('#lgProg');
    prog.style.width = p == null ? '100%' : `${Math.round(p * 100)}%`;
    prog.parentElement.classList.toggle('lg-indet', S.running && p == null);
    let text = st ? (STATE_TEXT[st.state] || st.state) : '空闲';
    if (st && st.message && (st.state === 'error' || st.state === 'stopped')) {
      text = st.message.startsWith(text) ? st.message : text + '：' + st.message;
    }
    if (S.running && st && st.count > 1) text += ` · 第 ${st.count} 次`;
    if (S.running && p != null && st && /captur|upload/.test(st.state)) text += ` ${Math.round(p * 100)}%`;
    $('#lgStatusText').textContent = text;
    $('#lgStatus').className = 'lg-status ' + (st ? 'st-' + st.state : '');
  }

  function captureTimeout() {
    const s = S.settings;
    return Math.max(15000, (s ? s.samples / s.samplerate : 1) * 3000 + 30000);
  }

  async function startStop(instant) {
    if (S.running) { stopCapture(); return; }
    if (!online()) { L.toast('逻辑分析仪未连接', 'error'); return; }
    S.running = true;
    S.status = { state: instant ? 'capturing' : 'waiting_trigger', progress: null };
    updateRunUI();
    syncCaptureControls();
    const mode = $('#lgMode').value;
    try {
      const d = await L.post('/api/logic/capture', { async: true, instant: !!instant, capture_mode: mode }, { timeout: captureTimeout() });
      if (d && d.capture && !d.started && !d.status) {
        // 旧后端：同步采集已完成
        S.running = false;
        S.status = { state: 'done', progress: 1 };
        if (d.capture.note) L.toast(d.capture.note, 'info');
        await loadCapture(d.capture, needFit(d.capture));
        if (mode !== 'single' && !instant) clientRepeatLoop();
      } else {
        S.status = d.status || S.status;
        pollStatus();
      }
    } catch (e) {
      S.running = false;
      S.status = { state: 'error', message: e.message };
      L.toast('采集失败：' + e.message, 'error');
    }
    updateRunUI();
    syncCaptureControls();
  }

  // 后端没有异步采集时，在前端重复 / 循环
  async function clientRepeatLoop() {
    S.clientRepeat = true;
    S.running = true;
    updateRunUI();
    while (S.clientRepeat && S.visible && online()) {
      const mode = $('#lgMode').value;
      const gap = mode === 'repeat' ? Math.max(0, parseFloat($('#lgInterval').value) || 0) * 1000 : 150;
      await new Promise((r) => setTimeout(r, gap));
      if (!S.clientRepeat) break;
      try {
        S.status = { state: 'capturing', progress: null, count: (S.status && S.status.count || 1) + 1 };
        updateRunUI();
        const d = await L.post('/api/logic/capture', {}, { timeout: captureTimeout() });
        await loadCapture(d.capture, needFit(d.capture));
      } catch (e) {
        L.toast('采集失败：' + e.message, 'error');
        break;
      }
    }
    S.clientRepeat = false;
    S.running = false;
    S.status = { state: 'stopped', progress: 0 };
    updateRunUI();
    syncCaptureControls();
  }

  async function stopCapture() {
    if (S.clientRepeat) { S.clientRepeat = false; return; }
    try {
      const d = await L.post('/api/logic/capture/stop', { keep: S.keepAbort });
      if (d && d.status) S.status = d.status;
    } catch (e) {
      if (!notFound(e)) L.toast('停止失败：' + e.message, 'error');
      S.running = false;
    }
    pollStatus();
  }

  async function pollStatus(once) {
    clearTimeout(S.pollTimer);
    let st;
    try {
      const d = await L.api('/api/logic/capture/status');
      st = d.status || d;
    } catch (e) {
      if (notFound(e)) { if (!S.clientRepeat) S.running = false; updateRunUI(); return; }
      if (!once) S.pollTimer = setTimeout(() => pollStatus(), 1000);
      return;
    }
    applyStatus(st);
    if (S.running && !once) S.pollTimer = setTimeout(() => pollStatus(), S.visible ? 400 : 1500);
  }

  function applyStatus(st) {
    if (!st || !st.state) return;
    const was = S.running;
    S.status = st;
    S.running = st.running != null ? !!st.running : ['waiting_trigger', 'capturing', 'uploading'].includes(st.state);
    if (was && !S.running && st.state === 'error') L.toast('采集出错：' + (st.message || ''), 'error');
    if (was && !S.running && st.state === 'done' && (!S.cap || (st.capture_id && st.capture_id !== S.cap.id))) {
      loadSettings().catch(() => {});
    }
    updateRunUI();
    syncCaptureControls();
    if (S.running && !S.pollTimer) S.pollTimer = setTimeout(() => pollStatus(), 400);
  }

  function needFit(c) {
    return !S.cap || S.cap.samples !== c.samples || S.cap.samplerate !== c.samplerate;
  }

  // ------------------------------------------------------------------
  // 采集数据
  // ------------------------------------------------------------------
  async function loadCapture(summary, fit) {
    const prev = S.cap;
    S.cap = summary;
    const total = summary.samples;
    if (fit || !prev) {
      S.view = { start: 0, end: total };
      if (prev && prev.samples !== total) { S.cursors = []; S.searchMark = null; }
      if (S.vp.center && summary.trigger_pos != null) {
        const half = Math.min(summary.trigger_pos, total - summary.trigger_pos);
        if (half > 10) S.view = { start: summary.trigger_pos - half, end: summary.trigger_pos + half };
      }
    } else {
      const span = S.view.end - S.view.start;
      if ($('#lgMode').value === 'loop' && S.vp.autoscroll) {
        S.view = { start: Math.max(0, total - span), end: total };
      } else {
        S.view.end = Math.min(S.view.end, total);
        S.view.start = Math.max(0, Math.min(S.view.start, S.view.end - 10));
      }
    }
    S.cursors.forEach((c) => { c.s = Math.min(c.s, total); });
    S.win = null;
    S.pulse = null;
    $('#lgEmpty').classList.add('hidden');
    const src = summary.source ? summary.source + ' · ' : '';
    $('#lgCapInfo').textContent = `${src}${L.fmtSI(summary.samplerate, 'Hz', 3)} · ${fmtCount(summary.samples)} 点 · ${fmtT(summary.duration, 3)}`
      + (summary.trigger_pos != null ? ' · 已触发' : '');
    renderCursors();
    await fetchWindow(true);
    runDecoders(true);
    refreshMeasure();
  }

  function scheduleFetch() {
    clearTimeout(S.fetchTimer);
    S.fetchTimer = setTimeout(() => { fetchWindow(false); fetchDecodeWindow(false); }, 90);
  }

  function needFetch() {
    const w = S.win;
    if (!w || !S.cap) return true;
    if (S.view.start < w.start || S.view.end > w.end) return true;
    const dec = w.channels.some((c) => c.decimated);
    return dec && (S.view.end - S.view.start) < (w.end - w.start) / 4;
  }

  async function fetchWindow(force) {
    if (!S.cap || (!force && !needFetch())) { draw(); return; }
    const span = S.view.end - S.view.start;
    const start = Math.max(0, Math.floor(S.view.start - span));
    const end = Math.min(S.cap.samples, Math.ceil(S.view.end + span));
    const seq = ++S.fetchSeq;
    try {
      const d = await L.api(`/api/logic/capture?start=${start}&end=${end}&max_edges=20000`);
      if (seq !== S.fetchSeq) return;
      if (d.capture.id !== S.cap.id) { S.cap = d.capture; }
      S.win = d.window;
      layoutCanvas();
      draw();
    } catch (e) {
      if (seq === S.fetchSeq) L.toast('读取波形失败：' + e.message, 'error');
    }
  }

  // ------------------------------------------------------------------
  // 触发
  // ------------------------------------------------------------------
  function emptyStage() {
    const n = nChars();
    return { value0: 'X'.repeat(n), value1: 'X'.repeat(n), logic: 'or', inv0: false, inv1: false,
      count0: 1, count1: 1, contiguous: false };
  }

  function normTrig(t) {
    const n = nChars();
    const base = { mode: 'none', position: S.settings && S.settings.pretrigger != null ? S.settings.pretrigger : 10,
      simple: {}, advanced: { stages: 1, list: [emptyStage()] },
      serial: { start: {}, stop: {}, clock: {}, data_channel: 0, bits: 8, value: 0 } };
    if (!t) return base;
    if ('mode' in t) {
      const adv = t.advanced || {};
      const list = (adv.list || []).map((x) => ({ ...emptyStage(), ...x }));
      while (list.length < 16) list.push(emptyStage());
      return {
        mode: t.mode || 'none',
        position: t.position != null ? t.position : base.position,
        simple: { ...(t.simple || {}) },
        advanced: { stages: Math.max(1, Math.min(16, adv.stages || 1)), list },
        serial: { ...base.serial, ...(t.serial || {}) },
      };
    }
    // 旧格式 {type, channel}
    base.mode = t.type && t.type !== 'none' ? 'simple' : 'none';
    if (base.mode === 'simple') base.simple = { [t.channel]: t.type === 'falling' ? 'F' : 'R' };
    const list = [emptyStage()];
    while (list.length < 16) list.push(emptyStage());
    base.advanced.list = list;
    return base;
  }

  function trigPayload(t) {
    const p = { mode: t.mode, position: +t.position };
    p.simple = {};
    for (const [k, v] of Object.entries(t.simple)) if (v && v !== 'X') p.simple[k] = v;
    p.advanced = { stages: t.advanced.stages, list: t.advanced.list.slice(0, t.advanced.stages).map((x) => ({ ...x,
      value0: padTrig(x.value0), value1: padTrig(x.value1), count0: Math.max(1, +x.count0 || 1), count1: Math.max(1, +x.count1 || 1) })) };
    const cl = (o) => { const r = {}; for (const [k, v] of Object.entries(o || {})) if (v && v !== 'X') r[k] = v; return r; };
    p.serial = { start: cl(t.serial.start), stop: cl(t.serial.stop), clock: cl(t.serial.clock),
      data_channel: +t.serial.data_channel, bits: Math.max(1, Math.min(16, +t.serial.bits || 8)), value: +t.serial.value || 0 };
    return p;
  }

  function padTrig(s) {
    const n = nChars();
    s = String(s || '').toUpperCase().replace(/[^X01RFC]/g, '');
    return (s + 'X'.repeat(n)).slice(0, n);
  }

  async function applyTrigger(t) {
    S.trig = t || S.trig;
    const payload = trigPayload(S.trig);
    // 旧后端只认 {type, channel}：同时带上，单通道上升/下降沿时仍能工作
    const one = Object.entries(payload.simple);
    if (payload.mode === 'simple' && one.length === 1 && /^[RF]$/.test(one[0][1])) {
      payload.type = one[0][1] === 'R' ? 'rising' : 'falling';
      payload.channel = +one[0][0];
    } else if (payload.mode === 'none') {
      payload.type = 'none';
    }
    const okSave = await saveSettings({ trigger: payload, pretrigger: payload.position });
    if (okSave) {
      S.trigDirty = false;
      if (!S.trigSupported && payload.mode !== 'none' && !(payload.type && payload.type !== 'none')) {
        L.toast('当前后端只支持单通道上升 / 下降沿触发，其它触发条件尚未生效', 'error');
      }
    }
    renderTrigPane();
  }

  function trigDesc(t) {
    if (!t || t.mode === 'none') return '不触发（立即采集）';
    if (t.mode === 'simple') {
      const parts = Object.entries(t.simple).filter(([, v]) => v && v !== 'X').map(([k, v]) => `${chName(+k)} ${TRIG_LABEL[v]}`);
      return parts.length ? '简单触发：' + parts.join('，') : '简单触发（未设置条件）';
    }
    if (t.mode === 'advanced') return `高级触发：${t.advanced.stages} 级`;
    if (t.mode === 'serial') return `串行触发：数据 ${chName(+t.serial.data_channel)}，${t.serial.bits} 位，值 0x${(+t.serial.value >>> 0).toString(16).toUpperCase()}`;
    return '';
  }

  function renderTrigSummary() {
    const t = S.trig;
    $('#lgTrigSum').innerHTML = `<span>触发：${esc(trigDesc(t))}${t && t.mode !== 'none' ? ` · 位置 ${t.position}%` : ''}</span>
      <button type="button" class="btn btn-ghost btn-sm" data-panelgo="trigger">设置</button>`;
  }

  function trigSelect(attr, hw, val) {
    return `<select ${attr}="${hw}" aria-label="D${hw} 触发条件">${TRIG_CHARS.map((c) =>
      `<option value="${c}" ${c === (val || 'X') ? 'selected' : ''}>${TRIG_LABEL[c]}</option>`).join('')}</select>`;
  }

  function flagGrid(kind, obj) {
    return `<div class="lg-trig-grid">${allChannels().map((c) => `<label><span>${esc(chName(c.hw))}</span>${trigSelect(`data-serflag="${kind}" data-hw`, c.hw, obj[c.hw])}</label>`).join('')}</div>`;
  }

  function renderTrigPane() {
    const box = $('#lgTrigPane');
    const t = S.trig || normTrig(null);
    S.trig = t;
    const modes = [['none', '无'], ['simple', '简单'], ['advanced', '高级'], ['serial', '串行']];
    let body = '';
    if (t.mode === 'simple') {
      body = `<div class="lg-trig-grid">${allChannels().map((c) =>
        `<label style="--ch:${hwColor(c.hw)}"><span>${esc(chName(c.hw))}</span>${trigSelect('data-simple', c.hw, t.simple[c.hw])}</label>`).join('')}</div>
        <p class="hint">也可以直接单击波形左侧通道名右边的触发标记循环切换。多个通道同时满足时触发。</p>`;
    } else if (t.mode === 'advanced') {
      const n = nChars();
      const head = Array.from({ length: n }, (_, i) => (i % 10)).join('');
      body = `<div class="form-row"><label for="lgStages">级数</label><select id="lgStages">${Array.from({ length: 16 }, (_, i) =>
        `<option value="${i + 1}" ${t.advanced.stages === i + 1 ? 'selected' : ''}>${i + 1} 级</option>`).join('')}</select></div>
        <p class="hint">每个字符对应一个通道（从左到右 D0、D1…）：X 忽略 · 0 低 · 1 高 · R 上升沿 · F 下降沿 · C 任意沿。逐级满足后触发。</p>
        ${t.advanced.list.slice(0, t.advanced.stages).map((st, i) => `
        <div class="lg-stage" data-stage="${i}">
          <div class="lg-stage-head">第 ${i + 1} 级
            <select data-stagef="logic" aria-label="两组条件的关系"><option value="or" ${st.logic === 'or' ? 'selected' : ''}>两组条件满足其一（或）</option><option value="and" ${st.logic === 'and' ? 'selected' : ''}>两组条件同时满足（与）</option></select>
            <label class="lg-inline" title="计数必须连续满足"><input type="checkbox" data-stagef="contiguous" ${st.contiguous ? 'checked' : ''}> 连续</label></div>
          ${[0, 1].map((k) => `
          <div class="lg-cond">
            <span class="lg-cond-lab">条件 ${k + 1}</span>
            <span class="lg-cond-in"><span class="lg-cond-ruler lg-mono">${head}</span>
              <input type="text" class="lg-mono" data-stagef="value${k}" value="${esc(padTrig(st['value' + k]))}" maxlength="${n}" spellcheck="false" aria-label="第 ${i + 1} 级条件 ${k + 1}"></span>
            <label class="lg-inline"><input type="checkbox" data-stagef="inv${k}" ${st['inv' + k] ? 'checked' : ''}> 取反</label>
            <label class="lg-inline">计数 <input type="number" min="1" max="65535" data-stagef="count${k}" value="${st['count' + k] || 1}"></label>
          </div>`).join('')}
        </div>`).join('')}`;
    } else if (t.mode === 'serial') {
      const sv = t.serial;
      body = `<div class="lg-sub">起始标志</div>${flagGrid('start', sv.start || {})}
        <div class="lg-sub">停止标志</div>${flagGrid('stop', sv.stop || {})}
        <div class="lg-sub">时钟标志</div>${flagGrid('clock', sv.clock || {})}
        <div class="form-row"><label for="lgSerData">数据通道</label><select id="lgSerData">${allChannels().map((c) => `<option value="${c.hw}" ${+sv.data_channel === c.hw ? 'selected' : ''}>${esc(chName(c.hw))}</option>`).join('')}</select></div>
        <div class="form-row"><label for="lgSerBits">数据位数</label><input id="lgSerBits" type="number" min="1" max="16" value="${sv.bits || 8}"></div>
        <div class="form-row"><label for="lgSerVal">数据值</label><div class="num-input"><input id="lgSerVal" type="text" class="lg-mono" value="${(+sv.value >>> 0).toString(16).toUpperCase()}" placeholder="十六进制"><span class="hint-inline" id="lgSerDec">= ${+sv.value >>> 0}</span></div></div>
        <p class="hint">在起始标志出现后，按时钟标志采样数据通道，凑满指定位数且等于数据值时触发；停止标志出现则重新开始。</p>`;
    } else {
      body = '<p class="hint">不设置触发：按「开始」立即采集。</p>';
    }
    box.innerHTML = `
      <div class="seg seg-wide lg-trigmode">${modes.map(([v, l]) => `<button type="button" data-tmode="${v}" class="${t.mode === v ? 'active' : ''}">${l}</button>`).join('')}</div>
      ${t.mode !== 'none' ? `<div class="form-row"><label for="lgTrigPos">触发位置</label>
        <div class="lg-range"><input id="lgTrigPos" type="range" min="0" max="100" step="1" value="${t.position}"><b class="lg-mono" id="lgTrigPosV">${t.position}%</b></div></div>` : ''}
      ${body}
      ${!S.trigSupported ? '<p class="hint warn-text">当前后端只支持单通道上升 / 下降沿触发；多通道、高级与串行触发需要更新后端。</p>' : ''}
      <div class="btn-row">
        <button type="button" class="btn btn-primary btn-sm" id="lgTrigApply">应用触发${S.trigDirty ? ' ●' : ''}</button>
        <button type="button" class="btn btn-ghost btn-sm" id="lgTrigClear">清除触发</button>
      </div>`;
  }

  function trigPaneInput(e) {
    const t = S.trig;
    const el = e.target;
    if (el.id === 'lgTrigPos') { t.position = +el.value; $('#lgTrigPosV').textContent = el.value + '%'; S.trigDirty = true; return; }
    if (el.id === 'lgSerVal') {
      const v = parseInt(el.value.replace(/^0x/i, '') || '0', 16);
      if (isFinite(v)) { t.serial.value = v >>> 0; $('#lgSerDec').textContent = '= ' + (v >>> 0); el.classList.remove('invalid'); } else el.classList.add('invalid');
      S.trigDirty = true;
      return;
    }
    if (el.id === 'lgSerBits') { t.serial.bits = +el.value; S.trigDirty = true; return; }
    const st = el.closest('[data-stage]');
    if (st && el.dataset.stagef) {
      const stage = t.advanced.list[+st.dataset.stage];
      const f = el.dataset.stagef;
      if (/^value/.test(f)) {
        const cur = el.selectionStart;
        el.value = el.value.toUpperCase().replace(/[^X01RFC]/g, '');
        stage[f] = el.value;
        try { el.setSelectionRange(cur, cur); } catch (_) { /* 忽略 */ }
      } else if (el.type === 'checkbox') stage[f] = el.checked;
      else if (el.type === 'number') stage[f] = Math.max(1, +el.value || 1);
      else stage[f] = el.value;
      S.trigDirty = true;
    }
  }

  function trigPaneChange(e) {
    const t = S.trig;
    const el = e.target;
    if (el.dataset.simple !== undefined) {
      t.simple[el.dataset.simple] = el.value;
      applyTrigger();
      return;
    }
    if (el.dataset.serflag) {
      t.serial[el.dataset.serflag] = { ...(t.serial[el.dataset.serflag] || {}), [el.dataset.hw]: el.value };
      S.trigDirty = true;
      return;
    }
    if (el.id === 'lgStages') { t.advanced.stages = +el.value; S.trigDirty = true; renderTrigPane(); return; }
    if (el.id === 'lgSerData') { t.serial.data_channel = +el.value; S.trigDirty = true; return; }
    if (el.id === 'lgTrigPos') { applyTrigger(); return; }
    if (el.closest('[data-stage]') && el.dataset.stagef) { trigPaneInput(e); if (el.dataset.stagef.startsWith('value')) el.value = padTrig(el.value); }
  }

  function trigPaneClick(e) {
    const m = e.target.closest('[data-tmode]');
    if (m) { S.trig.mode = m.dataset.tmode; S.trigDirty = true; renderTrigPane(); if (m.dataset.tmode === 'none') applyTrigger(); return; }
    if (e.target.id === 'lgTrigApply') { applyTrigger(); return; }
    if (e.target.id === 'lgTrigClear') {
      const pos = S.trig.position;
      S.trig = normTrig(null);
      S.trig.position = pos;
      applyTrigger();
    }
  }

  // 单击波形左侧触发标记：循环切换该通道的简单触发
  function cycleSimpleTrigger(hw) {
    const t = S.trig || normTrig(S.settings && S.settings.trigger);
    const cur = t.simple[hw] || 'X';
    const next = TRIG_CYCLE[(TRIG_CYCLE.indexOf(cur) + 1) % TRIG_CYCLE.length];
    t.simple[hw] = next;
    if (t.mode !== 'simple') t.mode = 'simple';
    S.trig = t;
    applyTrigger();
    draw();
  }

  // ------------------------------------------------------------------
  // 测量
  // ------------------------------------------------------------------
  function renderMeasPane() {
    const box = $('#lgMeasPane');
    const cs = S.cursors;
    const opt = (sel) => `<option value="">—</option>${cs.map((c) => `<option value="${c.id}" ${String(sel) === String(c.id) ? 'selected' : ''}>光标 ${c.id}</option>`).join('')}`;
    if (!S.pairs.length && cs.length >= 2) S.pairs = [[cs[0].id, cs[1].id]];
    if (S.edgePair[0] == null && cs.length >= 2) S.edgePair = [cs[0].id, cs[1].id];
    const pairRows = S.pairs.map((p, i) => {
      const a = cs.find((c) => c.id === +p[0]), b = cs.find((c) => c.id === +p[1]);
      let d = '—', n = '—', f = '—';
      if (a && b && S.cap) {
        const ds = Math.abs(b.s - a.s);
        d = fmtT(ds / sr(), 5); n = fmtCount(Math.round(ds)); f = ds ? L.fmtSI(sr() / ds, 'Hz', 5) : '—';
      }
      return `<tr><td><select data-pair="${i}" data-k="0">${opt(p[0])}</select></td><td><select data-pair="${i}" data-k="1">${opt(p[1])}</select></td>
        <td class="lg-mono">${d}</td><td class="lg-mono">${n}</td><td class="lg-mono">${f}</td><td><button type="button" class="icon-btn icon-btn-sm" data-delpair="${i}" aria-label="删除">×</button></td></tr>`;
    }).join('');
    box.innerHTML = `
      <label class="switch-row"><input type="checkbox" class="switch" id="lgHoverMeas" ${S.vp.hoverMeasure ? 'checked' : ''}> 启用悬停测量（鼠标停在脉冲上显示脉宽、周期、频率、占空比）</label>
      <div class="lg-pulse" id="lgPulse">${pulseHtml()}</div>
      <div class="lg-sub">光标距离</div>
      ${cs.length < 2 ? '<p class="hint">至少需要两个光标：点「＋ 光标」、双击刻度栏或 Shift+单击波形添加。</p>' : `
      <div class="lg-meas-wrap"><table class="lg-meas"><thead><tr><th>从</th><th>到</th><th>时间</th><th>采样点</th><th>1/Δt</th><th></th></tr></thead>
        <tbody>${pairRows || '<tr><td colspan="6" class="lg-muted">点「添加一行」</td></tr>'}</tbody></table></div>
      <button type="button" class="btn btn-ghost btn-sm" id="lgPairAdd">添加一行</button>`}
      <div class="lg-sub">边沿计数</div>
      ${cs.length < 2 ? '<p class="hint">需要两个光标。</p>' : `
      <div class="lg-inline-row">光标 <select id="lgEdgeA">${opt(S.edgePair[0])}</select> 到 <select id="lgEdgeB">${opt(S.edgePair[1])}</select>
        <button type="button" class="btn btn-sm" id="lgEdgeGo">统计</button></div>
      <div class="lg-meas-wrap"><table class="lg-meas"><thead><tr><th>通道</th><th>上升沿</th><th>下降沿</th><th>全部</th></tr></thead><tbody id="lgEdges"><tr><td colspan="4" class="lg-muted">—</td></tr></tbody></table></div>`}
      <div class="lg-sub">通道统计 <span class="hint-inline" id="lgMeasScope">整段数据</span></div>
      <div class="lg-meas-wrap">
        <table class="lg-meas">
          <thead><tr><th>通道</th><th>频率</th><th>占空比</th><th>边沿</th></tr></thead>
          <tbody id="lgMeas"><tr><td colspan="4" class="lg-muted">—</td></tr></tbody>
        </table>
      </div>
      <label class="switch-row lg-meas-sel"><input type="checkbox" class="switch" id="lgMeasAB" ${S.measAB ? 'checked' : ''}> 只统计前两个光标之间</label>`;
    renderMeasTable();
  }

  function pulseHtml() {
    const p = S.pulse;
    if (!S.vp.hoverMeasure) return '<span class="hint-inline">悬停测量已关闭</span>';
    if (!p || !p.res) return '<span class="hint-inline">把鼠标移到某个通道的脉冲上</span>';
    const r = p.res;
    return `<b>${esc(chName(p.hw))}</b>
      <span>脉宽 <b class="lg-mono">${r.width != null ? fmtT(r.width, 5) : '—'}</b></span>
      <span>周期 <b class="lg-mono">${r.period != null ? fmtT(r.period, 5) : '—'}</b></span>
      <span>频率 <b class="lg-mono">${r.freq != null ? L.fmtSI(r.freq, 'Hz', 5) : '—'}</b></span>
      <span>占空比 <b class="lg-mono">${r.duty != null ? (+r.duty).toFixed(2) + ' %' : '—'}</b></span>
      <span class="hint-inline">${r.level ? '高电平' : '低电平'}脉冲</span>`;
  }

  async function refreshMeasure() {
    if (!S.cap) return;
    const two = S.cursors.length >= 2 ? [S.cursors[0].s, S.cursors[1].s] : null;
    const ab = S.measAB && two;
    const q = ab ? `?start=${Math.round(Math.min(...two))}&end=${Math.round(Math.max(...two))}` : '';
    try {
      const d = await L.api('/api/logic/measure' + q);
      S.measure = d.channels;
      S.measScope = ab ? '光标 1–2 之间' : '整段数据';
      renderMeasTable();
    } catch (_) { /* 无数据时忽略 */ }
  }

  function renderMeasTable() {
    const tb = $('#lgMeas');
    if (!tb || !S.measure) return;
    $('#lgMeasScope').textContent = S.measScope || '整段数据';
    tb.innerHTML = Object.entries(S.measure).map(([i, m]) => `
      <tr><td><i class="lg-dot" style="background:${hwColor(+(m.hw ?? i))}"></i>${esc(m.name)}</td>
        <td class="lg-mono">${m.freq ? L.fmtSI(m.freq, 'Hz', 5) : (m.edges ? '—' : `恒${m.level ? '高' : '低'}`)}</td>
        <td class="lg-mono">${m.duty != null ? m.duty.toFixed(1) + ' %' : '—'}</td>
        <td class="lg-mono" title="上升 ${m.rising} / 下降 ${m.falling}">${m.edges}</td></tr>`).join('');
  }

  async function countEdges() {
    const a = S.cursors.find((c) => c.id === +S.edgePair[0]), b = S.cursors.find((c) => c.id === +S.edgePair[1]);
    if (!a || !b) { L.toast('请选择两个光标', 'error'); return; }
    const start = Math.round(Math.min(a.s, b.s)), end = Math.round(Math.max(a.s, b.s));
    let data = null;
    if (S.support.edges !== false) {
      try {
        const d = await L.api(`/api/logic/edges?start=${start}&end=${end}`);
        data = d.channels || d.edges || d;
        S.support.edges = true;
      } catch (e) { if (notFound(e)) S.support.edges = false; else { L.toast(e.message, 'error'); return; } }
    }
    if (!data) {
      try { data = (await L.api(`/api/logic/measure?start=${start}&end=${end}`)).channels; } catch (e) { L.toast(e.message, 'error'); return; }
    }
    const rows = Array.isArray(data) ? data.map((m, i) => [m.hw ?? m.index ?? i, m]) : Object.entries(data);
    $('#lgEdges').innerHTML = rows.map(([i, m]) => `<tr><td><i class="lg-dot" style="background:${hwColor(+(m.hw ?? i))}"></i>${esc(m.name || chName(+i))}</td>
      <td class="lg-mono">${m.rising ?? '—'}</td><td class="lg-mono">${m.falling ?? '—'}</td><td class="lg-mono">${m.edges ?? ((m.rising || 0) + (m.falling || 0))}</td></tr>`).join('')
      || '<tr><td colspan="4" class="lg-muted">没有数据</td></tr>';
  }

  // 悬停测量：窗口数据足够精细时就地计算，否则问服务器
  function localPulse(capIdx, s) {
    const wd = S.win && S.win.channels[capIdx];
    if (!wd) return null;
    const edges = [];
    for (const it of wd.items) { if (typeof it !== 'number') { if (it[0] <= s + 1 && it[1] >= s - 1) return null; continue; } edges.push(it); }
    let k = 0;
    while (k < edges.length && edges[k] <= s) k++;
    const e0 = k > 0 ? edges[k - 1] : null, e1 = k < edges.length ? edges[k] : null;
    if (e0 == null || e1 == null) return null;
    const level = wd.init ^ (k & 1);
    const width = (e1 - e0) / sr();
    // 周期：与 e0 同方向的上一个 / 下一个边沿
    let period = null, duty = null;
    if (k + 1 < edges.length) {
      period = (edges[k + 1] - e0) / sr();
      const high = level ? (e1 - e0) : (edges[k + 1] - e1);
      duty = high / (edges[k + 1] - e0) * 100;
    } else if (k >= 2) {
      period = (e1 - edges[k - 2]) / sr();
      const high = level ? (e1 - e0) : (e0 - edges[k - 2]);
      duty = high / (e1 - edges[k - 2]) * 100;
    }
    return { level, start: e0, end: e1, width, period, freq: period ? 1 / period : null, duty };
  }

  function updatePulse(hw, capIdx, s) {
    clearTimeout(S.pulseTimer);
    if (!S.vp.hoverMeasure || capIdx < 0) { if (S.pulse) { S.pulse = null; showPulse(); } return; }
    const loc = localPulse(capIdx, s);
    if (loc) { S.pulse = { hw, res: loc, s }; showPulse(); return; }
    if (S.support.pulse === false) { S.pulse = null; showPulse(); return; }
    S.pulseTimer = setTimeout(async () => {
      const seq = ++S.pulseSeq;
      try {
        const d = await L.api(`/api/logic/pulse?ch=${hw}&index=${capIdx}&sample=${Math.round(s)}`);
        if (seq !== S.pulseSeq) return;
        S.support.pulse = true;
        const r = d.pulse || d;
        S.pulse = r && r.start != null ? { hw, s, res: { level: r.level, start: r.start, end: r.end,
          width: r.width_s ?? null, period: r.period_s ?? null, freq: r.freq ?? null, duty: r.duty ?? null } } : null;
      } catch (e) {
        if (notFound(e)) S.support.pulse = false;
        S.pulse = null;
      }
      showPulse();
    }, 150);
  }

  function showPulse() {
    const box = $('#lgPulse');
    if (box) box.innerHTML = pulseHtml();
    // 浮动读数：跟在鼠标旁边
    const tip = $('#lgTip');
    const p = S.pulse;
    if (p && p.res && S.mouse && S.vp.hoverMeasure) {
      const r = p.res;
      tip.innerHTML = `<b>${esc(chName(p.hw))}</b> ${r.level ? '高' : '低'}电平<br>`
        + `脉宽 <b class="lg-mono">${r.width != null ? fmtT(r.width, 4) : '—'}</b>　周期 <b class="lg-mono">${r.period != null ? fmtT(r.period, 4) : '—'}</b><br>`
        + `频率 <b class="lg-mono">${r.freq != null ? L.fmtSI(r.freq, 'Hz', 4) : '—'}</b>　占空比 <b class="lg-mono">${r.duty != null ? (+r.duty).toFixed(1) + ' %' : '—'}</b>`;
      tip.classList.remove('hidden');
      const wrap = $('#lgWrap').getBoundingClientRect();
      let x = S.mouse.x - wrap.left + 14, y = S.mouse.y - wrap.top + 16;
      if (x + tip.offsetWidth > wrap.width - 6) x = S.mouse.x - wrap.left - tip.offsetWidth - 14;
      if (y + tip.offsetHeight > wrap.height - 6) y = S.mouse.y - wrap.top - tip.offsetHeight - 10;
      tip.style.left = `${Math.max(4, x)}px`;
      tip.style.top = `${Math.max(4, y)}px`;
    } else tip.classList.add('hidden');
    draw();
  }

  // ------------------------------------------------------------------
  // 搜索
  // ------------------------------------------------------------------
  function renderSearchPane() {
    const box = $('#lgSearchPane');
    box.innerHTML = `
      <p class="hint">为每个通道选择条件，查找第一个同时满足所有条件的位置（与 DSView 相同：X 忽略、0 低、1 高、R 上升沿、F 下降沿、C 任意沿）。</p>
      <div class="lg-trig-grid">${allChannels().map((c) => `<label style="--ch:${hwColor(c.hw)}"><span>${esc(chName(c.hw))}</span>${trigSelect('data-search', c.hw, S.searchPat[c.hw])}</label>`).join('')}</div>
      <div class="btn-row">
        <button type="button" class="btn btn-sm" id="lgSearchPrev">上一个</button>
        <button type="button" class="btn btn-primary btn-sm" id="lgSearchNext">下一个</button>
        <button type="button" class="btn btn-ghost btn-sm" id="lgSearchClear">清除</button>
      </div>
      <p class="hint" id="lgSearchMsg">${S.searchMark != null ? '找到：' + fmtPos(S.searchMark) : ''}</p>`;
  }

  function searchPattern() {
    const n = nChars();
    let s = '';
    for (let i = 0; i < n; i++) s += S.searchPat[i] || 'X';
    return s;
  }

  async function doSearch(dir) {
    if (!S.cap) { L.toast('还没有采集数据', 'error'); return; }
    const pat = searchPattern();
    if (!/[01RFC]/.test(pat)) { L.toast('请至少为一个通道选择条件', 'error'); return; }
    const from = S.searchMark != null ? Math.round(S.searchMark) : (dir === 'prev' ? S.cap.samples : 0) + (dir === 'prev' ? 0 : -1);
    const msg = $('#lgSearchMsg');
    const seq = ++S.searchSeq;
    msg.textContent = '搜索中…';
    let res = null;
    if (S.support.search !== false) {
      try {
        res = await L.api(`/api/logic/search?pattern=${pat}&from=${from}&dir=${dir}`, { timeout: 60000 });
        S.support.search = true;
      } catch (e) {
        if (notFound(e)) S.support.search = false;
        else { msg.textContent = '搜索失败：' + e.message; return; }
      }
    }
    if (!res) res = localSearch(pat, from, dir);
    if (seq !== S.searchSeq) return;
    if (!res || !res.found) {
      msg.textContent = '未找到' + (res && res.local ? '（仅在当前加载范围内搜索）' : '');
      return;
    }
    S.searchMark = res.sample;
    msg.textContent = '找到：' + fmtPos(res.sample) + (res.local ? '（当前加载范围内）' : '');
    const span = S.view.end - S.view.start;
    setView(res.sample - span / 2, res.sample + span / 2);
  }

  // 后端没有搜索接口时，在已加载的窗口数据里搜索
  function localSearch(pat, from, dir) {
    if (!S.win) return { found: false, local: true };
    const conds = [];
    for (let i = 0; i < pat.length; i++) {
      if (pat[i] === 'X') continue;
      const ci = capIndexOf(i);
      if (ci < 0) continue;
      const wd = S.win.channels[ci];
      if (!wd || wd.items.some((x) => typeof x !== 'number')) return { found: false, local: true };
      conds.push({ c: pat[i], wd });
    }
    if (!conds.length) return { found: false, local: true };
    const levelAt = (wd, s) => { let lv = wd.init; for (const e of wd.items) { if (e > s) break; lv ^= 1; } return lv; };
    const isEdge = (wd, s) => wd.items.indexOf(s) >= 0;
    let cands = new Set();
    for (const { c, wd } of conds) if (/[RFC]/.test(c)) wd.items.forEach((e) => cands.add(e));
    if (!cands.size) conds.forEach(({ wd }) => wd.items.forEach((e) => cands.add(e)));
    cands.add(S.win.start);
    let list = [...cands].sort((a, b) => a - b);
    list = dir === 'prev' ? list.filter((s) => s < from).reverse() : list.filter((s) => s > from);
    for (const s of list) {
      const ok = conds.every(({ c, wd }) => {
        const lv = levelAt(wd, s);
        if (c === '0') return lv === 0;
        if (c === '1') return lv === 1;
        const e = isEdge(wd, s);
        if (c === 'C') return e;
        if (c === 'R') return e && lv === 1;
        return e && lv === 0;
      });
      if (ok) return { found: true, sample: s, local: true };
    }
    return { found: false, local: true };
  }

  // ------------------------------------------------------------------
  // 面板切换
  // ------------------------------------------------------------------
  function renderPanels() {
    S.root.querySelectorAll('[data-panel]').forEach((b) => b.classList.toggle('active', b.dataset.panel === S.panel));
    S.root.querySelectorAll('[data-pane]').forEach((p) => p.classList.toggle('hidden', p.dataset.pane !== S.panel));
    if (S.panel === 'trigger') renderTrigPane();
    if (S.panel === 'measure') renderMeasPane();
    if (S.panel === 'search') renderSearchPane();
  }

  function openPanel(name) {
    S.panel = name;
    renderPanels();
    const card = $('.lg-tools');
    card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    L.toast({ trigger: '触发面板', measure: '测量面板', search: '搜索面板' }[name], 'info', 900);
  }

  // ------------------------------------------------------------------
  // 光标
  // ------------------------------------------------------------------
  function addCursor(s) {
    if (!S.cap) return null;
    const c = { id: ++S.curSeq, s: Math.max(0, Math.min(S.cap.samples, s)) };
    S.cursors.push(c);
    renderCursors();
    draw();
    return c;
  }

  function renderCursors() {
    const box = $('#lgCurList');
    if (!box) return;
    box.innerHTML = S.cursors.length ? S.cursors.map((c) => `
      <span class="lg-curchip" style="--cc:${curColor(c)}" data-cur="${c.id}" title="单击跳到光标">
        <i>${c.id}</i><b class="lg-mono">${S.cap ? fmtPos(c.s) : '—'}</b>
        <button type="button" data-delcur="${c.id}" aria-label="删除光标 ${c.id}">×</button></span>`).join('')
      : '<span class="hint-inline">没有光标</span>';
    if (S.panel === 'measure' && !$('#lgMeasPane').contains(document.activeElement)) renderMeasPane();
  }

  function deleteCursor(id) {
    S.cursors = S.cursors.filter((c) => c.id !== id);
    S.pairs = S.pairs.filter((p) => +p[0] !== id && +p[1] !== id);
    if (S.edgePair.includes(id)) S.edgePair = [null, null];
    if (!S.cursors.length) S.curSeq = 0;
    renderCursors();
    draw();
    if (S.measAB) refreshMeasure();
  }

  function cursorAt(clientX) {
    const g = plotGeom();
    for (let i = S.cursors.length - 1; i >= 0; i--) {
      const c = S.cursors[i];
      const x = g.left + sx(c.s, g.x0, g.pw);
      if (Math.abs(clientX - x) <= 5) return c;
    }
    return null;
  }

  // ------------------------------------------------------------------
  // 解码器（元数据驱动：DSView / sigrok 解码器 + 内置兜底）
  // ------------------------------------------------------------------
  const COMMON_DECODERS = ['1:uart', '1:i2c', '1:spi', 'can', 'lin', 'onewire_link', 'ir_nec', 'pwm', 'i2s',
    'rgb_led_ws281x', 'jtag', 'swd', 'usb_signalling', 'modbus', 'dmx512', 'sdcard_spi', 'spiflash', 'eeprom24xx',
    'builtin:uart', 'builtin:i2c', 'builtin:spi'];
  const CH_HINTS = {
    rxtx: /UART|TX|RX/, rx: /RX|UART/, tx: /TX|UART/, scl: /SCL/, sda: /SDA/, clk: /SCK|SCLK|CLK/, sck: /SCK|SCLK|CLK/,
    mosi: /MOSI|SDI|DIN/, miso: /MISO|SDO|DOUT/, cs: /CS|SS|NSS/, data: /DATA|PWM|DIN/, din: /DIN|DATA|LED/,
  };
  const zh = (o, key) => (o && (o[key + '_zh'] || o[key])) || '';

  function loadDecoders() {
    try {
      const arr = JSON.parse(localStorage.getItem(LS_KEY) || 'null');
      if (Array.isArray(arr)) {
        S.stacks = arr.filter((st) => st && Array.isArray(st.layers) && st.layers.length)
          .map((st) => ({ uid: ++S.decSeq, layers: st.layers, region: st.region || null }));
      }
      const f = localStorage.getItem(LS_FMT);
      if (f) S.numFormat = f;
    } catch (_) { /* 无存储时忽略 */ }
  }

  function saveDecoders() {
    try {
      localStorage.setItem(LS_KEY, JSON.stringify(S.stacks.map((st) => ({ layers: st.layers, region: st.region || null }))));
      localStorage.setItem(LS_FMT, S.numFormat);
    } catch (_) { /* 忽略 */ }
  }

  async function loadDecoderMeta() {
    try {
      const d = await L.api('/api/logic/decoders', { timeout: 20000 });
      S.engine = d.engine;
      S.decMeta = d.decoders;
      S.decById = {};
      for (const m of d.decoders) S.decById[m.id] = m;
      try {
        const z = await L.api('/api/logic/decoders_zh');
        for (const [id, t] of Object.entries(z.decoders || {})) {
          const m = S.decById[id];
          if (!m) continue;
          for (const c of [...m.channels, ...m.optional_channels]) if (t.channels && t.channels[c.id]) c.name_zh = t.channels[c.id];
          for (const o of m.options) if (t.options && t.options[o.id]) o.desc_zh = t.options[o.id];
        }
      } catch (_) { /* 没有中文名时用原名 */ }
      S.stacks = S.stacks.filter((st) => st.layers.every((l) => S.decById[l.id]));
      const n = d.decoders.filter((m) => !m.builtin).length;
      $('#lgEngineMsg').textContent = d.engine.available
        ? `DSView 协议解码器 ${n} 个（另有 ${d.decoders.length - n} 个内置简易解码器）`
        : `${d.engine.message}。暂时只能使用内置 UART / I²C / SPI 解码器。`;
      $('#lgEngineMsg').classList.toggle('warn-text', !d.engine.available);
      $('#lgDecCount').textContent = `共 ${d.decoders.length} 种`;
      $('#lgNumFmt').value = S.numFormat;
      renderDecoders();
      renderPicker();
    } catch (e) {
      $('#lgEngineMsg').textContent = '读取解码器列表失败：' + e.message;
    }
  }

  function capChannels() {
    return S.cap ? S.cap.channels : (S.settings ? S.settings.channels.map((c) => ({ index: c.index, name: c.name, hw: c.index })) : []);
  }

  function guessChannels(m) {
    const chans = capChannels().map((c) => String(c.name || '').toUpperCase());
    const used = new Set();
    const out = {};
    const pick = (pd, required) => {
      const re = CH_HINTS[pd.id.toLowerCase()] || new RegExp(pd.id.replace(/[^A-Za-z0-9]/g, '').toUpperCase() || '^$');
      let i = chans.findIndex((n, k) => !used.has(k) && re.test(n));
      if (i < 0 && required) { i = chans.findIndex((_n, k) => !used.has(k)); }
      if (i >= 0) { used.add(i); out[pd.id] = i; } else out[pd.id] = null;
    };
    m.channels.forEach((c) => pick(c, true));
    m.optional_channels.forEach((c) => pick(c, false));
    return out;
  }

  function defaultOptions(m) {
    const o = {};
    for (const opt of m.options) o[opt.id] = opt.default;
    return o;
  }

  function makeLayer(m, bottom) {
    return { id: m.id, channels: bottom ? guessChannels(m) : {}, options: defaultOptions(m) };
  }

  function chainFor(m) {
    if (m.inputs.includes('logic')) return [m];
    const queue = [[m]];
    const seen = new Set([m.id]);
    while (queue.length) {
      const path = queue.shift();
      const top = path[0];
      const cands = S.decMeta.filter((d) => !seen.has(d.id) && !d.builtin && d.outputs.some((o) => top.inputs.includes(o)))
        .sort((a, b) => (a.id.startsWith('1:') ? 0 : 1) - (b.id.startsWith('1:') ? 0 : 1));
      for (const d of cands) {
        seen.add(d.id);
        const np = [d, ...path];
        if (d.inputs.includes('logic')) return np;
        if (np.length < 5) queue.push(np);
      }
    }
    return null;
  }

  function addDecoder(id) {
    const m = S.decById[id];
    if (!m) return;
    const chain = chainFor(m);
    if (!chain) { L.toast(`${m.name} 需要堆叠在其它解码器上，但没有找到可用的底层解码器`, 'error'); return; }
    S.stacks.push({ uid: ++S.decSeq, layers: chain.map((d, i) => makeLayer(d, i === 0)), region: null });
    saveDecoders();
    renderDecoders();
    $('#lgDecSearch').value = '';
    renderPicker();
    if (chain.length > 1) L.toast(`已添加 ${chain.map((d) => d.name).join(' → ')}`, 'info');
    if (S.cap) runDecoders(false);
  }

  function renderPicker() {
    const box = $('#lgDecResults');
    if (!S.decMeta) { box.innerHTML = ''; return; }
    const q = $('#lgDecSearch').value.trim().toLowerCase();
    let list;
    if (!q) {
      list = COMMON_DECODERS.map((id) => S.decById[id]).filter(Boolean);
    } else {
      const score = (m) => {
        const name = (m.name + ' ' + m.id).toLowerCase();
        if (name.includes(q)) return 0;
        if ((m.longname + ' ' + (m.longname_zh || '')).toLowerCase().includes(q)) return 1;
        if (m.tags.join(' ').toLowerCase().includes(q)) return 2;
        if ((m.desc + ' ' + (m.desc_zh || '')).toLowerCase().includes(q)) return 3;
        return 9;
      };
      list = S.decMeta.map((m) => [score(m), m]).filter(([s]) => s < 9).sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name)).map(([, m]) => m);
    }
    const total = list.length;
    list = list.slice(0, 60);
    box.innerHTML = (q ? '' : '<div class="lg-pick-title">常用协议（输入关键字搜索全部）</div>') + (list.length ? list.map((m) => `
      <button type="button" class="lg-pick" data-adddec="${esc(m.id)}" title="${esc(zh(m, 'desc') || zh(m, 'longname'))}">
        <span class="lg-pick-name">${esc(m.name)}</span>
        <span class="lg-pick-long">${esc(zh(m, 'longname'))}</span>
        ${m.inputs.includes('logic') ? '' : `<span class="lg-pick-tag">堆叠于 ${esc(m.inputs.join('/'))}</span>`}
        ${m.tags.length ? `<span class="lg-pick-tag">${esc(m.tags.join(' · '))}</span>` : ''}
      </button>`).join('') : '<p class="hint">没有匹配的协议。</p>') + (total > list.length ? `<p class="hint">还有 ${total - list.length} 个结果，请输入更具体的关键字。</p>` : '');
  }

  function chSelect(stUid, pd, value, required) {
    const chans = capChannels();
    return `<select data-st="${stUid}" data-li="0" data-decch="${esc(pd.id)}">${required ? '' : '<option value="">（不使用）</option>'}${chans.map((c, i) =>
      `<option value="${i}" ${String(value) === String(i) ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select>`;
  }

  function optField(stUid, li, opt, value) {
    if (opt.values && opt.values.length) {
      return `<select data-st="${stUid}" data-li="${li}" data-decopt="${esc(opt.id)}">${opt.values.map((v, k) =>
        `<option value="${k}" ${String(v) === String(value) ? 'selected' : ''}>${esc((opt.values_zh && opt.values_zh[k]) || v)}</option>`).join('')}</select>`;
    }
    const num = typeof opt.default === 'number';
    return `<input type="${num ? 'number' : 'text'}" step="any" data-st="${stUid}" data-li="${li}" data-decopt="${esc(opt.id)}" value="${esc(value ?? '')}">`;
  }

  function stackStatus(si) {
    if (!S.dec || !S.dec.summary) return '';
    const rows = S.dec.summary.rows.filter((r) => r.stack === si);
    const n = rows.reduce((a, r) => a + r.count, 0);
    const errs = S.dec.summary.errors.filter((e) => e.startsWith(`解码栈 ${si + 1}：`));
    return errs.length ? `<span class="lg-dec-err" title="${esc(errs.join('\n'))}">${esc(errs[0].replace(/^解码栈 \d+：/, ''))}</span>` : `${n} 条注解`;
  }

  function regionCtl(st) {
    const r = st.region;
    const cs = S.cursors;
    const opt = (sel) => cs.map((c) => `<option value="${c.id}" ${String(sel) === String(c.id) ? 'selected' : ''}>光标 ${c.id}</option>`).join('');
    return `<div class="lg-region">解码区间
      <select data-region="${st.uid}" aria-label="解码区间"><option value="all" ${!r ? 'selected' : ''}>全部数据</option><option value="cur" ${r ? 'selected' : ''}>两个光标之间</option></select>
      ${r ? `<select data-rega="${st.uid}" aria-label="起始光标">${opt(r[0])}</select>–<select data-regb="${st.uid}" aria-label="结束光标">${opt(r[1])}</select>` : ''}
      ${r && cs.length < 2 ? '<span class="hint-inline warn-text">需要两个光标</span>' : ''}</div>`;
  }

  function rowToggles(si) {
    if (!S.dec || !S.dec.summary) return '';
    const rows = S.dec.summary.rows.filter((r) => r.stack === si && r.count);
    if (!rows.length) return '';
    return `<div class="lg-rowvis"><span class="hint-inline">注释行：</span>${rows.map((r) => `<label class="lg-inline" title="在波形中显示/隐藏">
      <input type="checkbox" data-rowvis="${esc(r.key)}" ${S.hiddenRows.has(r.key) ? '' : 'checked'}> ${esc(r.desc)}</label>`).join('')}</div>`;
  }

  function renderDecoders() {
    const list = $('#lgDecList');
    if (!S.decMeta) return;
    if (!S.stacks.length) {
      list.innerHTML = '<p class="hint lg-nodec">尚未添加解码器：在下方搜索并点击协议即可添加。</p>';
      return;
    }
    list.innerHTML = S.stacks.map((st, si) => {
      const top = S.decById[st.layers[st.layers.length - 1].id];
      const stackable = S.decMeta.filter((d) => !d.builtin && top.outputs.length && d.inputs.some((x) => top.outputs.includes(x)));
      return `
        <div class="lg-stack" data-stack="${st.uid}">
          <div class="lg-stack-head">
            <strong>${st.layers.map((l) => esc(S.decById[l.id].name)).join(' → ')}</strong>
            <span class="hint-inline">${stackStatus(si)}</span>
            <button type="button" class="icon-btn icon-btn-sm" data-delstack="${st.uid}" aria-label="删除解码栈" title="删除">×</button>
          </div>
          ${regionCtl(st)}
          ${st.layers.map((l, li) => {
            const m = S.decById[l.id];
            return `
            <div class="lg-layer" data-li="${li}">
              <div class="lg-layer-head"><span title="${esc(zh(m, 'desc'))}">${li ? '↳ ' : ''}${esc(zh(m, 'longname') || m.name)}</span>
                ${li ? `<button type="button" class="icon-btn icon-btn-sm" data-dellayer="${st.uid}:${li}" title="移除这一层及以上" aria-label="移除">×</button>` : ''}</div>
              <div class="lg-dec-grid">
                ${li === 0 ? m.channels.map((c) => `<label title="${esc(zh(c, 'desc'))}">${esc(zh(c, 'name'))}${chSelect(st.uid, c, l.channels[c.id], true)}</label>`).join('')
                  + m.optional_channels.map((c) => `<label title="${esc(zh(c, 'desc'))}">${esc(zh(c, 'name'))}<span class="lg-optmark">可选</span>${chSelect(st.uid, c, l.channels[c.id], false)}</label>`).join('') : ''}
                ${m.options.map((o) => `<label title="${esc(o.id)}">${esc(zh(o, 'desc'))}${optField(st.uid, li, o, l.options[o.id] ?? o.default)}</label>`).join('')}
              </div>
            </div>`;
          }).join('')}
          ${rowToggles(si)}
          ${stackable.length ? `<div class="lg-stack-add"><select data-stackadd="${st.uid}"><option value="">＋ 在其上堆叠解码器…</option>${stackable.map((d) => `<option value="${esc(d.id)}">${esc(d.name)} · ${esc(zh(d, 'longname'))}</option>`).join('')}</select></div>` : ''}
        </div>`;
    }).join('');
  }

  function stackRegion(st) {
    if (!st.region) return null;
    const a = S.cursors.find((c) => c.id === +st.region[0]), b = S.cursors.find((c) => c.id === +st.region[1]);
    if (!a || !b) return null;
    return { start: Math.round(Math.min(a.s, b.s)), end: Math.round(Math.max(a.s, b.s)) };
  }

  async function runDecoders(auto) {
    if (!S.cap || !S.stacks.length) {
      S.dec = null;
      renderDecodeOutput();
      layoutCanvas();
      draw();
      return;
    }
    const capId = S.cap.id;
    const seq = ++S.decRunSeq;
    $('#lgDecMsg').textContent = '解码中…';
    $('#lgDecMsg').classList.remove('hidden');
    const stacks = S.stacks.map((st) => {
      const rg = stackRegion(st);
      return rg ? { layers: st.layers, start: rg.start, end: rg.end } : st.layers;
    });
    const body = { stacks, num_format: S.numFormat };
    try {
      const r = await L.post('/api/logic/decode', body, { timeout: 90000 });
      if (seq !== S.decRunSeq || !S.cap || S.cap.id !== capId) return;
      S.dec = { summary: r.result, win: r.window, table: r.table, capId };
      if (!S.tabRows || !S.tabRows.every((k) => r.result.rows.some((x) => x.key === k))) S.tabRows = null;
      if (r.result.errors.length && !auto) L.toast('部分解码出错：' + r.result.errors[0], 'error');
      if (S.tabRows || $('#lgTabQ').value.trim()) loadTable(true);
    } catch (e) {
      if (seq !== S.decRunSeq) return;
      S.dec = { error: e.message };
      if (!auto) L.toast('解码失败：' + e.message, 'error');
    }
    renderDecoders();
    renderDecodeOutput();
    layoutCanvas();
    draw();
  }

  function activeTabRows() {
    if (!S.dec || !S.dec.summary) return [];
    return S.tabRows || S.dec.summary.rows.filter((r) => r.table && r.count).map((r) => r.key);
  }

  function renderDecodeOutput() {
    const msg = $('#lgDecMsg');
    const chips = $('#lgTabRows');
    const tb = $('#lgRows');
    if (!S.dec) {
      msg.classList.add('hidden');
      chips.innerHTML = '';
      tb.innerHTML = `<tr><td colspan="5" class="lg-muted">${S.stacks.length ? '采集数据后自动解码' : '添加解码器后显示解码结果'}</td></tr>`;
      $('#lgRowCount').textContent = '0 条';
      $('#lgTabMoreRow').classList.add('hidden');
      return;
    }
    if (S.dec.error) {
      msg.textContent = '解码失败：' + S.dec.error;
      msg.classList.remove('hidden');
      chips.innerHTML = '';
      tb.innerHTML = '<tr><td colspan="5" class="lg-muted">没有解码结果</td></tr>';
      $('#lgRowCount').textContent = '0 条';
      return;
    }
    const sm = S.dec.summary;
    const parts = [`${sm.total} 条注解 · 用时 ${sm.elapsed_s} 秒`];
    if (sm.truncated) parts.push('结果过多已截断');
    if (sm.errors.length) parts.push('出错：' + sm.errors.join('；'));
    msg.textContent = parts.join(' · ');
    msg.classList.toggle('warn-text', !!(sm.errors.length || sm.truncated));
    msg.classList.remove('hidden');
    const act = new Set(activeTabRows());
    chips.innerHTML = sm.rows.filter((r) => r.count).map((r) => `
      <button type="button" class="chip ${act.has(r.key) ? 'active' : ''}" style="--chip:${rowColor(r)}" data-tabrow="${esc(r.key)}" title="${esc(r.decoder_name)} · ${esc(r.desc)}">
        <span class="dot"></span>${esc(shortDec(r.decoder_name))} ${esc(r.desc)} <span class="lg-mono">${r.count}</span></button>`).join('');
    renderTable();
  }

  function shortDec(name) { return String(name).replace(/^\d:/, ''); }

  function rowColor(r) {
    const i = S.dec && S.dec.summary ? S.dec.summary.rows.indexOf(r) : 0;
    return ANN_COLORS[(i < 0 ? 0 : i) % ANN_COLORS.length];
  }

  function renderTable() {
    const tb = $('#lgRows');
    const t = S.dec && S.dec.table;
    if (!t) return;
    $('#lgRowCount').textContent = `${t.total} 条`;
    tb.innerHTML = t.rows.length ? t.rows.map((r, i) => `
      <tr data-row="${i}" class="${S.selected && S.selected.start === r.start && S.selected.key === r.key ? 'lg-sel' : ''}${/warn|err/i.test(annId(r.key, r.ann)) ? ' lg-row-err' : ''}">
        <td class="lg-mono">${fmtPos(r.start)}</td><td>${esc(shortDec(r.decoder))}</td><td>${esc(r.row)}</td>
        <td class="lg-mono" title="${esc((r.texts || []).join(' | '))}">${esc(r.text)}</td><td class="lg-mono">${esc(r.hex)}</td></tr>`).join('')
      : '<tr><td colspan="5" class="lg-muted">没有符合条件的解码数据</td></tr>';
    $('#lgTabMoreRow').classList.toggle('hidden', t.offset + t.rows.length >= t.total);
  }

  async function loadTable(reset, around) {
    if (!S.dec || !S.dec.summary) return null;
    const rows = activeTabRows();
    const q = $('#lgTabQ').value.trim();
    const offset = reset ? 0 : (S.dec.table ? S.dec.table.offset + S.dec.table.rows.length : 0);
    let url = `/api/logic/decode/table?limit=500&offset=${offset}&rows=${encodeURIComponent(rows.join(','))}&q=${encodeURIComponent(q)}`;
    if (around != null) url += `&around=${Math.round(around)}`;
    try {
      const d = await L.api(url);
      if (reset || around != null || !S.dec.table) S.dec.table = d.table;
      else S.dec.table = { ...d.table, rows: S.dec.table.rows.concat(d.table.rows), offset: S.dec.table.offset };
      renderTable();
      return d.table;
    } catch (e) {
      if (/重新解码/.test(e.message)) runDecoders(true); else L.toast(e.message, 'error');
    }
    return null;
  }

  function annId(key, ann) {
    const r = S.dec && S.dec.summary && S.dec.summary.rows.find((x) => x.key === key);
    const m = r && S.decById[r.decoder];
    return m && m.annotations[ann] ? m.annotations[ann][0] : '';
  }

  function annColor(key, ann, C) {
    const id = annId(key, ann);
    if (/warn|err/i.test(id)) return C.bad;
    return ANN_COLORS[ann % ANN_COLORS.length];
  }

  function needDecFetch() {
    const w = S.dec && S.dec.win;
    if (!S.dec || !S.dec.summary || !S.cap) return false;
    if (!w) return true;
    if (S.view.start < w.start || S.view.end > w.end) return true;
    const dense = Object.values(w.rows).some((r) => r.dense);
    return dense && (S.view.end - S.view.start) < (w.end - w.start) / 4;
  }

  async function fetchDecodeWindow(force) {
    if (!S.dec || !S.dec.summary || (!force && !needDecFetch())) return;
    const span = S.view.end - S.view.start;
    const start = Math.max(0, Math.floor(S.view.start - span));
    const end = Math.min(S.cap.samples, Math.ceil(S.view.end + span));
    const seq = ++S.decWinSeq;
    try {
      const d = await L.api(`/api/logic/decode/window?start=${start}&end=${end}`);
      if (seq !== S.decWinSeq || !S.dec) return;
      S.dec.win = d.window;
      draw();
    } catch (e) {
      if (/重新解码/.test(e.message)) runDecoders(true);
    }
  }

  function exportRows(fmt) {
    if (!S.dec || !S.dec.summary) { L.toast('没有解码数据', 'error'); return; }
    const rows = activeTabRows();
    const q = $('#lgTabQ').value.trim();
    if (fmt === 'txt') { exportRowsTxt(rows, q); return; }
    window.location.href = `/api/logic/decode/export.csv?rows=${encodeURIComponent(rows.join(','))}&q=${encodeURIComponent(q)}`;
  }

  // TXT：每行“时间  解码器  行  内容”，从表格接口分页取全部
  async function exportRowsTxt(rows, q) {
    const lines = ['时间\t解码器\t行\t内容\t十六进制'];
    let offset = 0;
    try {
      for (;;) {
        const d = await L.api(`/api/logic/decode/table?limit=2000&offset=${offset}&rows=${encodeURIComponent(rows.join(','))}&q=${encodeURIComponent(q)}`);
        const t = d.table;
        for (const r of t.rows) lines.push([fmtPos(r.start), shortDec(r.decoder), r.row, r.text, r.hex || ''].join('\t'));
        offset += t.rows.length;
        if (!t.rows.length || offset >= t.total || offset >= 200000) break;
      }
    } catch (e) { L.toast('导出失败：' + e.message, 'error'); return; }
    download(new Blob(['\ufeff' + lines.join('\n')], { type: 'text/plain' }), `解码结果_${stamp()}.txt`);
  }

  // ------------------------------------------------------------------
  // 画布布局：通道行（按显示顺序，跳过隐藏）+ 总线行 + 解码行
  // ------------------------------------------------------------------
  function orderedChannels() {
    if (!S.cap) return [];
    const caps = S.cap.channels.map((c, i) => ({ ...c, idx: i }));
    const order = S.vp.order || [];
    const pos = (hw) => { const k = order.indexOf(hw); return k < 0 ? 1000 + hw : k; };
    return caps.filter((c) => !S.vp.hidden.includes(c.hw)).sort((a, b) => pos(a.hw) - pos(b.hw));
  }

  function layoutCanvas() {
    const canvas = $('#lgCanvas');
    const rh = S.vp.rowH || 34;
    const rows = [];
    let y = RULER_H;
    for (const c of orderedChannels()) { rows.push({ ch: c.idx, hw: c.hw, y, h: rh }); y += rh; }
    const groupRows = [];
    for (const g of S.vp.groups || []) {
      const members = g.members.filter((hw) => capIndexOf(hw) >= 0);
      if (!members.length) continue;
      groupRows.push({ group: g, members, y, h: rh + 2 });
      y += rh + 2;
    }
    const decRows = [];
    if (S.dec && S.dec.summary) {
      let lastStack = -1;
      for (const r of S.dec.summary.rows) {
        if (!r.count || S.hiddenRows.has(r.key)) continue;
        if (r.stack !== lastStack) { y += 6; lastStack = r.stack; }
        decRows.push({ key: r.key, info: r, y, h: ANN_H + 4 });
        y += ANN_H + 4;
      }
    }
    S.layout = { rows, groupRows, decRows, height: y + 6 };
    canvas.style.height = Math.max(220, y + 6) + 'px';
  }

  function drawDecRows(ctx, w, x0, pw, C, fs) {
    for (const row of S.layout.decRows) {
      const r = row.info;
      ctx.fillStyle = C.panel;
      ctx.fillRect(0, row.y, LABEL_W - 4, row.h - 1);
      ctx.fillStyle = rowColor(r);
      ctx.fillRect(0, row.y + 3, 3, row.h - 6);
      ctx.textBaseline = 'middle';
      ctx.fillStyle = C.muted;
      ctx.font = `${fs - 2}px system-ui, sans-serif`;
      ctx.fillText(trimText(ctx, shortDec(r.decoder_name), LABEL_W - 16), 8, row.y + 7);
      ctx.fillStyle = C.ink2;
      ctx.font = `${fs - 1}px system-ui, sans-serif`;
      ctx.fillText(trimText(ctx, r.desc, LABEL_W - 16), 8, row.y + row.h - 8);
      ctx.strokeStyle = C.grid;
      ctx.beginPath(); ctx.moveTo(x0, row.y + row.h - 0.5); ctx.lineTo(w, row.y + row.h - 0.5); ctx.stroke();
      const data = S.dec.win && S.dec.win.rows[row.key];
      if (data) drawDecRow(ctx, row, data, x0, pw, C, fs);
    }
  }

  function drawDecRow(ctx, row, data, x0, pw, C, fs) {
    const y = row.y + 3, hh = row.h - 7;
    ctx.save();
    ctx.beginPath(); ctx.rect(x0, row.y, pw, row.h); ctx.clip();
    ctx.font = `${fs - 1}px ` + L.cssVar('--mono');
    ctx.textBaseline = 'middle';
    if (data.dense) {
      const col = rowColor(row.info);
      for (const [a, b, n] of data.dense) {
        const xa = sx(a, x0, pw), xb = sx(b, x0, pw);
        if (xb < x0 || xa > x0 + pw) continue;
        ctx.fillStyle = col;
        ctx.globalAlpha = Math.min(0.55, 0.15 + Math.log10(n + 1) * 0.15);
        ctx.fillRect(xa, y, Math.max(1, xb - xa), hh);
        ctx.globalAlpha = 1;
        if (xb - xa > 34) { ctx.fillStyle = C.ink2; ctx.fillText(String(n), xa + 3, y + hh / 2 + 0.5); }
      }
      ctx.restore();
      return;
    }
    const items = data.items;
    let lo = 0, hi = items.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (items[m][1] < S.view.start) lo = m + 1; else hi = m; }
    lo = Math.max(0, lo - 64);
    let lastX = -1e9;
    for (let i = lo; i < items.length; i++) {
      const [s, e, ann, texts] = items[i];
      if (s > S.view.end) break;
      if (e < S.view.start) continue;
      const xa = sx(s, x0, pw), xb = sx(Math.max(e, s), x0, pw);
      if (xb - lastX < 0.6 && xb - xa < 1) continue;
      lastX = xb;
      const col = annColor(row.key, ann, C);
      const wdt = Math.max(1, xb - xa);
      const sel = S.selected && S.selected.key === row.key && S.selected.start === s;
      ctx.fillStyle = col;
      ctx.globalAlpha = sel ? 0.5 : 0.22;
      if (e > s) boxPath(ctx, xa, y, wdt, hh); else { ctx.beginPath(); ctx.rect(xa - 0.5, y, 1.5, hh); }
      ctx.fill();
      ctx.globalAlpha = 0.9;
      ctx.strokeStyle = col;
      ctx.lineWidth = sel ? 2 : 1;
      if (e > s) { boxPath(ctx, xa + 0.5, y + 0.5, wdt - 1, hh - 1); ctx.stroke(); }
      ctx.globalAlpha = 1;
      if (wdt > 12 && texts && texts.length) {
        const room = wdt - 8;
        let txt = texts.find((t) => ctx.measureText(t).width <= room);
        if (txt == null) {
          const cut = trimText(ctx, texts[texts.length - 1], room);
          txt = cut.length >= 4 ? cut : '';
        }
        if (txt) {
          ctx.fillStyle = C.ink;
          ctx.fillText(txt, xa + Math.max(4, (wdt - ctx.measureText(txt).width) / 2), y + hh / 2 + 0.5);
        }
      }
    }
    ctx.restore();
  }

  function sx(s, x0, pw) { return x0 + (s - S.view.start) / (S.view.end - S.view.start) * pw; }

  function draw() {
    cancelAnimationFrame(S.raf);
    S.raf = requestAnimationFrame(drawNow);
  }

  function themeColors() {
    return {
      bg: L.cssVar('--panel-2'), grid: L.cssVar('--grid'), axis: L.cssVar('--axis'), ink: L.cssVar('--ink'),
      ink2: L.cssVar('--ink-2'), muted: L.cssVar('--muted'), accent: L.cssVar('--accent'), warn: L.cssVar('--warn'),
      panel: L.cssVar('--panel'), bad: L.cssVar('--bad'), good: L.cssVar('--good'),
    };
  }

  function drawNow() {
    if (!S.root || !S.visible) return;
    const canvas = $('#lgCanvas');
    if (!S.layout) layoutCanvas();
    const { ctx, w, h } = L.fitCanvas(canvas);
    const C = themeColors();
    const fs = S.vp.font || 12;
    ctx.fillStyle = C.bg;
    ctx.fillRect(0, 0, w, h);
    const x0 = LABEL_W, pw = Math.max(10, w - LABEL_W - PAD_R);
    if (!S.cap) return;
    drawRuler(ctx, w, h, x0, pw, C, fs);
    // 通道
    const winCh = S.win ? S.win.channels : [];
    const trig = S.trig && S.trig.mode === 'simple' ? S.trig.simple : {};
    for (const row of S.layout.rows) {
      const ch = row.ch;
      const color = chColor(ch);
      const info = S.cap.channels[ch] || { name: 'D' + ch, hw: ch };
      ctx.fillStyle = C.panel;
      ctx.fillRect(0, row.y, LABEL_W - 4, row.h - 1);
      if (S.labelDrag && S.labelDrag.hw === row.hw && S.labelDrag.moved) { ctx.fillStyle = C.accent; ctx.globalAlpha = 0.15; ctx.fillRect(0, row.y, LABEL_W - 4, row.h - 1); ctx.globalAlpha = 1; }
      ctx.fillStyle = color;
      ctx.fillRect(0, row.y + 4, 3, row.h - 8);
      ctx.textBaseline = 'middle';
      ctx.fillStyle = C.ink;
      ctx.font = `${fs}px system-ui, sans-serif`;
      const nameRoom = LABEL_W - 18 - TRIG_ZONE;
      if (info.name && info.name !== 'D' + info.hw && row.h >= 30) {
        ctx.fillText(trimText(ctx, info.name, nameRoom), 10, row.y + row.h / 2 - 6);
        ctx.fillStyle = C.muted;
        ctx.font = `${fs - 1.5}px ` + L.cssVar('--mono');
        ctx.fillText('D' + info.hw, 10, row.y + row.h / 2 + 8);
      } else {
        ctx.fillText(trimText(ctx, info.name && info.name !== 'D' + info.hw ? info.name : 'D' + info.hw, nameRoom), 10, row.y + row.h / 2 + 0.5);
      }
      // 触发标记区
      const tc = trig[info.hw] || 'X';
      const tx = LABEL_W - 4 - TRIG_ZONE;
      ctx.strokeStyle = C.grid;
      ctx.strokeRect(tx + 2.5, row.y + row.h / 2 - 9.5, TRIG_ZONE - 6, 19);
      if (tc !== 'X') {
        ctx.fillStyle = C.warn;
        ctx.font = `bold ${fs - 1}px system-ui, sans-serif`;
        const ic = TRIG_ICON[tc];
        ctx.fillText(ic, tx + (TRIG_ZONE - ctx.measureText(ic).width) / 2 - 1, row.y + row.h / 2 + 0.5);
      }
      ctx.strokeStyle = C.grid;
      ctx.beginPath(); ctx.moveTo(x0, row.y + row.h - 0.5); ctx.lineTo(w, row.y + row.h - 0.5); ctx.stroke();
      const wd = winCh[ch];
      if (wd) drawChannel(ctx, wd, row, color, x0, pw);
      // 悬停测量高亮
      if (S.pulse && S.pulse.hw === info.hw && S.pulse.res && S.pulse.res.start != null && S.pulse.res.end != null) {
        const xa = sx(S.pulse.res.start, x0, pw), xb = sx(S.pulse.res.end, x0, pw);
        ctx.save(); ctx.beginPath(); ctx.rect(x0, row.y, pw, row.h); ctx.clip();
        ctx.fillStyle = color; ctx.globalAlpha = 0.18; ctx.fillRect(xa, row.y + 2, Math.max(1, xb - xa), row.h - 5);
        ctx.restore();
      }
    }
    for (const gr of S.layout.groupRows) drawGroupRow(ctx, gr, w, x0, pw, C, fs);
    drawDecRows(ctx, w, x0, pw, C, fs);
    // 搜索结果
    if (S.searchMark != null) {
      const x = sx(S.searchMark, x0, pw);
      if (x >= x0 && x <= x0 + pw) {
        ctx.save(); ctx.strokeStyle = C.good; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
        ctx.fillStyle = C.good; ctx.beginPath(); ctx.arc(x, RULER_H + 5, 4, 0, Math.PI * 2); ctx.fill();
        ctx.restore();
      }
    }
    // 触发点
    if (S.cap.trigger_pos != null) {
      const x = sx(S.cap.trigger_pos, x0, pw);
      if (x >= x0 && x <= x0 + pw) {
        ctx.save();
        ctx.strokeStyle = C.warn; ctx.setLineDash([2, 3]);
        ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = C.warn;
        ctx.beginPath(); ctx.moveTo(x - 5, 2); ctx.lineTo(x + 5, 2); ctx.lineTo(x, 9); ctx.fill();
        ctx.restore();
      }
    }
    // 光标
    for (const c of S.cursors) {
      const x = Math.round(sx(c.s, x0, pw)) + 0.5;
      if (x < x0 || x > x0 + pw) continue;
      const col = curColor(c);
      ctx.strokeStyle = col; ctx.setLineDash([5, 3]); ctx.lineWidth = S.dragCursor === c ? 2 : 1;
      ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
      ctx.setLineDash([]); ctx.lineWidth = 1;
      ctx.fillStyle = col;
      const lab = String(c.id);
      ctx.font = `bold ${fs - 2}px system-ui, sans-serif`;
      const bw = Math.max(14, ctx.measureText(lab).width + 8);
      ctx.fillRect(x - bw / 2, RULER_H - 14, bw, 14);
      ctx.fillStyle = '#fff';
      ctx.textBaseline = 'middle';
      ctx.fillText(lab, x - ctx.measureText(lab).width / 2, RULER_H - 7);
    }
    // 指针
    if (S.hover != null && !S.drag) {
      const x = Math.round(sx(S.hover, x0, pw)) + 0.5;
      ctx.strokeStyle = C.ink2; ctx.globalAlpha = 0.45;
      ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
      ctx.globalAlpha = 1;
    }
    // 拖动排序的插入线
    if (S.labelDrag && S.labelDrag.moved && S.labelDrag.dropY != null) {
      ctx.strokeStyle = C.accent; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(0, S.labelDrag.dropY); ctx.lineTo(LABEL_W, S.labelDrag.dropY); ctx.stroke();
      ctx.lineWidth = 1;
    }
    ctx.fillStyle = C.bg;
    ctx.fillRect(LABEL_W - 4, 0, 4, h);
  }

  function drawRuler(ctx, w, h, x0, pw, C, fs) {
    const span = S.view.end - S.view.start;
    ctx.font = `${fs - 1}px ` + L.cssVar('--mono');
    ctx.textBaseline = 'middle';
    ctx.lineWidth = 1;
    if (S.vp.ruler === 'sample') {
      const step = Math.max(1, niceStep(span / Math.max(2, pw / 110)));
      for (let s = Math.ceil(S.view.start / step) * step; s <= S.view.end; s += step) {
        const x = Math.round(sx(s, x0, pw)) + 0.5;
        ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
        ctx.strokeStyle = C.axis; ctx.beginPath(); ctx.moveTo(x, RULER_H - 6); ctx.lineTo(x, RULER_H); ctx.stroke();
        ctx.fillStyle = C.muted;
        ctx.fillText(fmtCount(Math.round(s)), Math.min(x + 3, w - 60), RULER_H / 2);
      }
    } else {
      const secSpan = span / sr();
      const step = niceStep(secSpan / Math.max(2, pw / 110));
      const tA = sampleTime(S.view.start), tB = sampleTime(S.view.end);
      for (let t = Math.ceil(tA / step) * step; t <= tB; t += step) {
        const x = Math.round(x0 + (t - tA) / (tB - tA) * pw) + 0.5;
        ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(x, RULER_H); ctx.lineTo(x, h); ctx.stroke();
        ctx.strokeStyle = C.axis; ctx.beginPath(); ctx.moveTo(x, RULER_H - 6); ctx.lineTo(x, RULER_H); ctx.stroke();
        ctx.fillStyle = C.muted;
        const lab = Math.abs(t) < step / 1e6 ? '0' : fmtT(t, 4);
        ctx.fillText(lab, Math.min(x + 3, w - 60), RULER_H / 2);
      }
    }
    ctx.strokeStyle = C.axis;
    ctx.beginPath(); ctx.moveTo(0, RULER_H + 0.5); ctx.lineTo(w, RULER_H + 0.5); ctx.stroke();
    ctx.fillStyle = C.muted;
    ctx.font = `${fs - 2}px system-ui, sans-serif`;
    ctx.fillText(S.vp.ruler === 'sample' ? '采样点' : '时间', 8, RULER_H / 2);
  }

  // 总线：把成员通道的电平按位组成数值（第一个成员为最低位）
  function groupSegments(members) {
    const win = S.win;
    if (!win) return null;
    const chs = members.map((hw) => win.channels[capIndexOf(hw)]).filter(Boolean);
    if (chs.length !== members.length) return null;
    const events = [];
    const dense = [];
    chs.forEach((wd, bit) => {
      for (const it of wd.items) {
        if (typeof it === 'number') events.push([it, bit]);
        else { dense.push([it[0], it[1]]); events.push([it[1], bit, it[2]]); }
      }
    });
    events.sort((a, b) => a[0] - b[0]);
    let val = 0;
    chs.forEach((wd, bit) => { if (wd.init) val |= (1 << bit); });
    const segs = [];
    let cur = win.start;
    for (const ev of events) {
      if (ev[0] !== cur) segs.push([cur, ev[0], val]);
      if (ev.length === 3) { if (ev[2]) val |= (1 << ev[1]); else val &= ~(1 << ev[1]); } else val ^= (1 << ev[1]);
      cur = ev[0];
    }
    segs.push([cur, win.end, val]);
    return { segs, dense };
  }

  function fmtGroup(v, g) {
    const bits = g.members.length;
    if (g.fmt === 'dec') return String(v >>> 0);
    if (g.fmt === 'bin') return (v >>> 0).toString(2).padStart(bits, '0');
    if (g.fmt === 'ascii') return v >= 32 && v < 127 ? String.fromCharCode(v) : `[${(v >>> 0).toString(16).toUpperCase().padStart(2, '0')}]`;
    return '0x' + (v >>> 0).toString(16).toUpperCase().padStart(Math.ceil(bits / 4), '0');
  }

  function drawGroupRow(ctx, gr, w, x0, pw, C, fs) {
    const g = gr.group;
    ctx.fillStyle = C.panel;
    ctx.fillRect(0, gr.y, LABEL_W - 4, gr.h - 1);
    ctx.fillStyle = C.accent;
    ctx.fillRect(0, gr.y + 4, 3, gr.h - 8);
    ctx.textBaseline = 'middle';
    ctx.fillStyle = C.ink;
    ctx.font = `${fs}px system-ui, sans-serif`;
    ctx.fillText(trimText(ctx, g.name || '总线', LABEL_W - 18), 10, gr.y + gr.h / 2 - 6);
    ctx.fillStyle = C.muted;
    ctx.font = `${fs - 2}px system-ui, sans-serif`;
    ctx.fillText(trimText(ctx, `${gr.members.length} 位 · ${({ hex: '十六进制', dec: '十进制', bin: '二进制', ascii: 'ASCII' })[g.fmt] || '十六进制'}`, LABEL_W - 18), 10, gr.y + gr.h / 2 + 8);
    ctx.strokeStyle = C.grid;
    ctx.beginPath(); ctx.moveTo(x0, gr.y + gr.h - 0.5); ctx.lineTo(w, gr.y + gr.h - 0.5); ctx.stroke();
    const data = groupSegments(gr.members);
    if (!data) return;
    const y = gr.y + 5, hh = gr.h - 11;
    ctx.save();
    ctx.beginPath(); ctx.rect(x0, gr.y, pw, gr.h); ctx.clip();
    ctx.font = `${fs - 1}px ` + L.cssVar('--mono');
    let lastX = -1e9;
    for (const [a, b, v] of data.segs) {
      if (b < S.view.start || a > S.view.end) continue;
      const xa = sx(a, x0, pw), xb = sx(b, x0, pw);
      if (xb - lastX < 0.6 && xb - xa < 1) continue;
      lastX = xb;
      const wdt = Math.max(1, xb - xa);
      ctx.strokeStyle = C.accent;
      ctx.globalAlpha = 0.85;
      boxPath(ctx, xa + 0.5, y + 0.5, wdt - 1, hh - 1);
      ctx.stroke();
      ctx.globalAlpha = 1;
      if (wdt > 18) {
        const txt = trimText(ctx, fmtGroup(v, g), wdt - 8);
        if (txt.length >= 2 || wdt > 30) { ctx.fillStyle = C.ink; ctx.fillText(txt, xa + Math.max(4, (wdt - ctx.measureText(txt).width) / 2), y + hh / 2 + 0.5); }
      }
    }
    if (data.dense.length) {
      ctx.fillStyle = C.accent;
      ctx.globalAlpha = 0.25;
      for (const [a, b] of data.dense) { const xa = sx(a, x0, pw), xb = sx(b, x0, pw); ctx.fillRect(xa, y, Math.max(1, xb - xa), hh); }
      ctx.globalAlpha = 1;
    }
    ctx.restore();
  }

  function trimText(ctx, s, maxW) {
    s = String(s);
    if (ctx.measureText(s).width <= maxW) return s;
    while (s.length > 1 && ctx.measureText(s + '…').width > maxW) s = s.slice(0, -1);
    return s + '…';
  }

  function drawChannel(ctx, wd, row, color, x0, pw) {
    const pad = Math.max(4, Math.round(row.h * 0.2));
    const yH = row.y + pad, yL = row.y + row.h - pad;
    ctx.save();
    ctx.beginPath(); ctx.rect(x0, row.y, pw, row.h); ctx.clip();
    let level = wd.init;
    let x = Math.max(x0 - 2, sx(S.win.start, x0, pw));
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(x, level ? yH : yL);
    const dense = [];
    const xmax = x0 + pw + 2;
    for (const it of wd.items) {
      if (typeof it === 'number') {
        const xe = sx(it, x0, pw);
        if (xe > xmax) break;
        ctx.lineTo(xe, level ? yH : yL);
        level ^= 1;
        ctx.lineTo(xe, level ? yH : yL);
        x = xe;
      } else {
        const xa = sx(it[0], x0, pw), xb = Math.max(xa + 1, sx(it[1], x0, pw));
        if (xa > xmax) break;
        ctx.lineTo(xa, level ? yH : yL);
        dense.push([xa, xb]);
        level = it[2];
        ctx.moveTo(xb, level ? yH : yL);
        x = xb;
      }
    }
    ctx.lineTo(Math.min(xmax, sx(S.win.end, x0, pw)), level ? yH : yL);
    ctx.stroke();
    if (dense.length) {
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.35;
      for (const [a, b] of dense) ctx.fillRect(a, yH, b - a, yL - yH);
      ctx.globalAlpha = 1;
      ctx.lineWidth = 1;
      for (const [a, b] of dense) { ctx.strokeRect(a + 0.5, yH + 0.5, Math.max(1, b - a - 1), yL - yH - 1); }
    }
    ctx.restore();
  }

  function boxPath(ctx, x, y, w, h) {
    const k = Math.min(4, w / 2);
    ctx.beginPath();
    ctx.moveTo(x + k, y); ctx.lineTo(x + w - k, y); ctx.lineTo(x + w, y + h / 2); ctx.lineTo(x + w - k, y + h);
    ctx.lineTo(x + k, y + h); ctx.lineTo(x, y + h / 2); ctx.closePath();
  }

  // ------------------------------------------------------------------
  // 视图操作
  // ------------------------------------------------------------------
  function plotGeom() {
    const r = $('#lgCanvas').getBoundingClientRect();
    return { left: r.left, top: r.top, x0: LABEL_W, pw: Math.max(10, r.width - LABEL_W - PAD_R) };
  }

  function xToSample(clientX) {
    const g = plotGeom();
    return S.view.start + (clientX - g.left - g.x0) / g.pw * (S.view.end - S.view.start);
  }

  function rowAtY(clientY) {
    if (!S.layout) return null;
    const y = clientY - plotGeom().top;
    return S.layout.rows.find((r) => y >= r.y && y < r.y + r.h) || null;
  }

  function setView(start, end) {
    if (!S.cap) return;
    const total = S.cap.samples;
    const span = Math.max(Math.min(20, total), Math.min(total, end - start));
    start = Math.max(0, Math.min(start, total - span));
    S.view = { start, end: start + span };
    draw();
    scheduleFetch();
  }

  function zoomAt(sample, factor) {
    const span = (S.view.end - S.view.start) * factor;
    const frac = (sample - S.view.start) / (S.view.end - S.view.start);
    setView(sample - frac * span, sample - frac * span + span);
  }

  function zoomCenter(factor) { zoomAt((S.view.start + S.view.end) / 2, factor); }
  function pan(frac) { const span = S.view.end - S.view.start; setView(S.view.start + span * frac, S.view.end + span * frac); }
  function fit() { if (S.cap) setView(0, S.cap.samples); }

  function goTrigger() {
    if (!S.cap || S.cap.trigger_pos == null) { L.toast('这次采集没有触发点', 'info'); return; }
    const span = S.view.end - S.view.start;
    setView(S.cap.trigger_pos - span / 2, S.cap.trigger_pos + span / 2);
  }

  function updateHoverText() {
    $('#lgHover').textContent = S.hover != null && S.cap ? fmtPos(S.hover) : '—';
  }

  function hitAnnotation(clientX, clientY) {
    if (!S.layout || !S.dec || !S.dec.win) return null;
    const g = plotGeom();
    const y = clientY - g.top;
    const row = S.layout.decRows.find((r) => y >= r.y && y <= r.y + r.h);
    if (!row) return null;
    const data = S.dec.win.rows[row.key];
    if (!data || !data.items) return null;
    const s = xToSample(clientX);
    const tol = (S.view.end - S.view.start) / g.pw * 3;
    const it = data.items.find((a) => s >= a[0] - tol && s <= a[1] + tol);
    return it ? { key: row.key, start: it[0], end: it[1], texts: it[3] } : null;
  }

  async function selectRowFor(hit) {
    S.selected = { key: hit.key, start: hit.start };
    draw();
    const act = activeTabRows();
    if (!act.includes(hit.key)) { S.tabRows = [...act, hit.key]; renderDecodeOutput(); }
    const t = await loadTable(true, hit.start);
    if (!t) return;
    const idx = t.rows.findIndex((r) => r.key === hit.key && r.start === hit.start);
    const tr = S.root.querySelector(`#lgRows tr[data-row="${idx}"]`);
    if (tr) tr.scrollIntoView({ block: 'nearest' });
  }

  function syncRulerSeg() {
    S.root.querySelectorAll('[data-ruler]').forEach((b) => b.classList.toggle('active', b.dataset.ruler === S.vp.ruler));
  }

  // ------------------------------------------------------------------
  // 显示菜单、通道右键菜单、总线
  // ------------------------------------------------------------------
  function renderViewMenu() {
    const box = $('#lgViewMenu');
    const v = S.vp;
    const hidden = v.hidden.map((hw) => `<button type="button" class="chip" data-unhide="${hw}">${esc(chName(hw))} ✕</button>`).join('');
    box.innerHTML = `
      <div class="lg-menu-title">显示选项</div>
      <div class="lg-menu-row"><label>字号</label><select data-vp="font">${[11, 12, 13, 14, 16].map((n) => `<option value="${n}" ${v.font === n ? 'selected' : ''}>${n}</option>`).join('')}</select></div>
      <div class="lg-menu-row"><label>行高</label><select data-vp="rowH">${[[24, '紧凑'], [34, '标准'], [46, '宽松']].map(([n, l]) => `<option value="${n}" ${v.rowH === n ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
      <label class="switch-row"><input type="checkbox" class="switch" data-vpb="center" ${v.center ? 'checked' : ''}> 触发位置居中显示</label>
      <label class="switch-row"><input type="checkbox" class="switch" data-vpb="autoscroll" ${v.autoscroll ? 'checked' : ''}> 循环采集时自动滚动到最新</label>
      <label class="switch-row"><input type="checkbox" class="switch" id="lgKeep" ${S.keepAbort ? 'checked' : ''}> 中途停止时保留已采数据</label>
      <div class="lg-menu-sep"></div>
      <div class="lg-menu-title">通道分组（总线）</div>
      ${(v.groups || []).map((g, i) => `<div class="lg-menu-row"><span class="lg-grp">${esc(g.name)}：${g.members.map((hw) => 'D' + hw).join(' ')}</span>
        <select data-grpfmt="${i}">${[['hex', '十六'], ['dec', '十'], ['bin', '二'], ['ascii', 'ASCII']].map(([f, l]) => `<option value="${f}" ${g.fmt === f ? 'selected' : ''}>${l}</option>`).join('')}</select>
        <button type="button" class="icon-btn icon-btn-sm" data-delgrp="${i}" aria-label="删除总线">×</button></div>`).join('') || '<p class="hint">还没有总线。</p>'}
      <button type="button" class="btn btn-ghost btn-sm" id="lgGrpNew">新建总线…</button>
      <div class="lg-menu-sep"></div>
      <div class="lg-menu-title">隐藏的通道</div>
      ${hidden ? `<div class="chip-row">${hidden}</div><button type="button" class="btn btn-ghost btn-sm" id="lgUnhideAll">全部显示</button>` : '<p class="hint">没有隐藏的通道（在波形里右键通道名可隐藏）。</p>'}
      <div class="lg-menu-sep"></div>
      <button type="button" class="btn btn-ghost btn-sm" id="lgOrderReset">恢复通道顺序与颜色</button>`;
  }

  function closeMenus(except) {
    ['#lgFileMenu', '#lgViewMenu', '#lgCtx', '#lgKeys'].forEach((id) => { if (id !== except) $(id).classList.add('hidden'); });
  }

  function toggleMenu(id) {
    const el = $(id);
    const show = el.classList.contains('hidden');
    closeMenus(id);
    el.classList.toggle('hidden', !show);
    if (show && id === '#lgViewMenu') renderViewMenu();
  }

  function showCtx(hw, clientX, clientY) {
    const ctx = $('#lgCtx');
    const order = orderedChannels().map((c) => c.hw);
    const k = order.indexOf(hw);
    ctx.innerHTML = `
      <div class="lg-menu-title">${esc(chName(hw))}</div>
      <button type="button" data-ctx="color">设置颜色…</button>
      <button type="button" data-ctx="rename">改名…</button>
      <button type="button" data-ctx="hide">隐藏此通道</button>
      <button type="button" data-ctx="up" ${k <= 0 ? 'disabled' : ''}>上移</button>
      <button type="button" data-ctx="down" ${k < 0 || k >= order.length - 1 ? 'disabled' : ''}>下移</button>
      <div class="lg-menu-sep"></div>
      <div class="lg-menu-title">简单触发</div>
      <div class="lg-ctx-trig">${TRIG_CHARS.map((c) => `<button type="button" data-ctxtrig="${c}">${TRIG_LABEL[c]}</button>`).join('')}</div>
      <div class="lg-menu-sep"></div>
      <button type="button" data-ctx="group">用选中的通道组成总线…</button>`;
    ctx.dataset.hw = hw;
    closeMenus('#lgCtx');
    ctx.classList.remove('hidden');
    const pr = $('.lg-page').getBoundingClientRect();
    ctx.style.left = `${Math.min(clientX - pr.left, pr.width - 200)}px`;
    ctx.style.top = `${clientY - pr.top}px`;
  }

  function moveChannel(hw, toIndex) {
    const order = orderedChannels().map((c) => c.hw);
    const all = S.cap ? S.cap.channels.map((c) => c.hw) : order;
    const from = order.indexOf(hw);
    if (from < 0) return;
    order.splice(from, 1);
    order.splice(Math.max(0, Math.min(order.length, toIndex)), 0, hw);
    S.vp.order = order.concat(all.filter((x) => !order.includes(x)));
    saveView();
    layoutCanvas();
    draw();
  }

  function pickColor(hw) {
    const inp = $('#lgColor');
    inp.value = hwColor(hw);
    inp.dataset.hw = hw;
    inp.click();
  }

  function groupDialog(preset) {
    const chans = allChannels();
    openDialog('新建总线', `
      <div class="form-row"><label for="lgGrpName">名称</label><input id="lgGrpName" type="text" value="总线 ${(S.vp.groups || []).length + 1}" maxlength="24"></div>
      <div class="form-row"><label for="lgGrpFmt">显示格式</label><select id="lgGrpFmt"><option value="hex">十六进制</option><option value="dec">十进制</option><option value="bin">二进制</option><option value="ascii">ASCII</option></select></div>
      <p class="hint">勾选组成总线的通道。勾选顺序即位顺序：第一个为最低位。</p>
      <div class="lg-grp-pick">${chans.map((c) => `<label class="lg-inline"><input type="checkbox" data-grpch="${c.hw}" ${preset && preset.includes(c.hw) ? 'checked' : ''}> ${esc(chName(c.hw))}</label>`).join('')}</div>`,
    [['取消', 'btn-ghost', closeDialog], ['创建', 'btn-primary', () => {
      const picked = S.grpOrder.filter((hw) => S.root.querySelector(`[data-grpch="${hw}"]`).checked);
      if (picked.length < 2) { L.toast('至少选两个通道', 'error'); return; }
      S.vp.groups = [...(S.vp.groups || []), { id: Date.now(), name: $('#lgGrpName').value.trim() || '总线', members: picked, fmt: $('#lgGrpFmt').value }];
      saveView();
      closeDialog();
      layoutCanvas();
      draw();
      renderViewMenu();
    }]]);
    S.grpOrder = preset ? [...preset] : [];
    $('#lgDlgBody').addEventListener('change', (e) => {
      const hw = e.target.dataset.grpch;
      if (hw === undefined) return;
      S.grpOrder = S.grpOrder.filter((x) => x !== +hw);
      if (e.target.checked) S.grpOrder.push(+hw);
    });
  }

  // ------------------------------------------------------------------
  // 对话框（设备选项、配置、总线）
  // ------------------------------------------------------------------
  function openDialog(title, html, actions, kind) {
    S.dlgKind = kind || '';
    $('#lgDlgTitle').textContent = title;
    const body = $('#lgDlgBody');
    const fresh = body.cloneNode(false);   // 去掉旧的事件监听
    body.replaceWith(fresh);
    fresh.innerHTML = html;
    const act = $('#lgDlgActions');
    act.innerHTML = '';
    actions.forEach(([label, cls, fn]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn ' + cls;
      b.textContent = label;
      b.addEventListener('click', fn);
      act.appendChild(b);
    });
    $('#lgDlg').classList.remove('hidden');
  }
  function closeDialog() { $('#lgDlg').classList.add('hidden'); S.dlgKind = ''; }

  function renderDevOptsDialog() {
    const body = $('#lgDlgBody');
    const opts = (S.settings && S.settings.device_options) || [];
    body.innerHTML = `
      ${opts.length ? '<div class="lg-devopts" id="lgDlgOpts"></div>' : '<p class="hint">当前设备没有可调的设备选项（模拟器、sigrok、导入文件模式）。连接 DSLogic 后这里会显示运行模式、通道模式、阈值电压、滤波、时钟等选项。</p>'}
      <div class="lg-sub">通道</div>
      <div class="btn-row" style="margin-top:0"><button type="button" class="btn btn-sm" data-dlgch="all">全部启用</button><button type="button" class="btn btn-sm" data-dlgch="none">全部禁用</button></div>
      <div class="lg-grp-pick">${allChannels().map((c) => `<label class="lg-inline"><input type="checkbox" data-dlgen="${c.hw}" ${c.enabled ? 'checked' : ''}> ${esc(chName(c.hw))}</label>`).join('')}</div>`;
    if (opts.length) renderDevOpts($('#lgDlgOpts'));
  }

  function openDevOptions() {
    openDialog('设备选项', '', [['关闭', 'btn-primary', closeDialog]], 'devopts');
    renderDevOptsDialog();
    const body = $('#lgDlgBody');
    body.addEventListener('change', (e) => {
      if (e.target.dataset.devopt !== undefined) { devOptChange(e); return; }
      const hw = e.target.dataset.dlgen;
      if (hw !== undefined) saveSettings({ channels: [{ index: +hw, enabled: e.target.checked }] });
    });
    body.addEventListener('click', (e) => {
      const b = e.target.closest('[data-dlgch]');
      if (b) setAllChannels(b.dataset.dlgch === 'all');
    });
  }

  function setAllChannels(on) {
    const chans = allChannels();
    if (!on && chans.length) {
      // 至少保留一个通道
      saveSettings({ channels: chans.map((c, i) => ({ index: c.hw, enabled: i === 0 })) });
      L.toast('已禁用其余通道（至少保留 D' + chans[0].hw + '）', 'info');
      return;
    }
    saveSettings({ channels: chans.map((c) => ({ index: c.hw, enabled: true })) });
  }

  // ------------------------------------------------------------------
  // 文件
  // ------------------------------------------------------------------
  function stamp() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  }

  function download(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  function rangeQuery() {
    if ($('#lgExpRange').value !== 'cursors') return '';
    if (S.cursors.length < 2) { L.toast('需要两个光标，已导出全部', 'info'); return ''; }
    const a = S.cursors[0].s, b = S.cursors[1].s;
    return `&start=${Math.round(Math.min(a, b))}&end=${Math.round(Math.max(a, b))}`;
  }

  async function fileAction(kind) {
    closeMenus();
    if (kind === 'open') { $('#lgFile').click(); return; }
    if (kind === 'shot') { screenshot(); return; }
    if (kind === 'profile') { openProfiles(); return; }
    if (!S.cap && (kind === 'save' || kind === 'export')) { L.toast('还没有采集数据', 'error'); return; }
    if (kind === 'save' || kind === 'export') {
      const fmt = kind === 'save' ? 'dsl' : $('#lgExpFmt').value;
      let q = kind === 'save' ? '' : rangeQuery();
      if (fmt === 'dsl' && S.stacks.length) q += '&decoders=' + encodeURIComponent(JSON.stringify(S.stacks.map((st) => st.layers)));
      const url = `/api/logic/export?format=${fmt}${q}`;
      try {
        const res = await fetch(url);
        if (res.status === 404 && fmt === 'csv') { window.location.href = '/api/logic/export.csv' + (q ? '?' + q.slice(1) : ''); return; }
        if (!res.ok) {
          let msg = `HTTP ${res.status}`;
          try { msg = (await res.json()).error || msg; } catch (_) { /* 忽略 */ }
          throw new Error(res.status === 404 ? '后端暂不支持这种格式' : msg);
        }
        const blob = await res.blob();
        const cd = res.headers.get('Content-Disposition') || '';
        const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
        download(blob, m ? decodeURIComponent(m[1]) : `逻辑分析仪_${stamp()}.${fmt === 'gnuplot' ? 'dat' : fmt}`);
      } catch (e) { L.toast('导出失败：' + e.message, 'error'); }
      return;
    }
    if (kind === 'profile-default') {
      const yes = await L.confirm('恢复设备设置、触发和显示选项为默认值？解码器配置保留。', { title: '恢复默认配置', ok: '恢复默认' });
      if (!yes) return;
      try {
        const d = await L.post('/api/logic/profile/default', {});
        if (d.settings) S.settings = d.settings;
      } catch (e) {
        if (!notFound(e)) { L.toast(e.message, 'error'); return; }
        L.toast('后端暂不支持恢复设备默认设置，只恢复了页面显示选项', 'info');
      }
      S.vp = defaultView();
      saveView();
      S.trigDirty = false;
      await loadSettings().catch(() => {});
      renderViewMenu();
      syncRulerSeg();
      layoutCanvas();
      draw();
      L.toast('已恢复默认配置', 'ok');
    }
  }

  // 配置（设备设置 + 触发 + 解码器 + 显示选项），按名称保存在服务器上，与 DSView 的「保存 / 加载配置」对应
  async function openProfiles() {
    openDialog('保存 / 加载配置', `
      <div class="form-row"><label for="lgProfName">配置名</label>
        <div class="num-input"><input id="lgProfName" type="text" maxlength="40" placeholder="例如 I2C调试、串口115200"><button type="button" class="btn btn-primary btn-sm" id="lgProfSave">保存当前配置</button></div></div>
      <p class="hint">保存内容：采样率、深度、通道、触发、设备选项、解码器和显示选项。名称可用中文、字母、数字、- 和 _。</p>
      <div class="lg-sub">已保存的配置</div>
      <div id="lgProfList" class="lg-prof-list"><p class="hint">读取中…</p></div>`, [['关闭', 'btn-ghost', closeDialog]], 'profiles');
    const body = $('#lgDlgBody');
    body.addEventListener('click', async (e) => {
      if (e.target.id === 'lgProfSave') { await L.busy(e.target, saveProfile); return; }
      const ld = e.target.closest('[data-profload]');
      if (ld) { await L.busy(ld, () => loadProfile(ld.dataset.profload)); return; }
      const dl = e.target.closest('[data-profdel]');
      if (dl) {
        if (!(await L.confirm(`删除配置「${dl.dataset.profdel}」？`, { title: '删除配置', ok: '删除' }))) return;
        try { await L.post('/api/logic/profile', { action: 'delete', name: dl.dataset.profdel }); } catch (err) { L.toast(err.message, 'error'); }
        listProfiles();
      }
    });
    listProfiles();
  }

  async function listProfiles() {
    const box = $('#lgProfList');
    if (!box) return;
    try {
      const d = await L.api('/api/logic/profile');
      const items = d.profiles || [];
      box.innerHTML = items.length ? items.map((p) => `
        <div class="lg-prof"><span><b>${esc(p.name)}</b><span class="hint-inline">${new Date(p.mtime * 1000).toLocaleString('zh-CN')}</span></span>
          <span><button type="button" class="btn btn-sm" data-profload="${esc(p.name)}">加载</button>
          <button type="button" class="btn btn-ghost btn-sm" data-profdel="${esc(p.name)}">删除</button></span></div>`).join('')
        : '<p class="hint">还没有保存的配置。</p>';
    } catch (e) {
      box.innerHTML = `<p class="hint warn-text">${notFound(e) ? '后端暂不支持配置功能' : esc(e.message)}</p>`;
    }
  }

  async function saveProfile() {
    const name = $('#lgProfName').value.trim();
    if (!/^[\w\-\u4e00-\u9fff]{1,40}$/.test(name)) { L.toast('配置名只能包含中文、字母、数字、- 和 _，最长 40 个字符', 'error'); return; }
    try {
      await L.post('/api/logic/profile', { action: 'save', name,
        stacks: S.stacks.map((st) => ({ layers: st.layers, region: st.region || null })),
        ui: { view: S.vp, num_format: S.numFormat } });
      L.toast(`已保存配置「${name}」`, 'ok');
      $('#lgProfName').value = '';
      listProfiles();
    } catch (e) { L.toast('保存失败：' + e.message, 'error'); }
  }

  async function loadProfile(name) {
    try {
      const d = await L.post('/api/logic/profile', { action: 'load', name });
      const prof = d.profile || {};
      if (Array.isArray(prof.stacks) && S.decMeta) {
        S.stacks = prof.stacks.map((st) => (Array.isArray(st) ? { layers: st } : st))
          .filter((st) => st && Array.isArray(st.layers) && st.layers.every((l) => S.decById[l.id]))
          .map((st) => ({ uid: ++S.decSeq, layers: st.layers, region: st.region || null }));
        saveDecoders();
        renderDecoders();
      }
      const ui = prof.ui || {};
      if (ui.view) { S.vp = { ...defaultView(), ...ui.view }; saveView(); syncRulerSeg(); renderViewMenu(); }
      if (ui.num_format) { S.numFormat = ui.num_format; $('#lgNumFmt').value = S.numFormat; saveDecoders(); }
      S.trigDirty = false;
      if (d.settings) { S.settings = d.settings; fillRateDepth(); renderSettings(); } else await loadSettings().catch(() => {});
      layoutCanvas();
      draw();
      if (S.cap) runDecoders(true);
      closeDialog();
      L.toast(`已加载配置「${name}」`, 'ok');
    } catch (e) { L.toast('加载失败：' + e.message, 'error'); }
  }

  async function importFile(file) {
    if (!file) return;
    if (file.size > 60 * 1024 * 1024) { L.toast('文件太大（上限 60 MB）', 'error'); return; }
    const fd = new FormData();
    fd.append('file', file);
    const rateTxt = $('#lgImpRate').value.trim();
    if (rateTxt) {
      const r = L.parseSI(rateTxt);
      if (!(r > 0)) { L.toast('采样率格式无效，例如 1M、500k', 'error'); return; }
      fd.append('samplerate', String(r));
    }
    try {
      const d = await L.api('/api/logic/import', { method: 'POST', body: fd, timeout: 180000 });
      L.toast(`已打开 ${file.name}：${d.capture.channels.length} 通道，${fmtCount(d.capture.samples)} 点`, 'ok');
      if (d.decoders && Array.isArray(d.decoders) && S.decMeta) {
        // 会话文件里带的解码器配置
        const st = d.decoders.filter((x) => Array.isArray(x) && x.every((l) => S.decById[l.id]));
        if (st.length) { S.stacks = st.map((layers) => ({ uid: ++S.decSeq, layers, region: null })); saveDecoders(); renderDecoders(); }
      }
      await loadCapture(d.capture, true);
    } catch (e) {
      L.toast('打开失败：' + e.message, 'error');
    }
  }

  function screenshot() {
    const canvas = $('#lgCanvas');
    if (!S.cap) { L.toast('还没有采集数据', 'error'); return; }
    canvas.toBlob((b) => { if (b) download(b, `逻辑分析仪截图_${stamp()}.png`); }, 'image/png');
  }

  // ------------------------------------------------------------------
  // 事件
  // ------------------------------------------------------------------
  function bind() {
    const canvas = $('#lgCanvas');
    canvas.addEventListener('wheel', (e) => {
      if (!S.cap) return;
      e.preventDefault();
      if (e.shiftKey) pan(0.1 * Math.sign(e.deltaY));
      else zoomAt(xToSample(e.clientX), e.deltaY > 0 ? 1.25 : 0.8);
    }, { passive: false });
    canvas.addEventListener('mousedown', (e) => {
      if (!S.cap || e.button !== 0) return;
      const r = canvas.getBoundingClientRect();
      const x = e.clientX - r.left, y = e.clientY - r.top;
      canvas.focus();
      if (x < LABEL_W) {
        const row = rowAtY(e.clientY);
        if (row) S.labelDrag = { hw: row.hw, y: e.clientY, moved: false, trigZone: x >= LABEL_W - 4 - TRIG_ZONE, dropY: null };
        return;
      }
      const c = cursorAt(e.clientX);
      if (c && (y < RULER_H + 2 || true)) { S.dragCursor = c; return; }
      S.drag = { x: e.clientX, start: S.view.start, end: S.view.end, moved: false };
    });
    window.addEventListener('mousemove', (e) => {
      if (!S.root || !S.visible || !S.cap) return;
      if (S.dragCursor) {
        S.dragCursor.s = Math.max(0, Math.min(S.cap.samples, xToSample(e.clientX)));
        renderCursorTimes();
        draw();
        return;
      }
      if (S.labelDrag) {
        if (Math.abs(e.clientY - S.labelDrag.y) > 4) S.labelDrag.moved = true;
        if (S.labelDrag.moved) {
          const g = plotGeom();
          const y = e.clientY - g.top;
          const rows = S.layout.rows;
          let k = rows.findIndex((r) => y < r.y + r.h / 2);
          if (k < 0) k = rows.length;
          S.labelDrag.dropIndex = k;
          S.labelDrag.dropY = k < rows.length ? rows[k].y : (rows.length ? rows[rows.length - 1].y + rows[rows.length - 1].h : RULER_H);
          draw();
        }
        return;
      }
      if (S.drag) {
        const dx = e.clientX - S.drag.x;
        if (Math.abs(dx) > 3) S.drag.moved = true;
        if (S.drag.moved) {
          const g = plotGeom();
          const ds = -dx / g.pw * (S.drag.end - S.drag.start);
          setView(S.drag.start + ds, S.drag.end + ds);
        }
        return;
      }
      const r = canvas.getBoundingClientRect();
      const inside = e.clientX >= r.left + LABEL_W && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      S.mouse = { x: e.clientX, y: e.clientY };
      const nh = inside ? xToSample(e.clientX) : null;
      if (nh !== S.hover) { S.hover = nh; updateHoverText(); draw(); }
      const row = inside ? rowAtY(e.clientY) : null;
      if (row && nh != null) updatePulse(row.hw, row.ch, nh);
      else if (S.pulse) { S.pulse = null; showPulse(); }
      let cur = '';
      if (e.clientX >= r.left && e.clientX < r.left + LABEL_W && e.clientY > r.top + RULER_H && e.clientY <= r.bottom) {
        cur = e.clientX - r.left >= LABEL_W - 4 - TRIG_ZONE ? 'pointer' : 'grab';
      } else if (inside) {
        cur = cursorAt(e.clientX) ? 'ew-resize' : hitAnnotation(e.clientX, e.clientY) ? 'pointer' : 'crosshair';
      }
      canvas.style.cursor = cur;
    });
    window.addEventListener('mouseup', (e) => {
      if (S.dragCursor) {
        S.dragCursor = null;
        renderCursors();
        draw();
        if (S.measAB) refreshMeasure();
        return;
      }
      if (S.labelDrag) {
        const ld = S.labelDrag;
        S.labelDrag = null;
        if (ld.moved) {
          const order = orderedChannels().map((c) => c.hw);
          let to = ld.dropIndex;
          if (order.indexOf(ld.hw) < to) to -= 1;
          moveChannel(ld.hw, to);
        } else if (ld.trigZone) {
          cycleSimpleTrigger(ld.hw);
        }
        draw();
        return;
      }
      if (!S.drag) return;
      const moved = S.drag.moved;
      S.drag = null;
      if (moved || !S.cap) return;
      const r = canvas.getBoundingClientRect();
      if (e.clientX < r.left + LABEL_W) return;
      const ann = hitAnnotation(e.clientX, e.clientY);
      if (ann) { selectRowFor(ann); return; }
      if (e.shiftKey) addCursor(xToSample(e.clientX));
    });
    canvas.addEventListener('dblclick', (e) => {
      const r = canvas.getBoundingClientRect();
      if (e.clientY - r.top < RULER_H && e.clientX - r.left > LABEL_W) addCursor(xToSample(e.clientX));
      else if (e.clientX - r.left > LABEL_W) fit();
    });
    canvas.addEventListener('contextmenu', (e) => {
      if (!S.cap) return;
      const r = canvas.getBoundingClientRect();
      if (e.clientX - r.left < LABEL_W) {
        const row = rowAtY(e.clientY);
        if (row) { e.preventDefault(); showCtx(row.hw, e.clientX, e.clientY); }
        return;
      }
      const c = cursorAt(e.clientX);
      if (c) { e.preventDefault(); deleteCursor(c.id); }
    });
    canvas.addEventListener('mouseleave', () => {
      if (!S.drag && !S.dragCursor) { S.hover = null; updateHoverText(); if (S.pulse) { S.pulse = null; showPulse(); } else draw(); }
    });

    S.root.querySelectorAll('[data-zoom]').forEach((b) => b.addEventListener('click', () => {
      const z = b.dataset.zoom;
      if (z === 'fit') fit(); else zoomCenter(z === 'in' ? 0.5 : 2);
    }));
    S.root.querySelectorAll('[data-ruler]').forEach((b) => b.addEventListener('click', () => {
      S.vp.ruler = b.dataset.ruler;
      saveView();
      syncRulerSeg();
      renderCursors();
      updateHoverText();
      renderTable();
      draw();
    }));
    $('#lgCurAdd').addEventListener('click', () => { if (!S.cap) { L.toast('还没有采集数据', 'error'); return; } addCursor((S.view.start + S.view.end) / 2); });
    $('#lgCurClear').addEventListener('click', () => { S.cursors = []; S.curSeq = 0; S.pairs = []; S.edgePair = [null, null]; renderCursors(); draw(); if (S.measAB) refreshMeasure(); });
    $('#lgGoTrig').addEventListener('click', goTrigger);
    $('#lgCurList').addEventListener('click', (e) => {
      const d = e.target.closest('[data-delcur]');
      if (d) { deleteCursor(+d.dataset.delcur); return; }
      const chip = e.target.closest('[data-cur]');
      if (chip) {
        const c = S.cursors.find((x) => x.id === +chip.dataset.cur);
        if (c) { const span = S.view.end - S.view.start; setView(c.s - span / 2, c.s + span / 2); }
      }
    });

    // 采集
    $('#lgRun').addEventListener('click', () => startStop(false));
    $('#lgInstant').addEventListener('click', () => startStop(true));
    $('#lgMode').addEventListener('change', (e) => {
      $('#lgIntervalBox').classList.toggle('hidden', e.target.value !== 'repeat');
      saveSettings({ capture_mode: e.target.value });
    });
    $('#lgInterval').addEventListener('change', (e) => {
      const v = parseFloat(e.target.value);
      if (!(v >= 0)) { L.toast('间隔需为非负数（秒）', 'error'); return; }
      saveSettings({ repeat_interval: v });
    });
    $('#lgRate').addEventListener('change', (e) => {
      const opt = ((S.settings && S.settings.device_options) || []).find((o) => o.key === 'samplerate');
      if (opt) saveSettings({ device_options: { samplerate: +e.target.value }, samplerate: +e.target.value });
      else saveSettings({ samplerate: +e.target.value });
    });
    $('#lgSamples').addEventListener('change', (e) => {
      const opt = ((S.settings && S.settings.device_options) || []).find((o) => o.key === 'samples');
      if (opt) saveSettings({ device_options: { samples: +e.target.value }, samples: +e.target.value });
      else saveSettings({ samples: +e.target.value });
    });
    $('#lgChList').addEventListener('change', (e) => {
      const en = e.target.dataset.chen;
      if (en !== undefined) saveSettings({ channels: [{ index: +en, enabled: e.target.checked }] });
    });
    $('#lgChList').addEventListener('input', (e) => {
      const nm = e.target.dataset.chname;
      if (nm === undefined) return;
      clearTimeout(S.nameTimer);
      S.nameTimer = setTimeout(() => saveSettings({ channels: [{ index: +nm, name: e.target.value }] }), 500);
    });
    $('#lgChList').addEventListener('click', (e) => {
      const b = e.target.closest('[data-chcolor]');
      if (b) { e.preventDefault(); pickColor(+b.dataset.chcolor); }
    });
    $('#lgChList').addEventListener('focusout', () => setTimeout(renderSettings, 600));
    $('#lgChAll').addEventListener('click', () => setAllChannels(true));
    $('#lgChNone').addEventListener('click', () => setAllChannels(false));
    $('#lgDevOpts').addEventListener('change', devOptChange);
    $('#lgDevOptBtn').addEventListener('click', openDevOptions);
    $('#lgTrigSum').addEventListener('click', (e) => { if (e.target.closest('[data-panelgo]')) openPanel('trigger'); });
    $('#lgColor').addEventListener('input', (e) => {
      const hw = e.target.dataset.hw;
      if (hw === undefined) return;
      S.vp.colors[hw] = e.target.value;
      saveView();
      renderSettings();
      draw();
    });

    // 面板
    S.root.querySelectorAll('[data-panel]').forEach((b) => b.addEventListener('click', () => { S.panel = b.dataset.panel; renderPanels(); }));
    const tp = $('#lgTrigPane');
    tp.addEventListener('click', trigPaneClick);
    tp.addEventListener('input', trigPaneInput);
    tp.addEventListener('change', trigPaneChange);
    const mp = $('#lgMeasPane');
    mp.addEventListener('change', (e) => {
      const t = e.target;
      if (t.id === 'lgHoverMeas') { S.vp.hoverMeasure = t.checked; saveView(); S.pulse = null; showPulse(); return; }
      if (t.id === 'lgMeasAB') { S.measAB = t.checked; refreshMeasure(); return; }
      if (t.dataset.pair !== undefined) { S.pairs[+t.dataset.pair][+t.dataset.k] = t.value; renderMeasPane(); return; }
      if (t.id === 'lgEdgeA') S.edgePair[0] = t.value;
      if (t.id === 'lgEdgeB') S.edgePair[1] = t.value;
    });
    mp.addEventListener('click', (e) => {
      if (e.target.id === 'lgPairAdd') {
        const cs = S.cursors;
        S.pairs.push([cs[cs.length - 2] ? cs[cs.length - 2].id : '', cs[cs.length - 1] ? cs[cs.length - 1].id : '']);
        renderMeasPane();
      } else if (e.target.dataset.delpair !== undefined) { S.pairs.splice(+e.target.dataset.delpair, 1); renderMeasPane(); }
      else if (e.target.id === 'lgEdgeGo') L.busy(e.target, countEdges);
    });
    const sp = $('#lgSearchPane');
    sp.addEventListener('change', (e) => {
      const hw = e.target.dataset.search;
      if (hw !== undefined) { S.searchPat[hw] = e.target.value; S.searchMark = null; }
    });
    sp.addEventListener('click', (e) => {
      if (e.target.id === 'lgSearchNext') L.busy(e.target, () => doSearch('next'));
      else if (e.target.id === 'lgSearchPrev') L.busy(e.target, () => doSearch('prev'));
      else if (e.target.id === 'lgSearchClear') { S.searchPat = {}; S.searchMark = null; renderSearchPane(); draw(); }
    });

    // 菜单
    $('#lgFileBtn').addEventListener('click', (e) => { e.stopPropagation(); toggleMenu('#lgFileMenu'); });
    $('#lgViewBtn').addEventListener('click', (e) => { e.stopPropagation(); toggleMenu('#lgViewMenu'); });
    $('#lgKeysBtn').addEventListener('click', (e) => { e.stopPropagation(); toggleMenu('#lgKeys'); });
    $('#lgFileMenu').addEventListener('click', (e) => {
      e.stopPropagation();
      const b = e.target.closest('[data-file]');
      if (b) fileAction(b.dataset.file);
    });
    $('#lgViewMenu').addEventListener('click', (e) => {
      e.stopPropagation();
      const t = e.target;
      if (t.dataset.unhide !== undefined) { S.vp.hidden = S.vp.hidden.filter((x) => x !== +t.dataset.unhide); saveView(); renderViewMenu(); layoutCanvas(); draw(); }
      else if (t.id === 'lgUnhideAll') { S.vp.hidden = []; saveView(); renderViewMenu(); layoutCanvas(); draw(); }
      else if (t.dataset.delgrp !== undefined) { S.vp.groups.splice(+t.dataset.delgrp, 1); saveView(); renderViewMenu(); layoutCanvas(); draw(); }
      else if (t.id === 'lgGrpNew') { closeMenus(); groupDialog(null); }
      else if (t.id === 'lgOrderReset') { S.vp.order = []; S.vp.colors = {}; saveView(); renderSettings(); layoutCanvas(); draw(); }
    });
    $('#lgViewMenu').addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.vp) { S.vp[t.dataset.vp] = +t.value; saveView(); layoutCanvas(); draw(); }
      else if (t.dataset.vpb) { S.vp[t.dataset.vpb] = t.checked; saveView(); }
      else if (t.id === 'lgKeep') S.keepAbort = t.checked;
      else if (t.dataset.grpfmt !== undefined) { S.vp.groups[+t.dataset.grpfmt].fmt = t.value; saveView(); draw(); }
    });
    $('#lgCtx').addEventListener('click', (e) => {
      e.stopPropagation();
      const hw = +$('#lgCtx').dataset.hw;
      const b = e.target.closest('[data-ctx], [data-ctxtrig]');
      if (!b) return;
      closeMenus();
      if (b.dataset.ctxtrig) {
        const t = S.trig || normTrig(null);
        t.simple[hw] = b.dataset.ctxtrig;
        if (t.mode !== 'simple') t.mode = 'simple';
        applyTrigger(t);
        return;
      }
      const order = orderedChannels().map((c) => c.hw);
      const k = order.indexOf(hw);
      switch (b.dataset.ctx) {
        case 'color': pickColor(hw); break;
        case 'rename': {
          const name = window.prompt(`给 ${chName(hw)} 改名`, allChannels().find((c) => c.hw === hw)?.name || '');
          if (name != null) saveSettings({ channels: [{ index: hw, name }] }).then(() => { if (S.cap) loadSettings().catch(() => {}); });
          break;
        }
        case 'hide': S.vp.hidden = [...new Set([...S.vp.hidden, hw])]; saveView(); layoutCanvas(); draw(); L.toast(`已隐藏 ${chName(hw)}，在「显示」菜单里可恢复`, 'info'); break;
        case 'up': moveChannel(hw, k - 1); break;
        case 'down': moveChannel(hw, k + 1); break;
        case 'group': groupDialog([hw]); break;
        default: break;
      }
    });
    document.addEventListener('click', (e) => { if (S.root && !e.target.closest('.lg-menu-wrap, #lgCtx, #lgKeys')) closeMenus(); });
    $('#lgFile').addEventListener('change', (e) => { const f = e.target.files[0]; e.target.value = ''; importFile(f); });
    $('#lgDlg').addEventListener('click', (e) => { if (e.target.id === 'lgDlg') closeDialog(); });

    // 解码器
    $('#lgDecSearch').addEventListener('input', renderPicker);
    $('#lgDecSearch').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        const b = $('#lgDecResults [data-adddec]');
        if (b) { e.preventDefault(); addDecoder(b.dataset.adddec); }
      }
    });
    $('#lgDecResults').addEventListener('click', (e) => {
      const b = e.target.closest('[data-adddec]');
      if (b) addDecoder(b.dataset.adddec);
    });
    $('#lgNumFmt').addEventListener('change', (e) => {
      S.numFormat = e.target.value;
      saveDecoders();
      if (S.cap && S.stacks.length) runDecoders(false);
    });
    $('#lgDecList').addEventListener('click', (e) => {
      const ds = e.target.closest('[data-delstack]');
      if (ds) {
        S.stacks = S.stacks.filter((st) => String(st.uid) !== ds.dataset.delstack);
        saveDecoders();
        renderDecoders();
        runDecoders(true);
        return;
      }
      const dl = e.target.closest('[data-dellayer]');
      if (dl) {
        const [uid, li] = dl.dataset.dellayer.split(':');
        const st = S.stacks.find((x) => String(x.uid) === uid);
        if (st) {
          st.layers = st.layers.slice(0, +li);
          saveDecoders();
          renderDecoders();
          if (S.cap) runDecoders(false);
        }
      }
    });
    $('#lgDecList').addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.rowvis !== undefined) {
        if (t.checked) S.hiddenRows.delete(t.dataset.rowvis); else S.hiddenRows.add(t.dataset.rowvis);
        layoutCanvas();
        draw();
        return;
      }
      if (t.dataset.region !== undefined || t.dataset.rega !== undefined || t.dataset.regb !== undefined) {
        const st = S.stacks.find((x) => String(x.uid) === (t.dataset.region || t.dataset.rega || t.dataset.regb));
        if (!st) return;
        if (t.dataset.region !== undefined) {
          if (t.value === 'all') st.region = null;
          else {
            if (S.cursors.length < 2) L.toast('请先添加两个光标', 'info');
            st.region = [S.cursors[0] ? S.cursors[0].id : '', S.cursors[1] ? S.cursors[1].id : ''];
          }
        } else if (t.dataset.rega !== undefined) st.region[0] = t.value;
        else st.region[1] = t.value;
        saveDecoders();
        renderDecoders();
        if (S.cap) runDecoders(false);
        return;
      }
      if (t.dataset.stackadd !== undefined) {
        const st = S.stacks.find((x) => String(x.uid) === t.dataset.stackadd);
        const m = S.decById[t.value];
        if (st && m) {
          st.layers.push(makeLayer(m, false));
          saveDecoders();
          renderDecoders();
          if (S.cap) runDecoders(false);
        }
        return;
      }
      const st = S.stacks.find((x) => String(x.uid) === t.dataset.st);
      if (!st) return;
      const layer = st.layers[+t.dataset.li];
      const m = layer && S.decById[layer.id];
      if (!m) return;
      if (t.dataset.decch !== undefined) layer.channels[t.dataset.decch] = t.value === '' ? null : +t.value;
      if (t.dataset.decopt !== undefined) {
        const opt = m.options.find((o) => o.id === t.dataset.decopt);
        if (!opt) return;
        if (opt.values && opt.values.length) layer.options[opt.id] = opt.values[+t.value];
        else if (typeof opt.default === 'number') {
          const v = parseFloat(t.value);
          if (!isFinite(v)) { L.toast(`${zh(opt, 'desc')} 需要数字`, 'error'); return; }
          layer.options[opt.id] = v;
        } else layer.options[opt.id] = t.value;
      }
      saveDecoders();
      if (S.cap) runDecoders(false);
    });
    $('#lgDecodeAll').addEventListener('click', (e) => {
      if (!S.cap) { L.toast('还没有采集数据', 'error'); return; }
      if (!S.stacks.length) { L.toast('请先添加解码器', 'error'); return; }
      L.busy(e.currentTarget, () => runDecoders(false));
    });

    // 表格
    $('#lgTabRows').addEventListener('click', (e) => {
      const b = e.target.closest('[data-tabrow]');
      if (!b || !S.dec || !S.dec.summary) return;
      const cur = new Set(activeTabRows());
      const k = b.dataset.tabrow;
      if (cur.has(k)) cur.delete(k); else cur.add(k);
      const next = S.dec.summary.rows.map((r) => r.key).filter((x) => cur.has(x));
      S.tabRows = next.length ? next : null;
      renderDecodeOutput();
      loadTable(true);
    });
    $('#lgTabQ').addEventListener('input', () => {
      clearTimeout(S.tabTimer);
      S.tabTimer = setTimeout(() => loadTable(true), 250);
    });
    $('#lgTabMore').addEventListener('click', (e) => L.busy(e.currentTarget, () => loadTable(false)));
    $('#lgRows').addEventListener('click', (e) => {
      const tr = e.target.closest('tr[data-row]');
      if (!tr || !S.dec || !S.dec.table) return;
      const r = S.dec.table.rows[+tr.dataset.row];
      if (!r) return;
      S.selected = { key: r.key, start: r.start };
      renderTable();
      const w = Math.max((r.end - r.start) * 8, 40);
      setView((r.start + r.end) / 2 - w / 2, (r.start + r.end) / 2 + w / 2);
    });
    $('#lgRowsCsv').addEventListener('click', () => exportRows('csv'));
    $('#lgRowsTxt').addEventListener('click', () => exportRows('txt'));

    // 快捷键（与 DSView 相同）
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', () => { if (S.visible) draw(); });
    L.on('theme', () => { if (S.visible) draw(); });
  }

  function renderCursorTimes() {
    S.root.querySelectorAll('[data-cur]').forEach((chip) => {
      const c = S.cursors.find((x) => x.id === +chip.dataset.cur);
      if (c) chip.querySelector('b').textContent = fmtPos(c.s);
    });
  }

  function onKey(e) {
    if (!S.visible || !S.root) return;
    if (e.key === 'Escape') {
      if (!$('#lgDlg').classList.contains('hidden')) { closeDialog(); e.preventDefault(); return; }
      closeMenus();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey || L.isTyping(e.target)) return;
    if (!$('#lgDlg').classList.contains('hidden')) return;
    if (document.querySelector('.modal-layer:not(.hidden):not(#lgDlg)')) return;
    const k = e.key;
    const kl = k.length === 1 ? k.toLowerCase() : k;
    switch (kl) {
      case 's': startStop(false); break;
      case 'i': if (!S.running) startStop(true); break;
      case 't': openPanel('trigger'); break;
      case 'm': openPanel('measure'); break;
      case 'r': openPanel('search'); break;
      case 'd': $('#lgDecCard').scrollIntoView({ block: 'nearest', behavior: 'smooth' }); $('#lgDecSearch').focus(); break;
      case 'o': openDevOptions(); break;
      case 'PageUp': pan(-1); break;
      case 'PageDown': pan(1); break;
      case 'ArrowLeft': pan(-0.1); break;
      case 'ArrowRight': pan(0.1); break;
      case 'ArrowUp': zoomCenter(0.8); break;
      case 'ArrowDown': zoomCenter(1.25); break;
      case 'Delete': if (S.cursors.length) deleteCursor(S.cursors[S.cursors.length - 1].id); break;
      case '?': toggleMenu('#lgKeys'); break;
      default: return;
    }
    e.preventDefault();
  }

  // ------------------------------------------------------------------
  // 生命周期
  // ------------------------------------------------------------------
  L.registerView('logic', {
    title: '逻辑分析仪',
    mount,
    show() {
      S.visible = true;
      syncCaptureControls();
      updateBanner();
      requestAnimationFrame(() => { layoutCanvas(); draw(); });
      if (S.running) pollStatus();
    },
    hide() {
      S.visible = false;
      closeMenus();
    },
    onEvent(event, data) {
      if (!S.root) return;
      if ((event === 'device' && data && data.id === 'logic') || event === 'devices') {
        const st = L.device('logic');
        syncCaptureControls();
        updateBanner();
        if (st && st.state === 'online' && S.meta && !S.settings) loadSettings().catch(() => {});
        else if (event === 'device' && st && st.state === 'online' && data.message && /已连接/.test(data.message)) loadSettings().catch(() => {});
      } else if (event === 'logic_capture' && data) {
        if ((!S.cap || S.cap.id !== data.id) && S.visible) loadCapture(data, needFit(data));
      } else if (event === 'logic_state' && data) {
        applyStatus(data.status || data);
      }
    },
  });
})();
