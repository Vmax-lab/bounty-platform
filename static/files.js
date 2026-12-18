/* 附件：选了就传、传完才能发、任务页补传，下载时等机器把原件送回来。
   文件切成小块，一次只传一块：服务器地方小。块按位置认，重发不会坏；没登记上的不自动重来，等人点重试。 */
(() => {
  const feel = window.bounty || {play() { return null; }, sfx() {}, toast() {}, motionOn: () => false, B: 'ease', C: 'ease'};
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const esc = text => String(text).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const readable = size => size < 1024 ? `${size} 字节` : size < 1024 ** 2 ? `${(size / 1024).toFixed(0)} KB` : `${(size / 1024 ** 2).toFixed(1)} MB`;
  const percent = (got, size) => `${Math.floor(got / size * 100)}%`;
  const fill = (row, part) => row.querySelector('.sheet').style.setProperty('--p', part);

  class Refused extends Error {   // 网站说不行；没有 status 的是网络断了
    constructor(message, status, got) { super(message); this.status = status; this.got = got; }
  }
  async function ask(url, {method = 'POST', body, json, again = 0, job, raw = false} = {}) {
    for (let tries = 0; ; tries++) {
      const stop = new AbortController();
      const timer = setTimeout(() => stop.abort(), 60000);
      if (job) job.stop = stop;
      try {
        const headers = {Accept: 'application/json', 'X-CSRF-Token': csrf};
        if (json) headers['Content-Type'] = 'application/json';
        else if (body) headers['Content-Type'] = 'application/octet-stream';
        const response = await fetch(url, {method, headers, body: json ? JSON.stringify(json) : body, credentials: 'same-origin',
          signal: stop.signal});
        if (response.ok) return raw ? {data: await response.arrayBuffer(), size: Number(response.headers.get('X-Size'))} : await response.json();
        const data = await response.json().catch(() => ({}));
        if (response.status === 401 || (!data.error && [400, 403].includes(response.status))) {   // 登录没了，或者在别的页重新登录过：重试没有用
          if (job) job.lost = true;
          throw new Refused('页面过期了，先把写的内容复制出来，再刷新重新登录', response.status);
        }
        throw new Refused(data.error || '网站这会儿忙不过来，稍后再试', response.status, data.got);
      } catch (error) {
        const refused = error instanceof Refused;
        if (job?.gone || (refused && error.status < 500) || tries >= again) throw refused ? error : new Refused('网络断了，接上后再试');
      } finally {
        clearTimeout(timer);
      }
      await wait(1000 * 2 ** tries);
    }
  }

  /* ---------- 传：全页一条队，一个传完再传下一个 ---------- */
  const queue = [];
  let running = false;
  async function run() {
    if (running) return;
    running = true;
    for (let job; (job = queue.shift());) {
      if (job.gone) continue;
      job.state = 'send';
      job.picker.paint(job);
      try {
        await send(job);
        job.state = 'done';
      } catch (error) {
        job.state = 'bad';
        job.why = error.message;
      }
      if (job.gone) { discard(job); continue; }   // 传到一半被去掉的
      job.picker.paint(job);
      job.picker.settled(job);
    }
    running = false;
  }
  async function send(job) {
    if (!job.id) {
      const made = await ask('/files', {json: {name: job.name, size: job.size}, job});
      Object.assign(job, {id: made.id, got: made.got, chunk: made.chunk});
    }
    for (let bounced = 0; job.got < job.size && !job.gone;) {
      let block;
      try { block = await job.file.slice(job.got, job.got + job.chunk).arrayBuffer(); } catch {
        job.lost = true;
        throw new Refused('文件读不出来，可能改过或移走了，去掉再选一次');
      }
      try {
        const {got} = await ask(`/files/${job.id}/bytes?at=${job.got}`, {body: block, again: 3, job});
        if (!(got > job.got)) throw new Refused('网站没收下这一块，重试一次', 400);
        job.got = got;
      } catch (error) {
        if (error.status === 404) Object.assign(job, {id: 0, got: 0});   // 那边已经清掉了：重试时从头来
        if (error.status !== 409 || !Number.isInteger(error.got) || ++bounced > 5) throw error;
        job.got = error.got;
      }
      job.picker.paint(job);
    }
  }
  const discard = job => job.id && ask(`/files/${job.id}`, {method: 'DELETE'}).catch(() => {});   // 没删成也没事，一天后会清掉

  class Picker {
    constructor(box) {
      this.box = box;
      this.form = box.closest('form');
      this.list = box.querySelector('[data-files-picked]');
      this.input = box.querySelector('input[type=file]');
      this.drop = box.querySelector('[data-drop]');
      this.bind = this.form.matches('[data-files-bind]');
      this.jobs = [...this.list.children].map(row => this.wire({row, id: Number(row.dataset.id), size: Number(row.dataset.size), name: row.querySelector('b').textContent, state: 'done'}));
      if (!this.bind) this.recall();
      this.drop.hidden = false;
      this.input.addEventListener('change', () => { this.add([...this.input.files]); this.input.value = ''; });
      this.drop.addEventListener('dragover', event => { event.preventDefault(); this.drop.classList.add('over'); });
      this.drop.addEventListener('dragleave', event => { if (!this.drop.contains(event.relatedTarget)) this.drop.classList.remove('over'); });
      this.drop.addEventListener('drop', event => {
        event.preventDefault();
        this.drop.classList.remove('over');
        const folder = [...event.dataTransfer.items].some(item => item.webkitGetAsEntry?.()?.isDirectory);
        if (folder) feel.toast(`<span>${esc(this.form.dataset.folder || '文件夹传不了，打个包再拖进来')}</span>`, 'files');
        else this.add([...event.dataTransfer.files]);
      });
    }
    // 传好、还没提交的记在这个标签页里：刷新或者返回时，文字由浏览器恢复，附件由这里列回来
    get key() { return `files:${location.pathname}:${this.form.getAttribute('action') || ''}`; }
    keep() {
      if (this.bind) return;
      try { sessionStorage.setItem(this.key, JSON.stringify(this.jobs.filter(job => job.state === 'done').map(({id, name, size}) => ({id, name, size})))); } catch { /* 不让存就算了 */ }
    }
    recall() {
      let kept = [];
      try { kept = JSON.parse(sessionStorage.getItem(this.key)) || []; } catch { /* 同上 */ }
      if (performance.getEntriesByType('navigation')[0]?.type !== 'navigate') {
        for (const {id, name, size} of kept) {
          if (this.jobs.some(job => job.id === id)) continue;
          const job = this.row({id, name, size, got: size, state: 'done'});
          this.field(job);
          ask(`/files/${id}/state`, {method: 'GET'}).then(now => now.task_id || now.doc_id, error => error.status === 404).then(used => {   // 已经挂上的、清掉了的不用再列
            if (used) { this.forget(job); this.keep(); }
          });
        }
      }
      this.keep();
    }
    row(job) {
      const row = job.row = this.box.querySelector('template').content.firstElementChild.cloneNode(true);
      Object.assign(row.querySelector('b'), {textContent: job.name, title: job.name});
      row.querySelector('.sheet').dataset.ext = job.name.includes('.') ? job.name.split('.').pop().toLowerCase() : '';
      row.querySelector('[data-remove]').setAttribute('aria-label', `去掉 ${job.name}`);
      this.jobs.push(this.wire(job));
      this.list.append(row);
      this.paint(job);
      return job;
    }
    field(job) { job.row.append(Object.assign(document.createElement('input'), {type: 'hidden', name: this.box.dataset.field, value: job.id})); }
    add(files) {
      const most = Number(this.box.dataset.count);
      const big = Number(this.box.dataset.size);
      for (const file of files) {
        if (this.jobs.some(job => job.file && job.name === file.name && job.size === file.size && job.file.lastModified === file.lastModified)) continue;
        if (this.jobs.length >= most) { feel.toast(`<span>${esc(this.form.dataset.over || `一个任务最多 ${most} 个附件，多的没有加`)}</span>`, 'files'); break; }
        const unfit = !file.size || file.size > big;
        const job = this.row({file, name: file.name, size: file.size, got: 0, id: 0, ...(unfit ? {state: 'bad', lost: true,
          why: file.size ? `有 ${readable(file.size)}，单个最多 ${readable(big)}。${this.form.dataset.big || '放到网盘，把位置写进说明'}` : '是空文件，不用传'} : {state: 'wait'})});
        feel.play(job.row, [{opacity: 0, transform: 'translateY(10px)'}, {opacity: 1, transform: 'none'}], {duration: 240, easing: feel.C});
        if (job.state === 'wait') queue.push(job); else this.say(`${job.name} ${job.why}`);
      }
      this.refresh();
      run();
    }
    wire(job) {
      job.picker = this;
      job.row.querySelector('[data-remove]').addEventListener('click', () => this.remove(job));
      job.row.querySelector('[data-retry]').addEventListener('click', () => {
        job.state = 'wait';
        this.paint(job);
        job.row.querySelector('[data-remove]').focus();   // 「重试」收起来了，焦点别丢
        queue.push(job);
        this.refresh();
        run();
      });
      return job;
    }
    remove(job) {
      const next = (job.row.nextElementSibling || job.row.previousElementSibling)?.querySelector('[data-remove]') || this.input;
      const sending = job.state === 'send';
      job.gone = true;
      if (sending) job.stop?.abort(); else discard(job);
      this.forget(job);
      this.keep();
      next.focus();
      if (this.held) {   // 等着提交时去掉一个，多半是选错了要换：停下来，让人再点一次
        this.release();
        feel.toast('<span>先不提交了，弄好再点一次</span>', 'files');
      }
    }
    forget(job) {
      job.row.remove();
      this.jobs = this.jobs.filter(other => other !== job);
    }
    paint(job) {
      const {row, state} = job;
      row.classList.toggle('ok', state === 'done');
      row.classList.toggle('bad', state === 'bad');
      row.querySelector('[data-retry]').hidden = state !== 'bad' || Boolean(job.lost);
      row.querySelector('small').textContent = state === 'bad' ? job.why : `${readable(job.size)} · ${{wait: '排着队', send: percent(job.got, job.size), done: '传好了'}[state]}`;
      fill(row, job.size ? job.got / job.size : 0);
    }
    settled(job) {
      if (job.state === 'done') {
        this.field(job);
        job.row.dataset.fresh = '';
        feel.sfx('tick', {pitch: 1.2});
        this.say(`${job.name} 传好了`);
        this.keep();
      } else {
        this.say(`${job.name} 没传上去：${job.why}`);
      }
      this.refresh();
      if (this.bind && !this.pending() && this.jobs.some(other => other.state === 'done')) attach(this);
    }
    pending() { return this.jobs.filter(job => job.state === 'wait' || job.state === 'send').length; }
    say(text) { this.box.querySelector('[data-files-say]').textContent = text; }
    // 点了发布但还没传完：按钮写还差几个，传完自己接着发；有没传上去的就停下来
    submit(button) {
      const bad = this.jobs.find(job => job.state === 'bad');
      if (bad) { this.point(bad); return false; }
      if (!this.pending()) return true;
      if (!this.held) {
        this.held = {button, label: button?.innerHTML};
        feel.toast('<span>文件传完就自动提交</span>', 'files');
        this.refresh();
      }
      return false;
    }
    point(job) {
      const button = job.row.querySelector(job.lost ? '[data-remove]' : '[data-retry]');
      feel.toast(`<span>「${esc(job.name)}」没传上去，${job.lost ? '先去掉它' : '重试或者去掉'}</span>`, 'files');
      job.row.scrollIntoView({block: 'center', behavior: feel.motionOn() ? 'smooth' : 'auto'});
      button.focus({preventScroll: true});
      feel.play(job.row, [{transform: 'translateX(-5px)'}, {transform: 'translateX(4px)'}, {transform: 'translateX(-2px)'}, {transform: 'none'}], {duration: 260});
    }
    release() {
      const {button, label} = this.held;
      this.held = null;
      if (button) button.innerHTML = label;
      return button;
    }
    refresh() {
      if (!this.held) return;
      const left = this.pending();
      const bad = this.jobs.find(job => job.state === 'bad');
      if (left && !bad) { if (this.held.button) this.held.button.textContent = `还差 ${left} 个文件`; return; }
      const button = this.release();
      if (bad) this.point(bad); else this.form.requestSubmit(button || undefined);
    }
  }
  const pickers = new Map([...document.querySelectorAll('[data-files]')].map(box => [box.closest('form'), new Picker(box)]));

  document.addEventListener('submit', event => {
    const form = event.target;
    const picker = pickers.get(form);
    const stay = () => { event.preventDefault(); event.stopImmediatePropagation(); };   // 没真的提交，别让按钮进入「忙」
    if (form.matches('[data-files-form]')) { stay(); post(form); }
    else if (picker?.bind) { stay(); if (!picker.pending()) attach(picker); }
    else if (picker && !picker.submit(event.submitter)) stay();
    else if (picker) leaving = true;
  }, true);
  let leaving = false;
  addEventListener('beforeunload', event => {
    if (!leaving && [...pickers.values()].some(picker => picker.pending())) event.preventDefault();
  });
  // 拖偏了也别让浏览器打开那个文件，把填到一半的页面冲掉
  if (pickers.size) for (const type of ['dragover', 'drop']) addEventListener(type, event => { if (event.dataTransfer?.types.includes('Files')) event.preventDefault(); });

  /* ---------- 任务页：补传、删除、恢复都不整页刷新。走的还是普通表单，拿回来的新页面里只换附件那一块 ---------- */
  const fetching = new Map();   // 正在取的几行，换列表时留着
  async function post(form) {
    if (form.dataset.busy) return false;
    form.dataset.busy = '1';
    const id = form.closest('[data-file]')?.dataset.file;
    try {
      const read = async response => new DOMParser().parseFromString(await response.text(), 'text/html');
      const response = await fetch(form.action, {method: 'POST', body: new FormData(form), credentials: 'same-origin'});
      let page = await read(response);
      const done = response.ok && page.getElementById('files');
      if (!done) {   // 别整页刷新，写到一半的会丢：说一声，再单独取一次，只换附件那一块
        feel.toast(`<span>${id && response.status === 404 ? '这份已经不在了' : '没办成，可能是页面过期了。写的内容先复制出来，再刷新'}</span>`, 'files');
        page = await read(await fetch(location.href, {credentials: 'same-origin'}));
      }
      const box = document.getElementById('files');
      const fresh = page.getElementById('files');
      if (!fresh) return false;
      box.querySelector('summary').replaceChildren(...fresh.querySelector('summary').childNodes);
      for (const row of fresh.querySelectorAll('[data-file]')) if (fetching.has(row.dataset.file)) row.replaceWith(fetching.get(row.dataset.file));
      box.querySelector('[data-files-list]').replaceChildren(...fresh.querySelector('[data-files-list]').childNodes);
      if (done) document.querySelector('.notices').replaceChildren(...page.querySelector('.notices').childNodes);
      if (id) (box.querySelector(`[data-file="${id}"] :is([data-get],button)`) || box.querySelector('summary')).focus();
      return Boolean(done);
    } catch {
      feel.toast('<span>没办成，网络断了，接上后再试</span>', 'files');
      return false;
    } finally {
      delete form.dataset.busy;
    }
  }
  async function attach(picker) {
    if (picker.form.dataset.busy) { picker.more = true; return; }   // 前一份正在挂：等它完了再来一次
    picker.more = false;
    const done = await post(picker.form);
    for (const job of picker.jobs.filter(item => item.state === 'done')) {
      if (done && document.querySelector(`#files [data-file="${job.id}"]`)) picker.forget(job);
    }
    const again = picker.form.querySelector('[data-bind-again]');   // 没挂上的还在，给个按钮再来
    again.hidden = !picker.jobs.some(job => job.state === 'done');
    if (picker.more && !again.hidden) attach(picker);
  }

  /* ---------- 下载：原件在网站就一块块取来拼好；在机器上就请它送回来，等到了自动下 ---------- */
  document.addEventListener('click', event => {
    const link = event.target.closest('[data-get]');
    if (!link) return;   // 按着 Ctrl 之类点的也走分块：整份下载会占住网站一个线程
    event.preventDefault();
    const row = link.closest('[data-file]');
    if (!fetching.has(row.dataset.file)) download(row, link);
  });
  async function download(row, link) {
    const id = row.dataset.file;
    const size = Number(row.dataset.size);
    const live = row.querySelector('[data-live]');
    const tell = text => { if (live.textContent !== text) live.textContent = text; };
    fetching.set(id, row);
    link.setAttribute('aria-busy', 'true');
    row.classList.remove('bad');
    try {
      let now = await ask(`/files/${id}/want`, {again: 2});
      while (!now.here) {
        row.classList.toggle('coming', now.keeper);
        tell(!now.keeper ? '存文件的机器现在不在，回来就取' : now.got && now.got < size ? `正在取回 ${percent(now.got, size)}` : '正在取回');
        fill(row, now.keeper && now.wanted ? now.got / size : 0);
        await wait(document.hidden ? 15000 : now.keeper ? 2500 : 10000);
        now = await ask(`/files/${id}/state`, {method: 'GET', again: 5});
        if (now.state === 'lost') throw new Refused(now.state_text);
        if (!now.here && !now.wanted) now = await ask(`/files/${id}/want`, {again: 2});
      }
      row.classList.remove('coming');
      const blocks = [];
      for (let got = 0; got < size;) {
        tell(`正在下载 ${percent(got, size)}`);
        fill(row, got / size);
        const block = await ask(`/files/${id}/bytes?at=${got}`, {method: 'GET', again: 3, raw: true});
        if (!block.data.byteLength || block.size !== size) throw new Refused('没下完整，再点一次');
        blocks.push(block.data);
        got += block.data.byteLength;
      }
      const url = URL.createObjectURL(new Blob(blocks, {type: 'application/octet-stream'}));
      Object.assign(document.createElement('a'), {href: url, download: row.dataset.name}).click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      tell('');
      feel.toast(`<span>「${esc(row.dataset.name)}」下载好了</span>`, 'files');
    } catch (error) {
      row.classList.add('bad');
      tell(error.message);
    } finally {
      row.classList.remove('coming');
      row.querySelector('.sheet').style.removeProperty('--p');
      link.removeAttribute('aria-busy');
      fetching.delete(id);
    }
  }
})();
