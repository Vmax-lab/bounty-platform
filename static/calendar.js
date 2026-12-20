/* 找任务 · 日历：同一批任务按截止日看。日期格只认接口给的每日计数，明细按 next_offset 读完。
   月：点一天，旁边（窄屏在那一周下面）列出当天每件任务；周：七天并排；日：一天从早到晚。 */
(() => {
  const box = document.querySelector('[data-cal]');
  if (!box) return;
  const feel = window.bounty || {play() { return null; }, sfx() {}, motionOn: () => false, A: 'ease', C: 'ease'};
  const body = box.querySelector('[data-body]');
  const title = box.querySelector('[data-title]');
  const key = box.querySelector('[data-key]');
  key.remove();
  const parts = box.querySelector('[data-parts]').content;
  const query = JSON.parse(box.dataset.query);
  const tz = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone; } catch { return ''; } })();
  const narrow = matchMedia('(max-width:980px)');
  const WEEK = ['一', '二', '三', '四', '五', '六', '日'];
  const SAY = {open: '缺人', active: '在做', review: '等验收', done: '做完'};
  const STEP = {day: ['前一天', '后一天'], week: ['上一周', '下一周'], month: ['上个月', '下个月']};
  const NOUN = {day: '这天', week: '这周', month: '这个月'};
  const PER_DAY = 5;   // 周视图一天先摆几件，其余点进那一天看

  /* ---------- 日期只当「哪一天」用，不带时刻，免得夏令时把它挪走 ---------- */
  const valid = text => /^\d{4}-\d{2}-\d{2}$/.test(text || '') && stamp(new Date(text + 'T00:00:00Z')) === text;
  const stamp = date => isNaN(date) ? '' : date.toISOString().slice(0, 10);
  const day = text => new Date(text + 'T00:00:00Z');
  const plus = (text, n) => stamp(new Date(day(text).getTime() + n * 864e5));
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

  /* ---------- 一天的浪：一件任务一道，做完的垫底，缺人的浮在最上面 ---------- */
  const ORDER = ['done', 'review', 'active', 'open'];
  const SVG = 'http://www.w3.org/2000/svg';
  const shape = (name, attrs) => {
    const node = document.createElementNS(SVG, name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  };
  function tide(count) {
    const W = 120, H = 74, MOST = 24, LIFT = .62;
    const scale = Math.min(1, MOST / count.total);
    const waves = ORDER.flatMap(key => Array(count[key] && Math.max(1, Math.round(count[key] * scale))).fill(key));
    let best = {rows: 1, wide: waves.length, r: 0};
    for (let rows = 1; rows <= Math.min(waves.length, 6); rows++) {
      const wide = Math.ceil((waves.length + rows * (rows - 1) / 2) / rows);
      if (wide < rows) break;
      const r = Math.min(25, W / (2 * wide), H / (1 + LIFT * (rows - 1)));
      if (r > best.r) best = {rows, wide, r};
    }
    const {rows, wide, r} = best, line = Math.max(1.4, r * .09);
    const art = shape('svg', {class: 'tide', viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'xMidYMax meet', 'stroke-width': line.toFixed(1), fill: 'none', 'aria-hidden': 'true'});
    const layers = [];
    let at = 0;
    for (let k = 0; k < rows; k++) {
      const layer = shape('g', {});
      for (let i = 0; i < wide - k && at < waves.length; i++, at++) {
        const x = (W - 2 * wide * r) / 2 + r + 2 * r * i + r * k, y = H - r * LIFT * k;
        const wave = shape('g', {class: `w ${waves[at]}`});
        wave.append(shape('circle', {class: 'b', cx: x, cy: y, r}));
        for (const ring of r > 9 ? [.72, .46, .2] : [.55]) wave.append(shape('circle', {class: 'r', cx: x, cy: y, r: r * ring}));
        wave.append(shape('circle', {class: 'o', cx: x, cy: y, r: r - line / 2, ...(waves[at] === 'open' ? {'stroke-dasharray': `${line * 2.2} ${line * 1.8}`} : {})}));
        layer.append(wave);
      }
      layers.unshift(layer);
    }
    art.append(...layers);
    return art;
  }

  /* ---------- 向接口要数据 ---------- */
  const kept = new Map();
  async function load(view, date, whole) {
    const name = [view, date, whole].join();
    const old = kept.get(name);
    if (old && Date.now() - old.at < 60000) return old.data;
    const want = new URLSearchParams({...query, view, limit: whole ? 100 : 1});
    if (tz) want.set('tz', tz);
    if (date) want.set('date', date);
    const items = new Map();
    let data = null, offset = 0;
    do {
      want.set('offset', offset);
      const response = await fetch(`${box.dataset.api}?${want}`, {headers: {Accept: 'application/json'}});
      const page = await response.json().catch(() => null);
      if (!response.ok || !page?.ok) throw Object.assign(new Error(page?.error?.message || ''), {status: response.status});
      data ||= page.data;
      page.data.items.forEach(task => items.set(task.id, task));
      offset = page.data.next_offset;
    } while (whole && offset != null);
    data = {...data, items: [...items.values()]};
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
  const state = {view: box.dataset.cal, date: valid(box.dataset.date) ? box.dataset.date : ''};
  let today = '', ticket = 0;

  function heading() {
    const {view, date} = state;
    const start = view === 'week' ? plus(date, -weekday(date)) : date, end = plus(start, 6);
    const year = day => el('small', {class: `num${day.slice(0, 4) === today.slice(0, 4) ? ' this-year' : ''}`}, day.slice(0, 4));
    title.replaceChildren(...(
      view === 'month' ? [el('b', {class: 'num'}, String(+date.slice(5, 7))), '月', year(date)]
        : view === 'week' ? [el('b', {class: 'num'}, `${+start.slice(5, 7)}/${+start.slice(8)}`), '–', el('b', {class: 'num'}, `${+end.slice(5, 7)}/${+end.slice(8)}`), year(end)]
          : [el('b', {class: 'num'}, `${+date.slice(5, 7)}/${+date.slice(8)}`), `周${WEEK[weekday(date)]}`, date === today ? el('small', {}, '今天') : year(date)]));
    box.querySelectorAll('[data-step]').forEach(button => button.setAttribute('aria-label', STEP[view][button.dataset.step > 0 ? 1 : 0]));
    box.querySelector('[data-today]').disabled = date === today;
    box.dataset.cal = view;
    box.querySelectorAll('[data-view]').forEach(link => link.dataset.view === view ? link.setAttribute('aria-current', 'true') : link.removeAttribute('aria-current'));
  }
  // 地址、筛选链接和搜索框都跟着走：换个筛选、刷新、发给别人，看到的还是这一段
  function remember(push) {
    const set = href => { const url = new URL(href, location.href); url.searchParams.set('cal', state.view); url.searchParams.set('date', state.date); return url.href; };
    history[push ? 'pushState' : 'replaceState'](history.state, '', set(location.href));
    document.querySelectorAll('.find-head a, .find-tags a').forEach(link => { if (new URL(link.href).searchParams.has('cal')) link.href = set(link.href); });
    box.querySelectorAll('[data-view]').forEach(link => { const url = new URL(set(link.href)); url.searchParams.set('cal', link.dataset.view); link.href = url.href; });
    const form = document.querySelector('.frow');
    for (const name of ['cal', 'date']) {
      const input = form.querySelector(`input[name=${name}]`) || form.appendChild(el('input', {type: 'hidden', name}));
      input.value = state[name === 'cal' ? 'view' : 'date'];
    }
  }

  function nothing(text, next) {
    return el('div', {class: 'cal-none'}, el('b', {}, text),
      next && el('button', {type: 'button', class: 'btn btn-line btn-sm', 'data-pick': next.date}, `下一件在 ${+next.date.slice(5, 7)}/${+next.date.slice(8)}`),
      !next && Object.keys(query).length > 0 && el('a', {class: 'btn btn-line btn-sm', href: `${location.pathname}?cal=${state.view}&date=${state.date}`}, '清除筛选'));
  }

  /* ---------- 月 ---------- */
  const panel = el('section', {class: 'cal-day', 'aria-label': '这一天的任务'});
  let days = [];
  function cell(count) {
    const picked = count.date === state.date, now = count.date === today;
    const all = count.total - count.done;
    const words = ORDER.slice().reverse().filter(key => count[key]).map(key => `${SAY[key]} ${count[key]}`).join('，');
    return el('button', {type: 'button', class: `cal-cell${now ? ' today' : ''}${all && count.overdue === all ? ' late' : ''}`, 'data-pick': count.date, style: `--k:${weekday(count.date)}`,
      'aria-pressed': String(picked), 'aria-current': now ? 'date' : null, tabindex: picked ? 0 : -1,
      'aria-label': `${md(count.date)}，周${WEEK[weekday(count.date)]}${now ? '，今天' : ''}，${count.total ? `${count.total} 件截止，${words}${count.overdue ? `，过期 ${count.overdue}` : ''}` : '没有截止'}`},
    now && el('i', {class: 'cal-sun', style: `--up:${count.total ? count.done / count.total : 0}`}),
    count.total > 0 && tide(count),
    el('span', {class: 'cal-date num'}, String(+count.date.slice(8))),
    count.total > 0 && el('span', {class: 'cal-count num'}, String(count.total), el('i', {}, ' 件')),
    count.overdue > 0 && el('span', {class: 'cal-over'}, `过期 ${count.overdue}`));
  }
  function seat() {   // 宽屏放在旁边，窄屏放在选中那一周的下面
    const grid = body.querySelector('.cal-grid');
    if (!grid) return;
    if (!narrow.matches) { grid.parentElement.after(panel); return; }
    const cells = [...grid.querySelectorAll('.cal-cell')], at = cells.findIndex(one => one.dataset.pick === state.date);
    cells[Math.min(cells.length - 1, at + 6 - weekday(state.date))].after(panel);
  }
  async function showDay() {
    const mark = ++ticket, date = state.date, count = days.find(one => one.date === date);
    const head = el('header', {}, el('h3', {}, md(date), el('small', {}, ` 周${WEEK[weekday(date)]}${date === today ? ' · 今天' : ''}`)), count.total > 0 && el('span', {}, `${count.total} 件截止`));
    if (!count.total) {
      const any = days.some(one => one.total);
      panel.replaceChildren(head, nothing(any ? '这天没有任务截止' : Object.keys(query).length ? '这个月没有符合条件的任务' : '这个月没有任务截止', days.find(one => one.date > date && one.total)));
      return;
    }
    panel.replaceChildren(head);
    panel.setAttribute('aria-busy', 'true');
    try {
      const data = await load('day', date, true);
      if (mark !== ticket) return;
      const rows = byTime(data.items);
      panel.append(...rows);
      rows.forEach((row, i) => feel.play(row, [{opacity: 0, transform: 'translateY(10px)'}, {opacity: 1, transform: 'none'}], {duration: 260, delay: Math.min(i, 5) * 40, easing: feel.C, fill: 'backwards'}));
    } catch (error) {
      if (mark === ticket) panel.append(sorry(error, showDay));
    } finally {
      if (mark === ticket) panel.removeAttribute('aria-busy');
    }
  }
  function pick(date, focus) {
    const cells = [...body.querySelectorAll('.cal-cell')], chosen = cells.find(one => one.dataset.pick === date);
    if (!chosen) { go({date}, {push: true, focus}); return; }
    const before = chosen.getBoundingClientRect().top;
    state.date = date;
    cells.forEach(one => { one.setAttribute('aria-pressed', String(one === chosen)); one.tabIndex = one === chosen ? 0 : -1; });
    if (focus) chosen.focus({preventScroll: true});
    seat();
    showDay();
    const moved = chosen.getBoundingClientRect().top - before;   // 上面的明细收走了，点的那一格留在手指下面
    if (Math.abs(moved) > 1) scrollBy({top: moved, behavior: 'instant'});
    // 明细在选中那一周的下面：露不出来时，把这一周挪到屏幕上方
    if (narrow.matches && panel.getBoundingClientRect().top > innerHeight * .6) scrollBy({top: chosen.getBoundingClientRect().top - 76, behavior: feel.motionOn() ? 'smooth' : 'instant'});
    feel.play(chosen.querySelector('.tide'), [{transform: 'translateY(16%)'}, {transform: 'none'}], {duration: 420, easing: feel.B || feel.A});
    heading();
    remember(false);
  }
  function drawMonth(data) {
    days = data.days;
    const grid = el('div', {class: 'cal-grid', role: 'group', 'aria-label': '用方向键换日期，回车选中'},
      WEEK.map(name => el('span', {class: 'cal-wd', 'aria-hidden': 'true'}, name)),
      el('span', {class: 'cal-gap', style: `grid-column:span ${weekday(days[0].date)}`, hidden: !weekday(days[0].date)}),
      days.map(cell));
    body.replaceChildren(el('div', {class: 'cal-main'}, grid, key));
    seat();
    showDay();
    return grid;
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
    if (error.status === 401) return el('div', {class: 'cal-none'}, el('b', {}, '登录过期了'), el('a', {class: 'btn btn-sm', href: box.dataset.login}, '重新登录'));
    const button = el('button', {type: 'button', class: 'btn btn-line btn-sm'}, '再试一次');
    button.addEventListener('click', event => { event.stopPropagation(); button.closest('.cal-none').remove(); again(); });
    return el('div', {class: 'cal-none', role: 'alert'}, el('b', {}, error.status === 400 && error.message || '没拿到任务，可能是网络断了'), button);
  }

  /* ---------- 换一段 ---------- */
  async function go(next = {}, {push = false, focus = false, from = 0, land = false} = {}) {
    Object.assign(state, next);
    const mark = ++ticket;
    body.setAttribute('aria-busy', 'true');
    let data;
    try { data = await load(state.view, state.date, state.view !== 'month'); } catch (error) {
      if (mark !== ticket) return;
      body.removeAttribute('aria-busy');
      body.replaceChildren(sorry(error, () => go({}, {push, focus, land})));
      if (state.date) heading();
      return;
    }
    if (mark !== ticket) return;   // 连点时只认最后一次
    today = data.today;
    state.date = data.date;
    if (land && state.view === 'month') {   // 翻到别的月：落在今天，或者第一个有事的日子
      state.date = data.days.some(one => one.date === today) ? today : (data.days.find(one => one.total) || data.days[0]).date;
    }
    body.removeAttribute('aria-busy');
    const drawn = {month: drawMonth, week: drawWeek, day: drawDay}[state.view](data);
    heading();
    remember(push);
    if (focus) body.querySelector(`.cal-cell[data-pick="${state.date}"]`)?.focus({preventScroll: true});
    if (feel.motionOn()) {
      drawn.classList.add('enter');
      setTimeout(() => drawn.classList.remove('enter'), 1600);
      if (from) feel.play(drawn, [{opacity: 0, transform: `translateX(${from * 28}px)`}, {opacity: 1, transform: 'none'}], {duration: 280, easing: feel.C});
    }
  }
  function step(way) {
    const {view, date} = state;
    if (!date) return;
    feel.sfx('tap');
    go({date: view === 'month' ? otherMonth(date, way) : plus(date, way * (view === 'week' ? 7 : 1))}, {push: true, from: way, land: true});
  }

  box.addEventListener('click', event => {
    const link = event.target.closest('[data-view]');
    if (link) {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
      event.preventDefault();
      if (link.dataset.view !== state.view) { feel.sfx('tap'); go({view: link.dataset.view}, {push: true}); }
      return;
    }
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.step) step(Number(button.dataset.step));
    else if ('today' in button.dataset) { feel.sfx('tap'); state.view === 'month' && today ? pick(today) : go({date: today}, {push: true}); }
    else if (button.dataset.pick) { feel.sfx('tap'); pick(button.dataset.pick); }
    else if (button.dataset.open) { feel.sfx('tap'); go({view: 'day', date: button.dataset.open}, {push: true}); }
  });
  // 方向键只移动焦点，回车才选中；走出这个月就翻过去
  box.addEventListener('keydown', event => {
    const here = event.target.closest('.cal-cell')?.dataset.pick;
    if (!here || event.altKey || event.ctrlKey || event.metaKey) return;
    const to = {ArrowLeft: () => plus(here, -1), ArrowRight: () => plus(here, 1), ArrowUp: () => plus(here, -7), ArrowDown: () => plus(here, 7),
      Home: () => plus(here, -weekday(here)), End: () => plus(here, 6 - weekday(here)), PageUp: () => otherMonth(here, -1), PageDown: () => otherMonth(here, 1)}[event.key]?.();
    if (!to) return;
    event.preventDefault();
    const target = body.querySelector(`.cal-cell[data-pick="${to}"]`);
    if (!target) { go({date: to}, {push: true, focus: true, from: to < here ? -1 : 1}); return; }
    body.querySelectorAll('.cal-cell').forEach(one => { one.tabIndex = one === target ? 0 : -1; });
    target.focus();
  });
  addEventListener('popstate', () => {
    const now = new URLSearchParams(location.search);
    if (!now.get('cal')) return;
    go({view: STEP[now.get('cal')] ? now.get('cal') : 'month', date: valid(now.get('date')) ? now.get('date') : ''});
  });
  narrow.addEventListener('change', () => state.view === 'month' && seat());
  // 放着一会儿再回来，重新拿一次，免得看着旧的
  document.addEventListener('visibilitychange', () => {
    const last = Math.max(0, ...[...kept.values()].map(one => one.at));
    if (!document.hidden && Date.now() - last > 300000) go();
  });
  go();
})();
