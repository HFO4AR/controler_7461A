import test from 'node:test';
import assert from 'node:assert/strict';
import {smith} from '../static/electronics.mjs';
import {synthesize, inputZ, roundedNetwork, scopeTrace, vnaTrace} from '../static/smith-match.mjs';

test('every proposed source/load ordering really matches the complex load', () => {
  for (const z0 of [25,50,75]) for (const f of [1e4,915e6]) {
    for (const r of [1,20,25,50,75,120,500]) for (const x of [-150,-20,0,20,150]) {
      const z={r,x}, candidates=synthesize(z,z0,f);
      assert.ok(candidates.length>0,JSON.stringify({r,x,z0}));
      for (const net of candidates) {
        assert.ok(net.every(e=>e.value>0));
        const actual=inputZ(z,net,f);
        assert.ok(Math.hypot(actual.r-z0,actual.x)<1e-7);
      }
    }
  }
});
test('straight connection and single element have priority', () => {
  assert.deepEqual(synthesize({r:50,x:0},50,100e6)[0],[]);
  const net=synthesize({r:50,x:25},50,100e6)[0];
  assert.equal(net.length,1); assert.equal(net[0].position,'series'); assert.equal(net[0].kind,'C');
  assert.ok(Math.abs(net[0].value-1/(2*Math.PI*100e6*25))<1e-20);
  assert.deepEqual(synthesize({r:0,x:10},50,1e6),[]);
});
test('real E24 parts are evaluated at the new frequency using their fixed SI values', () => {
  const load={r:25,x:15}, f=100e6;
  const net=roundedNetwork(synthesize(load,50,f)[0]);
  assert.ok(Math.abs(net[0].value-16e-9)<1e-20);
  const after=inputZ(load,net,f), away=inputZ(load,net,3*f);
  assert.ok(smith(after.r,after.x,50).swr < 1.1);
  assert.ok(smith(away.r,away.x,50).swr > 2);
});
test('scope phasor ratio reconstructs both inductive and capacitive loads', () => {
  for (const x of [-200,0,200]) {
    const rs=120,r=75;
    const den=(rs+r)**2+x**2, re=(r*(rs+r)+x*x)/den, im=x*rs/den;
    const state={type:'bode',params:{smith_fixture:{rs,z0:50}},points:[
      {freq:1000,gain:20*Math.log10(Math.hypot(re,im)),phase:Math.atan2(im,re)*180/Math.PI},
      {freq:2000,gain:0,phase:0},{freq:3000,gain:null,phase:null}]};
    const t=scopeTrace(state);
    assert.ok(Math.abs(t.points[0].r-r)<1e-10 && Math.abs(t.points[0].x-x)<1e-10);
    assert.deepEqual(t.points.slice(1),[null,null]);
  }
  assert.throws(()=>scopeTrace({type:'bode',params:{}}),/取样电阻/);
});
test('only vector reflection data produce impedance, invalid points stay gaps', () => {
  const t={params:{mode:'s11',z0:75},cal_applied:'SOL 三项',vector:true,
    f:[1e6,2e6,3e6,4e6],s:{re:[0,1,1.15,0.2],im:[0,0,0,0]},flags:[0,0,0,1]};
  const points = vnaTrace(t,false).points;
  assert.deepEqual(points[0],{r:75,x:0,f:1e6});
  assert.equal(points[1],null);
  assert.ok(points[2].r<0);
  assert.equal(points[3],null);
  assert.throws(()=>vnaTrace({...t,vector:false},false),/相位/);
  assert.throws(()=>vnaTrace({...t,cal_applied:null},false),/校准/);
  assert.throws(()=>vnaTrace({...t,params:{mode:'s21'}},false),/S11/);
});
