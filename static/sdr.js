/* 软件无线电页：NanoSDR（Pluto 兼容）—— 频谱 / 瀑布图 / IQ 波形 / 解调监听 / 录音 / 自检 / 发射 / 终端；矢量网络分析见 sdr-vna.js */
(() => {
  'use strict';
  const L = window.Lab;
  const PRESETS = [
    { f: 7.1e6, label: '7.1 业余 40m', mode: 'lsb' }, { f: 14.2e6, label: '14.2 业余 20m', mode: 'usb' },
    { f: 98e6, label: '98 调频广播', mode: 'wfm' }, { f: 121.5e6, label: '121.5 航空', mode: 'am' },
    { f: 145e6, label: '145 业余 2m', mode: 'nfm' }, { f: 409.75e6, label: '409.75 公众对讲', mode: 'nfm' },
    { f: 433.92e6, label: '433.92 ISM', mode: 'nfm' }, { f: 446.00625e6, label: '446 PMR', mode: 'nfm' },
    { f: 915e6, label: '915 ISM', mode: 'wfm' }, { f: 1090e6, label: '1090 ADS-B', mode: 'off' },
    { f: 2.437e9, label: '2437 Wi-Fi', mode: 'off' },
    { f: 5.18e9, label: '5180 Wi-Fi 36', mode: 'off' }, { f: 5.745e9, label: '5745 Wi-Fi 149', mode: 'off' },
    { f: 5.8e9, label: '5800 图传', mode: 'off' },
  ];
  const BW_CHIPS = {
    wfm: [100e3, 150e3, 180e3, 200e3, 250e3, 300e3], nfm: [6.25e3, 12.5e3, 25e3, 50e3, 100e3, 200e3],
    am: [3e3, 6e3, 10e3, 20e3, 50e3, 100e3], usb: [1.8e3, 2.4e3, 2.8e3, 3.5e3, 5e3, 10e3],
    lsb: [1.8e3, 2.4e3, 2.8e3, 3.5e3, 5e3, 10e3], cw: [100, 250, 500, 1e3, 2e3], off: [12.5e3, 25e3, 100e3, 200e3, 1e6],
  };
  const ENBW_BLACKMAN = 1.7268;          // 频谱用 Blackman 窗：积分信道功率时按等效噪声带宽修正
  const TX_KINDS = [
    { v: 'cw', label: '连续波 CW', src: 'dds' }, { v: 'tone', label: '基带单音', src: 'dds' }, { v: 'two', label: '双音', src: 'dds' }, { v: 'comb', label: '梳状谱', src: 'buf' },
    { v: 'preset', label: '周期任意波', src: 'buf' }, { v: 'pulse', label: '可调脉冲', src: 'buf' },
    { v: 'iq', label: '导入 IQ', src: 'buf' }, { v: 'noise', label: '噪声', src: 'buf' }, { v: 'chirp', label: '线性调频', src: 'buf' },
  ];
  const STEP = { wfm: 100e3, nfm: 12.5e3, am: 5e3, usb: 100, lsb: 100, cw: 10, off: 10e3 };
  const S = {
    el: null, visible: false, meta: null, rf: null, info: null, sensors: null,
    dsp: { mode: 'off', offset: 0, bw: null, squelch: null, fft_size: 2048, avg: 4 },
    abort: null, running: false, spec: null, specAvg: null, peak: null, specInfo: null,
    time: null, timeFs: 0, stat: null, raf: 0, hover: null, drag: false,
    view: loadView(), wf: null, wfW: 0, lut: null, lastSelftest: null, page: loadPage(), txKind: 'cw', sig: null,
    second: loadSecond(), watchOn: false,
  };
  const A = { ctx: null, gain: null, deemph: null, input: null, next: 0, on: false, rec: null, recLen: 0, rate: 48000,
    pan1: null, g2: null, pan2: null, deemph2: null, input2: null, next2: 0, chainMode: null, chainMode2: null };
  const q = (sel) => S.el.querySelector(sel);
  const qa = (sel) => S.el.querySelectorAll(sel);
  const online = () => L.isOnline('sdr');

  function loadView() {
    const d = { auto: true, min: -110, max: -10, smooth: 0.6, peak: false, zoom: 1, timeMode: 'time', volume: 0.8 };
    try { return { ...d, ...(JSON.parse(localStorage.getItem('sdr-view') || 'null') || {}) }; } catch (_) { return d; }
  }
  function saveView() { try { localStorage.setItem('sdr-view', JSON.stringify(S.view)); } catch (_) { /* ignore */ } }
  function loadSecond() {
    const d = { kind: 'off', vfo2: { freq: null, mode: 'nfm', bw: null, squelch: null, pan: 'split', vol: 1 },
      watch: { a: { freq: null, mode: 'nfm', squelch: -50 }, b: { freq: null, mode: 'nfm', squelch: -50 }, dwell: 0.2, hang: 1.5, priority: '' } };
    try {
      const v = JSON.parse(localStorage.getItem('sdr-second') || 'null') || {};
      return { ...d, ...v, kind: 'off', vfo2: { ...d.vfo2, ...(v.vfo2 || {}) }, watch: { ...d.watch, ...(v.watch || {}), a: { ...d.watch.a, ...((v.watch || {}).a || {}) }, b: { ...d.watch.b, ...((v.watch || {}).b || {}) } } };
    } catch (_) { return d; }
  }
  function saveSecond() { try { localStorage.setItem('sdr-second', JSON.stringify(S.second)); } catch (_) { /* ignore */ } }
  function loadPage() { try { const v = localStorage.getItem('sdr-page'); return ['vna', 'scan', 'tx'].includes(v) ? v : 'rx'; } catch (_) { return 'rx'; } }

  // ------------------------------------------------------------------
  // 页面结构
  // ------------------------------------------------------------------
  function template() {
    return `
    <div class="dev-page">
      ${L.deviceBar('sdr')}
      <div class="seg sd-pages" data-sd-pages><button type="button" data-v="rx">接收机 · 频谱</button><button type="button" data-v="tx">TX 信号发生器</button><button type="button" data-v="scan">全景扫描</button><button type="button" data-v="vna">矢量网络分析仪</button></div>
      <div data-sd-cover class="offline-cover hidden"></div>
      <div data-scan-root class="hidden"></div>
          <section class="card sd-txcard hidden" data-sd-txpage>
            <div class="card-head"><h2>TX 信号发生器</h2><span class="sd-txstate" data-sd-txstate>关闭</span></div>
            <label class="switch-row"><input type="checkbox" class="switch" data-sd-txen> 允许发射</label>
            <div data-sd-txbody>
              <div class="seg sd-modes" data-sd-txkinds>${TX_KINDS.map((k) => `<button type="button" data-v="${k.v}">${k.label}</button>`).join('')}</div>
              <div class="form-row wide" data-sd-lorow><label>发射本振</label><div class="vn-unit"><input type="text" data-sd-tx="tx_lo" spellcheck="false"><span>MHz</span></div></div>
              <div class="form-row wide"><label>发射衰减</label><div class="vn-unit"><input type="text" data-sd-tx="tx_atten" placeholder="0–89.75"><span>dB</span></div></div>
              <div class="form-row wide"><label>发射带宽</label><select data-sd-tx="tx_bw"></select></div>
              <div class="form-row wide" data-sd-txportrow><label>发射端口</label><select data-sd-tx="tx_port"></select></div>
              <div data-sd-txparams></div>
              <div class="btn-row"><button type="button" class="btn btn-sm btn-warn" data-sd="txon">开始发射</button><button type="button" class="btn btn-sm" data-sd="txoff">停止发射</button></div>
              <p class="hint" data-sd-txinfo></p>
            </div>
            <p class="hint warn-text">遵守无线电管理规定：优先用馈线 / 衰减器连接，不对空发射；蜂窝、航空等频段只允许接收。关闭「允许发射」或断开连接时立即停止发射。</p>
          </section>
      <div data-vna-root class="hidden"></div>
      <div class="dev-layout" data-sd-rxpage>
        <div class="dev-main">
          <section class="card sd-spec-card">
            <div class="card-head"><h2>频谱 · 瀑布图</h2>
              <div class="head-tools">
                <span class="sd-listen" data-sd-listen title="当前监听频率">—</span>
                <span class="sd-sig" data-sd-sig title="监听带宽内的信道功率（由频谱积分）与带内峰值，dBFS">—</span>
                <button type="button" class="btn btn-primary" data-sd="run">开始接收</button>
              </div></div>
            <div class="sd-toolbar">
              <label>FFT <select data-sd-v="fft_size">${[1024, 2048, 4096, 8192, 16384].map((n) => `<option value="${n}">${n}</option>`).join('')}</select></label>
              <label>平均 <select data-sd-v="avg">${[1, 2, 4, 8, 16].map((n) => `<option value="${n}">${n}</option>`).join('')}</select></label>
              <label>平滑 <select data-sd-view="smooth">${[[0, '关'], [0.4, '弱'], [0.6, '中'], [0.85, '强']].map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select></label>
              <div class="seg" data-sd-zoom>${[1, 2, 4, 8, 16].map((z) => `<button type="button" data-v="${z}">${z}×</button>`).join('')}</div>
              <button type="button" class="chip" data-sd-chip="peak">峰值保持</button>
              <button type="button" class="chip" data-sd-chip="auto">自动量程</button>
              <span class="sd-range" data-sd-rangebox>
                <input type="number" data-sd-view="min" step="5" aria-label="下限 dBFS"> ~ <input type="number" data-sd-view="max" step="5" aria-label="上限 dBFS"> dBFS
              </span>
            </div>
            <div class="sd-spec"><canvas data-sd-spec></canvas><div class="sd-tip hidden" data-sd-tip></div></div>
            <div class="sd-wf"><canvas data-sd-wf></canvas><div class="sd-tip hidden" data-sd-wftip></div></div>
            <div class="sd-wfbar">
              <button type="button" class="btn btn-sm" data-sd="wfrec">● 录制瀑布图</button>
              <span class="hint" data-sd-wfrecinfo style="margin:0"></span>
              <span class="vn-gap"></span>
              <button type="button" class="btn btn-sm btn-ghost" data-sd="wfpng">保存图片</button>
              <button type="button" class="btn btn-sm" data-sd="wfopen">回放文件…</button>
              <input type="file" accept=".sdrwf" data-sd-wffile hidden>
            </div>
            <div class="sd-replay hidden" data-sd-replay>
              <button type="button" class="btn btn-sm btn-primary" data-sd="rpplay">⏸</button>
              <select class="sd-sel" data-sd-rpspeed aria-label="回放速度">${[0.25, 0.5, 1, 2, 4, 8, 16].map((v) => `<option value="${v}" ${v === 1 ? 'selected' : ''}>${v}×</option>`).join('')}</select>
              <input type="range" data-sd-rpseek min="0" max="0" value="0" aria-label="回放位置">
              <span class="mono" data-sd-rptime>—</span>
              <button type="button" class="btn btn-sm btn-ghost" data-sd="rpexit">退出回放</button>
            </div>
            <p class="hint">点击或拖动频谱 / 瀑布图选择监听频率，滚轮微调（按住 Shift 步进 ×10）。dBFS 以 ADC 满幅为 0 dB。
              「录制瀑布图」把每一行频谱（时间、本振、采样率）存成 .sdrwf 文件，之后可在这里回放、拖动查看，信号强度照常测量。</p>
          </section>
          <section class="card">
            <div class="card-head"><h2>IQ 波形</h2>
              <div class="head-tools">
                <span class="hint" data-sd-timeinfo style="margin:0"></span>
                <select class="sd-sel" data-sd-v="time_points" aria-label="显示点数">${[256, 400, 1024, 4096].map((n) => `<option value="${n}">${n} 点</option>`).join('')}</select>
                <div class="seg" data-sd-timemode><button type="button" data-v="time">时域</button><button type="button" data-v="xy">星座 / XY</button></div>
              </div></div>
            <div class="sd-time"><canvas data-sd-time></canvas></div>
          </section>
          <section class="card" data-tm-card></section>
        </div>
        <aside class="dev-side">
          <section class="card">
            <div class="card-head"><h2>接收</h2><span class="hint" data-sd-rate style="margin:0"></span></div>
            <div class="form-row wide"><label>中心频率</label>
              <div class="sd-freqrow">
                <button type="button" class="btn btn-ghost btn-sm" data-sd-step="-1" title="减小">−</button>
                <div class="vn-unit sd-grow"><input type="text" data-sd-rf="rx_lo" placeholder="例如 433.92" spellcheck="false"><span>MHz</span></div>
                <button type="button" class="btn btn-ghost btn-sm" data-sd-step="1" title="增加">+</button>
              </div></div>
            <div class="chip-row sd-presets">${PRESETS.map((p, i) => `<button type="button" class="chip" data-sd-preset="${i}">${p.label}</button>`).join('')}</div>
            <div class="form-row wide"><label>采样率</label><select data-sd-rf="fs"></select></div>
            <div class="form-row wide"><label>射频带宽</label><select data-sd-rf="rx_bw"></select></div>
            <div class="form-row wide"><label>增益</label><select data-sd-rf="gain_mode"></select></div>
            <div class="form-row wide sd-gainrow"><label>手动增益</label>
              <div class="sd-slider"><input type="range" data-sd-rf="gain" min="-3" max="71" step="1"><b data-sd-gainv>—</b></div></div>
            <div class="form-row wide"><label>射频端口</label><select data-sd-rf="rf_port"></select></div>
            <div class="sd-kv sd-rssi"><dt>RSSI</dt><dd class="mono" data-sd-rssi>—</dd><dt>信号</dt><dd class="mono" data-sd-sig2>—</dd></div>
            <p class="hint" data-sd-rfhint>标称调谐范围 325–3800 MHz；随板天线 700–2700 MHz，不覆盖调频广播。</p>
          </section>
          <section class="card">
            <div class="card-head"><h2>解调监听</h2>
              <button type="button" class="btn btn-primary btn-sm sd-listen-btn" data-sd="listen">
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 15v-3a8 8 0 0 1 16 0v3"/><rect x="3" y="14" width="4" height="6" rx="1.5"/><rect x="17" y="14" width="4" height="6" rx="1.5"/></svg>
                <span>耳机监听</span></button></div>
            <div class="seg sd-modes" data-sd-modes></div>
            <div class="form-row wide"><label>监听频率</label><div class="vn-unit"><input type="text" data-sd-f="listen" spellcheck="false"><span>MHz</span></div></div>
            <div class="form-row wide"><label>滤波带宽</label><div class="vn-unit"><input type="text" data-sd-f="bw" placeholder="例如 12.5k" spellcheck="false"><span>Hz</span></div></div>
            <div class="chip-row sd-bwchips" data-sd-bwchips></div>
            <p class="hint" data-sd-bwhint style="margin:0 0 8px"></p>
            <div class="form-row wide"><label>静噪</label>
              <div class="sd-slider"><input type="range" data-sd-f="squelch" min="-100" max="-10" step="1"><b data-sd-sqv>关</b></div></div>
            <div class="form-row wide"><label>音量</label>
              <div class="sd-slider"><input type="range" data-sd-f="volume" min="0" max="2" step="0.05"><b data-sd-volv>—</b></div></div>
            <div class="sd-meter" title="信道电平（解调时为解调器测得，否则由频谱积分）"><div data-sd-meter></div><span data-sd-level>—</span></div>
            <div class="btn-row"><button type="button" class="btn btn-sm" data-sd="rec">● 录音</button><span class="hint" data-sd-recinfo style="margin:0"></span></div>
            <p class="hint">解调在本机后台完成，声音通过浏览器播放（插上耳机即可）。宽带 FM 自动加 50 µs 去加重。监听时切到其它页面声音不中断。
              滤波带宽可任意输入（带单位 k / M），上限约为采样率的 0.8 倍；也可点上面的常用值。</p>
          </section>
          <section class="card" data-sd-second>
            <div class="card-head"><h2>第二路接收</h2><span class="sd-txstate" data-sd-2state>关闭</span></div>
            <div class="seg seg-wide" data-sd-2kind><button type="button" data-v="off">关闭</button><button type="button" data-v="vfo">带内第二路</button><button type="button" data-v="watch">双频守候</button></div>
            <div data-sd-2vfo class="hidden">
              <div class="form-row wide"><label>频率</label><div class="vn-unit"><input type="text" data-sd-v2="freq" spellcheck="false"><span>MHz</span></div></div>
              <div class="form-row wide"><label>方式</label><select data-sd-v2="mode" data-sd-modesel></select></div>
              <div class="form-row wide"><label>带宽</label><div class="vn-unit"><input type="text" data-sd-v2="bw" placeholder="默认" spellcheck="false"><span>Hz</span></div></div>
              <div class="form-row wide"><label>静噪</label><div class="sd-slider"><input type="range" data-sd-v2="squelch" min="-100" max="-10" step="1"><b data-sd-v2sq>关</b></div></div>
              <div class="form-row wide"><label>声道</label><select data-sd-v2="pan"><option value="split">左耳第一路 · 右耳第二路</option><option value="mix">两路混合</option></select></div>
              <div class="form-row wide"><label>音量</label><div class="sd-slider"><input type="range" data-sd-v2="vol" min="0" max="2" step="0.05"><b data-sd-v2vol>—</b></div></div>
              <div class="sd-meter sd-meter2" title="第二路信道电平"><div data-sd-v2meter></div><span data-sd-v2level>—</span></div>
              <p class="hint" data-sd-v2hint></p>
            </div>
            <div data-sd-2watch class="hidden">
              ${['a', 'b'].map((k) => `<div class="sd-wrow" data-sd-wrow="${k}">
                <span class="sd-wtag">${k.toUpperCase()}</span>
                <div class="vn-unit"><input type="text" data-sd-w="${k}.freq" spellcheck="false" aria-label="频率 ${k.toUpperCase()}"><span>MHz</span></div>
                <select data-sd-w="${k}.mode" data-sd-modesel aria-label="方式"></select>
                <div class="vn-unit sd-wsq"><input type="number" data-sd-w="${k}.squelch" step="1" min="-140" max="0" aria-label="静噪"><span>dB</span></div>
                <span class="sd-wlv mono" data-sd-wlv="${k}">—</span></div>`).join('')}
              <div class="sd-wopts">
                <label>驻留 <select data-sd-w="dwell">${[[0.1, '0.1 s'], [0.2, '0.2 s'], [0.5, '0.5 s'], [1, '1 s']].map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select></label>
                <label>保持 <select data-sd-w="hang">${[[0.5, '0.5 s'], [1.5, '1.5 s'], [3, '3 s'], [5, '5 s']].map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select></label>
                <label>优先 <select data-sd-w="priority"><option value="">无</option><option value="a">A</option><option value="b">B</option></select></label>
              </div>
              <div class="btn-row"><button type="button" class="btn btn-sm btn-primary" data-sd="won">开始守候</button><button type="button" class="btn btn-sm" data-sd="woff">停止守候</button>
                <button type="button" class="btn btn-sm btn-ghost" data-sd="wfill">A 填当前频率</button></div>
              <p class="hint" data-sd-whint></p>
            </div>
          </section>
          <section class="card">
            <div class="card-head"><h2>开箱自检</h2>
              <div class="head-tools"><button type="button" class="btn btn-sm" data-sd="selftest">运行检测</button></div></div>
            <div data-sd-selftest><p class="hint">按《开箱快速测试指南》1.2 合格判定逐项检查：USB 枚举、磁盘、RNDIS 网卡、串口控制台、网络、SSH 登录、系统信息、传感器。</p></div>
            <div class="btn-row"><button type="button" class="btn btn-sm btn-warn" data-sd="loopback">收发回环测试（会发射）</button></div>
            <p class="hint">回环按指南第 5 节：收发本振 2400 MHz、30.72 MS/s、DDS 1 MHz −30 dBFS、TX 衰减 10 dB，结束后恢复原参数并关闭发射。请先用 50 Ω 馈线连接 TX 与 RX，并在「TX 信号发生器」允许发射。</p>
            <div class="sd-lb hidden" data-sd-lbbox><canvas data-sd-lb></canvas></div>
          </section>
          <section class="card"><div class="card-head"><h2>发射</h2><button type="button" class="btn btn-sm" data-sd="generator">打开 TX 信号发生器</button></div><p class="hint" data-sd-rxtxstate>关闭</p></section>
          <section class="card">
            <div class="card-head"><h2>设备信息</h2><button type="button" class="btn btn-ghost btn-sm" data-sd="web">信息页 ↗</button></div>
            <dl class="sd-kv" data-sd-info></dl>
            <div class="jt-section" style="margin-top:6px">调谐范围</div>
            <div class="sd-tune" data-sd-tune><p class="hint">连接后显示。</p></div>
            <details class="sd-ext"><summary>说明（附录 E，规格外）</summary>
              <p>出厂 325–3800 MHz（AD9363）。按附录 E 改 U-Boot 环境变量让固件按 AD9364 工作，可到 70–6000 MHz，带外性能不保证。
                「扩展」会先把完整的 <code>fw_printenv</code> 备份到 data/sdr/，再执行：</p>
              <pre>fw_setenv attr_name compatible
fw_setenv attr_val ad9364
fw_setenv compatible ad9364
reboot</pre>
              <p>「恢复出厂」删除这三个变量后重启。不会执行官方页面里改 AD9361 / 2R2T 的命令。</p>
              <p>70 MHz 以下（如 10–70 MHz 短波）超出 AD936x 本振下限，须外接上变频器（例如 125 MHz 上变频器），并在「连接设置 → 上变频器偏移」填它的本振频率，页面即按实际射频频率显示和输入。
                随板天线只覆盖 700–2700 MHz，其它频段须换天线。</p>
            </details>
          </section>
        </aside>
      </div>
    </div>`;
  }

  // ------------------------------------------------------------------
  // 渲染：参数与状态
  // ------------------------------------------------------------------
  const MHz = (f) => (f / 1e6).toFixed(f % 1000 ? 5 : 3).replace(/0+$/, '').replace(/\.$/, '');
  function parseMHz(text) {
    const s = String(text || '').trim();
    if (!s) return NaN;
    if (/[GMkK]/.test(s)) return L.parseSI(s);
    const v = parseFloat(s);
    return isFinite(v) ? v * 1e6 : NaN;
  }

  function renderCover() {
    if (!S.el) return;
    const dev = L.device('sdr');
    const cov = q('[data-sd-cover]');
    const dis = !online();
    S.el.querySelectorAll('[data-sd-rxpage] .dev-side input, [data-sd-rxpage] .dev-side select, [data-sd-rxpage] .dev-side button:not([data-sd="web"]), [data-sd="run"], [data-sd-rxpage] .sd-toolbar select')
      .forEach((e) => { e.disabled = dis; });
    q('[data-sd-txpage]').querySelectorAll('input, select, button').forEach(e => { e.disabled = dis; });
    if (dis) {
      q('[data-sd-txstate]').textContent = q('[data-sd-rxtxstate]').textContent = '未连接';
      q('[data-sd-txstate]').classList.remove('on');
    }
    if (!dis) { cov.classList.add('hidden'); if (S.rf) renderTx(); return; }
    cov.classList.remove('hidden');
    cov.innerHTML = `
      <strong>${dev && dev.state === 'connecting' ? '正在连接 NanoSDR…' : 'NanoSDR 未连接'}</strong>
      <p>${L.esc(dev ? dev.message : '')}</p>
      <p>用随板 USB 线连接背面丝印「USB」的 Type-C 口（不是 UART）。约十余秒后 DONE 常亮、STAT 闪烁，电脑出现 PlutoSDR 磁盘与 RNDIS 网卡，板子地址 192.168.2.1。终端在下方仍可使用。</p>
      <div class="btn-row"><button type="button" class="btn btn-primary" data-devact="toggle" data-dev="sdr">连接</button>
        <button type="button" class="btn btn-ghost" data-devact="config" data-dev="sdr">连接设置</button></div>`;
  }

  function renderRF() {
    const rf = S.rf, m = S.meta;
    if (!rf || !m || !m.sample_rates) return;
    const lo = q('[data-sd-rf="rx_lo"]');
    if (document.activeElement !== lo) lo.value = MHz(rf.rx_lo);
    const fsSel = q('[data-sd-rf="fs"]');
    const rates = [...new Set([...m.sample_rates, rf.fs])].sort((a, b) => a - b);
    fsSel.innerHTML = rates.map((r) => `<option value="${r}" ${Math.abs(r - rf.fs) < 1 ? 'selected' : ''}>${(r / 1e6).toFixed(r % 1e5 ? 3 : 2)} MS/s${r > m.stream_limit ? '（不能连续）' : ''}</option>`).join('');
    const bws = [...new Set([200e3, 500e3, 1e6, 1.5e6, 2e6, 2.5e6, 3e6, 4e6, 5e6, 10e6, 18e6, 20e6, rf.rx_bw])].sort((a, b) => a - b);
    q('[data-sd-rf="rx_bw"]').innerHTML = bws.map((b) => `<option value="${b}" ${Math.abs(b - rf.rx_bw) < 1 ? 'selected' : ''}>${L.fmtSI(b, 'Hz', 3)}</option>`).join('');
    q('[data-sd-rf="gain_mode"]').innerHTML = m.gain_modes.map((g) => `<option value="${g.value}" ${g.value === rf.gain_mode ? 'selected' : ''}>${L.esc(g.label)}</option>`).join('');
    const g = q('[data-sd-rf="gain"]');
    g.min = m.gain_range[0]; g.max = m.gain_range[1];
    if (document.activeElement !== g) g.value = rf.gain;
    q('[data-sd-gainv]').textContent = `${Math.round(rf.gain)} dB`;
    q('.sd-gainrow').classList.toggle('sd-dim', rf.gain_mode !== 'manual');
    q('[data-sd-rf="rf_port"]').innerHTML = m.ports.map((p) => `<option value="${p}" ${p === rf.rf_port ? 'selected' : ''}>${p}</option>`).join('');
    const off = m.conv_offset || 0;
    q('[data-sd-rfhint]').textContent = `调谐范围 ${MHz(m.lo_range[0])}–${MHz(m.lo_range[1])} MHz${off ? `（含上变频器偏移 ${MHz(off)} MHz）` : ''}；`
      + '随板天线 700–2700 MHz，其它频段须换天线。实测 USB 网卡连续吞吐约 5 MS/s。';
    qa('[data-sd-preset]').forEach((b) => {
      const p = PRESETS[+b.dataset.sdPreset];
      const ok = p.f >= m.lo_range[0] && p.f <= m.lo_range[1];
      b.disabled = !ok;
      b.title = ok ? '' : (p.f < 70e6 && !off ? '需要外接上变频器（连接设置里填偏移）' : '超出当前调谐范围：在「设备信息 → 调谐范围」扩展');
    });
    renderTune();
    renderTx();
    renderListen();
  }

  function renderTx() {
    const rf = S.rf, m = S.meta;
    if (!online() || !rf || !m) return;
    const en = !!rf.tx_enable;
    const cb = q('[data-sd-txen]');
    cb.checked = en;
    q('[data-sd-txbody]').classList.toggle('sd-dim', !en);
    q('[data-sd-lorow]').classList.toggle('hidden', S.txKind === 'cw');
    const txl = q('[data-sd-tx="tx_lo"]'), txa = q('[data-sd-tx="tx_atten"]');
    if (!txl.dataset.edited && document.activeElement !== txl) txl.value = MHz(rf.tx_lo);
    if (!txa.dataset.edited && document.activeElement !== txa) txa.value = rf.tx_atten;
    const bws = [...new Set([200e3, 500e3, 1e6, 2e6, 5e6, 10e6, 18e6, 20e6, 40e6, 56e6, rf.tx_bw].filter((x) => x))].sort((a, b) => a - b);
    if (!q('[data-sd-tx="tx_bw"]').dataset.edited) q('[data-sd-tx="tx_bw"]').innerHTML = bws.map((b) => `<option value="${b}" ${Math.abs(b - rf.tx_bw) < 1 ? 'selected' : ''}>${L.fmtSI(b, 'Hz', 3)}</option>`).join('');
    const ports = m.tx_ports || [];
    q('[data-sd-txportrow]').classList.toggle('hidden', !ports.length);
    if (!q('[data-sd-tx="tx_port"]').dataset.edited) q('[data-sd-tx="tx_port"]').innerHTML = ports.map((x) => `<option value="${x}" ${x === rf.tx_port ? 'selected' : ''}>${x}</option>`).join('');
    const dds = rf.dds, buf = rf.txbuf;
    const st = q('[data-sd-txstate]');
    let text = '关闭';
    if (buf) text = `发射中 · ${buf.label} · 中心 ${MHz(rf.tx_lo)} MHz · ${buf.peak_dbfs} dBFS`;
    else if (dds && dds.on) text = `发射中 · ${MHz(rf.tx_lo + dds.freq)} MHz${dds.freq2 ? ` 和 ${MHz(rf.tx_lo + dds.freq2)} MHz` : ''} ${dds.scale_db} dBFS`;
    st.textContent = text;
    q('[data-sd-rxtxstate]').textContent = text;
    st.classList.toggle('on', text !== '关闭');
    qa('[data-sd-txkinds] button').forEach((b) => {
      const k = TX_KINDS.find((x) => x.v === b.dataset.v);
      b.classList.toggle('active', k.v === S.txKind);
      const available = k.src !== 'buf' || (m.tx_buffer && m.tx_waves?.[k.v]);
      b.disabled = !en || !available;
      b.title = k.src === 'buf' && !m.tx_buffer ? '固件没有 DMA 发射通道' : '';
    });
    renderTxParams();
    q('[data-sd-txbody]').querySelectorAll('input, select').forEach(el => { el.disabled = !en; });
    const selected = TX_KINDS.find(k => k.v === S.txKind);
    q('[data-sd="txon"]').disabled = !en || (selected.src === 'buf' && !m.tx_buffer) || (S.txKind === 'iq' && !S.txIQ);
    q('[data-sd="txoff"]').disabled = !en || !(buf || dds?.on);
    const info = [];
    info.push(`射频 = 发射本振 + 基带频率；采样率 ${L.fmtSI(rf.fs, 'S/s', 4)}，基带范围 ±${L.fmtSI(rf.fs / 2, 'Hz', 3)}。`);
    if (rf.tx_atten < 10) info.push('<span class="warn-text">发射衰减低于 10 dB，输出接近满功率。</span>');
    if (buf?.repeat_hz) info.push(`实际重复频率 ${L.fmtSI(buf.repeat_hz, 'Hz', 6)}，每周期 ${buf.source_samples} 点。`);
    if (buf?.duty_pct != null) info.push(`实际占空比 ${Number(buf.duty_pct.toPrecision(5))}%。`);
    if (buf) info.push(`循环缓冲区 ${buf.samples} 点（${L.fmtSI(buf.period_s, 's', 3)}），有效值 ${buf.rms_dbfs} dBFS。`);
    q('[data-sd-txinfo]').innerHTML = info.join(' ');
  }

  function renderTxParams() {
    const box = q('[data-sd-txparams]');
    if (box.dataset.kind === S.txKind) return;
    box.dataset.kind = S.txKind;
    S.txIQ = null;
    const amp = (key, val, label = '幅度') => `<div class="form-row wide"><label>${label}</label><div class="vn-unit"><input type="number" data-sd-txp="${key}" value="${val}" min="-60" max="0" step="1"><span>dBFS</span></div></div>`;
    const fr = (key, val, label, unit = 'Hz') => `<div class="form-row wide"><label>${label}</label><div class="vn-unit"><input type="text" data-sd-txp="${key}" value="${val}" spellcheck="false"><span>${unit}</span></div></div>`;
    const k = S.txKind;
    if (k === 'preset' || k === 'pulse') {
      let shape;
      if (k === 'preset') {
        const groups = new Map();
        for (const [id, preset] of Object.entries(S.meta.tx_presets || {})) {
          if (!groups.has(preset.group)) groups.set(preset.group, []);
          groups.get(preset.group).push(`<option value="${L.esc(id)}"${id === 'triangle' ? ' selected' : ''}>${L.esc(preset.label)}</option>`);
        }
        shape = '<label class="form-row wide">基带波形<select data-sd-txp="preset">' +
          [...groups].map(([group, opts]) => `<optgroup label="${L.esc(group)}">${opts.join('')}</optgroup>`).join('') + '</select></label>';
      } else shape = fr('duty', '25', '高电平占空比', '%');
      box.innerHTML = shape + fr('freq', '10k', '重复频率') + amp('scale_db', -12, '峰值') +
        '<p class="hint">波形送入 I 路，Q 路为零。重复频率按整周期采样点数取整。</p>';
      return;
    }
    if (k === 'iq') {
      box.innerHTML = '<label class="form-row wide">采样文件<input type="file" data-sd-iqfile accept=".iq,.bin,.sc16,.csv"></label>' +
        '<p class="hint" data-sd-iqstatus>二进制使用小端 int16，按 I、Q 交错排列。CSV 可用 I 或 I,Q 列，数据范围 −1 至 1。按当前采样率循环播放。</p>' + amp('scale_db', -12, '峰值');
      return;
    }
    box.innerHTML = k === 'cw' ? fr('rf', MHz(S.rf.tx_lo + (S.rf.dds?.on ? S.rf.dds.freq : 0)), '输出射频', 'MHz') + amp('scale_db', -30)
      : k === 'tone' ? fr('freq', '1M', '基带频率') + amp('scale_db', -30)
      : k === 'two' ? fr('freq', '1M', '频率 1') + fr('freq2', '1.1M', '频率 2') + amp('scale_db', -12, '每音幅度')
        : k === 'comb' ? fr('bw', '1M', '总带宽') + fr('spacing', '50k', '谱线间隔') + amp('scale_db', -6, '峰值')
          : k === 'noise' ? fr('bw', '1M', '噪声带宽') + amp('scale_db', -6, '峰值')
            : fr('bw', '1M', '扫频宽度') + fr('period', '1m', '周期', 's') + amp('scale_db', -6, '峰值');
  }

  function renderTune() {
    const m = S.meta;
    const box = q('[data-sd-tune]');
    if (!m || !m.lo_range_hw) { box.innerHTML = '<p class="hint">连接后显示。</p>'; return; }
    const ext = m.tuning_mode === 'extended';
    const off = m.conv_offset || 0;
    box.innerHTML = `
      <div class="sd-tune-row"><b class="mono">${MHz(m.lo_range_hw[0])}–${MHz(m.lo_range_hw[1])} MHz</b>
        <span class="sd-badge ${ext ? 'on' : ''}">${ext ? '已扩展（AD9364 模式）' : '出厂默认（AD9363）'}</span></div>
      ${off ? `<div class="hint" style="margin:2px 0 0">上变频器偏移 ${MHz(off)} MHz → 可收 ${MHz(m.lo_range[0])}–${MHz(m.lo_range[1])} MHz</div>` : ''}
      <div class="btn-row" style="margin-top:6px">
        ${ext ? '<button type="button" class="btn btn-sm" data-sd="tune-default">恢复出厂 325–3800 MHz</button>'
    : '<button type="button" class="btn btn-sm btn-warn" data-sd="tune-ext">扩展到 70–6000 MHz</button>'}
        <button type="button" class="btn btn-ghost btn-sm" data-sd="tune-read">读取板子设置</button>
      </div>
      <p class="hint" data-sd-tuneinfo style="margin:4px 0 0">10–70 MHz 需外接上变频器，在「连接设置 → 上变频器偏移」填写。</p>`;
  }

  async function setTuning(mode, btn) {
    const ext = mode === 'extended';
    const text = ext
      ? '将按指南附录 E 修改板子的 U-Boot 环境变量（attr_name / attr_val / compatible = ad9364）并重启，扩展到约 70–6000 MHz。扩展频段不在产品规格内。修改前会把完整的 fw_printenv 备份到 data/sdr/。板子重启约 30 秒，期间接收和终端会断开。'
      : '将删除附录 E 的三个环境变量并重启，恢复出厂 325–3800 MHz。板子重启约 30 秒。';
    if (!(await L.confirm(text, { title: ext ? '扩展调谐范围' : '恢复出厂调谐范围', ok: ext ? '扩展并重启' : '恢复并重启' }))) return;
    if (S.running) stopStream();
    const r = await L.run(btn, () => L.post('/api/sdr/tuning', { mode, confirm: true }, { timeout: 90000 }));
    if (r) L.toast(`已写入，板子重启中，约 30 秒后自动重连${r.backup ? `（备份：${r.backup.split('/').slice(-2).join('/')}）` : ''}`, 'ok');
  }

  async function readTuning(btn) {
    const r = await L.run(btn, () => L.api('/api/sdr/tuning', { timeout: 30000 }));
    if (!r) return;
    const env = Object.entries(r.env).map(([k, v]) => `${k}=${v === null ? '（未定义）' : v}`).join('，');
    q('[data-sd-tuneinfo]').textContent = `板子环境变量：${env}。${r.pending_reboot ? '已写入但尚未重启生效。' : ''}`;
  }

  function baseLo() { return S.replay && S.specInfo ? S.specInfo.lo : S.rf ? S.rf.rx_lo : null; }   // 回放时以录制的本振为准
  function listenFreq() { const lo = baseLo(); return lo !== null ? lo + (S.dsp.offset || 0) : null; }

  function bwRange() {
    const m = S.dsp.mode, lim = (S.meta && S.meta.bw_limits && S.meta.bw_limits[m]) || [100, 2e6];
    const fs = S.rf ? S.rf.fs : 2.4e6;
    return [lim[0], Math.max(lim[0], Math.min(lim[1], 0.8 * fs))];
  }
  function curBw() {
    const m = S.dsp.mode;
    if (S.dsp.bw) return S.dsp.bw;
    if (m === 'off') return S.sigBw || 12.5e3;
    return (S.meta && S.meta.default_bw && S.meta.default_bw[m]) || 10e3;
  }

  // 信道功率：把监听带宽内的频谱（Blackman 窗、按满幅正弦归一化）功率相加再除以窗的等效噪声带宽
  function measureSignal() {
    if (!S.specInfo || !S.specAvg || baseLo() === null) { S.sig = null; return; }
    const { lo, fs, n } = S.specInfo;
    const pb = passband() || sigBand();
    if (!pb) { S.sig = null; return; }
    const binF = (i) => lo - fs / 2 + (i + 0.5) * fs / n;
    let i0 = Math.floor((pb[0] - (lo - fs / 2)) / fs * n), i1 = Math.ceil((pb[1] - (lo - fs / 2)) / fs * n) - 1;
    i0 = Math.max(0, i0); i1 = Math.min(n - 1, Math.max(i0, i1));
    let sum = 0, pk = -Infinity, pkF = null;
    const src = S.spec || S.specAvg;
    for (let i = i0; i <= i1; i++) {
      sum += Math.pow(10, S.specAvg[i] / 10);
      if (src[i] > pk) { pk = src[i]; pkF = binF(i); }
    }
    const power = 10 * Math.log10(sum / ENBW_BLACKMAN + 1e-20);
    S.sig = { power, peak: pk, peakF: pkF, bw: pb[1] - pb[0] };
  }

  function renderSignal() {
    const g = S.sig;
    const el = q('[data-sd-sig]'), el2 = q('[data-sd-sig2]');
    if (!g || !(S.running || S.replay)) { el.textContent = '—'; el2.textContent = '—'; return; }
    el.innerHTML = `<b>${g.power.toFixed(1)}</b> dBFS`;
    el.title = `监听带宽 ${L.fmtSI(g.bw, 'Hz', 3)} 内信道功率 ${g.power.toFixed(1)} dBFS；带内峰值 ${g.peak.toFixed(1)} dBFS @ ${MHz(g.peakF)} MHz`;
    el2.textContent = `${g.power.toFixed(1)} dBFS（${L.fmtSI(g.bw, 'Hz', 3)} 内） · 峰值 ${g.peak.toFixed(1)} dBFS`;
    if (S.dsp.mode === 'off') renderStat();
  }

  function renderListen() {
    const f = listenFreq();
    const el = q('[data-sd-listen]');
    el.textContent = f ? `${MHz(f)} MHz` : '—';
    el.classList.toggle('on', S.dsp.mode !== 'off');
    const li = q('[data-sd-f="listen"]');
    if (f && document.activeElement !== li) li.value = MHz(f);
    const bw = q('[data-sd-f="bw"]');
    if (document.activeElement !== bw) bw.value = S.dsp.bw ? L.fmtSI(S.dsp.bw, '', 4).trim() : '';
    bw.placeholder = S.meta && S.meta.default_bw && S.meta.default_bw[S.dsp.mode] ? `默认 ${L.fmtSI(S.meta.default_bw[S.dsp.mode], 'Hz', 3).replace('Hz', '')}` : '例如 12.5k';
    const md = S.dsp.mode;
    const cur = curBw();
    q('[data-sd-bwchips]').innerHTML = (BW_CHIPS[md] || []).filter((v) => v <= bwRange()[1] * 1.0001)
      .map((v) => `<button type="button" class="chip ${Math.abs(v - cur) < 0.5 ? 'active' : ''}" data-sd-bw="${v}">${L.fmtSI(v, 'Hz', 3).replace(' ', '')}</button>`).join('');
    const [b0, b1] = bwRange();
    q('[data-sd-bwhint]').textContent = md === 'off' ? `解调关闭时带宽只用于信号强度测量（当前 ${L.fmtSI(cur, 'Hz', 3)}）`
      : `可设 ${L.fmtSI(b0, 'Hz', 3)} ~ ${L.fmtSI(b1, 'Hz', 3)}（受当前采样率限制），当前 ${L.fmtSI(cur, 'Hz', 4)}`;
    qa('[data-sd-modes] button').forEach((b) => b.classList.toggle('active', b.dataset.v === S.dsp.mode));
    const sq = q('[data-sd-f="squelch"]');
    sq.value = S.dsp.squelch === null || S.dsp.squelch === undefined ? -100 : S.dsp.squelch;
    q('[data-sd-sqv]').textContent = S.dsp.squelch === null || S.dsp.squelch === undefined ? '关' : `${S.dsp.squelch} dB`;
    q('[data-sd-f="volume"]').value = S.view.volume;
    q('[data-sd-volv]').textContent = `${Math.round(S.view.volume * 100)}%`;
    const lb = q('[data-sd="listen"]');
    lb.classList.toggle('active', A.on);
    lb.querySelector('span').textContent = A.on ? '停止监听' : '耳机监听';
  }

  function renderToolbar() {
    q('[data-sd-v="fft_size"]').value = S.dsp.fft_size;
    q('[data-sd-v="avg"]').value = S.dsp.avg;
    q('[data-sd-v="time_points"]').value = S.dsp.time_points || 1024;
    q('[data-sd-view="smooth"]').value = S.view.smooth;
    qa('[data-sd-zoom] button').forEach((b) => b.classList.toggle('active', +b.dataset.v === S.view.zoom));
    qa('[data-sd-timemode] button').forEach((b) => b.classList.toggle('active', b.dataset.v === S.view.timeMode));
    q('[data-sd-chip="peak"]').classList.toggle('active', S.view.peak);
    q('[data-sd-chip="auto"]').classList.toggle('active', S.view.auto);
    q('[data-sd-rangebox]').classList.toggle('sd-dim', S.view.auto);
    for (const k of ['min', 'max']) { const el = q(`[data-sd-view="${k}"]`); if (document.activeElement !== el) el.value = Math.round(S.view[k]); }
  }

  function renderRun() {
    const b = q('[data-sd="run"]');
    b.textContent = S.running ? '停止接收' : '开始接收';
    b.classList.toggle('btn-primary', !S.running);
  }

  function renderStat() {
    const st = S.stat || {};
    const rate = q('[data-sd-rate]');
    if (S.running && st.rate) {
      const ok = !S.rf || st.rate > S.rf.fs * 0.95;
      rate.innerHTML = `<span class="${ok ? '' : 'warn-text'}">实收 ${(st.rate / 1e6).toFixed(2)} MS/s${ok ? '' : '（跟不上，降低采样率）'}</span>`;
    } else rate.textContent = S.running ? '启动中…' : '';
    let lv = st.level;
    if ((lv === null || lv === undefined) && S.sig && (S.running || S.replay)) lv = S.sig.power;
    const m = q('[data-sd-meter]');
    const pct = lv === null || lv === undefined ? 0 : Math.max(0, Math.min(100, (lv + 100)));
    m.style.width = pct + '%';
    m.classList.toggle('open', lv !== null && lv !== undefined && (S.dsp.squelch === null || S.dsp.squelch === undefined || lv >= S.dsp.squelch));
    q('[data-sd-level]').textContent = lv === null || lv === undefined ? '—' : `${lv.toFixed(1)} dBFS`;
  }

  function renderInfo() {
    const i = S.info || {};
    const s = S.sensors || {};
    const rows = [
      ['型号', i.hw_model], ['射频芯片', (i.chip || '').toUpperCase()], ['固件', i.fw], ['序列号', i.serial],
      ['内核', i.kernel], ['iiod', i.iiod],
      ['射频芯片温度', s.phy_temp !== undefined && s.phy_temp !== null ? `${s.phy_temp} °C` : null],
      ['Zynq 温度', s.xadc_temp !== undefined ? `${s.xadc_temp} °C` : null],
      ['VCCINT', s.vccint !== undefined ? `${s.vccint.toFixed(3)} V` : null],
      ['VCCAUX', s.vccaux !== undefined ? `${s.vccaux.toFixed(3)} V` : null],
      ['VCCBRAM', s.vccbram !== undefined ? `${s.vccbram.toFixed(3)} V` : null],
      ['RSSI', s.rssi !== undefined && s.rssi !== null ? `${s.rssi} dB` : null],
    ].filter((r) => r[1]);
    const rs = q('[data-sd-rssi]');
    if (rs) rs.textContent = s.rssi !== undefined && s.rssi !== null ? `${s.rssi} dB（芯片读数，越小越强）` : '—';
    q('[data-sd-info]').innerHTML = rows.length ? rows.map(([k, v]) => `<dt>${k}</dt><dd class="mono">${L.esc(String(v))}</dd>`).join('')
      : '<dd class="hint">连接后显示。</dd>';
  }

  // ------------------------------------------------------------------
  // 数据流
  // ------------------------------------------------------------------
  async function startStream() {
    if (S.abort) return;
    if (S.replay) exitReplay();
    if (S.rf && S.meta && S.meta.stream_limit && S.rf.fs > S.meta.stream_limit) {
      const was = S.rf.fs;
      if (!(await applyRF({ fs: 2.4e6, rx_bw: 2e6 }))) return;
      L.toast(`采样率 ${(was / 1e6).toFixed(2)} MS/s 超过 USB 连续吞吐（约 5 MS/s），已改为 2.4 MS/s`, 'info');
    }
    if (S.abort) return;
    const ctrl = new AbortController();
    S.abort = ctrl;
    let resp;
    try {
      resp = await fetch('/api/sdr/stream', { signal: ctrl.signal, cache: 'no-store' });
    } catch (e) { S.abort = null; if (e.name !== 'AbortError') L.toast('接收失败：' + e.message, 'error'); return; }
    if (!resp.ok) {
      S.abort = null;
      const j = await resp.json().catch(() => ({}));
      L.toast(j.error || `接收失败（${resp.status}）`, 'error');
      return;
    }
    S.running = true;
    S.stat = null;
    renderRun();
    const reader = resp.body.getReader();
    let pend = new Uint8Array(0);
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        let buf;
        if (pend.length) { buf = new Uint8Array(pend.length + value.length); buf.set(pend); buf.set(value, pend.length); } else buf = value;
        let off = 0;
        while (buf.length - off >= 8) {
          const dv = new DataView(buf.buffer, buf.byteOffset + off, 8);
          const type = dv.getUint8(0), len = dv.getUint32(4, true);
          if (buf.length - off - 8 < len) break;
          onFrame(type, buf.slice(off + 8, off + 8 + len));
          off += 8 + len;
        }
        pend = off < buf.length ? buf.slice(off) : new Uint8Array(0);
      }
    } catch (e) {
      if (e.name !== 'AbortError') L.toast('接收中断：' + e.message, 'error');
    } finally {
      if (S.abort === ctrl) S.abort = null;
      S.running = false;
      renderRun();
      renderStat();
    }
  }

  function stopStream() {
    if (S.abort) S.abort.abort();
    S.abort = null;
  }

  function onFrame(type, p) {
    const dv = new DataView(p.buffer, p.byteOffset, p.byteLength);
    if (type === 1) {
      const lo = dv.getFloat64(0, true), fs = dv.getFloat64(8, true), n = dv.getUint32(16, true);
      const spec = new Float32Array(p.buffer.slice(p.byteOffset + 20, p.byteOffset + 20 + n * 4));
      if (S.replay) return;
      if (S.wrec) recordRow(lo, fs, n, spec);
      ingestSpectrum(lo, fs, n, spec);
    } else if (type === 2) {

      const fs = dv.getFloat64(0, true), n = dv.getUint32(8, true);
      S.time = new Int16Array(p.buffer.slice(p.byteOffset + 12, p.byteOffset + 12 + n * 4));
      S.timeFs = fs;
    } else if (type === 3) {
      const rate = dv.getUint32(0, true), n = dv.getUint32(4, true);
      playAudio(new Int16Array(p.buffer.slice(p.byteOffset + 8, p.byteOffset + 8 + n * 2)), rate);
    } else if (type === 5) {
      const rate = dv.getUint32(0, true), n = dv.getUint32(4, true);
      playAudio2(new Int16Array(p.buffer.slice(p.byteOffset + 8, p.byteOffset + 8 + n * 2)), rate);
    } else if (type === 4) {
      let j;
      try { j = JSON.parse(new TextDecoder().decode(p)); } catch (_) { return; }
      if (j.keepalive) return;
      if (j.error) { L.toast(j.error, 'error'); return; }
      if (j.stopped) return;
      S.stat = j;
      renderStat();
      renderSecondStat();
    }
  }

  function ingestSpectrum(lo, fs, n, spec, draw = true) {
      const changed = !S.specInfo || S.specInfo.n !== n || S.specInfo.lo !== lo || S.specInfo.fs !== fs;
      S.specInfo = { lo, fs, n };
      if (changed || !S.specAvg) { S.specAvg = Float32Array.from(spec); S.peak = Float32Array.from(spec); } else {
        const a = S.view.smooth;
        for (let i = 0; i < n; i++) {
          S.specAvg[i] = a * S.specAvg[i] + (1 - a) * spec[i];
          if (spec[i] > S.peak[i]) S.peak[i] = spec[i]; else S.peak[i] -= 0.05;
        }
      }
      S.spec = spec;
      measureSignal();
      renderSignal();
      if (S.view.auto) autoRange();
      if (!(S.stat && S.stat.watch && !S.replay)) pushWaterfall(changed);         // 双频守候时本振来回切换，瀑布图暂停
      if (draw) requestDraw();
  }

  function autoRange() {
    const s = S.specAvg;
    if (!s) return;
    const sorted = Float32Array.from(s).sort();
    const floor = sorted[Math.floor(sorted.length * 0.3)];
    const top = sorted[sorted.length - 1];
    const lo = floor - 12, hi = Math.max(top + 6, floor + 45);
    S.view.min += (lo - S.view.min) * 0.1;
    S.view.max += (hi - S.view.max) * 0.1;
  }

  // ------------------------------------------------------------------
  // 瀑布图
  // ------------------------------------------------------------------
  function buildLut() {
    const stops = [[0, [0, 0, 20]], [0.2, [0, 20, 120]], [0.45, [0, 150, 200]], [0.65, [40, 210, 80]],
      [0.82, [250, 220, 30]], [0.93, [250, 90, 20]], [1, [255, 255, 255]]];
    const lut = new Uint8Array(256 * 3);
    for (let i = 0; i < 256; i++) {
      const x = i / 255;
      let k = 0;
      while (k < stops.length - 2 && x > stops[k + 1][0]) k++;
      const [x0, c0] = stops[k], [x1, c1] = stops[k + 1];
      const t = (x - x0) / (x1 - x0);
      for (let c = 0; c < 3; c++) lut[i * 3 + c] = Math.round(c0[c] + (c1[c] - c0[c]) * t);
    }
    S.lut = lut;
  }

  function pushWaterfall(reset) {
    const n = S.specInfo.n;
    const W = Math.min(n, 2048), H = 320;
    if (!S.wf || reset || S.wfW !== W) {
      S.wf = document.createElement('canvas');
      S.wf.width = W; S.wf.height = H;
      S.wfW = W;
      const c = S.wf.getContext('2d');
      c.fillStyle = '#000014'; c.fillRect(0, 0, W, H);
    }
    const c = S.wf.getContext('2d');
    c.drawImage(S.wf, 0, 0, W, H - 1, 0, 1, W, H - 1);
    const row = c.createImageData(W, 1);
    const k = n / W, lo = S.view.min, span = Math.max(1, S.view.max - S.view.min);
    const src = S.spec;
    for (let x = 0; x < W; x++) {
      let v = -999;
      const a = Math.floor(x * k), b = Math.max(a + 1, Math.floor((x + 1) * k));
      for (let i = a; i < b; i++) if (src[i] > v) v = src[i];
      const idx = Math.max(0, Math.min(255, Math.round((v - lo) / span * 255))) * 3;
      row.data[x * 4] = S.lut[idx]; row.data[x * 4 + 1] = S.lut[idx + 1]; row.data[x * 4 + 2] = S.lut[idx + 2]; row.data[x * 4 + 3] = 255;
    }
    c.putImageData(row, 0, 0);
  }

  // ------------------------------------------------------------------
  // 绘图
  // ------------------------------------------------------------------
  function requestDraw() {
    if (!S.visible || S.raf) return;
    S.raf = requestAnimationFrame(() => { S.raf = 0; draw(); });
  }

  function viewSpan() {
    const { lo, fs } = S.specInfo;
    const span = fs / S.view.zoom;
    let c = S.view.zoom > 1 ? listenFreq() || lo : lo;
    c = Math.max(lo - fs / 2 + span / 2, Math.min(lo + fs / 2 - span / 2, c));
    return [c - span / 2, c + span / 2];
  }

  function sigBand() { if (S.stat && S.stat.watch && !S.replay) return null; const f = listenFreq(), bw = curBw(); return f ? [f - bw / 2, f + bw / 2] : null; }

  function passband() {
    if (S.stat && S.stat.watch && !S.replay) return null;                  // 守候时由横幅显示当前频率
    const f = listenFreq();
    const m = S.dsp.mode;
    if (!f || m === 'off') return null;
    const bw = S.dsp.bw || (S.meta && S.meta.default_bw && S.meta.default_bw[m]) || 10e3;
    if (m === 'usb') return [f + 200, f + 200 + bw];
    if (m === 'lsb') return [f - 200 - bw, f - 200];
    return [f - bw / 2, f + bw / 2];
  }

  function draw() {
    drawSpec();
    drawWf();
    drawTime();
  }

  function axisFreqs(f0, f1, w) {
    const span = f1 - f0;
    const raw = span / Math.max(2, Math.floor(w / 110));
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw) || 10 * p;
    const out = [];
    for (let f = Math.ceil(f0 / step) * step; f <= f1; f += step) out.push(f);
    return { out, step };
  }

  function drawSpec() {
    const cv = q('[data-sd-spec]');
    const { ctx, w, h } = L.fitCanvas(cv);
    const grid = L.cssVar('--grid'), muted = L.cssVar('--muted');
    ctx.clearRect(0, 0, w, h);
    const padB = 18;
    const ph = h - padB;
    if (!S.specInfo || !S.specAvg) {
      ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.font = '13px system-ui, sans-serif';
      ctx.fillText(online() ? '点击「开始接收」' : '设备未连接', w / 2, h / 2);
      ctx.textAlign = 'left';
      return;
    }
    const [f0, f1] = viewSpan();
    const { lo, fs, n } = S.specInfo;
    const fx = (f) => (f - f0) / (f1 - f0) * w;
    const lo_db = S.view.min, hi_db = S.view.max;
    const yy = (v) => (1 - (v - lo_db) / (hi_db - lo_db)) * ph;
    // 网格
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.beginPath();
    const dbStep = (hi_db - lo_db) > 80 ? 20 : 10;
    ctx.fillStyle = muted; ctx.font = `10.5px ${L.cssVar('--mono')}`;
    for (let v = Math.ceil(lo_db / dbStep) * dbStep; v <= hi_db; v += dbStep) {
      const y = Math.round(yy(v)) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y);
    }
    const { out: ticks, step } = axisFreqs(f0, f1, w);
    for (const f of ticks) { const x = Math.round(fx(f)) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, ph); }
    ctx.stroke();
    for (let v = Math.ceil(lo_db / dbStep) * dbStep; v <= hi_db; v += dbStep) ctx.fillText(`${v}`, 3, yy(v) - 2);
    ctx.textAlign = 'center';
    const dec = step >= 1e6 ? 1 : step >= 1e5 ? 2 : step >= 1e4 ? 3 : step >= 1e3 ? 4 : 5;
    for (const f of ticks) ctx.fillText((f / 1e6).toFixed(dec), fx(f), h - 5);
    ctx.textAlign = 'right';
    ctx.fillStyle = L.cssVar('--ink-2') || muted;
    ctx.fillText('MHz', w - 3, h - 5);
    ctx.fillStyle = muted;
    ctx.fillText('dBFS', w - 3, 11);
    ctx.textAlign = 'left';
    // 通带（解调关闭时为信号强度测量带宽）
    const pb = passband() || sigBand();
    if (pb) {
      ctx.fillStyle = S.dsp.mode === 'off' ? 'rgba(90, 169, 230, 0.10)' : 'rgba(242, 197, 34, 0.13)';
      ctx.fillRect(fx(pb[0]), 0, Math.max(2, fx(pb[1]) - fx(pb[0])), ph);
    }
    const pb2 = vfo2Band();
    if (pb2) {
      ctx.fillStyle = 'rgba(62, 196, 230, 0.16)';
      ctx.fillRect(fx(pb2[0]), 0, Math.max(2, fx(pb2[1]) - fx(pb2[0])), ph);
      ctx.fillStyle = 'rgba(62, 196, 230, 0.95)'; ctx.font = `bold 11px ${L.cssVar('--mono')}`;
      ctx.fillText('2', fx((pb2[0] + pb2[1]) / 2) - 3, 12);
    }
    if (S.stat && S.stat.watch) {
      const wch = S.stat.watch;
      ctx.fillStyle = 'rgba(62, 196, 230, 0.95)'; ctx.font = `12px system-ui, sans-serif`;
      ctx.fillText(`双频守候：当前 ${wch.cur.toUpperCase()} ${MHz(wch.freq)} MHz（${wch.open ? '有信号' : '轮换中'}）· 瀑布图暂停`, 50, 14);
    }
    // 曲线
    const i0 = Math.max(0, Math.floor((f0 - (lo - fs / 2)) / fs * n)), i1 = Math.min(n, Math.ceil((f1 - (lo - fs / 2)) / fs * n));
    const binX = (i) => fx(lo - fs / 2 + (i + 0.5) * fs / n);
    const trace = (arr, color, fill) => {
      ctx.beginPath();
      const cols = Math.max(1, w * 1.5);
      const step2 = Math.max(1, Math.floor((i1 - i0) / cols));
      let first = true;
      for (let i = i0; i < i1; i += step2) {
        let v = arr[i];
        for (let j = 1; j < step2 && i + j < i1; j++) if (arr[i + j] > v) v = arr[i + j];
        const x = binX(i + step2 / 2 - 0.5), y = Math.max(0, Math.min(ph, yy(v)));
        if (first) { ctx.moveTo(x, y); first = false; } else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = color; ctx.lineWidth = 1.2; ctx.stroke();
      if (fill) {
        ctx.lineTo(binX(i1 - 1), ph); ctx.lineTo(binX(i0), ph); ctx.closePath();
        ctx.fillStyle = fill; ctx.fill();
      }
    };
    if (S.view.peak && S.peak) trace(S.peak, 'rgba(232, 90, 168, 0.75)');
    trace(S.specAvg, '#36b6e8', 'rgba(54, 182, 232, 0.12)');
    // 监听频率
    const f = listenFreq();
    if (f && S.dsp.mode !== 'off') {
      ctx.strokeStyle = '#f2c522'; ctx.lineWidth = 1.2; ctx.beginPath();
      ctx.moveTo(Math.round(fx(f)) + 0.5, 0); ctx.lineTo(Math.round(fx(f)) + 0.5, ph); ctx.stroke();
    }
    // 悬停
    if (S.hover !== null) {
      const hf = f0 + S.hover * (f1 - f0);
      const bin = Math.round((hf - (lo - fs / 2)) / fs * n - 0.5);
      const v = S.specAvg[Math.max(0, Math.min(n - 1, bin))];
      ctx.strokeStyle = L.cssVar('--ink-2'); ctx.setLineDash([3, 3]); ctx.beginPath();
      ctx.moveTo(Math.round(S.hover * w) + 0.5, 0); ctx.lineTo(Math.round(S.hover * w) + 0.5, ph); ctx.stroke(); ctx.setLineDash([]);
      const tip = q('[data-sd-tip]');
      tip.classList.remove('hidden');
      tip.textContent = `${MHz(hf)} MHz · ${v.toFixed(1)} dBFS`;
      tip.style.left = `${Math.min(w - 170, S.hover * w + 10)}px`;
    } else q('[data-sd-tip]').classList.add('hidden');
  }

  function drawWf() {
    const cv = q('[data-sd-wf]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.fillStyle = '#000014'; ctx.fillRect(0, 0, w, h);
    if (!S.wf || !S.specInfo) return;
    const [f0, f1] = viewSpan();
    const { lo, fs } = S.specInfo;
    const sx = (f0 - (lo - fs / 2)) / fs * S.wfW, sw = (f1 - f0) / fs * S.wfW;
    ctx.imageSmoothingEnabled = S.view.zoom <= 2;
    ctx.drawImage(S.wf, sx, 0, sw, S.wf.height, 0, 0, w, h);
    const pb = passband();
    if (pb) {
      const fx = (f) => (f - f0) / (f1 - f0) * w;
      ctx.strokeStyle = 'rgba(242, 197, 34, 0.8)'; ctx.lineWidth = 1; ctx.setLineDash([4, 4]); ctx.beginPath();
      for (const f of pb) { ctx.moveTo(Math.round(fx(f)) + 0.5, 0); ctx.lineTo(Math.round(fx(f)) + 0.5, h); }
      ctx.stroke(); ctx.setLineDash([]);
    }
  }

  function drawTime() {
    const cv = q('[data-sd-time]');
    const { ctx, w, h } = L.fitCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const grid = L.cssVar('--grid'), muted = L.cssVar('--muted');
    const d = S.time;
    const info = q('[data-sd-timeinfo]');
    if (!d || !d.length) {
      ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.font = '13px system-ui, sans-serif';
      ctx.fillText('接收后显示 I / Q 波形', w / 2, h / 2); ctx.textAlign = 'left';
      info.textContent = '';
      return;
    }
    const n = d.length / 2;
    let pk = 1;
    for (let i = 0; i < d.length; i++) { const a = Math.abs(d[i]); if (a > pk) pk = a; }
    const full = pk > 1500 ? 2048 : Math.pow(2, Math.ceil(Math.log2(pk * 1.15)));
    info.textContent = `${n} 点 · ${L.fmtSI(n / S.timeFs, 's', 3)} · 峰值 ${pk}/2048 码${pk >= 2040 ? '（削顶！）' : ''}`;
    if (S.view.timeMode === 'xy') {
      const s = Math.min(w, h) - 16, cx = w / 2, cy = h / 2;
      ctx.strokeStyle = grid; ctx.beginPath();
      ctx.moveTo(cx - s / 2, cy + 0.5); ctx.lineTo(cx + s / 2, cy + 0.5); ctx.moveTo(cx + 0.5, cy - s / 2); ctx.lineTo(cx + 0.5, cy + s / 2);
      ctx.rect(cx - s / 2, cy - s / 2, s, s); ctx.stroke();
      ctx.fillStyle = 'rgba(54, 182, 232, 0.55)';
      for (let i = 0; i < n; i++) ctx.fillRect(cx + d[2 * i] / full * s / 2 - 1, cy - d[2 * i + 1] / full * s / 2 - 1, 2, 2);
      ctx.fillStyle = muted; ctx.font = `10.5px ${L.cssVar('--mono')}`;
      ctx.fillText(`±${full} 码`, cx - s / 2 + 4, cy - s / 2 + 12);
      return;
    }
    ctx.strokeStyle = grid; ctx.lineWidth = 1; ctx.beginPath();
    for (let j = 1; j < 4; j++) { const y = Math.round(j * h / 4) + 0.5; ctx.moveTo(0, y); ctx.lineTo(w, y); }
    for (let j = 1; j < 10; j++) { const x = Math.round(j * w / 10) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, h); }
    ctx.stroke();
    const tr = (off, color) => {
      ctx.beginPath();
      for (let i = 0; i < n; i++) {
        const x = i / (n - 1) * w, y = h / 2 - d[2 * i + off] / full * (h / 2 - 4);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = color; ctx.lineWidth = 1.3; ctx.stroke();
    };
    tr(0, '#3ec46d');
    tr(1, '#e8524a');
    ctx.font = `11px ${L.cssVar('--mono')}`;
    ctx.fillStyle = '#3ec46d'; ctx.fillText('I（voltage0）', 8, 14);
    ctx.fillStyle = '#e8524a'; ctx.fillText('Q（voltage1）', 110, 14);
    ctx.fillStyle = muted; ctx.fillText(`±${full}`, w - 50, 14);
  }

  // ------------------------------------------------------------------
  // 音频
  // ------------------------------------------------------------------
  // 音频链：第一路 src →（去加重）→ pan1 → gain（总音量）；第二路 src →（去加重）→ g2 → pan2 → gain
  function deemphNode(target) {
    const tau = ((S.meta && S.meta.deemph_us) || 50) * 1e-6;
    const a = Math.exp(-1 / (A.ctx.sampleRate * tau));
    const f = A.ctx.createIIRFilter([1 - a], [1, -a]);
    f.connect(target);
    return f;
  }
  function mainMode() { const w = S.stat && S.stat.watch; return w ? w.mode : S.dsp.mode; }
  function audioChain() {
    if (!A.ctx) return;
    if (A.deemph) { try { A.deemph.disconnect(); } catch (_) { /* ignore */ } }
    if (A.deemph2) { try { A.deemph2.disconnect(); } catch (_) { /* ignore */ } }
    A.deemph = A.deemph2 = null;
    A.chainMode = mainMode();
    if (A.chainMode === 'wfm') { A.deemph = deemphNode(A.pan1); A.input = A.deemph; } else A.input = A.pan1;
    const v2 = S.second.vfo2;
    A.chainMode2 = v2.mode;
    if (v2.mode === 'wfm') { A.deemph2 = deemphNode(A.g2); A.input2 = A.deemph2; } else A.input2 = A.g2;
    const split = S.second.kind === 'vfo' && v2.pan === 'split';
    A.pan1.pan.value = split ? -1 : 0;
    A.pan2.pan.value = split ? 1 : 0;
    A.g2.gain.value = v2.vol;
  }

  async function listenOn() {
    if (!A.ctx) {
      A.ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
      A.gain = A.ctx.createGain();
      A.gain.connect(A.ctx.destination);
      A.pan1 = A.ctx.createStereoPanner(); A.pan1.connect(A.gain);
      A.pan2 = A.ctx.createStereoPanner(); A.pan2.connect(A.gain);
      A.g2 = A.ctx.createGain(); A.g2.connect(A.pan2);
    }
    await A.ctx.resume();
    A.gain.gain.value = S.view.volume;
    audioChain();
    A.on = true;
    A.next = 0; A.next2 = 0;
    if (S.dsp.mode === 'off' && S.second.kind !== 'watch') await setDsp({ mode: guessMode() });
    if (!S.running) startStream();
    renderListen();
  }

  function listenOff() {
    A.on = false;
    if (A.ctx) A.ctx.suspend().catch(() => {});
    renderListen();
  }

  function guessMode() {
    const f = listenFreq() || 0;
    const p = PRESETS.find((x) => Math.abs(x.f - f) < 50e3 && x.mode !== 'off');
    return p ? p.mode : 'nfm';
  }

  function playAudio(pcm, rate) {
    A.rate = rate;
    if (A.rec) {
      A.rec.push(pcm);
      A.recLen += pcm.length;
      if (A.recLen > rate * 600) stopRec();
      else if (A.rec.length % 25 === 0) q('[data-sd-recinfo]').textContent = `录音中 ${(A.recLen / rate).toFixed(0)} s`;
    }
    if (!A.on || !A.ctx || A.ctx.state !== 'running') return;
    const buf = A.ctx.createBuffer(1, pcm.length, rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = A.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(A.input);
    const now = A.ctx.currentTime;
    if (A.next < now + 0.02 || A.next > now + 0.6) A.next = now + 0.15;      // 抖动缓冲 150 ms
    src.start(A.next);
    A.next += pcm.length / rate;
  }

  function playAudio2(pcm, rate) {
    if (!A.on || !A.ctx || A.ctx.state !== 'running' || S.second.kind !== 'vfo') return;
    const buf = A.ctx.createBuffer(1, pcm.length, rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = A.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(A.input2);
    const now = A.ctx.currentTime;
    if (A.next2 < now + 0.02 || A.next2 > now + 0.6) A.next2 = now + 0.15;
    src.start(A.next2);
    A.next2 += pcm.length / rate;
  }

  function startRec() {
    if (S.dsp.mode === 'off') { L.toast('先选择解调方式', 'error'); return; }
    A.rec = []; A.recLen = 0;
    if (!S.running) startStream();
    const b = q('[data-sd="rec"]');
    b.textContent = '■ 停止并保存';
    b.classList.add('btn-warn');
    q('[data-sd-recinfo]').textContent = '录音中…';
  }

  function stopRec() {
    const chunks = A.rec;
    A.rec = null;
    const b = q('[data-sd="rec"]');
    b.textContent = '● 录音';
    b.classList.remove('btn-warn');
    if (!chunks || !A.recLen) { q('[data-sd-recinfo]').textContent = ''; return; }
    const n = A.recLen, rate = A.rate;
    const buf = new ArrayBuffer(44 + n * 2);
    const v = new DataView(buf);
    const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
    w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt '); v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true);
    v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, n * 2, true);
    let o = 44;
    for (const c of chunks) { new Int16Array(buf, o, c.length).set(c); o += c.length * 2; }
    const f = listenFreq();
    const stamp = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
    a.download = `sdr_${f ? MHz(f) + 'MHz_' : ''}${S.dsp.mode}_${stamp}.wav`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    q('[data-sd-recinfo]').textContent = `已保存 ${(n / rate).toFixed(1)} s`;
  }

  // ------------------------------------------------------------------
  // 操作
  // ------------------------------------------------------------------
  async function applyRF(d, btn) {
    const r = await L.run(btn || null, () => L.post('/api/sdr/settings', d, { timeout: 15000 }));
    if (r) { S.rf = r.settings; clampOffset(); renderRF(); requestDraw(); }
    return r;
  }

  function clampOffset() {
    if (!S.rf) return;
    if (Math.abs(S.dsp.offset) > S.rf.fs / 2) setDsp({ offset: 0 });
  }

  let dspTimer = 0, dspPend = {};
  function setDsp(d, delay = 0) {
    Object.assign(S.dsp, d);
    Object.assign(dspPend, d);
    renderListen();
    requestDraw();
    if (d.mode !== undefined && A.ctx) audioChain();
    clearTimeout(dspTimer);
    return new Promise((resolve) => {
      dspTimer = setTimeout(async () => {
        const body = dspPend;
        dspPend = {};
        try { const r = await L.post('/api/sdr/dsp', body); Object.assign(S.dsp, r.dsp); } catch (e) { L.toast(e.message, 'error'); }
        renderListen();
        resolve();
      }, delay);
    });
  }

  async function tuneTo(f) {
    if (!S.rf || !isFinite(f)) return;
    const lo = S.rf.rx_lo, fs = S.rf.fs;
    if (Math.abs(f - lo) < fs * 0.45) { setDsp({ offset: Math.round(f - lo) }); return; }
    const off = S.dsp.mode === 'wfm' ? -250e3 : -200e3;           // 避开中心直流
    const r = await applyRF({ rx_lo: Math.round(f - off) });
    if (r) setDsp({ offset: off });
  }

  async function selftest(loopback, btn) {
    if (loopback && !(S.rf && S.rf.tx_enable)) { L.toast('先在「TX 信号发生器」打开「允许发射」', 'error'); return; }
    const box = q('[data-sd-selftest]');
    if (!loopback) box.innerHTML = '<p class="hint">检测中…（SSH 登录约需几秒）</p>';
    const r = await L.run(btn, () => L.post('/api/sdr/selftest', { loopback }, { timeout: 60000 }));
    if (!r) return;
    S.lastSelftest = r;
    box.innerHTML = `<ul class="sd-checks">${r.items.map((it) => `
      <li class="${it.ok === true ? 'ok' : it.ok === false ? 'bad' : 'manual'}">
        <span class="sd-ck">${it.ok === true ? '✓' : it.ok === false ? '✗' : '○'}</span>
        <div><b>${L.esc(it.title)}</b><span>${L.esc(it.detail || '')}</span></div></li>`).join('')}</ul>
      <p class="sd-verdict ${r.passed ? 'ok' : 'bad'}">${r.passed ? '自动检测项全部通过' : '有未通过的项目，见上方说明'}${loopback ? '' : '（回环需单独测试）'}</p>`;
    const lb = r.loopback;
    q('[data-sd-lbbox]').classList.toggle('hidden', !lb);
    if (lb) drawLoopback(lb);
    if (loopback) { const s = await L.api('/api/sdr/settings').catch(() => null); if (s) { S.rf = s.settings; renderRF(); } }
  }

  function drawLoopback(lb) {
    const cv = q('[data-sd-lb]');
    requestAnimationFrame(() => {
      const { ctx, w, h } = L.fitCanvas(cv);
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = L.cssVar('--grid'); ctx.beginPath(); ctx.moveTo(0, h / 2 + 0.5); ctx.lineTo(w, h / 2 + 0.5); ctx.stroke();
      const full = Math.max(64, ...lb.wave.i.map(Math.abs), ...lb.wave.q.map(Math.abs)) * 1.1;
      for (const [arr, color] of [[lb.wave.i, '#3ec46d'], [lb.wave.q, '#e8524a']]) {
        ctx.beginPath();
        arr.forEach((v, i) => { const x = i / (arr.length - 1) * w, y = h / 2 - v / full * (h / 2 - 3); if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
        ctx.strokeStyle = color; ctx.lineWidth = 1.2; ctx.stroke();
      }
      ctx.fillStyle = L.cssVar('--muted'); ctx.font = `10.5px ${L.cssVar('--mono')}`;
      ctx.fillText(`400 点 · 相位差 ${lb.phase_deg}°`, 6, 12);
    });
  }

  async function setTxEnable(on, cb) {
    if (on && !(await L.confirm('允许后，单音 / 双音 / 任意波形发射、收发回环自检与矢量网络分析可以直接发射，不再逐次确认。请遵守无线电管理规定，优先用馈线和衰减器连接。', { title: '允许发射', ok: '允许发射' }))) { cb.checked = false; return; }
    const r = await L.run(null, () => L.post('/api/sdr/tx/enable', { enable: on, confirm: true }), on ? '已允许发射' : '已禁止发射，发射已停止');
    if (r && r.settings) { S.rf = r.settings; renderRF(); } else cb.checked = !on;
    if (window.SdrVna) window.SdrVna.reload();
  }

  async function loadTxIQ(input) {
    const file = input.files[0], status = q('[data-sd-iqstatus]');
    S.txIQ = null;
    renderTx();
    if (!file) { status.textContent = '请选择采样文件。'; return; }
    status.textContent = '正在读取采样文件…';
    try {
      let blob = file;
      const limit = 1048576;
      if (/\.csv$/i.test(file.name)) {
        if (file.size > 32 * 1024 * 1024) throw Error('CSV 文件最大 32 MiB。');
        const lines = (await file.text()).trim().split(/\r?\n/);
        if (/^\s*i(?:\s*,\s*q)?\s*$/i.test(lines[0])) lines.shift();
        const rows = lines.filter(line => line.trim());
        if (rows.length < 4 || rows.length > limit) throw Error('需要 4 至 1048576 个 IQ 采样点。');
        const data = new DataView(new ArrayBuffer(rows.length * 4));
        const columns = rows[0].split(',').length;
        rows.forEach((line, i) => {
          const cells = line.split(',').map(v => v.trim());
          if (columns > 2 || cells.length !== columns || cells.some(v => !v || !Number.isFinite(Number(v)) || Math.abs(Number(v)) > 1))
            throw Error(`第 ${i+1} 个采样点无效，请填写 −1 至 1 的一列或两列数值。`);
          data.setInt16(4*i, Math.round(Number(cells[0])*32767), true);
          data.setInt16(4*i+2, Math.round(Number(cells[1] || 0)*32767), true);
        });
        blob = new Blob([data.buffer]);
      }
      if (blob.size < 16 || blob.size > limit*4 || blob.size % 4)
        throw Error('需要 4 至 1048576 个 IQ 采样点，每点 4 字节。');
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = () => reject(Error('文件读取失败。'));
        reader.readAsDataURL(blob);
      });
      if (!input.isConnected || input.files[0] !== file) return;
      S.txIQ = encoded;
      status.textContent = `${file.name} · ${blob.size/4} 个 IQ 点，按 I/Q 最大分量归一化至所设峰值。`;
    } catch (e) {
      if (!input.isConnected || input.files[0] !== file) return;
      status.textContent = e.message;
    }
    renderTx();
  }

  async function txStart(btn) {
    const tx = (k) => q(`[data-sd-tx="${k}"]`).value;
    const tp = (k) => { const e = q(`[data-sd-txp="${k}"]`); return e ? e.value : undefined; };
    const k = S.txKind, att = tx('tx_atten').trim(), scale = tp('scale_db').trim();
    const body = { kind: k, tx_atten: Number(att), scale_db: Number(scale), tx_bw: Number(tx('tx_bw')) };
    if (!att || !scale || !Number.isFinite(body.tx_atten) || !Number.isFinite(body.scale_db)) {
      L.toast('请填写有效的发射衰减和幅度', 'error'); return;
    }
    if (tx('tx_port')) body.tx_port = tx('tx_port');
    const frequency = (k === 'cw' ? tp('rf') : tx('tx_lo')).trim();
    const hz = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(frequency) ? Number(frequency)*1e6 : L.parseSI(frequency);
    if (!Number.isFinite(hz) || hz <= 0) { L.toast('请填写有效的射频频率（MHz）', 'error'); return; }
    body[k === 'cw' ? 'rf_hz' : 'tx_lo'] = hz;
    if (k === 'iq') {
      if (!S.txIQ) { L.toast('请先载入采样文件', 'error'); return; }
      body.iq_b64 = S.txIQ;
    }
    if (k === 'preset') body.preset = tp('preset');
    for (const key of ['freq', 'freq2', 'bw', 'spacing', 'period', 'duty']) {
      if (tp(key) === undefined) continue;
      body[key] = L.parseSI(tp(key));
      if (!Number.isFinite(body[key])) { L.toast('请检查波形参数和单位', 'error'); return; }
    }
    const r = await L.run(btn, () => L.post('/api/sdr/tx/generate', body, { timeout: 30000 }), '已开始发射');
    if (r) {
      qa('[data-sd-tx]').forEach(el => { delete el.dataset.edited; });
      S.rf = r.settings;
      renderRF();
    }
  }

  async function txStop(btn) {
    const r = await L.run(btn, () => L.post('/api/sdr/tx/off', {}), '已停止发射');
    if (r) { S.rf = r.settings; renderRF(); }
  }

  // ------------------------------------------------------------------
  // 瀑布图录制 / 保存 / 回放（.sdrwf）
  //   "SDRWF1\0\0" + <I 头长度> + UTF-8 JSON 头 + 逐行：<d 时间 ms><d 本振 Hz><d 采样率><I 点数> + int16[点数]（0.01 dBFS）
  // ------------------------------------------------------------------
  const WF_MAGIC = 'SDRWF1';
  const WF_MAX_BYTES = 400 << 20;

  function recordRow(lo, fs, n, spec) {
    const d = new Int16Array(n);
    for (let i = 0; i < n; i++) d[i] = Math.max(-32768, Math.min(32767, Math.round(spec[i] * 100)));
    S.wrec.rows.push({ t: Date.now(), lo, fs, n, d });
    S.wrec.bytes += 28 + n * 2;
    if (S.wrec.bytes > WF_MAX_BYTES) { L.toast('录制已达 400 MB，自动停止并保存', 'info'); stopWfRec(); return; }
    const now = performance.now();
    if (now - S.wrec.shown > 500) { S.wrec.shown = now; renderWfRec(); }
  }

  function renderWfRec() {
    const b = q('[data-sd="wfrec"]'), info = q('[data-sd-wfrecinfo]');
    b.textContent = S.wrec ? '■ 停止并保存' : '● 录制瀑布图';
    b.classList.toggle('btn-warn', !!S.wrec);
    if (!S.wrec) { info.textContent = ''; return; }
    const r = S.wrec.rows, dur = r.length ? (r[r.length - 1].t - r[0].t) / 1000 : 0;
    info.textContent = `录制中 ${r.length} 行 · ${dur.toFixed(1)} s · ${(S.wrec.bytes / 1048576).toFixed(1)} MB${S.running ? '' : '（未在接收）'}`;
  }

  function startWfRec() {
    S.wrec = { rows: [], bytes: 0, shown: 0, started: new Date() };
    renderWfRec();
    if (!S.running) startStream();
  }

  function stamp(d) {
    const z = (v) => String(v).padStart(2, '0');
    return `${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}_${z(d.getHours())}${z(d.getMinutes())}${z(d.getSeconds())}`;
  }

  function saveBlob(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }

  function stopWfRec() {
    const rec = S.wrec;
    S.wrec = null;
    renderWfRec();
    if (!rec || !rec.rows.length) { L.toast('没有录到频谱（录制时需要在接收）', 'info'); return; }
    const head = new TextEncoder().encode(JSON.stringify({
      version: 1, created: rec.started.toISOString(), rows: rec.rows.length, unit: '0.01 dBFS',
      device: (S.info && S.info.hw_model) || 'NanoSDR', dsp: { mode: S.dsp.mode, offset: S.dsp.offset, bw: S.dsp.bw },
    }));
    const parts = [new TextEncoder().encode(WF_MAGIC + '\0\0'), new Uint32Array([head.length]), head];
    for (const r of rec.rows) {
      const h = new ArrayBuffer(28), dv = new DataView(h);
      dv.setFloat64(0, r.t, true); dv.setFloat64(8, r.lo, true); dv.setFloat64(16, r.fs, true); dv.setUint32(24, r.n, true);
      parts.push(h, r.d);
    }
    saveBlob(new Blob(parts, { type: 'application/octet-stream' }), `sdr_waterfall_${stamp(rec.started)}.sdrwf`);
    L.toast(`已保存 ${rec.rows.length} 行瀑布图`, 'ok');
  }

  function saveWfPng() {
    const sp = q('[data-sd-spec]'), wf = q('[data-sd-wf]');
    if (!S.specInfo) { L.toast('还没有频谱', 'info'); return; }
    const c = document.createElement('canvas');
    c.width = Math.max(sp.width, wf.width); c.height = sp.height + wf.height;
    const ctx = c.getContext('2d');
    ctx.fillStyle = getComputedStyle(document.body).backgroundColor || '#000'; ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(sp, 0, 0); ctx.drawImage(wf, 0, sp.height);
    const { lo, fs } = S.specInfo;
    ctx.fillStyle = '#fff'; ctx.font = `${Math.round(12 * (window.devicePixelRatio || 1))}px monospace`;
    ctx.fillText(`${MHz(lo)} MHz · ${L.fmtSI(fs, 'S/s', 4)} · ${new Date().toLocaleString()}`, 8, sp.height + 18 * (window.devicePixelRatio || 1));
    c.toBlob((b) => b && saveBlob(b, `sdr_waterfall_${stamp(new Date())}.png`), 'image/png');
  }

  function parseWf(buf) {
    const u8 = new Uint8Array(buf);
    if (new TextDecoder().decode(u8.slice(0, 6)) !== WF_MAGIC) throw new Error('不是 .sdrwf 瀑布图文件');
    const dv = new DataView(buf);
    const hl = dv.getUint32(8, true);
    const head = JSON.parse(new TextDecoder().decode(u8.slice(12, 12 + hl)));
    const rows = [];
    let off = 12 + hl;
    while (off + 28 <= buf.byteLength) {
      const t = dv.getFloat64(off, true), lo = dv.getFloat64(off + 8, true), fs = dv.getFloat64(off + 16, true), n = dv.getUint32(off + 24, true);
      off += 28;
      if (off + n * 2 > buf.byteLength || n > 1 << 16) break;
      rows.push({ t, lo, fs, n, d: new Int16Array(buf.slice(off, off + n * 2)) });
      off += n * 2;
    }
    if (!rows.length) throw new Error('文件里没有频谱行');
    return { head, rows };
  }

  async function openReplay(file) {
    let wf;
    try { wf = parseWf(await file.arrayBuffer()); } catch (e) { L.toast(`无法回放：${e.message}`, 'error'); return; }
    if (S.wrec) stopWfRec();
    if (S.running) { stopStream(); if (A.on) listenOff(); }
    S.replay = { ...wf, name: file.name, idx: 0, playing: true, speed: 1, timer: 0 };
    q('[data-sd-replay]').classList.remove('hidden');
    const sk = q('[data-sd-rpseek]');
    sk.max = wf.rows.length - 1; sk.value = 0;
    q('[data-sd-rpspeed]').value = '1';
    seekReplay(0);
    replayTick();
    L.toast(`回放 ${file.name}：${wf.rows.length} 行`, 'ok');
  }

  function rowSpec(r) { const f = new Float32Array(r.n); for (let i = 0; i < r.n; i++) f[i] = r.d[i] / 100; return f; }

  function seekReplay(idx) {
    const R = S.replay; if (!R) return;
    R.idx = Math.max(0, Math.min(R.rows.length - 1, idx));
    S.specInfo = null; S.specAvg = null; S.wf = null;
    for (let i = Math.max(0, R.idx - 319); i <= R.idx; i++) { const r = R.rows[i]; ingestSpectrum(r.lo, r.fs, r.n, rowSpec(r), false); }
    renderReplay();
    requestDraw();
  }

  function replayTick() {
    const R = S.replay; if (!R) return;
    clearTimeout(R.timer);
    if (!R.playing) { renderReplay(); return; }
    if (R.idx >= R.rows.length - 1) { R.playing = false; renderReplay(); return; }
    const dt = (R.rows[R.idx + 1].t - R.rows[R.idx].t) / R.speed;
    R.timer = setTimeout(() => {
      if (S.replay !== R) return;
      R.idx++;
      const r = R.rows[R.idx];
      ingestSpectrum(r.lo, r.fs, r.n, rowSpec(r));
      renderReplay();
      replayTick();
    }, Math.max(4, Math.min(2000, dt)));
  }

  function renderReplay() {
    const R = S.replay; if (!R) return;
    const r = R.rows[R.idx], t0 = R.rows[0].t;
    q('[data-sd="rpplay"]').textContent = R.playing ? '⏸' : '▶';
    q('[data-sd-rpseek]').value = R.idx;
    const d = new Date(r.t);
    q('[data-sd-rptime]').textContent = `${d.toLocaleTimeString()}.${String(d.getMilliseconds()).padStart(3, '0').slice(0, 1)} · +${((r.t - t0) / 1000).toFixed(1)} s · ${R.idx + 1}/${R.rows.length} · ${MHz(r.lo)} MHz`;
  }

  function exitReplay() {
    const R = S.replay; if (!R) return;
    clearTimeout(R.timer);
    S.replay = null;
    S.specInfo = null; S.specAvg = null; S.spec = null; S.wf = null; S.sig = null;
    q('[data-sd-replay]').classList.add('hidden');
    renderSignal();
    requestDraw();
  }

  // 回放时瀑布图悬停显示该行的时间
  function wfRowTime(yFrac) {
    const R = S.replay; if (!R) return null;
    const row = Math.floor(yFrac * 320);
    const i = R.idx - row;
    return i >= 0 ? R.rows[i].t : null;
  }

  // ------------------------------------------------------------------
  // 第二路接收：带内第二路 / 双频守候
  // ------------------------------------------------------------------
  function vfo2Band() {
    const v = S.second.vfo2;
    if (S.second.kind !== 'vfo' || !v.freq) return null;
    const bw = v.bw || (S.meta && S.meta.default_bw && S.meta.default_bw[v.mode]) || 10e3;
    if (v.mode === 'usb') return [v.freq + 200, v.freq + 200 + bw];
    if (v.mode === 'lsb') return [v.freq - 200 - bw, v.freq - 200];
    return [v.freq - bw / 2, v.freq + bw / 2];
  }

  function modeOptions(sel) {
    const ms = ((S.meta && S.meta.modes) || []).filter((x) => x.value !== 'off');
    return ms.map((x) => `<option value="${x.value}" ${x.value === sel ? 'selected' : ''}>${L.esc(x.label)}</option>`).join('');
  }

  function renderSecond() {
    const sc = S.second, v = sc.vfo2, w = sc.watch;
    qa('[data-sd-2kind] button').forEach((b) => b.classList.toggle('active', b.dataset.v === sc.kind));
    q('[data-sd-2vfo]').classList.toggle('hidden', sc.kind !== 'vfo');
    q('[data-sd-2watch]').classList.toggle('hidden', sc.kind !== 'watch');
    const st = q('[data-sd-2state]');
    st.textContent = sc.kind === 'vfo' ? (v.freq ? `第二路 ${MHz(v.freq)} MHz` : '第二路未设频率') : sc.kind === 'watch' ? (S.watchOn ? '守候中' : '未开始') : '关闭';
    st.classList.toggle('on', sc.kind !== 'off' && (sc.kind !== 'watch' || S.watchOn));
    const setv = (sel, val) => { const e = q(sel); if (e && document.activeElement !== e) e.value = val; };
    q('[data-sd-v2="mode"]').innerHTML = modeOptions(v.mode);
    setv('[data-sd-v2="freq"]', v.freq ? MHz(v.freq) : '');
    setv('[data-sd-v2="bw"]', v.bw ? L.fmtSI(v.bw, '', 4).trim() : '');
    setv('[data-sd-v2="squelch"]', v.squelch === null ? -100 : v.squelch);
    q('[data-sd-v2sq]').textContent = v.squelch === null ? '关' : `${v.squelch} dB`;
    setv('[data-sd-v2="pan"]', v.pan);
    setv('[data-sd-v2="vol"]', v.vol);
    q('[data-sd-v2vol]').textContent = `${Math.round(v.vol * 100)}%`;
    const span = S.rf ? `${MHz(S.rf.rx_lo - S.rf.fs * 0.45)}–${MHz(S.rf.rx_lo + S.rf.fs * 0.45)} MHz` : '当前采样带宽';
    q('[data-sd-v2hint]').textContent = `和第一路用同一段采样数据，真正同时收；频率须在 ${span} 内（要更宽就提高采样率）。按住 Shift 点击频谱设置第二路频率。耳机里可以左右分开听。`;
    for (const k of ['a', 'b']) {
      q(`[data-sd-w="${k}.mode"]`).innerHTML = modeOptions(w[k].mode);
      setv(`[data-sd-w="${k}.freq"]`, w[k].freq ? MHz(w[k].freq) : '');
      setv(`[data-sd-w="${k}.squelch"]`, w[k].squelch);
    }
    setv('[data-sd-w="dwell"]', w.dwell); setv('[data-sd-w="hang"]', w.hang); setv('[data-sd-w="priority"]', w.priority || '');
    q('[data-sd="won"]').textContent = S.watchOn ? '更新守候' : '开始守候';
    q('[data-sd="woff"]').disabled = !S.watchOn;
    q('[data-sd-whint]').textContent = '本振在 A、B 两个频率间轮流切换（两个频率可以相距很远），哪边静噪打开就停在哪边，信号消失后按「保持」时间继续轮换；'
      + '设了优先频率时，守在另一路期间每 2 秒回看一次。不是同时接收：换频时会丢几毫秒，两边同时有信号只能听到一边。静噪要设在底噪之上（看右边电平）。';
    renderSecondStat();
  }

  function renderSecondStat() {
    const st = S.stat || {};
    if (S.second.kind === 'vfo') {
      const lv = st.level2;
      const m = q('[data-sd-v2meter]');
      m.style.width = `${lv === null || lv === undefined ? 0 : Math.max(0, Math.min(100, lv + 100))}%`;
      const sq = S.second.vfo2.squelch;
      m.classList.toggle('open', lv !== null && lv !== undefined && (sq === null || lv >= sq));
      q('[data-sd-v2level]').textContent = st.vfo2_err ? st.vfo2_err : lv === null || lv === undefined ? '—' : `${lv.toFixed(1)} dBFS`;
      q('[data-sd-v2level]').classList.toggle('warn-text', !!st.vfo2_err);
    }
    const w = st.watch;
    for (const k of ['a', 'b']) {
      const i = k === 'a' ? 0 : 1, row = q(`[data-sd-wrow="${k}"]`);
      row.classList.toggle('cur', !!w && w.cur === k);
      row.classList.toggle('open', !!w && w.cur === k && w.open);
      q(`[data-sd-wlv="${k}"]`).textContent = w && w.levels[i] !== null && w.levels[i] !== undefined ? `${w.levels[i].toFixed(0)} dB${w.hits[i] ? ` · ${w.hits[i]} 次` : ''}` : '—';
    }
    if (w && A.ctx && A.chainMode !== w.mode) audioChain();         // 守候切到另一路（解调方式可能不同）
  }

  function readWatchForm() {
    const w = S.second.watch;
    for (const k of ['a', 'b']) {
      const f = parseMHz(q(`[data-sd-w="${k}.freq"]`).value);
      w[k].freq = isFinite(f) ? f : null;
      w[k].mode = q(`[data-sd-w="${k}.mode"]`).value || 'nfm';
      const sq = parseFloat(q(`[data-sd-w="${k}.squelch"]`).value);
      w[k].squelch = isFinite(sq) ? sq : -50;
    }
    w.dwell = +q('[data-sd-w="dwell"]').value; w.hang = +q('[data-sd-w="hang"]').value; w.priority = q('[data-sd-w="priority"]').value;
    saveSecond();
  }

  async function watchStart(btn) {
    readWatchForm();
    const w = S.second.watch;
    if (!w.a.freq || !w.b.freq) { L.toast('A、B 两个频率都要填（MHz）', 'error'); return; }
    if (S.second.vfo2.freq && S.dsp.vfo2) await setDsp({ vfo2: null });
    const r = await L.run(btn, () => L.post('/api/sdr/watch', { on: true, a: w.a, b: w.b, dwell: w.dwell, hang: w.hang, priority: w.priority || null }),
      S.watchOn ? '已更新守候设置' : '开始双频守候');
    if (!r) return;
    S.watchOn = true;
    renderSecond();
    if (!S.running) startStream();
  }

  async function watchStop(btn, quiet) {
    const r = await L.run(btn, () => L.post('/api/sdr/watch', { on: false }), quiet ? undefined : '已停止守候，接收机停在最后守候的频率');
    S.watchOn = false;
    if (S.stat) S.stat.watch = null;
    if (r && r.dsp) { Object.assign(S.dsp, r.dsp); }
    const s2 = await L.api('/api/sdr/settings').catch(() => null);
    if (s2) { S.rf = s2.settings; renderRF(); }
    if (A.ctx) audioChain();
    renderSecond(); renderListen(); requestDraw();
  }

  async function setSecondKind(kind) {
    const prev = S.second.kind;
    if (prev === kind) return;
    S.second.kind = kind;
    saveSecond();
    if (prev === 'watch' && S.watchOn) await watchStop(null, true);
    if (kind === 'vfo') {
      const v = S.second.vfo2;
      if (!v.freq && S.rf) v.freq = (listenFreq() || S.rf.rx_lo) + Math.min(200e3, S.rf.fs * 0.2);
      await sendVfo2();
    } else if (S.dsp.vfo2) await setDsp({ vfo2: null });
    if (kind === 'watch') {
      const w = S.second.watch;
      if (!w.a.freq && listenFreq()) { w.a.freq = listenFreq(); w.a.mode = S.dsp.mode !== 'off' ? S.dsp.mode : 'nfm'; }
    }
    if (A.ctx) audioChain();
    renderSecond(); requestDraw();
  }

  function sendVfo2() {
    const v = S.second.vfo2;
    saveSecond();
    if (S.second.kind !== 'vfo' || !v.freq) return setDsp({ vfo2: null });
    if (A.ctx) audioChain();
    requestDraw();
    return setDsp({ vfo2: { freq: v.freq, mode: v.mode, bw: v.bw, squelch: v.squelch } });
  }

  function setPage(pg) {
    S.page = pg;
    try { localStorage.setItem('sdr-page', pg); } catch (_) { /* ignore */ }
    qa('[data-sd-pages] button').forEach((b) => b.classList.toggle('active', b.dataset.v === pg));
    q('[data-sd-rxpage]').classList.toggle('hidden', pg !== 'rx');
    q('[data-sd-txpage]').classList.toggle('hidden', pg !== 'tx');
    q('[data-vna-root]').classList.toggle('hidden', pg !== 'vna');
    q('[data-scan-root]').classList.toggle('hidden', pg !== 'scan');
    if (pg === 'vna') { if (S.visible) window.SdrVna.show(); } else window.SdrVna.hide();
    if (pg === 'scan') { if (S.visible) window.SdrScan.show(); } else window.SdrScan.hide();
    if (pg === 'rx') requestDraw();
  }

  async function listenAt(f) {                    // 全景扫描里点频点：切到接收机并收听
    setPage('rx');
    if (window.SdrScan.running()) await L.post('/api/sdr/scan/stop', {}).catch(() => null);
    if (S.replay) exitReplay();
    await tuneTo(f);
    if (!S.running) startStream();
  }

  // ------------------------------------------------------------------
  // 事件绑定
  // ------------------------------------------------------------------
  function bind() {
    const el = S.el;
    el.addEventListener('click', async (e) => {
      const b = e.target.closest('[data-sd]');
      if (b) {
        const act = b.dataset.sd;
        if (act === 'run') { if (S.running) { stopStream(); if (A.on) listenOff(); } else startStream(); }
        else if (act === 'listen') { if (A.on) listenOff(); else listenOn().catch((err) => L.toast('无法播放声音：' + err.message, 'error')); }
        else if (act === 'rec') { if (A.rec) stopRec(); else startRec(); }
        else if (act === 'selftest') selftest(false, b);
        else if (act === 'loopback') selftest(true, b);
        else if (act === 'won') watchStart(b);
        else if (act === 'woff') watchStop(b);
        else if (act === 'wfill') { const f = listenFreq(); if (f) { S.second.watch.a.freq = f; if (S.dsp.mode !== 'off') S.second.watch.a.mode = S.dsp.mode; saveSecond(); renderSecond(); } }
        else if (act === 'wfrec') { if (S.wrec) stopWfRec(); else startWfRec(); }
        else if (act === 'wfpng') saveWfPng();
        else if (act === 'wfopen') q('[data-sd-wffile]').click();
        else if (act === 'rpplay') { const R = S.replay; if (R) { if (R.idx >= R.rows.length - 1) seekReplay(0); R.playing = !R.playing; replayTick(); } }
        else if (act === 'rpexit') exitReplay();
        else if (act === 'generator') setPage('tx');
        else if (act === 'txon') txStart(b);
        else if (act === 'txoff') txStop(b);
        else if (act === 'tune-ext') setTuning('extended', b);
        else if (act === 'tune-default') setTuning('default', b);
        else if (act === 'tune-read') readTuning(b);
        else if (act === 'web') { const d = L.device('sdr'); window.open(`http://${(d && d.conn && d.conn.host) || '192.168.2.1'}/`, '_blank', 'noopener'); }
        return;
      }
      const st = e.target.closest('[data-sd-step]');
      if (st && S.rf) { applyRF({ rx_lo: S.rf.rx_lo + (+st.dataset.sdStep) * Math.max(100e3, S.rf.fs / 4) }); return; }
      const pr = e.target.closest('[data-sd-preset]');
      if (pr) {
        const p = PRESETS[+pr.dataset.sdPreset];
        const r = await applyRF({ rx_lo: p.f + (p.mode === 'off' ? 0 : 200e3) });
        if (r) setDsp({ offset: p.mode === 'off' ? 0 : -200e3, ...(p.mode !== 'off' ? { mode: p.mode } : {}) });
        return;
      }
      const sk = e.target.closest('[data-sd-2kind] button');
      if (sk) { setSecondKind(sk.dataset.v); return; }
      const pg = e.target.closest('[data-sd-pages] button');
      if (pg) { setPage(pg.dataset.v); return; }
      const tk = e.target.closest('[data-sd-txkinds] button');
      if (tk) { S.txKind = tk.dataset.v; renderTx(); return; }
      const bwc = e.target.closest('[data-sd-bw]');
      if (bwc) {
        const v = +bwc.dataset.sdBw;
        if (S.dsp.mode === 'off') { S.sigBw = v; renderListen(); measureSignal(); renderSignal(); requestDraw(); } else setDsp({ bw: v });
        return;
      }
      const md = e.target.closest('[data-sd-modes] button');
      if (md) { setDsp({ mode: md.dataset.v, bw: null }); if (md.dataset.v !== 'off' && !S.running) startStream(); return; }
      const z = e.target.closest('[data-sd-zoom] button');
      if (z) { S.view.zoom = +z.dataset.v; saveView(); renderToolbar(); requestDraw(); return; }
      const tm = e.target.closest('[data-sd-timemode] button');
      if (tm) { S.view.timeMode = tm.dataset.v; saveView(); renderToolbar(); requestDraw(); return; }
      const ch = e.target.closest('[data-sd-chip]');
      if (ch) { const k = ch.dataset.sdChip; S.view[k] = !S.view[k]; if (k === 'peak' && S.specAvg) S.peak = Float32Array.from(S.specAvg); saveView(); renderToolbar(); requestDraw(); }
    });
    el.addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.sdRf) {
        const k = t.dataset.sdRf;
        if (k === 'rx_lo') { const f = parseMHz(t.value); if (isFinite(f)) applyRF({ rx_lo: f }); else L.toast('频率格式不对（MHz，或带单位如 433.92M）', 'error'); }
        else if (k === 'gain') applyRF({ gain: +t.value });
        else if (k === 'gain_mode' || k === 'rf_port') applyRF({ [k]: t.value });
        else if (k === 'fs') {
          const fs = +t.value, d = { fs };
          if (S.rf && S.rf.rx_bw > fs) d.rx_bw = Math.round(fs * 0.85 / 1e4) * 1e4;       // 带宽不超过采样率，避免混叠
          applyRF(d);
        }
        else applyRF({ [k]: +t.value });
        return;
      }
      if (t.dataset.sdV) { setDsp({ [t.dataset.sdV]: +t.value }); return; }
      if (t.dataset.sdView) {
        S.view[t.dataset.sdView] = +t.value;
        if (t.dataset.sdView === 'min' || t.dataset.sdView === 'max') S.view.auto = false;
        saveView(); renderToolbar(); requestDraw(); return;
      }
      if (t.dataset.sdF === 'listen') { const f = parseMHz(t.value); if (isFinite(f)) tuneTo(f); return; }
      if (t.dataset.sdF === 'bw') {
        const v = L.parseSI(t.value);
        if (t.value.trim() && !(isFinite(v) && v > 0)) { L.toast('带宽格式不对（例如 12.5k、200k、1M）', 'error'); renderListen(); return; }
        if (S.dsp.mode === 'off') { S.sigBw = t.value.trim() ? v : null; renderListen(); measureSignal(); renderSignal(); requestDraw(); return; }
        const [b0, b1] = bwRange();
        if (t.value.trim() && (v < b0 || v > b1)) L.toast(`带宽已限制在 ${L.fmtSI(b0, 'Hz', 3)} ~ ${L.fmtSI(b1, 'Hz', 3)}（要更宽请提高采样率）`, 'info');
        setDsp({ bw: t.value.trim() ? v : null });
        return;
      }
      if (t.dataset.sdV2) {
        const v = S.second.vfo2, k = t.dataset.sdV2;
        if (k === 'freq') { const f = parseMHz(t.value); if (!isFinite(f)) { L.toast('频率格式不对（MHz）', 'error'); renderSecond(); return; } v.freq = f; }
        else if (k === 'bw') { const b = L.parseSI(t.value); v.bw = t.value.trim() && isFinite(b) && b > 0 ? b : null; }
        else if (k === 'squelch') v.squelch = +t.value <= -100 ? null : +t.value;
        else if (k === 'mode') v.mode = t.value;
        else if (k === 'pan') v.pan = t.value;
        else if (k === 'vol') v.vol = +t.value;
        if (k === 'pan' || k === 'vol') { saveSecond(); if (A.ctx) audioChain(); renderSecond(); return; }
        sendVfo2(); renderSecond(); return;
      }
      if (t.dataset.sdW) { readWatchForm(); if (S.watchOn) watchStart(null); return; }
      if (t.hasAttribute('data-sd-iqfile')) { loadTxIQ(t); return; }
      if (t.dataset.sdTxen !== undefined) { setTxEnable(t.checked, t); return; }
      if (t.dataset.sdWffile !== undefined) { if (t.files[0]) openReplay(t.files[0]); t.value = ''; return; }
      if (t.dataset.sdRpspeed !== undefined) { if (S.replay) { S.replay.speed = +t.value; replayTick(); } return; }
      if (t.dataset.sdTx) t.dataset.edited = '1';
      if (t.dataset.sdF === 'squelch') { const v = +t.value; setDsp({ squelch: v <= -100 ? null : v }); }
    });
    el.addEventListener('input', (e) => {
      const t = e.target;
      if (t.dataset.sdTx) t.dataset.edited = '1';
      if (t.dataset.sdRpseek !== undefined && S.replay) { S.replay.playing = false; clearTimeout(S.replay.timer); seekReplay(+t.value); return; }
      if (t.dataset.sdRf === 'gain') q('[data-sd-gainv]').textContent = `${t.value} dB`;
      else if (t.dataset.sdF === 'volume') {
        S.view.volume = +t.value; saveView();
        if (A.gain) A.gain.gain.value = S.view.volume;
        q('[data-sd-volv]').textContent = `${Math.round(S.view.volume * 100)}%`;
      } else if (t.dataset.sdF === 'squelch') q('[data-sd-sqv]').textContent = +t.value <= -100 ? '关' : `${t.value} dB`;
      else if (t.dataset.sdV2 === 'squelch') q('[data-sd-v2sq]').textContent = +t.value <= -100 ? '关' : `${t.value} dB`;
      else if (t.dataset.sdV2 === 'vol') { S.second.vfo2.vol = +t.value; if (A.g2) A.g2.gain.value = S.second.vfo2.vol; q('[data-sd-v2vol]').textContent = `${Math.round(t.value * 100)}%`; }
    });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing && (e.target.dataset.sdRf === 'rx_lo' || e.target.dataset.sdF)) { e.preventDefault(); e.target.blur(); }
    });
    // 频谱 / 瀑布图：选频
    for (const sel of ['[data-sd-spec]', '[data-sd-wf]']) {
      const cv = q(sel);
      const fAt = (ev) => {
        const r = cv.getBoundingClientRect();
        const x = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
        const [f0, f1] = viewSpan();
        return { x, f: f0 + x * (f1 - f0) };
      };
      cv.addEventListener('pointerdown', (ev) => {
        if (!S.specInfo || baseLo() === null) return;
        if (ev.shiftKey && S.second.kind === 'vfo') {                     // Shift+点击：设第二路频率
          const { f } = fAt(ev);
          S.second.vfo2.freq = Math.round(f / 1e3) * 1e3;
          sendVfo2(); renderSecond();
          return;
        }
        S.drag = true;
        cv.setPointerCapture(ev.pointerId);
        const { f } = fAt(ev);
        const step = S.dsp.mode === 'off' ? 1e3 : Math.min(STEP[S.dsp.mode], 1e3);
        setDsp({ offset: Math.round((f - baseLo()) / step) * step }, 60);
      });
      cv.addEventListener('pointermove', (ev) => {
        if (!S.specInfo) return;
        const { x, f } = fAt(ev);
        S.hover = sel === '[data-sd-spec]' ? x : null;
        if (S.drag && baseLo() !== null) setDsp({ offset: Math.round(f - baseLo()) }, 80);
        if (sel === '[data-sd-wf]') {
          const tip = q('[data-sd-wftip]'), r = cv.getBoundingClientRect();
          const t = wfRowTime((ev.clientY - r.top) / r.height);
          if (t !== null) {
            const d = new Date(t);
            tip.textContent = `${MHz(f)} MHz · ${d.toLocaleTimeString()}.${String(d.getMilliseconds()).padStart(3, '0').slice(0, 1)}`;
            tip.style.left = `${Math.min(r.width - 220, x * r.width + 10)}px`;
            tip.classList.remove('hidden');
          } else tip.classList.add('hidden');
        }
        requestDraw();
      });
      const up = () => { S.drag = false; };
      cv.addEventListener('pointerup', up);
      cv.addEventListener('pointercancel', up);
      cv.addEventListener('pointerleave', () => { S.hover = null; q('[data-sd-wftip]').classList.add('hidden'); requestDraw(); });
      cv.addEventListener('wheel', (ev) => {
        if (!S.rf || !S.specInfo) return;
        ev.preventDefault();
        const step = (STEP[S.dsp.mode] || 1e3) * (ev.shiftKey ? 10 : 1) * (ev.deltaY > 0 ? -1 : 1);
        const off = Math.max(-S.rf.fs / 2, Math.min(S.rf.fs / 2, Math.round((S.dsp.offset + step) / Math.abs(step / (ev.shiftKey ? 10 : 1))) * Math.abs(step / (ev.shiftKey ? 10 : 1))));
        setDsp({ offset: off }, 120);
      }, { passive: false });
    }
  }

  // ------------------------------------------------------------------
  // 生命周期
  // ------------------------------------------------------------------
  async function load() {
    try {
      const m = await L.api('/api/sdr/meta', { timeout: 15000 });
      S.meta = m;
      S.info = m.info;
      if (m.settings && m.settings.rx_lo) S.rf = m.settings;
      if (m.dsp) Object.assign(S.dsp, m.dsp);
      q('[data-sd-modes]').innerHTML = (m.modes || []).map((x) => `<button type="button" data-v="${x.value}" title="${L.esc(x.label)}">${L.esc(x.label.split('（')[0])}</button>`).join('');
      renderRF(); renderListen(); renderToolbar(); renderInfo();
      S.watchOn = !!m.watch;
      if (m.dsp && m.dsp.vfo2 && S.second.kind === 'off') { S.second.kind = 'vfo'; Object.assign(S.second.vfo2, m.dsp.vfo2); }
      if (S.watchOn) S.second.kind = 'watch';
      renderSecond();
      if (online()) {
        const s = await L.api('/api/sdr/sensors').catch(() => null);
        if (s) { S.sensors = s.sensors; renderInfo(); }
      }
    } catch (_) { /* 离线 */ }
  }

  function mount(el) {
    S.el = el;
    el.innerHTML = template();
    buildLut();
    bind();
    window.SdrTerm.init(q('[data-tm-card]'));
    window.SdrVna.init(q('[data-vna-root]'));
    window.SdrScan.init(q('[data-scan-root]'), listenAt);
    new ResizeObserver(() => requestDraw()).observe(q('.sd-spec'));
    L.on('theme', requestDraw);
    L.on('sdr-terminal', () => window.SdrTerm.focus());
    L.updateDeviceBars();
    S.connected = online();
    renderCover(); renderToolbar(); renderRun();
    load();
    setPage(S.page);
  }

  function show() {
    S.visible = true;
    if (S.page === 'vna') window.SdrVna.show();
    if (S.page === 'scan') window.SdrScan.show();
    renderCover();
    if (online() && !S.rf) load();
    window.SdrTerm.syncDefaults();
    window.SdrTerm.fit();
    requestDraw();
  }

  function hide() { S.visible = false; window.SdrVna.hide(); window.SdrScan.hide(); }

  function onEvent(name, data) {
    if (name === 'open-vna') setPage('vna');
    if (window.SdrVna && (name === 'vna_state' || name === 'vna_points' || name === 'device')) window.SdrVna.onEvent(name, data);
    if (window.SdrScan && (name === 'scan_state' || name === 'scan_points' || name === 'device')) window.SdrScan.onEvent(name, data);
    if (name === 'devices') {                     // 首次连上事件流时的设备快照
      const d = (data || []).find((x) => x.id === 'sdr');
      if (d) onEvent('device', d);
      return;
    }
    if (name === 'device' && data.id === 'sdr') {
      const was = S.connected;
      S.connected = data.state === 'online';
      renderCover();
      window.SdrTerm.syncDefaults();
      if (S.connected && !was) {
        qa('[data-sd-tx]').forEach(el => { delete el.dataset.edited; });
        delete q('[data-sd-txparams]').dataset.kind;
        load();
      }
      if (!S.connected && S.running) stopStream();
    } else if (name === 'sdr_status') {
      S.sensors = data;
      renderInfo();
    } else if (name === 'sdr_settings') {
      S.rf = data;
      if (S.el) renderRF();
    }
  }

  L.registerView('sdr', { title: '软件无线电', mount, show, hide, onEvent });
})();
