import {feedback, filter, buck, rcStep} from './electronics.mjs';
import {addExportButtons} from './plot-export.mjs';

const {esc}=window.Lab;
const number = x => String(Number(x.toPrecision(6)));
// Select a meaningful starting experiment; the user can change either axis.
const defaults = {
  ohm:['i','功率'], divider:['load','带载输出'], led:['v','预计电流'], bridge:['r4','差分输出'],
  opamp:['rf','估算带宽'], slew:['f','所需压摆率'], schmitt:['rfb','迟滞宽度'], shunt:['i','放大输出'],
  ntc:['temp','分压输出'], noise:['bw','电压噪声 RMS'], rlc:['f','阻抗幅值'], rl:['l','时间常数'],
  sallen:['k','品质因数 Q'], timer555:['c','频率'], bucksize:['f','计算电感'], boost:['l','电感峰值'],
  ldo:['i','器件耗散'], thermal:['p','估算结温'], hold:['ms','所需有效电容'], rectifier:['i','最低滤波电容'],
  battery:['watts','估计续航'], transformer:['ns','二次侧有效值'], gate:['f','驱动功率'],
  adc:['vin','十进制码'], pwm:['arr','PWM 频率'], pwmaverage:['d','平均电压'], i2c:['cap','最大上拉'],
  uart:['baud','传输时间'], fft:['f','混叠后频率'], dbm:['dbm','有效值'], db:['db','电压比'],
  pad:['loss','中心对地电阻'], waveform:['pp','平均功率'], scopebw:['bw','系统等效带宽'],
  trace:['width','直流压降'], via:['n','压降'], ppm:['h','累计走时误差'],
  bode:['probe','增益'], rc:['r','时间常数'], ripple:['esr','输出纹波'], feedback:['vout','标称输出']
};
const integers = new Set(['adc.bits','adc.code','uart.bits','uart.frames','pwm.psc','pwm.arr','pwm.ccr',
  'fft.n','via.n','led.n','battery.s','battery.p','transformer.ns','transformer.np','dmm.digits']);

function numericResults(id,tool,v) {
  if (tool.solve) return tool.solve(v).metrics;
  switch (id) {
    case 'feedback': {
      const m=feedback(v.vout,v.vref,v.lower*1e3);
      return [['标称输出',m.actual,'V'],['E24 上臂',m.upper,'Ω'],['输出偏差',m.error,'%']];
    }
    case 'bode': {
      if (v.stop<=v.start || v.probe<v.start || v.probe>v.stop) throw new Error('超出扫频区间');
      const m=filter(v.kind,v.r,v.c*1e-9,v.l*1e-3), p=m.at(v.probe);
      return [['增益',p.db,'dB'],['相位',p.phase,'°'],['特征频率',m.f0,'Hz']];
    }
    case 'ripple': {
      const b=buck(v.vin,v.vout,v.load,v.freq*1e3,v.l*1e-6,v.c*1e-6,v.esr*1e-3);
      return [['输出纹波',b.ripple,'V'],['峰峰电流',b.delta,'A'],['占空比',100*b.duty,'%']];
    }
    case 'rc': {
      const m=rcStep(v.r*1e3,v.c*1e-6,v.initial,v.final);
      return [['时间常数',m.tau,'s'],['10%–90% 时间',m.rise,'s']];
    }
  }
}

function recommendation(id, v, rows) {
  const values=rows.map(r=>r[1]);
  switch(id) {
    case 'wavelength': return v.mode==='frequency' ? '介质中波长为 '+values[0]+'，真空波长为 '+values[4]+'。' :
      (v.mode==='vacuum'?'真空波长 ':'介质中波长 ')+v.wave+' '+v.waveUnit+' 对应频率 '+values[0]+'。';
    case 'led': return '装 '+values[1]+' 后，LED 电流约 '+values[2]+'，电阻耗散 '+values[3]+'。';
    case 'bjt': return '基极可串 '+values[2]+'，驱动端需提供 '+values[3]+'。';
    case 'i2c': return values[2]==='无可行区间'?'上拉阻值无交集。可减小总线电容、放宽上升时间或提高灌电流能力。':
      '上拉电阻的可用范围为 '+values[0]+' 至 '+values[1]+'，区间内最小 E24 值为 '+values[3]+'。';
    case 'thermal': return '预计结温 '+values[0]+'，'+(v.ambient+v.p*v.theta>v.limit?'已超过设定上限；允许最大耗散为 ':'当前允许最大耗散为 ')+values[3]+'。';
    case 'battery': return '带 '+v.watts+' W 恒功率负载，按所填效率与可用容量估算可运行 '+values[0]+'。';
    case 'slew': return '此正弦摆幅和频率需要 '+values[0]+'，给定器件'+(Math.PI*v.f*v.vpp/1000>v.sr?'会受到压摆率限制。':'满足该压摆率要求。');
    case 'feedback': return '固定下臂后，上臂选 '+values[1]+'，预计输出 '+values[2]+'，与目标偏差 '+values[3]+'。';
    case 'ripple': return '此负载下输出纹波预计 '+values[0]+' 峰峰值，电感峰值电流 '+values[2]+'。';
    case 'boost': return '电感峰值约 '+values[3]+'，为满足纹波目标，输出有效电容至少 '+values[4]+'。';
    case 'lmatch': return values[2]+' 接'+rows[1][0]+' '+values[1]+'；低阻端接'+rows[0][0]+' '+values[0]+'。';
    case 'adc': return values[0]+'（'+values[1]+'）对应 '+values[2]+'，每个码格 '+values[3]+'。';
    case 'fft': return '输入单音落在 '+values[2]+'，当前 FFT 频点间距为 '+values[0]+'。';
    case 'bode': return '在 '+values[1]+' 处，增益 '+values[2]+'，相位 '+values[3]+'。';
    default: return '';
  }
}

function smdPicture(v, result) {
  return `<svg class="ec-part" viewBox="0 0 410 126" role="img" aria-label="贴片电阻丝印与阻值">
    <rect x="64" y="21" width="282" height="67" rx="7" fill="#a6acb2"/><rect x="91" y="21" width="228" height="67" rx="3" fill="#23282c"/>
    <text x="205" y="67" text-anchor="middle" style="font: bold 36px monospace;fill:white">${esc(v.mark.toUpperCase())}</text>
    <text x="205" y="113" text-anchor="middle">${esc(result.metrics[0][1])}</text></svg>`;
}

export function mountExplorer(pane, id, tool, chart, formatMetric) {
  const host=pane.querySelector('[data-explorer]');
  const take=pane.querySelector('[data-pin]'), drop=pane.querySelector('[data-unpin]');
  let values, rows, baseline, xKey, yKey, bounds=null;
  host.innerHTML=id==='smd' ? '<div class="ec-drawing"></div><div class="chip-row"></div>' : `
    <div class="card-head"><h2>参数扫描</h2><button type="button" class="btn btn-sm" data-auto>自动范围</button></div>
    <div class="ec-scan-fields"><label>改变参数<select data-x></select></label><label>观察结果<select data-y></select></label>
    <label>起始值<input data-low type="number" step="any"></label><label>终止值<input data-high type="number" step="any"></label></div>
    <div class="ec-drawing" data-trend></div><p class="ec-note" data-span></p>`;
  const q=s=>host.querySelector(s);
  const choose=(sel,opts,wanted)=>{
    sel.innerHTML=opts.map(([value,label])=>`<option value="${esc(value)}">${esc(label)}</option>`).join('');
    if (opts.some(([v])=>v===wanted)) sel.value=wanted;
    return sel.value;
  };
  function compare() {
    const cells=pane.querySelectorAll('.ec-metrics > div');
    for (const [i,cell] of cells.entries()) {
      cell.querySelector('small')?.remove();
      if (!baseline) continue;
      const ref=baseline.get(rows[i][0]);
      if (ref===undefined) continue;
      const note=document.createElement('small');
      note.textContent='基准 '+ref;
      cell.append(note);
    }
    drop.hidden=!baseline;
    take.textContent=baseline?'更新基准':'保存当前为基准';
  }
  take.onclick=()=>{ if (rows) {baseline=new Map(rows); compare();} };
  drop.onclick=()=>{baseline=null;compare();};
  function draw() {
    try { drawSweep(); }
    catch (error) {
      q('[data-trend]').replaceChildren();
      q('[data-span]').textContent=error.message;
    }
  }
  function drawSweep() {
    const fields=tool.fields.filter(([key])=>typeof values[key]==='number').map(([key,label,unit,...rest])=>
      [key,label,tool.fieldUnit?.(key,values) ?? unit,...rest]);
    const available=numericResults(id,tool,values).filter(r=>Number.isFinite(r[1]));
    const [defaultX,defaultY]=tool.sweep || defaults[id] || [];
    xKey=choose(q('[data-x]'),fields.map(([k,label,u])=>[k,label+(u?' / '+u:'')]),xKey || defaultX);
    yKey=choose(q('[data-y]'),available.map(([label])=>[label,label]),yKey || defaultY);
    const desc=fields.find(([k])=>k===xKey), [key,label,unit]=desc;
    const yUnit=available.find(r=>r[0]===yKey)?.[2] || '';
    const whole=tool.integers?.includes(key) || integers.has(id+'.'+key), current=values[key];
    if (!bounds) {
      let radius=Math.abs(current)*0.5 || 1;
      if (whole) radius=Math.max(2,Math.ceil(radius));
      let low=current-radius, high=current+radius;
      if (desc[4]!=='signed') low=Math.max(low,desc[4]==='nonnegative'?0:(whole?1:high/100));
      if (whole) {low=Math.round(low); high=Math.round(high);}
      q('[data-low]').value=number(low); q('[data-high]').value=number(high);
    }
    const low=q('[data-low]').valueAsNumber, high=q('[data-high]').valueAsNumber;
    const container=q('[data-trend]'), span=q('[data-span]');
    container.replaceChildren();
    if (!(high>low)) { span.textContent='终止值须大于起始值。'; return; }
    const points=[];
    for (let i=0;i<=64;i++) {
      let x=low+(high-low)*i/64;
      if (whole) {x=Math.round(x); if (x<low || x>high || x===points.at(-1)?.x) continue;}
      let y=null;
      if (desc[4]==='signed' || x>0 || (x===0 && desc[4]==='nonnegative')) {
        try {
          const m=numericResults(id,tool,{...values,[key]:x}).find(row=>row[0]===yKey);
          if (Number.isFinite(m?.[1])) y=m[1];
        } catch { /* A circuit can leave its valid domain within the swept range. */ }
      }
      points.push({x,y});
    }
    const valid=points.filter(p=>p.y!==null);
    if (valid.length<2) {span.textContent='此范围内有效采样不足两点，请调整范围或参数。';return;}
    const axis={unit:label+(unit?' / '+unit:''),label:number,
      ticks:Array.from({length:5},(_,i)=>low+(high-low)*i/4),
      marker:current>=low&&current<=high?current:undefined};
    container.innerHTML=chart(yKey+(yUnit?' / '+yUnit:''),points,'y',axis);
    addExportButtons(container);
    const ys=valid.map(p=>p.y);
    const format=v=>formatMetric([yKey,v,yUnit])[1];
    span.textContent= '扫过 '+number(low)+' 至 '+number(high)+(unit?' '+unit:'')+' 时，'+yKey+'范围为 '+
      format(Math.min(...ys))+' 至 '+format(Math.max(...ys))+'。有效采样 '+valid.length+'/'+points.length+' 点。';
  }
  if (id!=='smd') {
    q('[data-x]').onchange=e=>{xKey=e.target.value;bounds=null;draw();};
    q('[data-y]').onchange=e=>{yKey=e.target.value;draw();};
    for (const sel of ['[data-low]','[data-high]']) q(sel).oninput=()=>{bounds=true;draw();};
    q('[data-auto]').onclick=()=>{bounds=null;draw();};
  } else {
    const buttons=q('.chip-row');
    for (const code of ['472','1002','4R7','000']) {
      const b=document.createElement('button'); b.className='chip'; b.textContent=code;
      b.onclick=()=>{const input=pane.querySelector('[name=mark]');input.value=code;input.dispatchEvent(new Event('input',{bubbles:true}));};
      buttons.append(b);
    }
  }
  return function update(v,result) {
    host.hidden=!v; take.disabled=!v;
    const advice=pane.querySelector('[data-advice]');
    advice.textContent='';
    if (!v) { rows=null; return; }
    if (id==='wavelength' && (values?.mode!==v.mode || values?.waveUnit!==v.waveUnit)) {
      xKey=null; yKey=null; bounds=null;
    }
    values=v; rows=result.metrics;
    advice.textContent=result.advice || recommendation(id,v,rows);
    compare();
    if (id==='smd') { q('.ec-drawing').innerHTML=smdPicture(v,result);addExportButtons(q('.ec-drawing')); }
    else draw();
  };
}
