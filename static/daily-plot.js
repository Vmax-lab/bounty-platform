/* 早报精读里的图：曲线、散点、柱图、分布和能拖的示意图。
   只读模板写好的数字，函数只认三个固定的名字，外来的文字只当文字放。 */
(() => {
  const NS = 'http://www.w3.org/2000/svg', FN = {
    linear: (x, a, b) => a * x + b,
    quadratic: (x, a, b) => a * (x - b) ** 2,
    gaussian: (x, a, b) => Math.exp(-((x - b) ** 2) / (2 * a * a)),
  };
  // 整齐的刻度：1、2、5 乘十的几次方；百分比满轴固定 0、25、50、75、100
  function ticks(low, high, percent = false, want = 5) {
    if (percent && low >= 0 && high <= 100) return [0, 25, 50, 75, 100];
    if (low === high) { low -= low ? Math.abs(low) / 2 : 1; high += high ? Math.abs(high) / 2 : 1; }
    const raw = (high - low) / want, power = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].find(n => n * power >= raw - power * 1e-9) * power;
    const first = Math.floor(low / step + 1e-9), last = Math.ceil(high / step - 1e-9);
    return Array.from({length: last - first + 1}, (_, i) => Number(((first + i) * step).toPrecision(12)));
  }
  // 滑块拖到哪里都装得下的上下界，拖的时候刻度就不动
  function bounds({fn, x_min, x_max, sliders}) {
    if (fn === 'gaussian') return [0, 1];
    const ends = name => { const s = sliders.find(one => one.name === name); return s ? [s.min, s.max] : [name === 'a' ? 1 : 0]; };
    const seen = [0];
    for (const x of [x_min, x_max]) for (const a of ends('a')) for (const b of ends('b')) seen.push(FN[fn](x, a, b));
    return [Math.min(...seen), Math.max(...seen)];
  }
  const text = n => String(Number(n.toPrecision(6))).replace('-', '−');
  const wide = words => [...words].reduce((n, c) => n + (/[^\x00-\xff]/.test(c) ? 13 : 7.2), 0);

  function draw(box, spec, value = {}) {
    const bars = spec.kind === 'bar' || spec.kind === 'distribution', live = spec.kind === 'interactive';
    if (live && !Object.hasOwn(FN, spec.fn)) return;
    const all = spec.series.flatMap(one => one.points), names = [...new Set(all.map(([x]) => String(x)))];
    const percent = /[%％]|百分/.test(spec.y_label);
    const [y0, y1] = live ? bounds(spec) : [Math.min(0, ...all.map(p => p[1])), Math.max(0, ...all.map(p => p[1]))];
    const ys = ticks(y0, y1, percent), low = ys[0], high = ys.at(-1);
    const left = Math.max(...ys.map(n => wide(text(n)))) + 14, room = box.clientWidth || 640;
    // 分类的名字一个都不省：换行，还放不下就让图自己左右滑
    const need = bars ? names.length * Math.max(44, ...names.map(name => wide(name) / 3 + 14)) : 0;
    const width = Math.max(room, left + need + 12), top = 26, tall = width < 520 ? 230 : 300, base = top + tall, slot = (width - left - 12) / names.length;
    const lines = names.map(name => {
      const rows = [''];
      for (const c of name) wide(rows.at(-1) + c) > slot - 8 && rows.at(-1) ? rows.push(c) : rows[rows.length - 1] += c;
      return rows;
    });
    const height = base + 30 + (bars ? (Math.max(...lines.map(rows => rows.length)) - 1) * 16 : 0);
    const svg = document.createElementNS(NS, 'svg');
    const put = (tag, given, words) => {
      const el = document.createElementNS(NS, tag);
      for (const [key, one] of Object.entries(given)) el.setAttribute(key, one);
      if (words !== undefined) el.textContent = words;
      return svg.appendChild(el);
    };
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('width', width);
    svg.setAttribute('height', height);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', spec.title);
    let [x0, x1] = live ? [spec.x_min, spec.x_max] : bars ? [0, 1] : [Math.min(...all.map(p => p[0])), Math.max(...all.map(p => p[0]))];
    if (x0 === x1) { x0 -= 1; x1 += 1; }
    const pad = spec.kind === 'scatter' ? 18 : 9;
    const X = x => left + pad + (x - x0) / (x1 - x0) * (width - left - 16 - pad * 2), Y = y => base - (y - low) / (high - low) * tall;
    for (const n of ys) {
      put('line', {class: n === 0 ? 'zero' : 'grid', x1: left, x2: width, y1: Y(n), y2: Y(n)});
      put('text', {x: left - 8, y: Y(n) + 4, 'text-anchor': 'end'}, text(n));
    }
    if (bars) {
      lines.forEach((rows, i) => rows.forEach((row, j) => put('text', {class: 'name', x: left + slot * (i + .5), y: base + 22 + j * 16, 'text-anchor': 'middle'}, row)));
      const groups = spec.series.length, gap = spec.kind === 'distribution' ? 2 : Math.max(8, slot * .2), thick = Math.min((slot - gap) / groups, spec.kind === 'distribution' ? 999 : 86), few = all.length <= 12;
      spec.series.forEach((one, k) => one.points.forEach(([x, y]) => {
        const at = left + slot * (names.indexOf(String(x)) + .5) + (k - groups / 2) * thick;
        put('rect', {class: 's' + k, x: at + 1, width: Math.max(2, thick - 2), y: Math.min(Y(0), Y(y)), height: Math.abs(Y(0) - Y(y))});
        if (few) put('text', {class: 'value', x: at + thick / 2, y: Y(Math.max(y, 0)) - 7, 'text-anchor': 'middle'}, text(y));
      }));
    } else {
      for (const n of ticks(x0, x1, false, width < 520 ? 4 : 6)) if (n >= x0 - 1e-9 && n <= x1 + 1e-9) put('text', {x: X(n), y: base + 22, 'text-anchor': 'middle'}, text(n));
      const groups = live ? [{points: Array.from({length: 121}, (_, i) => { const x = x0 + (x1 - x0) * i / 120; return [x, FN[spec.fn](x, value.a ?? 1, value.b ?? 0)]; })}] : spec.series;
      groups.forEach((one, k) => {
        if (spec.kind === 'scatter') return one.points.forEach(([x, y]) => put('circle', {class: 's' + k, cx: X(x), cy: Y(y), r: 8}));
        put('polyline', {class: 's' + k, points: one.points.map(([x, y]) => `${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join(' ')});
        if (!live && one.points.length <= 14) one.points.forEach(([x, y]) => put('circle', {class: 's' + k, cx: X(x), cy: Y(y), r: 5}));
      });
    }
    box.replaceChildren(svg);
    box.tabIndex = width > room + 1 ? 0 : -1;
  }

  function show(scope) {
    for (const box of scope.querySelectorAll('[data-plot]')) {
      const spec = JSON.parse(box.dataset.plot), figure = box.closest('figure'), inputs = [...figure.querySelectorAll('input[type="range"]')];
      const again = () => draw(box, spec, Object.fromEntries(inputs.map(input => [input.name, input.valueAsNumber])));
      for (const input of inputs) input.addEventListener('input', () => { input.nextElementSibling.textContent = text(input.valueAsNumber); again(); });
      let was = 0;
      new ResizeObserver(() => { if (box.clientWidth !== was) { was = box.clientWidth; again(); } }).observe(box);
      const table = figure.querySelector('.dl-table');
      if (table) table.open = false;
      figure.classList.add('drawn');
    }
  }
  window.dailyPlot = {show, ticks, bounds};
})();
