import {test} from 'node:test';
import assert from 'node:assert/strict';
import {engineeringGroups} from '../static/engineering-catalog.mjs';

const tools=Object.assign({},...Object.values(engineeringGroups));
function solve(id, inputs={}) {
  const tool=tools[id];
  const values=Object.fromEntries(tool.fields.map(([name,,,value])=>[name,value]));
  const result=tool.solve({...values,...inputs});
  return {...result, readings:Object.fromEntries(result.metrics)};
}
function near(a,b,tolerance=1e-8) {
  assert.ok(Math.abs(a-b)<=tolerance*Math.max(1,Math.abs(b)), a+' ≠ '+b);
}
for(const [id,tool] of Object.entries(tools)) {
  test(id+' renders finite readings, plots and sweep default',()=>{
    const result=solve(id);
    assert.ok(result.advice.length>5);
    assert.ok(Number.isFinite(result.readings[tool.sweep[1]]));
    assert.ok(tool.fields.some(f=>f[0]===tool.sweep[0]));
    for(const [,value] of result.metrics) assert.ok(typeof value==='string' || Number.isFinite(value));
    for(const {points} of result.curves?.() || []) {
      assert.ok(points.length>=2);
      for(let i=0;i<points.length;i++) {
        assert.ok(Number.isFinite(points[i].y) && Number.isFinite(points[i].x));
        if(i>0) assert.ok(points[i].x>points[i-1].x);
      }
    }
  });
}

test('canonical underdamped, critically damped, overdamped and marginal responses',()=>{
  const under=solve('secondOrder',{fn:1, zeta:0.5});
  near(under.readings['超调量'],16.30335348);
  near(under.readings['首次峰值时间'],1/Math.sqrt(3));
  const marginal=solve('secondOrder',{fn:1,zeta:0});
  assert.equal(marginal.readings['输出终值'],'持续振荡');
  near(Math.max(...marginal.curves()[0].points.map(p=>p.y)),2);
  for(const zeta of [1,1.000000001,2,100]) {
    const pts=solve('secondOrder',{zeta}).curves()[0].points;
    near(pts[0].y,0);
    assert.ok(pts.at(-1).y>0.995 && pts.every(p=>p.y<=1));
  }
});
test('transfer function handles coefficient order, zero at the probe and malformed input',()=>{
  const probe=1/(2*Math.PI);
  const model=solve('transferBode',{denominator:'1, 1',probe});
  near(model.readings['增益'],-10*Math.log10(2));
  near(model.readings['相位（主值）'],-45);
  const notch=solve('transferBode',{numerator:'1 0 1',denominator:'1 1 1',probe});
  assert.equal(notch.readings['增益'],'−∞ dB');
  assert.equal(notch.curves()[0].points.find(p=>p.x===probe).y,null);
  for (const invalid of [{numerator:'1 foo'}, {denominator:'0'}, {stop:0.005}, {probe:200}])
    assert.throws(()=>solve('transferBode',invalid));
});
test('PID with and without integral action, including a pole-zero cancellation',()=>{
  const prop=solve('pidLoop',{kp:2, ki:0,kd:0,lag:3});
  near(prop.readings['输出终值'],2/3);
  near(prop.readings['闭环时间常数'],1);
  const pi=solve('pidLoop',{kp:1,ki:1,kd:0,lag:1,gain:1});
  for(const {x,y} of pi.curves()[0].points) near(y,1-Math.exp(-x));
});
test('Routh limit and both Bode crossovers',()=>{
  for(const [gain,state] of [[0.5,'稳定'],[2,'临界稳定'],[3,'不稳定']]) {
    const r=solve('loopMargins',{gain,t1:1,t2:1}).readings;
    assert.equal(r['闭环判断'],state);
    near(r['临界增益'],2);
    near(r['增益裕度'],20*Math.log10(2/gain));
    const w=r['0 dB 交叉频率']*2*Math.PI;
    near(w*(1+w*w),gain);
    if(gain===2) near(r['相位裕度'],0);
  }
});
test('mechanical oscillator, isolation crossover and ringdown identification',()=>{
  const mass=1, k=100, fn=10/(2*Math.PI);
  const free=solve('freeVibration',{mass,k,zeta:0,x0:2,v0:10});
  for(const {x,y} of free.curves()[0].points) near(y,2*Math.cos(10*x)+Math.sin(10*x));
  const force=solve('forcedVibration',{mass,k,zeta:0.1,freq:fn,force:1}).readings;
  near(force['位移幅值'],50);
  near(force['位移相位'],-90);
  near(solve('isolation',{mass,k,freq:Math.SQRT2*fn}).readings['位移传递率'],1);
  const z=0.05, decrement=2*Math.PI*z/Math.sqrt(1-z*z);
  near(solve('ringdown',{first:1,last:Math.exp(-2*decrement),cycles:2}).readings['阻尼比'],z);
  assert.throws(()=>solve('ringdown',{last:6}));
});
test('beam tip and midspan against closed forms, weak-axis buckling and shaft torsion',()=>{
  const args={length:100,width:10,height:10,modulus:200,force:100};
  near(solve('beam',args).readings['最大挠度'],0.2);
  const simple=solve('beam',{...args,support:'simple'});
  near(simple.readings['最大挠度'],0.0125);
  near(simple.curves()[0].points.at(-1).y,0);
  near(simple.readings['最大弯矩'],2.5);
  const euler=solve('buckling',{length:1000,width:20,height:10,modulus:200}).readings['临界载荷'];
  near(euler,Math.PI**2*200000*(20*10**3/12)/1e6);
  near(solve('buckling',{length:1000,width:10,height:20,modulus:200,end:'free'}).readings['临界载荷'],euler/4);
  const shaft=solve('shaft',{outer:20,inner:10,length:100,shear:80,torque:-10}).readings;
  near(shaft['极惯性矩'],Math.PI*(20**4-10**4)/32);
  near(shaft['端部扭转角'],-1000/(80*shaft['极惯性矩'])*180/Math.PI);
  assert.throws(()=>solve('shaft',{inner:20}));
  near(solve('axial',{force:-2000,modulus:200,area:100,length:500,dt:20,alpha:12}).readings['总长度变化'],0.07);
});
test('cutting force, power, torque, feed and deflection in shop-floor units',()=>{
  const m=solve('milling').readings;
  near(m['平均切向力'],288/(Math.PI));
  near(m['平均主轴扭矩'],0.288*30000/(Math.PI*6000));
  near(m['净切削功率'],0.288);
  near(m['所需输入功率'],0.288/0.85);
  near(m['材料去除率'],9.6);
  near(m['齿通过频率'],400);
  assert.throws(()=>solve('milling',{teeth:1.5}));
  assert.throws(()=>solve('milling',{ae:11}));
  assert.throws(()=>solve('turning',{eta:125}));
  near(solve('turning').readings['主切削力'],720);
  near(solve('turning').readings['平均主轴扭矩'],14.4);
  near(solve('feeds',{speed:60*Math.PI,path:1200}).readings['切削时间'],60);
  const flex=solve('toolFlex').readings;
  near(flex['刀尖挠度'],100*35**3*1000/(3*600000*Math.PI*8**4/64));
  near(solve('toolFlex',{length:70}).readings['刀尖挠度'],8*flex['刀尖挠度']);
});

test('root locus passes through both open poles, exact breakaway, and the current gain',()=>{
  const model=solve('rootLocus'), plot=model.polePlot();
  assert.deepEqual(plot.selected,[[-2,2],[-2,-2]]);
  const split=plot.gains.indexOf(4);
  for(const branch of plot.branches) {
    assert.deepEqual(branch[split],[-2,0]);
    branch.forEach(([x,y],i)=>{
      near(x*x-y*y+4*x+plot.gains[i],0);
      near(2*x*y+4*y,0);
    });
  }
  assert.match(solve('rootLocus',{gain:0}).readings['闭环判断'],/虚轴/);
  assert.equal(solve('rootLocus',{p1:2,p2:1}).readings['闭环判断'],'不稳定');
  assert.throws(()=>solve('rootLocus',{gain:21}));
});

test('I-P design meets specified overshoot and settling envelope',()=>{
  const plant=2, lag=4, settle=3, band=2, overshoot=10;
  const r=solve('specPI',{plant,lag,settle,band,overshoot}).readings;
  const w=Math.sqrt(plant*r['积分增益 Ki']/lag);
  const z=(1+plant*r['比例反馈增益 Kp'])/(2*w*lag);
  near(Math.exp(-Math.PI*z/Math.sqrt(1-z*z))*100,overshoot);
  near(Math.exp(-z*w*settle)/Math.sqrt(1-z*z)*100,band);
  near(r['首次峰值时间'],Math.PI/(w*Math.sqrt(1-z*z)));
  assert.throws(()=>solve('specPI',{overshoot:100}));
});

test('lead, lag and gain-only correction hit the specified crossover',()=>{
  for(const [phase,type] of [[-150,'超前'],[-90,'滞后'],[-120,'纯增益']]) {
    const model=solve('leadLag',{freq:5,phase,db:-12,margin:60});
    const [mag,angle]=model.curves().map(c=>c.points.find(p=>p.x===5).y);
    near(mag-12,0);
    near(angle+phase,-120);
    assert.equal(model.readings['补偿形式'],type);
  }
  assert.throws(()=>solve('leadLag',{phase:-250}));
});

test('two-state feedback places the eigenvalues for noncanonical and signed B',()=>{
  const a11=2,a12=3,a21=-4,a22=-1,b1=2,b2=-1,w=2,zeta=0.7;
  const model=solve('stateFeedback',{a11,a12,a21,a22,b1,b2,freq:w/(2*Math.PI),zeta});
  const k1=model.readings['反馈增益 K₁'], k2=model.readings['反馈增益 K₂'];
  const F=[a11-b1*k1,a12-b1*k2,a21-b2*k1,a22-b2*k2];
  near(F[0]+F[3],-2*zeta*w);
  near(F[0]*F[3]-F[1]*F[2],w*w);
  const [x1,x2]=model.curves();
  near(x1.points[0].y,1);
  near(x2.points[0].y,0);
  assert.throws(()=>solve('stateFeedback',{a11:1,a12:0,a21:0,a22:1}),/可控/);
});

test('sampled pole, step timing and forward Euler stability boundary',()=>{
  for(const [method,pole] of [['zoh',Math.exp(-0.5)],['forward',0.5],['backward',2/3]]) {
    const model=solve('sampling',{plant:-2,lag:1,ts:0.5,method});
    near(model.readings['离散极点'],pole);
    model.curves()[0].points.forEach(({x,y},k)=>{near(x,k*0.5);near(y,-2*(1-pole**k));});
  }
  assert.equal(solve('sampling',{lag:1,ts:2,method:'forward'}).readings['稳定性'],'等幅振荡');
  assert.equal(solve('sampling',{lag:1,ts:3,method:'forward'}).readings['稳定性'],'不稳定');
});

test('Jury detects real, complex, unit-circle, and unstable poles',()=>{
  for(const [a1,a2,state,radius] of [[-1.2,0.49,'渐近稳定',0.7],[0,1,'单位圆边界，非渐近稳定',1],
    [-2,1,'单位圆边界，非渐近稳定',1],[-1.2,0.2,'单位圆边界，非渐近稳定',1],[-3,2,'不稳定',2],[0,0,'渐近稳定',0]]) {
    const r=solve('jury',{a1,a2}).readings;
    assert.equal(r['稳定性'],state);
    near(r['谱半径'],radius);
  }
});

test('step identification recovers lag, dead time and signed process gain',()=>{
  for(const delay of [0,3]) {
    const model=solve('processId',{du:2,initial:3,final:-3,t1:delay+2,t2:delay+6});
    near(model.readings['对象时间常数'],6);
    near(model.readings['纯滞后'],delay);
    near(model.readings['对象静态增益'],-3);
    near(model.curves()[0].points.find(p=>p.x===delay+6).y,3-6*(1-Math.exp(-1)));
  }
  assert.throws(()=>solve('processId',{t1:1,t2:5}),/纯滞后/);
  assert.throws(()=>solve('processId',{du:0}));
});

test('SIMC gains match first-order plus delay reference and integral-time limiting',()=>{
  const r=solve('simcPI',{plant:6,lag:36,delay:4,lambda:4}).readings;
  near(r['比例增益 Kp'],0.75);
  near(r['积分时间 Ti'],32);
  near(r['积分增益 Ki'],0.75/32);
  const negative=solve('simcPI',{plant:-2,lag:4,delay:1,lambda:1}).readings;
  near(negative['比例增益 Kp'],-1);
  near(negative['积分时间 Ti'],4);
  assert.throws(()=>solve('simcPI',{plant:0}));
});
