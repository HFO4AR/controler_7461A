// The basis solves x'' + 2ζω x' + ω²x = 0 for arbitrary initial conditions.
const tau = 2 * Math.PI;
export const short = value => String(Number(value.toPrecision(4)));

export function series(title, xUnit, yUnit, xs, at, logX = false) {
  return {title, xUnit, yUnit, logX, points:xs.map(x => ({x, y:at(x)}))};
}
export function span(end, count = 200) {
  return Array.from({length:count + 1}, (_, i) => end * (i / count));
}
export function logSpan(start, end, extra = []) {
  const xs = Array.from({length:401}, (_, i) => start * (end/start) ** (i/400));
  xs[0] = start;
  xs[xs.length - 1] = end;
  return [...new Set(xs.concat(extra.filter(x => x >= start && x <= end)))].sort((a,b) => a-b);
}

export function dynamics(w, zeta) {
  const a = w * zeta;
  let basis, end, fast = 0;
  if (zeta < 1) {
    const b = w * Math.sqrt((1-zeta)*(1+zeta));
    basis = t => {
      const decay = Math.exp(-a*t);
      const s = decay * Math.sin(b*t)/b;
      return [decay*Math.cos(b*t) + a*s, s];
    };
    end = Math.min(8/a, 8*tau/b);
  } else if (zeta === 1) {
    basis = t => [Math.exp(-w*t)*(1+w*t), t*Math.exp(-w*t)];
    end = 8/w;
  } else {
    const factor = zeta + Math.sqrt((zeta-1)*(zeta+1));
    const slow = -w/factor, quick = -w*factor;
    basis = t => {
      const e = Math.exp(slow*t);
      const s = -e*Math.expm1((quick-slow)*t)/(slow-quick);
      return [e - slow*s, s];
    };
    end = -8/slow;
    fast = -6/quick;
  }
  return {basis, times:() => [...new Set([...span(end,480), ...span(fast,60)])].sort((a,b)=>a-b)};
}
const dampingName = z => z === 0 ? '无阻尼' : z < 1 ? '欠阻尼' : z === 1 ? '临界阻尼' : '过阻尼';
const frequencyFields = [['start','起始频率','Hz',0.01],['stop','终止频率','Hz',100],['probe','读数频率','Hz',1]];
function coefficients(text) {
  const tokens = text.trim().split(/[\s,，]+/);
  if (!tokens.every(t=>/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(t) && Number.isFinite(Number(t)))) {
    throw new Error('系数须用空格或逗号分隔，可输入小数或科学计数法。');
  }
  const c = tokens.map(Number);
  if (c.length > 9) throw new Error('每个多项式最多支持八阶。');
  const first = c.findIndex(v => v !== 0);
  if (first < 0) throw new Error('分子和分母均须至少有一个非零系数。');
  return c.slice(first);
}
function polynomial(c,w) {
  let real = 0, imag = 0;
  for (const a of c) [real,imag] = [a-w*imag,w*real];
  return {mag:Math.hypot(real,imag), phase:Math.atan2(imag,real)*180/Math.PI};
}
function wrap(degrees) { return degrees > 180 ? degrees-360 : degrees < -180 ? degrees+360 : degrees; }

export const controlTools = {
  secondOrder:{
    name:'二阶系统阶跃响应', keywords:'控制理论 超调量 峰值时间 阻尼比 伺服',
    note:'标准连续二阶低通。输入为 t = 0 的阶跃，初始状态为零，频率按 Hz 输入。低阻尼时显示前八个周期。',
    fields:[['fn','无阻尼固有频率','Hz',5],['zeta','阻尼比 ζ','',0.5,'nonnegative'],['gain','静态增益','',1],['step','阶跃幅度','',1,'signed']],
    sweep:['zeta','超调量'],
    solve({fn,zeta,gain,step}) {
      const w=tau*fn, target=gain*step, model=dynamics(w,zeta);
      const b=zeta<1 ? w*Math.sqrt(1-zeta*zeta) : 0;
      const overshoot=b ? 100*Math.exp(-Math.PI*zeta*w/b) : 0;
      const metrics=[['阻尼状态',dampingName(zeta)],['输出终值',zeta>0 || !step ? target : '持续振荡'],
        ['超调量',step ? overshoot : '无阶跃','%'],['首次峰值时间',b && step ? Math.PI/b : '无峰值','s']];
      return {metrics, advice:step===0 ? '阶跃幅度为零，输出保持为零。' :
        zeta===0 ? '响应持续振荡，无法收敛到目标值。' :
        dampingName(zeta)+'响应，输出收敛至 '+short(target)+'，理论超调 '+short(overshoot)+'%。',
        curves:()=>[series('阶跃响应','时间 / s','输出',model.times(),t=>target*(1-model.basis(t)[0]))]};
    }
  },
  transferBode:{
    name:'传递函数 Bode 图', keywords:'伯德 波特 频率响应 幅频 相频 Laplace 拉普拉斯',
    note:'输入连续系统 G(s) 的分子和分母系数，按 s 的降幂排列，缺项填 0。例如 1 / (s² + 2s + 1) 填「1」与「1 2 1」。相位曲线按相邻采样点展开。',
    fields:[['numerator','分子系数','','1','text'],['denominator','分母系数','','1 2 1','text'],...frequencyFields],
    sweep:['probe','增益'],
    solve({numerator,denominator,start,stop,probe}) {
      if (!(stop>start && probe>=start && probe<=stop)) throw new Error('频率范围须递增，且包含读数频率。');
      const n=coefficients(numerator), d=coefficients(denominator);
      const at=f=>{
        const a=polynomial(n,tau*f), b=polynomial(d,tau*f);
        if (!Number.isFinite(a.mag) || !Number.isFinite(b.mag)) throw new Error('多项式数值超出范围，请调整系数或频率。');
        return {db:a.mag && b.mag ? 20*(Math.log10(a.mag)-Math.log10(b.mag)) : null,
          phase:a.mag && b.mag ? wrap(a.phase-b.phase) : null, zero:a.mag===0, pole:b.mag===0};
      };
      const reading=at(probe);
      return {metrics:[['读数频率',probe,'Hz'],['增益',reading.db ?? (reading.zero && !reading.pole ? '−∞ dB' : '奇点'),'dB'],
        ['相位（主值）',reading.phase ?? '未定义','°']],
        advice:reading.db===null ? '读数频率落在零点或奇点，相位未定义。' :
          short(probe)+' Hz 处增益为 '+short(reading.db)+' dB，相位主值为 '+short(reading.phase)+'°。',
        curves:()=>{
          const xs=logSpan(start,stop,[probe]);
          let previous=null;
          const rows=xs.map(x=>{
            const {db,phase}=at(x);
            const angle=phase===null || previous===null ? phase : phase+360*Math.round((previous-phase)/360);
            previous=angle;
            return {x,db,angle};
          });
          return [['增益','dB','db'],['展开相位','°','angle']].map(([title,yUnit,key])=>({
            title,yUnit,xUnit:'频率 / Hz',logX:true,points:rows.map(row=>({x:row.x,y:row[key]}))}));
        }};
    }
  },
  pidLoop:{
    name:'PID 闭环跟踪', keywords:'控制器 PI PD 比例 积分 微分 伺服 稳态误差',
    note:'一阶对象 K/(τs+1)，单位负反馈，微分作用于测量值。零初始条件、单位阶跃给定，忽略时延、执行器饱和与微分滤波。',
    fields:[['gain','对象增益 K','',1],['lag','对象时间常数 τ','s',1],['kp','比例增益 Kp','',2,'nonnegative'],
      ['ki','积分增益 Ki','1/s',3,'nonnegative'],['kd','微分增益 Kd','s',0.1,'nonnegative']],
    sweep:['kp','闭环初始斜率'],
    solve({gain,lag,kp,ki,kd}) {
      const a=lag+gain*kd, b=1+gain*kp, c=gain*ki, slope=gain*kp/a;
      let curve, metrics, final;
      if (ki===0) {
        final=gain*kp/b;
        const tc=a/b;
        metrics=[['闭环时间常数',tc,'s']];
        curve=()=>series('单位给定阶跃','时间 / s','输出',span(6*tc),t=>-final*Math.expm1(-t/tc));
      } else {
        final=1;
        const w=Math.sqrt(c/a), zeta=b/(2*a*w), model=dynamics(w,zeta);
        metrics=[['闭环固有频率',w/tau,'Hz'],['闭环阻尼比',zeta]];
        curve=()=>series('单位给定阶跃','时间 / s','输出',model.times(),t=>{
          const [c0,s0]=model.basis(t);
          return 1-c0+slope*s0;
        });
      }
      return {metrics:[['输出终值',final],['稳态误差',1-final],['闭环初始斜率',slope,'1/s'],...metrics],
        advice:'单位给定阶跃的输出终值为 '+short(final)+'，稳态跟踪误差为 '+short(1-final)+'。',
        curves:()=>[curve()]};
    }
  },
  loopMargins:{
    name:'稳定裕度与临界增益', keywords:'控制理论 相位裕度 增益裕度 穿越频率 Routh 劳斯 稳定性',
    note:'单位负反馈，开环 L(s) = K/[s(1+T₁s)(1+T₂s)]。按唯一的 0 dB 和 −180° 交叉点求裕度，临界增益由闭环特征方程求得。',
    fields:[['gain','环路增益 K','1/s',10],['t1','惯性时间 T₁','s',0.1],['t2','惯性时间 T₂','s',0.02]],
    sweep:['gain','相位裕度'],
    solve({gain,t1,t2}) {
      const mag=w=>Math.log(gain/w)-Math.log(Math.hypot(1,t1*w))-Math.log(Math.hypot(1,t2*w));
      const phase=w=>-90-(Math.atan(t1*w)+Math.atan(t2*w))*180/Math.PI;
      const limit=1/t1+1/t2, wp=1/Math.sqrt(t1*t2);
      let low=Math.log(Math.min(gain,1/t1,1/t2)/4), high=Math.log(gain);
      for(let i=0;i<80;i++) {
        const mid=(low+high)/2;
        if(mag(Math.exp(mid))>0) low=mid; else high=mid;
      }
      const wg=Math.exp((low+high)/2), gm=20*Math.log10(limit/gain), pm=180+phase(wg);
      const state=Math.abs(gain-limit)<=8*Number.EPSILON*limit ? '临界稳定' : gain<limit ? '稳定' : '不稳定';
      return {metrics:[['闭环判断',state],['相位裕度',pm,'°'],['增益裕度',gm,'dB'],['0 dB 交叉频率',wg/tau,'Hz'],
        ['−180° 交叉频率',wp/tau,'Hz'],['临界增益',limit,'1/s']],
        advice:'闭环'+state+'。当前增益 '+short(gain)+'，临界增益 '+short(limit)+'，相位裕度 '+short(pm)+'°。',
        curves:()=>{
          const xs=logSpan(Math.min(wg,wp)/tau/10,Math.max(wg,wp)/tau*10,[wg/tau,wp/tau]);
          return [series('开环增益','频率 / Hz','dB',xs,f=>20*mag(tau*f)/Math.LN10,true),
            series('开环相位','频率 / Hz','°',xs,f=>phase(tau*f),true)];
        }};
    }
  }
};

const mechanicalFields=[['mass','质量 m','kg',2],['k','弹簧刚度 k','N/m',20000],['zeta','阻尼比 ζ','',0.05]];
export const vibrationTools={
  freeVibration:{
    name:'单自由度自由振动',keywords:'弹簧 质量 阻尼 自振频率 初始位移 初速度',
    note:'线性弹簧、黏性阻尼，无外力。根据初始位移和速度计算位移时程，低阻尼时显示前八个周期。',
    fields:[...mechanicalFields.slice(0,2),[...mechanicalFields[2],'nonnegative'],['x0','初始位移','mm',2,'signed'],['v0','初始速度','mm/s',0,'signed']],
    sweep:['mass','固有频率'],
    solve({mass,k,zeta,x0,v0}) {
      const w=Math.sqrt(k/mass), model=dynamics(w,zeta);
      return {metrics:[['固有频率',w/tau,'Hz'],['阻尼系数',2*mass*w*zeta,'N·s/m'],
        ['阻尼振动频率',zeta<1?w*Math.sqrt(1-zeta*zeta)/tau:'非振荡','Hz'],['阻尼状态',dampingName(zeta)]],
        advice:'固有频率 '+short(w/tau)+' Hz，当前系统为'+dampingName(zeta)+'。',
        curves:()=>[series('自由振动位移','时间 / s','mm',model.times(),t=>{
          const [c,s]=model.basis(t); return x0*c+v0*s;
        })]};
    }
  },
  forcedVibration:{
    name:'简谐力激励响应',keywords:'共振 频响 动态放大系数 强迫振动 位移 相位',
    note:'单自由度黏性阻尼系统，正弦力作用于质量块。输入力与输出位移均为峰值。频响只计算稳态，阻尼比须大于零。',
    fields:[...mechanicalFields,['force','激振力峰值','N',10],['freq','激励频率','Hz',16]],
    sweep:['freq','位移幅值'],
    solve({mass,k,zeta,force,freq}) {
      const fn=Math.sqrt(k/mass)/tau, r=freq/fn;
      const amp=f=>1/Math.hypot(1-(f/fn)**2,2*zeta*f/fn);
      const scale=1000*force/k, peak=fn*Math.sqrt(Math.max(0,1-2*zeta*zeta)), x=scale*amp(freq);
      return {metrics:[['固有频率',fn,'Hz'],['位移幅值',x,'mm'],['动态放大系数',amp(freq)],['位移相位',-Math.atan2(2*zeta*r,1-r*r)*180/Math.PI,'°'],
        ['位移幅值峰频',peak,'Hz']],
        advice:'在 '+short(freq)+' Hz 激励下，稳态位移峰值为 '+short(x)+' mm。'+(peak?'位移共振峰在 '+short(peak)+' Hz。':'最大幅值出现在静载极限。'),
        curves:()=>[series('位移频响','频率 / Hz','mm',logSpan(Math.min(freq,fn,peak||fn)/10,Math.max(freq,fn)*10,[freq,fn,peak]),f=>scale*amp(f),true)]};
    }
  },
  isolation:{
    name:'基座振动隔离',keywords:'隔振 传递率 隔振率 频率比 底座',
    note:'基座做简谐位移激励，输出为质量块绝对位移。传递率是两个位移峰值之比，阻尼为线性黏性阻尼。',
    fields:[...mechanicalFields,['freq','基座激励频率','Hz',40],['base','基座位移峰值','mm',0.2]],
    sweep:['freq','位移传递率'],
    solve({mass,k,zeta,freq,base}) {
      const fn=Math.sqrt(k/mass)/tau, threshold=Math.SQRT2*fn;
      const trans=f=>{const r=f/fn;return Math.hypot(1,2*zeta*r)/Math.hypot(1-r*r,2*zeta*r);};
      const ratio=trans(freq);
      return {metrics:[['固有频率',fn,'Hz'],['隔振起始频率',threshold,'Hz'],['位移传递率',ratio],['质量块位移峰值',base*ratio,'mm']],
        advice:'当前位移传递率为 '+short(ratio)+'。激励频率高于 '+short(threshold)+' Hz 时，质量块振幅小于基座振幅。',
        curves:()=>[series('位移传递率','频率 / Hz','幅值比',logSpan(Math.min(freq,fn)/10,Math.max(freq,threshold)*10,[freq,fn,threshold]),trans,true)]};
    }
  }
};
