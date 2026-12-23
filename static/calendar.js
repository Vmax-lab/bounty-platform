/* 找任务 · 日历：同一批任务按截止日看。
   月：以那天为圆心，一件任务一道弧；周：七天并排；日：一天从早到晚；看人：一个人一行，点进去是 TA 自己的日历。周和日只认接口给的每日计数，明细按 next_offset 读完。 */
(() => {
  const box = document.querySelector('[data-cal]');
  if (!box) return;
  const feel = window.bounty || {play() { return null; }, sfx() {}, motionOn: () => false, A: 'ease', C: 'ease'};
  const body = box.querySelector('[data-body]');
  const title = box.querySelector('[data-title]');
  const parts = box.querySelector('[data-parts]').content;
  const query = JSON.parse(box.dataset.query);
  const tz = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone; } catch { return ''; } })();
  const narrow = matchMedia('(max-width:980px)');
  const WEEK = ['一', '二', '三', '四', '五', '六', '日'];
  const SAY = {open: '缺人', active: '在做', review: '等验收', done: '做完'};
  const STEP = {day: ['前一天', '后一天'], week: ['上一周', '下一周'], month: ['上个月', '下个月']};
  const PER_DAY = 5;   // 周视图一天先摆几件，其余点进那一天看

  /* ---------- 日期只当「哪一天」用，不带时刻，免得夏令时把它挪走 ---------- */
  const valid = text => /^\d{4}-\d{2}-\d{2}$/.test(text || '') && stamp(new Date(text + 'T00:00:00Z')) === text;
  const stamp = date => isNaN(date) ? '' : date.toISOString().slice(0, 10);
  const day = text => new Date(text + 'T00:00:00Z');
  const plus = (text, n) => stamp(new Date(day(text).getTime() + n * 864e5));
  const gap = (from, to) => Math.round((day(to) - day(from)) / 864e5);
  const weekday = text => (day(text).getUTCDay() + 6) % 7;   // 周一是 0
  const otherMonth = (text, n) => stamp(new Date(Date.UTC(day(text).getUTCFullYear(), day(text).getUTCMonth() + n, 1)));
  const md = text => `${+text.slice(5, 7)} 月 ${+text.slice(8)} 日`;

  /* ---------- 画节点：文字一律当文字放进去 ---------- */
  const el = (name, attrs = {}, ...kids) => {
    const node = document.createElement(name);
    for (const [key, value] of Object.entries(attrs)) if (value != null && value !== false) node.setAttribute(key, value === true ? '' : value);
    node.append(...kids.flat().filter(kid => kid != null && kid !== false && kid !== ''));
    return node;
  };
  const part = name => parts.querySelector(`[data-part="${name}"]`).firstElementChild.cloneNode(true);
  // 和服务器的 plain_title 一个写法：小任务写了一句话就用它，否则标题去掉开头的【】和结尾的括号
  const short = text => {
    const cut = text.replace(/^(\s*【[^】]*】)+\s*/, '');
    return cut.replace(/\s*（(?!第 \d+ 期)[^（）]*）\s*$/, '') || cut || text;
  };
  const plain = task => task.brief && task.kind !== 'team' ? task.brief : short(task.title);

  const SVG = 'http://www.w3.org/2000/svg';
  const shape = (name, attrs) => {
    const node = document.createElementNS(SVG, name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  };

  const tip = (node, text) => { const title = document.createElementNS(SVG, 'title'); title.textContent = text; node.append(title); return node; };   // 鼠标停一下看名字

  /* ---------- 向接口要数据 ---------- */
  const kept = new Map();
  async function ask(url, want) {
    const response = await fetch(`${url}?${want}`, {headers: {Accept: 'application/json'}});
    const page = await response.json().catch(() => null);
    if (!response.ok || !page?.ok) throw Object.assign(new Error(page?.error?.message || ''), {status: response.status});
    return page.data;
  }
  const whom = text => /^([1-9]\d{0,8}|all)$/.test(text || '') ? text : '';   // 看谁：空是看事，all 是所有人，编号是那个人
  async function load(view, date) {
    const everyone = state.who === 'all' || view === 'people', name = everyone ? 'all' : [view, date, state.who].join();
    const old = kept.get(name);
    if (old && Date.now() - old.at < 60000) return old.data;
    const want = new URLSearchParams(query);
    if (tz) want.set('tz', tz);
    if (date && !everyone) want.set('date', date);
    let data = null;
    const one = state.who && state.who !== 'all' ? state.who : '';
    if (everyone) data = await ask(box.dataset.crew, want);
    else if (view === 'month') {
      if (one) want.set('who', one);
      data = await ask(box.dataset.flow, want);
    }
    else {
      const items = new Map();
      let offset = 0;
      if (one) want.set('assignee_id', one);
      want.set('view', view);
      want.set('limit', 100);
      do {
        want.set('offset', offset);
        const page = await ask(box.dataset.api, want);
        data ||= page;
        page.items.forEach(task => items.set(task.id, task));
        offset = page.next_offset;
      } while (offset != null);
      data = {...data, items: [...items.values()]};
    }
    kept.set(name, {at: Date.now(), data});
    return data;
  }

  /* ---------- 一件任务 ---------- */
  function people(task) {
    if (!task.members.length) return null;
    const colors = ['#2866B1', '#008FBF', '#D98200', '#00A27A', '#E54465', '#9C6B3F', '#1B1D2A'];
    const names = task.members.map(person => person.name);
    return el('span', {class: 'cal-who', title: names.join('、')},
      el('span', {class: 'faces', 'aria-hidden': 'true'}, task.members.slice(0, 3).map(person => el('span', {class: 'ava', style: `--c:${colors[person.id % 7]}`}, person.name.slice(0, 1)))),
      el('span', {class: 'cal-names'}, names.length > 2 ? `${names.slice(0, 2).join('、')} 等 ${names.length} 人` : names.join('、')));
  }
  function item(task) {
    const home = task.project || '未归入项目';
    const from = task.kind === 'team' ? `大任务 · ${home}` : task.parent_id ? `分工 · ${task.big_title ? short(task.big_title) : home}` : home;
    return el('a', {class: `cal-item ${task.status}${task.overdue ? ' late' : ''}${task.members.length ? '' : ' alone'}`, href: box.dataset.task.replace(/0$/, task.id)},
      part(`${task.importance}-${task.urgency}`),
      el('span', {class: 'cal-text'},
        el('b', {}, plain(task), task.private && el('span', {class: 'private-tag', title: '私密，只有选中的人看得到'}, part('lock'), '私密')),
        el('small', {}, from)),
      people(task),
      el('span', {class: 'cal-state'}, part(task.status), task.overdue ? `过期 · ${SAY[task.status]}` : SAY[task.status]));
  }
  // 同一个截止时刻的放在一起；时钟回拨的那天会有两个相同的时刻，标出各自的时差
  function byTime(tasks) {
    const offsets = new Set(tasks.map(task => task.local_deadline.slice(19)));
    const groups = new Map();
    tasks.forEach(task => {
      const at = task.local_deadline.slice(11, 16), name = at + task.local_deadline.slice(19);
      if (!groups.has(name)) groups.set(name, {at, zone: offsets.size > 1 ? `UTC${task.local_deadline.slice(19)}` : '', tasks: []});
      groups.get(name).tasks.push(task);
    });
    return [...groups.values()].map(group => el('div', {class: 'cal-at'},
      el('h4', {}, el('b', {class: 'num'}, group.at), ` 截止${group.zone && ` ${group.zone}`}`), el('div', {class: 'cal-rows'}, group.tasks.map(item))));
  }

  /* ---------- 现在看的是哪一段 ---------- */
  const state = {view: box.dataset.cal, date: valid(box.dataset.date) ? box.dataset.date : '', who: whom(new URLSearchParams(location.search).get('who'))};
  const here = () => { const now = new Date(); return stamp(new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()))); };
  let today = '', ticket = 0;

  function heading(busy) {
    const {view, date} = state;
    const start = view === 'week' ? plus(date, -weekday(date)) : date, end = plus(start, 6);
    const year = day => el('small', {class: `num${day.slice(0, 4) === today.slice(0, 4) ? ' this-year' : ''}`}, day.slice(0, 4));
    title.replaceChildren(...(
      state.who === 'all' ? [el('b', {class: 'num'}, String(busy)), '人手上有事'] : view === 'month' ? [el('b', {class: 'num'}, String(+date.slice(5, 7))), '月', year(date)]
        : view === 'week' ? [el('b', {class: 'num'}, `${+start.slice(5, 7)}/${+start.slice(8)}`), '–', el('b', {class: 'num'}, `${+end.slice(5, 7)}/${+end.slice(8)}`), year(end)]
          : [el('b', {class: 'num'}, `${+date.slice(5, 7)}/${+date.slice(8)}`), `周${WEEK[weekday(date)]}`, date === today ? el('small', {}, '今天') : year(date)]));
    box.querySelectorAll('[data-step]').forEach(button => button.setAttribute('aria-label', STEP[view][button.dataset.step > 0 ? 1 : 0]));
    box.querySelector('[data-today]').disabled = date === today;   // 月视图里，这个月就是从今天看
    box.dataset.cal = view;
    box.dataset.who = state.who;
    box.querySelectorAll('[data-by]').forEach(link => (link.dataset.by === 'people') === Boolean(state.who) ? link.setAttribute('aria-current', 'true') : link.removeAttribute('aria-current'));
    box.querySelectorAll('[data-view]').forEach(link => link.dataset.view === view ? link.setAttribute('aria-current', 'true') : link.removeAttribute('aria-current'));
  }
  // 地址、筛选链接和搜索框都跟着走：换个筛选、刷新、发给别人，看到的还是这一段
  function withView(href) {
    const url = new URL(href, location.href);
    url.searchParams.set('cal', state.view);
    url.searchParams.set('date', state.date);
    state.who ? url.searchParams.set('who', state.who) : url.searchParams.delete('who');
    return url.href;
  }
  function remember(push) {
    history[push ? 'pushState' : 'replaceState'](history.state, '', withView(location.href));
    document.querySelectorAll('.find-head a, .find-tags a').forEach(link => { if (new URL(link.href).searchParams.has('cal')) link.href = withView(link.href); });
    box.querySelectorAll('[data-view]').forEach(link => { const url = new URL(withView(link.href)); url.searchParams.set('cal', link.dataset.view); link.href = url.href; });
    const form = document.querySelector('.frow');
    for (const name of ['cal', 'date', 'who']) {
      const input = form.querySelector(`input[name=${name}]`) || form.appendChild(el('input', {type: 'hidden', name}));
      input.value = state[name === 'cal' ? 'view' : name];
      input.disabled = !input.value;
    }
  }

  function nothing(text) {
    return el('div', {class: 'cal-none'}, el('b', {}, text),
      Object.keys(query).length > 0 && el('a', {class: 'btn btn-line btn-sm', href: `${location.pathname}?cal=${state.view}&date=${state.date}${state.who && `&who=${state.who}`}`}, '清除筛选'));
  }

  /* ---------- 月：以那天为圆心，一件任务一道弧 ----------
     左边是过去，线从发布那天直着走来；穿过圆心那条竖线，转弯落到截止日。离圆心越近越急，隔得越久空得越开。 */
  const INK = '#1B1D2A', RED = '#E54465', GROUND = [242, 243, 245];
  const HUES = [RED, '#F39800', '#2866B1', '#00A27A', '#00AEE0', INK, '#A9AEBD'];   // 黄色只留给今天
  const PALE = new Set(['#F39800', '#00AEE0', '#A9AEBD']);   // 这几种底色上用墨色的点
  const hues = new Map();
  let drawnMonth = null, picked = 0;

  // 项目还用它自己的颜色；撞色的、用了黄色的，换成还没用过的。一旦定了，翻月也不变
  function paint(tasks) {
    const sizes = new Map();
    tasks.forEach(task => sizes.set(task.project, (sizes.get(task.project) || 0) + 1));
    [...sizes].sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]))).forEach(([project]) => {
      if (hues.has(project)) return;
      const own = tasks.find(task => task.project === project).hue, used = new Set(hues.values());
      hues.set(project, HUES.includes(own) && !used.has(own) ? own : HUES.find(hue => !used.has(hue)) || (HUES.includes(own) ? own : INK));
    });
  }
  const hueOf = task => hues.get(task.project) || (HUES.includes(task.hue) ? task.hue : INK);
  const faint = hue => `rgb(${[1, 3, 5].map((at, i) => Math.round(parseInt(hue.slice(at, at + 2), 16) * .42 + GROUND[i] * .58))})`;
  function left(task) {
    if (task.status === 'done') return '做完了';
    const far = gap(today, task.end);
    return task.overdue ? (far ? `过期 ${-far} 天` : '今天过期') : far === 0 ? '今天' : far === 1 ? '明天' : `${far} 天`;
  }
  const hurry = task => task.overdue || task.status !== 'done' && gap(today, task.end) < 2;
  const label = task => { const name = short(task.title), line = plain(task); return line.length < name.length ? line : name; };   // 线头边上地方小，取短的那个
  const link = task => box.dataset.task.replace(/0$/, task.id);
  const locked = task => task.private && el('span', {class: 'arc-lock', title: '私密，只有选中的人看得到'}, part('lock'));

  /* 时间换成距离。过去一天一样宽；将来有截止的那天按弧的道数留宽，空的日子越远越窄，但总占着地方 */
  function plan(data) {
    const small = narrow.matches, edge = small ? body.getBoundingClientRect().left : 0, from = data.date;
    const width = small ? document.documentElement.clientWidth : body.clientWidth;
    const past = small ? 46 : data.person ? 252 : 152, back = small ? 14 : 21, ox = small ? past : 274 + past, oy = small ? 44 : 84, r0 = small ? 46 : 96;
    const room = Math.min(width - ox - 14, small ? 560 : 900) - r0;
    const tasks = data.tasks.slice(0, Math.max(1, Math.min(24, Math.floor(room * .7 / (small ? 7 : 17.5)))));
    const last = Math.max(13, gap(from, plus(otherMonth(from, 1), -1)), ...tasks.map(task => gap(from, task.end)));
    const count = Array(last + 1).fill(0);
    tasks.forEach(task => count[gap(from, task.end)]++);
    const pitch = Math.min(small ? 10.4 : 26, room * .68 / Math.max(1, tasks.length));
    const weight = g => g < 60 ? .3 + .7 * Math.exp(-g / 14) : 18 / g;
    const blank = count.reduce((sum, n, g) => sum + (n ? 0 : weight(g)), 0);
    const unit = Math.min(small ? 10 : 22, (room - tasks.length * pitch) / blank);
    const ring = [r0];
    count.forEach((n, g) => ring.push(ring[g] + (n ? n * pitch : weight(g) * unit)));
    const seats = new Map(), taken = {};
    tasks.forEach(task => { const g = gap(from, task.end), k = taken[g] = (taken[g] ?? -1) + 1; seats.set(task.id, ring[g] + pitch * (k + .5)); });
    const mid = g => (ring[g] + ring[g + 1]) / 2, R = ring[last + 1];
    return {small, edge, from, width, past, back, ox, oy, r0, tasks, last, count, pitch, ring, seats, mid, R, per: past / back,
      high: oy + R + 4, wide: pitch * .74, thin: pitch * .34, x0: task => Math.max(0, Math.min(past, past + gap(from, task.start) * past / back))};
  }

  const canvas = (cls, w, h) => shape('svg', {class: cls, viewBox: `0 0 ${w} ${h}`, width: w, height: h, style: `width:${w}px;height:${h}px`, 'aria-hidden': 'true'});
  const quarter = r => `M0 ${r}A${r} ${r} 0 0 0 ${r} 0`;

  // 底下的年轮：一个月一块，深浅交替；每逢周一一圈细线
  function rings(p) {
    const art = canvas('arc-rings', p.R, p.R);
    let start = 0, odd = true;
    for (let g = 1; g <= p.last + 1; g++) {
      if (g <= p.last && !plus(p.from, g).endsWith('-01')) continue;
      const a = start ? p.ring[start] : 0, b = p.ring[g];
      art.append(shape('path', {d: `M${a} 0H${b}A${b} ${b} 0 0 1 0 ${b}V${a}${a ? `A${a} ${a} 0 0 0 ${a} 0` : ''}Z`, fill: odd ? '#fff' : '#E7EAF0'}));
      odd = !odd;
      start = g;
    }
    for (let g = 1; g <= p.last; g++) if (weekday(plus(p.from, g)) === 0) art.append(shape('path', {d: quarter(p.ring[g]), fill: 'none', stroke: INK, 'stroke-opacity': .13}));
    return art;
  }
  function ruler(p) {
    const art = canvas('arc-ruler', p.width, p.oy), short = p.small ? 7 : 9;
    const line = (x, from, to, more) => art.append(shape('path', {d: `M${x} ${p.oy - from}V${p.oy - to}`, stroke: INK, 'stroke-width': 1.4, ...more}));
    let flag = -99;
    for (let g = -p.back; g <= p.last; g++) {
      const date = plus(p.from, g), monday = weekday(date) === 0, x = g < 0 ? p.past + g * p.per : p.mid(g), at = (p.ox - p.past) + (g < 0 ? x : p.past + x);
      if (g === 0) continue;
      const wide = g < 0 ? p.per : p.ring[g + 1] - p.ring[g];
      if (!(g > 0 && p.count[g]) && (monday || !p.small && wide > 4)) line(at, 4, monday ? short + 4 : short, {'stroke-opacity': monday ? .7 : .28});
      if (g < 0 && monday && !p.small) art.append(words('arc-day', at, p.oy - 20, +date.slice(8)));
      if (g > 0 && date.endsWith('-01')) {
        const edge = p.ox + p.ring[g], text = `${+date.slice(5, 7)}${p.small ? '' : ' '}月`, size = p.small ? 25 : 40, to = Math.max(edge, flag + size);
        if (to + size > p.width) continue;
        flag = to;
        if (p.small) art.append(words('arc-month', to, p.oy - 30, text));
        else { line(edge, 4, 66, {}); art.append(shape('rect', {x: to, y: p.oy - 78, width: 36, height: 18, rx: 9, fill: INK}), words('arc-flag', to + 18, p.oy - 64.8, text)); }
      }
    }
    return art;
  }
  function words(cls, x, y, text) {
    const node = shape('text', {class: cls, x, y, 'text-anchor': cls === 'arc-month' ? 'start' : 'middle'});
    node.textContent = text;
    return node;
  }

  // 一道弧上的分工：竖着对得上日子；挤在一起就依次往圆心那头挪，不叠。放不下时先略掉做完的
  function dots(p, task, r) {
    const spot = [], step = r * 2.7, q = p.seats.get(task.id), turn = step / q;
    const days = new Map();
    task.shares.forEach(share => { const at = share.date > task.end ? task.end : share.date; days.set(at, [...days.get(at) || [], share]); });
    const late = share => share.overdue ? 2 : share.status === 'done' ? 0 : 1;
    let room = Math.PI / 2 - (r + p.pitch * .2) / q;
    [...days].filter(([date]) => date >= p.from).sort((a, b) => a[0] < b[0] ? 1 : -1).forEach(([date, shares]) => {
      const g = gap(p.from, date), want = date === task.end ? room : Math.asin(Math.min(1, (g ? p.mid(g) : p.r0 / 2) / q)) + (shares.length - 1) / 2 * turn;
      let a = Math.min(room, want);
      shares.sort((x, y) => late(y) - late(x)).forEach(share => { spot.push({a, share}); a -= turn; });
      room = a - turn * .5;
    });
    let floor = r * 2.4 / q;
    spot.slice().reverse().forEach(one => { one.a = Math.max(one.a, floor); floor = one.a + turn; });
    const coming = spot.filter(one => one.a < Math.PI / 2).map(({a, share}) => ({x: q * Math.sin(a), y: q * Math.cos(a), share}));
    const start = p.x0(task), gone = [...days].filter(([date]) => date < p.from && p.past + gap(p.from, date) * p.per > 4).sort((a, b) => a[0] < b[0] ? 1 : -1)
      .map(([date, shares]) => ({date, share: shares.find(share => share.overdue) || shares.find(share => share.status !== 'done') || shares[0]}));
    const lay = () => { let right = p.past - r * 2; return gone.map(one => { const x = Math.min(right, Math.max(start + r * 2, p.past + gap(p.from, one.date) * p.per)); right = x - step; return {x, share: one.share}; }); };
    let passed = lay();
    while (passed.length && passed.at(-1).x < start + r) {
      const drop = gone.findLastIndex(one => one.share.status === 'done');
      gone.splice(drop < 0 ? gone.length - 1 : drop, 1);
      passed = lay();
    }
    return {coming, passed};
  }
  function dot(x, y, r, share, on) {
    const done = share.status === 'done';
    return shape('circle', {cx: x, cy: y, ...(share.overdue ? {r, fill: '#fff', stroke: RED, 'stroke-width': r * .55} : done ? {r, fill: on} : {r: r * .8, fill: 'none', stroke: on, 'stroke-width': r * .42}),
      ...(share.match ? {} : {opacity: .28})});
  }
  // 将来的四分之一圆，和过去的一段直线，各是一张图，各自从一头展开
  function lines(p) {
    const ahead = canvas('arc-ahead', p.R, p.R), before = canvas('arc-before', p.past, p.R), r = Math.min(p.pitch * .18, 5.4);
    p.tasks.forEach(task => {
      const q = p.seats.get(task.id), hue = hueOf(task), on = PALE.has(hue) ? INK : '#fff', w = task.shares.length ? p.wide : p.thin, {coming, passed} = dots(p, task, r);
      const arc = shape('g', {'data-arc': task.id}), run = shape('g', {'data-arc': task.id});
      const born = gap(p.from, task.start), turn = born > 0 ? Math.min(Math.asin(Math.min(1, p.mid(born) / q)), Math.PI / 2 - 16 / q) : 0, x = q * Math.sin(turn), y = q * Math.cos(turn);
      if (turn) arc.append(shape('path', {d: `M0 ${q}A${q} ${q} 0 0 0 ${x} ${y}`, fill: 'none', stroke: faint(hue), 'stroke-width': 1.5}));   // 那时还没发布，只牵一根细线到名字
      arc.append(shape('path', {d: `M${x} ${y}A${q} ${q} 0 0 0 ${q} 0`, fill: 'none', stroke: hue, 'stroke-width': w}));
      coming.forEach(one => arc.append(dot(one.x, one.y, r, one.share, on)));
      if (task.overdue) arc.append(shape('circle', {cx: q, cy: r * 1.9, r: r * 1.2, fill: '#fff', stroke: RED, 'stroke-width': r * .7}));
      if (born < 0) run.append(shape('path', {d: `M${p.x0(task)} ${q}H${p.past}`, stroke: faint(hue), 'stroke-width': w}));
      if (!p.small) passed.forEach(one => run.append(dot(one.x, q, r, one.share, INK)));
      ahead.append(arc);
      before.append(run);
    });
    return [el('div', {class: 'arc-run', style: `left:${p.ox - p.past}px;top:${p.oy}px;width:${p.past}px;height:${p.R}px`}, el('div', {}, before)),
      el('div', {class: 'arc-fan', style: `left:${p.ox}px;top:${p.oy}px;width:${p.R}px;height:${p.R}px`}, el('div', {}, ahead))];
  }
  // 圆心和上面的日期。点日期就看那一天
  function dates(p) {
    const size = p.small ? 10.5 : Math.min(22, p.pitch * .9), now = p.from === today, nodes = [];
    let edge = -99;
    p.count.forEach((n, g) => {
      if (!n) return;
      const date = plus(p.from, g), x = p.ox + p.mid(g), half = size * (date.slice(8) < '10' ? .3 : .58), room = x - half > edge + 2.5;
      if (room) edge = x + half;
      nodes.push(el(p.small ? 'span' : 'button', {class: 'arc-date', type: p.small ? null : 'button', 'data-open': p.small ? null : date, 'aria-hidden': p.small ? 'true' : null,
        'aria-label': p.small ? null : `${md(date)}，周${WEEK[weekday(date)]}，看这一天`, style: `left:${x}px;top:${p.oy}px;--w:${Math.max(n * p.pitch * .74, 5)}px;--s:${size}px`},
      room && el('b', {class: 'num'}, String(+date.slice(8))), room && !p.small && el('small', {}, date === today ? '今天' : p.pitch < 22 && n < 2 ? WEEK[weekday(date)] : `周${WEEK[weekday(date)]}`)));
    });
    return [...nodes, el('div', {class: `arc-sun${now ? '' : ' other'}`, 'aria-hidden': 'true', style: `left:${p.ox}px;top:${p.oy}px;--r:${p.r0 - 6}px;height:${p.R}px`},
      el('i', {}), el('b', {class: 'num'}, String(now ? +today.slice(8) : +p.from.slice(5, 7))), !p.small && el('small', {}, now ? '今天' : '月'))];
  }

  // 过期没关的：一件一个圈，落在各自的截止日；做完的：一件一个实心点
  const size = n => Math.min(8.6, 2.3 + .66 * Math.sqrt(n));   // 一天的进展，点多大
  const move = (one, x, y, edge, scale = 1) => tip(shape('circle', {cx: Math.min(x, edge - size(one.n) * scale - 2), cy: y, r: size(one.n) * scale, fill: hues.get(one.project) || INK}), `${md(one.date)} · ${one.n} 次进展`);
  function lateMark(p, data) {
    if (!data.late_total || p.small) return null;
    const art = canvas('arc-late-dots', p.past, p.r0 - 4), stack = {};
    data.late.forEach(task => {
      const days = Math.max(1 - p.back, Math.min(-1, gap(p.from, task.end))), k = stack[days] = (stack[days] ?? -1) + 1;
      if (k < (data.person ? 4 : 8)) art.append(shape('circle', {cx: p.past + (days + (data.person ? .5 : .25)) * p.per, cy: 10 + k * 10, r: 2.7, fill: 'none', stroke: RED, 'stroke-width': 1.9}));
    });
    return el('button', {type: 'button', class: 'arc-late', 'data-pile': 'late', 'aria-expanded': 'false', style: `top:${p.oy}px;right:${p.width - p.ox}px`},
      el('span', {}, el('b', {class: 'num'}, String(data.late_total)), ' 件过期没关'), art);
  }
  // 看一个人时，今天左边再加一排 TA 每天的进展；太早的月份没有这份记录，就不画
  function moves(p, data) {
    if (!data.person || p.small || plus(p.from, -p.back) < data.person.since) return null;
    const art = canvas('arc-moves', p.past, 30), now = p.from === today, shown = data.person.days.filter(one => gap(p.from, one.date) >= -p.back && (now ? one.date <= p.from : one.date < p.from));
    art.append(shape('path', {d: `M0 15H${p.past}`, stroke: INK, 'stroke-opacity': .16, 'stroke-width': 1.4}), ...shown.map(one => move(one, p.past + (gap(p.from, one.date) + .5) * p.per, 15, p.past)));
    return el('div', {class: 'arc-moved', style: `top:${p.oy + p.r0 - 46}px;right:${p.width - p.ox}px`}, el('span', {}, shown.length > 0 && el('b', {class: 'num'}, String(shown.length)), shown.length ? ' 天有进展' : '这段没有进展'), art);
  }
  function doneMark(p, data) {
    if (!data.done_total) return null;
    const m = p.small ? 12 : 18, space = p.small ? 5 : 8, shown = data.done.slice(0, p.small ? 15 : 24), rows = Math.ceil(shown.length / 3), w = m * 3 + space * 2, art = canvas('', w, rows * (m + space) - space);
    shown.forEach((task, i) => art.append(shape('circle', {cx: w - (i % 3) * (m + space) - m / 2, cy: Math.floor(i / 3) * (m + space) + m / 2, r: m / 2, fill: hueOf(task)})));
    return el('button', {type: 'button', class: 'arc-done', 'data-pile': 'done', 'aria-expanded': 'false', style: `right:${p.small ? p.edge : 0}px`}, el('span', {}, el('b', {class: 'num'}, String(data.done_total)), ' 件做完了'), art);
  }

  /* ---------- 点开一件 ---------- */
  const shut = () => el('button', {type: 'button', class: 'icon-btn arc-shut', 'data-shut': true, 'aria-label': '收起'}, part('close'));
  function card(task) {
    const done = task.shares.filter(share => share.status === 'done').length, after = share => share.status === 'done' ? 1 : 0;
    const shares = task.shares.slice().sort((a, b) => after(a) - after(b)), shown = shares.slice(0, shares.length > 9 ? 8 : 9);
    return el('section', {class: 'arc-card', 'aria-label': plain(task), style: `--c:${hueOf(task)}`}, shut(),
      el('a', {class: 'arc-title', href: link(task)}, part(`${task.importance}-${task.urgency}`), el('b', {}, plain(task), locked(task))),
      el('p', {}, el('b', {class: hurry(task) ? 'hot' : null}, left(task).replace(/^\d/, '还有 $&')), ` · ${md(task.end)} ${task.local_deadline.slice(11, 16)} 截止 · ${task.project || '未归入项目'}`),
      people(task),
      task.shares.length > 0 && el('div', {class: 'arc-shares'}, el('h4', {}, '分工', el('span', {class: 'num'}, `${done}/${task.shares.length}`)),
        el('ul', {}, shown.map(share => el('li', {}, el('a', {href: link(share)},
          el('span', {class: 'num'}, `${+share.date.slice(5, 7)}/${+share.date.slice(8)}`), el('b', {}, plain(share)), el('small', {class: share.overdue ? 'hot' : null}, share.overdue ? '过期' : SAY[share.status])))), shares.length > shown.length && el('li', {}, el('a', {href: link(task)}, el('span', {}), el('b', {}, `还有 ${shares.length - shown.length} 份`))))),
      el('a', {class: 'btn btn-sm', href: link(task)}, '去看看', part('arrow')));
  }
  function pile(kind) {
    const {data} = drawnMonth, late = kind === 'late', rows = data[kind], total = data[`${kind}_total`];
    return el('section', {class: `arc-card pile ${kind}`, 'aria-label': late ? '过期没关的任务' : '做完的任务'}, shut(),
      el('h3', {}, el('b', {class: 'num'}, String(total)), late ? ' 件过期没关' : ' 件做完了'),
      el('ul', {}, rows.map(task => el('li', {}, el('a', {href: link(task)}, el('span', {class: 'num'}, (day => `${+day.slice(5, 7)}/${+day.slice(8)}`)(late ? task.end : task.done)),
        el('b', {}, plain(task), locked(task)), el('small', {}, task.project || ''))))),
      total > rows.length && el('p', {}, `只列最近 ${rows.length} 件`));
  }
  function light(id) {   // 亮一道，别的淡下去；0 是都亮
    const {figure} = drawnMonth;
    figure.classList.toggle('dim', Boolean(id));
    figure.querySelectorAll('[data-arc]').forEach(node => node.classList.toggle('on', Number(node.dataset.arc) === id));
  }
  function close() {
    if (!drawnMonth) return;
    const {figure} = drawnMonth;
    body.querySelector('.arc-card')?.remove();
    figure.querySelectorAll('[aria-expanded=true]').forEach(node => node.setAttribute('aria-expanded', 'false'));
    figure.querySelectorAll('.arc-guide').forEach(node => node.remove());
    figure.classList.remove('held');
    picked = 0;
    light(0);
  }
  function putAway() {   // 收起，焦点回到打开它的地方
    const from = drawnMonth.figure.querySelector('[aria-expanded=true]');
    close();
    from?.focus({preventScroll: true});
  }
  function open(id) {
    if (id === picked) { close(); return; }
    close();
    const {p, figure} = drawnMonth, task = p.tasks.find(one => one.id === id), q = p.seats.get(id), sheet = card(task), r = q + p.wide / 2 + 12;
    picked = id;
    light(id);
    figure.classList.add('held');
    // 分工各自落在哪天：从上面引一条虚线下来
    const art = figure.querySelector('.arc-ahead');
    new Set(task.shares.map(share => share.date).filter(date => date > p.from && date < task.end)).forEach(date => {
      const x = p.mid(gap(p.from, date));
      art.append(shape('path', {class: 'arc-guide', d: `M${x} 0V${Math.sqrt(Math.max(0, q * q - x * x)) - p.wide / 2}`, stroke: INK, 'stroke-width': 1.4, 'stroke-dasharray': '2 4'}));
    });
    const name = figure.querySelector(`.arc-name[data-arc="${id}"]`);
    name?.setAttribute('aria-expanded', 'true');
    if (p.small) figure.after(sheet);
    else {   // 放在弧的外面；外面放不下就放里面，尽量不压住它自己
      const out = r / Math.SQRT2, outside = out + 320 <= p.R + 10, inside = r > 560, at = outside ? out : inside ? 26 : Math.max(26, p.R - 320);
      const top = outside ? out : inside ? p.r0 + 20 : Math.max(26, p.R - 360);
      sheet.style.cssText += `;left:${p.ox + at}px;top:${p.oy + top}px;max-height:${Math.max(260, Math.min(420, p.R - top + 30))}px`;
      name.after(sheet);
    }
    appear(sheet);
  }
  function openPile(button) {
    const kind = button.dataset.pile, opened = button.getAttribute('aria-expanded') === 'true';
    close();
    if (opened) return;
    const {p, figure} = drawnMonth, sheet = pile(kind);
    button.setAttribute('aria-expanded', 'true');
    if (p.small) figure.after(sheet);
    else {
      sheet.style.cssText += kind === 'late' ? `;left:${p.ox - p.past - 150}px;top:${p.oy + p.r0 + 4}px` : `;right:0;bottom:${button.offsetHeight + 14}px`;
      button.after(sheet);
    }
    appear(sheet);
  }
  function unfold(button) {   // 手机上「过期没关」就地展开
    const opened = button.getAttribute('aria-expanded') === 'true';
    button.setAttribute('aria-expanded', String(!opened));
    if (opened) { button.nextElementSibling.remove(); return; }
    const sheet = pile('late');
    sheet.querySelector('.arc-shut').remove();
    sheet.querySelector('h3').remove();
    button.after(sheet);
    appear(sheet);
  }
  function appear(sheet) {
    feel.play(sheet, [{opacity: 0, transform: 'translateY(8px)'}, {opacity: 1, transform: 'none'}], {duration: 200, easing: feel.C});
    sheet.scrollIntoView({block: 'nearest', behavior: feel.motionOn() ? 'smooth' : 'instant'});
  }
  // 弧很细，不用点得准：离指针最近的那道就是
  function nearest(event) {
    const {p, figure} = drawnMonth, box = figure.getBoundingClientRect(), x = event.clientX - box.left - p.ox, y = event.clientY - box.top - p.oy;
    if (y < 0 || event.target.closest('button,a,.arc-card')) return 0;
    const at = x >= 0 ? Math.hypot(x, y) : y, reach = p.small ? Math.max(p.pitch, 14) : p.pitch * .55;
    const near = p.tasks.map(task => ({task, off: Math.abs(p.seats.get(task.id) - at)})).sort((a, b) => a.off - b.off)[0];
    return near && near.off <= reach && (x >= 0 || x >= p.x0(near.task) - p.past) ? near.task.id : 0;
  }

  // 手机上清单按截止日分开，每天顶上一行整行能点，进那一天
  function dayHead(date) {
    return el('button', {type: 'button', class: 'arc-open', 'data-open': date, 'aria-label': `${md(date)}，周${WEEK[weekday(date)]}，看这一天`},
      el('b', {class: 'num'}, `${+date.slice(5, 7)}/${+date.slice(8)}`), el('span', {}, `周${WEEK[weekday(date)]}${date === today ? ' · 今天' : ''}`), part('arrow'));
  }
  // 手机上点图里的日期：手指底下只有一个就进那天；挤着几个就滑到清单里最近的那天，再点一下，免得进错
  function tapDate(event) {
    const {p, figure} = drawnMonth, box = figure.getBoundingClientRect(), x = event.clientX - box.left - p.ox;
    if (!p.small || event.clientY - box.top > p.oy) return false;
    const near = p.count.map((n, g) => ({n, g, off: Math.abs(p.mid(g) - x)})).filter(one => one.n && one.off <= 22).sort((a, b) => a.off - b.off);
    if (!near.length) return false;
    const date = plus(p.from, near[0].g);
    feel.sfx('tap');
    if (near.length === 1) { go({view: 'day', date}, {push: true}); return true; }
    const head = body.querySelector(`.arc-open[data-open="${date}"]`);
    close();
    head.focus({preventScroll: true});
    head.scrollIntoView({block: 'center', behavior: feel.motionOn() ? 'smooth' : 'instant'});
    feel.play(head, [{transform: 'translateX(0)'}, {transform: 'translateX(8px)'}, {transform: 'translateX(0)'}], {duration: 360, easing: feel.C});
    return true;
  }
  function drawMonth(data) {
    paint(data.tasks);
    const p = plan(data), tags = task => [task.status === 'open' && el('i', {class: 'arc-need'}, '缺人'), el('small', {class: hurry(task) ? 'hot' : null}, left(task))];
    const names = !p.small && el('ol', {class: 'arc-names', 'aria-label': '按截止日排，越靠上越急'}, p.tasks.map(task => el('li', {},
      el('button', {type: 'button', class: 'arc-name', 'data-arc': task.id, 'aria-expanded': 'false', title: task.title, style: `top:${p.oy + p.seats.get(task.id)}px;right:${p.width - (p.ox - p.past + p.x0(task)) + 11}px;max-width:${p.ox - p.past + p.x0(task) - 11}px`},
        locked(task), el('span', {}, label(task)), tags(task)))));
    const figure = el('div', {class: `arc-fig${p.small ? ' small' : ''}`, style: `height:${p.high}px;width:${p.width}px;margin-left:${-p.edge}px`},
      rings(p), ruler(p), lines(p), lateMark(p, data), moves(p, data), dates(p), names, doneMark(p, data));
    figure.querySelector('.arc-rings').style.cssText = `left:${p.ox}px;top:${p.oy}px`;
    const rest = data.tasks_total - (p.small ? data.tasks : p.tasks).length, filtered = Object.keys(query).length > 0, past = p.from < today;
    const list = p.small && data.tasks.length > 0 && el('div', {class: 'arc-list'}, data.tasks.map((task, i) => [task.end !== data.tasks[i - 1]?.end && dayHead(task.end), el('a', {href: link(task)}, el('i', {style: `--c:${hueOf(task)}`, class: task.shares.length ? 'thick' : null}),
      el('b', {}, locked(task), el('span', {}, label(task))), el('span', {}, tags(task), task.shares.length > 0 && el('small', {class: 'num'}, `${task.shares.filter(share => share.status === 'done').length}/${task.shares.length}`)))]).flat().filter(Boolean));
    const late = p.small && data.late_total > 0 && el('button', {type: 'button', class: 'arc-band', 'data-band': true, 'aria-expanded': 'false'}, el('b', {}, el('span', {class: 'num'}, String(data.late_total)), ' 件过期没关'),
      el('span', {'aria-hidden': 'true'}, data.late.slice(0, 40).map(() => el('i', {}))));
    const projects = [...new Set(p.tasks.map(task => task.project))];
    const keys = data.tasks.length > 0 && el('div', {class: 'arc-keys'}, legend(projects),
      p.tasks.some(task => task.shares.length) && el('p', {}, el('span', {}, el('i', {class: 'thick'}), '有分工'), el('span', {}, el('em', {class: 'on'}), '做完的分工'), el('span', {}, el('em', {}), '没做完的')));
    body.replaceChildren(...[figure, keys, rest > 0 && el('p', {class: 'arc-rest'}, `还有 ${rest} 件更晚的，`, el('a', {href: document.querySelector('.layout-switch a').href}, '到列表里看')), list, late,
      !data.tasks.length && nothing(filtered ? '没有符合条件的任务' : past ? '这个月没有任务' : '往后没有任务截止')].filter(Boolean));
    drawnMonth = {p, figure, data};
    picked = 0;
    figure.addEventListener('pointermove', event => { if (!picked && event.pointerType === 'mouse') { const id = nearest(event) || Number(event.target.closest('.arc-name')?.dataset.arc || 0); light(id); figure.classList.toggle('aim', id > 0); } });
    figure.addEventListener('pointerleave', () => picked || light(0));
    figure.addEventListener('focusin', event => picked || light(Number(event.target.closest('.arc-name:focus-visible')?.dataset.arc || 0)));
    return figure;
  }

  /* ---------- 看人：一个人一行，同一条时间线 ----------
     今天左边是做了什么：一天一个点，做得越多越大；右边是还要做什么：一件一股线，弯上去的那天截止，一捆越粗手上越多。 */
  const FACES = ['#2866B1', '#008FBF', '#D98200', '#00A27A', '#E54465', '#9C6B3F', '#1B1D2A'];
  const face = person => el('span', {class: 'ava', 'aria-hidden': 'true', style: `--c:${FACES[person.id % 7]}`}, person.name.slice(0, 1));
  function crewPlan(data) {
    const small = narrow.matches, width = body.clientWidth, side = small ? 0 : 238, back = small ? 10 : 20, per = small ? 9 : 15, past = back * per, ox = side + past, pitch = small ? 5.5 : 8;
    const most = {}, rows = [...data.people.map(person => person.tasks), data.spare];
    rows.forEach(tasks => { const n = {}; tasks.forEach(task => { if (!task.overdue) most[task.end] = Math.max(most[task.end] || 0, n[task.end] = (n[task.end] || 0) + 1); }); });
    const last = Math.max(13, ...Object.keys(most).map(date => gap(data.today, date))), room = width - ox - 10;
    const need = g => { const n = most[plus(data.today, g)]; return n ? Math.max(small ? 15 : 27, n * pitch + 6) : 0; }, weight = g => g < 60 ? .3 + .7 * Math.exp(-g / 14) : 18 / g;
    let taken = 0, blank = 0;
    for (let g = 0; g <= last; g++) { const w = need(g); if (w) taken += w; else blank += weight(g); }
    const unit = Math.min(small ? 9 : 20, Math.max(0, room - taken - 26) / blank), squeeze = Math.min(1, (room - 26) / taken), edge = [26];   // 今天那条线往右先留一截
    for (let g = 0; g <= last; g++) edge.push(edge[g] + (need(g) ? need(g) * squeeze : weight(g) * unit));
    return {small, width, side, top: small ? 40 : 0, back, per, past, ox, pitch, today: data.today, last, most, edge, mid: g => (edge[g] + edge[g + 1]) / 2, end: edge[last + 1]};
  }
  // 一捆线：早截止的在上面，先弯上去；同一天的一圈套一圈
  function strands(p, tasks, dashed) {   // 没人接的画虚线，密一点
    const live = tasks.filter(task => !task.overdue).sort((a, b) => a.end < b.end ? -1 : a.end > b.end ? 1 : 0), n = live.length, pitch = p.pitch * (dashed ? .7 : 1), top = 11;
    const high = Math.max(p.small ? 50 : 86, top + (p.small ? 12 : 22) + n * pitch + 12), first = Math.max(top + (p.small ? 12 : 22), (high - (n - 1) * pitch) / 2 + 2), same = {}, seat = {};
    live.forEach(task => { same[task.end] = (same[task.end] || 0) + 1; });
    const lines = live.map((task, i) => {
      const k = seat[task.end] = (seat[task.end] ?? -1) + 1, x = p.mid(gap(p.today, task.end)) + (k - (same[task.end] - 1) / 2) * pitch, y = first + i * pitch, bend = Math.min(y - top, 46, x);
      const hue = dashed ? INK : hueOf(task);
      return [tip(shape('path', {'data-strand': task.id, d: `M0 ${y}H${x - bend}A${bend} ${bend} 0 0 0 ${x} ${y - bend}V${top}`, fill: 'none', stroke: hue, 'stroke-width': task.shares ? pitch * .72 : pitch * .4, ...(dashed ? {'stroke-dasharray': '5 3.5', 'stroke-opacity': .55, 'stroke-width': pitch * .3} : {})}), `${plain(task)} · ${md(task.end)}截止`),
        shape('circle', {cx: x, cy: top, r: pitch * .46, fill: dashed ? '#fff' : hue, ...(dashed ? {stroke: INK, 'stroke-width': 1.5} : {})})];
    }).flat();
    return {high, lines, core: first + (n - 1) * pitch / 2};
  }
  function days(p, person, high, core) {
    const art = canvas('folk-days', p.past, high), at = date => p.past + (gap(p.today, date) + .5) * p.per, stack = {};
    const y = Math.min(core, high - 14);
    art.append(shape('path', {d: `M0 ${y}H${p.past}`, stroke: INK, 'stroke-opacity': .16, 'stroke-width': 1.4}));
    person.days.forEach(one => { if (gap(p.today, one.date) >= -p.back) art.append(move(one, at(one.date), y, p.past, p.small ? .8 : 1)); });
    person.tasks.filter(task => task.overdue).forEach(task => {
      const g = Math.max(-p.back, Math.min(-1, gap(p.today, task.end))), k = stack[g] = (stack[g] ?? -1) + 1;
      if (k < 4) art.append(shape('circle', {cx: p.past + (g + .5) * p.per, cy: 11 + k * 10, r: p.small ? 2.6 : 3.3, fill: '#fff', stroke: RED, 'stroke-width': 2}));
    });
    return art;
  }
  function crewHead(p) {
    const art = canvas('folk-axis', p.width, 62), base = 58;
    let flag = -99;
    for (let g = -p.back; g < 0; g++) {
      const x = p.ox + (g + .5) * p.per, date = plus(p.today, g), monday = weekday(date) === 0;
      art.append(shape('path', {d: `M${x} ${base}V${base - (monday ? 10 : 6)}`, stroke: INK, 'stroke-width': 1.4, 'stroke-opacity': monday ? .7 : .25}));
      if (monday) art.append(words('arc-day', x, base - 15, +date.slice(8)));
    }
    for (let g = 1; g <= p.last; g++) {
      const date = plus(p.today, g), x = p.ox + p.edge[g];
      if (date.endsWith('-01')) {
        const to = Math.max(x, flag + 41);
        if (to + 36 < p.width) { flag = to; art.append(shape('path', {d: `M${x} ${base}V12`, stroke: INK, 'stroke-width': 1.4}), shape('rect', {x: to, y: 0, width: 36, height: 18, rx: 9, fill: INK}), words('arc-flag', to + 18, 13.2, `${+date.slice(5, 7)} 月`)); }
      }
    }
    let edge = -99;
    for (let g = 1; g <= p.last; g++) if (p.most[plus(p.today, g)]) {
      const date = plus(p.today, g), x = p.ox + p.mid(g);
      if (x - 12 < edge) continue;
      edge = x + 12;
      art.append(words('folk-date', x, base - (p.small ? 12 : 16), +date.slice(8)));
      if (!p.small) art.append(words('folk-week', x, base - 4, `周${WEEK[weekday(date)]}`));
    }
    return art;
  }
  // 底下一个月一块，深浅交替；有截止的日子一根细线
  function crewGround(p, high) {
    const art = canvas('folk-ground', p.end, high);
    let start = 0, odd = true;
    for (let g = 1; g <= p.last + 1; g++) {
      if (g <= p.last && !plus(p.today, g).endsWith('-01')) continue;
      const a = start ? p.edge[start] : 0;
      art.append(shape('rect', {x: a, y: 0, width: p.edge[g] - a, height: high, fill: odd ? '#fff' : '#E7EAF0'}));
      odd = !odd;
      start = g;
    }
    Object.keys(p.most).forEach(date => { const x = p.mid(gap(p.today, date)); art.append(shape('path', {d: `M${x} 0V${high}`, stroke: INK, 'stroke-opacity': .07})); });
    return art;
  }
  const legend = projects => {   // 颜色不够分时几个项目同色，写在一起
    const groups = new Map();
    projects.forEach(name => { const hue = hues.get(name); groups.set(hue, [...groups.get(hue) || [], name || '未归入项目']); });
    return el('p', {}, [...groups].map(([hue, names]) => el('span', {}, el('i', {style: `--c:${hue}`}), names.join('、'))));
  };
  // 上面一排人：点谁看谁，再点「所有人」回去
  function pick(crew) {
    const me = Number(box.dataset.me), known = [...crew.people, ...crew.rest].find(person => String(person.id) === state.who), row = crew.people.includes(known) || !known ? crew.people : [known, ...crew.people];
    return el('nav', {class: 'folk-pick', 'aria-label': '看谁'}, el('button', {type: 'button', 'data-who': 'all'}, part('back'), '所有人'),
      row.map(person => el('button', {type: 'button', 'data-who': person.id, 'aria-current': String(person.id) === state.who && 'true'}, face(person), person.id === me ? '我' : person.name)));
  }
  let drawnCrew = null;
  function drawCrew(data) {
    paint([...data.people.flatMap(person => person.tasks), ...data.spare]);
    const p = crewPlan(data), me = Number(box.dataset.me), filtered = Object.keys(query).length > 0, late = tasks => tasks.filter(task => task.overdue).length;
    const threads = (tasks, dashed) => {
      const {high, lines, core} = strands(p, tasks, dashed), art = canvas('folk-strands', p.end, high);
      art.append(...lines);
      return {high, core, art: el('span', {class: 'folk-run'}, el('span', {}, art))};
    };
    const row = (person, i) => {
      const {tasks} = person, {high, core, art} = threads(tasks), over = late(tasks), next = tasks.find(task => !task.overdue);
      return el('li', {style: `--i:${i}`}, el('button', {type: 'button', class: 'folk-row', 'data-who': person.id, style: `height:${high + p.top}px`, 'aria-label': `${person.name}，${tasks.length} 件在手${person.done ? `，这个月做完 ${person.done} 件` : ''}${over ? `，${over} 件过期` : ''}，看 TA 的日历`},
        el('span', {class: 'folk-who'}, face(person), el('span', {}, el('b', {}, person.name, person.id === me && el('i', {}, '我')),
          el('small', {}, el('span', {}, `${tasks.length} 件在手`), person.done > 0 && el('span', {title: '这个月做完的'}, `做完 ${person.done}`), over > 0 && el('em', {}, `过期 ${over}`)),
          next && el('small', {class: 'folk-next', title: next.title}, el('span', {class: 'num'}, `${+next.end.slice(5, 7)}/${+next.end.slice(8)}`), ' ', locked(next), label(next)))),
        days(p, person, high, core), art));
    };
    const spare = () => {
      const {high, art} = threads(data.spare, true), over = late(data.spare), href = `${location.pathname}?${new URLSearchParams({...query, status: 'open'})}`;
      return el('li', {style: `--i:${data.people.length}`}, el('a', {class: 'folk-row spare', href, style: `height:${high + p.top}px`}, el('span', {class: 'folk-who'}, el('span', {class: 'folk-plus', 'aria-hidden': 'true'}, '+'),
        el('span', {}, el('b', {}, '等人接'), el('small', {}, el('span', {}, `${data.spare.length} 件还没人做`), over > 0 && el('em', {}, `过期 ${over}`)))), art));
    };
    const idle = !filtered && data.rest.length > 0 && el('div', {class: 'folk-idle'}, el('b', {}, `${data.rest.length} 位手上没有公开任务`),
      el('p', {}, data.rest.map(person => el('button', {type: 'button', 'data-who': person.id}, face(person), person.id === me ? '我' : person.name))));
    drawnCrew = data;
    if (!data.people.length && !data.spare.length) {
      body.replaceChildren(...[nothing(filtered ? '没有符合条件的任务' : '现在没有开着的任务'), idle].filter(Boolean));
      return body.firstElementChild;
    }
    const list = el('ol', {class: 'folk-rows'}, data.people.map(row), data.spare.length > 0 && spare());
    const figure = el('div', {class: `folk${p.small ? ' small' : ''}`, style: `--side:${p.side}px;--past:${p.past}px;--ox:${p.ox}px;--run:${p.end}px;--top:${p.top}px`}, crewHead(p), list);
    const projects = [...new Set([...data.people.flatMap(person => [...person.tasks, ...person.days.filter(one => gap(p.today, one.date) >= -p.back)]).map(one => one.project)])].filter(name => hues.has(name));
    body.replaceChildren(...[figure, el('div', {class: 'arc-keys'}, legend(projects),
      el('p', {}, el('span', {}, el('u', {}), '那天有进展，越大越多'), el('span', {}, el('em', {class: 'late'}), '过期没关'), el('span', {}, el('i', {class: 'thick'}), '有分工'))), idle].filter(Boolean));
    const high = list.offsetHeight;
    figure.append(crewGround(p, high), el('div', {class: 'folk-sun', 'aria-hidden': 'true', style: `height:${high + 58}px`}, el('i', {}), el('b', {class: 'num'}, String(+data.today.slice(8))), el('small', {}, '今天')));
    return figure;
  }

  /* ---------- 周、日 ---------- */
  function column(count, tasks) {
    const name = count.date, shown = tasks.slice(0, PER_DAY);
    return el('section', {class: `cal-col${name === today ? ' today' : ''}${count.total ? '' : ' empty-day'}`, 'aria-label': md(name)},
      el('button', {type: 'button', class: 'cal-col-head', 'data-open': name, 'aria-label': `${md(name)}，周${WEEK[weekday(name)]}，${count.total ? `${count.total} 件截止` : '没有截止'}，只看这一天`},
        name === today && el('i', {class: 'cal-sun', style: `--up:${count.total ? count.done / count.total : 0}`}),
        el('span', {}, `周${WEEK[weekday(name)]}${name === today ? ' · 今天' : ''}`), el('b', {class: 'num'}, String(+name.slice(8))), el('small', {}, count.total ? `${count.total} 件` : '没有')),
      byTime(shown),
      tasks.length > shown.length && el('button', {type: 'button', class: 'cal-rest', 'data-open': name}, `还有 ${tasks.length - shown.length} 件`, part('arrow')));
  }
  function drawWeek(data) {
    const grid = el('div', {class: 'cal-week'}, data.days.map(count => column(count, data.items.filter(task => task.date === count.date))));
    body.replaceChildren(grid, ...(data.total ? [] : [nothing(Object.keys(query).length ? '这周没有符合条件的任务' : '这周没有任务截止')]));
    return grid;
  }
  function drawDay(data) {
    const sheet = el('div', {class: 'cal-sheet panel'}, data.total ? byTime(data.items) : nothing(Object.keys(query).length ? '这天没有符合条件的任务' : '这天没有任务截止'));
    body.replaceChildren(sheet);
    return sheet;
  }

  function sorry(error, again) {
    if (error.status === 401) {
      // The failed switch has not yet reached history. Reopen that reading view.
      const href = box.dataset.login || withView(location.pathname + location.search);
      return el('div', {class: 'cal-none'}, el('b', {}, '登录过期了'), el('a', {class: 'btn btn-sm', href}, '重新登录'));
    }
    const button = el('button', {type: 'button', class: 'btn btn-line btn-sm'}, '再试一次');
    button.addEventListener('click', event => { event.stopPropagation(); button.closest('.cal-none').remove(); again(); });
    const hint = error.status === 503 ? '暂时无法加载日历，请稍后再试。' : error.status === 400 && error.message || '没拿到任务，可能是网络断了';
    return el('div', {class: 'cal-none', role: 'alert'}, el('b', {}, hint), button);
  }

  /* ---------- 换一段 ---------- */
  async function go(next = {}, {push = false, from = 0, quiet = false, back = ''} = {}) {
    Object.assign(state, next);
    // 月视图的圆心：这个月是今天，别的月是 1 号
    if (state.view === 'month' && state.date) state.date = state.date.slice(0, 7) === (today || here()).slice(0, 7) ? today || here() : state.date.slice(0, 7) + '-01';
    const mark = ++ticket;
    body.setAttribute('aria-busy', 'true');
    const one = state.who && state.who !== 'all';
    let data, crew;
    try { [data, crew] = await Promise.all([load(state.view, state.date), one && load('people')]); } catch (error) {
      if (mark !== ticket) return;
      body.removeAttribute('aria-busy');
      body.replaceChildren(sorry(error, () => go({}, {push})));
      if (state.date) heading();
      return;
    }
    if (mark !== ticket) return;   // 连点时只认最后一次
    today = data.today;
    state.date = data.date || data.today;
    body.removeAttribute('aria-busy');
    const held = quiet && picked;
    drawnMonth = drawnCrew = null;
    if (one) data.person = {days: [], ...[...crew.people, ...crew.rest].find(person => String(person.id) === state.who), since: crew.since};
    const drawn = state.who === 'all' ? drawCrew(data) : {month: drawMonth, week: drawWeek, day: drawDay}[state.view](data);
    if (one) body.prepend(pick(crew));
    heading(data.people?.length);
    remember(push);
    if (held && drawnMonth?.p.seats.has(held)) open(held);
    if (back) body.querySelector(state.who === 'all' ? `.folk-row[data-who="${back}"]` : '.folk-pick [aria-current]')?.focus({preventScroll: state.who !== 'all'});   // 换了人，焦点跟过去
    if (feel.motionOn() && !quiet) {
      drawn.classList.add('enter');
      setTimeout(() => drawn.classList.remove('enter'), 1900);
      if (from) feel.play(drawn, [{opacity: 0, transform: `translateX(${from * 28}px)`}, {opacity: 1, transform: 'none'}], {duration: 280, easing: feel.C});
    }
  }
  function step(way) {
    const {view, date} = state;
    if (!date) return;
    feel.sfx('tap');
    go({date: view === 'month' ? otherMonth(date, way) : plus(date, way * (view === 'week' ? 7 : 1))}, {push: true, from: way});
  }

  box.addEventListener('click', event => {
    const by = event.target.closest('[data-by]');
    if (by && !(event.metaKey || event.ctrlKey || event.shiftKey || event.button)) {
      event.preventDefault();
      feel.sfx('tap');
      go(by.dataset.by === 'people' ? {who: 'all', view: 'month'} : {who: ''}, {push: true});
      return;
    }
    const link = event.target.closest('[data-view]');
    if (link) {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
      event.preventDefault();
      if (link.dataset.view !== state.view) { feel.sfx('tap'); go({view: link.dataset.view}, {push: true}); }
      return;
    }
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.who) { feel.sfx('tap'); go({who: button.dataset.who}, {push: true, back: button.dataset.who === 'all' ? state.who : button.dataset.who}); }
    else if (button.dataset.step) step(Number(button.dataset.step));
    else if ('today' in button.dataset) { feel.sfx('tap'); go({date: today}, {push: true}); }
    else if (button.dataset.arc) { feel.sfx('tap'); open(Number(button.dataset.arc)); }
    else if (button.dataset.pile) { feel.sfx('tap'); openPile(button); }
    else if ('band' in button.dataset) { feel.sfx('tap'); unfold(button); }
    else if ('shut' in button.dataset) putAway();
    else if (button.dataset.open) { feel.sfx('tap'); go({view: 'day', date: button.dataset.open}, {push: true}); }
  });
  // 点弧：离得最近的那道打开，点空处收起
  body.addEventListener('click', event => {
    if (!drawnMonth || !event.target.closest('.arc-fig') || event.target.closest('button,a,.arc-card')) return;
    if (tapDate(event)) return;
    const id = nearest(event);
    if (id) { feel.sfx('tap'); open(id); } else close();
  });
  // 用鼠标点开的，焦点不在日历里，所以 Esc 在整页上听
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && drawnMonth && body.querySelector('.arc-fig .arc-card, .arc-fig ~ .arc-card')) putAway();
  });
  box.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey || !drawnMonth) return;
    const at = event.target.closest('.arc-name'), way = {ArrowUp: -1, ArrowDown: 1}[event.key];
    if (!at || !way) return;
    event.preventDefault();
    const names = [...body.querySelectorAll('.arc-name')];
    names[names.indexOf(at) + way]?.focus();
  });
  addEventListener('popstate', () => {
    const now = new URLSearchParams(location.search);
    if (!now.get('cal')) return;
    go({view: STEP[now.get('cal')] ? now.get('cal') : 'month', date: valid(now.get('date')) ? now.get('date') : '', who: whom(now.get('who'))});
  });
  // 窗口宽窄变了就按新的宽度重画，不再播一遍入场
  let wide = innerWidth, again = 0;
  addEventListener('resize', () => {
    if (innerWidth === wide) return;
    wide = innerWidth;
    cancelAnimationFrame(again);
    again = requestAnimationFrame(() => {
      if (drawnCrew) drawCrew(drawnCrew);
      if (!drawnMonth) return;
      const {data} = drawnMonth, id = picked, people = body.querySelector('.folk-pick');
      drawMonth(data);
      if (people) body.prepend(people);
      if (id && drawnMonth.p.seats.has(id)) open(id);
    });
  });
  // 放着一会儿再回来，重新拿一次，免得看着旧的
  document.addEventListener('visibilitychange', () => {
    const last = Math.max(0, ...[...kept.values()].map(one => one.at));
    if (!document.hidden && Date.now() - last > 300000) go({}, {quiet: true});
  });
  go();
})();
