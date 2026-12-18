import {filter, feedback, buck, rcStep} from './electronics.mjs';
import {circuitView} from './calc-circuits.mjs';
import {mountExplorer} from './calc-explorer.mjs';
import {addExportButtons} from './plot-export.mjs';
import {mountSmith} from './smith-workbench.mjs';
import {engineeringGroups} from './engineering-catalog.mjs';
import {catalogGroups} from './calculator-catalog.mjs';

const {fmtSI, esc} = window.Lab;
const num = (v, digits = 4) => Number(v.toPrecision(digits)).toString();
const fmt = (v, unit) => v === Infinity ? '∞ ' + unit : fmtSI(v, unit);
const positive = 'positive', nonnegative = 'nonnegative', signed = 'signed';

const tools = {
  smith: {
    name: '史密斯圆图', keywords: 'Smith VSWR S11 驻波比 回波损耗', plot: '阻抗史密斯圆图',
    note: '阻抗、导纳、匹配网络、S11 扫频、示波器双通道阻抗测量', fields: []
  },
  bode: {
    visible: (key, v) => key !== 'l' || v.kind === 'rlc',
    name: 'Bode 图', keywords: '波特图 伯德图 幅频 相频 滤波器', plot: '频率响应',
    note: '理想电压源驱动、输出空载。RC 低通和串联 RLC 低通取电容两端电压，RC 高通取电阻两端电压。',
    fields: [
      ['kind', '电路', '', 'low', [['low', '一阶 RC 低通'], ['high', '一阶 RC 高通'], ['rlc', '二阶串联 RLC 低通']]],
      ['r', '电阻 R', 'Ω', 1000], ['c', '电容 C', 'nF', 100], ['l', '电感 L', 'mH', 10],
      ['start', '起始频率', 'Hz', 10], ['stop', '终止频率', 'Hz', 100000], ['probe', '读数频率', 'Hz', 1000]],
    calculate({kind, r, c, l, start, stop, probe}) {
      if (stop <= start) throw new Error('终止频率须高于起始频率。');
      if (probe < start || probe > stop) throw new Error('读数频率须在扫频范围内。');
      const model = filter(kind, r, c * 1e-9, l * 1e-3);
      const lo = Math.log10(start), hi = Math.log10(stop);
      const frequencies = Array.from({length: 321}, (_, i) => 10 ** (lo + (hi - lo) * i / 320));
      frequencies.push(probe);
      if (model.f0 > start && model.f0 < stop) frequencies.push(model.f0);
      const points = frequencies.sort((a, b) => a - b).map(f => ({x: Math.log10(f), ...model.at(f)}));
      const reading = model.at(probe);
      let ticks = [];
      const step = Math.max(1, Math.ceil((hi - lo) / 5));
      for (let n = Math.ceil(lo); n <= hi; n += step) ticks.push(n);
      if (ticks.length < 2) ticks = linearTicks(lo, hi, 3);
      const axis = {ticks, label: x => freqTick(10 ** x), unit: '频率 / Hz', marker: Math.log10(probe)};
      const metrics = [[kind === 'rlc' ? '固有频率 f₀' : '截止频率 fc', fmt(model.f0, 'Hz')],
        ['读数频率', fmt(probe, 'Hz')], ['增益', fmt(reading.db, 'dB')], ['相位', fmt(reading.phase, '°')]];
      if (kind === 'rlc') metrics.push(['品质因数 Q', num(model.q)]);
      return {metrics, plot: chart('增益 / dB', points, 'db', axis) + chart('相位 / °', points, 'phase', axis, true)};
    }
  },
  feedback: {
    name: 'Buck 反馈分压', plot: '反馈分压网络',
    note: '固定下臂电阻，按 Vout = Vref × (1 + R上 / R下) 求上臂电阻。标称输出按最接近的 E24 上臂阻值回算，忽略 FB 偏置电流与元件容差。',
    fields: [['vout', '目标输出电压', 'V', 3.3], ['vref', '反馈基准 Vref', 'V', 0.8],
      ['lower', '下臂电阻', 'kΩ', 10]],
    calculate({vout, vref, lower}) {
      const f = feedback(vout, vref, lower * 1000);
      return {metrics: [['理想上臂', fmt(f.ideal, 'Ω')], ['E24 上臂', fmt(f.upper, 'Ω')],
        ['标称输出', fmt(f.actual, 'V')], ['输出偏差', fmt(f.error, '%')]],
        plot: dividerDiagram(f, lower * 1000, vref)};
    }
  },
  ripple: {
    name: 'Buck 纹波', plot: '稳态开关波形',
    note: '理想 Buck、固定频率、连续导通。输出纹波为电容充放电电压与 ESR 压降之和，图中扣除了直流输出。模型忽略开关尖峰和寄生电感。',
    fields: [['vin', '输入电压', 'V', 12], ['vout', '输出电压', 'V', 5],
      ['load', '负载电流', 'A', 1], ['freq', '开关频率', 'kHz', 500],
      ['l', '电感 L', 'µH', 10], ['c', '有效输出电容', 'µF', 22], ['esr', '电容 ESR', 'mΩ', 10, nonnegative]],
    calculate({vin, vout, load, freq, l, c, esr}) {
      const b = buck(vin, vout, load, freq * 1e3, l * 1e-6, c * 1e-6, esr * 1e-3);
      const points = [0, 1, 2].flatMap(k => b.points.map(p => ({
        x: (p.t + k * b.period) * 1e6, current: p.current, mv: p.voltage * 1e3})));
      const axis = {ticks: linearTicks(0, 3 * b.period * 1e6, 3), label: num, unit: '时间 / µs'};
      return {metrics: [['输出纹波 Vpp', fmt(b.ripple, 'V')], ['电感纹波 Ipp', fmt(b.delta, 'A')],
        ['电感峰值', fmt(load + b.critical, 'A')], ['占空比', fmt(b.duty * 100, '%')]],
        plot: chart('电感电流 / A', points, 'current', axis) + chart('输出纹波 / mV', points, 'mv', axis, true)};
    }
  },
  rc: {
    name: 'RC 充放电', plot: '电容电压阶跃响应',
    note: '电容从初始电压经电阻向终值充电或放电。曲线显示五个时间常数，10%–90% 时间按总电压变化量计算。',
    fields: [['r', '电阻 R', 'kΩ', 10], ['c', '电容 C', 'µF', 1], ['initial', '初始电压', 'V', 0, signed],
      ['final', '终值电压', 'V', 5, signed]],
    calculate({r, c, initial, final}) {
      const m = rcStep(r * 1e3, c * 1e-6, initial, final);
      const points = Array.from({length: 151}, (_, i) => ({x: m.tau * i / 30 * 1e3, v: m.at(m.tau * i / 30)}));
      return {metrics: [['时间常数 τ', fmt(m.tau, 's')], ['10%–90% 时间', initial === final ? '—' : fmt(m.rise, 's')],
        ['1τ 电压', fmt(m.at(m.tau), 'V')], ['5τ 电压', fmt(m.at(5 * m.tau), 'V')]],
        plot: chart('电容电压 / V', points, 'v', {
          ticks: linearTicks(0, m.tau * 5e3, 5), label: num, unit: '时间 / ms', marker: m.tau * 1e3})};
    }
  }
};

const groups = {
  '射频与传输线': ['smith'], '直流与元件': [], '滤波与定时': ['bode', 'rc'],
  '模拟与传感': [], '电源与热': ['feedback', 'ripple'], '数字与采样': [], 'PCB 与仪表': []
};
for (const [group, items] of Object.entries({...catalogGroups, ...engineeringGroups})) {
  Object.assign(tools, items);
  groups[group] ??= [];
  groups[group].push(...Object.keys(items));
}

const scalableUnits = new Set(['V', 'A', 'Ω', 'W', 'Hz', 's', 'F', 'H', 'J', 'm']);
function formatMetric([label, value, unit = '']) {
  if (typeof value === 'string') return [label, value];
  if (!Number.isFinite(value)) throw new Error('参数超出计算数值范围。');
  let formatted;
  if (scalableUnits.has(unit)) formatted = fmt(value, unit);
  else if (unit === 'count') formatted = String(value);
  else formatted = num(value, 6) + (unit ? ' ' + unit : '');
  return [label, formatted];
}

function calculate(tool, values) {
  if (tool.calculate) return tool.calculate(values);
  const result = tool.solve(values);
  const curves = result.curves ? result.curves() : result.curve ? [result.curve] : [];
  const plot = curves.map((curve, index) => {
    const points = curve.logX ? curve.points.map(p => ({x: Math.log10(p.x), y: p.y})) : curve.points;
    const axis = {unit: curve.xUnit, ticks: linearTicks(points[0].x, points.at(-1).x, 4),
      label: curve.logX ? x => num(10 ** x, 4) : num};
    const title = curve.title + (curve.yUnit.includes(' / ') ? ' · ' : ' / ') + curve.yUnit;
    return chart(title, points, 'y', axis, index > 0);
  }).join('');
  return {metrics: result.metrics.map(formatMetric), advice: result.advice, plot: (result.polePlot ? rootLocusPlot(result.polePlot()) : '') + plot};
}

function linearTicks(lo, hi, count) {
  return Array.from({length: count + 1}, (_, i) => lo + (hi - lo) * i / count);
}

function freqTick(f) {
  for (const [factor, prefix] of [[1e9, 'G'], [1e6, 'M'], [1e3, 'k']]) {
    if (f >= factor) return num(f / factor, 3) + prefix;
  }
  return num(f, 3);
}

function chart(title, points, key, axis, secondary = false) {
  const left = 69, right = 558, top = 12, bottom = 124;
  const lo = points[0].x, hi = points[points.length - 1].x;
  const ys = points.map(p => p[key]).filter(Number.isFinite);
  let min = Math.min(...ys), max = Math.max(...ys);
  const margin = (max - min) * 0.08 || Math.abs(min) * 0.1 || 1;
  min -= margin;
  max += margin;
  if (![lo, hi, min, max].every(Number.isFinite) || hi <= lo || max <= min) {
    throw new Error('参数超出绘图数值范围。');
  }
  const X = x => left + (right - left) * ((x - lo) / (hi - lo));
  const Y = y => bottom - (bottom - top) * ((y - min) / (max - min));
  const xt = axis.ticks.map(x => `<path d="M${X(x)},${top}V${bottom}"/>
    <text x="${X(x)}" y="143" text-anchor="middle">${axis.label(x)}</text>`).join('');
  const yt = linearTicks(min, max, 4).map(y => `<path d="M${left},${Y(y)}H${right}"/>
    <text x="${left - 8}" y="${Y(y) + 4}" text-anchor="end">${num(y, 3)}</text>`).join('');
  const segments = [];
  let segment = [];
  for (const p of points) {
    if (Number.isFinite(p[key])) segment.push(X(p.x).toFixed(2) + ',' + Y(p[key]).toFixed(2));
    else if (segment.length) { segments.push(segment); segment = []; }
  }
  if (segment.length) segments.push(segment);
  const trace = segments.map(line => `<polyline class="ec-trace" points="${line.join(' ')}"/>`).join('');
  const axisLabel = axis.unit.split(' / ');
  const samples = points.filter(p => Number.isFinite(p[key])).map(p => [
    Math.round(X(p.x)*100)/100, axisLabel[0]+' '+axis.label(p.x)+(axisLabel[1]?' '+axisLabel[1]:''),
    num(p[key],6)]);

  const marker = axis.marker === undefined ? '' :
    `<path class="ec-marker" d="M${X(axis.marker)},${top}V${bottom}"/>`;
  return `<figure class="ec-chart${secondary ? ' ec-second' : ''}"><figcaption>${title}</figcaption>
    <svg viewBox="0 0 590 167" role="img" tabindex="0" data-samples="${esc(JSON.stringify(samples))}" aria-label="${title}，${axis.unit}">
      <g class="ec-grid">${xt}${yt}</g>${marker}${trace}
      <text x="314" y="163" text-anchor="middle">${axis.unit}</text></svg><output class="ec-cursor">移动指针、轻触或用方向键读数</output></figure>`;
}

function rootLocusPlot({gains,branches,selected}) {
  const all=branches.flat();
  const minX=Math.min(0,...all.map(p=>p[0])), maxX=Math.max(0,...all.map(p=>p[0]));
  const extentY=Math.max(...all.map(p=>Math.abs(p[1])));
  const pad=(maxX-minX || extentY || 1)*0.12;
  const lo=minX-pad, hi=maxX+pad, top=(extentY || pad)*1.2;
  const X=x=>70+476*(x-lo)/(hi-lo), Y=y=>123-96*y/top;
  const xt=linearTicks(lo,hi,4).map(x=>`<path d="M${X(x)} 24V220"/><text x="${X(x)}" y="237" text-anchor="middle">${num(x,3)}</text>`).join('');
  const yt=linearTicks(-top,top,4).map(y=>`<path d="M70 ${Y(y)}H546"/><text x="63" y="${Y(y)+4}" text-anchor="end">${num(y,3)}</text>`).join('');
  const traces=branches.map(branch=>`<polyline class="ec-trace" points="${branch.map(([x,y])=>X(x)+','+Y(y)).join(' ')}"/>`).join('');
  const marks=selected.map(([x,y])=>`<circle class="ec-point" cx="${X(x)}" cy="${Y(y)}" r="5"/>`).join('');
  const samples=branches.flatMap(branch=>branch.map(([x,y],i)=>[X(x),'K = '+num(gains[i]),'Re = '+num(x)+'，Im = '+num(y),Y(y)]));
  return `<figure class="ec-chart"><figcaption>闭环根轨迹 · 圆点为当前增益的极点</figcaption>
    <svg viewBox="0 0 590 260" role="img" tabindex="0" aria-label="s 平面闭环根轨迹" data-samples="${esc(JSON.stringify(samples))}">
    <g class="ec-grid">${xt}${yt}</g><path class="ec-marker" d="M${X(0)} 24V220 M70 123H546"/>
    ${traces}${marks}<text x="70" y="15">虚部 Im / s⁻¹</text><text x="308" y="255" text-anchor="middle">实部 Re / s⁻¹</text>
    </svg><output class="ec-cursor">移动指针、轻触或用方向键读取增益和极点</output></figure>`;
}

function dividerDiagram(f, lower, vref) {
  return `<svg class="ec-circuit" viewBox="0 0 440 270" role="img" aria-label="上臂从 Vout 接至 FB，下臂从 FB 接地">
    <g class="ec-wire"><path d="M180 27V59 M180 94V164 M180 199V236 M180 128H285"/>
      <rect x="172" y="59" width="16" height="35"/><rect x="172" y="164" width="16" height="35"/>
      <path d="M165 236H195 M170 241H190 M175 246H185"/></g>
    <circle class="ec-point" cx="180" cy="128" r="4"/>
    <text x="180" y="20" text-anchor="middle">Vout · ${fmt(f.actual, 'V')}</text>
    <text x="157" y="81" text-anchor="end">R上 · ${fmt(f.upper, 'Ω')}</text>
    <text x="157" y="186" text-anchor="end">R下 · ${fmt(lower, 'Ω')}</text>
    <text x="293" y="133">FB · ${fmt(vref, 'V')}</text><text x="180" y="264" text-anchor="middle">GND</text></svg>`;
}

function field([id, name, unit, value, constraint]) {
  const input = Array.isArray(constraint)
    ? `<select name="${id}">${constraint.map(([k, label]) => `<option value="${k}"${k === value ? ' selected' : ''}>${label}</option>`).join('')}</select>`
    : `<input type="${constraint === 'text' ? 'text' : 'number'}" step="any" name="${id}" value="${value}" required>`;
  return `<label class="ec-field"><span>${name}</span><span class="ec-input">${input}<small>${unit}</small></span></label>`;
}

function setup(el) {
  const entries = Object.entries(tools);
  el.innerHTML = `<main class="ec-page"><header class="ec-head"><h1>工程计算</h1>
    <div class="ec-finder"><select aria-label="工具分类" data-category>
      ${Object.keys(groups).map(group => `<option>${group}</option>`).join('')}<option value="all">全部分类</option></select>
      <input type="search" data-search aria-label="搜索全部工具" placeholder="搜索工具，如 PID、切削力、纹波"></div></header>
    <div class="chip-row ec-tool-list" role="group" aria-label="计算工具">${entries.map(([id, tool]) =>
      `<button class="chip" type="button" data-tool="${id}">${tool.name}</button>`).join('')}</div>
    <p class="ec-empty" role="status" hidden>未找到工具。可尝试学科、缩写或计算量。</p>
    ${entries.map(([id]) => `<div class="ec-work" data-calc="${id}" hidden></div>`).join('')}</main>`;
  function mountTool(id, pane) {
    const tool = tools[id];
    if (id === 'smith') return mountSmith(pane);
    pane.innerHTML = `
      <section class="card ec-controls"><div class="card-head"><h2>输入参数</h2>
        <button type="button" class="btn btn-sm" data-reset>恢复示例</button></div>
        <form>${tool.fields.map(field).join('')}</form><p class="ec-note">${tool.note}</p></section>
      <section class="card ec-results"><div class="card-head"><h2>${tool.plot || tool.name}</h2>
      <div class="btn-row"><button type="button" class="btn btn-sm" data-pin>保存当前为基准</button><button type="button" hidden class="btn btn-sm" data-unpin>清除基准</button></div></div>
      <p class="ec-advice" data-advice></p>
        <p class="ec-error" role="status"></p><dl class="ec-metrics"></dl><div class="ec-drawing"></div><section class="ec-explorer" data-explorer></section></section>`;
    const form = pane.querySelector('form'), drawing = pane.querySelector('.ec-drawing');
    const metrics = pane.querySelector('dl'), error = pane.querySelector('.ec-error');
    const updateExplorer = mountExplorer(pane,id,tool,chart,formatMetric);
    function render() {
      try {
        const values = {};
        if (tool.visible) {
          const modes = Object.fromEntries([...form.querySelectorAll('select')].map(s => [s.name, s.value]));
          for (const input of form.elements) {
            input.disabled = !tool.visible(input.name, modes);
            input.closest('label').hidden = input.disabled;
          }
        }
        for (const [key, label, , , constraint = positive] of tool.fields) {
          const input = form.elements.namedItem(key);
          if (input.disabled) continue;
          if (Array.isArray(constraint) || constraint === 'text') { values[key] = input.value; continue; }
          const v = input.valueAsNumber;
          if (!Number.isFinite(v)) throw new Error('请填写有效的' + label + '。');
          if (constraint === positive && v <= 0) throw new Error(label + '须大于零。');
          if (constraint === nonnegative && v < 0) throw new Error(label + '须大于或等于零。');
          if (Math.abs(v) > 1e15 || (v !== 0 && Math.abs(v) < 1e-15)) throw new Error(label + '超出计算范围。');
          values[key] = v;
        }
        if (tool.fieldUnit) {
          for (const [key,,unit] of tool.fields) {
            form.elements.namedItem(key).closest('label').querySelector('small').textContent = tool.fieldUnit(key,values) ?? unit;
          }
        }
        const result = calculate(tool, values);
        metrics.innerHTML = result.metrics.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('');
        const wasOpen = drawing.querySelector('details')?.open;
        drawing.innerHTML = circuitView(id,values) + result.plot;
        if (wasOpen && drawing.querySelector('details')) drawing.querySelector('details').open=true;
        addExportButtons(drawing);
        updateExplorer(values,result);
        error.textContent = '';
      } catch (e) {
        error.textContent = e.message;
        metrics.replaceChildren();
        drawing.replaceChildren();
        updateExplorer(null);
      }
    }
    form.addEventListener('input', render);
    form.addEventListener('submit', e => e.preventDefault());
    pane.querySelector('[data-reset]').onclick = () => { form.reset(); render(); };
    render();
  }
  const samplesFor = new WeakMap();
  function inspectChart(e) {
    const svg = e.target.closest('svg[data-samples]');
    if (!svg) return;
    if (!samplesFor.has(svg)) samplesFor.set(svg, JSON.parse(svg.dataset.samples));
    const samples = samplesFor.get(svg);
    if (!samples.length) return;
    let index = Number(svg.dataset.cursor || 0);
    if (e.type === 'keydown') {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      index = Math.max(0, Math.min(samples.length-1, index+(e.key==='ArrowLeft'?-1:1)));
    } else {
      const pt = new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
      const distance = p => (p[0]-pt.x)**2 + (p.length===4 ? (p[3]-pt.y)**2 : 0);
      index = samples.reduce((best,p,i)=>distance(p)<distance(samples[best])?i:best,0);
    }
    svg.dataset.cursor = index;
    const [x,reading,value,y] = samples[index];
    const fig = svg.closest('figure');
    fig.querySelector('output').textContent = y!==undefined ? reading+' · '+value : reading+' · '+fig.querySelector('figcaption').textContent.split(' / ')[0]+' '+value+' '+(fig.querySelector('figcaption').textContent.split(' / ')[1] || '');
    let cursor = svg.querySelector('.ec-crosshair');
    if (!cursor) { cursor=document.createElementNS(svg.namespaceURI,'path'); cursor.setAttribute('class','ec-crosshair');svg.append(cursor); }
    cursor.setAttribute('d',y===undefined ? `M${x} 12V124` : `M${x-5} ${y}h10 M${x} ${y-5}v10`);
  }
  for (const event of ['pointermove','pointerdown','keydown']) el.addEventListener(event, inspectChart);
  let selected;
  function select(id) {
    selected = id;
    for (const p of el.querySelectorAll('[data-calc]')) {
      p.hidden = p.dataset.calc !== id;
      if (!p.hidden && !p.firstElementChild) mountTool(id, p);
    }
    for (const b of el.querySelectorAll('[data-tool]')) {
      const active = b.dataset.tool === id;
      b.classList.toggle('active', active);
      b.setAttribute('aria-pressed', String(active));
    }
  }
  el.querySelector('.chip-row').onclick = e => {
    const btn = e.target.closest('[data-tool]');
    if (btn) select(btn.dataset.tool);
  };
  const category = el.querySelector('[data-category]'), search = el.querySelector('[data-search]');
  const categoryOf = Object.fromEntries(Object.entries(groups).flatMap(([group, ids]) => ids.map(id => [id, group])));
  const normalize = text => text.normalize('NFKC').toLowerCase().replace(/\s+/g, '');
  let browsingGroup = category.value;
  function filterTools() {
    const query = normalize(search.value);
    category.value = query ? 'all' : browsingGroup;
    const matches = [];
    for (const b of el.querySelectorAll('[data-tool]')) {
      const id = b.dataset.tool, tool = tools[id];
      const terms = [categoryOf[id], tool.name, tool.keywords || '', tool.note, ...tool.fields.map(f => f[1])];
      const match = query ? terms.some(term => normalize(term).includes(query)) : category.value === 'all' || groups[category.value].includes(id);
      b.hidden = !match;
      if (match) matches.push(id);
    }
    el.querySelector('.ec-empty').hidden = matches.length > 0;
    if (!matches.includes(selected)) select(matches[0]);
  }
  category.onchange = () => { browsingGroup = category.value; search.value = ''; filterTools(); };
  search.oninput = filterTools;
  window.Lab.on('open-smith', request => {
    search.value = '';
    browsingGroup = '射频与传输线';
    filterTools();
    select('smith');
    el.querySelector('[data-calc="smith"]').dispatchEvent(new CustomEvent('smith-source', {detail: request}));
  });
  select('smith');
  filterTools();
}

window.Lab.registerView('calc', {mount: setup});
