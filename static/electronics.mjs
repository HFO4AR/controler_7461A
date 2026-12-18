// Circuit models use SI units. Frequency is in Hz and phase is in degrees.
const e24 = [10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91, 100];

export function smith(r, x, z0) {
  const a = r / z0, b = x / z0;
  const den = (a + 1) ** 2 + b ** 2;
  const re = ((a - 1) * (a + 1) + b * b) / den, im = 2 * b / den;
  const mag = Math.min(1, Math.hypot(re, im));
  // This form of SWR stays finite even when |Γ| rounds to 1 near an open.
  const swr = r === 0 ? Infinity : (1 + mag) ** 2 * den / (4 * a);
  return {re, im, mag, swr, loss: mag === 0 ? Infinity : -20 * Math.log10(mag)};
}

export function impedance(re, im, z0) {
  const den = (1 - re) ** 2 + im ** 2;
  return {r: z0 * Math.max(0, 1 - re * re - im * im) / den, x: z0 * 2 * im / den};
}

const e12 = [10, 12, 15, 18, 22, 27, 33, 39, 47, 56, 68, 82, 100];

export function standardValues(target, series = 'E24') {
  const scale = 10 ** (Math.floor(Math.log10(target)) - 1);
  const values = (series === 'E12' ? e12 : e24).map(n => n * scale);
  const lower = values.findLast(n => n <= target) ?? values[0];
  const upper = values.find(n => n >= target) ?? values.at(-1);
  return {lower, upper, nearest: target - lower <= upper - target ? lower : upper};
}

export function feedback(vout, vref, lower) {
  if (vout <= vref) throw new Error('目标输出电压须高于反馈基准电压。');
  const ideal = lower * ((vout - vref) / vref);
  const upper = standardValues(ideal).nearest;
  const actual = vref * (1 + upper / lower);
  return {ideal, upper, actual, error: 100 * (actual - vout) / vout};
}

export function filter(kind, r, c, l) {
  const rlc = kind === 'rlc';
  const f0 = 1 / (2 * Math.PI * (rlc ? Math.sqrt(l * c) : r * c));
  const q = rlc ? Math.sqrt(l / c) / r : null;
  function at(f) {
    const u = f / f0;
    const denRe = rlc ? 1 - u * u : 1;
    const denIm = rlc ? u / q : u;
    const high = kind === 'high';
    const db = 20 * (Math.log10(high ? u : 1) - Math.log10(Math.hypot(denRe, denIm)));
    const phase = (high ? 90 : 0) - Math.atan2(denIm, denRe) * 180 / Math.PI;
    return {db, phase};
  }
  return {f0, q, at};
}

export function buck(vin, vout, load, freq, l, c, esr) {
  if (vout >= vin) throw new Error('Buck 降压要求输入电压高于输出电压。');
  const duty = vout / vin, period = 1 / freq;
  const on = duty * period, off = (1 - duty) * period;
  const delta = (vin - vout) * on / l;
  const critical = delta / 2;
  if (load <= critical) throw new Error('已达到临界或断续导通区。本模型要求负载电流大于 ' +
    Number(critical.toPrecision(5)) + ' A。');
  // Remove the DC component of the integrated capacitor current.
  const mean = delta * (off - on) / (12 * c);
  function sample(t, span, rising) {
    const start = rising ? -critical : critical;
    const slope = -2 * start / span;
    const ac = start + slope * t;
    const voltage = (start + 0.5 * slope * t) * t / c - mean + esr * ac;
    return {current: load + ac, voltage};
  }
  // Include the switch edges and both stationary points of the composite
  // waveform so its reported peak-to-peak value is independent of sampling.
  const points = [];
  for (const [offset, span, rising] of [[0, on, true], [on, off, false]]) {
    const times = Array.from({length: 65}, (_, i) => i / 64 * span);
    const peak = span / 2 - esr * c;
    if (peak > 0 && peak < span) times.push(peak);
    for (const t of times.sort((a, b) => a - b)) points.push({t: offset + t, ...sample(t, span, rising)});
  }
  const volts = points.map(p => p.voltage);
  return {duty, delta, critical, period, points, ripple: Math.max(...volts) - Math.min(...volts)};
}

export function rcStep(r, c, initial, final) {
  const tau = r * c;
  return {tau, rise: Math.log(9) * tau,
    at: t => initial + (final - initial) * -Math.expm1(-t / tau)};
}
