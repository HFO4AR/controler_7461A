import {dynamics, logSpan, series, short, span} from './engineering-dynamics.mjs';

const tau = 2*Math.PI;
const signed = 'signed', nonnegative = 'nonnegative';
const plantGain = ['plant','对象静态增益','',2,signed];
const lagTime = ['lag','对象时间常数 τ','s',4];
const deadTime = ['delay','对象纯滞后 θ','s',1,nonnegative];

function roots(a, b) {
  // Roots of x² + a x + b, using the product to recover a small real root.
  const center = -a/2, delta = center*center-b;
  if (delta < 0) return [[center,Math.sqrt(-delta)],[center,-Math.sqrt(-delta)]];
  const far = center + (center < 0 ? -1 : 1)*Math.sqrt(delta);
  return [[far,0],[far === 0 ? 0 : b/far,0]];
}
function poleText([real,imag]) {
  return imag ? short(real)+(imag>0?' + j':' − j')+short(Math.abs(imag)) : short(real);
}
function checkGain(gain) {
  if (gain === 0) throw new Error('对象增益须为非零值。');
}

export const controlDesignTools = {
  rootLocus:{
    name:'双极点系统根轨迹', keywords:'根轨迹 s 平面 闭环极点 实轴分离点 root locus',
    note:'开环为 K/[(s−p₁)(s−p₂)]，单位负反馈。输入两个实数开环极点，扫描非负增益。图中圆点标出所选 K 对应的闭环极点。',
    fields:[['p1','开环极点 p₁','1/s',0,signed],['p2','开环极点 p₂','1/s',-4,signed],
      ['gain','当前增益 K','',8,nonnegative],['max','扫描最大增益','',20]],
    sweep:['gain','最右极点实部'],
    solve({p1,p2,gain,max}) {
      if (gain>max) throw new Error('当前增益须在扫描范围内。');
      const center=(p1+p2)/2, split=((p1-p2)/2)**2;
      const at=k=>{
        if(k===split) return [[center,0],[center,0]];
        if(k>split) return [[center,Math.sqrt(k-split)],[center,-Math.sqrt(k-split)]];
        return roots(-2*center,p1*p2+k).sort((a,b)=>a[0]-b[0]);
      };
      const poles=at(gain), right=Math.max(...poles.map(p=>p[0]));
      const state=right<0?'渐近稳定':right>0?'不稳定':'存在虚轴极点，非渐近稳定';
      return {metrics:[['闭环判断',state],['闭环极点 1',poleText(poles[0])],['闭环极点 2',poleText(poles[1])],
        ['最右极点实部',right,'1/s'],['分离点增益',split],['分离点位置',center,'1/s']],
        advice:'K = '+short(gain)+' 时，闭环极点为 '+poles.map(poleText).join('、')+'，系统'+state+'。',
        polePlot:()=>{
          const gains=[...new Set([...span(max),gain,...(split<=max?[split]:[])])].sort((a,b)=>a-b);
          const pairs=gains.map(at);
          return {gains, branches:[pairs.map(p=>p[0]),pairs.map(p=>p[1])],selected:poles};
        }};
    }
  },
  specPI:{
    name:'超调与调节时间设计 PI', keywords:'指标 反算 二自由度 I-P 极点配置 2% 5%',
    note:'一阶对象 K/(τs+1)，I-P 结构 u = Ki∫(r−y)dt − Kp·y。用超调确定阻尼，用二阶误差包络进入误差带的时间设计自然频率。限于零初值、连续线性模型。',
    fields:[plantGain,lagTime,['overshoot','目标超调量','%',10],['settle','要求调节时间','s',3],['band','稳态误差带 ±','%',2]],
    sweep:['settle','积分增益 Ki'],
    solve({plant,lag,overshoot,settle,band}) {
      checkGain(plant);
      if(overshoot>=100 || band>=100) throw new Error('超调量和误差带须在 0% 至 100% 之间。');
      const logMp=-Math.log(overshoot/100), hyp=Math.hypot(Math.PI,logMp);
      const zeta=logMp/hyp, rate=-Math.log(band/100*Math.PI/hyp)/settle, w=rate/zeta;
      const kp=(2*rate*lag-1)/plant, ki=w*w*lag/plant;
      const model=dynamics(w,zeta);
      return {metrics:[['比例反馈增益 Kp',kp],['积分增益 Ki',ki,'1/s'],['目标阻尼比',zeta],['目标自然频率',w/tau,'Hz'],
        ['包络进入误差带时间',settle,'s'],['首次峰值时间',Math.PI/(w*Math.PI/hyp),'s']],
        advice:'比例作用于测量，积分作用于误差。取 Kp = '+short(kp)+'、Ki = '+short(ki)+'，单位阶跃的理论超调为 '+short(overshoot)+'%。',
        curves:()=>[series('设计后的单位阶跃','时间 / s','输出',model.times(),t=>1-model.basis(t)[0])]};
    }
  },
  leadLag:{
    name:'超前与滞后补偿设计', keywords:'相位校正 穿越频率 波特图 补偿网络 零点 极点',
    note:'输入待补偿环路在目标频率的幅值与展开相位。令补偿器 C(s) = k(1+sTz)/(1+sTp) 的相位极值位于该频率，同时将环路增益调到 0 dB。设计为单个交叉点的局部指标。',
    fields:[['freq','目标穿越频率','Hz',5],['db','原环路幅值','dB',-6,signed],['phase','原环路展开相位','°',-150,signed],['margin','目标相位裕度','°',60]],
    sweep:['margin','补偿器直流增益'],
    solve({freq,db,phase,margin}) {
      const shift=margin-180-phase;
      if(margin>=180 || Math.abs(shift)>=90) throw new Error('目标裕度须小于 180°，单级所需相移须在 −90° 到 +90° 之间。');
      const ratio=Math.tan((90-shift)*Math.PI/360), w=tau*freq;
      const tz=1/(w*ratio), tp=ratio/w, gain=10**(-db/20)*ratio;
      if(!(gain>0 && Number.isFinite(gain))) throw new Error('输入幅值超出可表示范围。');
      const type=shift>0?'超前':shift<0?'滞后':'纯增益';
      return {metrics:[['补偿形式',type],['补偿器直流增益',gain],['零点时间常数 Tz',tz,'s'],['极点时间常数 Tp',tp,'s'],['设计点相移',shift,'°']],
        advice:'采用'+type+'补偿，k = '+short(gain)+'。在 '+short(freq)+' Hz 处校正后环路为 0 dB、相位 '+short(margin-180)+'°。',
        curves:()=>{
          const xs=logSpan(Math.min(freq,1/(tau*tz),1/(tau*tp))/10,Math.max(freq,1/(tau*tz),1/(tau*tp))*10,[freq]);
          return [series('补偿器增益','频率 / Hz','dB',xs,f=>20*(Math.log10(gain)+Math.log10(Math.hypot(1,tau*f*tz))-Math.log10(Math.hypot(1,tau*f*tp))),true),
            series('补偿器相移','频率 / Hz','°',xs,f=>(Math.atan(tau*f*tz)-Math.atan(tau*f*tp))*180/Math.PI,true)];
        }};
    }
  },
  stateFeedback:{
    name:'二状态反馈极点配置', keywords:'状态空间 可控性 状态反馈 增益矩阵 pole placement',
    note:'连续单输入系统 ẋ = Ax + Bu，反馈 u = −Kx。输入 A、B 和期望二阶特征多项式的自然频率及阻尼比，计算 K。曲线显示单位初始状态 x(0) = [1, 0] 的自由响应。',
    fields:[['a11','A₁₁','',0,signed],['a12','A₁₂','',1,signed],['a21','A₂₁','',-2,signed],['a22','A₂₂','',-3,signed],
      ['b1','B₁','',0,signed],['b2','B₂','',1,signed],['freq','目标自然频率','Hz',1],['zeta','目标阻尼比','',0.7]],
    sweep:['freq','反馈增益 K₁'],
    solve({a11,a12,a21,a22,b1,b2,freq,zeta}) {
      const w=tau*freq;
      // Match trace and determinant of A−BK. v = adj(A)B.
      const v1=a22*b1-a12*b2, v2=a11*b2-a21*b1;
      const det=b1*v2-b2*v1;
      if(Math.abs(det)<=32*Number.EPSILON*Math.hypot(b1,b2)*Math.hypot(v1,v2))
        throw new Error('可控矩阵秩不足或接近奇异，请检查 A 和 B。');
      const tr=a11+a22+2*zeta*w, product=a11*a22-a12*a21-w*w;
      const k1=(tr*v2-b2*product)/det, k2=(b1*product-tr*v1)/det;
      const poles=roots(2*zeta*w,w*w), model=dynamics(w,zeta);
      return {metrics:[['反馈增益 K₁',k1],['反馈增益 K₂',k2],['目标极点 1',poleText(poles[0])],['目标极点 2',poleText(poles[1])]],
        advice:'反馈律 u = −Kx，取 K = ['+short(k1)+', '+short(k2)+']。闭环极点为 '+poles.map(poleText).join('、')+'。',
        curves:()=>{
          const xs=model.times();
          return [series('状态 x₁','时间 / s','状态值',xs,t=>{const [c,s]=model.basis(t); return c+(a11-b1*k1)*s;}),
            series('状态 x₂','时间 / s','状态值',xs,t=>(a21-b2*k1)*model.basis(t)[1])];
        }};
    }
  },
  sampling:{
    name:'一阶对象离散化', keywords:'数字控制 零阶保持 ZOH 欧拉 差分方程 采样周期',
    note:'对象为 K/(τs+1)。按 y[k+1] = a·y[k] + b·u[k] 计算采样状态。可选零阶保持精确解、前向或后向欧拉，查看单位阶跃从 y[0] = 0 起的 32 个采样间隔。',
    fields:[plantGain,lagTime,['ts','采样周期 Ts','s',0.5],['method','离散方法','','zoh',[['zoh','零阶保持'],['forward','前向欧拉'],['backward','后向欧拉']]]],
    sweep:['ts','离散极点'],
    solve({plant,lag,ts,method}) {
      const h=ts/lag;
      const step=method==='zoh'?-Math.expm1(-h):method==='forward'?h:h/(1+h);
      const a=method==='zoh'?Math.exp(-h):method==='backward'?1/(1+h):1-h;
      const b=plant*step;
      const state=method!=='forward' || h<2?'渐近稳定':h===2?'等幅振荡':'不稳定';
      return {metrics:[['离散极点',a],['输入系数 b',b],['采样频率',1/ts,'Hz'],['稳定性',state]],
        advice:'每步输入系数 b = '+short(b)+'，模型'+state+'。前向欧拉渐近稳定要求 Ts < '+short(2*lag)+' s。',
        curves:()=>{
          const points=[];
          let y=0;
          for(let k=0;k<=32 && Number.isFinite(y) && Math.abs(y)<1e300;k++) {
            points.push({x:k*ts,y});
            y+=step*(plant-y);
          }
          const title='单位阶跃采样值'+(points.length<33?'（已截至数值范围）':'');
          return [{title,xUnit:'采样时刻 / s',yUnit:'输出',points}];
        }};
    }
  },
  jury:{
    name:'二阶离散系统稳定性', keywords:'Jury 朱里 z 平面 单位圆 Schur 极点 谱半径',
    note:'对实系数特征多项式 z² + a₁z + a₂ 应用严格 Jury 条件。三个条件均大于零时渐近稳定。谱半径给出离散模态每步的最大倍率。',
    fields:[['a1','一次项系数 a₁','',-1.2,signed],['a2','常数项 a₂','',0.49,signed],['ts','采样周期 Ts','s',0.1]],
    sweep:['a2','谱半径'],
    solve({a1,a2,ts}) {
      const poles=roots(a1,a2), radius=Math.max(...poles.map(p=>Math.hypot(...p)));
      const tests=[(1+a2)+a1,(1+a2)-a1,1-a2];
      const smallest=Math.min(...tests);
      const tol=8*Number.EPSILON*Math.max(1,Math.abs(a1),Math.abs(a2));
      let state='接近单位圆边界，受数值精度限制';
      if(smallest>tol) state='渐近稳定';
      else if(smallest < -tol) state='不稳定';
      else if(smallest===0) state='单位圆边界，非渐近稳定';
      return {metrics:[['稳定性',state],['谱半径',radius],['离散极点 1',poleText(poles[0])],['离散极点 2',poleText(poles[1])],
        ['1 + a₁ + a₂',tests[0]],['1 − a₁ + a₂',tests[1]],['1 − a₂',tests[2]],
        ['主模态衰减时间常数',radius>0 && radius<1?-ts/Math.log(radius):radius===0?0:'无指数衰减','s']],
        advice:'离散极点为 '+poles.map(poleText).join('、')+'，谱半径 '+short(radius)+'，系统'+state+'。'};
    }
  },
  processId:{
    name:'阶跃辨识一阶滞后对象', keywords:'FOPDT 模型辨识 过程增益 时间常数 纯滞后 阶跃试验',
    note:'由单调阶跃响应辨识 K·exp(−θs)/(τs+1)。输入相对施加阶跃时刻的时间，两点分别取总输出变化的 1−exp(−1/3) ≈ 28.35% 和 1−exp(−1) ≈ 63.21%。',
    fields:[['du','输入阶跃变化量','',2,signed],['initial','初始稳态输出','',1,signed],['final','最终稳态输出','',5,signed],
      ['t1','达 28.35% 时刻','s',3],['t2','达 63.21% 时刻','s',7]],
    sweep:['t2','对象时间常数'],
    solve({du,initial,final,t1,t2}) {
      if(!du || initial===final) throw new Error('输入和输出变化量均须非零。');
      const lag=1.5*(t2-t1), rawDelay=t1-lag/3;
      if(lag<=0 || rawDelay < -8*Number.EPSILON*t2) throw new Error('两个时刻须递增，且拟合的纯滞后须非负。');
      const delay=Math.max(0,rawDelay), gain=(final-initial)/du;
      return {metrics:[['对象静态增益',gain],['对象时间常数',lag,'s'],['纯滞后',delay,'s'],['28.35% 对应输出',initial-(final-initial)*Math.expm1(-1/3)],['63.21% 对应输出',initial-(final-initial)*Math.expm1(-1)]],
        advice:'拟合对象 K = '+short(gain)+'、τ = '+short(lag)+' s、θ = '+short(delay)+' s，可将这三个值用于 SIMC PI 整定。',
        curves:()=>[series('拟合阶跃响应','距输入阶跃 / s','输出',[...new Set([...span(delay+6*lag),delay,t1,t2])].sort((a,b)=>a-b),
          t=>initial-(final-initial)*Math.expm1(-Math.max(0,t-delay)/lag))]};
    }
  },
  simcPI:{
    name:'滞后对象 SIMC PI 整定', keywords:'过程控制 温控 IMC 纯滞后 PI 参数 闭环时间常数',
    note:'适用于一阶加纯滞后模型 K·exp(−θs)/(τs+1)。按 SIMC 规则求连续 PI，控制律 u = Kp·e + Ki∫e dt，e = r−y。',
    fields:[plantGain,lagTime,deadTime,['lambda','期望闭环时间常数','s',1]],
    sweep:['lambda','比例增益 Kp'],
    solve({plant,lag,delay,lambda}) {
      checkGain(plant);
      const sum=lambda+delay, kp=lag/(plant*sum), ti=Math.min(lag,4*sum);
      return {metrics:[['比例增益 Kp',kp],['积分增益 Ki',kp/ti,'1/s'],['积分时间 Ti',ti,'s']],
        advice:'取 Kp = '+short(kp)+'，Ki = '+short(kp/ti)+'。采用积分时间参数的控制器填 Ti = '+short(ti)+' s。'};
    }
  }
};
