/* 电源页：可编程输出（步进列表 / 斜坡 / 阶梯 / 波形），由软件按时间表写入设定值 */
(() => {
  'use strict';
  const L = window.Lab;
  const DEFAULT = {
    kind: 'steps', interval: '0.2', repeat: '1', output_on: true, end_action: 'off', abort_on_protect: true,
    steps: [{ v: '5', i: '1', duration: '5', ramp: false }, { v: '12', i: '', duration: '5', ramp: true }, { v: '3.3', i: '', duration: '5', ramp: false }],
    ramp: { v_start: '0', v_end: '12', duration: '10', hold: '0', i: '' },
    stair: { v_start: '1', v_end: '10', v_step: '1', dwell: '2', both_ways: false, i: '' },
    wave: { shape: 'sine', center: '6', amplitude: '3', period: '10', duration: '30', i: '' },
  };
  const P = {
    host: null, cfg: load(), preview: null, state: null, saved: [], timer: 0, pollTimer: 0, raf: 0, hover: null,
  };
  const q = (sel) => P.host.el.querySelector(sel);

  function load() {
    try {
      const c = JSON.parse(localStorage.getItem('psu-program') || 'null');
      if (c && c.kind) return { ...JSON.parse(JSON.stringify(DEFAULT)), ...c };
    } catch (_) { /* ignore */ }
    return JSON.parse(JSON.stringify(DEFAULT));
  }
  function save() { try { localStorage.setItem('psu-program', JSON.stringify(P.cfg)); } catch (_) { /* ignore */ } }

  // ------------------------------------------------------------------
  function template() {
    return `
      <div class="card-head"><h2>可编程输出</h2>
        <div class="head-tools">
          <div class="seg" data-pg-kind>
            <button type="button" data-v="steps">步进列表</button><button type="button" data-v="ramp">斜坡</button>
            <button type="button" data-v="stair">阶梯</button><button type="button" data-v="wave">波形</button>
          </div>
        </div></div>
      <div class="pg-grid">
        <div class="pg-form" data-pg-form></div>
        <div class="pg-common">
          <div class="form-row wide"><label>写入间隔</label><input type="text" data-pg-c="interval" placeholder="秒，≥ 0.1"></div>
          <div class="form-row wide"><label>循环次数</label><input type="text" data-pg-c="repeat" placeholder="0 表示一直循环"></div>
          <div class="form-row wide"><label>结束后</label><select data-pg-c="end_action"><option value="off">关闭输出</option><option value="hold">保持最后设定</option></select></div>
          <label class="switch-row"><input type="checkbox" class="switch" data-pg-c="output_on"> 开始时打开输出</label>
          <label class="switch-row"><input type="checkbox" class="switch" data-pg-c="abort_on_protect"> 电源进入保护时立即停止</label>
        </div>
      </div>
      <div class="pg-chart"><canvas data-pg-canvas></canvas><div class="jt-tip hidden" data-pg-tip></div></div>
      <div class="pg-info" data-pg-info>—</div>
      <div class="jt-run" data-pg-run>
        <span class="jt-msg" data-pg-msg>未运行</span><span class="mono" data-pg-count></span>
        <div class="progress"><span data-pg-bar style="width:0%"></span></div>
      </div>
      <div class="btn-row pg-actions">
        <button type="button" class="btn btn-primary" data-pg="start">开始</button>
        <button type="button" class="btn hidden" data-pg="stop">停止</button>
        <button type="button" class="btn btn-danger hidden" data-pg="stopoff">停止并关闭输出</button>
        <span class="flex-spacer"></span>
        <select data-pg-saved style="width:auto;min-width:120px"><option value="">已保存的程序…</option></select>
        <button type="button" class="btn btn-ghost btn-sm" data-pg="load">加载</button>
        <button type="button" class="btn btn-ghost btn-sm" data-pg="del">删除</button>
        <input type="text" data-pg-name placeholder="程序名称" style="width:130px">
        <button type="button" class="btn btn-ghost btn-sm" data-pg="save">保存</button>
      </div>
      <p class="hint">由软件按时间表写入设定电压 / 限流（电源本身没有序列功能）。串口每秒约能写 5–10 次，波形周期请不要短于写入间隔的 4 倍。
        运行期间电源处于占用状态，其它页面不能修改设定；任何时候都可以点输出按钮关闭输出，程序随即停止。</p>`;
  }

  const num = (k, label, ph) => `<div class="form-row wide"><label>${label}</label><input type="text" data-pg-f="${k}" placeholder="${ph || ''}"></div>`;

  function renderForm() {
    const k = P.cfg.kind;
    P.host.el.querySelectorAll('[data-pg-kind] button').forEach((b) => b.classList.toggle('active', b.dataset.v === k));
    const box = q('[data-pg-form]');
    if (k === 'steps') {
      box.innerHTML = `
        <div class="jt-table pg-steps"><table><thead><tr><th>#</th><th>电压 V</th><th>限流 A</th><th>时长 s</th><th title="从上一步线性渐变到本步">渐变</th><th></th></tr></thead>
        <tbody>${P.cfg.steps.map((s, n) => `<tr>
          <td>${n + 1}</td>
          <td><input type="text" data-pg-s="${n}:v" value="${L.esc(s.v)}"></td>
          <td><input type="text" data-pg-s="${n}:i" value="${L.esc(s.i)}" placeholder="不变"></td>
          <td><input type="text" data-pg-s="${n}:duration" value="${L.esc(s.duration)}"></td>
          <td><input type="checkbox" data-pg-s="${n}:ramp" ${s.ramp ? 'checked' : ''} ${n === 0 ? 'disabled' : ''}></td>
          <td><button type="button" class="icon-btn icon-btn-sm" data-pg-del="${n}" title="删除这一步" aria-label="删除这一步">
            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></td></tr>`).join('')}
        </tbody></table></div>
        <div class="btn-row" style="margin-top:8px">
          <button type="button" class="btn btn-sm" data-pg="addstep">＋ 添加一步</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pg="paste">从表格粘贴…</button>
        </div>`;
    } else if (k === 'ramp') {
      box.innerHTML = num('v_start', '起始电压', 'V') + num('v_end', '终止电压', 'V') + num('duration', '斜坡时长', '秒')
        + num('hold', '终点停留', '秒') + num('i', '限流', 'A，留空不变');
    } else if (k === 'stair') {
      box.innerHTML = num('v_start', '起始电压', 'V') + num('v_end', '终止电压', 'V') + num('v_step', '步长', 'V')
        + num('dwell', '每级停留', '秒') + num('i', '限流', 'A，留空不变')
        + '<label class="switch-row"><input type="checkbox" class="switch" data-pg-f="both_ways"> 往返（到终点后再逐级回到起点）</label>';
    } else {
      box.innerHTML = `<div class="form-row wide"><label>形状</label><select data-pg-f="shape">
          <option value="sine">正弦</option><option value="triangle">三角</option><option value="square">方波</option><option value="saw">锯齿</option></select></div>`
        + num('center', '中心电压', 'V') + num('amplitude', '幅度', 'V（峰值）') + num('period', '周期', '秒')
        + num('duration', '总时长', '秒') + num('i', '限流', 'A，留空不变');
    }
    const f = P.cfg[k];
    if (k !== 'steps') {
      box.querySelectorAll('[data-pg-f]').forEach((el) => {
        const v = f[el.dataset.pgF];
        if (el.type === 'checkbox') el.checked = !!v; else el.value = v ?? '';
      });
    }
    P.host.el.querySelectorAll('[data-pg-c]').forEach((el) => {
      const v = P.cfg[el.dataset.pgC];
      if (el.type === 'checkbox') el.checked = !!v; else el.value = v ?? '';
    });
    schedulePreview();
  }

  function program() {
    const c = P.cfg;
    const n = (v) => (v === '' || v === null || v === undefined ? '' : (isFinite(L.parseSI(v)) ? L.parseSI(v) : v));
    const prog = { kind: c.kind, interval: n(c.interval), repeat: n(c.repeat), output_on: !!c.output_on,
      end_action: c.end_action, abort_on_protect: !!c.abort_on_protect };
    if (c.kind === 'steps') prog.steps = c.steps.map((s) => ({ v: n(s.v), i: n(s.i), duration: n(s.duration), ramp: !!s.ramp }));
    else {
      for (const [k, v] of Object.entries(c[c.kind])) prog[k] = typeof v === 'boolean' || k === 'shape' ? v : n(v);
    }
    return prog;
  }

  function schedulePreview() {
    clearTimeout(P.timer);
    P.timer = setTimeout(async () => {
      try {
        const d = await L.post('/api/psu/program/preview', { program: program() });
        P.preview = d;
        P.error = '';
      } catch (e) {
        P.preview = null;
        P.error = e.message;
      }
      renderInfo();
      draw();
    }, 250);
  }

  function fmtDur(s) {
    if (!isFinite(s)) return '—';
    if (s < 60) return `${+s.toFixed(2)} 秒`;
    const m = Math.floor(s / 60), r = Math.round(s % 60);
    return m < 60 ? `${m} 分 ${r} 秒` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
  }

  function renderInfo() {
    const el = q('[data-pg-info]');
    if (P.error) { el.innerHTML = `<span class="warn-text">${L.esc(P.error)}</span>`; return; }
    if (!P.preview) { el.textContent = '—'; return; }
    const rep = parseInt(P.cfg.repeat, 10);
    el.textContent = `每轮 ${fmtDur(P.preview.duration)}，${P.preview.count} 个设定点，写入间隔 ${P.preview.interval} 秒`
      + (rep === 0 ? '，一直循环' : rep > 1 ? `，共 ${rep} 轮（${fmtDur(P.preview.duration * rep)}）` : '');
  }

  function renderState() {
    const st = P.state;
    const running = !!(st && st.running);
    q('[data-pg="start"]').classList.toggle('hidden', running);
    q('[data-pg="stop"]').classList.toggle('hidden', !running);
    q('[data-pg="stopoff"]').classList.toggle('hidden', !running);
    P.host.el.querySelectorAll('[data-pg-form] input, [data-pg-form] select, [data-pg-form] button, .pg-common input, .pg-common select, [data-pg-kind] button')
      .forEach((el) => { el.disabled = running || (el.dataset.pgS && el.dataset.pgS.endsWith(':ramp') && el.dataset.pgS.startsWith('0:')); });
    q('[data-pg="start"]').disabled = !P.host.online() || (!!P.host.busy() && !running);
    if (!st) return;
    q('[data-pg-msg]').textContent = st.message || '';
    const per = st.duration || 0;
    let frac = 0;
    if (running && per) frac = st.loops ? Math.min(1, st.elapsed / (per * st.loops)) : (st.elapsed % per) / per;
    else if (!running && st.finished_at) frac = 1;
    q('[data-pg-bar]').style.width = `${Math.round(frac * 100)}%`;
    q('[data-pg-count]').textContent = running ? `${fmtDur(st.elapsed)}${st.loops ? ' / ' + fmtDur(per * st.loops) : ''}` : '';
  }

  async function refresh() {
    try {
      const d = await L.api('/api/psu/program');
      P.state = d.state;
      P.saved = d.saved || [];
      const sel = q('[data-pg-saved]');
      const cur = sel.value;
      sel.innerHTML = '<option value="">已保存的程序…</option>' + P.saved.map((p) => `<option value="${L.esc(p.name)}">${L.esc(p.name)}</option>`).join('');
      sel.value = cur;
      renderState();
      draw();
    } catch (_) { /* ignore */ }
  }

  function startPolling() {
    clearInterval(P.pollTimer);
    P.pollTimer = setInterval(() => {
      if (!P.host.visible() || document.hidden) return;
      if (P.state && P.state.running) refresh();
    }, 1000);
  }

  // ------------------------------------------------------------------
  // 曲线：计划（虚线）与运行中的实际输出电压
  // ------------------------------------------------------------------
  function draw() {
    if (!P.host || !P.host.visible()) return;
    const cv = q('[data-pg-canvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const running = P.state && P.state.running && P.state.plan;
    const plan = running ? P.state.plan : P.preview;
    const pad = { l: 44, r: 12, t: 10, b: 22 };
    const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
    ctx.font = `11px ${L.cssVar('--mono')}`;
    if (!plan || !plan.points || !plan.points.length) {
      ctx.fillStyle = L.cssVar('--muted');
      ctx.textAlign = 'center';
      ctx.fillText(P.error ? '程序参数有误' : '设置程序后在这里预览电压曲线', w / 2, h / 2);
      ctx.textAlign = 'left';
      return;
    }
    const dur = Math.max(plan.duration || 0, plan.points[plan.points.length - 1][0] + 1e-6);
    let vmax = Math.max(...plan.points.map((p) => p[1]), 0.1);
    const actual = running ? (P.state.actual || []) : [];
    const loopT = running ? (P.state.elapsed % dur) : null;
    const curLoopStart = running ? P.state.elapsed - loopT : 0;
    const act = actual.filter((a) => a[0] >= curLoopStart && a[2] !== null).map((a) => [a[0] - curLoopStart, a[2]]);
    for (const a of act) vmax = Math.max(vmax, a[1]);
    vmax *= 1.1;
    const X = (t) => pad.l + t / dur * pw;
    const Y = (v) => pad.t + (1 - v / vmax) * ph;
    // 网格与刻度
    ctx.strokeStyle = L.cssVar('--grid');
    ctx.fillStyle = L.cssVar('--muted');
    ctx.beginPath();
    for (let j = 0; j <= 4; j++) {
      const v = vmax * j / 4, y = Math.round(Y(v)) + 0.5;
      ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + pw, y);
      ctx.textAlign = 'right'; ctx.fillText(v.toFixed(v < 10 ? 1 : 0), pad.l - 6, y + 4);
    }
    for (let i = 0; i <= 6; i++) {
      const t = dur * i / 6, x = Math.round(X(t)) + 0.5;
      ctx.moveTo(x, pad.t); ctx.lineTo(x, pad.t + ph);
      ctx.textAlign = 'center'; ctx.fillText(t < 10 ? t.toFixed(1) + 's' : Math.round(t) + 's', x, pad.t + ph + 15);
    }
    ctx.stroke();
    ctx.textAlign = 'left';
    // 计划（阶梯保持到下一点）
    ctx.strokeStyle = L.cssVar('--accent');
    ctx.lineWidth = 1.6;
    ctx.setLineDash(running ? [5, 4] : []);
    ctx.beginPath();
    plan.points.forEach((p, k) => {
      const x = X(p[0]), y = Y(p[1]);
      if (k === 0) ctx.moveTo(x, y); else { ctx.lineTo(x, Y(plan.points[k - 1][1])); ctx.lineTo(x, y); }
    });
    ctx.lineTo(X(dur), Y(plan.points[plan.points.length - 1][1]));
    ctx.stroke();
    ctx.setLineDash([]);
    // 实际输出电压
    if (act.length) {
      ctx.strokeStyle = '#f2c522';
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      act.forEach((a, k) => { const x = X(a[0]), y = Y(a[1]); if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
      ctx.stroke();
    }
    if (running) {
      const x = X(loopT);
      ctx.strokeStyle = L.cssVar('--accent-current');
      ctx.beginPath(); ctx.moveTo(x + 0.5, pad.t); ctx.lineTo(x + 0.5, pad.t + ph); ctx.stroke();
    }
    ctx.fillStyle = L.cssVar('--ink-2');
    ctx.fillText(running ? '— 实际输出电压　- - 计划设定' : '计划设定电压（V）', pad.l + 6, pad.t + 12);
    // 悬停读数
    const tip = q('[data-pg-tip]');
    if (P.hover && P.hover.x >= pad.l && P.hover.x <= pad.l + pw) {
      const t = (P.hover.x - pad.l) / pw * dur;
      let v = plan.points[0][1];
      for (const p of plan.points) { if (p[0] <= t) v = p[1]; else break; }
      tip.innerHTML = `${t.toFixed(2)} s：设定 ${v.toFixed(3)} V`;
      tip.classList.remove('hidden');
      tip.style.left = `${Math.min(w - tip.offsetWidth - 6, P.hover.x + 12)}px`;
      tip.style.top = `${pad.t + 6}px`;
    } else tip.classList.add('hidden');
  }

  // ------------------------------------------------------------------
  function onInput(e) {
    const t = e.target;
    if (t.dataset.pgF) {
      P.cfg[P.cfg.kind][t.dataset.pgF] = t.type === 'checkbox' ? t.checked : t.value;
    } else if (t.dataset.pgC) {
      P.cfg[t.dataset.pgC] = t.type === 'checkbox' ? t.checked : t.value;
    } else if (t.dataset.pgS) {
      const [n, k] = t.dataset.pgS.split(':');
      P.cfg.steps[parseInt(n, 10)][k] = t.type === 'checkbox' ? t.checked : t.value;
    } else return;
    save();
    schedulePreview();
  }

  async function onClick(e) {
    const kb = e.target.closest('[data-pg-kind] button');
    if (kb) { P.cfg.kind = kb.dataset.v; save(); renderForm(); return; }
    const del = e.target.closest('[data-pg-del]');
    if (del) {
      P.cfg.steps.splice(parseInt(del.dataset.pgDel, 10), 1);
      if (!P.cfg.steps.length) P.cfg.steps.push({ v: '5', i: '', duration: '5', ramp: false });
      save(); renderForm(); return;
    }
    const b = e.target.closest('[data-pg]');
    if (!b) return;
    switch (b.dataset.pg) {
      case 'addstep': {
        const last = P.cfg.steps[P.cfg.steps.length - 1] || { v: '5', duration: '5' };
        P.cfg.steps.push({ v: last.v, i: '', duration: last.duration, ramp: false });
        save(); renderForm(); break;
      }
      case 'paste': {
        const text = window.prompt('每行一步：电压, 限流（可空）, 时长秒[, 渐变 1/0]\n可直接从表格软件复制粘贴（逗号或制表符分隔）', '');
        if (!text) break;
        const rows = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean).map((l) => l.split(/[,\t;，]/).map((x) => x.trim()));
        const steps = rows.filter((r) => r.length >= 2 && isFinite(parseFloat(r[0]))).map((r) => (
          r.length === 2 ? { v: r[0], i: '', duration: r[1], ramp: false } : { v: r[0], i: r[1] || '', duration: r[2], ramp: r[3] === '1' }));
        if (!steps.length) { L.toast('没有识别到有效的行', 'error'); break; }
        P.cfg.steps = steps;
        save(); renderForm();
        L.toast(`已导入 ${steps.length} 步`, 'ok');
        break;
      }
      case 'start': {
        if (P.cfg.output_on && !(await L.confirm('将按程序改变电源输出电压并打开输出，确认被测电路可以承受程序中的最高电压？', { title: '开始可编程输出', ok: '开始' }))) break;
        const r = await L.run(b, () => L.post('/api/psu/program/start', { program: program(), name: q('[data-pg-name]').value.trim() }), '程序已开始');
        if (r) { P.state = r.state; renderState(); refresh(); }
        break;
      }
      case 'stop': await L.run(b, () => L.post('/api/psu/program/stop', {}), '程序已停止'); refresh(); break;
      case 'stopoff': await L.run(b, () => L.post('/api/psu/program/stop', { output_off: true }), '程序已停止，输出已关闭'); refresh(); break;
      case 'save': {
        const name = q('[data-pg-name]').value.trim();
        if (!name) { L.toast('请填写程序名称', 'error'); break; }
        const r = await L.run(b, () => L.post('/api/psu/program/save', { name, program: P.cfg }), `已保存「${name}」`);
        if (r) refresh();
        break;
      }
      case 'load': {
        const name = q('[data-pg-saved]').value;
        if (!name) { L.toast('请先选择一个已保存的程序', 'error'); break; }
        const r = await L.run(b, () => L.api(`/api/psu/program/load?name=${encodeURIComponent(name)}`));
        if (r) {
          P.cfg = { ...JSON.parse(JSON.stringify(DEFAULT)), ...r.program };
          q('[data-pg-name]').value = name;
          save(); renderForm();
          L.toast(`已加载「${name}」`, 'ok');
        }
        break;
      }
      case 'del': {
        const name = q('[data-pg-saved]').value;
        if (!name || !(await L.confirm(`删除程序「${name}」？`, { ok: '删除' }))) break;
        if (await L.run(b, () => L.post('/api/psu/program/delete', { name }), '已删除')) refresh();
        break;
      }
      default: break;
    }
  }

  function init(host) {
    P.host = host;
    const box = q('[data-pg-card]');
    box.innerHTML = template();
    box.addEventListener('input', onInput);
    box.addEventListener('change', onInput);
    box.addEventListener('click', onClick);
    const cv = q('[data-pg-canvas]');
    cv.addEventListener('mousemove', (e) => {
      const r = cv.getBoundingClientRect();
      P.hover = { x: e.clientX - r.left };
      if (!P.raf) P.raf = requestAnimationFrame(() => { P.raf = 0; draw(); });
    });
    cv.addEventListener('mouseleave', () => { P.hover = null; draw(); });
    new ResizeObserver(() => draw()).observe(q('.pg-chart'));
    L.on('theme', draw);
    renderForm();
    refresh();
    startPolling();
  }

  function onEvent(ev, data) {
    if (!P.host) return;
    if (ev === 'psu_program') {
      const wasRunning = P.state && P.state.running;
      P.state = { ...(P.state || {}), ...data };
      renderState();
      if (wasRunning && !data.running) { L.toast(`可编程输出：${data.message}`, data.message === '完成' ? 'ok' : 'info'); refresh(); }
      if (!P.raf) P.raf = requestAnimationFrame(() => { P.raf = 0; draw(); });
    } else if (ev === 'device' || ev === 'devices') {
      renderState();
    }
  }

  window.PsuProgram = { init, onEvent, draw, refresh };
})();
