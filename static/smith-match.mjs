// Positions in each network are ordered from the load back toward the source.
// The shunt operation adds susceptance; the series operation adds reactance.
import {standardValues, smith} from './electronics.mjs';

const omega = f => 2 * Math.PI * f;

export function addElement(z, element, f, fraction = 1) {
  const {position, kind, value} = element;
  const x = kind === 'L' ? omega(f) * value : -1 / (omega(f) * value);
  if (position === 'series') return {r: z.r, x: z.x + x * fraction};
  const b = -fraction / x;
  // Z / (1 + jBZ) avoids taking the reciprocal of a short.
  const real = 1 - b * z.x, imag = b * z.r, den = real ** 2 + imag ** 2;
  return {r: z.r / den, x: (z.x * real - z.r * imag) / den};
}

export function inputZ(load, network, f) {
  return network.reduce((z, element) => addElement(z, element, f), load);
}

export function synthesize({r, x}, z0, f) {
  if (![r,x,z0,f].every(Number.isFinite) || r <= 0 || z0 <= 0 || f <= 0) return [];
  const a = r / z0, b = x / z0, norm = a*a + b*b;
  const g = a / norm, susceptance = -b / norm;
  const solutions = [];
  function candidate(steps) {
    const network = [];
    for (const [position, amount] of steps) {
      if (Math.abs(amount) < 1e-13) continue;
      const series = position === 'series';
      const kind = (series ? amount > 0 : amount < 0) ? 'L' : 'C';
      const reactance = series ? amount*z0 : -z0/amount;
      const value = kind === 'L' ? reactance/omega(f) : -1/(omega(f)*reactance);
      network.push({position, kind, value});
    }
    const matched = inputZ({r,x}, network, f);
    if (!(Math.hypot(matched.r-z0, matched.x) < z0*1e-6)) return;
    if (!solutions.some(other => other.length === network.length && network.every((e,i) =>
      e.kind === other[i].kind && e.position === other[i].position &&
      Math.abs(e.value / other[i].value - 1) < 1e-9))) solutions.push(network);
  }
  // Intersections of the constant-r circle with g=1, or constant-g circle with r=1.
  if (a <= 1) for (const sign of [1,-1]) {
    const xt = sign*Math.sqrt(a*(1-a));
    candidate([['series', xt-b], ['shunt', xt/a]]);
  }
  if (g <= 1) for (const sign of [1,-1]) {
    const bt = sign*Math.sqrt(g*(1-g));
    candidate([['shunt', bt-susceptance], ['series', bt/g]]);
  }
  const penalty = net => net.length * 4 + net.filter(e =>
    (e.position === 'series') !== (e.kind === 'L')).length;
  return solutions.sort((u,v) => penalty(u)-penalty(v));
}

export const roundedNetwork = net => net.map(e => ({...e, value: standardValues(e.value).nearest}));

// Retain measured negative resistance (possible with an active DUT or channel
// error). The passive SWR and lossless matching synthesis do not apply there.
export function reflection(z, z0) {
  if (z.r >= 0) return smith(z.r,z.x,z0);
  const a = z.r/z0, b = z.x/z0, den = (a+1)**2 + b*b;
  const re = (a*a+b*b-1)/den, im = 2*b/den, mag = Math.hypot(re,im);
  return {re,im,mag,loss:-20*Math.log10(mag),swr:null};
}

export function scopeTrace(state) {
  const fixture = state.params?.smith_fixture;
  if (state.type !== 'bode' || !fixture || !(fixture.rs > 0) || !(fixture.z0 > 0)) {
    throw new Error('没有串联取样电阻的扫频记录。请按接线说明从本页启动示波器扫频。');
  }
  const points = (state.points || []).map(({freq, gain, phase}) => {
    if (!(freq > 0) || !Number.isFinite(gain) || !Number.isFinite(phase)) return null;
    const h = 10 ** (gain/20), angle = phase*Math.PI/180;
    const re = h*Math.cos(angle), im = h*Math.sin(angle);
    const den = (1-re)**2 + im**2;
    if (den < 1e-12) return null; // The fixture voltage drop is unresolved near H=1.
    return usable(freq, fixture.rs*(re*(1-re)-im**2)/den, fixture.rs*im/den);
  });
  return {points, z0: fixture.z0, name: '示波器双通道' + (fixture.sim ? ' · 模拟' : '') +
    ' · Rs ' + fixture.rs + ' Ω'};
}

function usable(f, r, x) {
  return f > 0 && [f,r,x].every(Number.isFinite) ? {f,r,x} : null;
}

export function vnaTrace(t, sim) {
  if (t.complete===false) throw new Error('S11 扫频未完成。');
  if (t.params?.mode !== 's11' || !t.vector) throw new Error('请选择 S11 反射和 RX2 矢量参考；阻抗计算需要反射相位。');
  if (!t.cal_applied) throw new Error('当前迹线缺少反射校准。请在电桥测试面完成开路、短路和负载校准后重新扫频。');
  const z0 = t.params.z0;
  if (!(z0 > 0) || !t.s || !t.f?.length) throw new Error('还没有可读取的 S11 迹线。');
  const points = t.f.map((f,i) => {
    const re = t.s.re[i], im = t.s.im[i], den = (1-re)**2 + im**2;
    if (t.flags?.[i] || !Number.isFinite(re) || !Number.isFinite(im) || den < 1e-16) return null;
    return usable(f, z0*(1-re*re-im*im)/den, z0*2*im/den);
  });
  return {points, z0, name: 'VNA S11' + (sim===undefined ? ' · 来源未记录' : sim ? ' · 模拟' : '') + ' · ' + t.cal_applied};
}
