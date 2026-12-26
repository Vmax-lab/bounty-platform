/* 早报：当天一页的筛选、查找和展开，一条的写作进度和收藏，看完一条接着看下一条。
   外部和模型写的文字只用 textContent 放进页面。 */
(() => {
  const {play, toast, motionOn, B} = window.bounty;
  const day = document.querySelector('[data-daily]'), read = document.querySelector('[data-read]');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '', LIST = 'yui-daily-list';
  const rise = (items, most = 14) => [...items].slice(0, most).forEach((el, i) =>
    play(el, [{opacity: 0, transform: 'translateY(10px)'}, {opacity: 1, transform: 'none'}], {duration: 260, delay: i * 18, easing: B, fill: 'backwards'}));
  // 问一次服务器。没连上、看不懂都返回 {lost}，不当成功
  async function ask(url, form) {
    const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 15000);
    try {
      const reply = await fetch(url, {method: form ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store', signal: stop.signal,
        headers: {Accept: 'application/json', ...(form && {'X-CSRF-Token': csrf})}, body: form});
      if (reply.status === 401 || reply.redirected) return {error: '登录过期了，刷新页面重新登录。'};
      const {ok, data, error} = await reply.json();
      return reply.ok && ok === true && data ? {data} : reply.status < 500 && error?.message ? {error: error.message} : {lost: true};
    } catch { return {lost: true}; } finally { clearTimeout(timer); }
  }

  /* ---------- 记下是从哪一串点进来的，详解页底下好接着看 ---------- */
  document.addEventListener('click', event => {
    const link = event.target.closest?.('a[data-item]');
    if (!link) return;
    const scope = link.closest('.dl-front, .dl-hits, .dl-group, .dl-repos, .dl-news, .dl-week, .dl-found');
    const list = [...scope?.querySelectorAll('a[data-item]') || []].map(one => ({id: one.dataset.item, href: one.getAttribute('href'),
      title: one.querySelector('.dl-txt > b, :scope > b').textContent, color: one.style.getPropertyValue('--c')}));
    try { sessionStorage.setItem(LIST, JSON.stringify(list)); } catch { /* 存不了就不显示「接着看」 */ }
  });

  /* ---------- 头条直接展开成详解页的头，返回时再收回去 ---------- */
  const lend = (url, transition) => {
    const id = url?.match(/\/daily\/item\/(\d+)$/)?.[1], lead = id && day?.querySelector(`.lead[data-item="${id}"]`);
    if (!lead || !motionOn()) return;
    lead.style.viewTransitionName = 'stage';
    transition.finished.finally(() => { lead.style.viewTransitionName = ''; });
  };
  addEventListener('pageswap', event => { if (event.viewTransition) lend(event.activation?.entry?.url, event.viewTransition); });
  addEventListener('pagereveal', event => { if (event.viewTransition) lend(window.navigation?.activation?.from?.url, event.viewTransition); });

  if (day) {
    const groups = day.querySelector('[data-groups]'), hits = day.querySelector('[data-hits]'), chips = [...day.querySelectorAll('.dl-pick .chip')];
    const ink = day.querySelector('[data-ink]'), field = day.querySelector('.dl-pick input'), section = day.querySelector('.dl-papers');
    const homes = new Map([...groups?.querySelectorAll('li') || []].map(li => [li, li.parentElement]));
    let topic = '', words = '';

    // 筛或找的时候，把对得上的几行按推荐顺序排成一列；不筛了再放回各自的方向里
    function draw(move) {
      const on = Boolean(topic || words), rows = [...homes.keys()];
      rows.forEach(li => homes.get(li).append(li));
      const found = on ? rows.filter(li => (!topic || li.dataset.reach.split(' ').includes(topic)) && (!words || li.textContent.toLowerCase().includes(words)))
        .sort((a, b) => a.dataset.at - b.dataset.at) : [];
      hits.lastElementChild.append(...found);
      hits.firstElementChild.textContent = on ? (found.length ? `${found.length} 篇，相关的在前` : '没有对得上的，换个词或者换个方向') : '';
      hits.hidden = !on;
      groups.hidden = on;
      chips.forEach(chip => chip.setAttribute('aria-pressed', String(chip.dataset.topic === topic)));
      ink?.classList.toggle('one', Boolean(topic) && topic !== 'hot');
      for (const part of ink?.children || []) part.classList.toggle('on', part.dataset.topic === topic);
      if (move) rise(on ? found : groups.children);
      const url = new URL(location);
      topic ? url.searchParams.set('topic', topic) : url.searchParams.delete('topic');
      history.replaceState(history.state, '', url);
    }
    // 筛选条吸在顶上的时候，换了条件要回到第一行
    function settle() {
      const top = section.getBoundingClientRect().top;
      if (top < 0) section.scrollIntoView();
    }
    function pick(key) {
      topic = key === topic ? '' : key;
      draw(true);
      settle();
      const chip = chips.find(one => one.dataset.topic === topic), bar = chip.parentElement;
      bar.scrollTo({left: chip.offsetLeft - bar.offsetLeft - (bar.clientWidth - chip.offsetWidth) / 2, behavior: motionOn() ? 'smooth' : 'auto'});
    }
    if (field) {
      chips.forEach(chip => chip.addEventListener('click', () => pick(chip.dataset.topic)));
      ink?.addEventListener('click', event => {
        const key = event.target.dataset.topic;
        if (!key || !chips.some(chip => chip.dataset.topic === key)) return;
        pick(key);
        if (topic) section.scrollIntoView({behavior: motionOn() ? 'smooth' : 'auto'});
      });
      field.addEventListener('input', () => { words = field.value.trim().toLowerCase(); draw(false); settle(); });
      const asked = new URLSearchParams(location.search).get('topic');
      if (asked && chips.some(chip => chip.dataset.topic === asked)) { topic = asked; draw(false); }
    }
    for (const more of day.querySelectorAll('.dl-more')) more.addEventListener('click', () => {
      const list = more.previousElementSibling, open = !list.classList.contains('open'), before = [...list.children].filter(li => li.offsetParent);
      const edge = more.getBoundingClientRect().top;
      list.classList.toggle('open', open);
      more.setAttribute('aria-expanded', String(open));
      if (open) rise([...list.children].filter(li => !before.includes(li)));
      else scrollBy(0, more.getBoundingClientRect().top - edge);   // 收起后按钮还在手指底下
    });

    // 还在写的时候隔一会儿问一次。多写好了就给个按钮，不在人读着的时候换页面
    if (day.dataset.state !== 'published') {
      const was = day.dataset.state + day.dataset.done;
      const timer = setInterval(async () => {
        if (document.hidden) return;
        const {data} = await ask(location.pathname + '?format=json');
        if (!data || data.issue.state + data.issue.completed === was) return;
        clearInterval(timer);
        const fresh = document.createElement('button');
        fresh.type = 'button';
        fresh.className = 'btn dl-fresh';
        fresh.textContent = '又写好了一些，点一下更新';
        fresh.addEventListener('click', () => location.reload());
        day.prepend(fresh);
        play(fresh, [{opacity: 0, transform: 'translateY(-14px)'}, {opacity: 1, transform: 'none'}], {duration: 320, easing: B});
      }, 60000);
    }
  }

  if (read) {
    const url = `/daily/item/${read.dataset.read}`, making = () => read.querySelector('[data-making]');
    const figures = () => {   // 正文里的数字加重，扫一眼就能看到
      for (const p of read.querySelectorAll('[data-figures]')) {
        const parts = p.textContent.split(/((?:[+\-−±]?\d[\d,.]*\d|\d)(?:\s?(?:%|‰|倍|万|亿|dB|FPS|fps|Hz|ms|GB|MB|mm|cm))?)/);
        p.removeAttribute('data-figures');
        p.replaceChildren(...parts.map((text, i) => { if (i % 2 === 0) return text; const b = document.createElement('b'); b.textContent = text; return b; }));
      }
    };
    figures();

    /* ---------- 写作进度 ---------- */
    const STILL = ['queued', 'fetching', 'writing'];
    let timer = 0;
    const fail = (text, again) => {
      const box = making();
      if (!box) return;
      box.querySelector('[data-err]').textContent = text;
      box.querySelector('[data-look]').hidden = !again;
      for (const el of box.querySelectorAll('.dl-type')) el.hidden = Boolean(text);   // 不知道写到哪了，就不再装作在动
    };
    // 状态变了就把服务器画好的这一块换上来，页面别处不动
    async function swap() {
      try {
        const reply = await fetch(location.href, {credentials: 'same-origin', cache: 'no-store'});
        const next = reply.ok && new DOMParser().parseFromString(await reply.text(), 'text/html').querySelector('[data-body]');
        if (!next) throw 0;
        const old = read.querySelector('[data-body]');
        old.replaceWith(next);
        figures();
        rise(next.children);
        wire();
      } catch { fail('没连上，不知道写到哪了。', true); }
    }
    async function look() {
      clearTimeout(timer);
      const {data, error} = await ask(`${url}/status`);
      if (!data?.entry) return fail(error || '没连上，不知道写到哪了。', true);
      const state = data.entry.detail_state;
      if (state !== read.querySelector('[data-body]').dataset.state) return swap();
      fail('', false);   // 问到了，前面那句没连上就不算数了
      if (STILL.includes(state)) wait();
    }
    function wait() {
      clearTimeout(timer);
      if (!document.hidden) timer = setTimeout(look, 5000);
    }
    document.addEventListener('visibilitychange', () => { if (!document.hidden && STILL.includes(read.querySelector('[data-body]').dataset.state)) look(); });
    async function start(form) {
      const button = form.querySelector('button');
      if (button.getAttribute('aria-busy') === 'true') return;
      button.setAttribute('aria-busy', 'true');
      const {data, error} = await ask(form.getAttribute('action'), new FormData(form));
      button.removeAttribute('aria-busy');
      if (data?.entry) return swap();
      fail(error || '没连上，不知道排上队没有。', !error);
    }
    function wire() {
      const box = making();
      if (!box) return;
      const form = box.querySelector('[data-ask]');
      form.addEventListener('submit', event => { event.preventDefault(); start(form); });
      box.querySelector('[data-look]').addEventListener('click', look);
      if (STILL.includes(box.dataset.state)) wait();
    }
    wire();
    if (making()?.dataset.state === 'idle') start(making().querySelector('[data-ask]'));   // 点开就是想看，直接排上

    /* ---------- 收藏 ---------- */
    const keep = read.querySelector('[data-save]');
    keep.addEventListener('submit', async event => {
      event.preventDefault();
      const button = keep.querySelector('button');
      if (button.getAttribute('aria-busy') === 'true') return;
      button.setAttribute('aria-busy', 'true');
      const {data, error} = await ask(keep.getAttribute('action'), new FormData(keep));
      button.removeAttribute('aria-busy');
      if (typeof data?.saved !== 'boolean') return void toast(`<span>${error ? '没存成，刷新页面再试' : '没连上，不知道收藏上没有，再点一次'}</span>`, 'daily');
      keep.elements.saved.value = data.saved ? 0 : 1;
      button.setAttribute('aria-pressed', String(data.saved));
      button.querySelector('span').textContent = data.saved ? '收藏了' : '收藏';
      if (data.saved) play(button.querySelector('svg'), [{transform: 'translateY(-7px) scale(1.25)'}, {transform: 'none'}], {duration: 420, easing: 'cubic-bezier(.34,1.56,.64,1)'});
    });

    /* ---------- 接着看 ---------- */
    try {
      const list = JSON.parse(sessionStorage.getItem(LIST)) || [], next = list[list.findIndex(one => one.id === read.dataset.read) + 1];
      if (next && list.some(one => one.id === read.dataset.read) && /^\/daily\/item\/\d+$/.test(next.href)) {
        const nav = read.querySelector('[data-next]'), link = nav.querySelector('a');
        link.href = next.href;
        link.querySelector('b').textContent = next.title;
        link.style.setProperty('--next', next.color);
        nav.hidden = false;
      }
    } catch { /* 没有清单就不显示 */ }
  }
})();
