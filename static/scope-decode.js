/* 示波器协议解码：读高分辨率波形 → 按阈值数字化 → 共用的 sigrok 解码引擎（与逻辑分析仪相同的协议库） */
(() => {
  'use strict';
  const L = window.Lab;
  const PALETTE = ['#3987e5', '#d95926', '#0ca30c', '#c349c9', '#e0a400', '#17a3a3', '#d03b3b', '#7d6cf0', '#5a9e2f', '#b8682a'];
  const CH_COLORS = { 1: '#f2c522', 2: '#e85aa8', 3: '#36b6e8', 4: '#3fbf60' };
  const D = {
    decoders: null, byId: {}, filter: '', cfg: load(), result: null, sel: null, tableFilter: '',
    host: null, // 示波器页提供的接口：{ el, geom(), redraw(), online(), busy() }
  };

  function load() {
    try {
      const c = JSON.parse(localStorage.getItem('scope-decode') || 'null');
      if (c && typeof c === 'object') return { id: '', stacked: '', channels: {}, options: {}, stackedOptions: {}, thresholds: {}, points: 500000, freeze: true, ...c };
    } catch (_) { /* ignore */ }
    return { id: '1:uart', stacked: '', channels: { rxtx: '3' }, options: {}, stackedOptions: {}, thresholds: {}, points: 500000, freeze: true };
  }
  function save() { try { localStorage.setItem('scope-decode', JSON.stringify(D.cfg)); } catch (_) { /* ignore */ } }

  const q = (sel) => D.host.el.querySelector(sel);

  // ------------------------------------------------------------------
  async function init(host) {
    D.host = host;
    q('[data-dec-body]').addEventListener('click', onClick);
    q('[data-dec-body]').addEventListener('change', onChange);
    q('[data-dec-body]').addEventListener('input', onInput);
    const cv = q('[data-sc-lanecanvas]');
    cv.addEventListener('mousemove', (e) => { const r = cv.getBoundingClientRect(); D.hover = { x: e.clientX - r.left, y: e.clientY - r.top }; drawLanes(); });
    cv.addEventListener('mouseleave', () => { D.hover = null; drawLanes(); });
    cv.addEventListener('click', (e) => {
      const r = cv.getBoundingClientRect();
      const a = hitTest(e.clientX - r.left, e.clientY - r.top);
      if (a) { select(a); scrollTableTo(a); }
    });
    try {
      const d = await L.api('/api/scope/decoders', { timeout: 30000 });
      D.decoders = d.decoders.slice().sort((a, b) => a.name.localeCompare(b.name));
      for (const dec of D.decoders) D.byId[dec.id] = dec;
      if (!D.byId[D.cfg.id]) D.cfg.id = ['1:uart', '0:uart', 'uart'].find((k) => D.byId[k]) || (D.decoders[0] || {}).id;
      render();
    } catch (e) {
      q('[data-dec-body]').innerHTML = `<p class="hint warn-text">协议解码不可用：${L.esc(e.message)}</p>
        <p class="hint">解码器来自 DSView 的 libsigrokdecode4DSL（third_party/DSView），可运行 <span class="mono">bash tools/fetch_dsview.sh</span> 获取。</p>`;
    }
  }

  // ------------------------------------------------------------------
  // 表单
  // ------------------------------------------------------------------
  function decoderOptions(list, cur) {
    const f = D.filter.trim().toLowerCase();
    const items = list.filter((d) => !f || d.id === cur || [d.id, d.name, d.longname, d.desc, ...(d.tags || [])].join(' ').toLowerCase().includes(f));
    return items.map((d) => `<option value="${L.esc(d.id)}" ${d.id === cur ? 'selected' : ''}>${L.esc(d.name)} — ${L.esc(d.longname || d.desc || '')}</option>`).join('');
  }

  function bottomDecoders() { return D.decoders.filter((d) => (d.inputs || []).includes('logic')); }
  function stackable(dec) {
    if (!dec) return [];
    const outs = dec.outputs || [];
    return D.decoders.filter((d) => (d.inputs || []).some((i) => i !== 'logic' && outs.includes(i)));
  }

  function optionField(prefix, o, value) {
    const v = value === undefined ? o.default : value;
    const id = `${prefix}:${o.id}`;
    if (Array.isArray(o.values) && o.values.length) {
      return `<div class="form-row"><label title="${L.esc(o.desc)}">${L.esc(o.desc || o.id)}</label><select data-opt="${L.esc(id)}">${
        o.values.map((x) => `<option value="${L.esc(x)}" ${String(x) === String(v) ? 'selected' : ''}>${L.esc(x)}</option>`).join('')}</select></div>`;
    }
    return `<div class="form-row"><label title="${L.esc(o.desc)}">${L.esc(o.desc || o.id)}</label><input type="text" data-opt="${L.esc(id)}" value="${L.esc(v === null || v === undefined ? '' : v)}"></div>`;
  }

  function render() {
    const body = q('[data-dec-body]');
    if (!D.decoders) return;
    const dec = D.byId[D.cfg.id];
    const stk = stackable(dec);
    if (D.cfg.stacked && !stk.some((d) => d.id === D.cfg.stacked)) D.cfg.stacked = '';
    const sdec = D.byId[D.cfg.stacked];
    q('[data-dec-count]').textContent = `共 ${D.decoders.length} 种协议 · 与逻辑分析仪共用`;
    const chs = dec ? [...(dec.channels || []).map((c) => ({ ...c, req: true })), ...(dec.optional_channels || []).map((c) => ({ ...c, req: false }))] : [];
    const usedScope = [...new Set(chs.map((c) => D.cfg.channels[c.id]).filter((x) => x))].sort();
    body.innerHTML = `
      <div class="sc-dec-grid">
        <div>
          <div class="form-row"><label>搜索</label><input type="search" data-dec="filter" value="${L.esc(D.filter)}" placeholder="例如 uart、i2c、can、1-wire、红外…"></div>
          <div class="form-row"><label>协议</label><select data-dec="id">${decoderOptions(bottomDecoders(), D.cfg.id)}</select></div>
          <div class="form-row"><label>叠加解码</label><select data-dec="stacked"><option value="">（无）</option>${stk.map((d) => `<option value="${L.esc(d.id)}" ${d.id === D.cfg.stacked ? 'selected' : ''}>${L.esc(d.name)} — ${L.esc(d.longname || '')}</option>`).join('')}</select></div>
          ${dec ? `<p class="hint" style="margin:0 0 8px">${L.esc(dec.desc || '')}</p>` : ''}
          <div class="jt-section">通道映射</div>
          ${chs.map((c) => `<div class="form-row"><label title="${L.esc(c.desc || '')}">${L.esc(c.name)}${c.req ? ' *' : ''}</label>
            <select data-chmap="${L.esc(c.id)}"><option value="">不接</option>${[1, 2, 3, 4].map((n) => `<option value="${n}" ${String(D.cfg.channels[c.id]) === String(n) ? 'selected' : ''}>C${n}</option>`).join('')}</select></div>`).join('') || '<p class="hint">该协议没有逻辑通道。</p>'}
          <div class="jt-section">阈值（留空为自动：顶/底电平中点，迟滞 10%）</div>
          ${usedScope.length ? usedScope.map((n) => `<div class="form-row"><label style="color:${CH_COLORS[n]}">C${n} 阈值</label><input type="text" data-th="${n}" value="${L.esc(D.cfg.thresholds[n] ?? '')}" placeholder="自动（V）"></div>`).join('') : '<p class="hint">先映射通道。</p>'}
        </div>
        <div>
          <div class="jt-section" style="margin-top:0">${dec ? L.esc(dec.name) : ''} 选项</div>
          ${dec && (dec.options || []).length ? dec.options.map((o) => optionField('b', o, D.cfg.options[o.id])).join('') : '<p class="hint">无选项。</p>'}
          ${sdec ? `<div class="jt-section">${L.esc(sdec.name)} 选项</div>${(sdec.options || []).map((o) => optionField('s', o, D.cfg.stackedOptions[o.id])).join('') || '<p class="hint">无选项。</p>'}` : ''}
          <div class="jt-section">采集</div>
          <div class="form-row"><label>解码点数</label><select data-dec="points">${[100000, 250000, 500000, 1000000, 2000000, 5000000].map((n) => `<option value="${n}" ${Number(D.cfg.points) === n ? 'selected' : ''}>${L.fmtSI(n, '', 3).trim()} 点/通道</option>`).join('')}</select></div>
          <label class="switch-row"><input type="checkbox" class="switch" data-dec="freeze" ${D.cfg.freeze ? 'checked' : ''}> 解码后保持停止（屏幕与解码结果对应同一帧，按 RUN 继续）</label>
          <div class="btn-row">
            <button type="button" class="btn btn-primary" data-dec="run">解码当前波形</button>
            <button type="button" class="btn btn-ghost" data-dec="clear">清除结果</button>
          </div>
          <p class="hint">读取前会先让示波器停止采集（这台示波器运行中读数据会卡死）。点数越多，能解码的波特率越高、时间越长；每位至少需要约 4 个采样点。时基决定解码的时间窗口（屏幕上的 10 格）。</p>
        </div>
      </div>
      <div data-dec-result></div>`;
    renderResult();
  }

  function readOptions(prefix, dec) {
    const out = {};
    for (const o of (dec && dec.options) || []) {
      const el = q(`[data-opt="${CSS.escape(prefix + ':' + o.id)}"]`);
      if (!el) continue;
      let v = el.value;
      if (typeof o.default === 'number') {
        const n = L.parseSI(v);
        if (!isFinite(n)) throw new Error(`选项「${o.desc || o.id}」需要数字`);
        v = Number.isInteger(o.default) && Number.isInteger(n) ? n : n;
      }
      out[o.id] = v;
    }
    return out;
  }

  function onInput(e) {
    if (e.target.dataset.dec === 'filter') {
      D.filter = e.target.value;
      const sel = q('[data-dec="id"]');
      sel.innerHTML = decoderOptions(bottomDecoders(), D.cfg.id);
    }
  }

  function onChange(e) {
    const t = e.target;
    if (t.dataset.dec === 'id') {
      D.cfg.id = t.value;
      D.cfg.options = {};
      D.cfg.stacked = '';
      // 按通道名猜一个默认映射，保留原有映射
      const dec = D.byId[t.value];
      const next = {};
      (dec.channels || []).forEach((c, i) => { next[c.id] = D.cfg.channels[c.id] || (i + 1 <= 4 ? String(i + 1) : ''); });
      D.cfg.channels = next;
      save(); render();
    } else if (t.dataset.dec === 'stacked') { D.cfg.stacked = t.value; D.cfg.stackedOptions = {}; save(); render(); }
    else if (t.dataset.chmap) { D.cfg.channels[t.dataset.chmap] = t.value; save(); render(); }
    else if (t.dataset.th) { D.cfg.thresholds[t.dataset.th] = t.value.trim(); save(); }
    else if (t.dataset.dec === 'points') { D.cfg.points = parseInt(t.value, 10); save(); }
    else if (t.dataset.dec === 'freeze') { D.cfg.freeze = t.checked; save(); }
    else if (t.dataset.opt) {
      const [prefix, id] = t.dataset.opt.split(':');
      (prefix === 'b' ? D.cfg.options : D.cfg.stackedOptions)[id] = t.value;
      save();
    } else if (t.dataset.decFilter !== undefined) { D.tableFilter = t.value; renderTable(); }
  }

  function onClick(e) {
    const b = e.target.closest('[data-dec], [data-annrow]');
    if (!b) return;
    if (b.dataset.annrow !== undefined) {
      const a = D.visible[parseInt(b.dataset.annrow, 10)];
      if (a) select(a);
      return;
    }
    if (b.dataset.dec === 'run') runDecode(b);
    else if (b.dataset.dec === 'clear') { D.result = null; D.sel = null; renderResult(); D.host.redraw(); }
    else if (b.dataset.dec === 'csv') exportCsv();
  }

  async function runDecode(btn) {
    if (!D.host.online()) { L.toast('示波器未连接', 'error'); return; }
    if (D.host.busy()) { L.toast('示波器正被联合测量使用', 'error'); return; }
    const dec = D.byId[D.cfg.id];
    if (!dec) return;
    const missing = (dec.channels || []).filter((c) => !D.cfg.channels[c.id]);
    if (missing.length) { L.toast(`请映射必需通道：${missing.map((c) => c.name).join('、')}`, 'error'); return; }
    let stack;
    try {
      const chmap = {};
      for (const [k, v] of Object.entries(D.cfg.channels)) if (v) chmap[k] = parseInt(v, 10);
      stack = [{ id: dec.id, channels: chmap, options: readOptions('b', dec) }];
      if (D.cfg.stacked) stack.push({ id: D.cfg.stacked, channels: {}, options: readOptions('s', D.byId[D.cfg.stacked]) });
    } catch (err) { L.toast(err.message, 'error'); return; }
    const thresholds = {};
    for (const [n, v] of Object.entries(D.cfg.thresholds)) {
      if (v === '' || v === undefined) continue;
      const x = L.parseSI(v);
      if (!isFinite(x)) { L.toast(`C${n} 阈值不是数字`, 'error'); return; }
      thresholds[n] = x;
    }
    const r = await L.run(btn, () => L.post('/api/scope/decode', { stack, thresholds, points: D.cfg.points, resume: !D.cfg.freeze }, { timeout: 120000 }));
    if (!r) return;
    D.result = r;
    D.result.at = new Date();
    D.sel = null;
    if (D.host.refresh) D.host.refresh();
    const n = r.result.annotations.length;
    L.toast(`解码完成：${n} 条注释（读取 ${r.fetch_s}s，共 ${r.elapsed_s}s）${r.result.truncated ? '，结果过多已截断' : ''}`, n ? 'ok' : 'info');
    if (r.result.errors && r.result.errors.length) L.toast('解码器提示：' + r.result.errors.slice(0, 2).join('；'), 'error');
    renderResult();
    D.host.redraw();
  }

  // ------------------------------------------------------------------
  // 结果
  // ------------------------------------------------------------------
  function annTime(a) { return D.result.t0 + a.start * D.result.dt; }

  function laneRows() {
    if (!D.result) return [];
    return D.result.result.rows.filter((r) => r.count > 0);
  }

  function renderResult() {
    const lanes = q('[data-sc-lanes]');
    const box = q('[data-dec-result]');
    if (!D.result) {
      lanes.classList.add('hidden');
      if (box) box.innerHTML = '';
      return;
    }
    const rows = laneRows();
    lanes.classList.toggle('hidden', !rows.length);
    lanes.style.height = `${Math.max(1, rows.length) * 24 + 6}px`;
    const th = Object.entries(D.result.thresholds).map(([n, t]) => `C${n}: ${L.fmtSI(t.threshold, 'V', 3)}（迟滞 ${L.fmtSI(t.hysteresis, 'V', 2)}，${t.edges} 个边沿）`).join('；');
    if (box) {
      box.innerHTML = `
        <div class="jt-section">结果 · ${D.result.result.annotations.length} 条 · ${L.fmtSI(1 / D.result.dt, 'Sa/s', 3)} · ${L.fmtSI(D.result.n, '点', 3)} · 解码于 ${D.result.at.toLocaleTimeString('zh-CN', { hour12: false })}</div>
        <p class="hint" style="margin:0 0 8px">阈值 ${L.esc(th)}</p>
        <div class="sc-dec-tools"><input type="search" data-dec-filter placeholder="筛选内容…" value="${L.esc(D.tableFilter)}"><button type="button" class="btn btn-ghost btn-sm" data-dec="csv">导出 CSV</button></div>
        <div class="jt-table" data-dec-table style="margin-top:8px"></div>`;
      renderTable();
    }
    requestAnimationFrame(drawLanes);
  }

  function renderTable() {
    const box = q('[data-dec-table]');
    if (!box || !D.result) return;
    const f = D.tableFilter.trim().toLowerCase();
    const all = D.result.result.annotations;
    D.visible = (f ? all.filter((a) => (a.texts[0] || '').toLowerCase().includes(f) || (a.row_desc || '').toLowerCase().includes(f)) : all).slice(0, 3000);
    box.innerHTML = `<table><thead><tr><th>时间</th><th>解码器 / 行</th><th>内容</th><th>时长</th></tr></thead><tbody>${
      D.visible.map((a, i) => `<tr data-annrow="${i}" class="${D.sel === a ? 'sel' : ''}"><td>${L.fmtSI(annTime(a), 's', 6)}</td><td>${L.esc(a.decoder)} · ${L.esc(a.row_desc || a.row || '')}</td><td style="text-align:left">${L.esc(a.texts[0] || '')}</td><td>${L.fmtSI((a.end - a.start) * D.result.dt, 's', 3)}</td></tr>`).join('')
    }</tbody></table>${all.length > D.visible.length && !f ? `<p class="hint" style="padding:6px 10px">表格只显示前 ${D.visible.length} 条，可用筛选或导出 CSV 查看全部。</p>` : ''}`;
  }

  function select(a) {
    D.sel = a;
    renderTable();
    drawLanes();
    D.host.redraw();
  }

  function scrollTableTo(a) {
    const i = (D.visible || []).indexOf(a);
    const tr = i >= 0 && q(`[data-annrow="${i}"]`);
    if (tr) tr.scrollIntoView({ block: 'nearest' });
  }

  function exportCsv() {
    if (!D.result) return;
    const rows = ['time_s,end_s,decoder,row,text'];
    for (const a of D.result.result.annotations) {
      const t = (x) => (D.result.t0 + x * D.result.dt).toExponential(9);
      rows.push([t(a.start), t(a.end), a.decoder, a.row_desc || a.row, `"${String(a.texts[0] || '').replace(/"/g, '""')}"`].join(','));
    }
    const blob = new Blob(['﻿' + rows.join('\n')], { type: 'text/csv' });
    const el = document.createElement('a');
    el.href = URL.createObjectURL(blob);
    el.download = `scope_decode_${D.cfg.id}.csv`;
    el.click();
    setTimeout(() => URL.revokeObjectURL(el.href), 1000);
  }

  // 注释条：与屏幕共用时间轴
  function layout() {
    const rows = laneRows();
    const g = D.host.geom();
    return { rows, g, xOf: (t, w) => (t - g.left) / g.span * w };
  }

  function drawLanes() {
    if (!D.result || !D.host) return;
    const cv = q('[data-sc-lanecanvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const { rows, xOf } = layout();
    const rowIndex = {};
    rows.forEach((r, i) => { rowIndex[`${r.decoder_index}:${r.row}`] = i; });
    ctx.font = `11px ${L.cssVar('--mono')}`;
    ctx.textBaseline = 'middle';
    const ink = L.cssVar('--ink');
    D.boxes = [];
    for (const a of D.result.result.annotations) {
      const ri = rowIndex[`${a.decoder_index}:${a.row}`];
      if (ri === undefined) continue;
      const x1 = xOf(annTime(a), w);
      const x2 = Math.max(x1 + 1, xOf(D.result.t0 + a.end * D.result.dt, w));
      if (x2 < 0 || x1 > w) continue;
      const y = 3 + ri * 24;
      const color = PALETTE[(a.ann + a.decoder_index * 3) % PALETTE.length];
      ctx.fillStyle = color;
      ctx.globalAlpha = D.sel && D.sel !== a ? 0.55 : 0.9;
      const bw = x2 - x1;
      ctx.fillRect(x1, y, bw, 20);
      ctx.globalAlpha = 1;
      if (D.sel === a) { ctx.strokeStyle = ink; ctx.lineWidth = 2; ctx.strokeRect(x1, y, bw, 20); }
      D.boxes.push({ a, x1, x2, y });
      if (bw > 12) {
        const txt = (a.texts || []).find((t) => ctx.measureText(t).width < bw - 6);
        if (txt) { ctx.fillStyle = '#fff'; ctx.fillText(txt, x1 + 3, y + 10.5); }
      }
    }
    // 行名
    rows.forEach((r, i) => {
      const label = `${r.decoder} · ${r.desc}`;
      const tw = ctx.measureText(label).width + 8;
      ctx.fillStyle = L.cssVar('--panel');
      ctx.globalAlpha = 0.85;
      ctx.fillRect(0, 3 + i * 24, tw, 20);
      ctx.globalAlpha = 1;
      ctx.fillStyle = L.cssVar('--muted');
      ctx.fillText(label, 4, 3 + i * 24 + 10.5);
    });
    const tip = q('[data-sc-lanetip]');
    const hit = D.hover && hitTest(D.hover.x, D.hover.y);
    if (hit) {
      tip.innerHTML = `${L.esc(hit.texts[0] || '')}<br><span style="color:var(--muted)">${L.fmtSI(annTime(hit), 's', 6)} · ${L.fmtSI((hit.end - hit.start) * D.result.dt, 's', 3)}</span>`;
      tip.classList.remove('hidden');
      tip.style.left = `${Math.min(w - tip.offsetWidth - 6, D.hover.x + 12)}px`;
      tip.style.top = `${Math.max(0, D.hover.y - tip.offsetHeight - 6)}px`;
    } else tip.classList.add('hidden');
  }

  function hitTest(x, y) {
    for (const b of D.boxes || []) if (x >= b.x1 - 1 && x <= b.x2 + 1 && y >= b.y && y <= b.y + 20) return b.a;
    return null;
  }

  // 在示波器屏幕上标出选中注释的时间段
  function drawOverlay(ctx, w, h) {
    if (!D.result || !D.sel) return;
    const { xOf } = layout();
    const x1 = xOf(annTime(D.sel), w), x2 = xOf(D.result.t0 + D.sel.end * D.result.dt, w);
    ctx.fillStyle = L.cssVar('--accent');
    ctx.globalAlpha = 0.16;
    ctx.fillRect(x1, 0, Math.max(2, x2 - x1), h);
    ctx.globalAlpha = 1;
  }

  window.ScopeDecode = { init, drawLanes, drawOverlay };
})();
