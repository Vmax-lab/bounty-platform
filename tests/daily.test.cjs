// Optional browser logic check: node --test tests/daily.test.cjs
// 写详解和收藏：答复丢了不说成功，也不自己再发一次
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(require.resolve('../static/daily.js'), 'utf8');

class El {
  constructor() { Object.assign(this, {hidden: false, textContent: '', dataset: {}, children: [], attrs: {}, on: {}, found: {}, style: {setProperty() {}}, elements: {}}); }
  querySelector(name) { return this.found[name] ||= new El(); }
  querySelectorAll() { return []; }
  append() {}
  addEventListener(type, run) { this.on[type] = run; }
  setAttribute(name, value) { this.attrs[name] = value; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  removeAttribute(name) { delete this.attrs[name]; }
}

// answer(url, method) 给出这一次的答复；返回 null 表示丢在路上
async function open(state, answer, day = false) {
  const read = new El(), body = read.querySelector('[data-body]'), keep = read.querySelector('[data-save]'), making = new El();
  const sent = [], said = [], timers = [], page = new El();
  read.dataset.read = '41';
  read.dataset.day = '2026-12-25';
  body.dataset.state = making.dataset.state = state;
  read.found['[data-making]'] = state === 'ready' ? null : making;
  read.querySelector = name => name in read.found ? read.found[name] : (read.found[name] = new El());
  making.querySelector('[data-ask]').attrs.action = '/daily/item/41/detail';
  keep.attrs.action = '/daily/item/41/save';
  keep.elements.saved = {value: '1'};
  Object.assign(page, {hidden: false, querySelector: name => name === '[data-read]' ? read : null});
  async function fetch(url, {method = 'GET'} = {}) {
    if (day || !url.startsWith('/daily/2026')) sent.push(`${method} ${url}`);      // 查这一期有几条是只读的，不算
    const reply = answer(url, method);
    if (!reply) throw new TypeError('offline');
    return {ok: reply.status === 200, status: reply.status, redirected: false, json: async () => { if (!reply.json) throw new SyntaxError('html'); return reply.json; }, text: async () => ''};
  }
  vm.runInNewContext(script, {
    document: Object.assign(page, {createElement: () => new El()}), fetch, AbortController, FormData: class {}, DOMParser: class { parseFromString() { return {querySelector: () => null}; } }, addEventListener() {}, clearTimeout() {},
    setTimeout: (run, wait) => { if (wait === 5000) timers.push(run); return 1; }, location: {href: '/daily/item/41'}, sessionStorage: {getItem: () => null, setItem() {}},
    window: {bounty: {play: () => null, toast: text => said.push(text), motionOn: () => false}},
  });
  const settle = () => new Promise(done => setTimeout(done, 5));
  await settle();
  const button = keep.querySelector('button');
  const link = read.querySelector('[data-next]').querySelector('a');
  return {sent, said, timers, making, button, settle, next: [link.href, link.querySelector('small').textContent, link.querySelector('b').textContent],
    ask: () => making.querySelector('[data-ask]').on.submit({preventDefault() {}}), field: keep.elements.saved, error: () => making.querySelector('[data-err]').textContent,
    async save(times = 1) { for (let i = 0; i < times; i++) keep.on.submit({preventDefault() {}}); await settle(); }};
}
const good = data => ({status: 200, json: {ok: true, data}});

test('a save shows only what the server confirmed', async () => {
  for (const reply of [null, {status: 502}, {status: 200, json: {ok: true, data: {}}}, {status: 400, json: {ok: false, error: {message: '不行'}}}]) {
    const page = await open('ready', () => reply);
    await page.save();
    assert.equal(page.button.attrs['aria-pressed'], undefined);
    assert.equal(page.field.value, '1');
    assert.equal(page.said.length, 1);
    assert.equal(page.sent.length, 1);                 // 不自己再发一次
  }
  const page = await open('ready', () => good({id: 41, saved: true}));
  await page.save(3);                                  // 连点三下
  assert.deepEqual(page.sent, ['POST /daily/item/41/save']);
  assert.equal(page.button.attrs['aria-pressed'], 'true');
  assert.equal(page.field.value, 0);
});

test('opening an unwritten item sends nothing; one click asks once and never repeats a lost request', async () => {
  const page = await open('idle', () => null);
  assert.deepEqual(page.sent, []);                     // 打开页面不会开始写
  assert.equal(page.timers.length, 0);
  page.ask(); page.ask();
  await page.settle();
  assert.deepEqual(page.sent, ['POST /daily/item/41/detail']);
  assert.match(page.error(), /不知道/);
  assert.equal(page.making.querySelector('[data-look]').hidden, false);
  assert.equal(page.timers.length, 0);
});

test('a refusal is told in the words of the server and is not retried', async () => {
  const page = await open('idle', () => ({status: 400, json: {ok: false, error: {message: '今天的精读额度用完了，明天再来'}}}));
  page.ask();
  await page.settle();
  assert.equal(page.error(), '今天的精读额度用完了，明天再来');
  assert.equal(page.making.querySelector('[data-look]').hidden, true);
  assert.equal(page.sent.length, 1);
});

test('the next story follows the page order and the last one leads back', async () => {
  const one = (id, kind, tags = []) => ({id, kind, tags, title: `第 ${id} 条`});
  const next = async data => (await open('ready', url => url.startsWith('/daily/2026') ? good(data) : null, true)).next;
  assert.deepEqual(await next({entries: [one(1, 'news'), one(41, 'paper'), one(3, 'github', ['VLA'])]}), ['/daily/item/3', '下一条，2 / 3', '第 3 条']);
  assert.deepEqual(await next({entries: [one(1, 'paper'), one(41, 'news')]}), ['/daily/2026-12-25', '这一期看完了', '回到这一期']);
});

test('waiting only reads, and a lost answer clears once the server is back', async () => {
  let up = false;
  const page = await open('writing', () => up ? good({entry: {detail_state: 'writing'}}) : null);
  assert.deepEqual(page.sent, []);
  await page.timers.shift()();
  assert.match(page.error(), /没连上/);
  up = true;
  page.making.querySelector('[data-look]').on.click();
  await page.settle();
  assert.equal(page.error(), '');
  assert.equal(page.timers.length, 1);                 // 接着等
  assert.ok(page.sent.every(line => line.startsWith('GET ')));
});

test('a failed item stays put until someone asks again', async () => {
  const page = await open('failed', () => good({entry: {detail_state: 'queued'}}));
  assert.deepEqual(page.sent, []);
  assert.equal(page.timers.length, 0);
});

test('axis ticks are round and the interactive axis covers every slider position', () => {
  const window = {};
  vm.runInNewContext(fs.readFileSync(require.resolve('../static/daily-plot.js'), 'utf8'), {window});
  const {ticks, bounds} = window.dailyPlot, plain = list => Array.from(list);
  assert.deepEqual(plain(ticks(0, 91.1, true)), [0, 25, 50, 75, 100]);
  assert.deepEqual(plain(ticks(0, 25)), [0, 5, 10, 15, 20, 25]);
  assert.deepEqual(plain(ticks(-3.25, 12.5)), [-5, 0, 5, 10, 15]);
  assert.deepEqual(plain(ticks(0, 0.3)), [0, 0.1, 0.2, 0.3]);
  assert.ok(plain(ticks(0, 0)).length > 1);
  const sliders = [{name: 'a', min: 0, max: 2}, {name: 'b', min: -1, max: 1}];
  assert.deepEqual(plain(bounds({fn: 'quadratic', x_min: -3, x_max: 3, sliders})), [0, 32]);
  assert.deepEqual(plain(bounds({fn: 'linear', x_min: -3, x_max: 3, sliders})), [-7, 7]);
  assert.deepEqual(plain(bounds({fn: 'gaussian', x_min: -3, x_max: 3, sliders})), [0, 1]);
});
