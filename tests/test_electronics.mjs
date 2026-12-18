import test from 'node:test';
import assert from 'node:assert/strict';
import {smith, impedance, filter, feedback, buck, rcStep} from '../static/electronics.mjs';

function near(actual, expected, tolerance = 1e-10) {
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} differs from ${expected}`);
}

test('Smith match, short, and inverse for capacitive and inductive loads', () => {
  assert.deepEqual(smith(50, 0, 50), {re: 0, im: 0, mag: 0, swr: 1, loss: Infinity});
  assert.equal(smith(0, 0, 50).swr, Infinity);
  for (const x of [-37, 0, 37]) {
    const s = smith(25, x, 75), z = impedance(s.re, s.im, 75);
    near(z.r, 25);
    near(z.x, x);
  }
});

test('RC corner frequencies and RLC resonance', () => {
  for (const [kind, phase] of [['low', -45], ['high', 45]]) {
    const m = filter(kind, 1000, 1e-7);
    near(m.f0, 1591.5494309189535);
    near(m.at(m.f0).db, -3.010299956639812);
    near(m.at(m.f0).phase, phase);
  }
  const m = filter('rlc', 10, 1e-6, 1e-3);
  near(m.at(m.f0).db, 10);
  near(m.at(m.f0).phase, -90);
});

test('feedback rounds across E24 decades and recomputes the resulting voltage', () => {
  const f = feedback(3.3, 0.8, 10000);
  near(f.ideal, 31250);
  near(f.upper, 30000);
  near(f.actual, 3.2);
  near(f.error, -100 / 33);
  near(feedback(1.99, 1, 1000).upper, 1000);
  assert.throws(() => feedback(0.8, 0.8, 10000));
});

test('CCM ripple matches analytic capacitive and ESR-dominant limits', () => {
  const freq = 500000, c = 22e-6;
  const calc = esr => buck(12, 5, 1, freq, 10e-6, c, esr);
  const ideal = calc(0);
  near(ideal.delta, 7 / 12);
  near(ideal.ripple, ideal.delta / (8 * freq * c));
  near(calc(0.1).ripple, 0.1 * ideal.delta);
  const b = calc(0.01);
  near(b.points[0].voltage, b.points.at(-1).voltage);
  // Intermediate ESR moves extrema away from both the switch edges and midpoints.
  const ton = b.period * b.duty, toff = b.period - ton;
  near(b.ripple, ideal.ripple + 0.01 ** 2 * c * b.delta / 2 * (1 / ton + 1 / toff));
  assert.throws(() => buck(12, 5, 0.1, freq, 10e-6, c, 0), /断续/);
  assert.throws(() => buck(5, 5, 1, freq, 10e-6, c, 0), /降压/);
});

test('RC charge and discharge respect initial voltage and time constant', () => {
  const m = rcStep(10000, 1e-6, 5, 0);
  near(m.at(0), 5);
  near(m.at(m.tau), 5 / Math.E);
  near(m.rise, 0.021972245773362195);
  near(rcStep(10000, 1e-6, 0, 5).at(m.tau), 5 - 5 / Math.E);
});
