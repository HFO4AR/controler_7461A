import {addExportButtons} from './plot-export.mjs';
import {smith, impedance} from './electronics.mjs';
import {reflection, synthesize, addElement, inputZ, roundedNetwork, vnaTrace, scopeTrace} from './smith-match.mjs';

const {fmtSI} = window.Lab;
const num = (v, digits = 5) => Number(v.toPrecision(digits)).toString();
const fmt = (v, unit) => Number.isFinite(v) ? fmtSI(v, unit) : '∞ ' + unit;
const complex = (r,x) => num(r) + (x < 0 ? ' − j' : ' + j') + num(Math.abs(x));
const elementName = e => (e.position === 'series' ? '串联' : '对地并联') +
  (e.kind === 'L' ? '电感 ' : '电容 ') + fmt(e.value, e.kind === 'L' ? 'H' : 'F');
const XY = s => [240 + 158*s.re, 188 - 158*s.im];

function grid(s, load, net, f, z0, trace) {
  const cx = 240, cy = 188, rad = 158;
  const levels = [0.2, 0.5, 1, 2, 5];
  const circles = levels.map(r => `<circle cx="${cx+r/(1+r)*rad}" cy="${cy}" r="${rad/(1+r)}"/>`).join('');
  const arcs = levels.flatMap(v => [v,-v].map(b =>
    `<circle cx="${cx+rad}" cy="${cy-rad/b}" r="${rad/Math.abs(b)}"/>`)).join('');
  const labels = levels.map(r => `<text x="${cx+(r-1)/(r+1)*rad}" y="${cy-5}" text-anchor="middle">${r}</text>`).join('');
  const outer = [0.5,1,2,-0.5,-1,-2].map(b => {
    const a = (b*b-1)/(1+b*b), i = 2*b/(1+b*b);
    return `<text x="${cx+1.11*rad*a}" y="${cy-1.11*rad*i+4}" text-anchor="middle">${b>0?'+':'−'}j${Math.abs(b)}</text>`;
  }).join('');
  let z = load, route = '';
  for (const e of net) {
    const pts = Array.from({length: 49}, (_,i) => {
      const step = addElement(z,e,f,i/48);
      return XY(smith(step.r,step.x,z0)).join(',');
    });
    z = addElement(z,e,f);
    route += `<polyline class="sm-route" points="${pts.join(' ')}"/>`;
  }
  const [px,py] = XY(s);
  const measured = trace ? pathData(trace.points, p => XY(reflection(p,z0))) : '';
  return `<svg class="ec-smith" viewBox="0 0 480 376" role="img" aria-label="阻抗和导纳圆图，负载、频率轨迹及匹配路径">
    <defs><clipPath id="ec-disk"><circle cx="${cx}" cy="${cy}" r="${rad}"/></clipPath></defs>
    <g clip-path="url(#ec-disk)" class="ec-grid">${circles}${arcs}
      <g class="sm-admittance" transform="rotate(180 ${cx} ${cy})">${circles}${arcs}</g>
      <path d="M82 188H398"/></g>
    <circle class="ec-rim" cx="${cx}" cy="${cy}" r="${rad}"/>${labels}${outer}
    <text x="76" y="192" text-anchor="end">短路</text><text x="405" y="192">开路</text>
    <circle class="ec-swr" cx="${cx}" cy="${cy}" r="${rad*s.mag}"/>
    <path class="ec-trace" d="${measured}"/>${route}
    <path class="sm-target" d="M234 188h12m-6 -6v12"/>
    <circle class="ec-point" cx="${px}" cy="${py}" r="4.5"/></svg>`;
}

function pathData(points, project) {
  let start = true;
  return points.map(p => {
    if (!p) { start = true; return ''; }
    const xy = project(p);
    if (!xy.every(Number.isFinite)) { start = true; return ''; }
    const command = start ? 'M' : 'L';
    start = false;
    return command + xy.map(v=>v.toFixed(2)).join(' ');
  }).join(' ');
}

function response(trace, net, marker, reference) {
  const points = trace.points, valid = points.filter(Boolean);
  if (valid.length < 2) return '';
  const lo = Math.log10(valid[0].f), hi = Math.log10(valid.at(-1).f);
  const X = f => 55+468*(Math.log10(f)-lo)/(hi-lo);
  const db = z => 20*Math.log10(reflection(z,trace.z0).mag);
  const latter = p => inputZ(p,net,p.f);
  const overlay = reference?.points.filter(p=>p && p.f>=valid[0].f && p.f<=valid.at(-1).f) || [];
  const maxima = [...valid.map(db),...valid.map(p=>db(latter(p))),...overlay.map(db)].filter(Number.isFinite);
  const top = Math.ceil(Math.max(0,...maxima)/5)*5;
  const Y = z => 14+120*(top-Math.max(-80,db(z)))/(top+80);
  const before = pathData(points,p=>[X(p.f),Y(p)]);
  const previous = overlay.length ? pathData(reference.points,p=>[X(p.f),Y(p)]) : '';
  const after = net.length ? pathData(points,p=>[X(p.f),Y(latter(p))]) : '';
  const ticks = Array.from({length:5},(_,i)=>`<path d="M55 ${14+30*i}H523"/><text x="46" y="${18+30*i}" text-anchor="end">${num(top-(top+80)*i/4)}</text>`).join('');
  const freqTicks = [0,0.5,1].map(t=>`<text x="${55+t*468}" y="154" text-anchor="middle">${fmt(10**(lo+(hi-lo)*t),'Hz')}</text>`).join('');
  return `<figure class="ec-chart"><figcaption>S11 / dB · 蓝色为采集曲线，橙色为加所选元件后的预测，显示下限 −80 dB${previous ? '；绿色虚线为保存的参考曲线' : ''}</figcaption>
    <svg viewBox="0 0 585 163" role="img" aria-label="扫频 S11 及匹配后预测"><g class="ec-grid">${ticks}</g>${freqTicks}
    <path class="ec-marker" d="M${X(marker.f)} 14v120"/><defs><clipPath id="sm-response-bounds"><rect x="54" y="12" width="470" height="125"/></clipPath></defs><g clip-path="url(#sm-response-bounds)"><path class="sm-reference" d="${previous}"/><path class="ec-trace" d="${before}"/><path class="sm-route" d="${after}"/></g></svg></figure>`;
}

function schematic(net) {
  if (!net.length) return '';
  // Draw in physical order, source on the left and DUT on the right.
  const steps = net.slice().reverse();
  const coil = 'q5 -16 10 0q5 -16 10 0q5 -16 10 0';
  const symbol = e => e.kind === 'L' ? `<path d="M-15 0${coil}"/>` :
    '<path d="M-15 0h12m0 -10v20m6 -20v20m0 -10h12"/>';
  let parts = '';
  steps.forEach((e,i) => {
    const x = 135+i*150;
    const shunt = e.position === 'shunt';
    parts += shunt ? `<path d="M${x-75} 32h150 M${x} 32v14m0 30v12m-10 0h20m-16 4h12m-9 4h6"/>
      <circle cx="${x}" cy="32" r="2"/><g transform="translate(${x} 61) rotate(90)">${symbol(e)}</g>` :
      `<path d="M${x-75} 32h60m30 0h60"/><g transform="translate(${x} 32)">${symbol(e)}</g>`;
    parts += `<text x="${x}" y="${shunt ? 116 : 60}" text-anchor="middle">${e.kind} · ${fmt(e.value,e.kind==='L'?'H':'F')}</text>`;
  });
  const end = 60+steps.length*150;
  return `<svg class="ec-circuit sm-circuit" viewBox="0 0 ${end+68} 124" role="img" aria-label="从源端到负载的匹配元件接线">
    <g class="ec-wire">${parts}</g><text x="52" y="36" text-anchor="end">源端</text><text x="${end+6}" y="36">负载</text></svg>`;
}

function numeric(label,key,value,unit) {
  return `<label class="ec-field"><span>${label}</span><span class="ec-input"><input type="number" name="${key}" step="any" value="${value}"><small>${unit}</small></span></label>`;
}
const wait = ms => new Promise(resolve=>setTimeout(resolve,ms));

export function mountSmith(pane) {
  const L = window.Lab;
  pane.innerHTML = `<section class="card ec-controls"><div class="card-head"><h2>阻抗输入</h2><button class="btn btn-sm" data-reset>恢复示例</button></div>
    <div class="sm-inputs">
      ${numeric('设计频率','freq',100,'MHz')}${numeric('参考阻抗 Z₀','z0',50,'Ω')}
      <label class="ec-field">输入形式<select data-format><option value="z">阻抗 R + jX</option><option value="gamma">反射系数 |Γ| 与相位</option><option value="vswr">驻波比与反射相位</option></select></label>
      ${numeric('负载电阻 R','r',25,'Ω')}${numeric('负载电抗 X','x',15,'Ω')}
      ${numeric('反射幅度 |Γ|','mag',0.3,'')}${numeric('驻波比','swr',2,'')}${numeric('反射相位','phase',45,'°')}
      <label class="ec-field">匹配方案<select data-net></select></label>
      <label class="ec-field">元件取值<select data-round><option value="e24">E24 标称值</option><option value="ideal">理论精确值</option></select></label>
    </div><p class="ec-note" data-origin></p>
    <div class="card-head"><h2>仪器扫频</h2></div>
    <label class="ec-field">采集方式<select data-source><option value="vna">NanoSDR · VNA S11</option><option value="scope">示波器 + 信号源</option></select></label>
    <div data-vna><p class="ec-note">TX 经功分器分到 RX2 参考和反射电桥，电桥反射口接 RX1，DUT 接测试口。沿用网分的扫频范围、功率和校准。</p>
      <button class="btn btn-sm" data-open-vna>网分设置与校准</button></div>
    <div data-scope hidden><p class="ec-note">信号源 CH1 → Rs → DUT → 地。示波器 CH1 测 Rs 前端，CH2 测 DUT 上端。两探头共地，使用高阻输入、相同衰减并校正通道时差。</p>
      <div class="sm-inputs">${numeric('取样电阻 Rs','rs',1000,'Ω')}${numeric('起始频率','start',1,'kHz')}${numeric('终止频率','stop',100,'kHz')}${numeric('扫频点数','count',31,'点')}${numeric('源幅度','amp',0.5,'Vpp')}</div></div>
    <div class="btn-row sm-actions"><button class="btn btn-primary" data-start>单次扫频</button><button class="btn" data-read>读取最近曲线</button>
      <button class="btn" data-stop hidden>停止</button></div><p class="sm-status" role="status" data-status></p></section>
    <section class="card ec-results"><div class="card-head"><h2>匹配结论</h2></div><div data-conclusion></div>
      <p class="ec-error" role="status"></p><div class="sm-marker" hidden><label>扫频标记 <input type="range" min="0" value="0" step="1"></label>
      <button class="btn btn-sm" data-save-ref>存为装配前参考</button><button class="btn btn-sm" data-clear-ref hidden>清除参考</button><button class="btn btn-sm" data-manual>转为手动输入</button></div>
      <dl class="ec-metrics"></dl><div class="ec-drawing"></div></section>`;
  const q = s => pane.querySelector(s);
  const field = key => q('[name="'+key+'"]');
  let reference = null, trace = null, valid = [], index = 0, choice = 0, busy = false, active = null;
  const status = text => { q('[data-status]').textContent = text; };
  const readNumber = (key,min=-Infinity) => {
    const v = field(key).valueAsNumber;
    if (!Number.isFinite(v) || v < min) throw new Error('请检查' + field(key).closest('label').firstElementChild.textContent + '。');
    return v;
  };
  function render() {
    const metrics = q('dl'), drawing = q('.ec-drawing'), conclusion = q('[data-conclusion]');
    q('.sm-marker').hidden = !trace;
    q('[data-origin]').textContent = trace ? trace.name + ' · 有效点 ' + valid.length + '/' + trace.points.length +
      '。拖动标记或点选圆图上的曲线。' : '手动负载。输入复阻抗，或点击圆内设置负载。';
    const mode = trace ? 'z' : q('[data-format]').value;
    q('[data-format]').disabled = !!trace;
    for (const key of ['r','x','z0']) field(key).readOnly = !!trace;
    for (const [key,show] of Object.entries({r:mode==='z',x:mode==='z',mag:mode==='gamma',swr:mode==='vswr',phase:mode!=='z'})) {
      field(key).closest('label').hidden = !show;
    }
    q('[data-clear-ref]').hidden = !reference;
    try {
      const f = trace ? valid[index].f : readNumber('freq',Number.MIN_VALUE)*1e6;
      const z0 = readNumber('z0',Number.MIN_VALUE);
      let z;
      if (trace) z = valid[index];
      else if (mode==='z') z = {r:readNumber('r'),x:readNumber('x')};
      else {
        const vswr = mode==='vswr' ? readNumber('swr',1) : 1;
        const mag = mode==='gamma' ? readNumber('mag',0) : (vswr-1)/(vswr+1);
        if (mag>1) throw new Error('无源负载的反射幅度应在 0 至 1 之间。');
        const angle = readNumber('phase')*Math.PI/180;
        const re = mag*Math.cos(angle), im=mag*Math.sin(angle);
        if ((1-re)**2+im**2<1e-20) throw new Error('该点为开路极限，无法得到有限负载的 LC 匹配方案。');
        z = impedance(re,im,z0);
        if (mag===1) z.r=0;
        field('r').value=num(z.r,12); field('x').value=num(z.x,12);
      }
      if (![f,z0,z.r,z.x].every(Number.isFinite) || f<=0) throw new Error('参数超出数值范围。');
      const s = reflection(z,z0);
      if (!Number.isFinite(s.mag)) throw new Error('该负载的反射系数无有限值。');
      const solutions = synthesize(z,z0,f);
      choice = Math.min(choice, Math.max(0,solutions.length-1));
      const selector = q('[data-net]');
      selector.innerHTML = solutions.map((net,i) => `<option value="${i}">方案 ${i+1} · ${net.length ? net.map(e=>(e.position==='series'?'串':'并')+e.kind).reverse().join(' → ') : '直连'}</option>`).join('');
      selector.value = String(choice);
      selector.disabled = solutions.length < 2;
      const exact = solutions[choice] || [];
      const net = q('[data-round]').value === 'e24' ? roundedNetwork(exact) : exact;
      const matched = inputZ(z,net,f);
      const result = reflection(matched,z0);
      const action = net.slice().reverse().map(elementName).join('，再');
      const text = !solutions.length ? (z.r===0?'负载没有实部，理想无损 LC 无法把它匹配到正实阻抗。':z.r<0?'该点呈负电阻，无法用无损 LC 匹配到正实阻抗。若 DUT 为无源，请检查校准及两通道的幅相误差。':'参数超出可解范围。') :
        net.length ? '从源端往负载接，先' + action + '。' : '负载已匹配，可直接连接。';
      conclusion.innerHTML = `<strong>${text}</strong>` + (net.length ?
        `<p>在 ${fmt(f,'Hz')}，预计输入 ${complex(matched.r,matched.x)} Ω，VSWR 从 ${num(s.swr)} 变为 ${num(result.swr)}。${result.swr>s.swr?'此取值的预计驻波比升高，可改选其他方案或直连。':''}理论值按源端到负载顺序为 ${exact.slice().reverse().map(elementName).join('、')}。</p>${schematic(net)}` : '');
      const den = z.r*z.r+z.x*z.x;
      const items = [['负载阻抗',complex(z.r,z.x)+' Ω'],['归一化阻抗',complex(z.r/z0,z.x/z0)],['导纳 Y',den?complex(1e3*z.r/den,-1e3*z.x/den)+' mS':'∞'],
        ['反射系数 Γ',complex(s.re,s.im)],['|Γ| ∠ 相位',num(s.mag)+' ∠ '+(s.mag?num(Math.atan2(s.im,s.re)*180/Math.PI)+'°':'—')],
        ['驻波比 VSWR',s.swr===null?'无源定义不适用':s.swr===Infinity?'∞':num(s.swr)],['回波损耗',fmt(s.loss,'dB')],['反射功率占比',num(100*s.mag**2)+' %']];
      if (z.x) items.push([z.x>0?'负载串联等效 L':'负载串联等效 C',z.x>0?fmt(z.x/(2*Math.PI*f),'H'):fmt(-1/(2*Math.PI*f*z.x),'F')]);
      metrics.innerHTML = items.map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
      drawing.innerHTML = grid(s,z,net,f,z0,trace) + '<p class="sm-legend">蓝点为负载，橙线为匹配路径，中心十字为目标；虚线网格为导纳。</p>' +
        (trace ? response(trace,net,z,reference) : '');
      addExportButtons(conclusion); addExportButtons(drawing);
      q('.ec-error').textContent = '';
    } catch (e) {
      q('.ec-error').textContent = e.message;
      for (const el of [metrics,drawing,conclusion,q('[data-net]')]) el.replaceChildren();
    }
  }
  function mark(i) {
    index = i;
    const p = valid[i];
    field('r').value = num(p.r,12);
    field('x').value = num(p.x,12);
    field('freq').value = String(p.f/1e6);
    field('z0').value = String(trace.z0);
    q('[type=range]').value = i;
    render();
  }
  function accept(data, target) {
    const usable = data.points.filter(Boolean);
    if (!usable.length) throw new Error('本次没有可用频点。请检查接线、参考幅度、通道时差及校准；过载、弱参考和奇异点已排除。');
    q('[data-format]').value='z';
    valid = usable; trace = data; choice = 0;
    const i = valid.reduce((best,p,k)=>Math.abs(p.f-target)<Math.abs(valid[best].f-target)?k:best,0);
    q('[type=range]').max = valid.length-1;
    mark(i);
  }
  function sourceView() {
    q('[data-scope]').hidden = q('[data-source]').value !== 'scope';
    q('[data-vna]').hidden = !q('[data-scope]').hidden;
  }
  q('[data-source]').onchange = () => { sourceView(); status(''); };
  q('[data-open-vna]').onclick = () => { L.showView('sdr'); L.emit('open-vna'); };
  q('[type=range]').oninput = e => mark(Number(e.target.value));
  q('[data-format]').onchange = render;
  q('[data-save-ref]').onclick = () => {
    reference=trace;
    status('已保存装配前参考：'+trace.name+'。装好元件后保持相同接线与扫频范围，重新采集以对比。');
    render();
  };
  q('[data-clear-ref]').onclick = () => { reference=null; status(''); render(); };
  q('[data-manual]').onclick = () => { trace=null; valid=[]; q('[data-format]').value='z'; status(''); render(); };
  q('[data-net]').onchange = e => { choice=Number(e.target.value); render(); };
  q('[data-round]').onchange = render;
  for (const key of ['r','x','freq','z0','mag','phase','swr']) field(key).oninput = () => { if (!trace) render(); };
  field('freq').onchange = () => {
    if (trace) {
      const f = field('freq').valueAsNumber*1e6;
      if (Number.isFinite(f) && f>0) accept(trace,f); else mark(index);
    }
  };
  q('[data-reset]').onclick = () => {
    trace=null; reference=null; valid=[]; choice=0; q('[data-format]').value='z'; status('');
    for (const key of ['r','x','freq','z0','mag','phase','swr']) field(key).value=field(key).defaultValue;
    q('[data-round]').selectedIndex=0; render();
  };
  q('.ec-drawing').onclick = e => {
    const svg = e.target.closest('.ec-smith');
    if (!svg) return;
    const p = new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
    const re=(p.x-240)/158, im=(188-p.y)/158;
    if (Math.hypot(re,im)>1.000001) return;
    if (trace) {
      let best=0, distance=Infinity;
      valid.forEach((z,i)=>{
        const s=reflection(z,trace.z0), d=Math.hypot(re-s.re,im-s.im);
        if (d<distance) {best=i; distance=d;}
      });
      mark(best);
    } else if ((1-re)**2+im**2>1e-12) {
      const z=impedance(re,im,readNumber('z0',Number.MIN_VALUE));
      q('[data-format]').value='z';
      field('r').value=num(z.r,8); field('x').value=num(z.x,8); render();
    }
  };
  function setBusy(value) {
    busy=value;
    for (const key of ['start','read','source','open-vna','reset']) q('[data-'+key+']').disabled=value;
    for (const input of q('[data-scope]').querySelectorAll('input')) input.disabled=value;
    q('[data-stop]').hidden=!active;
  }
  async function capture(start, markerFreq) {
    if (busy) return;
    const source=q('[data-source]').value;
    const target=markerFreq || field('freq').valueAsNumber*1e6;
    setBusy(true);
    status(start?'正在请求扫频…':'正在读取最近一次采集…');
    try {
      if (source==='vna') {
        let state=await L.api('/api/sdr/vna');
        if (state.running) throw new Error('网分正在采集。请等待本次扫频结束，再读取曲线。');
        if (start) {
          if (state.params.mode!=='s11' || !state.vector) throw new Error('请在网分设置中选择 S11 和 RX2 矢量参考。');
          if (!state.cal_applied) throw new Error('请先在电桥测试面完成反射校准，再接回 DUT。');
          const previous=state.sweeps;
          await L.post('/api/sdr/vna/start',{continuous:false});
          active={source,previous};
          setBusy(true);
          do {
            await wait(350);
            state=await L.api('/api/sdr/vna');
            status('VNA · '+state.message+' · '+Math.round(state.progress*100)+'%');
          } while (state.running);
          if (state.state==='error' || state.sweeps!==previous+1 || !state.message.startsWith('完成')) {
            throw new Error(state.message || '本次扫频未完成。');
          }
        }
        const t=await L.api('/api/sdr/vna/trace');
        // Older running hosts lack per-trace completion metadata. Their array
        // also contains zero-filled, unacquired points after a stopped sweep.
        if (!t.f?.length) throw new Error('网分尚无扫频曲线。');
        if (t.complete===false || (t.complete===undefined &&
          (state.progress!==1 || !state.message.startsWith('完成'))) || t.sweep!==state.sweeps) {
          throw new Error('需要一次完整的 DUT 扫频。请重新单次扫频，避免使用未采集的频点。');
        }
        accept(vnaTrace(t,t.sim ?? (start ? Boolean(state.sim_duts) : undefined)),target);
      } else {
        let state;
        if (start) {
          const rs=readNumber('rs',Number.MIN_VALUE), z0=readNumber('z0',Number.MIN_VALUE);
          const low=readNumber('start',0.000001)*1e3, high=readNumber('stop',0.000001)*1e3;
          const count=readNumber('count',2), amplitude=readNumber('amp',0.002);
          if (high<=low || high>25e6) throw new Error('示波器扫频要求终止频率高于起始频率，最高 25 MHz。');
          if (!Number.isInteger(count) || count>2000) throw new Error('点数须为 2 至 2000 之间的整数。');
          const devices=(await L.api('/api/center/devices')).devices;
          const pair=devices.filter(d=>['scope','awg'].includes(d.id));
          const sim=pair.every(d=>d.sim);
          if (!sim && pair.some(d=>d.sim)) throw new Error('示波器和信号源须同为实物，或同用模拟台。');
          const params={start:low,stop:high,points:count,amplitude,spacing:'log',in_ch:1,out_ch:2,
            awg_ch:1,offset:0,output_off:true,smith_fixture:{rs,z0,sim}};
          state=(await L.post('/api/joint/start',{type:'bode',params})).state;
          active={source,id:state.id,started:state.started_at};
          setBusy(true);
          let lastCount=0;
          do {
            state=(await L.api('/api/joint/state')).state;
            if (state.id!==active.id || state.started_at!==active.started) throw new Error('联合测量已切换任务。');
            status('双通道扫频 · '+state.done+'/'+state.total+' 点 · '+state.message);
            if (state.running && state.done>lastCount) {
              const partial=scopeTrace(state);
              if (partial.points.some(Boolean)) accept(partial,target);
              lastCount=state.done;
            }
            if (state.running) await wait(450);
          } while (state.running);
        } else state=(await L.api('/api/joint/state')).state;
        if (state.error) throw new Error(state.error);
        if (!state.points?.length) throw new Error(state.message || '没有可读取的示波器扫频。');
        accept(scopeTrace(state),target);
        if (state.running || state.done<state.total) {
          status('部分曲线 · 已采集 '+state.done+'/'+state.total+' 点'); return;
        }
      }
      status(trace.name+' · 已载入 '+valid.length+' 个有效频点，蓝线显示原始负载。');
    } catch (e) {
      status(e.message);
    } finally {
      active=null; setBusy(false);
    }
  }
  q('[data-start]').onclick=()=>capture(true);
  q('[data-read]').onclick=()=>capture(false);
  q('[data-stop]').onclick=async()=>{
    const run=active;
    if (!run) return;
    try {
      if (run.source==='vna') {
        const st=await L.api('/api/sdr/vna');
        if (active===run && st.running && st.sweeps===run.previous) await L.post('/api/sdr/vna/stop',{});
      } else {
        const {state}=await L.api('/api/joint/state');
        if (active===run && state.running && state.started_at===run.started && state.id===run.id) await L.post('/api/joint/stop',{});
      }
    } catch (e) { status(e.message); }
  };
  pane.addEventListener('smith-source',e=>{
    if (busy) return;
    q('[data-source]').value=e.detail.source;
    sourceView();
    if (e.detail.read) capture(false,e.detail.f);
  });
  render();
}
