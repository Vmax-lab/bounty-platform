/* 找任务 · 日历：同一批任务按截止日看。
   月：以那天为圆心，一件任务一道弧；周：一天一行；日：一天从早到晚；看人：一个人一格，点进去是 TA 自己的日历。周和日只认接口给的每日计数，明细按 next_offset 读完。 */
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
    const names = task.members.map(person => person.name);
    return el('span', {class: 'cal-who', title: names.join('、')},
      el('span', {class: 'faces', 'aria-hidden': 'true'}, task.members.slice(0, 3).map(face)),
      el('span', {class: 'cal-names'}, names.length > 2 ? `${names.slice(0, 2).join('、')} 等 ${names.length} 人` : names.join('、')));
  }
  function item(task) {
    const home = task.project || '未归入项目';
    const from = task.kind === 'team' ? `大任务 · ${home}` : task.parent_id ? `分工 · ${task.big_title ? short(task.big_title) : home}` : home;
    return el('a', {class: `cal-item ${task.status}${task.overdue ? ' late' : ''}${task.members.length ? '' : ' alone'}`, href: box.dataset.task.replace(/0$/, task.id), style: `--hue:${task.hue}`},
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
     左边一行说清一件：做什么、谁在做、分工做完几份、还剩几天；弧从这一行转弯落到截止日。
     离圆心越近越急，隔得越久空得越开；有分工的弧粗，实色走到哪就做完了多少。 */
  const INK = '#1B1D2A', RED = '#E54465', GROUND = [242, 243, 245];
  const FACES = ['#2866B1', '#008FBF', '#D98200', '#00A27A', '#E54465', '#9C6B3F', '#1B1D2A'];
  let drawnMonth = null, drawnCrew = null, picked = 0;

  // 色块上的字用白还是用墨，看哪个读得清
  const onto = hue => { const [r, g, b] = [1, 3, 5].map(at => { const v = parseInt(hue.slice(at, at + 2), 16) / 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return 1.05 / (.2126 * r + .7152 * g + .0722 * b + .05) > 4.4 ? '#fff' : INK; };
  const faint = hue => `rgb(${[1, 3, 5].map((at, i) => Math.round(parseInt(hue.slice(at, at + 2), 16) * .3 + GROUND[i] * .7))})`;
  function left(task) {
    if (task.status === 'done') return '做完了';
    const far = gap(today, task.end);
    return task.overdue ? (far ? `过期 ${-far} 天` : '今天过期') : far === 0 ? '今天' : far === 1 ? '明天' : `${far} 天`;
  }
  const hurry = task => task.overdue || task.status !== 'done' && gap(today, task.end) < 2;
  const label = task => { const name = short(task.title), line = plain(task); return line.length < name.length ? line : name; };   // 一句话和标题，取短的那个
  const slash = date => `${+date.slice(5, 7)}/${+date.slice(8)}`;
  const link = task => box.dataset.task.replace(/0$/, task.id);
  const locked = task => task.private && el('span', {class: 'arc-lock', title: '私密，只有选中的人看得到'}, part('lock'));
  const face = person => el('span', {class: 'ava', 'aria-hidden': 'true', style: `--c:${FACES[person.id % 7]}`}, person.name.slice(0, 1));
  function team(members, status) {   // 一个人写名字，几个人排头像；正看着 TA 的日历就不用每行再写
    if (members.length === 1 && String(members[0].id) === state.who) return el('span', {class: 'who', title: members[0].name});
    if (!members.length) return el('span', {class: 'who'}, status === 'done' ? '' : el('i', {class: 'need'}, '缺人'));
    const names = members.map(person => person.name).join('、');
    return el('span', {class: 'who', title: names}, members.slice(0, 3).map(face), members.length === 1 ? el('span', {}, names) : el('span', {class: 'sr-only'}, names), members.length > 3 && el('span', {class: 'num', 'aria-hidden': 'true'}, `+${members.length - 3}`));
  }
  const ready = task => task.shares.filter(share => share.status === 'done').length;
  function tally(task) {
    const late = task.shares.filter(share => share.overdue).length;
    return el('span', {class: 'tally'}, task.shares.length > 0 && el('b', {class: 'num', title: '分工做完几份'}, `${ready(task)}/${task.shares.length}`), late > 0 && el('small', {class: 'hot'}, `${late} 份过期`));
  }

  /* 时间换成距离。有截止的那天按左边那几行的高度留宽；空的日子越远越窄，但总占着地方。
     放不下的都是更晚的，列在图下面 */
  const leftSide = () => Math.round(Math.min(540, body.clientWidth * .45));   // 今天那条线离左边多远
  function plan(data, tall) {
    const small = narrow.matches, edge = small ? body.getBoundingClientRect().left : 0, from = data.date, all = document.documentElement.clientWidth, air = 5;
    const past = small ? 0 : Math.max(0, Math.min(120, all - body.getBoundingClientRect().right - 24)), width = small ? all : body.clientWidth + past;
    const ox = small ? edge : leftSide(), oy = small ? 38 : 74, r0 = small ? 46 : 104, room = Math.min(width - ox - (small ? 10 : 0), small ? 560 : 900) - r0;
    const even = Math.max(7, Math.min(13, room * .74 / Math.max(1, data.tasks.length))), high = i => small ? even : tall[i] + air;
    let used = 0, fit = 0;
    while (fit < data.tasks.length && (used + high(fit) <= room * (small ? .76 : .92) || !fit)) used += high(fit++);
    const tasks = data.tasks.slice(0, fit), last = Math.max(13, gap(from, plus(otherMonth(from, 1), -1)), ...tasks.map(task => gap(from, task.end)));
    const span = Array(last + 1).fill(0), weight = g => g < 60 ? .3 + .7 * Math.exp(-g / 14) : 18 / g;
    tasks.forEach((task, i) => { span[gap(from, task.end)] += high(i); });
    const blank = span.reduce((sum, n, g) => sum + (n ? 0 : weight(g)), 0), unit = Math.min(small ? 10 : 28, Math.max(0, room - used) / blank), ring = [r0];
    span.forEach((n, g) => ring.push(ring[g] + (n || weight(g) * unit)));
    const seats = new Map(), taken = {};   // 一件占的那一圈：从多远到多远，中线在哪，多粗
    tasks.forEach((task, i) => {
      const g = gap(from, task.end), at = (taken[g] ?? ring[g]) + (small ? 0 : air / 2), big = task.shares.length > 0, h = high(i) - (small ? 0 : air), wide = small ? (big ? even * .74 : Math.max(2, even * .3)) : big ? h : 5;
      seats.set(task.id, {at, q: small || big ? at + h / 2 : at + h - 2.5, wide});
      taken[g] = at + h + (small ? 0 : air / 2);
    });
    const mid = g => (ring[g] + ring[g + 1]) / 2, R = ring[last + 1];
    return {small, edge, past, from, width, ox, oy, r0, tasks, last, span, ring, seats, mid, R, high: oy + R + 4};
  }

  const canvas = (cls, w, h) => shape('svg', {class: cls, viewBox: `0 0 ${w} ${h}`, width: w, height: h, style: `width:${w}px;height:${h}px`, 'aria-hidden': 'true'});
  function words(cls, x, y, text) {
    const node = shape('text', {class: cls, x, y, 'text-anchor': cls === 'arc-month' ? 'start' : 'middle'});
    node.textContent = text;
    return node;
  }
  // 底下的年轮：一个月一块，深浅交替；上面插一面写着几月的小旗
  function rings(p) {
    const art = canvas('arc-rings', p.R, p.R), flags = canvas('arc-ruler', p.width, p.oy);
    let start = 0, odd = true, flag = -99;
    const weeks = [];   // 每逢周一一圈细线，数得出隔了几周；太挤就不画
    for (let g = 1; g <= p.last + 1; g++) {
      if (g <= p.last && weekday(plus(p.from, g)) === 0 && p.ring[g] - (weeks.at(-1) || 0) > (p.small ? 5 : 8)) weeks.push(p.ring[g]);
      if (g <= p.last && !plus(p.from, g).endsWith('-01')) continue;
      const a = start ? p.ring[start] : 0, b = p.ring[g];
      art.append(shape('path', {d: `M${a} 0H${b}A${b} ${b} 0 0 1 0 ${b}V${a}${a ? `A${a} ${a} 0 0 0 ${a} 0` : ''}Z`, fill: odd ? '#fff' : '#E7EAF0'}));
      odd = !odd;
      start = g;
      if (g > p.last) break;
      const x = p.ox + b, size = p.small ? 25 : 40, to = Math.max(x, flag + size), next = gap(p.from, otherMonth(plus(p.from, g), 1));
      if (to + size > p.width + (p.small ? 0 : 20) || next <= p.last && p.ring[next] - b < size && !p.span.slice(g, next).some(Boolean)) continue;
      flag = to;
      const text = `${+plus(p.from, g).slice(5, 7)}${p.small ? '' : ' '}月`;
      if (p.small) flags.append(words('arc-month', to, p.oy - 27, text));
      else flags.append(shape('path', {d: `M${x} ${p.oy}V9`, stroke: INK, 'stroke-width': 1.4}), shape('rect', {x: to, y: 0, width: 36, height: 18, rx: 9, fill: INK}), words('arc-flag', to + 18, 13.2, text));
    }
    weeks.forEach(r => art.append(shape('path', {d: `M0 ${r}A${r} ${r} 0 0 0 ${r} 0`, fill: 'none', stroke: INK, 'stroke-opacity': .1})));
    art.style.cssText += `;left:${p.ox}px;top:${p.oy}px`;
    return [art, flags];
  }
  // 一件没拆开的事是一根线。拆开的是一条带子：做完的份数织成实的，还没做完的一份散成一根线，过期的那份是红的
  function lines(p) {
    const ahead = canvas('arc-ahead', p.R, p.R), end = Math.PI / 2;
    p.tasks.forEach(task => {
      const {q, wide} = p.seats.get(task.id), arc = shape('g', {'data-arc': task.id}), all = task.shares.length, over = task.status === 'done';
      const bow = (a, b, color, w, r = q) => arc.append(shape('path', {d: `M${r * Math.sin(a)} ${r * Math.cos(a)}A${r} ${r} 0 0 0 ${r * Math.sin(b)} ${r * Math.cos(b)}`, fill: 'none', stroke: color, 'stroke-width': w}));
      const born = gap(p.from, task.start), turn = born > 0 ? Math.min(Math.asin(Math.min(1, p.mid(born) / q)), end - 16 / q) : 0;
      if (turn) bow(0, turn, faint(task.hue), 1.5);   // 那时还没发布，只牵一根细线到名字
      const open = over ? [] : task.shares.filter(share => share.status !== 'done'), late = open.filter(share => share.overdue).length, most = Math.floor(wide / (p.small ? 2.2 : 2.6));
      const n = Math.min(open.length, most), red = n < open.length && late ? Math.max(1, Math.round(n * late / open.length)) : late, rest = Array.from({length: n}, (_, i) => i < red ? RED : task.hue);   // 份数多到挤不下，就按比例少画几根
      const knot = rest.length ? turn + (end - turn) * ready(task) / all : end, pitch = wide / rest.length;
      if (knot > turn) bow(turn, knot, task.hue, wide);
      rest.forEach((color, i) => bow(knot, end, color, Math.min(p.small ? 1.6 : 3, pitch * .56), q - wide / 2 + pitch * (i + .5)));
      if (task.overdue || !all) arc.append(shape('circle', {cx: q, cy: p.small ? 5 : 8, r: p.small ? 3 : 6, fill: task.overdue ? '#fff' : task.hue, ...(task.overdue && {stroke: RED, 'stroke-width': p.small ? 2 : 3})}));
      ahead.append(arc);
    });
    return el('div', {class: 'arc-fan', style: `left:${p.ox}px;top:${p.oy}px;width:${p.R}px;height:${p.R}px`}, el('div', {}, ahead));
  }
  // 圆心和上面的日期。点日期就看那一天
  function dates(p) {
    const size = p.small ? 11 : 21, now = p.from === today, nodes = [];
    let edge = -99;
    p.span.forEach((n, g) => {
      if (!n) return;
      const date = plus(p.from, g), x = p.ox + p.mid(g), half = size * (date.slice(8) < '10' ? .3 : .58), room = x - half > edge + 2.5;
      if (room) edge = x + half;
      nodes.push(el(p.small ? 'span' : 'button', {class: 'arc-date', type: p.small ? null : 'button', 'data-open': p.small ? null : date, 'aria-hidden': p.small ? 'true' : null,
        'aria-label': p.small ? null : `${md(date)}，周${WEEK[weekday(date)]}，看这一天`, style: `left:${x}px;top:${p.oy}px;--w:${Math.max(p.small ? n * .74 : n - 14, 5)}px;--s:${size}px`},
      room && el('b', {class: 'num'}, String(+date.slice(8))), room && !p.small && el('small', {}, date === today ? '今天' : `周${WEEK[weekday(date)]}`)));
    });
    return [...nodes, el('div', {class: `arc-sun${now ? '' : ' other'}`, 'aria-hidden': 'true', style: `left:${p.ox}px;top:${p.oy}px;--r:${p.r0 - 8}px;height:${p.R}px`},
      el('i', {}), el('b', {class: 'num'}, String(now ? +today.slice(8) : +p.from.slice(5, 7))), !p.small && el('small', {}, now ? '今天' : '月'))];
  }

  /* ---------- 每天的进展：一天一个点，做得越多越大 ---------- */
  const size = n => Math.min(8.6, 2.3 + .66 * Math.sqrt(n));
  function trail(days, to, back, per, scale = 1) {
    const w = back * per, art = canvas('pace', w, 18), shown = days.filter(one => one.date <= to && gap(to, one.date) > -back);
    art.append(shape('path', {d: `M0 9H${w}`, stroke: INK, 'stroke-opacity': .14, 'stroke-width': 1.4}),
      ...shown.map(one => { const r = size(one.n) * scale; return tip(shape('circle', {cx: Math.max(r, Math.min(w - r, w + (gap(to, one.date) - .5) * per)), cy: 9, r, fill: one.hue}), `${md(one.date)} · ${one.n} 次进展`); }));
    return {art, n: shown.length};
  }
  function moves(p, data) {   // 太早的月份没有这份记录，就不画
    const to = p.from === today ? today : plus(p.from, -1), back = 21, some = (n, text, hot) => n > 0 && el('span', {class: hot ? 'hot' : null}, el('b', {class: 'num'}, String(n)), text);
    if (!data.person) return p.from === today && data.tasks_total > 0 && el('div', {class: 'arc-moved'}, el('p', {}, some(data.tasks_total, ' 件开着'), some(data.tasks.filter(task => gap(today, task.end) < 7).length, ' 件一周内到期'), some(data.late_total, ' 件过期没关', true)));
    if (plus(to, -back) < data.person.since) return null;
    const {art, n} = trail(data.person.days, to, back, p.small ? Math.min(9, (body.clientWidth - 132) / back) : 12);
    return el('div', {class: 'arc-moved'}, el('span', {}, n ? ['近三周 ', el('b', {class: 'num'}, String(n)), ' 天有进展'] : '近三周没有进展'), art);
  }

  /* ---------- 图下面的名单：过期没关的、做完的、图里放不下的，一件一行写全 ---------- */
  function roll(kind, rows, total) {
    if (!rows.length) return null;
    const say = {late: ' 件过期没关', done: ' 件做完了', next: ' 件更晚的'}[kind], few = narrow.matches ? 3 : 6;
    const one = task => el('li', {}, el('a', {href: link(task)}, el('span', {class: 'num'}, slash(kind === 'done' ? task.done : task.end)), el('i', {style: `--c:${task.hue}`}),
      el('b', {}, locked(task), label(task)), team(task.members, task.status), kind === 'late' && el('small', {class: 'hot'}, left(task))));
    return el('section', {class: `roll panel ${kind}`, id: `cal-${kind}`}, el('h3', {}, el('b', {class: 'num'}, String(total)), say, kind === 'late' && el('span', {class: 'roll-dots', 'aria-hidden': 'true'}, rows.slice(0, 24).map(task => el('i', {style: `--c:${task.hue}`})))),
      el('ul', {}, rows.slice(0, few).map(one)), rows.length > few && el('details', {}, el('summary', {}, el('span', {}, `再看 ${rows.length - few} 件`), part('down')), el('ul', {}, rows.slice(few).map(one))),
      total > rows.length && el('p', {}, `只列最近 ${rows.length} 件`));
  }

  /* ---------- 点开一件 ---------- */
  function card(task) {
    const after = share => share.status === 'done' ? 1 : 0, shares = task.shares.slice().sort((a, b) => after(a) - after(b));
    return el('section', {class: 'arc-card', 'aria-label': plain(task), style: `--c:${task.hue}`}, el('button', {type: 'button', class: 'icon-btn arc-shut', 'data-shut': true, 'aria-label': '收起'}, part('close')),
      el('a', {class: 'arc-title', href: link(task)}, part(`${task.importance}-${task.urgency}`), el('b', {}, plain(task), locked(task))),
      el('p', {}, el('b', {class: hurry(task) ? 'hot' : null}, left(task).replace(/^\d/, '还有 $&')), ` · ${md(task.end)} ${task.local_deadline.slice(11, 16)} 截止 · ${task.project || '未归入项目'}`),
      people(task),
      shares.length > 0 && el('div', {class: 'arc-shares'}, el('h4', {}, '分工', el('span', {class: 'num'}, `${ready(task)}/${shares.length}`)),
        el('ul', {}, shares.map(share => el('li', {class: share.match ? null : 'off'}, el('a', {href: link(share)},
          el('span', {class: 'num'}, slash(share.date)), el('b', {}, plain(share)), el('small', {class: share.overdue ? 'hot' : null}, share.overdue ? '过期' : SAY[share.status])))))),
      el('a', {class: 'btn btn-sm', href: link(task)}, '去看看', part('arrow')));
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
    const {p, figure} = drawnMonth, task = p.tasks.find(one => one.id === id), sheet = card(task), r = p.seats.get(id).q + p.seats.get(id).wide / 2 + 12;
    picked = id;
    light(id);
    figure.classList.add('held');
    const name = figure.querySelector(`.arc-name[data-arc="${id}"]`);
    name?.setAttribute('aria-expanded', 'true');
    if (p.small) figure.after(sheet);
    else {   // 放在弧的外面；外面放不下就放里面，尽量不压住它自己
      const out = r / Math.SQRT2, outside = out + 340 <= p.R + 10, inside = r > 560, at = outside ? out : inside ? 26 : Math.max(26, p.R - 340);
      const top = outside ? out : inside ? p.r0 + 20 : Math.max(26, p.R - 380);
      sheet.style.cssText += `;left:${p.ox + at}px;top:${p.oy + top}px;max-height:${Math.max(280, Math.min(460, p.R - top + 30))}px`;
      name.after(sheet);
    }
    feel.play(sheet, [{opacity: 0, transform: 'translateY(8px)'}, {opacity: 1, transform: 'none'}], {duration: 200, easing: feel.C});
    sheet.scrollIntoView({block: 'nearest', behavior: feel.motionOn() ? 'smooth' : 'instant'});
  }
  // 弧很细，不用点得准：离指针最近的那道就是
  function nearest(event) {
    const {p, figure} = drawnMonth, box = figure.getBoundingClientRect(), x = event.clientX - box.left - p.ox, y = event.clientY - box.top - p.oy;
    if (x < 0 || y < 0 || event.target.closest('button,a,.arc-card')) return 0;
    const near = p.tasks.map(task => ({task, off: Math.max(0, Math.abs(p.seats.get(task.id).q - Math.hypot(x, y)) - p.seats.get(task.id).wide / 2)})).sort((a, b) => a.off - b.off)[0];
    return near && near.off <= 12 ? near.task.id : 0;
  }

  // 手机上清单按截止日分开，每天顶上一行整行能点，进那一天
  function dayHead(date) {
    return el('button', {type: 'button', class: 'arc-open', 'data-open': date, 'aria-label': `${md(date)}，周${WEEK[weekday(date)]}，看这一天`},
      el('b', {class: 'num'}, slash(date)), el('span', {}, `周${WEEK[weekday(date)]}${date === today ? ' · 今天' : ''}`), part('arrow'));
  }
  // 手机上点图里的日期：手指底下只有一个就进那天；挤着几个就滑到清单里最近的那天，再点一下，免得进错
  function tapDate(event) {
    const {p, figure} = drawnMonth, box = figure.getBoundingClientRect(), x = event.clientX - box.left - p.ox;
    if (!p.small || event.clientY - box.top > p.oy) return false;
    const near = p.span.map((n, g) => ({n, g, off: Math.abs(p.mid(g) - x)})).filter(one => one.n && one.off <= 22).sort((a, b) => a.off - b.off);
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
  const legend = tasks => {   // 颜色不够分时几个项目同色，写在一起
    const groups = new Map();
    tasks.forEach(task => groups.set(task.hue, (groups.get(task.hue) || new Set()).add(task.project || '未归入项目')));
    return el('p', {}, [...groups].map(([hue, names]) => el('span', {}, el('i', {style: `--c:${hue}`}), [...names].join('、'))));
  };
  function drawMonth(data) {
    const small = narrow.matches, days = task => el('small', {class: `far${hurry(task) ? ' hot' : ''}`}, left(task));
    const names = !small && el('ol', {class: 'arc-names', 'aria-label': '按截止日排，越靠上越急', style: `width:${leftSide() - 2}px;--bleed:${Math.ceil(body.getBoundingClientRect().left)}px`}, data.tasks.map(task => el('li', {},
      el('button', {type: 'button', class: `arc-name${task.shares.length ? ' arc-band' : ''}`, 'data-arc': task.id, 'aria-expanded': 'false', title: task.title, style: `--c:${task.hue};--on:${onto(task.hue)}`}, el('b', {}, locked(task), label(task)), team(task.members, task.status), tally(task), days(task)))));
    if (names) body.replaceChildren(names);   // 先摆出来量每行多高，弧按这个留位置
    const rows = names ? [...names.querySelectorAll('.arc-name')] : [];
    const p = plan(data, rows.map(node => node.offsetHeight));
    rows.forEach((node, i) => p.tasks[i] ? node.style.top = `${p.oy + p.seats.get(p.tasks[i].id).at}px` : node.parentNode.remove());
    const filtered = Object.keys(query).length > 0, past = p.from < today, big = p.tasks.some(task => task.shares.length), top = !small && el('div', {class: 'arc-top', style: `width:${p.ox - 20}px;top:${p.oy}px;height:${p.r0}px`}, moves(p, data));
    const heap = !small && data.done.length > 0 && p.R > 560 && el('a', {class: 'arc-heap', href: '#cal-done', style: `right:${p.past}px`, 'aria-label': `${data.done_total} 件做完了，看名单`}, el('span', {}, el('b', {class: 'num'}, String(data.done_total)), ' 件做完了'), el('span', {class: 'arc-discs'}, data.done.slice(0, 24).map(task => el('i', {style: `--c:${task.hue}`}))));
    const figure = el('div', {class: `arc-fig${small ? ' small' : ''}`, style: `height:${p.high}px;width:${p.width}px;margin-left:${-p.edge}px`}, rings(p), lines(p), dates(p), top, names, heap);
    const list = small && data.tasks.length > 0 && el('div', {class: 'arc-list'}, data.tasks.map((task, i) => [task.end !== data.tasks[i - 1]?.end && dayHead(task.end),
      el('a', {href: link(task), style: `--c:${task.hue};--on:${onto(task.hue)}`, class: task.shares.length ? 'arc-band' : null}, el('b', {}, locked(task), label(task)), days(task), team(task.members, task.status), tally(task))]).flat().filter(Boolean));
    const keys = data.tasks.length > 0 && el('div', {class: 'arc-keys'}, legend(p.tasks), big && el('p', {}, el('span', {}, el('i', {class: 'part'}), '实的是做完的分工，一根线是一份还没做完，红的过期了')));
    const late = roll('late', data.late, data.late_total), done = roll('done', data.done, data.done_total), next = !small && roll('next', data.tasks.slice(p.tasks.length), data.tasks_total - p.tasks.length);
    body.replaceChildren(...[small && moves(p, data), data.tasks.length || !past ? figure : null, keys, list, !data.tasks.length && nothing(filtered ? '没有符合条件的任务' : past ? '这个月没有任务' : '往后没有任务截止'),
      (late || done || next) && el('div', {class: 'rolls'}, next, late, done)].filter(Boolean));
    drawnMonth = {p, figure, data};
    picked = 0;
    figure.addEventListener('pointermove', event => { if (!picked && event.pointerType === 'mouse') { const id = nearest(event) || Number(event.target.closest('.arc-name')?.dataset.arc || 0); light(id); figure.classList.toggle('aim', id > 0); } });
    figure.addEventListener('pointerleave', () => picked || light(0));
    figure.addEventListener('focusin', event => picked || light(Number(event.target.closest('.arc-name:focus-visible')?.dataset.arc || 0)));
    return figure;
  }

  /* ---------- 看人：一个人一格，手上具体的事一件一行 ----------
     名字写全，下面一条线从今天拉到截止日，越长越不急。只是挂在大任务里的不重复画，写个数。 */
  function crewPlan(data) {
    const small = narrow.matches, ox = small ? 48 : Math.round(Math.min(600, body.clientWidth * .5)), room = body.clientWidth - ox - 8, least = small ? 21 : 34, lead = small ? 14 : 24;
    const days = new Set([...data.people.flatMap(person => person.tasks), ...data.spare].filter(task => !task.shares && !task.overdue).map(task => gap(data.today, task.end)));
    const last = Math.max(13, ...days), weight = g => g < 60 ? .3 + .7 * Math.exp(-g / 14) : 18 / g;
    let blank = 0;
    for (let g = 0; g <= last; g++) if (!days.has(g)) blank += weight(g);
    const taken = days.size * least, squeeze = Math.min(1, (room - lead) / taken), unit = Math.max(0, room - lead - taken * squeeze) / blank, edge = [lead];
    for (let g = 0; g <= last; g++) edge.push(edge[g] + (days.has(g) ? least * squeeze : weight(g) * unit));
    return {small, ox, today: data.today, days, last, edge, mid: g => (edge[g] + edge[g + 1]) / 2, end: edge[last + 1]};
  }
  function crewHead(p) {
    const nodes = [], months = [];
    let start = 0, seen = -99;
    for (let g = 0; g <= p.last + 1; g++) {
      const date = plus(p.today, g), first = g <= p.last && g > 0 && date.endsWith('-01');
      if (first || g > p.last) {
        const a = start ? p.edge[start] : 0;
        months.push(el('i', {class: `folk-month${months.length % 2 ? ' odd' : ''}`, style: `left:${p.ox + a}px;width:${p.edge[g] - a}px`}, start > 0 && p.edge[g] - a > 30 && el('span', {}, `${+plus(p.today, start).slice(5, 7)} 月`)));
        start = g;
      }
      if (!p.days.has(g)) continue;
      const x = p.mid(g), day = p.small ? 13 : 24;
      if (g === 0 || x - seen < day) continue;
      seen = x;
      nodes.push(el('span', {class: 'folk-day', style: `left:${p.ox + x}px`}, el('b', {class: 'num'}, String(+date.slice(8))), !p.small && el('small', {}, `周${WEEK[weekday(date)]}`)));
    }
    return [...months, ...nodes, el('div', {class: 'folk-sun', style: `left:${p.ox}px`}, el('i', {}), el('b', {class: 'num'}, String(+p.today.slice(8))), el('small', {}, '今天'))];
  }
  const thread = task => el('li', {}, el('a', {class: `thread${task.overdue ? ' late' : ''}`, href: link(task), title: task.title, 'data-end': task.end, 'data-hue': task.hue, 'data-free': task.status === 'open'},
    el('b', {}, locked(task), label(task)), el('span', {class: 'num'}, slash(task.end)), task.overdue && el('small', {class: 'hot'}, left(task))));
  /* 从这个人手里牵出去的线：绕到每件事的名字底下，过了今天再拐上去，落在截止那天。
     过期的停在今天，不再往前走。窄屏没地方拐，直着走到那天为止。 */
  function cords(p, row) {
    const box = row.getBoundingClientRect(), hand = row.querySelector('.ava,.folk-plus').getBoundingClientRect(), all = [...row.querySelectorAll('.folk-do>ul:first-child .thread')], same = {}, seen = {};
    all.forEach(node => { same[node.dataset.end] = (same[node.dataset.end] || 0) + 1; });
    const cx = hand.left - box.left + hand.width / 2, cy = hand.top - box.top + hand.height / 2, step = Math.min(p.small ? 4 : 5.5, hand.width * .68 / all.length), thick = p.small ? 2.5 : 4, art = canvas('', body.clientWidth, box.height);
    all.forEach((node, i) => {
      const {end, hue, free} = node.dataset, late = node.classList.contains('late'), y = node.getBoundingClientRect().bottom - box.top - 4, x = cx + ((all.length - 1) / 2 - i) * step, turn = p.small ? 10 : 20;
      const k = seen[end] = (seen[end] ?? -1) + 1, to = p.ox + (late ? 0 : p.mid(gap(p.today, end))) + (p.small || late ? 0 : (k - (same[end] - 1) / 2) * Math.min(9, 36 / same[end])), up = p.small || late ? 0 : Math.min(64, y - 16, to - p.ox);
      const from = cy + Math.sqrt(Math.max(0, (hand.width / 2) ** 2 - (x - cx) ** 2)) - 1;   // 从头像边上出来，不压住字
      art.append(shape('path', {d: `M${x} ${from}V${y - turn}q0 ${turn} ${turn} ${turn}H${to - up}${up ? `A${up} ${up} 0 0 0 ${to} ${y - up}V14` : ''}`, fill: 'none', stroke: hue, 'stroke-width': thick, ...(free !== undefined && {'stroke-dasharray': '6 5'})}),
        shape('circle', {cx: to, cy: up ? 14 : y, r: p.small ? 4 : 5.5, fill: late || free !== undefined ? '#fff' : hue, ...((late || free !== undefined) && {stroke: late ? RED : hue, 'stroke-width': 3})}));
    });
    row.prepend(el('div', {class: 'folk-cords', 'aria-hidden': 'true'}, el('div', {}, art)));
  }
  function threads(tasks) {   // 先列还没到期的；过期的多了就收成一行，点开再看
    const live = tasks.filter(task => !task.overdue), late = tasks.filter(task => task.overdue), few = live.length > 9 ? 8 : live.length;
    const more = (rows, text, hot) => el('details', {class: 'folk-more'}, el('summary', {class: hot ? 'hot' : null}, el('span', {}, text), part('down')), el('ul', {}, rows.map(task => thread(task))));
    return el('div', {class: 'folk-do'}, el('ul', {}, live.slice(0, few).map(task => thread(task)), late.length < 4 && late.map(task => thread(task))),
      live.length > few && more(live.slice(few), `还有 ${live.length - few} 件更晚的`), late.length > 3 && more(late, `${late.length} 件过期没关`, true));
  }
  // 上面一排人：点谁看谁，再点「所有人」回去
  const call = person => person.id === Number(box.dataset.me) ? '我' : person.name;
  function pick(crew) {
    const known = [...crew.people, ...crew.rest].find(person => String(person.id) === state.who), row = crew.people.includes(known) || !known ? crew.people : [known, ...crew.people];
    return el('nav', {class: 'folk-pick', 'aria-label': '看谁'}, el('button', {type: 'button', 'data-who': 'all'}, part('back'), '所有人'),
      row.map(person => el('button', {type: 'button', 'data-who': person.id, 'aria-current': String(person.id) === state.who && 'true'}, face(person), call(person))));
  }
  function drawCrew(data) {
    const p = crewPlan(data), filtered = Object.keys(query).length > 0, own = person => person.tasks.filter(task => !task.shares);
    const busy = data.people.filter(person => own(person).length), only = data.people.filter(person => !own(person).length);
    const row = (person, i) => {
      const mine = own(person), big = person.tasks.filter(task => task.shares), late = mine.filter(task => task.overdue).length;
      return el('li', {class: 'folk-row', style: `--i:${i}`}, el('div', {class: 'folk-who'}, face(person), el('div', {},
        el('button', {type: 'button', class: 'folk-name', 'data-who': person.id, 'aria-label': `${person.name}，${mine.length} 件在手，看 TA 的日历`}, person.name, call(person) === '我' && el('i', {}, '我'), part('arrow')),
        el('p', {}, el('span', {}, `${mine.length} 件在手`), late > 0 && el('span', {class: 'hot'}, `过期 ${late}`), person.done > 0 && el('span', {title: '这个月做完的'}, `做完 ${person.done}`),
          big.length > 0 && el('span', {title: big.map(task => short(task.title)).join('\n')}, `${big.length} 个大任务`))),
      trail(person.days, p.today, 14, p.small ? 8 : p.ox < 560 ? 10 : 14, p.small ? .8 : 1).art), threads(mine));
    };
    const spare = data.spare.filter(task => !task.shares), names = people => el('p', {}, people.map(person => el('button', {type: 'button', 'data-who': person.id}, face(person), call(person))));
    const idle = [only.length > 0 && el('div', {class: 'folk-idle'}, el('b', {}, `${only.length} 位在大任务里，手上没有具体的事`), names(only)),
      !filtered && data.rest.length > 0 && el('div', {class: 'folk-idle'}, el('b', {}, `${data.rest.length} 位手上没有公开任务`), names(data.rest))].filter(Boolean);
    drawnCrew = data;
    if (!busy.length && !spare.length) {
      body.replaceChildren(...[!only.length && nothing(filtered ? '没有符合条件的任务' : '现在没有开着的任务'), ...idle].filter(Boolean));
      return body.firstElementChild;
    }
    const wait = spare.length > 0 && el('li', {class: 'folk-row', style: `--i:${busy.length}`}, el('div', {class: 'folk-who'}, el('span', {class: 'folk-plus', 'aria-hidden': 'true'}, '+'), el('div', {},
      el('a', {class: 'folk-name', href: `${location.pathname}?${new URLSearchParams({...query, status: 'open'})}`}, '等人接', part('arrow')), el('p', {}, el('span', {}, `${spare.length} 件还没人做`)))), threads(spare));
    const figure = el('div', {class: `folk${p.small ? ' small' : ''}`, style: `--ox:${p.ox}px`}, crewHead(p), el('ol', {}, busy.map(row), wait));
    body.replaceChildren(figure, el('div', {class: 'arc-keys'}, legend([...busy.flatMap(own), ...spare, ...busy.flatMap(person => person.days.filter(one => gap(p.today, one.date) > -14))]),
      el('p', {}, el('span', {}, el('u', {}), '近两周哪天有进展，越大越多'), spare.length > 0 && el('span', {}, el('i', {class: 'free'}), '还没人做'))), ...idle);
    figure.querySelectorAll('.folk-row').forEach(node => cords(p, node));   // 摆好了才知道每行在哪
    return figure;
  }

  /* ---------- 周、日 ---------- */
  // 顶上一道弧是这一周，走过的是实线，太阳停在今天
  function sky(days) {
    const w = 1000, h = 96, at = t => [w * t, 88 - 62 * Math.sin(Math.PI * t)], now = days.findIndex(one => one.date === today), art = shape('svg', {class: 'cal-sky', viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true'});
    const walk = (a, b, attrs) => art.append(shape('path', {d: Array.from({length: 41}, (_, i) => `${i ? 'L' : 'M'}${at(a + (b - a) * i / 40).map(n => n.toFixed(1)).join(' ')}`).join(''), fill: 'none', stroke: INK, ...attrs})), spot = (now + .5) / 7, gone = now >= 0 ? spot : days[0].date < today ? 1 : 0;
    if (gone) walk(0, gone, {'stroke-width': 3});
    if (gone < 1) walk(gone, 1, {'stroke-width': 1.6, 'stroke-dasharray': '2 7', 'stroke-linecap': 'round'});
    days.forEach((one, i) => { const [cx, cy] = at((i + .5) / 7); if (i !== now) art.append(shape('circle', {cx, cy, r: 5, fill: one.date < today ? INK : '#fff', stroke: INK, 'stroke-width': 2})); });
    if (now >= 0) { const [cx, cy] = at(spot); art.append(shape('circle', {class: 'sun', cx, cy, r: 26, fill: '#F2B700'})); }
    return art;
  }
  function drawWeek(data) {   // 七天并排；没做完的写全，做完的收成一堆圆点，要看再点开
    const day = count => {
      const name = count.date, tasks = data.items.filter(task => task.date === name), open = tasks.filter(task => task.status !== 'done'), done = tasks.filter(task => task.status === 'done');
      return el('section', {class: `cal-day${name === today ? ' today' : ''}${count.total ? '' : ' empty-day'}`, 'aria-label': md(name)},
        el('button', {type: 'button', class: 'cal-day-head', 'data-open': name, 'aria-label': `${md(name)}，周${WEEK[weekday(name)]}，${count.total ? `${count.total} 件截止` : '没有截止'}，只看这一天`},
          el('b', {class: 'num'}, String(+name.slice(8))), el('span', {}, `周${WEEK[weekday(name)]}${name === today ? ' · 今天' : ''}`)),
        el('div', {class: 'cal-due'}, !open.length && (name === today || !count.total) && el('p', {}, name === today ? '今天没有要交的' : '没有截止'), open.length > 0 && el('div', {class: 'cal-rows'}, open.map(item)),
          done.length > 0 && el('details', {class: 'cal-done'}, el('summary', {}, el('span', {class: 'cal-discs', 'aria-hidden': 'true'}, done.map(task => el('i', {style: `--c:${task.hue}`}))), el('span', {}, `做完 ${done.length} 件`), part('down')), el('div', {class: 'cal-rows'}, done.map(item)))));
    };
    const grid = el('div', {class: 'cal-week'}, sky(data.days), el('div', {class: 'cal-days panel'}, data.days.map(day)));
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
    if (back) body.querySelector(state.who === 'all' ? `button[data-who="${back}"]` : '.folk-pick [aria-current]')?.focus({preventScroll: state.who !== 'all'});   // 换了人，焦点跟过去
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
