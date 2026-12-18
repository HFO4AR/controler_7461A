/* 联合测量页：波特图 / 参数扫描 / 同步记录 / 晶体管特性 */
(() => {
  'use strict';
  const L = window.Lab;
  const SERIES_COLORS = ['#3987e5', '#d95926', '#0ca30c', '#c349c9', '#e0a400', '#17a3a3', '#d03b3b', '#7d6cf0'];
  const DEFAULT_FORM = {
    type: 'bode',
    bode: { awg_ch: 1, amplitude: '1', offset: '0', start: '100', stop: '100k', points: 30, spacing: 'log',
      in_ch: 1, out_ch: 2, settle: '0.15', cycles: 4, auto_vscale: true, output_off: true, dmm: false },
    sweep: { awg_ch: 1, param: 'freq', start: '100', stop: '10k', points: 20, spacing: 'log', settle: '0.3',
      enable_output: true, output_off: false, probes: [{ type: 'scope', ch: 1, item: 'pkpk', mode: 'soft' }, { type: 'dmm', count: 3 }] },
    monitor: { interval: '1', count: 60, probes: [{ type: 'dmm', count: 3 }, { type: 'scope', ch: 1, item: 'freq', mode: 'soft' }] },
    transistor: { dut: 'npn', test: 'output', base_src: 'awg1', coll_src: 'psu', rb: '10k', re: '10', rc: '0',
      vb_src: 'scope', ch_base: 1, ch_coll: 2, ch_emit: 3, ic_src: 'scope_shunt',
      v_start: '0', v_stop: '10', v_points: 21, s_start: '10u', s_stop: '50u', s_count: 5, s_start_v: '2.5', s_stop_v: '4',
      v_fixed: '5', x_start: '1u', x_stop: '500u', x_points: 21, x_start_v: '1', x_stop_v: '4', spacing: 'log',
      i_max: '0.1', p_max: '0.5', settle: '0.4', id_th: '1m', vf_max: '2', output_off: true },
  };
  const S = {
    el: null, meta: null, visible: false, form: loadForm(), state: null, points: [], view: null,
    files: [], hidden: {}, hover: null, table: false, raf: 0, axis: null, ylog: null,
  };
  const q = (sel) => S.el.querySelector(sel);
  const qa = (sel) => S.el.querySelectorAll(sel);

  function loadForm() {
    try {
      const f = JSON.parse(localStorage.getItem('joint-form') || 'null');
      if (f && f.bode && f.sweep && f.monitor) {
        f.transistor = { ...JSON.parse(JSON.stringify(DEFAULT_FORM.transistor)), ...(f.transistor || {}) };
        return f;
      }
    } catch (_) { /* ignore */ }
    return JSON.parse(JSON.stringify(DEFAULT_FORM));
  }
  function saveForm() { try { localStorage.setItem('joint-form', JSON.stringify(S.form)); } catch (_) { /* ignore */ } }

  // ------------------------------------------------------------------
  function template() {
    return `
    <div class="dev-page">
      <section class="card">
        <div class="card-head"><h2>参与仪器</h2><span class="hint-inline">任务运行期间会占用相关仪器</span></div>
        <div class="jt-ready" data-jt-ready></div>
      </section>
      <div class="dev-layout">
        <div class="dev-main">
          <section class="card">
            <div class="card-head">
              <h2 data-jt-title>结果</h2>
              <div class="head-tools">
                <button type="button" class="btn btn-ghost btn-sm hidden" data-jt="back">返回当前任务</button>
                <div class="seg"><button type="button" data-jt="chart" class="active">曲线</button><button type="button" data-jt="table">表格</button></div>
                <button type="button" class="btn btn-ghost btn-sm" data-jt="export">导出 CSV</button>
              </div>
            </div>
            <div class="jt-run" data-jt-run>
              <span class="jt-msg" data-jt-msg>尚未运行任务</span><span class="mono" data-jt-count></span>
              <div class="progress"><span data-jt-bar style="width:0%"></span></div>
            </div>
            <div class="jt-axes hidden" data-jt-axes></div>
            <div class="jt-legend" data-jt-legend></div>
            <div class="jt-chart-wrap" data-jt-chartwrap style="margin-top:10px"><canvas data-jt-canvas></canvas><div class="jt-tip hidden" data-jt-tip></div></div>
            <div class="jt-table hidden" data-jt-table style="margin-top:10px"></div>
            <div class="jt-summary hidden" data-jt-summary></div>
          </section>
          <section class="card">
            <div class="card-head"><h2>历史结果</h2><button type="button" class="icon-btn icon-btn-sm" data-jt="files" title="刷新" aria-label="刷新">
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg></button></div>
            <div class="jt-files" data-jt-files></div>
          </section>
        </div>
        <aside class="dev-side">
          <section class="card jt-form">
            <div class="card-head"><h2>任务</h2></div>
            <div class="seg seg-wide" data-jt-type>
              <button type="button" data-v="bode">波特图</button><button type="button" data-v="sweep">参数扫描</button><button type="button" data-v="monitor">同步记录</button><button type="button" data-v="transistor">晶体管</button>
            </div>
            <div data-jt-form></div>
            <div class="btn-row">
              <button type="button" class="btn btn-primary" data-jt="start">开始</button>
              <button type="button" class="btn btn-danger hidden" data-jt="stop">停止</button>
              <button type="button" class="btn btn-ghost btn-sm" data-jt="reset" title="恢复默认参数">默认</button>
            </div>
          </section>
          <section class="card">
            <div class="card-head"><h2>说明</h2></div>
            <div class="hint" data-jt-help style="margin:0"></div>
          </section>
        </aside>
      </div>
    </div>`;
  }

  const HELP = {
    bode: `信号源输出正弦，逐点改变频率；每点示波器单次触发，同一次采集读输入/输出两个通道，按已知频率做单频 DFT
      得到幅度比（dB）和相位差（°），因此噪声与谐波影响很小。时基按「显示周期数」自动设置，垂直档位自动避免削顶。
      <br>接线：信号源 CH → 被测电路输入，同时接示波器输入通道；被测电路输出接示波器输出通道。`,
    sweep: `信号源逐点修改一个参数，每点等待稳定时间后读取所有探针：万用表读数（平均若干个新样本）、示波器测量项
      （网页按波形计算，或读示波器自带测量）、逻辑分析仪通道频率/占空比。适合测传输特性、线性度、阈值等。`,
    monitor: `不改动任何仪器设置，按固定间隔同时读取所有探针，得到对齐的时间序列。适合长时间观察温漂、
      电源纹波与数字信号频率的关系等。`,
  };

  // ------------------------------------------------------------------
  function fieldNum(key, label, v, ph = '') {
    return `<div class="form-row"><label>${label}</label><input type="text" data-k="${key}" value="${L.esc(v)}" placeholder="${L.esc(ph)}"></div>`;
  }
  function fieldSel(key, label, v, opts) {
    return `<div class="form-row"><label>${label}</label><select data-k="${key}">${opts.map(([val, text]) => `<option value="${val}" ${String(val) === String(v) ? 'selected' : ''}>${L.esc(text)}</option>`).join('')}</select></div>`;
  }
  function fieldSwitch(key, label, v) {
    return `<label class="switch-row"><input type="checkbox" class="switch" data-k="${key}" ${v ? 'checked' : ''}> ${label}</label>`;
  }
  const CH4 = [[1, 'C1'], [2, 'C2'], [3, 'C3'], [4, 'C4']];
  const AWG2 = [[1, 'CH1'], [2, 'CH2']];
  const SPACING = [['log', '对数'], ['lin', '线性']];

  function renderForm() {
    const t = S.form.type;
    const f = S.form[t];
    qa('[data-jt-type] button').forEach((b) => b.classList.toggle('active', b.dataset.v === t));
    q('[data-jt-help]').innerHTML = t === 'transistor' ? wiringHelp(f) : HELP[t];
    let html = '';
    if (t === 'bode') {
      html = `
        <div class="jt-section">信号源</div>
        ${fieldSel('awg_ch', '输出通道', f.awg_ch, AWG2)}
        <div class="form-pair">${fieldNum('amplitude', '幅度 Vpp', f.amplitude)}${fieldNum('offset', '偏置 V', f.offset)}</div>
        <div class="jt-section">扫频</div>
        <div class="form-pair">${fieldNum('start', '起始 Hz', f.start, '100')}${fieldNum('stop', '终止 Hz', f.stop, '100k')}</div>
        <div class="form-pair">${fieldNum('points', '点数', f.points)}${fieldSel('spacing', '方式', f.spacing, SPACING)}</div>
        <div class="jt-section">示波器</div>
        <div class="form-pair">${fieldSel('in_ch', '输入通道', f.in_ch, CH4)}${fieldSel('out_ch', '输出通道', f.out_ch, CH4)}</div>
        <div class="form-pair">${fieldNum('settle', '稳定时间 s', f.settle)}${fieldNum('cycles', '显示周期数', f.cycles)}</div>
        ${fieldSwitch('auto_vscale', '自动垂直档位', f.auto_vscale)}
        ${fieldSwitch('output_off', '结束后关闭信号源输出', f.output_off)}
        ${fieldSwitch('dmm', '每点同时读万用表', f.dmm)}`;
    } else if (t === 'sweep') {
      const params = S.meta ? S.meta.sweep_params.map((p) => [p.key, `${p.label}（${p.unit}）`]) : [['freq', '频率']];
      html = `
        <div class="jt-section">扫描源（信号源）</div>
        <div class="form-pair">${fieldSel('awg_ch', '通道', f.awg_ch, AWG2)}${fieldSel('param', '参数', f.param, params)}</div>
        <div class="form-pair">${fieldNum('start', '起始', f.start)}${fieldNum('stop', '终止', f.stop)}</div>
        <div class="form-pair">${fieldNum('points', '点数', f.points)}${fieldSel('spacing', '方式', f.spacing, SPACING)}</div>
        ${fieldNum('settle', '稳定时间 s', f.settle)}
        ${fieldSwitch('enable_output', '开始前打开输出', f.enable_output)}
        ${fieldSwitch('output_off', '结束后关闭输出', f.output_off)}
        <div class="jt-section">测量探针</div>
        ${probesEditor(f.probes)}`;
    } else if (t === 'transistor') {
      html = transistorForm(f);
    } else {
      html = `
        <div class="form-pair">${fieldNum('interval', '间隔 s', f.interval)}${fieldNum('count', '次数', f.count)}</div>
        <div class="jt-section">测量探针</div>
        ${probesEditor(f.probes)}`;
    }
    q('[data-jt-form]').innerHTML = html;
    syncProbeAdd();
    renderReady();
  }

  // ------------------------------------------------------------------
  // 晶体管特性
  // ------------------------------------------------------------------
  const DUTS = [['npn', 'NPN 三极管'], ['pnp', 'PNP 三极管'], ['nmos', 'N 沟道 MOSFET'], ['pmos', 'P 沟道 MOSFET'], ['diode', '二极管 / PN 结']];
  const psuName = () => `电源 ${(L.device('psu') || {}).model || ''}`.trim();
  const SRC = [['awg1', '信号源 CH1'], ['awg2', '信号源 CH2'], ['psu', '电源']];
  const SRC_NAME = { awg1: '信号源 CH1', awg2: '信号源 CH2', psu: '电源' };
  const isMos = (f) => f.dut === 'nmos' || f.dut === 'pmos';
  const isP = (f) => f.dut === 'pnp' || f.dut === 'pmos';
  function names(f) {
    if (f.dut === 'diode') return { b: '阳极', c: '', e: '阴极', vb: 'Vf', io: 'If', ctl: '驱动源' };
    return isMos(f) ? { b: '栅极', c: '漏极', e: '源极', vb: 'Vgs', vo: 'Vds', io: 'Id', ctl: '栅极驱动' }
      : { b: '基极', c: '集电极', e: '发射极', vb: 'Vbe', vo: 'Vce', io: 'Ic', ctl: '基极驱动' };
  }

  function transistorForm(f) {
    const n = names(f);
    const mos = isMos(f), diode = f.dut === 'diode';
    const chOpts = (none) => [[0, none], ...CH4];
    let h = `
      <div class="jt-section">器件与测试</div>
      ${fieldSel('dut', '器件', f.dut, DUTS)}
      ${diode ? '' : fieldSel('test', '测试', f.test, [['output', `输出特性（${n.io}–${n.vo} 曲线族）`], ['transfer', mos ? '转移特性（Id–Vgs、gm、Vth）' : '转移特性（Ic–Vbe、hFE）']])}
      <div class="jt-section">接线</div>
      ${fieldSel('base_src', n.ctl, f.base_src, SRC)}
      ${diode ? '' : fieldSel('coll_src', `${n.c}电源`, f.coll_src, SRC)}
      <div class="form-pair">${fieldNum('rb', diode ? '串联电阻 Ω' : `${n.b}电阻 Rb Ω`, f.rb)}${fieldNum('re', `${n.e}取样 Re Ω`, f.re, '0 = 不用')}</div>
      ${diode ? '' : `<div class="form-pair">${fieldNum('rc', `${n.c}电阻 Rc Ω`, f.rc, '0')}<div></div></div>`}
      <div class="jt-section">测量</div>
      <div class="form-pair">${fieldSel('vb_src', `${n.b}电压`, f.vb_src, [['scope', '示波器'], ['dmm', '万用表']])}${f.vb_src === 'scope' ? fieldSel('ch_base', '通道', f.ch_base, chOpts(mos ? '不测（用设定值）' : '—')) : '<div></div>'}</div>
      <div class="form-pair">${diode ? '<div></div>' : fieldSel('ch_coll', `${n.c}电压`, f.ch_coll, chOpts('不测（按电源推算）'))}${fieldSel('ch_emit', `${n.e}取样电压`, f.ch_emit, chOpts('不测'))}</div>
      ${diode ? '' : fieldSel('ic_src', `${n.io} 来源`, f.ic_src, [['psu', '电源回读（分辨率 1 mA）'], ['dmm', '万用表电流档（串在' + n.c + '）'], ['scope_shunt', '取样电阻 Re · 示波器'], ['dmm_shunt', '取样电阻 Re · 万用表']])}
      <div class="jt-section">扫描</div>`;
    if (diode) {
      h += `<div class="form-pair">${fieldNum('x_start', '起始电流 A', f.x_start, '10u')}${fieldNum('x_stop', '终止电流 A', f.x_stop, '10m')}</div>
        <div class="form-pair">${fieldNum('x_points', '点数', f.x_points)}${fieldSel('spacing', '方式', f.spacing, SPACING)}</div>
        ${fieldNum('vf_max', '最大正向压降 V（定示波器档位）', f.vf_max, '2；LED 填 3.5')}`;
    } else if (f.test === 'output') {
      h += `<div class="form-pair">${fieldNum('v_start', `${n.c}电源起始 V`, f.v_start)}${fieldNum('v_stop', '终止 V', f.v_stop)}</div>
        ${fieldNum('v_points', '每条曲线点数', f.v_points)}
        <div class="form-pair">${mos ? fieldNum('s_start_v', '起始 Vgs V', f.s_start_v) : fieldNum('s_start', '起始 Ib A', f.s_start, '10u')}${mos ? fieldNum('s_stop_v', '终止 Vgs V', f.s_stop_v) : fieldNum('s_stop', '终止 Ib A', f.s_stop, '50u')}</div>
        ${fieldNum('s_count', '曲线条数', f.s_count)}`;
    } else {
      h += `${fieldNum('v_fixed', `固定 ${n.c}电源 V`, f.v_fixed)}
        <div class="form-pair">${mos ? fieldNum('x_start_v', '起始 Vgs V', f.x_start_v) : fieldNum('x_start', '起始 Ib A', f.x_start, '1u')}${mos ? fieldNum('x_stop_v', '终止 Vgs V', f.x_stop_v) : fieldNum('x_stop', '终止 Ib A', f.x_stop, '500u')}</div>
        <div class="form-pair">${fieldNum('x_points', '点数', f.x_points)}${fieldSel('spacing', '方式', f.spacing, SPACING)}</div>
        ${mos ? fieldNum('id_th', '阈值电流 A（求 Vth）', f.id_th, '1m') : ''}`;
    }
    h += `<div class="jt-section">安全</div>
      <div class="form-pair">${fieldNum('i_max', `最大${diode ? '电流' : n.io} A`, f.i_max)}${fieldNum('p_max', '最大功耗 W', f.p_max)}</div>
      ${fieldNum('settle', '每点稳定时间 s', f.settle)}
      ${fieldSwitch('output_off', '结束后关闭输出', f.output_off)}`;
    return h;
  }

  function transistorParams(f, num) {
    const mos = isMos(f);
    const p = { dut: f.dut, test: f.dut === 'diode' ? 'diode' : f.test, base_src: f.base_src, coll_src: f.coll_src,
      rb: num('rb', '电阻 Rb'), re: num('re', '取样电阻 Re'), rc: num('rc', '电阻 Rc'),
      vb_src: f.vb_src, ch_base: f.vb_src === 'scope' ? f.ch_base : 0, ch_coll: f.ch_coll, ch_emit: f.ch_emit, ic_src: f.ic_src,
      i_max: num('i_max', '最大电流'), p_max: num('p_max', '最大功耗'), settle: num('settle', '稳定时间'), output_off: f.output_off,
      spacing: f.spacing };
    if (f.dut === 'diode') Object.assign(p, { x_start: num('x_start', '起始电流'), x_stop: num('x_stop', '终止电流'), x_points: num('x_points', '点数'), vf_max: num('vf_max', '最大正向压降') });
    else if (f.test === 'output') {
      Object.assign(p, { v_start: num('v_start', '起始电压'), v_stop: num('v_stop', '终止电压'), v_points: num('v_points', '点数'), s_count: num('s_count', '曲线条数'),
        s_start: mos ? num('s_start_v', '起始 Vgs') : num('s_start', '起始 Ib'), s_stop: mos ? num('s_stop_v', '终止 Vgs') : num('s_stop', '终止 Ib') });
    } else {
      Object.assign(p, { v_fixed: num('v_fixed', '固定电压'), x_points: num('x_points', '点数'),
        x_start: mos ? num('x_start_v', '起始 Vgs') : num('x_start', '起始 Ib'), x_stop: mos ? num('x_stop_v', '终止 Vgs') : num('x_stop', '终止 Ib') });
      if (mos) p.id_th = num('id_th', '阈值电流');
    }
    return p;
  }

  function transistorDevices(f) {
    const d = [];
    const add = (s) => d.push(s === 'psu' ? 'psu' : 'awg');
    add(f.base_src);
    if (f.dut !== 'diode') {
      add(f.coll_src);
      if (f.ic_src === 'psu') d.push('psu');
    }
    if ((f.vb_src === 'scope' && +f.ch_base) || (f.dut !== 'diode' && +f.ch_coll) || +f.ch_emit) d.push('scope');
    if (f.vb_src === 'dmm' || (f.dut !== 'diode' && (f.ic_src === 'dmm' || f.ic_src === 'dmm_shunt'))) d.push('dmm');
    return d;
  }

  function wiringHelp(f) {
    const n = names(f);
    const p = isP(f), diode = f.dut === 'diode', mos = isMos(f);
    const re = L.parseSI(f.re) > 0, rc = L.parseSI(f.rc) > 0;
    const drive = SRC_NAME[f.base_src], coll = SRC_NAME[f.coll_src];
    const src = (name, s) => (s === 'psu' ? (p ? `${name}<b>反接</b>：正极接公共地，负极` : `${name}正极`) : `${name}输出${p ? '（软件输出负电压）' : ''}`);
    const lines = [];
    lines.push(`${src(drive, f.base_src)} → ${diode ? '串联电阻' : `Rb（${L.esc(f.rb)} Ω）`} → <b>${n.b}</b>${f.base_src === 'psu' && !p ? '，电源负极接公共地' : ''}`);
    if (!diode) lines.push(`${src(coll, f.coll_src)} → ${rc ? `Rc（${L.esc(f.rc)} Ω）→ ` : ''}${f.ic_src === 'dmm' ? '万用表电流档（A 端子）→ ' : ''}<b>${n.c}</b>${f.coll_src === 'psu' && !p ? '，电源负极接公共地' : ''}`);
    lines.push(`<b>${n.e}</b> → ${re ? `取样电阻 Re（${L.esc(f.re)} Ω）→ ` : ''}公共地`);
    const meas = [];
    if (f.vb_src === 'scope' && +f.ch_base) meas.push(`示波器 C${f.ch_base} → ${n.b}`);
    if (f.vb_src === 'dmm') meas.push(`万用表电压档 → ${n.b}（黑表笔接公共地）`);
    if (!diode && +f.ch_coll) meas.push(`C${f.ch_coll} → ${n.c}`);
    if (+f.ch_emit) meas.push(`C${f.ch_emit} → ${n.e}（Re 上端）`);
    if (!diode && f.ic_src === 'dmm_shunt') meas.push('万用表电压档 → Re 两端');
    if (meas.length) lines.push(meas.join('；') + '，探头地夹全部接公共地');
    let calc = diode ? `If = (驱动电压 − 阳极电压) ÷ (串联电阻 + 源内阻)`
      : mos ? `Vgs = 栅极电压 − 源极电压；Id 来自${{ psu: '电源回读', dmm: '万用表', scope_shunt: 'Re 电压 ÷ Re', dmm_shunt: 'Re 电压 ÷ Re' }[f.ic_src]}`
        : `Ib = (驱动电压 − 基极电压) ÷ (Rb + 源内阻)；Ic 来自${{ psu: '电源回读', dmm: '万用表', scope_shunt: 'Re 电压 ÷ Re − Ib', dmm_shunt: 'Re 电压 ÷ Re − Ib' }[f.ic_src]}`;
    calc += '。信号源内阻按 50 Ω、负载自动设为高阻。';
    const tips = [];
    if (!diode && f.ic_src === 'psu') tips.push('电源回读电流分辨率只有 1 mA，小功率管建议用取样电阻（如 10 Ω）或万用表测电流。');
    if (f.base_src.startsWith('awg') && !mos) tips.push('信号源最大 ±10 V，最大 Ib ≈ 9.3 V ÷ (Rb + 50 Ω)。');
    if (!diode && f.coll_src.startsWith('awg')) tips.push('信号源作集电极电源时最大 10 V、内阻 50 Ω，只适合小电流。');
    if (p) tips.push('P 型器件的电压、电流按绝对值显示。');
    tips.push('所有仪器必须共地（示波器地与信号源地都接大地）。每条曲线达到最大电流 / 功耗、或电源进入限流时自动提前结束。');
    return `<b>接线</b><ol class="jt-wire">${lines.map((x) => `<li>${x}</li>`).join('')}</ol>
      <b>计算</b><p style="margin:4px 0 8px">${calc}</p><b>提示</b><ul class="jt-wire">${tips.map((x) => `<li>${x}</li>`).join('')}</ul>`;
  }

  function probeLabel(p) {
    if (p.type === 'dmm') return `万用表 · 平均 ${p.count || 3} 次`;
    if (p.type === 'scope') {
      const it = S.meta && S.meta.scope_items.find((i) => i.key === p.item);
      return `示波器 C${p.ch} · ${it ? it.label : p.item}${p.mode === 'hw' ? '（仪器测量）' : ''}`;
    }
    if (p.type === 'psu') {
      const pi = S.meta && (S.meta.psu_items || []).find((i) => i.key === p.item);
      return `电源 · ${pi ? pi.label : p.item}`;
    }
    const it = S.meta && S.meta.logic_items.find((i) => i.key === p.item);
    return `逻辑分析仪 D${p.ch} · ${it ? it.label : p.item}`;
  }

  function probesEditor(list) {
    return `
      <div class="jt-probes">${(list || []).map((p, i) => `
        <div class="jt-probe"><span>${L.esc(probeLabel(p))}</span>
          <button type="button" class="icon-btn icon-btn-sm" data-delprobe="${i}" title="移除" aria-label="移除">
            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>`).join('') || '<p class="hint" style="margin:0">还没有探针。</p>'}
      </div>
      <div class="jt-probe-add">
        <select data-pa="type"><option value="scope">示波器</option><option value="dmm">万用表</option><option value="logic">逻辑分析仪</option><option value="psu">电源</option></select>
        <select data-pa="ch"></select>
        <select data-pa="item"></select>
        <select data-pa="mode"><option value="soft">网页计算</option><option value="hw">示波器测量</option></select>
        <button type="button" class="btn btn-sm" data-jt="addprobe">＋ 添加探针</button>
      </div>`;
  }

  function syncProbeAdd() {
    const type = q('[data-pa="type"]');
    if (!type) return;
    const ch = q('[data-pa="ch"]'), item = q('[data-pa="item"]'), mode = q('[data-pa="mode"]');
    const t = type.value;
    if (t === 'scope') {
      ch.innerHTML = CH4.map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
      item.innerHTML = (S.meta ? S.meta.scope_items : [{ key: 'pkpk', label: '峰峰值' }]).map((i) => `<option value="${i.key}">${L.esc(i.label)}</option>`).join('');
    } else if (t === 'psu') {
      const pd = L.device('psu') || {};
      ch.innerHTML = `<option value="0">${L.esc(pd.model || '电源')}${pd.family === 'gpd' ? ` 主通道 CH${(pd.conn && pd.conn.channel) || 1}` : ''}</option>`;
      item.innerHTML = (S.meta && S.meta.psu_items ? S.meta.psu_items : [{ key: 'iout', label: '输出电流' }]).map((i) => `<option value="${i.key}">${L.esc(i.label)}</option>`).join('');
    } else if (t === 'logic') {
      ch.innerHTML = Array.from({ length: 16 }, (_, i) => `<option value="${i}">D${i}</option>`).join('');
      item.innerHTML = (S.meta ? S.meta.logic_items : [{ key: 'freq', label: '频率' }]).map((i) => `<option value="${i.key}">${L.esc(i.label)}</option>`).join('');
    } else {
      ch.innerHTML = [1, 3, 5, 10, 20].map((n) => `<option value="${n}">平均 ${n} 次</option>`).join('');
      ch.value = '3';
      item.innerHTML = '<option value="value">当前功能读数</option>';
    }
    mode.classList.toggle('hidden', t !== 'scope');
    item.disabled = t === 'dmm';
  }

  // ------------------------------------------------------------------
  function readForm() {
    const t = S.form.type;
    const f = S.form[t];
    qa('[data-jt-form] [data-k]').forEach((el) => {
      const k = el.dataset.k;
      if (el.type === 'checkbox') f[k] = el.checked;
      else if (el.tagName === 'SELECT') f[k] = /^\d+$/.test(el.value) ? parseInt(el.value, 10) : el.value;
      else f[k] = el.value;
    });
    saveForm();
    return f;
  }

  function buildParams() {
    const t = S.form.type;
    const f = readForm();
    const num = (k, label) => {
      const v = L.parseSI(f[k]);
      if (!isFinite(v)) throw new Error(`${label} 不是有效数字`);
      return v;
    };
    if (t === 'bode') {
      return { awg_ch: f.awg_ch, amplitude: num('amplitude', '幅度'), offset: num('offset', '偏置'),
        start: num('start', '起始频率'), stop: num('stop', '终止频率'), points: num('points', '点数'), spacing: f.spacing,
        in_ch: f.in_ch, out_ch: f.out_ch, settle: num('settle', '稳定时间'), cycles: num('cycles', '显示周期数'),
        auto_vscale: f.auto_vscale, output_off: f.output_off, dmm: f.dmm };
    }
    if (t === 'sweep') {
      return { awg_ch: f.awg_ch, param: f.param, start: num('start', '起始值'), stop: num('stop', '终止值'),
        points: num('points', '点数'), spacing: f.spacing, settle: num('settle', '稳定时间'),
        enable_output: f.enable_output, output_off: f.output_off, probes: f.probes };
    }
    if (t === 'transistor') return transistorParams(f, num);
    return { interval: num('interval', '间隔'), count: num('count', '次数'), probes: f.probes };
  }

  function renderReady() {
    const box = q('[data-jt-ready]');
    if (!box) return;
    const t = S.form.type;
    const need = new Set(t === 'bode' ? ['awg', 'scope'] : t === 'sweep' ? [String(S.form.sweep.param || '').startsWith('psu_') ? 'psu' : 'awg']
      : t === 'transistor' ? transistorDevices(S.form.transistor) : []);
    const probes = (S.form[t].probes || []);
    probes.forEach((p) => need.add(p.type));
    if (t === 'bode' && S.form.bode.dmm) need.add('dmm');
    const names = { dmm: '万用表 7461A', scope: '示波器 SDS824X HD', awg: '信号源 DG1022U', logic: '逻辑分析仪', psu: psuName() };
    box.innerHTML = ['awg', 'psu', 'scope', 'dmm', 'logic'].map((id) => {
      const st = L.device(id);
      const used = need.has(id);
      return `<span class="chip ${used ? 'active' : ''}" title="${used ? '本任务需要' : '本任务不使用'}">
        <span class="led ${L.ledClass(st)}"></span>${names[id]} · ${L.esc(L.stateText(st))}${used ? '' : '（不使用）'}</span>`;
    }).join('');
  }

  // ------------------------------------------------------------------
  // 结果数据
  // ------------------------------------------------------------------
  function current() {
    // 正在查看的历史文件 或 当前/最近任务
    if (S.view) return S.view;
    const st = S.state;
    if (!st || !st.columns) return null;
    return { title: st.title, columns: st.columns, x: st.x, plot: st.plot || {}, points: S.points, file: st.file, running: st.running,
      type: st.type, summary: st.summary || [] };
  }

  // 有效绘图设置：晶体管结果可在界面上改 X / Y 轴与对数纵轴
  function plotOf(data) {
    const p = { ...(data.plot || {}), x: data.x };
    if (data.type === 'transistor' && S.axis) { p.x = S.axis.x; p.y = [S.axis.y]; p.y2 = []; }
    if (S.ylog !== null && data.type === 'transistor') p.ylog = S.ylog;
    return p;
  }

  function series(data) {
    if (!data) return [];
    const plot = plotOf(data);
    const ys = (plot.y || []).concat(plot.y2 || []);
    const keys = ys.length ? ys : data.columns.filter((c) => c.key !== plot.x).map((c) => c.key);
    if (plot.group) {                         // 曲线族：按分组列（如 Ib 阶梯）每组一条
      const gcol = data.columns.find((c) => c.key === plot.group) || { label: plot.group, unit: '' };
      const groups = [...new Set(data.points.map((p) => p[plot.group]).filter((v) => v !== undefined && v !== null))];
      const out = [];
      keys.forEach((k) => {
        const col = data.columns.find((c) => c.key === k) || { key: k, label: k, unit: '' };
        groups.forEach((g) => out.push({ key: `${k}@${g}`, y: k, group: g, gkey: plot.group,
          label: `${col.label}（${gcol.label.replace(/^阶梯（(.*)）$/, '$1')} = ${L.fmtSI(g, gcol.unit, 3).trim()}）`, unit: col.unit,
          color: SERIES_COLORS[out.length % SERIES_COLORS.length], axis: (plot.y2 || []).includes(k) ? 'right' : null }));
      });
      return out;
    }
    return keys.map((k, i) => {
      const col = data.columns.find((c) => c.key === k) || { key: k, label: k, unit: '' };
      return { key: k, y: k, label: col.label, unit: col.unit, color: SERIES_COLORS[i % SERIES_COLORS.length],
        axis: (plot.y2 || []).includes(k) ? 'right' : null };
    });
  }

  function val(p, s) {
    if (s.gkey !== undefined && p[s.gkey] !== s.group) return undefined;
    return p[s.y];
  }

  function assignAxes(list) {
    // 未指定轴的序列：第一种单位用左轴，第二种单位用右轴
    const units = [];
    for (const s of list) {
      if (s.axis) continue;
      if (!units.includes(s.unit)) units.push(s.unit);
      s.axis = units.indexOf(s.unit) === 1 ? 'right' : 'left';
    }
    return list;
  }

  function renderResult() {
    if (!S.el) return;
    const data = current();
    const st = S.state;
    q('[data-jt="back"]').classList.toggle('hidden', !S.view);
    q('[data-jt-title]').textContent = data ? (S.view ? `历史：${data.title}` : data.title) : '结果';
    const running = !!(st && st.running);
    q('[data-jt="start"]').classList.toggle('hidden', running);
    q('[data-jt="stop"]').classList.toggle('hidden', !running);
    q('[data-jt-form]').querySelectorAll('input, select, button').forEach((el) => { el.disabled = running; });
    qa('[data-jt-type] button').forEach((b) => { b.disabled = running; });
    if (S.view) {
      q('[data-jt-msg]').textContent = `${data.points.length} 点 · ${new Date((data.finished_at || data.started_at) * 1000).toLocaleString('zh-CN')}`;
      q('[data-jt-count]').textContent = '';
      q('[data-jt-bar]').style.width = '100%';
    } else if (st && st.columns) {
      q('[data-jt-msg]').textContent = st.message || '';
      q('[data-jt-count]').textContent = `${st.done}/${st.total}`;
      q('[data-jt-bar]').style.width = `${st.total ? Math.round(st.done / st.total * 100) : 0}%`;
    } else {
      q('[data-jt-msg]').textContent = '尚未运行任务 · 在右侧选择任务类型并开始';
      q('[data-jt-count]').textContent = '';
      q('[data-jt-bar]').style.width = '0%';
    }
    const ser = series(data);
    q('[data-jt-legend]').innerHTML = ser.map((s) => `<button type="button" class="chip ${S.hidden[s.key] ? '' : 'active'}" style="--chip:${s.color}" data-series="${s.key}"><span class="dot"></span>${L.esc(s.label)}${s.unit && s.gkey === undefined ? ` (${L.esc(s.unit)})` : ''}</button>`).join('');
    renderAxes(data);
    renderSummary(data);
    q('[data-jt-chartwrap]').classList.toggle('hidden', S.table);
    q('[data-jt-table]').classList.toggle('hidden', !S.table);
    qa('.head-tools .seg button').forEach((b) => b.classList.toggle('active', (b.dataset.jt === 'table') === S.table));
    if (S.table) renderTable(data); else drawChart();
  }

  function renderAxes(data) {
    const box = q('[data-jt-axes]');
    const on = !!(data && data.type === 'transistor' && data.columns);
    box.classList.toggle('hidden', !on);
    if (!on) return;
    const plot = plotOf(data);
    const cols = data.columns.filter((c) => c.key !== 'step');
    const opt = (sel) => cols.map((c) => `<option value="${c.key}" ${c.key === sel ? 'selected' : ''}>${L.esc(c.label)}${c.unit ? ` (${L.esc(c.unit)})` : ''}</option>`).join('');
    box.innerHTML = `<label>横轴 <select data-jt-ax="x">${opt(plot.x)}</select></label>
      <label>纵轴 <select data-jt-ax="y">${opt((plot.y || [])[0])}</select></label>
      <button type="button" class="chip ${plot.ylog ? 'active' : ''}" data-jt-ax="log">对数纵轴</button>
      ${S.axis ? '<button type="button" class="btn btn-ghost btn-sm" data-jt-ax="reset">默认坐标</button>' : ''}`;
  }

  function renderSummary(data) {
    const box = q('[data-jt-summary]');
    const list = (data && data.summary) || [];
    box.classList.toggle('hidden', !list.length);
    box.innerHTML = list.length ? `<div class="jt-section" style="margin-top:12px">参数提取</div><div class="jt-sum-grid">${list.map((x) => `
      <div class="jt-sum"><span>${L.esc(x.label)}</span><b class="mono">${x.unit === '' ? (+x.value).toPrecision(4) : L.fmtSI(x.value, x.unit, 4)}</b></div>`).join('')}</div>` : '';
  }

  function fmtCell(v, unit) {
    if (v === null || v === undefined || v === '') return '—';
    if (typeof v !== 'number') return L.esc(v);
    if (unit === 'dB' || unit === '°') return v.toFixed(2);
    if (unit === '%') return v.toFixed(2);
    if (unit === 's' && Math.abs(v) >= 1) return v.toFixed(3);
    return L.fmtSI(v, '', 5).trim();
  }

  function renderTable(data) {
    const box = q('[data-jt-table]');
    if (!data || !data.points.length) { box.innerHTML = '<p class="hint" style="padding:10px">没有数据。</p>'; return; }
    const cols = data.columns;
    box.innerHTML = `<table><thead><tr><th>#</th>${cols.map((c) => `<th>${L.esc(c.label)}${c.unit ? ` (${L.esc(c.unit)})` : ''}</th>`).join('')}<th>备注</th></tr></thead><tbody>${
      data.points.map((p, i) => `<tr><td>${i + 1}</td>${cols.map((c) => `<td>${fmtCell(p[c.key], c.unit)}</td>`).join('')}<td>${L.esc(p.note || '')}</td></tr>`).join('')}</tbody></table>`;
  }

  // ------------------------------------------------------------------
  // 曲线
  // ------------------------------------------------------------------
  function niceTicks(lo, hi, n = 6) {
    if (!(hi > lo)) { const d = Math.abs(lo) || 1; lo -= d * 0.5; hi += d * 0.5; }
    const raw = (hi - lo) / n;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || mag * 10;
    const a = Math.floor(lo / step) * step, b = Math.ceil(hi / step) * step;
    const ticks = [];
    for (let v = a; v <= b + step * 0.5; v += step) ticks.push(+v.toPrecision(12));
    return { lo: a, hi: b, ticks };
  }

  function chartModel() {
    const data = current();
    if (!data) return null;
    const plot = plotOf(data);
    const xk = plot.x;
    const ser = assignAxes(series(data)).filter((s) => !S.hidden[s.key]);
    const pts = data.points.filter((p) => typeof p[xk] === 'number');
    const xlog = !!plot.xlog && pts.every((p) => p[xk] > 0);
    const xs = pts.map((p) => p[xk]);
    let xlo = Math.min(...xs), xhi = Math.max(...xs);
    if (!xs.length) { xlo = 0; xhi = 1; }
    const xcol = data.columns.find((c) => c.key === xk) || { label: 'x', unit: '' };
    const axes = {};
    for (const side of ['left', 'right']) {
      const log = side === 'left' && !!plot.ylog;
      const vals = [];
      for (const s of ser.filter((x) => x.axis === side)) {
        for (const p of pts) {
          const v = val(p, s);
          if (typeof v === 'number' && isFinite(v) && (!log || v > 0)) vals.push(log ? Math.log10(v) : v);
        }
      }
      if (!vals.length) continue;
      const t = log ? { lo: Math.floor(Math.min(...vals)), hi: Math.ceil(Math.max(...vals)) } : niceTicks(Math.min(...vals), Math.max(...vals));
      if (log) { if (t.hi === t.lo) t.hi += 1; t.ticks = []; for (let e = t.lo; e <= t.hi; e++) t.ticks.push(e); }
      const units = [...new Set(ser.filter((x) => x.axis === side).map((x) => x.unit))];
      axes[side] = { ...t, unit: units.join(' / ') + (log ? '（对数）' : ''), log };
    }
    return { data, ser, pts, xlog, xlo, xhi, xcol, axes, xk };
  }

  function drawChart() {
    if (!S.el || !S.visible || S.table) return;
    const cv = q('[data-jt-canvas]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const m = chartModel();
    const muted = L.cssVar('--muted'), grid = L.cssVar('--grid'), axis = L.cssVar('--axis'), ink2 = L.cssVar('--ink-2');
    ctx.font = `11px ${L.cssVar('--mono')}`;
    if (!m || !m.pts.length) {
      ctx.fillStyle = muted;
      ctx.textAlign = 'center';
      ctx.font = '13px system-ui, sans-serif';
      ctx.fillText(m ? '等待第一个数据点…' : '运行任务后在这里显示曲线', w / 2, h / 2);
      ctx.textAlign = 'left';
      S.model = null;
      return;
    }
    const pad = { l: 64, r: m.axes.right ? 64 : 18, t: 14, b: 40 };
    const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
    let x0 = m.xlo, x1 = m.xhi;
    if (x1 === x0) { x0 -= 1; x1 += 1; }
    const fx = m.xlog ? (v) => (Math.log10(v) - Math.log10(x0)) / (Math.log10(x1) - Math.log10(x0)) : (v) => (v - x0) / (x1 - x0);
    const X = (v) => pad.l + fx(v) * pw;
    const Y = (side, v) => { const a = m.axes[side]; const u = a.log ? Math.log10(v) : v; return pad.t + (1 - (u - a.lo) / (a.hi - a.lo)) * ph; };
    const YT = (side, t) => { const a = m.axes[side]; return pad.t + (1 - (t - a.lo) / (a.hi - a.lo)) * ph; };
    // x 网格
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    ctx.beginPath();
    let xt = [];
    if (m.xlog) {
      for (let e = Math.floor(Math.log10(x0)); e <= Math.ceil(Math.log10(x1)); e++) {
        for (const k of [1, 2, 5]) { const v = k * 10 ** e; if (v >= x0 * 0.999 && v <= x1 * 1.001) xt.push({ v, major: k === 1 }); }
      }
      if (xt.length > 14) xt = xt.filter((t) => t.major);
    } else {
      xt = niceTicks(x0, x1, 7).ticks.filter((v) => v >= x0 - 1e-12 && v <= x1 + 1e-12).map((v) => ({ v, major: true }));
    }
    for (const t of xt) { const x = Math.round(X(t.v)) + 0.5; ctx.moveTo(x, pad.t); ctx.lineTo(x, pad.t + ph); }
    ctx.stroke();
    for (const t of xt) ctx.fillText(L.fmtSI(t.v, '', 3).trim(), X(t.v), pad.t + ph + 6);
    ctx.fillStyle = ink2;
    ctx.fillText(`${m.xcol.label}${m.xcol.unit ? ` (${m.xcol.unit})` : ''}${m.xlog ? ' · 对数' : ''}`, pad.l + pw / 2, pad.t + ph + 22);
    // y 轴
    for (const side of ['left', 'right']) {
      const a = m.axes[side];
      if (!a) continue;
      ctx.textAlign = side === 'left' ? 'right' : 'left';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = muted;
      ctx.strokeStyle = grid;
      ctx.beginPath();
      for (const v of a.ticks) {
        const y = Math.round(YT(side, v)) + 0.5;
        if (side === 'left') { ctx.moveTo(pad.l, y); ctx.lineTo(pad.l + pw, y); }
        const label = a.log ? L.fmtSI(10 ** v, '', 3).trim()
          : Math.abs(a.hi - a.lo) < 1e-3 || Math.abs(v) >= 1e4 || (Math.abs(v) < 1e-2 && v !== 0) ? L.fmtSI(v, '', 3).trim() : String(+v.toFixed(3));
        ctx.fillText(label, side === 'left' ? pad.l - 8 : pad.l + pw + 8, YT(side, v));
      }
      if (side === 'left') ctx.stroke();
      ctx.save();
      ctx.translate(side === 'left' ? 12 : w - 12, pad.t + ph / 2);
      ctx.rotate(side === 'left' ? -Math.PI / 2 : Math.PI / 2);
      ctx.textAlign = 'center';
      ctx.fillStyle = ink2;
      ctx.fillText(a.unit || '', 0, 0);
      ctx.restore();
    }
    ctx.strokeStyle = axis;
    ctx.strokeRect(pad.l + 0.5, pad.t + 0.5, pw, ph);
    // -3 dB 参考线（波特图）
    if (m.data.type === 'bode' || (m.data.plot && (m.data.plot.y || []).includes('gain'))) {
      const a = m.axes.left;
      const g0 = m.pts.find((p) => typeof p.gain === 'number');
      if (a && g0) {
        const ref = g0.gain - 3;
        if (ref >= a.lo && ref <= a.hi) {
          ctx.strokeStyle = L.cssVar('--warn'); ctx.setLineDash([5, 4]); ctx.globalAlpha = 0.7;
          ctx.beginPath(); ctx.moveTo(pad.l, Y('left', ref)); ctx.lineTo(pad.l + pw, Y('left', ref)); ctx.stroke();
          ctx.setLineDash([]); ctx.globalAlpha = 1;
          ctx.fillStyle = L.cssVar('--warn'); ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
          const fc = crossing(m.pts, 'gain', ref);
          ctx.fillText(`−3 dB${fc ? ` @ ${L.fmtSI(fc, 'Hz', 4)}` : ''}`, pad.l + 6, Y('left', ref) - 3);
        }
      }
    }
    // 序列
    ctx.save();
    ctx.beginPath(); ctx.rect(pad.l, pad.t, pw, ph); ctx.clip();
    for (const s of m.ser) {
      if (!m.axes[s.axis]) continue;
      ctx.strokeStyle = s.color; ctx.fillStyle = s.color; ctx.lineWidth = 1.8;
      ctx.beginPath();
      let pen = false;
      const ok = (v) => typeof v === 'number' && isFinite(v) && (!m.axes[s.axis].log || v > 0);
      for (const p of m.pts) {
        if (s.gkey !== undefined && p[s.gkey] !== s.group) continue;
        const v = val(p, s);
        if (!ok(v)) { pen = false; continue; }
        const x = X(p[m.xk]), y = Y(s.axis, v);
        if (!pen) { ctx.moveTo(x, y); pen = true; } else ctx.lineTo(x, y);
      }
      ctx.stroke();
      if (m.pts.length <= 400) {
        for (const p of m.pts) {
          const v = val(p, s);
          if (!ok(v)) continue;
          ctx.beginPath(); ctx.arc(X(p[m.xk]), Y(s.axis, v), 2.6, 0, Math.PI * 2); ctx.fill();
        }
      }
    }
    ctx.restore();
    // 悬停
    S.model = { m, X, Y, pad, pw, ph };
    if (S.hover) {
      let best = null, bd = Infinity;
      const grouped = m.ser.some((s) => s.gkey !== undefined);
      for (const p of m.pts) {
        let d = Math.abs(X(p[m.xk]) - S.hover.x);
        if (grouped) {                         // 曲线族：按二维距离找最近的点
          const s = m.ser.find((x) => p[x.gkey] === x.group && m.axes[x.axis]);
          const v = s ? val(p, s) : undefined;
          if (typeof v !== 'number' || (m.axes[s.axis].log && v <= 0)) continue;
          d = Math.hypot(d, Y(s.axis, v) - S.hover.y);
        }
        if (d < bd) { bd = d; best = p; }
      }
      const tip = q('[data-jt-tip]');
      if (best && bd < 40) {
        const x = X(best[m.xk]);
        ctx.strokeStyle = ink2; ctx.globalAlpha = 0.5;
        ctx.beginPath(); ctx.moveTo(x + 0.5, pad.t); ctx.lineTo(x + 0.5, pad.t + ph); ctx.stroke(); ctx.globalAlpha = 1;
        const extra = m.data.type === 'transistor'
          ? m.data.columns.filter((c) => c.key !== m.xk && !m.ser.some((s) => s.y === c.key) && best[c.key] !== undefined)
            .map((c) => `<div class="muted">${L.esc(c.label)}: ${fmtCell(best[c.key], c.unit)} ${L.esc(c.unit)}</div>`).join('') : '';
        tip.innerHTML = `<div>${L.esc(m.xcol.label)}: ${fmtCell(best[m.xk], m.xcol.unit)} ${L.esc(m.xcol.unit)}</div>` +
          m.ser.filter((s) => val(best, s) !== undefined).map((s) => `<div style="color:${s.color}">${L.esc(s.label)}: ${fmtCell(val(best, s), s.unit)} ${L.esc(s.unit)}</div>`).join('') + extra +
          (best.note ? `<div class="warn-text">${L.esc(best.note)}</div>` : '');
        tip.classList.remove('hidden');
        const tw = tip.offsetWidth;
        tip.style.left = `${Math.min(w - tw - 8, x + 14 > w - tw - 8 ? x - tw - 14 : x + 14)}px`;
        tip.style.top = `${pad.t + 8}px`;
      } else tip.classList.add('hidden');
    } else q('[data-jt-tip]').classList.add('hidden');
  }

  // 对数插值求 -3 dB 频率
  function crossing(pts, key, level) {
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1], b = pts[i];
      if (typeof a[key] !== 'number' || typeof b[key] !== 'number') continue;
      if ((a[key] - level) * (b[key] - level) <= 0 && a[key] !== b[key]) {
        const t = (level - a[key]) / (b[key] - a[key]);
        const xa = a.freq || a.x, xb = b.freq || b.x;
        if (!(xa > 0 && xb > 0)) return null;
        return 10 ** (Math.log10(xa) + t * (Math.log10(xb) - Math.log10(xa)));
      }
    }
    return null;
  }

  // ------------------------------------------------------------------
  async function loadState() {
    try {
      const d = await L.api('/api/joint/state');
      S.state = d.state;
      S.points = (d.state && d.state.points) || [];
      renderResult();
    } catch (_) { /* ignore */ }
  }

  async function loadFiles() {
    try {
      const d = await L.api('/api/joint/files');
      S.files = d.files;
      const box = q('[data-jt-files]');
      box.innerHTML = S.files.length ? S.files.map((f) => `
        <div class="jt-file">
          <div style="min-width:0"><div class="name">${L.esc(f.title || f.name)}</div>
            <div class="meta">${new Date(f.mtime * 1000).toLocaleString('zh-CN')} · ${f.points ?? '?'} 点 · ${L.esc(f.name)}</div></div>
          <div class="acts">
            <button type="button" class="btn btn-ghost btn-sm" data-viewfile="${L.esc(f.name)}">查看</button>
            <a class="btn btn-ghost btn-sm" href="/api/joint/files/${encodeURIComponent(f.name)}/download">CSV</a>
          </div>
        </div>`).join('') : '<p class="hint" style="margin:0">还没有保存的结果。任务完成后自动保存到 data/joint/。</p>';
    } catch (_) { /* ignore */ }
  }

  async function viewFile(name, btn) {
    const r = await L.run(btn, () => L.api(`/api/joint/files/${encodeURIComponent(name)}`));
    if (!r) return;
    const res = r.result;
    S.view = { title: res.title, columns: res.columns, x: res.x, plot: res.plot || {}, points: res.points || [], file: name,
      started_at: res.started_at, finished_at: res.finished_at, type: res.type, summary: res.summary || [] };
    S.hidden = {};
    S.axis = null;
    S.ylog = null;
    renderResult();
  }

  function exportCsv() {
    const data = current();
    if (!data || !data.points.length) { L.toast('没有数据可导出', 'error'); return; }
    if (data.file && !data.running && (S.view || (S.state && !S.state.running))) {
      window.location.href = `/api/joint/files/${encodeURIComponent(data.file)}/download`;
      return;
    }
    const cols = data.columns;
    const lines = [cols.map((c) => `${c.label}${c.unit ? ` (${c.unit})` : ''}`).join(',')];
    for (const p of data.points) lines.push(cols.map((c) => (p[c.key] === null || p[c.key] === undefined ? '' : p[c.key])).join(','));
    const blob = new Blob(['﻿' + lines.join('\n')], { type: 'text/csv' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = data.file || 'joint.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  async function start(btn) {
    let params;
    try { params = buildParams(); } catch (e) { L.toast(e.message, 'error'); return; }
    if ((S.form.type === 'sweep' || S.form.type === 'monitor') && !params.probes.length) { L.toast('请至少添加一个测量探针', 'error'); return; }
    const r = await L.run(btn, () => L.post('/api/joint/start', { type: S.form.type, params }, { timeout: 20000 }));
    if (r) {
      S.view = null;
      S.state = r.state;
      S.points = [];
      S.hidden = {};
      renderResult();
      L.toast('联合测量已开始', 'ok');
    }
  }

  // ------------------------------------------------------------------
  function mount(el) {
    S.el = el;
    el.innerHTML = template();
    L.api('/api/joint/meta').then((m) => { S.meta = m; renderForm(); }).catch(() => {});
    renderForm();
    loadState();
    loadFiles();
    bind();
    L.on('theme', () => drawChart());
    const ro = new ResizeObserver(() => { if (S.visible) drawChart(); });
    ro.observe(q('[data-jt-chartwrap]'));
  }

  function show() { S.visible = true; renderReady(); renderResult(); }
  function hide() { S.visible = false; }

  function onEvent(ev, data) {
    if (ev === 'joint_state') {
      const newTask = !S.state || S.state.id !== data.id;
      S.state = data;
      if (newTask) { S.points = []; S.axis = null; S.ylog = null; loadState(); }
      if (!data.running) loadFiles();
      renderResult();
    } else if (ev === 'joint_point') {
      if (S.state) { S.state.done = data.done; S.state.total = data.total; }
      if (S.points.length === data.index) S.points.push(data.point);
      else if (S.points.length < data.index) { loadState(); return; }
      if (!S.raf) S.raf = requestAnimationFrame(() => { S.raf = 0; renderResult(); });
    } else if (ev === 'joint_log') {
      if (S.state) S.state.message = data.text;
      if (!S.view && S.el) q('[data-jt-msg]').textContent = data.text;
    } else if (ev === 'device' || ev === 'devices') {
      renderReady();
    }
  }

  L.on('recipe', (r) => {
    if (!['bode', 'sweep', 'monitor', 'transistor'].includes(r)) return;
    S.form.type = r;
    saveForm();
    if (S.el) renderForm();
  });

  function bind() {
    S.el.addEventListener('click', (e) => {
      const tb = e.target.closest('[data-jt-type] button');
      if (tb) { readForm(); S.form.type = tb.dataset.v; saveForm(); renderForm(); return; }
      const ax = e.target.closest('[data-jt-ax="log"], [data-jt-ax="reset"]');
      if (ax) {
        const data = current();
        if (ax.dataset.jtAx === 'log') S.ylog = !plotOf(data).ylog; else { S.axis = null; S.ylog = null; }
        S.hidden = {};
        renderResult(); return;
      }
      const sb = e.target.closest('[data-series]');
      if (sb) { S.hidden[sb.dataset.series] = !S.hidden[sb.dataset.series]; renderResult(); return; }
      const vf = e.target.closest('[data-viewfile]');
      if (vf) { viewFile(vf.dataset.viewfile, vf); return; }
      const dp = e.target.closest('[data-delprobe]');
      if (dp) {
        readForm();
        S.form[S.form.type].probes.splice(parseInt(dp.dataset.delprobe, 10), 1);
        saveForm(); renderForm(); return;
      }
      const b = e.target.closest('[data-jt]');
      if (!b) return;
      switch (b.dataset.jt) {
        case 'start': start(b); break;
        case 'stop': L.run(b, () => L.post('/api/joint/stop', {}, { timeout: 10000 }), '已停止'); break;
        case 'reset':
          S.form[S.form.type] = JSON.parse(JSON.stringify(DEFAULT_FORM[S.form.type]));
          saveForm(); renderForm(); break;
        case 'addprobe': {
          readForm();
          const type = q('[data-pa="type"]').value;
          const ch = parseInt(q('[data-pa="ch"]').value, 10);
          let p;
          if (type === 'dmm') p = { type, count: ch };
          else if (type === 'psu') p = { type, item: q('[data-pa="item"]').value };
          else if (type === 'scope') p = { type, ch, item: q('[data-pa="item"]').value, mode: q('[data-pa="mode"]').value };
          else p = { type, ch, item: q('[data-pa="item"]').value };
          const list = S.form[S.form.type].probes;
          const key = (x) => `${x.type}-${x.ch}-${x.item}-${x.mode}`;
          if (type === 'dmm' ? list.some((x) => x.type === 'dmm') : list.some((x) => key(x) === key(p))) { L.toast('这个探针已经添加过了', 'error'); return; }
          list.push(p);
          saveForm(); renderForm(); break;
        }
        case 'chart': S.table = false; renderResult(); break;
        case 'table': S.table = true; renderResult(); break;
        case 'export': exportCsv(); break;
        case 'files': loadFiles(); break;
        case 'back': S.view = null; S.hidden = {}; renderResult(); break;
        default: break;
      }
    });
    S.el.addEventListener('change', (e) => {
      if (e.target.dataset.pa === 'type') syncProbeAdd();
      if (e.target.dataset.jtAx === 'x' || e.target.dataset.jtAx === 'y') {
        const data = current();
        const plot = plotOf(data);
        S.axis = { x: plot.x, y: (plot.y || [])[0], [e.target.dataset.jtAx]: e.target.value };
        S.hidden = {};
        renderResult(); return;
      }
      if (e.target.closest('[data-jt-form]') && e.target.dataset.k) {
        readForm();
        if (S.form.type === 'transistor' && ['dut', 'test', 'base_src', 'coll_src', 'ic_src', 'vb_src', 'spacing'].includes(e.target.dataset.k)) renderForm();
        else if (S.form.type === 'transistor') q('[data-jt-help]').innerHTML = wiringHelp(S.form.transistor);
        renderReady();
      }
    });
    const cv = q('[data-jt-canvas]');
    cv.addEventListener('mousemove', (e) => {
      const r = cv.getBoundingClientRect();
      S.hover = { x: e.clientX - r.left, y: e.clientY - r.top };
      if (!S.raf) S.raf = requestAnimationFrame(() => { S.raf = 0; drawChart(); });
    });
    cv.addEventListener('mouseleave', () => { S.hover = null; drawChart(); });
  }

  L.registerView('joint', { title: '联合测量', mount, show, hide, onEvent });
})();
