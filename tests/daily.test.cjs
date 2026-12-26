// Optional browser logic check: node --test tests/daily.test.cjs
// 写详解和收藏：答复丢了不说成功，也不自己再发一次
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(require.resolve('../static/daily.js'), 'utf8');

class El {
  constructor() { Object.assign(this, {hidden: false, textContent: '', dataset: {}, children: [], attrs: {}, on: {}, found: {}, style: {}, elements: {}}); }
  querySelector(name) { return this.found[name] ||= new El(); }
  querySelectorAll() { return []; }
  addEventListener(type, run) { this.on[type] = run; }
  setAttribute(name, value) { this.attrs[name] = value; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  removeAttribute(name) { delete this.attrs[name]; }
}

// answer(url, method) 给出这一次的答复；返回 null 表示丢在路上
async function open(state, answer) {
  const read = new El(), body = read.querySelector('[data-body]'), keep = read.querySelector('[data-save]'), making = new El();
  const sent = [], said = [], timers = [], page = new El();
  read.dataset.read = '41';
  body.dataset.state = making.dataset.state = state;
  read.found['[data-making]'] = state === 'ready' ? null : making;
  read.querySelector = name => name in read.found ? read.found[name] : (read.found[name] = new El());
  making.querySelector('[data-ask]').attrs.action = '/daily/item/41/detail';
  keep.attrs.action = '/daily/item/41/save';
  keep.elements.saved = {value: '1'};
  Object.assign(page, {hidden: false, querySelector: name => name === '[data-read]' ? read : null});
  async function fetch(url, {method = 'GET'} = {}) {
    sent.push(`${method} ${url}`);
    const reply = answer(url, method);
    if (!reply) throw new TypeError('offline');
    return {ok: reply.status === 200, status: reply.status, redirected: false, json: async () => { if (!reply.json) throw new SyntaxError('html'); return reply.json; }, text: async () => ''};
  }
  vm.runInNewContext(script, {
    document: page, fetch, AbortController, FormData: class {}, DOMParser: class { parseFromString() { return {querySelector: () => null}; } }, addEventListener() {}, clearTimeout() {},
    setTimeout: (run, wait) => { if (wait === 5000) timers.push(run); return 1; }, location: {href: '/daily/item/41'}, sessionStorage: {getItem: () => null, setItem() {}},
    window: {bounty: {play: () => null, toast: text => said.push(text), motionOn: () => false}},
  });
  const settle = () => new Promise(done => setTimeout(done, 5));
  await settle();
  const button = keep.querySelector('button');
  return {sent, said, timers, making, button, settle, field: keep.elements.saved, error: () => making.querySelector('[data-err]').textContent,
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

test('opening an unwritten item asks once and never repeats a lost request', async () => {
  const page = await open('idle', () => null);
  assert.deepEqual(page.sent, ['POST /daily/item/41/detail']);
  assert.match(page.error(), /不知道/);
  assert.equal(page.making.querySelector('[data-look]').hidden, false);
  assert.equal(page.timers.length, 0);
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
