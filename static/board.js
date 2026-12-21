/* 页面级交互：任务卡的「不感兴趣」、找任务的筛选、发布页的实时预览。手感工具来自 ui.js 的 window.bounty。 */
(() => {
  const feel = window.bounty || {play() { return null; }, sfx() {}, toast() {}, motionOn: () => false, A: 'ease', B: 'ease', C: 'ease', D: 'ease'};

  const calm = () => !feel.motionOn();

  /* ---------- 入场：滚进画面时才发牌、起浪、升太阳；没进画面的先藏着 ---------- */
  const watcher = 'IntersectionObserver' in window && new IntersectionObserver(entries => entries.forEach(entry => {
    if (!entry.isIntersecting) return;
    watcher.unobserve(entry.target);
    enter(entry.target);
  }), {rootMargin: '0px 0px -6% 0px'});
  function enter(el) {
    el.style.visibility = '';
    if (calm()) return;
    el.classList.add('enter');
    // 播完就摘掉，免得和悬停、按下的动作抢
    setTimeout(() => el.classList.remove('enter'), 2200);
  }
  const welcome = scope => scope.querySelectorAll('[data-enter]').forEach(el => {
    if (calm() || !watcher) return;
    el.style.visibility = 'hidden';
    watcher.observe(el);
  });
  welcome(document);
  // 从项目预览直达某个大任务，打开对应分组。
  function showFamily() {
    const target = document.querySelector('.project-page .family:target');
    if (target) target.open = true;
  }
  showFamily();
  addEventListener('hashchange', showFamily);
  document.querySelectorAll('.p-tabs [aria-current]').forEach(link => {
    const bar = link.parentElement;
    if (bar.scrollWidth > bar.clientWidth) bar.scrollLeft = link.offsetLeft - bar.offsetLeft - 10;
  });
  const handCount = document.querySelector('[data-hand-count]');
  if (handCount) feel.countTo?.(handCount, Number(handCount.textContent), {from: 0, duration: 420});

  /* ---------- 海报跟着鼠标走：离得近的图形让得多 ---------- */
  if (matchMedia('(hover:hover) and (pointer:fine)').matches) {
    document.addEventListener('pointermove', event => {
      const card = event.target.closest?.('.need-card, .one .band');
      if (!card || calm()) return;
      const box = card.getBoundingClientRect();
      card.style.setProperty('--mx', ((event.clientX - box.left) / box.width * 2 - 1).toFixed(2));
      card.style.setProperty('--my', ((event.clientY - box.top) / box.height * 2 - 1).toFixed(2));
    }, {passive: true});
  }

  /* ---------- 点开一张海报，它直接展开成任务页的大图；返回时再收回去 ---------- */
  const taskPath = url => { try { return new URL(url).pathname.match(/^\/tasks\/\d+$/)?.[0]; } catch { return null; } };
  const posterOf = path => path && document.querySelector(`.need-card:has(> a[href="${path}"]) .need-art, a.proj[href="${path}"]`);
  const lend = (path, transition) => {   // 只在换页那一下借用名字，换完就还
    const art = document.querySelector('.band') ? null : posterOf(path);
    if (!art) return;
    const medal = art.parentElement.querySelector(':scope > .need-medal');   // 海报铺开，勋章飞过去
    art.style.viewTransitionName = 'stage';
    if (medal) medal.style.viewTransitionName = 'prize';
    transition.finished.finally(() => [art, medal].forEach(el => el && (el.style.viewTransitionName = '')));
  };
  addEventListener('pageswap', event => {
    if (!event.viewTransition) return;
    if (calm()) { event.viewTransition.skipTransition(); return; }
    lend(taskPath(event.activation?.entry?.url), event.viewTransition);
  });
  addEventListener('pagereveal', event => {
    if (!event.viewTransition) return;
    if (calm()) { event.viewTransition.skipTransition(); return; }
    lend(taskPath(window.navigation?.activation?.from?.url), event.viewTransition);
  });

  /* ---------- 找任务：选了就找 ---------- */
  document.querySelectorAll('select[data-go]').forEach(select => select.addEventListener('change', () => select.form.requestSubmit()));

  /* ---------- 不感兴趣：卡片甩出去，记下来，以后少推这类 ---------- */
  document.addEventListener('submit', async event => {
    const form = event.target.closest('.need-x');
    if (!form) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    const card = form.closest('.need-card, .branch-line');
    feel.sfx('tap');
    const away = feel.play(card, [{transform: 'none', opacity: 1}, {transform: 'translate(30px,-10px) rotate(8deg) scale(.9)', opacity: 0}], {duration: 240, easing: feel.D, fill: 'forwards'});
    try {
      const response = await fetch(form.action, {method: 'POST', body: new FormData(form), headers: {Accept: 'application/json'}});
      if (!response.ok) throw new Error();
    } catch {
      away?.cancel();
      feel.toast('<span>没记下，稍后再试</span>');
      return;
    }
    await away?.finished;
    card.remove();
    deal(location.href);
  }, true);

  /* ---------- 缺人手：换筛选、改方向、拿掉一张之后，只把这一排重新发一次牌 ---------- */
  let hand = 0;
  async function deal(url) {
    const grid = document.querySelector('[data-need]');
    if (!grid) { location.assign(url); return; }
    const ticket = ++hand;
    const fetched = fetch(url, {headers: {Accept: 'text/html'}}).then(r => r.ok ? r.text() : Promise.reject());
    const opened = [...grid.querySelectorAll('.family[open]')].map(el => el.id);
    const old = [...grid.children];
    const leave = Promise.all(old.map((card, i) => feel.play(card, [{transform: 'none', opacity: 1}, {transform: 'translateY(14px) scale(.96)', opacity: 0}], {duration: 150, delay: Math.min(i, 5) * 25, easing: feel.D, fill: 'forwards'})?.finished));
    let page;
    try { page = new DOMParser().parseFromString(await fetched, 'text/html'); } catch {
      old.forEach(card => card.getAnimations().forEach(a => a.cancel()));
      feel.toast('<span>没拿到新的任务，稍后再试</span>');
      return;
    }
    await leave;
    if (ticket !== hand) return;   // 连点时只认最后一次
    const fresh = page.querySelector('[data-need]');
    const bar = page.querySelector('.seg2');
    if (!fresh) { location.assign(url); return; }
    grid.replaceChildren(...fresh.children);
    if (url === location.href) {
      grid.querySelectorAll('.family').forEach(el => { if (opened.includes(el.id)) el.open = true; });
    }
    document.querySelector('.seg2').replaceChildren(...bar.children);
    history.replaceState(history.state, '', url);
    welcome(grid);
  }
  document.querySelector('.seg2')?.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || !document.querySelector('[data-need]')) return;
    event.preventDefault();
    feel.sfx('tap');
    deal(link.href);
  });

  /* ---------- 方向格：颜色从按下的地方铺开，停手 0.4 秒后保存并重新发牌 ---------- */
  const dirs = document.querySelector('[data-dirs]');
  if (dirs) {
    const boxes = [...dirs.querySelectorAll('input[name=tags]')];
    const chosen = () => boxes.filter(box => box.checked).map(box => box.value);
    const clear = dirs.querySelector('[data-dirs-clear]');
    const limit = Number(dirs.dataset.max);
    let timer = null;
    dirs.querySelector('[data-dirs-save]').hidden = true;   // 有脚本时随点随存
    const more = dirs.querySelector('[data-dirs-more]');
    if (more) {
      more.hidden = false;
      more.addEventListener('click', () => {
        dirs.classList.add('more');
        dirs.querySelectorAll('.dir-extra').forEach((tile, i) => feel.play(tile, [{opacity: 0, transform: 'translateY(16px) scale(.94)'}, {opacity: 1, transform: 'none'}], {duration: 340, delay: i * 35, easing: feel.B, fill: 'backwards'}));
      });
    }
    const spot = (tile, x, y) => { tile.style.setProperty('--x', x); tile.style.setProperty('--y', y); };
    dirs.addEventListener('pointerdown', event => {
      const tile = event.target.closest('.dir');
      if (!tile) return;
      const box = tile.getBoundingClientRect();
      spot(tile, `${event.clientX - box.left}px`, `${event.clientY - box.top}px`);
    });
    const changed = () => {
      clear.hidden = !chosen().length;
      clearTimeout(timer);
      timer = setTimeout(save, 420);
    };
    dirs.addEventListener('change', event => {
      const box = event.target;
      const tile = box.closest('.dir');
      if (!tile) return;
      if (box.checked && chosen().length > limit) {
        box.checked = false;
        feel.play(tile, [{transform: 'translateX(-5px)'}, {transform: 'translateX(4px)'}, {transform: 'translateX(-2px)'}, {transform: 'none'}], {duration: 260});
        feel.toast(`<span>最多选 ${limit} 个方向，先取消一个</span>`);
        return;
      }
      if (box.checked && !calm()) {
        const art = tile.querySelector('.dir-art');
        art.classList.remove('anim');
        void art.getBoundingClientRect();
        art.classList.add('anim');
        feel.play(tile, [{transform: 'scale(.95)'}, {transform: 'scale(1.05)', offset: .45}, {transform: 'none'}], {duration: 380, easing: feel.C});
      }
      feel.sfx(box.checked ? 'tick' : 'tap', {pitch: 1 + chosen().length * 0.12});   // 连着选，音一个比一个高
      changed();
    });
    async function save() {
      const body = new URLSearchParams({csrf: dirs.querySelector('[name=csrf]').value});
      chosen().forEach(tag => body.append('tags', tag));
      try {
        const response = await fetch(dirs.action, {method: 'POST', body, headers: {Accept: 'application/json'}});
        if (!response.ok) throw new Error((await response.json()).error);
      } catch (error) {
        feel.toast(`<span>${escape(error.message || '没保存上，稍后再试')}</span>`);
        return;
      }
      deal(location.href);
    }
    clear.addEventListener('click', () => { boxes.forEach(box => { box.checked = false; }); feel.sfx('tap'); changed(); });
    dirs.addEventListener('submit', event => { event.preventDefault(); clearTimeout(timer); save(); });
  }

  function escape(text) {
    return String(text).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }

  /* ---------- 放进私密项目的，「所有人」就是项目里的人：选项跟着项目名换字 ---------- */
  document.querySelectorAll('input[name=project][data-shut]').forEach(input => {
    const shut = JSON.parse(input.dataset.shut);
    const tell = () => {
      const name = shut.find(one => one.toLowerCase() === input.value.trim().toLowerCase());
      input.form.querySelectorAll('[data-everyone]').forEach(el => { el.textContent = name ? `「${name}」里的人` : el.dataset.everyone; });
    };
    input.addEventListener('input', tell);
    tell();
  });

  /* ---------- 发布页：边填边看「发现」里的样子 ---------- */
  const editor = document.querySelector('[data-editor]');
  if (editor) {
    const out = name => document.querySelectorAll(`[data-out="${name}"]`);
    const template = document.querySelector('template[data-medal-template]');
    const medal = key => template.content.querySelector(`[data-key="${key}"]`).innerHTML;
    const names = {'light-normal': '点', 'standard-normal': '线', 'major-normal': '面', 'light-urgent': '点·急', 'standard-urgent': '线·急', 'major-urgent': '面·急'};
    const xp = {light: 10, standard: 30, major: 80};
    const effort = {light: '半天内', standard: '一两天', major: '一周左右'};
    const pickedTags = () => [...editor.querySelectorAll('[name=tags]:checked')].map(box => box.value)
      .concat((editor.querySelector('[name=new_tags]')?.value || '').split(/[,，、;；\s]+/).map(t => t.replace(/^#/, '')).filter(Boolean));
    let lastKey = '';
    const update = () => {
      const value = name => editor.querySelector(`[name=${name}]:checked`)?.value || editor.querySelector(`[name=${name}]`)?.value || '';
      const importance = value('importance') || 'standard';
      const urgency = value('urgency') || 'normal';
      const key = `${importance}-${urgency}`;
      out('title').forEach(el => { el.textContent = (value('kind') !== 'team' && value('brief')) || value('title') || '要做什么'; });
      const place = value('place');
      out('place').forEach(el => { el.hidden = !place; el.lastElementChild.textContent = {onsite: '要到现场', desk: '在电脑前'}[place] || ''; el.style.setProperty('--sticker', {onsite: '#F39800', desk: '#00AEE0'}[place] || ''); });
      out('private').forEach(el => { el.hidden = value('private') !== '1'; });
      out('effort').forEach(el => { el.textContent = effort[importance]; });
      // 大任务，或者指定了不止一个人（连同发布者自己）：一起做的每个人一份
      const team = value('kind') === 'team' ||
        editor.querySelectorAll('[name=members]:checked').length + (editor.querySelector('[name=join_self]:checked') ? 1 : 0) > 1;
      out('xp').forEach(el => { el.textContent = `${team ? '每人 ' : ''}+${urgency === 'urgent' ? xp[importance] * 1.5 : xp[importance]}`; });
      out('medal').forEach(el => { el.textContent = `${team ? '一起做的每个人得到' : '完成的人得到'}「${names[key]}」`; });
      const art = value('kind') === 'team' ? 'team' : importance;
      if (key + art !== lastKey) {
        document.querySelector('[data-preview-medal]').innerHTML = medal(key);
        const big = document.querySelector('[data-preview-medal-big]');
        big.innerHTML = medal(key);
        const svg = big.querySelector('svg');
        const card = document.querySelector('[data-preview-card]');
        card.querySelector('[data-preview-art]').innerHTML = document.querySelector('template[data-poster-template]').content.querySelector(`[data-key="${art}"]`).innerHTML;
        if (lastKey && feel.motionOn()) {   // 换了分量，构图重新落一次
          svg.classList.add('anim');
          card.style.animation = 'none';
          card.classList.remove('enter');
          void card.offsetWidth;
          card.classList.add('enter');
          feel.sfx('tap');
        }
        lastKey = key + art;
      }
    };
    editor.addEventListener('input', update);
    editor.addEventListener('change', update);
    update();
    // 最多 5 个标签：勾满了就挡一下
    editor.querySelector('[data-tag-pick]')?.addEventListener('change', event => {
      if (event.target.checked && pickedTags().length > 5) {
        event.target.checked = false;
        feel.play(event.target.closest('.chip'), [{transform: 'translateX(-4px)'}, {transform: 'translateX(3px)'}, {transform: 'none'}], {duration: 220});
        feel.toast('<span>最多 5 个标签</span>');
        update();
        return;
      }
      feel.play(event.target.closest('.chip'), [{transform: 'scale(.9)'}, {transform: 'scale(1)'}], {duration: 200, easing: feel.B});
      feel.sfx('tap');
    });
  }
})();
