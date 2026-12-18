/* 旋钮式数字输入：输入框获得焦点后，滚轮或 ↑/↓ 调整光标所在的那一位（像仪器旋钮），
   Shift 一次调十倍；也可以在输入框上按住鼠标左右拖动连续调整。
   用法：Knob.attach(root, selector, { config(input) → {min, max, wrap}, commit(input) })
     - min/max：按实际数值（含 k/M/m 前缀换算后）限幅
     - wrap：超出范围时回绕（相位 -180~180 之类）
     - commit：调整停下约 350 ms 后调用（拖动结束时立即调用），用于“旋即生效”
   调整后会派发 input 事件，原有的 input 处理照常工作。 */
(() => {
  'use strict';
  const NUM = /^(\s*)([-+]?)(\d*)(\.?)(\d*)(.*)$/;

  // 把 "1.250k" 拆成数字部分和后缀；返回 null 表示不是可调的数字
  function split(text) {
    const m = String(text).match(NUM);
    if (!m || (!m[3] && !m[5])) return null;
    return { lead: m[1], sign: m[2], int: m[3] || '0', dot: m[4], frac: m[5], suffix: m[6] };
  }

  // 光标在数字部分的哪一位：返回该位的 10 的幂（个位 0、十位 1、小数第一位 -1 …）
  function digitPower(p, caret) {
    const start = p.lead.length + p.sign.length;
    const intEnd = start + p.int.length;
    let pos = caret - 1;                       // 调整光标左边那一位
    if (pos < start) pos = start;
    if (p.dot && pos === intEnd) pos = intEnd - 1;   // 光标紧跟小数点：调个位
    const fracEnd = intEnd + p.dot.length + p.frac.length;
    if (pos >= fracEnd) pos = fracEnd - 1;
    if (pos < intEnd) return intEnd - 1 - pos;
    return -(pos - intEnd - p.dot.length + 1);
  }

  function step(input, dir, big, opts) {
    const p = split(input.value);
    if (!p) return false;
    const caret = input.selectionStart ?? input.value.length;
    const pow = digitPower(p, caret) + (big ? 1 : 0);
    const num = parseFloat(`${p.sign}${p.int}.${p.frac || 0}`);
    const scale = window.Lab.parseSI(`1${p.suffix.trim()}`) || 1;   // 后缀倍率（k=1000…）；无法识别时按 1
    const cfg = (opts.config && opts.config(input)) || {};
    const decimals = Math.max(p.frac.length, -pow, 0);
    let next = +(num + dir * 10 ** pow).toFixed(decimals);
    let real = next * scale;
    if (cfg.wrap && isFinite(cfg.min) && isFinite(cfg.max)) {
      const span = cfg.max - cfg.min;
      if (real > cfg.max) real -= span;
      if (real < cfg.min) real += span;
      next = +(real / scale).toFixed(decimals);
    } else {
      if (isFinite(cfg.min) && real < cfg.min) next = +(cfg.min / scale).toFixed(decimals);
      if (isFinite(cfg.max) && real > cfg.max) next = +(cfg.max / scale).toFixed(decimals);
    }
    const body = Math.abs(next).toFixed(decimals);
    const fromEnd = input.value.length - caret;          // 保持光标离末尾的距离，位数变化时仍落在同一位
    input.value = `${p.lead}${next < 0 ? '-' : (p.sign === '+' ? '+' : '')}${body}${p.suffix}`;
    const c = Math.max(0, input.value.length - fromEnd);
    try { input.setSelectionRange(c, c); } catch (_) { /* ignore */ }
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  }

  function attach(root, selector, opts = {}) {
    const timers = new WeakMap();
    const later = (input, ms = 350) => {
      if (!opts.commit) return;
      clearTimeout(timers.get(input));
      timers.set(input, setTimeout(() => opts.commit(input), ms));
    };
    const hit = (e) => { const t = e.target.closest && e.target.closest(selector); return t && root.contains(t) && !t.disabled ? t : null; };

    root.addEventListener('wheel', (e) => {
      const t = hit(e);
      if (!t || document.activeElement !== t) return;     // 没获得焦点时不拦截，页面照常滚动
      e.preventDefault();
      if (step(t, e.deltaY < 0 ? 1 : -1, e.shiftKey, opts)) later(t);
    }, { passive: false });

    root.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
      const t = hit(e);
      if (!t) return;
      e.preventDefault();
      if (step(t, e.key === 'ArrowUp' ? 1 : -1, e.shiftKey, opts)) later(t);
    });

    // 按住左右拖动：每 8 px 一格；只移动很少（点击）时照常定位光标
    root.addEventListener('pointerdown', (e) => {
      const t = hit(e);
      if (!t || e.button !== 0 || t.disabled) return;
      const x0 = e.clientX;
      let acc = 0, dragging = false, last = x0;
      const move = (ev) => {
        if (!dragging && Math.abs(ev.clientX - x0) < 6) return;
        if (!dragging) { dragging = true; t.focus(); t.classList.add('knob-drag'); document.body.classList.add('knob-dragging'); }
        acc += ev.clientX - last; last = ev.clientX;
        while (Math.abs(acc) >= 8) { step(t, acc > 0 ? 1 : -1, ev.shiftKey, opts); acc -= 8 * Math.sign(acc); }
        ev.preventDefault();
      };
      const up = () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', up);
        if (dragging) { t.classList.remove('knob-drag'); document.body.classList.remove('knob-dragging'); later(t, 0); }
      };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
    });
  }

  window.Knob = { attach, step, split, digitPower };
})();
