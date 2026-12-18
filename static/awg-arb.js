/* 信号源页：任意波导入与下载（内置 / 公式 / 文件 / 示波器 / 逻辑分析仪 → DG1022U） */
(() => {
  'use strict';
  const L = window.Lab;
  const A = {
    host: null, info: null, src: null, cfg: load(), raf: 0, live: null,
  };
  const q = (sel) => A.host.el.querySelector(sel);
  const qa = (sel) => A.host.el.querySelectorAll(sel);

  function load() {
    const d = { source: 'preset', preset: 'sinc', formula: 'sin(2*pi*x) + 0.3*sin(6*pi*x)', scopeCh: 1, logicCh: 0,
      ch: 1, points: 4096, freq: '1k', amp: '2', offset: '0', slot: '', output: true };
    try { return { ...d, ...(JSON.parse(localStorage.getItem('awg-arb') || 'null') || {}) }; } catch (_) { return d; }
  }
  function save() { try { localStorage.setItem('awg-arb', JSON.stringify(A.cfg)); } catch (_) { /* ignore */ } }

  function template() {
    return `
      <div class="card-head"><h2>任意波</h2>
        <div class="head-tools">
          <div class="seg" data-arb-src>
            <button type="button" data-v="preset">内置</button><button type="button" data-v="sines">正弦叠加</button><button type="button" data-v="formula">公式</button>
            <button type="button" data-v="file">文件</button><button type="button" data-v="scope">示波器</button>
            <button type="button" data-v="logic">逻辑分析仪</button>
          </div>
        </div></div>
      <div class="arb-grid">
        <div>
          <div data-arb-srcform></div>
          <div class="ag-preview arb-preview"><canvas data-arb-canvas></canvas></div>
          <div class="pg-info" data-arb-info>还没有波形：选择来源后点「生成 / 读取」</div>
        </div>
        <div class="arb-target">
          <div class="form-row wide"><label>下载到</label>
            <div class="seg" style="display:flex" data-arb-ch><button type="button" data-v="1" style="flex:1">CH1</button><button type="button" data-v="2" style="flex:1">CH2</button></div></div>
          <div class="form-row wide"><label>点数</label><select data-arb-c="points"></select></div>
          <div class="form-row wide"><label>频率</label><input type="text" data-arb-c="freq" placeholder="Hz，例如 1k"></div>
          <div class="form-row wide"><label>幅度</label><input type="text" data-arb-c="amp" placeholder="Vpp"></div>
          <div class="form-row wide"><label>偏置</label><input type="text" data-arb-c="offset" placeholder="V"></div>
          <div class="form-row wide"><label>保存到</label><select data-arb-c="slot"></select></div>
          <label class="switch-row"><input type="checkbox" class="switch" data-arb-c="output"> 下载后打开输出</label>
          <div class="btn-row"><button type="button" class="btn btn-primary" data-arb="upload">下载到信号源</button></div>
          <p class="hint" data-arb-chhint></p>
        </div>
      </div>
      <div class="jt-section">信号源存储槽 <button type="button" class="btn btn-ghost btn-sm" data-arb="catalog" style="margin-left:8px">刷新</button></div>
      <div class="arb-slots" data-arb-slots><p class="hint">连接信号源后显示存储槽 A–J。</p></div>
      <p class="hint">波形按最小值 / 最大值铺满信号源的 14 位量程（0–16383），输出幅度与偏置由上面的「幅度」「偏置」决定；
        点数不同时自动线性重采样。下载过程中信号源会先关闭该通道输出，约需几秒。</p>`;
  }

  // 按分组输出 <option>（valueOf 决定 value 用 key 还是公式）
  function presetOptions(presets, valueOf, selected) {
    const groups = (A.info && A.info.preset_groups) || [...new Set(presets.map((p) => p.group || '内置'))];
    const by = (g) => presets.filter((p) => (p.group || '内置') === g);
    return groups.map((g) => {
      const items = by(g);
      if (!items.length) return '';
      return `<optgroup label="${L.esc(g)}">${items.map((p) => `<option value="${L.esc(valueOf(p))}" ${valueOf(p) === selected ? 'selected' : ''}>${L.esc(p.label)}</option>`).join('')}</optgroup>`;
    }).join('');
  }

  function renderSrc() {
    qa('[data-arb-src] button').forEach((b) => b.classList.toggle('active', b.dataset.v === A.cfg.source));
    const box = q('[data-arb-srcform]');
    const presets = (A.info && A.info.presets) || [];
    const c = A.cfg;
    if (c.source === 'preset') {
      box.innerHTML = `<div class="form-row wide"><label>内置波形</label><select data-arb-s="preset">${presetOptions(presets, (p) => p.key, c.preset)}</select></div>
        <div class="form-row wide"><label>公式</label><code class="arb-formula" data-arb-pformula>${L.esc((presets.find((p) => p.key === c.preset) || {}).formula || '')}</code></div>
        <div class="btn-row" style="margin-top:0"><button type="button" class="btn btn-sm" data-arb="make">生成</button>
          <button type="button" class="btn btn-ghost btn-sm" data-arb="to-formula" title="把这个内置波形的公式带到「公式」里修改">改成公式编辑</button></div>`;
    } else if (c.source === 'sines') {
      if (window.AwgSines) {
        window.AwgSines.mount(box, {
          cfg: c, save,
          onResult: (r) => { A.live = null; setSource(r); },
          onPreview: (samples) => { A.live = samples; draw(); },
        });
      } else box.innerHTML = '<p class="hint">缺少 awg-sines.js</p>';
    } else if (c.source === 'formula') {
      box.innerHTML = `<div class="form-row wide"><label>公式</label><input type="text" data-arb-s="formula" value="${L.esc(c.formula)}" spellcheck="false" style="font-family:var(--mono)"></div>
        <div class="form-row wide"><label>示例</label><select data-arb-s="example"><option value="">选择示例填入…</option>${presetOptions(presets, (p) => p.formula, null)}</select></div>
        <p class="hint" style="margin:0 0 6px">x 是一个周期内的相位（0~1），i 是点序号，n 是点数。可用 sin cos tan exp log sqrt abs floor ceil sinc
          square(相位, 占空比) tri saw clip rand min max pi e，乘方用 ** 或 ^，比较结果为 0/1（如 (x&lt;0.3)）。</p>
        <div class="btn-row" style="margin-top:0"><button type="button" class="btn btn-sm" data-arb="make">生成</button></div>`;
    } else if (c.source === 'file') {
      box.innerHTML = `<div class="form-row wide"><label>文件</label><input type="file" data-arb-file accept=".csv,.txt,.wav,.dat"></div>
        <p class="hint" style="margin:0 0 6px">CSV / TXT：一列数值（一个周期），或「时间, 数值」两列（会按时间算出建议频率）；也支持 WAV 音频（取第一声道）。</p>`;
    } else if (c.source === 'scope') {
      box.innerHTML = `<div class="form-row wide"><label>示波器通道</label><select data-arb-s="scopeCh">${[1, 2, 3, 4].map((n) => `<option value="${n}" ${+c.scopeCh === n ? 'selected' : ''}>C${n}</option>`).join('')}</select></div>
        <p class="hint" style="margin:0 0 6px">把示波器当前屏幕（10 格）上的波形作为一个周期，频率、幅度、偏置会自动按屏幕上的波形填好。</p>
        <div class="btn-row" style="margin-top:0"><button type="button" class="btn btn-sm" data-arb="make">读取示波器波形</button></div>`;
    } else {
      box.innerHTML = `<div class="form-row wide"><label>逻辑通道</label><select data-arb-s="logicCh">${Array.from({ length: 16 }, (_, n) => `<option value="${n}" ${+c.logicCh === n ? 'selected' : ''}>D${n}</option>`).join('')}</select></div>
        <p class="hint" style="margin:0 0 6px">把逻辑分析仪最近一次采集里该通道的整段数据作为一个周期（0/1 电平），用来回放数字信号。</p>
        <div class="btn-row" style="margin-top:0"><button type="button" class="btn btn-sm" data-arb="make">读取逻辑通道</button></div>`;
    }
  }

  function renderTarget() {
    const c = A.cfg;
    const max = (A.info && A.info.max_points && A.info.max_points[c.ch]) || (c.ch === 2 ? 1024 : 4096);
    const opts = [64, 128, 256, 512, 1024, 2048, 4096].filter((n) => n <= max);
    if (+c.points > max) c.points = max;
    q('[data-arb-c="points"]').innerHTML = opts.map((n) => `<option value="${n}" ${+c.points === n ? 'selected' : ''}>${n} 点</option>`).join('');
    qa('[data-arb-ch] button').forEach((b) => b.classList.toggle('active', +b.dataset.v === +c.ch));
    for (const k of ['freq', 'amp', 'offset']) { const el = q(`[data-arb-c="${k}"]`); if (document.activeElement !== el) el.value = c[k]; }
    q('[data-arb-c="output"]').checked = !!c.output;
    const cat = A.info && A.info.catalog;
    const used = new Set((cat && cat.names) || []);
    q('[data-arb-c="slot"]').innerHTML = '<option value="">不保存（只放在易失存储）</option>'
      + ((A.info && A.info.slots) || 'ABCDEFGHIJ'.split('')).map((s) => `<option value="${s}" ${c.slot === s ? 'selected' : ''}>存储槽 ${s}${used.has(s) ? '（覆盖已有）' : ''}</option>`).join('');
    q('[data-arb-chhint]').innerHTML = +c.ch === 2
      ? '<span class="warn-text">CH2 最多 1024 点；资料显示旧版固件的 CH2 未必能使用任意波，若输出不对请改用 CH1。</span>'
      : 'CH1 最多 4096 点，频率最高 5 MHz（任意波）。';
  }

  function renderSlots() {
    const box = q('[data-arb-slots]');
    const cat = A.info && A.info.catalog;
    if (!cat) { box.innerHTML = `<p class="hint">${A.host.online() ? '读取存储槽失败或信号源正被占用。' : '连接信号源后显示存储槽 A–J。'}</p>`; return; }
    const used = new Set(cat.names);
    box.innerHTML = cat.slots.map((s) => `
      <div class="arb-slot ${used.has(s) ? 'used' : ''}">
        <b>${s}</b><span>${used.has(s) ? '已存' : '空'}</span>
        ${used.has(s) ? `<button type="button" class="btn btn-ghost btn-sm" data-arb-sel="1:${s}">调用到 CH1</button>
          <button type="button" class="btn btn-ghost btn-sm" data-arb-sel="2:${s}">CH2</button>
          <button type="button" class="icon-btn icon-btn-sm" data-arb-del="${s}" title="删除" aria-label="删除存储槽 ${s}">
            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>` : ''}
      </div>`).join('') + (cat.free !== null && cat.free !== undefined ? `<p class="hint" style="margin:6px 0 0">剩余空槽 ${cat.free} 个。</p>` : '');
  }

  function renderInfo() {
    const el = q('[data-arb-info]');
    if (!A.src) return;
    const n = Math.min(+A.cfg.points, A.src.count);
    el.textContent = `${A.src.source ? A.src.source + ' · ' : ''}原始 ${A.src.count} 点 → 下载 ${+A.cfg.points} 点`
      + `（${A.src.count === +A.cfg.points ? '不需重采样' : '线性重采样'}）· 范围 ${L.fmtSI(A.src.min, '', 4).trim()} ~ ${L.fmtSI(A.src.max, '', 4).trim()}`
      + (A.src.note ? ` · ${A.src.note}` : '');
    void n;
  }

  function resample(samples, n) {
    const m = samples.length, out = [];
    for (let k = 0; k < n; k++) {
      const pos = k * m / n, i = Math.floor(pos), f = pos - i;
      const a = samples[i], b = i + 1 < m ? samples[i + 1] : samples[m - 1];
      out.push(a + (b - a) * f);
    }
    return out;
  }

  function draw() {
    if (!A.host || !A.host.visible()) return;
    const cv = q('[data-arb-canvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = L.cssVar('--grid');
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let i = 1; i < 8; i++) { const x = Math.round(i * w / 8) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, h); }
    for (let j = 1; j < 4; j++) { const y = Math.round(j * h / 4) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y); }
    ctx.stroke();
    if (A.live && A.cfg.source === 'sines') {
      drawTrace(ctx, w, h, A.live, `${A.cfg.points} 点 · 一个周期（实时预览）`);
      return;
    }
    if (!A.src || !A.src.samples.length) {
      ctx.fillStyle = L.cssVar('--muted'); ctx.textAlign = 'center'; ctx.font = '12px system-ui, sans-serif';
      ctx.fillText('波形预览', w / 2, h / 2 + 4); ctx.textAlign = 'left';
      return;
    }
    const data = resample(A.src.samples, Math.min(+A.cfg.points, 4096));
    drawTrace(ctx, w, h, data, `${data.length} 点 · 一个周期`);
  }

  function drawTrace(ctx, w, h, data, label) {
    const lo = Math.min(...data), hi = Math.max(...data), span = (hi - lo) || 1;
    ctx.strokeStyle = +A.cfg.ch === 2 ? '#36b6e8' : '#f2c522';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    const step = Math.max(1, Math.floor(data.length / (w * 2)));
    for (let i = 0; i < data.length; i += step) {
      const x = i / data.length * w, y = 8 + (1 - (data[i] - lo) / span) * (h - 16);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    ctx.fillStyle = L.cssVar('--muted');
    ctx.font = `11px ${L.cssVar('--mono')}`;
    ctx.fillText(label, 8, 14);
  }

  async function refreshInfo() {
    try {
      A.info = await L.api('/api/awg/arb', { timeout: 20000 });
      renderSrc(); renderTarget(); renderSlots();
      if (A.host.redrawChannels) A.host.redrawChannels();     // 通道卡片预览改画实际下载的任意波
    } catch (_) { /* ignore */ }
  }

  function setSource(r) {
    A.src = { samples: r.samples, count: r.count, min: r.min, max: r.max, note: r.note || '', source: r.source || '' };
    if (r.freq && isFinite(r.freq)) A.cfg.freq = L.fmtSI(r.freq, '', 6).trim();
    if (r.amp && isFinite(r.amp)) A.cfg.amp = (+r.amp).toPrecision(4);
    if (r.offset !== undefined && isFinite(r.offset)) A.cfg.offset = (+r.offset).toPrecision(4);
    save(); renderTarget(); renderInfo(); draw();
  }

  async function make(btn) {
    const c = A.cfg;
    let r;
    if (c.source === 'sines') { if (window.AwgSines) await L.busy(btn, () => window.AwgSines.generate()); return; }
    if (c.source === 'preset') r = await L.run(btn, () => L.post('/api/awg/arb/generate', { preset: c.preset, points: 4096 }));
    else if (c.source === 'formula') r = await L.run(btn, () => L.post('/api/awg/arb/generate', { formula: c.formula, points: 4096 }));
    else if (c.source === 'scope') r = await L.run(btn, () => L.post('/api/awg/arb/from_scope', { channel: +c.scopeCh, points: 4096 }, { timeout: 30000 }));
    else if (c.source === 'logic') r = await L.run(btn, () => L.post('/api/awg/arb/from_logic', { channel: +c.logicCh, points: 4096 }));
    if (r) {
      if (c.source === 'preset' || c.source === 'formula') { r.source = c.source === 'preset' ? '内置波形' : '公式'; }
      setSource(r);
    }
  }

  async function uploadFile(file) {
    const fd = new FormData();
    fd.append('file', file);
    try {
      const r = await L.api('/api/awg/arb/parse', { method: 'POST', body: fd, timeout: 60000 });
      r.source = file.name;
      setSource(r);
      L.toast(`已读取 ${file.name}：${r.count} 点`, 'ok');
    } catch (e) { L.toast(e.message, 'error'); }
  }

  async function upload(btn) {
    if (!A.src) { L.toast('请先生成或导入波形', 'error'); return; }
    const c = A.cfg;
    const num = (v, name) => { const x = L.parseSI(v); if (!isFinite(x)) throw new Error(`${name}不是有效数字`); return x; };
    let body;
    try {
      body = { ch: +c.ch, samples: A.src.samples, points: +c.points, freq: num(c.freq, '频率'), amp: num(c.amp, '幅度'),
        offset: num(c.offset, '偏置'), slot: c.slot || null, output: !!c.output };
    } catch (e) { L.toast(e.message, 'error'); return; }
    const r = await L.run(btn, () => L.post('/api/awg/arb/upload', body, { timeout: 90000 }),
      `已下载到 CH${c.ch}${c.slot ? `，并保存到存储槽 ${c.slot}` : ''}`);
    if (r) {
      if (A.host.onSettings) A.host.onSettings(r.settings);
      refreshInfo();
    }
  }

  function bind() {
    const box = q('[data-arb-card]');
    box.addEventListener('click', async (e) => {
      const sb = e.target.closest('[data-arb-src] button');
      if (sb) { A.cfg.source = sb.dataset.v; save(); renderSrc(); return; }
      const cb = e.target.closest('[data-arb-ch] button');
      if (cb) { A.cfg.ch = +cb.dataset.v; save(); renderTarget(); renderInfo(); draw(); return; }
      const sel = e.target.closest('[data-arb-sel]');
      if (sel) {
        const [ch, name] = sel.dataset.arbSel.split(':');
        const r = await L.run(sel, () => L.post('/api/awg/arb/select', { ch: +ch, name }), `CH${ch} 已调用存储槽 ${name}`);
        if (r && A.host.onSettings) A.host.onSettings(r.settings);
        return;
      }
      const del = e.target.closest('[data-arb-del]');
      if (del) {
        if (!(await L.confirm(`删除信号源存储槽 ${del.dataset.arbDel} 里的任意波？`, { ok: '删除' }))) return;
        if (await L.run(del, () => L.post('/api/awg/arb/delete', { name: del.dataset.arbDel }), '已删除')) refreshInfo();
        return;
      }
      const b = e.target.closest('[data-arb]');
      if (!b) return;
      if (b.dataset.arb === 'make') make(b);
      else if (b.dataset.arb === 'upload') upload(b);
      else if (b.dataset.arb === 'catalog') L.busy(b, refreshInfo);
      else if (b.dataset.arb === 'to-formula') {
        const p = ((A.info && A.info.presets) || []).find((x) => x.key === A.cfg.preset);
        if (p) { A.cfg.formula = p.formula; A.cfg.source = 'formula'; save(); renderSrc(); make(null); }
      }
    });
    box.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.arbFile !== undefined && t.files && t.files[0]) { uploadFile(t.files[0]); return; }
      if (t.dataset.arbS === 'example') { if (t.value) { A.cfg.formula = t.value; save(); renderSrc(); } return; }
      if (t.dataset.arbS) {
        A.cfg[t.dataset.arbS] = t.value; save();
        if (t.dataset.arbS === 'preset') {
          const p = ((A.info && A.info.presets) || []).find((x) => x.key === t.value);
          const code = q('[data-arb-pformula]');
          if (code) code.textContent = p ? p.formula : '';
          make(null);
        }
        return;
      }
      if (t.dataset.arbC) {
        A.cfg[t.dataset.arbC] = t.type === 'checkbox' ? t.checked : t.value;
        save(); renderInfo(); draw();
        if (t.dataset.arbC === 'amp' && window.AwgSines) window.AwgSines.ampChanged();
      }
    });
    box.addEventListener('input', (e) => {
      const t = e.target;
      if (t.dataset.arbS === 'formula') { A.cfg.formula = t.value; save(); }
      else if (t.dataset.arbC && t.type === 'text') {
        A.cfg[t.dataset.arbC] = t.value; save();
        if (t.dataset.arbC === 'amp' && window.AwgSines) window.AwgSines.ampChanged();
      }
    });
    box.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing && e.target.dataset.arbS === 'formula') { e.preventDefault(); make(q('[data-arb="make"]')); }
    });
  }

  function init(host) {
    A.host = host;
    q('[data-arb-card]').innerHTML = template();
    renderSrc(); renderTarget();
    bind();
    if (window.Knob) {
      window.Knob.attach(q('.arb-target'), '[data-arb-c="freq"], [data-arb-c="amp"], [data-arb-c="offset"]', {
        config: (inp) => ({ freq: { min: 1e-6, max: 5e6 }, amp: { min: 0.001, max: 20 }, offset: { min: -10, max: 10 } })[inp.dataset.arbC],
      });
    }
    new ResizeObserver(() => draw()).observe(q('.arb-preview'));
    L.on('theme', draw);
    refreshInfo().then(() => { if (!A.src && (A.cfg.source === 'preset' || A.cfg.source === 'formula')) make(null); });
    L.on('theme', () => window.AwgSines && window.AwgSines.redraw());
  }

  // 给信号源通道卡片的波形预览用：返回该通道最近一次下载的任意波（-1~1）
  function currentPreview(ch) {
    const cur = A.info && A.info.current && (A.info.current[ch] || A.info.current[String(ch)]);
    return cur && cur.preview && cur.preview.length ? cur.preview : null;
  }

  window.AwgArb = { init, draw, refresh: refreshInfo, currentPreview };
})();
