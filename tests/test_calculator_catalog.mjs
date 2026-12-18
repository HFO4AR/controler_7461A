import test from 'node:test';
import assert from 'node:assert/strict';
import {catalogGroups} from '../static/calculator-catalog.mjs';

const catalog = Object.assign({}, ...Object.values(catalogGroups));
function run(id, changes = {}) {
  const tool = catalog[id];
  const values = Object.fromEntries(tool.fields.map(([key, , , initial]) => [key, initial]));
  return tool.solve({...values, ...changes});
}

function near(actual, expected) {
  assert.ok(Math.abs(actual - expected) <= Math.max(1e-20, Math.abs(expected) * 1e-8),
    'Expected ' + expected + ', received ' + actual);
}

// A reference operating point for every new tool. Values follow the output units.
const cases = [
  ['ohm',{pair:'rp',r:100,p:4},0,20], ['resistors',{a:1,b:1},1,500],
  ['capacitors',{a:10,b:10},0,5e-6], ['inductors',{a:20,b:20},1,10e-6],
  ['standard',{target:999},0,1000], ['divider',{top:10,bottom:10,load:10,vin:3},0,1],
  ['led',{v:5,vf:2,n:1,ma:9},1,360], ['smd',{mark:'4R7'},0,4.7],
  ['bridge',{r4:350},0,0], ['opamp',{mode:'inv',rin:10,rf:20},3,10e6/3],
  ['slew',{vpp:2,f:1000},0,2*Math.PI], ['schmitt',{},2,0.3],
  ['shunt',{},1,1], ['bjt',{},2,470], ['ntc',{temp:25},1,1.65],
  ['noise',{r:1,t:26.85,bw:1},0,Math.sqrt(4*1.380649e-23*300*1e6)],
  ['rcdesign',{mode:'r',c:100,f:1000},0,1e4/(2*Math.PI)],
  ['rlc',{l:1,c:1000,r:10},1,Math.sqrt(1000)/10],
  ['sallen',{k:3-Math.SQRT2},1,1/(2*Math.PI*1e-4)], ['rl',{},1,0.5],
  ['timer555',{mode:'mono',a:100,c:1000},0,Math.log(3)*0.1],
  ['bucksize',{vin:10,vo:5,i:2,f:100,ratio:25},0,50e-6],
  ['boost',{vin:5,vo:10,i:1,f:100,l:100,mv:50},4,100e-6], ['ldo',{},0,0.34025],
  ['thermal',{},0,79], ['hold',{hi:10,lo:6,p:32,ms:100,eff:100},0,0.1],
  ['rectifier',{},0,1e-3], ['battery',{},0,3.5964], ['transformer',{},3,200], ['gate',{},2,0.3],
  ['adc',{mode:'dac',bits:8,ref:4,code:128},2,2], ['pwm',{},3,25],
  ['i2c',{},1,3000/Math.log(7/3)], ['uart',{},0,10240/115200],
  ['fft',{},2,18000], ['pwmaverage',{lo:-2,hi:2,d:50},1,2], ['crystal',{},0,18e-12],
  ['dbm',{mode:'mw',mw:100,r:10},2,1], ['db',{mode:'p',p:100},0,20],
  ['wavelength',{mode:'frequency',vf:1,f:100},0,2.99792458], ['pad',{loss:20*Math.log10(2),kind:'pi'},1,37.5],
  ['lmatch',{r1:50,r2:100,f:1},0,50/(2*Math.PI*1e6)],
  ['coax',{outer:Math.E,inner:1,er:1},0,59.9584916], ['waveform',{shape:'square',pp:4,offset:0,r:4},4,1],
  ['scopebw',{},0,Math.sqrt(3.5**2+1.75**2)*1e-9], ['dmm',{},0,0.0045],
  ['loop',{},2,1.8], ['trace',{mm:100,width:1,thick:100,temp:20},0,0.01724],
  ['via',{d:1,plating:100,depth:1,n:1},0,1.724e-8*1e-3/(Math.PI*0.11e-6)], ['ppm',{},2,1.728]
];
for (const [id, params, index, expected] of cases) {
  test(id, () => near(run(id, params).metrics[index][1], expected));
}
test('all catalog entries have a numeric reference case', () => {
  assert.deepEqual(cases.map(c => c[0]).sort(), Object.keys(catalog).sort());
});
test('boundary conditions do not present infeasible component values', () => {
  assert.match(run('i2c',{cap:1000}).metrics[2][1],/无可行/);
  assert.throws(() => run('boost',{i:0.001}), /断续/);
  assert.throws(() => run('pwm',{arr:2,ccr:4}), /CCR/);
  assert.throws(() => run('adc',{mode:'dac',code:4096}), /DAC/);
  assert.equal(run('adc',{vin:3.3}).metrics[0][1],4095);
  assert.throws(() => run('smd',{mark:'01C'}), /数字码/);
  assert.equal(run('smd',{mark:'000'}).metrics[0][1],0);
  near(run('pwmaverage',{d:0}).curve.points[0].y,0);
  near(run('pwmaverage',{d:100}).curve.points.at(-1).y,3.3);
});

test('wavelength converts vacuum and medium values in each supported unit', () => {
  for (const [waveUnit,wave] of [['m',1],['cm',100],['mm',1000],['µm',1e6],['nm',1e9]]) {
    near(run('wavelength',{wave,waveUnit}).metrics[0][1],299792458);
    near(run('wavelength',{mode:'medium',wave,waveUnit,vf:0.8}).metrics[0][1],239833966.4);
  }
  near(run('wavelength',{wave:532,waveUnit:'nm'}).metrics[0][1],299792458/532e-9);
  const input={mode:'frequency',f:433,vf:0.66,length:2};
  const [[,mediumWave],,,[,degrees]]=run('wavelength',input).metrics;
  near(run('wavelength',{...input,mode:'medium',wave:mediumWave}).metrics[0][1],433e6);
  near(degrees,720/mediumWave);
  assert.throws(()=>run('wavelength',{wave:0}));
  assert.throws(()=>run('wavelength',{vf:0}));
});
