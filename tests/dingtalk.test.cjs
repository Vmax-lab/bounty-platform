// Optional browser logic check: node --test tests/dingtalk.test.cjs
// 存或删的答复丢了以后，页面只能靠再读一次尾号来判断，分不清时不能说成功
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(require.resolve('../static/dingtalk.js'), 'utf8');
const OLD = '13900001234', TWIN = '13899991234', OTHER = '13800135678';

class El {
  constructor() { Object.assign(this, {hidden: false, open: true, value: '', textContent: '', dataset: {}, children: [], on: {}, found: {}, nextElementSibling: null}); }
  classList = {add() {}, remove() {}, toggle() {}};
  querySelector(name) { return this.found[name] ||= new El(); }
  addEventListener(type, run) { this.on[type] = run; }
  getBoundingClientRect() { return {top: 0}; }
  getAnimations() { return []; }
  setAttribute() {} focus() {} scrollIntoView() {}
}

// stored 是服务器上真正存着的号码；lose 说明 POST 丢在路上（before）还是只丢了答复（after）
async function open(stored) {
  const server = {stored, lose: '', down: false}, root = new El(), menu = new El(), said = [];
  root.dataset.dingtalk = '/me/dingtalk';
  root.closest = () => menu;
  root.querySelector('.dt-line').lastElementChild = new El();
  root.querySelector('.dt-acts').children = ['reload', 'again', 'change', 'drop', 'cancel'].map(name => {
    const one = root.querySelector(`[data-do="${name}"]`);
    one.dataset.do = name;
    return one;
  });
  async function fetch(url, {method, body}) {
    if (method === 'POST') {
      if (server.lose !== 'before') server.stored = JSON.parse(body).mobile;
      if (server.lose) throw new TypeError('offline');
    }
    if (server.down) throw new TypeError('offline');
    const data = {available: true, masked: server.stored && '•••• ' + server.stored.slice(-4)};
    return {ok: true, status: 200, json: async () => ({ok: true, data})};
  }
  const page = {'[data-dingtalk]': root}, settle = () => new Promise(done => setTimeout(done, 5));
  vm.runInNewContext(script, {
    document: {querySelector: name => page[name] || null}, fetch, AbortController, setTimeout, clearTimeout, addEventListener() {},
    localStorage: {getItem: () => 'off', setItem() {}},
    window: {bounty: {play: () => null, sfx() {}, toast: text => said.push(text), motionOn: () => false}},
  });
  const at = name => root.querySelector(name), press = async name => { at(`[data-do="${name}"]`).on.click(); await settle(); };
  menu.on.toggle();
  await settle();
  return {
    server, press, said, menu, field: at('form').querySelector('input'), form: at('form'),
    line: () => at('.dt-line').hidden ? '' : at('.dt-line').lastElementChild.textContent,
    say: () => at('.dt-say').textContent, error: () => at('.dt-err').textContent,
    async save(number) { this.field.value = number; at('form').on.submit({preventDefault() {}}); await settle(); },
  };
}

test('a lost answer is not success when the old number ends the same', async () => {
  for (const lose of ['before', 'after']) {      // 两种情况页面都分不清，说法要一样
    const page = await open(OLD);
    await page.press('change');
    page.server.lose = lose;
    await page.save(TWIN);
    assert.match(page.error(), /分不清存上没有，请再存一次/);
    assert.doesNotMatch(page.say(), /存好了/);
    assert.equal(page.form.hidden, false);
    assert.equal(page.field.value, TWIN);        // 号码还在，直接再按一次保存就行
    page.server.lose = '';
    await page.save(page.field.value);
    assert.match(page.say(), /^存好了/);
    assert.equal(page.error(), '');
    assert.equal(page.server.stored, TWIN);
  }
});

test('a number typed after an unknown result is not taken for the one before it', async () => {
  const page = await open(null);
  Object.assign(page.server, {lose: 'after', down: true});
  await page.save(OLD);
  assert.match(page.error(), /不知道存上没有/);
  Object.assign(page.server, {lose: 'before', down: false});
  await page.save(TWIN);
  assert.equal(page.server.stored, OLD);
  assert.match(page.error(), /分不清存上没有，请再存一次/);
  assert.doesNotMatch(page.say(), /存好了/);
  assert.equal(page.form.hidden, false);
});

test('closing the menu meanwhile does not turn an unclear save into a success', async () => {
  const page = await open(OLD);
  await page.press('change');
  page.server.lose = 'before';
  page.menu.open = false;
  await page.save(TWIN);
  assert.equal(page.said.length, 1);
  assert.match(page.said[0], /不确定/);
});

test('different last digits still tell whether the number was saved', async () => {
  for (const [lose, stored] of [['after', OTHER], ['before', OLD]]) {
    const page = await open(OLD);
    await page.press('change');
    page.server.lose = lose;
    await page.save(OTHER);
    assert.equal(page.server.stored, stored);
    assert.equal(/^存好了/.test(page.say()), lose === 'after');
    assert.equal(/还没存上/.test(page.error()), lose === 'before');
  }
});

test('a lost delete says deleted only when nothing is stored', async () => {
  for (const [lose, down, line, error] of [
    ['after', false, /号码删掉了/, /^$/], ['before', false, /1234/, /还没删掉/], ['after', true, /1234/, /不知道删掉没有/],
  ]) {
    const page = await open(OLD);
    Object.assign(page.server, {lose, down});
    await page.press('drop');
    assert.match(page.line(), line);
    assert.match(page.error(), error);
  }
});
