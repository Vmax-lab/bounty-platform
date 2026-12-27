/* 早报：一条的精读进度和收藏、看完接着看下一条，还在写的时候隔一会儿问一次。
   外部和模型写的文字只用 textContent 放进页面。 */
(() => {
  const {play, toast, motionOn, B} = window.bounty;
  const day = document.querySelector('[data-daily]'), read = document.querySelector('[data-read]');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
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

  /* ---------- 点开的那块面直接展开成详情页的头，返回时再收回去 ---------- */
  const lend = (url, transition) => {
    const id = url?.match(/\/daily\/item\/(\d+)$/)?.[1], plane = id && day?.querySelector(`.dl-plane[data-item="${id}"]`);
    if (!plane || !motionOn()) return;
    plane.style.viewTransitionName = 'stage';
    transition.finished.finally(() => { plane.style.viewTransitionName = ''; });
  };
  addEventListener('pageswap', event => { if (event.viewTransition) lend(event.activation?.entry?.url, event.viewTransition); });
  addEventListener('pagereveal', event => { if (event.viewTransition) lend(window.navigation?.activation?.from?.url, event.viewTransition); });

  // 还在写的时候隔一会儿问一次。多写好了就给个按钮，不在人读着的时候换页面
  if (day && day.dataset.state !== 'published') {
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
  if (!read) return;

  const url = `/daily/item/${read.dataset.read}`, making = () => read.querySelector('[data-making]'), body = () => read.querySelector('[data-body]');
  window.dailyPlot?.show(read);

  /* ---------- 精读：点了才写，写的时候每五秒看一次 ---------- */
  const STILL = ['queued', 'fetching', 'writing'];
  let timer = 0;
  const fail = (text, again) => {
    const box = making();
    if (!box) return;
    box.querySelector('[data-err]').textContent = text;
    box.querySelector('[data-look]').hidden = !again;
    for (const el of box.querySelectorAll('.dl-ripple')) el.hidden = Boolean(text);   // 不知道写到哪了，就不再装作在动
  };
  // 精读正文和页首入口取自同一次响应，保留读者在简读里的操作。
  async function swap() {
    try {
      const reply = await fetch(location.href, {credentials: 'same-origin', cache: 'no-store'});
      if (!reply.ok) throw 0;
      const page = new DOMParser().parseFromString(await reply.text(), 'text/html');
      const next = page.querySelector('[data-body]');
      if (!next) throw 0;
      body().replaceWith(next);
      const jump = page.querySelector('.dl-jump');
      read.querySelector('.dl-jump')?.remove();
      if (jump) read.querySelector('.dl-src').append(jump);
      window.dailyPlot?.show(next);
      [...next.children].slice(0, 6).forEach((el, i) => play(el, [{opacity: 0, transform: 'translateY(12px)'}, {opacity: 1, transform: 'none'}], {duration: 300, delay: i * 40, easing: B, fill: 'backwards'}));
      wire();
    } catch { fail('没连上，不知道写到哪了。', true); }
  }
  async function look() {
    clearTimeout(timer);
    const {data, error} = await ask(`${url}/status`);
    if (!data?.entry) return fail(error || '没连上，不知道写到哪了。', true);
    const state = data.entry.detail_state, was = body().dataset.state;
    // 排队、读原文、写稿看起来是一回事，中间换步不用重画
    if (state !== was && !(STILL.includes(state) && STILL.includes(was))) return swap();
    fail('', false);   // 问到了，前面那句没连上就不算数了
    if (STILL.includes(state)) wait();
  }
  function wait() {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(look, 5000);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && STILL.includes(body().dataset.state)) look(); });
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
    form?.addEventListener('submit', event => { event.preventDefault(); start(form); });
    box.querySelector('[data-look]').addEventListener('click', look);
    if (STILL.includes(box.dataset.state)) wait();
  }
  wire();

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

  /* ---------- 这一期一共几条、看到第几条，看完接着看下一条 ---------- */
  const COLORS = {三维重建: '#2866B1', 高斯泼溅: '#00AEE0', '3DGS': '#00AEE0', 数字人与服装: '#F39800', 数字人: '#F39800', 服装: '#F39800', 具身智能: '#00A27A', 机器人操作: '#F2B700', VLA: '#E54465', 世界模型: '#1B1D2A'};
  const paint = tags => COLORS[(tags || []).find(tag => Object.hasOwn(COLORS, tag))] || '#A9AEBC';
  ask(`/daily/${read.dataset.day}?format=json`).then(({data}) => {
    if (!Array.isArray(data?.entries)) return;
    const list = ['paper', 'github', 'news'].flatMap(kind => data.entries.filter(one => one.kind === kind)), at = list.findIndex(one => String(one.id) === read.dataset.read);
    if (at < 0) return;
    const where = read.querySelector('[data-where]'), words = document.createElement('b');
    words.textContent = `${at + 1} / ${list.length}`;
    where.append(...list.slice(0, 24).map((one, i) => { const dot = document.createElement('i'); dot.className = i === at ? 'on' : i < at ? 'gone' : ''; return dot; }), words);
    const next = list[at + 1], nav = read.querySelector('[data-next]'), link = nav.querySelector('a'), color = next ? paint(next.tags) : '#1B1D2A';
    link.href = next ? `/daily/item/${Number(next.id)}` : `/daily/${read.dataset.day}`;
    link.querySelector('small').textContent = next ? `下一条，${at + 2} / ${list.length}` : '这一期看完了';
    link.querySelector('b').textContent = next ? next.title : '回到这一期';
    link.style.setProperty('--c', color);
    link.style.setProperty('--on', ['#2866B1', '#1B1D2A'].includes(color) ? '#fff' : '#1B1D2A');
    nav.hidden = false;
  });
})();
