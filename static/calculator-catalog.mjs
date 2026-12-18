// Fields use the units printed on the form. Metric triples carry SI values
// unless their unit explicitly names a scale (for example dBm or Wh).
import {standardValues} from './electronics.mjs';

const signed = 'signed', zero = 'nonnegative';
const tau = 2 * Math.PI;
const par = (a, b) => 1 / (1 / a + 1 / b);
function requireValue(ok, message) { if (!ok) throw new Error(message); }

function integer(n, min, max, name) {
  requireValue(Number.isInteger(n) && n >= min && n <= max,
    name + '须为 ' + min + ' 到 ' + max + ' 之间的整数。');
}

function percent(n, name) { requireValue(n <= 100, name + '须在 0% 至 100% 之间。'); }

function curve(title, xUnit, yUnit, end, at) {
  return {title, xUnit, yUnit, points: Array.from({length: 121}, (_, i) => {
    const x = end * i / 120;
    return {x, y: at(x)};
  })};
}

function componentPair(name, symbol, unit, scale, a, b, seriesAdds, note) {
  return {name, note, fields: [['a', symbol + '₁', unit, a], ['b', symbol + '₂', unit, b]],
    solve({a, b}) {
      const sum = (a + b) * scale, reciprocal = par(a, b) * scale;
      const siUnit = {R: 'Ω', C: 'F', L: 'H'}[symbol];
      return {metrics: [['串联等效值', seriesAdds ? sum : reciprocal, siUnit],
        ['并联等效值', seriesAdds ? reciprocal : sum, siUnit]]};
    }};
}

const basic = {
  ohm: {
    name: '欧姆定律与功率', note: '已知任意两项，按纯电阻负载的 U = IR、P = UI 求另外两项。输入各量的正值。',
    fields: [['pair', '已知量', '', 'vi', [['vi','电压、电流'],['vr','电压、电阻'],['ir','电流、电阻'],
      ['vp','电压、功率'],['ip','电流、功率'],['rp','电阻、功率']]],
      ['v','电压','V',5],['i','电流','A',0.02],['r','电阻','Ω',250],['p','功率','W',0.1]],
    visible: (key, form) => key === 'pair' || form.pair.includes(key),
    solve({pair,v,i,r,p}) {
      switch (pair) {
        case 'vr': i = v / r; break;
        case 'ir': v = i * r; break;
        case 'vp': i = p / v; break;
        case 'ip': v = p / i; break;
        case 'rp': v = Math.sqrt(p * r); i = v / r; break;
      }
      return {metrics: [['电压',v,'V'],['电流',i,'A'],['电阻',v/i,'Ω'],['功率',v*i,'W']]};
    }
  },
  resistors: componentPair('电阻串并联','R','kΩ',1e3,10,20,true,'两个电阻串联时阻值相加，并联时由电导相加得到等效阻值。'),
  capacitors: componentPair('电容串并联','C','µF',1e-6,10,22,false,'按理想电容计算。并联容量相加，串联时容量倒数相加。'),
  inductors: componentPair('电感串并联','L','µH',1e-6,10,22,true,'适用于两个无磁耦合的理想电感。'),
  standard: {
    name:'E12 / E24 标准阻值',note:'给出目标两侧的标称阻值，按绝对误差选取最接近的一档。',
    fields:[['target','目标电阻','Ω',4750],['series','优选数系','','E24',[['E24','E24'],['E12','E12']]]],
    solve({target,series}) {
      const {lower,upper,nearest} = standardValues(target,series);
      return {metrics:[['最近阻值',nearest,'Ω'],['下邻值（含目标）',lower,'Ω'],['上邻值（含目标）',upper,'Ω'],['相对偏差',100*(nearest/target-1),'%']]};
    }
  },
  divider: {
    name:'带载分压器',note:'负载接在下臂两端。输出等效内阻按电压源短路、负载断开时计算。',
    fields:[['vin','输入电压','V',5,signed],['top','上臂','kΩ',10],['bottom','下臂','kΩ',10],['load','负载','kΩ',100]],
    solve({vin,top,bottom,load}) {
      const leg=par(bottom,load), v=vin*leg/(top+leg);
      return {metrics:[['带载输出',v,'V'],['空载输出',vin*bottom/(top+bottom),'V'],['负载电流',v/(load*1e3),'A'],['输出等效内阻',1e3*par(top,bottom),'Ω']]};
    }
  },
  led: {
    name:'LED 串联限流',note:'假定每颗 LED 的正向压降相同。向上选取 E24 电阻，并回算该阻值下的电流和电阻耗散。',
    fields:[['v','供电电压','V',5],['vf','单颗正向压降','V',2],['n','串联数量','颗',1],['ma','目标电流','mA',10]],
    solve({v,vf,n,ma}) {
      integer(n,1,10000,'串联数量');
      const drop=v-n*vf;
      requireValue(drop>0,'供电电压须大于串联 LED 的总正向压降。');
      const ideal=drop/(ma*1e-3), selected=standardValues(ideal).upper;
      return {metrics:[['计算电阻',ideal,'Ω'],['E24 限流电阻',selected,'Ω'],['预计电流',drop/selected,'A'],['电阻耗散',drop**2/selected,'W']]};
    }
  },
  smd: {
    name:'贴片电阻丝印',keywords:'SMD 电阻代码 103 4R7',note:'支持三位、四位数字码以及 R 作小数点的丝印。数字码末位是十的指数。适用于这些编码规则的电阻。',
    fields:[['mark','电阻丝印','','472','text']],
    solve({mark}) {
      const code=mark.trim().toUpperCase();
      let ohms;
      if (/^\d{0,3}R\d{0,3}$/.test(code) && code!=='R') ohms=Number(code.replace('R','.'));
      else if (/^(?:\d{3,4}|0)$/.test(code)) ohms=code==='0'?0:Number(code.slice(0,-1))*10**Number(code.at(-1));
      else throw new Error('请输入三或四位数字码（如 472、1002），或 R 小数码（如 4R7）。');
      return {metrics:[['标称阻值',ohms,'Ω'],['原始丝印',code]]};
    }
  },
  bridge: {
    name:'惠斯通电桥',note:'左支路为 R1（上）与 R2（下），右支路为 R3（上）与 R4（下）。空载差分输出取左中点减右中点。',
    fields:[['v','激励电压','V',5],['r1','左上 R1','Ω',350],['r2','左下 R2','Ω',350],['r3','右上 R3','Ω',350],['r4','右下 R4','Ω',351]],
    solve({v,r1,r2,r3,r4}) {
      const left=v*r2/(r1+r2), right=v*r4/(r3+r4);
      return {metrics:[['差分输出',left-right,'V'],['左中点',left,'V'],['右中点',right,'V'],['差分输出内阻',par(r1,r2)+par(r3,r4),'Ω']]};
    }
  }
};

const analog = {
  opamp: {
    name:'运放增益与带宽',note:'反相模式的同相端接地。同相模式的下臂接地。按单主极点、理想线性区计算，带宽取 GBW 除以噪声增益。',
    fields:[['mode','接法','','noninv',[['noninv','同相放大'],['inv','反相放大']]],
      ['rin','输入 / 下臂电阻','kΩ',10],['rf','反馈电阻','kΩ',47],['vin','输入电压','V',0.2,signed],['gbw','增益带宽积','MHz',10]],
    solve({mode,rin,rf,vin,gbw}) {
      const noiseGain=1+rf/rin, gain=mode==='inv' ? -rf/rin : noiseGain;
      return {metrics:[['电压增益',gain,'V/V'],['理想输出',vin*gain,'V'],['噪声增益',noiseGain,'V/V'],['估算带宽',gbw*1e6/noiseGain,'Hz']]};
    }
  },
  slew: {
    name:'运放压摆率',note:'对正弦输出按 SR = 2πf × V峰值 计算。全功率带宽取决于给定输出摆幅。',
    fields:[['vpp','输出峰峰值','V',10],['f','信号频率','kHz',100],['sr','器件压摆率','V/µs',5]],
    solve({vpp,f,sr}) {return {metrics:[['所需压摆率',Math.PI*f*1e3*vpp/1e6,'V/µs'],['全功率带宽',sr*1e6/(Math.PI*vpp),'Hz']]};}
  },
  schmitt: {
    name:'比较器迟滞阈值',note:'反相施密特触发器，输入接负端。正端经 Rref 接参考，经 Rfb 接输出。使用实际输出高、低电平。',
    fields:[['ref','参考电压','V',1.65,signed],['hi','输出高电平','V',3.3,signed],['lo','输出低电平','V',0,signed],
      ['rref','Rref','kΩ',10],['rfb','Rfb','kΩ',100]],
    solve({ref,hi,lo,rref,rfb}) {
      requireValue(hi>lo,'高电平须高于低电平。');
      const threshold=v=>(rfb*ref+rref*v)/(rref+rfb);
      return {metrics:[['上升翻转阈值',threshold(hi),'V'],['下降翻转阈值',threshold(lo),'V'],['迟滞宽度',threshold(hi)-threshold(lo),'V']]};
    }
  },
  shunt: {
    name:'分流电阻电流采样',note:'电流由采样电阻压降换算，输出为压降乘以理想放大器增益。',
    fields:[['i','测量电流','A',2,signed],['r','分流电阻','mΩ',10],['gain','放大倍数','V/V',50]],
    solve({i,r,gain}) { const ohms=r*1e-3; return {metrics:[['分流压降',i*ohms,'V'],['放大输出',i*ohms*gain,'V'],['分流电阻耗散',i*i*ohms,'W']]}; }
  },
  bjt: {
    name:'三极管基极限流',keywords:'BJT NPN 开关',note:'共射 NPN 低端开关，使用设计指定的强迫 β 和饱和工况 VBE。由驱动高电平和目标集电极电流求基极电阻。',
    fields:[['v','驱动高电平','V',3.3],['vbe','导通 VBE','V',0.8],['ma','集电极电流','mA',50],['beta','强迫 β','',10]],
    solve({v,vbe,ma,beta}) {
      requireValue(v>vbe,'驱动电压须高于 VBE。');
      const ib=ma*1e-3/beta, ideal=(v-vbe)/ib, r=standardValues(ideal).lower;
      return {metrics:[['所需基极电流',ib,'A'],['计算电阻',ideal,'Ω'],['向下取 E24',r,'Ω'],['驱动端供电流',(v-vbe)/r,'A']]};
    }
  },
  ntc: {
    name:'NTC 热敏电阻',note:'用单一 B 值模型换算。固定上拉电阻接电源，NTC 接地。曲线为 0 至 100 °C 的分压输出。',
    fields:[['r25','25 °C 阻值','kΩ',10],['beta','B 值','K',3950],['temp','温度','°C',25,signed],['pull','上拉电阻','kΩ',10],['v','供电电压','V',3.3]],
    solve({r25,beta,temp,pull,v}) {
      requireValue(temp>-273.15,'温度须高于绝对零度。');
      const resistance=t=>r25*1e3*Math.exp(beta*(1/(t+273.15)-1/298.15));
      const output=t=>v/(1+pull*1e3/resistance(t));
      return {metrics:[['NTC 阻值',resistance(temp),'Ω'],['分压输出',output(temp),'V'],['NTC 耗散',output(temp)**2/resistance(temp),'W']],
        curve:curve('NTC 分压特性','温度 / °C','输出 / V',100,output)};
    }
  },
  noise: {
    name:'电阻热噪声',note:'开路电压噪声采用 Johnson–Nyquist 模型。带宽取等效噪声带宽，默认为矩形通带。',
    fields:[['r','电阻','kΩ',10],['t','温度','°C',25,signed],['bw','等效噪声带宽','kHz',20]],
    solve({r,t,bw}) {
      requireValue(t>=-273.15,'温度须达到或高于绝对零度。');
      const density=Math.sqrt(4*1.380649e-23*(273.15+t)*r*1e3);
      return {metrics:[['电压噪声 RMS',density*Math.sqrt(bw*1e3),'V'],['噪声密度',density*1e9,'nV/√Hz']]};
    }
  }
};

const timing = {
  rcdesign: {
    name:'RC 截止频率反算',note:'一阶 RC 网络满足 fc = 1 / (2πRC)。可从目标截止频率反求电阻或电容。',
    fields:[['mode','求解量','','c',[['c','求电容'],['r','求电阻']]],['f','截止频率','Hz',1000],['r','电阻','kΩ',10],['c','电容','nF',10]],
    visible:(key,v)=>key!==v.mode,
    solve({mode,f,r,c}) {
      const time=1/(tau*f);
      return {metrics:[mode==='c'?['所需电容',time/(r*1e3),'F']:['所需电阻',time/(c*1e-9),'Ω'],['时间常数',time,'s']]};
    }
  },
  rlc: {
    name:'RLC 谐振与阻抗',note:'串联 RLC 使用总串联电阻计算 Q 和半功率带宽。指定频率处同时给出感抗、容抗及阻抗相角。',
    fields:[['r','总串联电阻','Ω',10],['l','电感','mH',1],['c','电容','nF',100],['f','测算频率','kHz',10]],
    solve({r,l,c,f}) {
      l*=1e-3; c*=1e-9; f*=1e3;
      const xl=tau*f*l, xc=1/(tau*f*c);
      return {metrics:[['谐振频率',1/(tau*Math.sqrt(l*c)),'Hz'],['品质因数 Q',Math.sqrt(l/c)/r,''],
        ['半功率带宽',r/(tau*l),'Hz'],['感抗 XL',xl,'Ω'],['容抗幅值',xc,'Ω'],['阻抗幅值',Math.hypot(r,xl-xc),'Ω'],['阻抗相角',Math.atan2(xl-xc,r)*180/Math.PI,'°']]};
    }
  },
  sallen: {
    name:'Sallen–Key 二阶低通',keywords:'有源滤波器 巴特沃斯 Butterworth',note:'等 R、等 C 的 Sallen–Key 低通，K 为同相级增益。f₀ = 1/(2πRC)，Q = 1/(3−K)。二阶巴特沃斯响应对应 K ≈ 1.586。',
    fields:[['r','两只相等电阻','kΩ',10],['c','两只相等电容','nF',10],['k','同相级增益 K','V/V',1.586]],
    solve({r,c,k}) {
      requireValue(k>=1&&k<3,'此接法要求同相增益至少为 1 且小于 3。');
      const f0=1/(tau*r*c*1e-6), q=1/(3-k);
      const a=1/(q*q)-2;
      const root=Math.sqrt(a*a+4);
      const fc=f0*Math.sqrt(a>0?2/(root+a):(root-a)/2);
      return {metrics:[['固有频率',f0,'Hz'],['相对通带 −3 dB 频率',fc,'Hz'],['品质因数 Q',q,''],['直流增益',20*Math.log10(k),'dB']],
        curve:curve('低通幅频响应','频率 / kHz','增益 / dB',5*f0/1e3,x=>{
          const u=x*1e3/f0;
          return 20*Math.log10(k/Math.hypot(1-u*u,u/q));
        })};
    }
  },
  rl: {
    name:'RL 电流阶跃',note:'串联 RL 从零电流接入直流电源。R 含线圈直流电阻，时间常数 τ = L/R。',
    fields:[['v','电压阶跃','V',5,signed],['r','总串联电阻','Ω',10],['l','电感','mH',10]],
    solve({v,r,l}) {
      const time=l*1e-3/r, final=v/r;
      return {metrics:[['时间常数',time,'s'],['稳态电流',final,'A'],['稳态磁场储能',0.5*l*1e-3*final**2,'J']],
        curve:curve('电感电流','时间 / ms','电流 / A',time*5e3,x=>-final*Math.expm1(-x*1e-3/time))};
    }
  },
  timer555: {
    name:'555 振荡与单稳态',note:'经典 555 接法。无稳态电容经 RA + RB 充电，经 RB 放电。单稳态从零充电至 2/3 电源电压。',
    fields:[['mode','工作模式','','astable',[['astable','无稳态振荡'],['mono','单稳态脉冲']]],
      ['a','定时电阻 RA','kΩ',10],['b','放电电阻 RB','kΩ',47],['c','定时电容','nF',10]],
    visible:(key,v)=>key!=='b'||v.mode==='astable',
    solve({mode,a,b,c}) {
      const rc=a*c*1e-6;
      if(mode==='mono') return {metrics:[['脉冲宽度',Math.log(3)*rc,'s']]};
      const high=Math.LN2*(a+b)*c*1e-6, low=Math.LN2*b*c*1e-6;
      return {metrics:[['频率',1/(high+low),'Hz'],['高电平时间',high,'s'],['低电平时间',low,'s'],['占空比',100*high/(high+low),'%']]};
    }
  }
};

const power = {
  bucksize: {
    name:'Buck 电感选型',note:'按理想连续导通降压模型，以满载电流的指定百分比作为电感峰峰纹波。电感峰值用于核对饱和电流。',
    fields:[['vin','输入电压','V',12],['vo','输出电压','V',3.3],['i','满载电流','A',2],['f','开关频率','kHz',500],['ratio','目标电流纹波','%',30]],
    solve({vin,vo,i,f,ratio}) {
      requireValue(vin>vo,'降压要求输入电压高于输出电压。');
      requireValue(ratio<200,'连续导通要求目标纹波低于满载电流的 200%。');
      const duty=vo/vin, delta=i*ratio/100;
      return {metrics:[['计算电感',(vin-vo)*duty/(f*1e3*delta),'H'],['电感峰值',i+delta/2,'A'],['电感谷值',i-delta/2,'A'],['占空比',100*duty,'%']]};
    }
  },
  boost: {
    name:'Boost 升压功率级',note:'理想连续导通，按开关导通时间内输出电容给负载供电估算最低有效容量。忽略 ESR、器件损耗及控制环路。',
    fields:[['vin','输入电压','V',5],['vo','输出电压','V',12],['i','输出电流','A',0.5],['f','开关频率','kHz',500],['l','电感','µH',22],['mv','允许输出纹波','mV',50]],
    solve({vin,vo,i,f,l,mv}) {
      requireValue(vo>vin,'升压要求输出电压高于输入电压。');
      const duty=1-vin/vo, avg=i*vo/vin, delta=vin*duty/(f*1e3*l*1e-6);
      requireValue(avg>delta/2,'电感电流已进入临界或断续导通区，请增大电感或负载。');
      return {metrics:[['占空比',100*duty,'%'],['平均输入电流',avg,'A'],['电感纹波 Ipp',delta,'A'],
        ['电感峰值',avg+delta/2,'A'],['最低输出电容',i*duty/(f*mv),'F']]};
    }
  },
  ldo: {
    name:'LDO 损耗与效率',note:'假设稳压器已满足压差并处于稳压区。输入电流为负载电流加静态电流。',
    fields:[['vin','输入电压','V',5],['vo','输出电压','V',3.3],['i','负载电流','mA',200],['iq','静态电流','µA',50,zero]],
    solve({vin,vo,i,iq}) {
      requireValue(vin>vo,'输入电压须高于稳压输出。');
      const pout=vo*i*1e-3, pin=vin*(i*1e-3+iq*1e-6);
      return {metrics:[['器件耗散',pin-pout,'W'],['效率',100*pout/pin,'%'],['输入功率',pin,'W'],['输出功率',pout,'W']]};
    }
  },
  thermal: {
    name:'结温与热阻预算',note:'采用稳态结到环境热阻 θJA，按 Tj = Ta + PθJA 计算。θJA 应取对应实际板型和气流的值。',
    fields:[['ambient','环境温度','°C',25,signed],['limit','结温上限','°C',125,signed],['p','耗散功率','W',1.2],['theta','结到环境热阻','°C/W',45]],
    solve({ambient,limit,p,theta}) {
      requireValue(limit>ambient,'结温上限须高于环境温度。');
      return {metrics:[['估算结温',ambient+p*theta,'°C'],['温度余量',limit-ambient-p*theta,'°C'],
        ['允许最大热阻',(limit-ambient)/p,'°C/W'],['允许最大耗散',(limit-ambient)/theta,'W']]};
    }
  },
  hold: {
    name:'掉电保持电容',note:'恒功率负载从储能电容取电，按能量差 C(V起² − V止²)/2 计算。若后级变换器有损耗，输入其效率。',
    fields:[['hi','起始电压','V',12],['lo','最低工作电压','V',9],['p','负载功率','W',5],['ms','保持时间','ms',20],['eff','变换效率','%',90]],
    solve({hi,lo,p,ms,eff}) {
      requireValue(hi>lo,'起始电压须高于最低工作电压。'); percent(eff,'效率');
      const energy=p*ms*1e-3/(eff/100), c=2*energy/(hi**2-lo**2);
      return {metrics:[['所需有效电容',c,'F'],['取用储能',energy,'J'],['结束时输入电流',p/(eff/100)/lo,'A']],
        curve:curve('保持期间电压','时间 / ms','电压 / V',ms,t=>Math.sqrt(Math.max(0,(1-t/ms)*hi**2+t/ms*lo**2)))};
    }
  },
  rectifier: {
    name:'整流滤波电容',note:'按恒流放电的小纹波近似 ΔV ≈ I/(f纹波 C) 估算。桥式全波每个电网周期补充电荷两次。',
    fields:[['type','整流方式','','full',[['full','全波'],['half','半波']]],['f','交流频率','Hz',50],['i','负载电流','mA',100],['ripple','允许峰峰纹波','V',1]],
    solve({type,f,i,ripple}) {
      const rate=f*(type==='full'?2:1);
      return {metrics:[['最低滤波电容',i*1e-3/(rate*ripple),'F'],['纹波频率',rate,'Hz'],['充电峰间隔',1/rate,'s']]};
    }
  },
  battery: {
    name:'电池组能量与续航',note:'按单节标称电压、可用容量比例和恒功率负载估算续航，串联提高电压，并联提高容量。',
    fields:[['v','单节标称电压','V',3.7],['mah','单节容量','mAh',3000],['s','串联节数','',2],['p','并联节数','',1],
      ['watts','负载功率','W',5],['usable','可用容量','%',90],['eff','转换效率','%',90]],
    solve({v,mah,s,p,watts,usable,eff}) {
      integer(s,1,10000,'串联节数'); integer(p,1,10000,'并联节数'); percent(usable,'可用容量'); percent(eff,'转换效率');
      const wh=v*s*mah*1e-3*p;
      return {metrics:[['估计续航',wh*usable*eff/1e4/watts,'h'],['电池组标称电压',v*s,'V'],['电池组容量',mah*1e-3*p,'Ah'],['标称能量',wh,'Wh']]};
    }
  },
  transformer: {
    name:'变压器匝比与阻抗折算',note:'理想变压器，使用交流有效值。按匝数比换算电压、电流及折算到一次侧的纯阻负载。',
    fields:[['np','一次侧匝数','',100],['ns','二次侧匝数','',20],['vp','一次侧有效值','V',12],['r','二次侧负载','Ω',8]],
    solve({np,ns,vp,r}) {
      integer(np,1,1e9,'一次侧匝数'); integer(ns,1,1e9,'二次侧匝数');
      const n=np/ns, vs=vp/n;
      return {metrics:[['二次侧有效值',vs,'V'],['负载电流',vs/r,'A'],['一次侧电流',vs/(r*n),'A'],['折算负载',r*n*n,'Ω']]};
    }
  },
  gate: {
    name:'MOSFET 栅极驱动',note:'按数据手册对应工况的总栅电荷 Qg 计算。Qg/t 是目标转换时间内的平均充电电流，实际峰值取决于栅极回路。',
    fields:[['q','总栅电荷','nC',30],['v','栅极驱动摆幅','V',10],['f','开关频率','kHz',100],['t','目标充电时间','ns',100]],
    solve({q,v,f,t}) {
      const current=q*f*1e-6;
      return {metrics:[['平均供电电流',current,'A'],['驱动功率',current*v,'W'],['充电期间平均电流',q/t,'A']]};
    }
  }
};

const digital = {
  adc: {
    name:'ADC / DAC 码值换算',note:'单极性理想直二进制，LSB = Vref / 2ᴺ。ADC 按码格下沿截断，满量程钳在最大码；DAC 输出为码值乘 LSB。',
    fields:[['mode','换算方向','','adc',[['adc','电压 → ADC 码'],['dac','DAC 码 → 电压']]],['bits','转换位数','bit',12],
      ['ref','参考电压','V',3.3],['vin','输入电压','V',1.65,zero],['code','无符号码值','',2048,zero]],
    visible:(key,v)=>(key!=='vin'||v.mode==='adc')&&(key!=='code'||v.mode==='dac'),
    solve({mode,bits,ref,vin,code}) {
      integer(bits,1,32,'位数');
      const count=2**bits, lsb=ref/count;
      if(mode==='adc') {
        requireValue(vin<=ref,'输入电压须在 0 至 Vref 范围内。');
        code=Math.min(count-1,Math.floor(vin/lsb));
      } else integer(code,0,count-1,'DAC 码值');
      return {metrics:[['十进制码',code,'count'],['十六进制码','0x'+code.toString(16).toUpperCase()],
        [mode==='adc'?'码格下沿电压':'理想 DAC 输出',code*lsb,'V'],['1 LSB',lsb,'V']]};
    }
  },
  pwm: {
    name:'PWM 定时器分频',note:'按边沿对齐、向上计数计算。PSC 和 ARR 为写入寄存器的值，计数周期为 (PSC+1)(ARR+1)。',
    fields:[['clk','定时器输入时钟','MHz',72],['psc','预分频寄存器 PSC','',71,zero],['arr','重装载寄存器 ARR','',999,zero],['ccr','比较值 CCR','',250,zero]],
    solve({clk,psc,arr,ccr}) {
      integer(psc,0,65535,'PSC'); integer(arr,0,2**32-1,'ARR'); integer(ccr,0,Math.min(2**32-1,arr+1),'CCR');
      const tick=(psc+1)/(clk*1e6), period=tick*(arr+1);
      return {metrics:[['PWM 频率',1/period,'Hz'],['周期',period,'s'],['高电平时间',ccr*tick,'s'],['占空比',100*ccr/(arr+1),'%']]};
    }
  },
  i2c: {
    name:'I²C 上拉电阻',keywords:'i2c 总线',note:'按 30%–70% 上升时间和允许低电平计算上下限。线上的所有上拉应按并联后的有效阻值判断。',
    fields:[['v','上拉电源','V',3.3],['vol','允许低电平','V',0.4,zero],['iol','灌电流能力','mA',3],
      ['cap','总线电容','pF',100],['rise','允许上升时间','ns',300]],
    solve({v,vol,iol,cap,rise}) {
      requireValue(v>vol,'上拉电源须高于允许低电平。');
      const min=(v-vol)/(iol*1e-3), max=rise*1e-9/(Math.log(7/3)*cap*1e-12);
      const e24=standardValues(min).upper;
      return {metrics:[['最小上拉',min,'Ω'],['最大上拉',max,'Ω'],
        ['阻值区间',min<=max?'有可行区间':'无可行区间'],
        e24<=max?['区间内最小 E24',e24,'Ω']:['区间内 E24','无']]};
    }
  },
  uart: {
    name:'UART 串口传输时间',note:'每帧含 1 个起始位；字长为有效数据位。用帧数计算净传输时间，忽略帧间空闲与协议开销。',
    fields:[['baud','波特率','Bd',115200],['bits','数据位','bit',8],['parity','校验位','','none',[['none','无'],['yes','有']]],
      ['stop','停止位','','1',[['1','1'],['1.5','1.5'],['2','2']]],['frames','传输帧数','',1024]],
    solve({baud,bits,parity,stop,frames}) {
      integer(bits,5,9,'数据位'); integer(frames,1,1e12,'帧数');
      const frame=1+bits+(parity==='yes'?1:0)+Number(stop);
      return {metrics:[['传输时间',frames*frame/baud,'s'],['单帧长度',frame,'bit'],['有效吞吐率',baud*bits/frame,'bit/s'],['线路利用率',100*bits/frame,'%']]};
    }
  },
  fft: {
    name:'FFT 分辨率与混叠',note:'实数均匀采样。给出频点间距、记录时长和单音折叠至第一奈奎斯特区后的频率，实际频谱分辨能力还取决于窗函数。',
    fields:[['fs','采样率','kS/s',48],['n','记录点数','',4096],['f','输入单音','kHz',30,zero]],
    solve({fs,n,f}) {
      integer(n,2,2**32,'记录点数');
      const rate=fs*1e3, fold=(f*1e3)%rate;
      return {metrics:[['频点间距',rate/n,'Hz'],['奈奎斯特频率',rate/2,'Hz'],['混叠后频率',Math.min(fold,rate-fold),'Hz'],['记录时长',n/rate,'s']]};
    }
  },
  pwmaverage: {
    name:'PWM 平均值与有效值',note:'按实际高低电平和占空比计算理想矩形波，平均值等于理想低通滤波后的直流分量。',
    fields:[['hi','高电平','V',3.3,signed],['lo','低电平','V',0,signed],['d','占空比','%',25,zero],['f','重复频率','kHz',10]],
    solve({hi,lo,d,f}) {
      percent(d,'占空比'); requireValue(hi>=lo,'高电平须大于或等于低电平。');
      const duty=d/100, period=1e3/f;
      const points=[];
      for(let i=0;i<3;i++) {
        if(duty>0) points.push({x:i*period,y:hi},{x:(i+duty)*period,y:hi});
        if(duty<1) points.push({x:(i+duty)*period,y:lo},{x:(i+1)*period,y:lo});
      }
      return {metrics:[['平均电压',lo+(hi-lo)*duty,'V'],['总有效值',Math.hypot(hi*Math.sqrt(duty),lo*Math.sqrt(1-duty)),'V'],
        ['高电平时间',period*duty*1e-6,'s']],curve:{title:'PWM 波形',xUnit:'时间 / µs',yUnit:'电压 / V',points}};
    }
  },
  crystal: {
    name:'晶振负载电容',note:'两端使用相同外接电容，CL = C外/2 + C杂散。杂散电容输入两端折算后的等效值。',
    fields:[['cl','晶体标称负载','pF',12],['stray','等效杂散电容','pF',3,zero]],
    solve({cl,stray}) {
      requireValue(cl>stray,'标称负载须高于杂散电容。');
      return {metrics:[['每端外接电容',2*(cl-stray)*1e-12,'F'],['两外接电容串联等效值',(cl-stray)*1e-12,'F']]};
    }
  }
};

const rf = {
  dbm: {
    name:'dBm、功率与电压',note:'dBm 以 1 mW 为参考。按实际纯阻负载两端的正弦波 RMS 电压计算，同时给出峰峰值。',
    fields:[['mode','已知量','','dbm',[['dbm','功率 dBm'],['mw','功率 mW'],['vrms','电压 Vrms']]],
      ['dbm','功率电平','dBm',0,signed],['mw','负载功率','mW',1],['vrms','负载有效值','V',0.224],['r','负载阻抗','Ω',50]],
    visible:(key,v)=>['mode','r',v.mode].includes(key),
    solve({mode,dbm,mw,vrms,r}) {
      const watts=mode==='dbm'?1e-3*10**(dbm/10):mode==='mw'?mw*1e-3:vrms**2/r;
      requireValue(Number.isFinite(watts)&&watts>0,'功率电平超出可表示范围。');
      const volts=Math.sqrt(watts*r);
      return {metrics:[['功率电平',10*Math.log10(watts*1e3),'dBm'],['功率',watts,'W'],['有效值',volts,'V'],['正弦峰峰值',2*Math.SQRT2*volts,'V']]};
    }
  },
  db: {
    name:'分贝与增益比',note:'同阻抗下电压比为 10^(dB/20)，功率比为 10^(dB/10)。负 dB 表示衰减。',
    fields:[['mode','已知量','','db',[['db','分贝'],['v','电压比'],['p','功率比']]],['db','增益','dB',6,signed],['v','电压比','V/V',2],['p','功率比','W/W',4]],
    visible:(key,v)=>key==='mode'||key===v.mode,
    solve({mode,db,v,p}) {
      const level=mode==='db'?db:mode==='v'?20*Math.log10(v):10*Math.log10(p);
      const ratio=10**(level/10);
      requireValue(Number.isFinite(ratio)&&ratio>0,'增益超出可表示范围。');
      return {metrics:[['增益',level,'dB'],['电压比',Math.sqrt(ratio),'V/V'],['功率比',ratio,'W/W']]};
    }
  },
  wavelength: {
    name:'波长与频率换算', keywords:'波长换算频率 频率换算波长 线长与延时 光波 射频 wavelength',
    note:'真空波长用 f = c/λ，介质中波长用 f = VF·c/λ，c = 299792458 m/s。线缆单程延时和电长度使用所填 VF。',
    fields:[['mode','换算方向','','vacuum',[['vacuum','真空波长 → 频率'],['medium','介质中波长 → 频率'],['frequency','频率 → 波长']]],
      ['wave','已知波长','',1],['waveUnit','波长单位','','m',['m','cm','mm','µm','nm'].map(u=>[u,u])],
      ['f','已知频率','MHz',100],['vf','介质速度因子 VF','',0.66],['length','线缆长度','m',1,zero]],
    visible(key,{mode}) {
      if(key==='f') return mode==='frequency';
      if(key==='wave' || key==='waveUnit') return mode!=='frequency';
      return true;
    },
    fieldUnit:(key,v)=>key==='wave' ? v.waveUnit : undefined,
    solve({mode='frequency',f,wave,waveUnit='m',vf,length}) {
      const c=299792458, speed=c*vf;
      requireValue(vf>0 && vf<=1,'速度因子须大于 0 且不超过 1。');
      let hz;
      if(mode==='frequency') {
        hz=f*1e6;
      } else {
        const meters=wave*({m:1,cm:1e-2,mm:1e-3,'µm':1e-6,nm:1e-9}[waveUnit]);
        hz=(mode==='vacuum' ? c : speed)/meters;
      }
      requireValue(Number.isFinite(hz) && hz>0,'请输入有效的正波长或正频率。');
      const mediumWave=speed/hz;
      const metrics=[['介质中波长',mediumWave,'m'],['四分之一波长',mediumWave/4,'m'],
        ['单程时延',length/speed,'s'],['电长度',360*length/mediumWave,'°'],['真空波长',c/hz,'m']];
      if(mode!=='frequency') metrics.unshift(['换算频率',hz,'Hz']);
      return {metrics};
    }
  },
  pad: {
    name:'T / π 型匹配衰减器',keywords:'pi 射频 衰减',note:'两端采用相同的纯阻参考阻抗。T 型为串、并、串；π 型为并、串、并。两侧对称电阻分别各装一只。',
    fields:[['z','端口阻抗','Ω',50],['loss','插入衰减','dB',6],['kind','结构','','tee',[['tee','T 型'],['pi','π 型']]]],
    solve({z,loss,kind}) {
      const logK=loss*Math.LN10/20, a=Math.tanh(logK/2), b=Math.sinh(logK);
      return {metrics:kind==='tee'?[['每侧串联电阻',z*a,'Ω'],['中心对地电阻',z/b,'Ω']]:
        [['每侧对地电阻',z/a,'Ω'],['中心串联电阻',z*b,'Ω']]};
    }
  },
  lmatch: {
    name:'L 型阻抗匹配',keywords:'射频 LC 匹配网络',note:'在单一频率匹配两个不同的纯电阻。串联元件靠低阻端，并联元件跨接在高阻端。',
    fields:[['r1','端口 A 电阻','Ω',50],['r2','端口 B 电阻','Ω',200],['f','匹配频率','MHz',100],
      ['type','拓扑','','low',[['low','低通 L 串 / C 并'],['high','高通 C 串 / L 并']]]],
    solve({r1,r2,f,type}) {
      requireValue(r1!==r2,'两端阻抗已相等，可直接连接。');
      const low=Math.min(r1,r2), high=Math.max(r1,r2), q=Math.sqrt((high-low)/low);
      const xs=low*q, xp=high/q, omega=tau*f*1e6;
      return {metrics:[...(type==='low'?[['串联电感',xs/omega,'H'],['并联电容',1/(omega*xp),'F']]:
        [['串联电容',1/(omega*xs),'F'],['并联电感',xp/omega,'H']]),['并联位置',r1>r2?'端口 A':'端口 B'],['匹配 Q',q,'']]};
    }
  },
  coax: {
    name:'同轴线特性阻抗',note:'按均匀、无损、非磁性介质同轴线计算。D 是外导体的内径，d 是内导体的外径。',
    fields:[['outer','外导体内径 D','mm',4.6],['inner','内导体外径 d','mm',1.4],['er','相对介电常数','',2.25]],
    solve({outer,inner,er}) {
      requireValue(outer>inner,'外导体内径须大于内导体外径。');
      requireValue(er>=1,'介电常数须至少为 1。');
      const ratio=Math.log(outer/inner);
      return {metrics:[['特性阻抗',59.9584916*ratio/Math.sqrt(er),'Ω'],['单位长度电容',tau*8.8541878128e-12*er/ratio*1e12,'pF/m'],
        ['速度因子',1/Math.sqrt(er),'']]};
    }
  }
};

const bench = {
  waveform: {
    name:'波形峰值与有效值',note:'正弦、对称三角和对称方波均以零为交流中心。给定 Vpp 和直流偏置，合成总 RMS，再计算纯阻负载平均功率。',
    fields:[['shape','波形','','sine',[['sine','正弦波'],['triangle','三角波'],['square','50% 方波']]],
      ['pp','峰峰值','V',2,zero],['offset','直流偏置','V',1,signed],['r','负载','Ω',50]],
    solve({shape,pp,offset,r}) {
      const peak=pp/2, ac=peak/{sine:Math.SQRT2,triangle:Math.sqrt(3),square:1}[shape];
      const rms=Math.hypot(offset,ac);
      return {metrics:[['总有效值',rms,'V'],['交流有效值',ac,'V'],['最高电压',offset+peak,'V'],['最低电压',offset-peak,'V'],['平均功率',rms**2/r,'W']]};
    }
  },
  scopebw: {
    name:'示波器带宽与上升时间',note:'采用单极点 10%–90% 上升时间近似 0.35/BW。示波器与探头的上升时间按平方和开方近似合成。',
    fields:[['bw','示波器带宽','MHz',100],['probe','探头带宽','MHz',200],['measured','实测上升时间','ns',6]],
    solve({bw,probe,measured}) {
      const sys=Math.hypot(0.35/(bw*1e6),0.35/(probe*1e6)), t=measured*1e-9;
      return {metrics:[['测量系统上升时间',sys,'s'],['系统等效带宽',0.35/sys,'Hz'],
        t>sys?['估算信号上升时间',Math.sqrt((t-sys)*(t+sys)),'s']:['信号上升时间','超出当前带宽的分辨能力']]};
    }
  },
  dmm: {
    name:'万用表精度与字数',keywords:'DMM 万用表 误差',note:'适用于 ±(读数百分比 + 若干字) 的规格。1 字是当前量程末位的分辨率；结果为该规格下的误差界限。',
    fields:[['v','电压读数','V',5,signed],['pct','读数误差','%',0.05,zero],['digits','附加字数','',2,zero],['lsb','末位分辨率','mV',1]],
    solve({v,pct,digits,lsb}) {
      integer(digits,0,1e9,'字数');
      const error=Math.abs(v)*pct/100+digits*lsb*1e-3;
      return {metrics:[['最大绝对误差',error,'V'],['下限',v-error,'V'],['上限',v+error,'V']]};
    }
  },
  loop: {
    name:'4–20 mA 变送器',note:'按传感器量程线性映射，4 mA 对应起点，20 mA 对应终点。采样电阻串入环路。',
    fields:[['ma','环路电流','mA',12],['lo','工程量起点','',0,signed],['hi','工程量终点','',100,signed],['r','采样电阻','Ω',150]],
    solve({ma,lo,hi,r}) {
      requireValue(ma>=4&&ma<=20,'有效测量电流范围为 4 至 20 mA。');
      requireValue(hi!==lo,'量程起点与终点须不同。');
      const fraction=(ma-4)/16;
      return {metrics:[['工程量',lo+fraction*(hi-lo),''],['满量程比例',100*fraction,'%'],['采样电压',ma*r*1e-3,'V'],['电阻功耗',(ma*1e-3)**2*r,'W']]};
    }
  },
  trace: {
    name:'PCB 铜箔压降',keywords:'走线 线宽 电阻 PCB',note:'用 20 °C 铜电阻率 1.724×10⁻⁸ Ω·m 计算均匀矩形走线的直流电阻，温度系数取 0.00393 /°C。输入铜箔实际温度。',
    fields:[['mm','单程线长','mm',100],['width','成品线宽','mm',0.5],['thick','成品铜厚','µm',35],['temp','铜温','°C',20,signed],['i','直流电流','A',1,zero]],
    solve({mm,width,thick,temp,i}) {
      requireValue(temp>=-55&&temp<=200,'铜温须在此线性近似的 −55 至 200 °C 范围内。');
      const r=1.724e-8*(1+0.00393*(temp-20))*mm/(width*thick*1e-6);
      return {metrics:[['单程走线电阻',r,'Ω'],['直流压降',i*r,'V'],['走线耗散',i*i*r,'W']]};
    }
  },
  via: {
    name:'PCB 过孔电阻',note:'把铜孔壁按均匀圆筒计算。内径取成品孔径，铜温按 20 °C，多孔并联假设均流。',
    fields:[['d','成品孔径','mm',0.3],['plating','孔壁铜厚','µm',25],['depth','孔长','mm',1.6],['n','并联过孔数','',2],['i','总电流','A',1,zero]],
    solve({d,plating,depth,n,i}) {
      integer(n,1,1e6,'过孔数');
      const t=plating*1e-6, area=Math.PI*t*(d*1e-3+t), single=1.724e-8*depth*1e-3/area;
      return {metrics:[['单孔电阻',single,'Ω'],['并联等效电阻',single/n,'Ω'],['压降',i*single/n,'V'],['总耗散',i*i*single/n,'W']]};
    }
  },
  ppm: {
    name:'时钟 ppm 偏差',note:'按固定频率偏差计算频率误差与累计走时误差，正数表示时钟偏快。',
    fields:[['f','标称频率','MHz',16],['ppm','频率偏差','ppm',20,signed],['h','经过时间','h',24]],
    solve({f,ppm,h}) {
      requireValue(ppm>-1e6,'频率偏差会使实际时钟频率降至零或负值。');
      const offset=f*ppm;
      return {metrics:[['频率偏移',offset,'Hz'],['实际频率',f*1e6+offset,'Hz'],['累计走时误差',h*3600*ppm*1e-6,'s']]};
    }
  }
};

export const catalogGroups = {
  '直流与元件':basic, '模拟与传感':analog, '滤波与定时':timing, '电源与热':power,
  '数字与采样':digital, '射频与传输线':rf, 'PCB 与仪表':bench
};
