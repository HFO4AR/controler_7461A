import {controlTools, vibrationTools, series, span, short} from './engineering-dynamics.mjs';

import {controlDesignTools} from './control-design.mjs';

const pi=Math.PI;
const length=['length','跨度 L','mm',300], width=['width','截面宽 b','mm',20], height=['height','截面高 h','mm',30];
const modulus=['modulus','弹性模量 E','GPa',210];
const density=['density','材料密度 ρ','kg/m³',7850];

const structureTools={
  beam:{
    name:'矩形梁弯曲与挠度', keywords:'结构力学 悬臂梁 简支梁 挠曲线 弯矩 抗弯刚度 模态',
    note:'等截面 Euler–Bernoulli 细长梁、小挠度线弹性，载荷垂直于宽边。挠度按载荷方向为正，弯矩图显示绝对值。一阶频率仅考虑梁自身均布质量。',
    fields:[['support','支承与加载','','cantilever',[['cantilever','悬臂 · 端部集中力'],['simple','简支 · 跨中集中力']]],length,width,height,modulus,density,['force','集中载荷','N',100,'nonnegative']],
    sweep:['height','最大挠度'],
    solve({support,length:L,width:b,height:h,modulus:E,density,force:P}) {
      const cantilever=support==='cantilever', I=b*h**3/12, EI=1000*E*I;
      const deflection=x=>{
        if (cantilever) return P*x*x*(3*L-x)/(6*EI);
        const u=Math.min(x,L-x);
        return P*u*(3*L*L-4*u*u)/(48*EI);
      };
      const moment=x=>cantilever?P*(L-x):P*Math.min(x,L-x)/2;
      const def=deflection(cantilever?L:L/2), M=moment(cantilever?0:L/2), stress=M*h/(2*I);
      const beta=cantilever?1.8751040687:pi;
      const fn=beta**2/(2*pi*(L/1000)**2)*Math.sqrt(E*1e9*I*1e-12/(density*b*h*1e-6));
      return {metrics:[['最大挠度',def,'mm'],['最大弯矩',M/1000,'N·m'],['最大弯曲应力',stress,'MPa'],['截面惯性矩',I,'mm⁴'],['空载一阶弯曲频率',fn,'Hz']],
        advice:'最大挠度 '+short(def)+' mm 出现在'+(cantilever?'自由端':'跨中')+'，最大弯曲应力 '+short(stress)+' MPa 出现在'+(cantilever?'固定端':'跨中')+'。',
        curves:()=>[series('挠曲线','距左端 / mm','mm',span(L),deflection),series('弯矩绝对值','距左端 / mm','N·m',span(L),x=>moment(x)/1000)]};
    }
  },
  buckling:{
    name:'细长压杆屈曲', keywords:'欧拉 Euler 临界载荷 长细比 失稳 弱轴',
    note:'直矩形压杆沿轴心受压，按较弱主轴计算理想弹性欧拉临界力。端部按理想约束，短柱屈服、初始弯曲和偏心需另行校核。',
    fields:[['end','端部约束','','pinned',[['pinned','两端铰支'],['fixed','两端固支'],['mixed','一端固支一端铰支'],['free','一端固支一端自由']]],
      ['length','杆长 L','mm',1000],width,height,modulus,['load','轴向压力','N',1000]],
    sweep:['length','临界载荷'],
    solve({end,length:L,width:b,height:h,modulus:E,load}) {
      const K={pinned:1,fixed:0.5,mixed:0.699,free:2}[end], A=b*h;
      const I=A*Math.min(b,h)**2/12, le=K*L, crit=pi*pi*1000*E*I/le**2;
      return {metrics:[['临界载荷',crit,'N'],['有效长度',le,'mm'],['弱轴长细比',le/Math.sqrt(I/A)],
        ['弹性临界应力',crit/A,'MPa'],['临界载荷 / 施加载荷',crit/load]],
        advice:'弱轴欧拉临界载荷 '+short(crit)+' N，为输入压力的 '+short(crit/load)+' 倍。'};
    }
  },
  shaft:{
    name:'圆轴扭转',keywords:'空心 实心 扭矩 剪应力 扭转角 传动轴',
    note:'均匀圆轴承受恒定扭矩，线弹性纯扭转，忽略键槽应力集中。内径填 0 表示实心。',
    fields:[['outer','外径 D','mm',20],['inner','内径 d','mm',0,'nonnegative'],['length','轴长','mm',300],
      ['shear','剪切模量 G','GPa',80],['torque','扭矩','N·m',40,'signed']],
    sweep:['outer','表面剪应力幅值'],
    solve({outer,inner,length,shear,torque}) {
      if(inner>=outer) throw new Error('内径须小于外径。');
      const J=pi*(outer**4-inner**4)/32, stress=Math.abs(torque)*1000*outer/(2*J);
      const twist=torque*length/(shear*J)*180/pi;
      return {metrics:[['表面剪应力幅值',stress,'MPa'],['端部扭转角',twist,'°'],['极惯性矩',J,'mm⁴']],
        advice:'端部相对固定端扭转 '+short(twist)+'°，外表面剪应力幅值 '+short(stress)+' MPa。',
        curves:()=>[series('沿轴扭转角','距固定端 / mm','°',span(length),x=>twist*x/length)]};
    }
  },
  axial:{
    name:'杆件拉压与热伸长',keywords:'拉伸 压缩 热膨胀 正应力 应变 轴向刚度',
    note:'均匀杆一端固定，另一端施加恒定轴力且可自由伸缩。轴力拉为正、压为负，温升均匀。热伸长与弹性伸长线性叠加。',
    fields:[['area','截面积','mm²',100],['length','杆长','mm',500],modulus,['force','轴力','N',1000,'signed'],
      ['alpha','线膨胀系数','µm/(m·K)',12,'signed'],['dt','温度变化','K',20,'signed']],
    sweep:['dt','总长度变化'],
    solve({area,length,modulus,force,alpha,dt}) {
      const stress=force/area, stiffness=modulus*1000*area/length;
      const elastic=force/stiffness, thermal=length*alpha*1e-6*dt;
      return {metrics:[['轴向应力',stress,'MPa'],['轴向刚度',stiffness,'N/mm'],['弹性长度变化',elastic,'mm'],
        ['热长度变化',thermal,'mm'],['总长度变化',elastic+thermal,'mm']],
        advice:'轴向载荷产生 '+short(elastic)+' mm 长度变化，温度产生 '+short(thermal)+' mm，合计 '+short(elastic+thermal)+' mm。'};
    }
  }
};

const rpm=['rpm','主轴转速','r/min',6000], diameter=['diameter','有效切削直径','mm',10];
const teeth=['teeth','有效齿数','齿',4], fz=['fz','每齿进给','mm/齿',0.05];
const kc=['kc','有效比切削力 kc','N/mm²',1800], eta=['eta','传动效率','%',85];
function checkTeeth(z) { if(!Number.isInteger(z) || z<1) throw new Error('齿数须为正整数。'); }
function checkEfficiency(v) { if(!(v>0 && v<=100)) throw new Error('传动效率须大于 0 且不超过 100%。'); }
function spindlePower(force, speed, rpm, eta) {
  const power=force*speed/60000;
  return [['净切削功率',power,'kW'],['平均主轴扭矩',power*30000/(pi*rpm),'N·m'],['所需输入功率',power*100/eta,'kW']];
}

const machiningTools={
  milling:{
    name:'铣削力、扭矩与功率', keywords:'机加工 CNC 铣床 切削力 材料去除率 齿通过频率 主轴负载',
    note:'按材料去除率与有效比切削力估算稳定切削的平均切向力。kc 取对应材料、刀具与切屑厚度的工况值。单齿峰值、径向力及颤振需单独分析。',
    fields:[diameter,rpm,teeth,fz,['ap','轴向切深 ap','mm',2],['ae','径向切宽 ae','mm',4],kc,eta],
    integers:['teeth'],sweep:['ae','平均切向力'],
    solve({diameter:D,rpm:n,teeth:z,fz,ap,ae,kc,eta}) {
      checkTeeth(z);checkEfficiency(eta);
      if(ae>D) throw new Error('径向切宽不能超过有效切削直径。');
      const vc=pi*D*n/1000, feed=n*z*fz, removal=ap*ae*feed, force=kc*removal/(1000*vc);
      return {metrics:[['平均切向力',force,'N'],...spindlePower(force,vc,n,eta),['切削速度',vc,'m/min'],
        ['工作台进给',feed,'mm/min'],['材料去除率',removal/1000,'cm³/min'],['齿通过频率',n*z/60,'Hz']],
        advice:'进给 '+short(feed)+' mm/min 时，平均切向力约 '+short(force)+' N，齿通过频率 '+short(n*z/60)+' Hz。'};
    }
  },
  turning:{
    name:'车削主切削力', keywords:'机加工 车床 切深 切屑截面积 扭矩 主轴功率',
    note:'稳态外圆纵车，未变形切屑截面积取 ap × f。使用该工况的有效 kc，计算主切削力和功率。轴向、径向分力取决于刀具几何。',
    fields:[['diameter','切削直径','mm',40],['rpm','工件转速','r/min',1000],['ap','径向切深 ap','mm',2],['feed','每转进给 f','mm/r',0.2],kc,eta],
    sweep:['ap','主切削力'],
    solve({diameter:D,rpm:n,ap,feed,kc,eta}) {
      checkEfficiency(eta);
      if(2*ap>=D) throw new Error('外圆纵车的径向切深须小于工件半径。');
      const vc=pi*D*n/1000, area=ap*feed, force=kc*area;
      return {metrics:[['主切削力',force,'N'],...spindlePower(force,vc,n,eta),['切削速度',vc,'m/min'],
        ['轴向进给速度',feed*n,'mm/min'],['切屑截面积',area,'mm²']],
        advice:'切屑截面积 '+short(area)+' mm²，对应主切削力 '+short(force)+' N，主轴平均扭矩约 '+short(force*D/2000)+' N·m。'};
    }
  },
  feeds:{
    name:'切速换算与走刀时间', keywords:'CNC 转速 进给 刀路长度 加工工时 每齿进给 齿频',
    note:'由目标线速度反算主轴转速和进给速度，按恒速切削行程估算时间。加减速、换刀、快移和进退刀时间另计。',
    fields:[diameter,['speed','目标切削速度','m/min',120],teeth,fz,['path','切削行程','mm',500]],
    integers:['teeth'],sweep:['speed','切削时间'],
    solve({diameter,speed,teeth,fz,path}) {
      checkTeeth(teeth);
      const n=1000*speed/(pi*diameter), feed=n*teeth*fz;
      return {metrics:[['主轴转速',n,'r/min'],['进给速度',feed,'mm/min'],['切削时间',60*path/feed,'s'],['齿通过频率',n*teeth/60,'Hz']],
        advice:'目标线速度对应 '+short(n)+' r/min 和 '+short(feed)+' mm/min，走完该行程约需 '+short(60*path/feed)+' s。'};
    }
  },
  toolFlex:{
    name:'刀具悬伸与挠曲',keywords:'刀具刚性 铣刀 变形 让刀 切削力 刀尖挠度',
    note:'刀具用等效实心圆截面悬臂近似，刀尖承受给定横向力。等效直径应反映排屑槽削弱的芯部截面。夹持柔度、载荷分布与跳动需另计。',
    fields:[['diameter','等效芯径','mm',8],['length','悬伸长度','mm',35],['modulus','刀具弹性模量','GPa',600],
      ['force','刀尖横向力','N',100,'nonnegative'],['allow','挠度限值','µm',20]],
    sweep:['length','刀尖挠度'],
    solve({diameter:D,length:L,modulus:E,force,allow}) {
      const I=pi*D**4/64, EI=1000*E*I, compliance=L**3/(3*EI), def=force*compliance*1000;
      const maxForce=allow/(1000*compliance);
      return {metrics:[['刀尖挠度',def,'µm'],['刀尖横向刚度',1/compliance,'N/mm'],['限值对应横向力',maxForce,'N'],['根部弯曲应力',force*L*D/(2*I),'MPa']],
        advice:'预测刀尖挠度 '+short(def)+' µm，'+(def>allow?'超过':'处于')+'所填 '+short(allow)+' µm 限值'+(def>allow?'。':'以内。'),
        curves:()=>[series('刀具挠曲线','距夹持端 / mm','µm',span(L),x=>1000*force*x*x*(3*L-x)/(6*EI))]};
    }
  }
};

const ringdown={
  name:'自由衰减识别阻尼',keywords:'振铃 对数减量 模态识别 敲击试验 衰减峰值',
  note:'从欠阻尼自由衰减记录读取两个同向峰值，两者均相对平衡位置取幅值。周期数为两个峰之间的完整振动周期数。',
  fields:[['first','首个峰值幅值','mm',5],['last','末个峰值幅值','mm',2],['cycles','间隔周期数','',4],
    ['elapsed','两峰时间间隔','s',0.25]],integers:['cycles'],sweep:['last','阻尼比'],
  solve({first,last,cycles,elapsed}) {
    if(last>=first) throw new Error('衰减记录的末峰须小于首峰。');
    if(!Number.isInteger(cycles) || cycles<1) throw new Error('间隔周期数须为正整数。');
    const delta=Math.log(first/last)/cycles, z=delta/Math.hypot(2*pi,delta), fd=cycles/elapsed;
    const fn=fd*Math.hypot(1,delta/(2*pi)), rate=Math.log(first/last)/elapsed;
    return {metrics:[['阻尼比',z],['每周期对数减量',delta],['阻尼振动频率',fd,'Hz'],['无阻尼固有频率',fn,'Hz'],['包络时间常数',1/rate,'s']],
      advice:'由 '+cycles+' 个周期的同向峰值估得阻尼比 '+short(z)+'，无阻尼固有频率 '+short(fn)+' Hz。',
      curves:()=>[series('拟合峰值包络','距首峰时间 / s','mm',span(elapsed),t=>first*Math.exp(-rate*t))]};
  }
};

export const engineeringGroups={
  '控制理论':{...controlTools,...controlDesignTools},
  '机械振动':{...vibrationTools,ringdown},
  '结构力学':structureTools,
  '机加工':machiningTools
};
