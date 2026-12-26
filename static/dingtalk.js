/* 钉钉提醒：填一个手机号，轮到自己处理时钉钉群里 @ 得到。
   号码只在输入框里待到存好为止：不进网址，不存在浏览器里，菜单一关、页面一离开就清掉。
   没收到看得懂的答复就不算成功，去读一遍现在存着的，照实说。 */
(() => {
  const root = document.querySelector('[data-dingtalk]');
  if (!root) return;
  const {play, sfx, toast, motionOn, B} = window.bounty;
  const menu = root.closest('details'), row = root.querySelector('.dt-row'), panel = root.querySelector('.dt-panel');
  const form = root.querySelector('form'), field = form.querySelector('input'), save = form.querySelector('button');
  const part = name => root.querySelector('.dt-' + name), act = name => root.querySelector(`[data-do="${name}"]`);
  const hint = document.querySelector('[data-dingtalk-hint]'), SEEN = 'yui-dingtalk-hint';
  const MALFORMED = '号码不对：6–15 位数字，前面可以带 +。';
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

  let now = null;         // {available, masked}，或者读不到时的 {trouble}；false 是这个站没有这项
  let extra = {};         // 这一次操作留下的话：刚存好、刚删掉、正在换、出错
  let busy = '', asking = null;

  /* ---------- 问和存 ---------- */
  async function ask(body) {
    const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 15000);
    try {
      const reply = await fetch(root.dataset.dingtalk, {
        method: body ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store', signal: stop.signal, keepalive: Boolean(body),
        headers: {Accept: 'application/json', ...(body && {'Content-Type': 'application/json', 'X-CSRF-Token': csrf})},
        body: body && JSON.stringify(body),
      });
      if (reply.status === 401 || reply.redirected) return {code: 'expired'};
      if (reply.status === 404) return {code: 'missing'};
      const {ok, data, error} = await reply.json();
      if (reply.ok && ok === true && typeof data.available === 'boolean' && (data.masked === null || typeof data.masked === 'string')) return {data};
      if (ok === false && (reply.status < 500 || error.code === 'temporarily_unavailable')) return {code: error.code, message: error.message};
    } catch { /* 断网、超时、看不懂 */ } finally { clearTimeout(timer); }
    return {code: 'lost'};
  }
  function load() {
    return asking ||= ask().then(({data, code}) => {
      asking = null;
      if (busy) return;   // 正在存或删，以那边的答复为准
      now = data || (code !== 'missing' && {trouble: code});
      extra = {};
      draw();
      offer();
    });
  }
  const tail = text => text?.slice(-4);
  async function send(mobile) {
    if (busy) return;
    busy = mobile ? 'save' : 'drop';
    extra = {editing: extra.editing};
    draw();
    const had = now, reply = await ask({mobile});
    let data = reply.data, code = reply.code;
    if (code === 'lost') {   // 可能存上了，只是答复没回来
      data = (await ask()).data;
      if (!data) had.unsure = true;   // 手里这份可能已经旧了，下次不能拿它比
      else if (mobile ? tail(data.masked) !== tail(mobile) : data.masked) code = 'unsaved';
      else if (mobile && (had.unsure || tail(had.masked) === tail(mobile))) code = 'unclear';   // 原来的尾号也是这四位，看不出换没换
      if (data && code !== 'lost') {
        now = data;
        data = null;
        extra.editing = Boolean(mobile);   // 输入框留着，改完或直接再存
      }
    }
    if (data) {
      if (!mobile && had.masked) await play(part('line'), [{transform: 'none', opacity: 1}, {transform: 'translateX(28px)', opacity: 0}], {duration: 240, easing: 'ease-in', fill: 'forwards'})?.finished.catch(() => {});
      now = data;
      extra = {done: busy};
      field.value = '';
      seen();
    } else if (code === 'not_enabled') {
      now = {available: false, masked: had.masked || null};
      extra = {off: true};
      field.value = '';
    } else {
      extra = {...extra, error: trouble(code, reply.message), acts: {http_error: {reload: '刷新页面'}, expired: {reload: '重新登录'}, lost: {again: '再看一眼'}}[code]};
    }
    const what = busy, away = !menu.open;
    busy = '';
    draw();
    if (away) {
      const [good, unknown] = what === 'save' ? ['存好了', '存上没有'] : ['删掉了', '删掉没有'];
      toast(`<span>${data ? `钉钉手机号${good}` : code === 'lost' || code === 'unclear' ? `不确定钉钉手机号${unknown}，打开头像看看` : '钉钉手机号没处理好，打开头像看看'}</span>`, 'dingtalk');
    }
    else if (data) celebrate(what);
    else if (code === 'invalid_action') wrong();
  }
  function trouble(code, message) {
    const [word, did] = busy === 'save' ? ['存', '存上'] : ['删', '删掉'];
    return {
      invalid_action: MALFORMED,
      http_error: '页面开太久了，刷新一下再来。',
      expired: '登录过期了，重新登录再来。',
      temporarily_unavailable: `暂时${word}不了，过一会儿再试。`,
      unsaved: `刚才没连上，还没${did}，再试一次。`,
      lost: `没连上，不知道${did}没有。连上网再看一眼。`,
      unclear: '刚才没连上，光看尾号分不清存上没有，请再存一次。',
    }[code] || message || `没${did}，过一会儿再试。`;
  }

  /* ---------- 画 ---------- */
  function look() {
    const {available, masked, trouble: bad} = now, {done, editing, off} = extra;
    if (bad === 'expired') return {now: '要重新登录', say: '登录过期了，重新登录再看。', acts: {reload: '重新登录'}};
    if (bad === 'lost') return {now: '读不到', say: '没连上，读不到你的钉钉提醒。', acts: {again: '再试一次'}};
    if (bad) return {now: '读不到', say: '暂时读不到你的钉钉提醒。可以再试一次，或者删掉重填。', acts: {again: '再试一次', drop: '删掉重填'}};
    if (done === 'drop') return {now: available ? '没填' : '没启用', line: '号码删掉了', gone: true, form: available, say: available ? '群里不会再 @ 你，消息照样有。想要时再填。' : '钉钉提醒没有启用，也没有留着你的号码。'};
    if (off && !masked) return {now: '没启用', say: '钉钉提醒还没有启用，号码没有存。'};
    if (!available) return {now: '没启用', line: masked, say: '钉钉提醒没有启用，群里不会 @ 你。留着的号码可以删掉。', acts: {drop: '删掉'}};
    if (!masked) return {now: '没填', form: true, say: '填一次，STARGATE 和 Mission 都会 @ 你\n号码别人看不到，随时能删。'};
    if (editing) return {now: masked, line: masked, form: true, say: '存上新的，旧的就不留了。', acts: {cancel: '不换了'}};
    return {now: masked, line: masked, say: `${done ? '存好了。' : ''}轮到你时群里会 @ 你。\n号码别人看不到，随时能删。`, acts: {change: '换号码', drop: '删掉'}};
  }
  // 换掉 el 的样子，后面的几行从原来的位置滑过去
  function slide(el, change) {
    const rest = [];
    for (let next = el.nextElementSibling; next; next = next.nextElementSibling) rest.push(next);
    const from = rest.map(one => one.getBoundingClientRect().top);
    change();
    rest.forEach((one, i) => {
      const gap = from[i] - one.getBoundingClientRect().top;
      if (Math.abs(gap) > 1) play(one, [{transform: `translateY(${gap}px)`}, {transform: 'none'}], {duration: 320});
    });
  }
  const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };   // 没变就不动，读屏不会重复念
  function draw() {
    slide(root, () => {
      const view = now && look();
      root.hidden = !view || (!now.trouble && !now.available && !now.masked && !extra.done && !extra.off);
      if (root.hidden) return;
      part('line').getAnimations().forEach(one => one.cancel());
      put(part('now'), view.now);
      put(part('line').lastElementChild, view.line || '');
      part('line').hidden = !view.line;
      part('line').classList.toggle('gone', Boolean(view.gone));
      put(part('say'), view.say);
      form.hidden = !view.form;
      field.readOnly = Boolean(busy);
      save.setAttribute('aria-busy', String(busy === 'save'));
      save.textContent = busy === 'save' ? '保存中…' : '保存';
      put(part('err'), extra.error || '');
      const labels = {...view.acts, ...extra.acts};
      for (const one of part('acts').children) {
        const name = one.dataset.do;
        one.hidden = !labels[name];
        one.textContent = busy === 'drop' && name === 'drop' ? '删除中…' : labels[name] || '';
        one.disabled = Boolean(busy);
      }
    });
    show();
  }
  const show = () => { if (!panel.hidden) panel.scrollIntoView({block: 'nearest', behavior: motionOn() ? 'smooth' : 'auto'}); };   // 菜单放不下时露出整块
  function celebrate(what) {
    row.focus({preventScroll: true});   // 刚按的按钮已经收起来了
    play(part('line'), [{transform: 'translateY(8px)', opacity: 0}, {transform: 'none', opacity: 1}], {duration: 360, easing: B});
    if (what !== 'save') return;
    part('at').classList.remove('ring'); void root.offsetWidth; part('at').classList.add('ring');
    sfx('ping');
  }
  function wrong() {
    field.classList.remove('field-error'); void field.offsetWidth; field.classList.add('field-error');
    field.focus({preventScroll: true});
  }
  function fold(open) {
    slide(root, () => {
      panel.hidden = !open;
      row.setAttribute('aria-expanded', String(open));
    });
    show();
    if (open) play(panel, [{opacity: 0, transform: 'translateY(-8px)'}, {opacity: 1, transform: 'none'}], {duration: 260, delay: 40, fill: 'backwards'});
  }

  /* ---------- 操作 ---------- */
  row.addEventListener('click', () => fold(panel.hidden));
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (busy) return;
    const mobile = field.value.normalize('NFKC').replace(/[\s()-]/g, '');
    if (/^\+?\d{6,15}$/.test(mobile)) return void send(mobile);
    extra = {...extra, error: mobile ? MALFORMED : '先填上手机号。'};
    draw();
    wrong();
  });
  field.addEventListener('input', () => { if (extra.error && !busy) { extra.error = ''; draw(); } });
  act('reload').addEventListener('click', () => location.reload());
  act('again').addEventListener('click', load);
  act('drop').addEventListener('click', () => send(null));
  act('change').addEventListener('click', () => { extra = {editing: true}; draw(); field.focus({preventScroll: true}); });
  act('cancel').addEventListener('click', () => { extra = {}; field.value = ''; draw(); row.focus({preventScroll: true}); });

  // 手指或键盘刚碰到头像就去问，菜单拉开时这一行已经在了
  const early = () => { if (now === null || now.trouble) load(); };
  for (const type of ['pointerenter', 'pointerdown', 'focus']) menu.querySelector('summary').addEventListener(type, early);
  menu.addEventListener('toggle', () => {
    if (menu.open) return void early();
    field.value = '';
    setTimeout(() => {   // 等菜单收完再复原，免得它一边收一边跳
      if (menu.open) return;
      if (!busy) { extra = {}; draw(); }
      panel.hidden = true;
      row.setAttribute('aria-expanded', 'false');
    }, 240);
  });
  addEventListener('pagehide', () => { field.value = ''; });
  addEventListener('pageshow', event => { if (event.persisted) { now = null; draw(); } });

  /* ---------- 「我的」页面上的一次性提示 ---------- */
  const told = () => { try { return Boolean(localStorage.getItem(SEEN)); } catch { return false; } };
  function seen() {
    try { localStorage.setItem(SEEN, 'off'); } catch { /* 存不了就下次再提示 */ }
    if (hint && !hint.hidden) slide(hint, () => { hint.hidden = true; });
  }
  function offer() {
    if (now?.masked) return void seen();
    if (!hint?.hidden || !now?.available || told()) return;
    slide(hint, () => { hint.hidden = false; });
    play(hint, [{opacity: 0, transform: 'translateY(-10px)'}, {opacity: 1, transform: 'none'}], {duration: 420, fill: 'backwards'});
  }
  if (hint) {
    if (!told()) load();
    const [fill, shut] = hint.querySelectorAll('button');
    const reach = () => {   // 刚打开的菜单要画出来以后，里面才滚得动、接得住焦点
      if (!row.checkVisibility()) return void (menu.open && requestAnimationFrame(reach));
      fold(true);
      field.focus({preventScroll: true});
    };
    shut.addEventListener('click', seen);
    fill.addEventListener('click', event => {
      event.stopPropagation();   // 别让「点了菜单外面」把刚打开的菜单关掉
      menu.open = true;
      reach();
      seen();
    });
  }
})();
