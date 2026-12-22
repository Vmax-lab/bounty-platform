// Optional browser logic check: node --test tests/login-return.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(require.resolve('../static/login-return.js'), 'utf8');
const origin = 'https://mission.example.test';

function tab() {
  const items = new Map();
  const sessionStorage = {
    setItem: (key, value) => items.set(key, value),
    getItem: key => items.get(key) ?? null,
    removeItem: key => items.delete(key),
  };
  function navigate(start, path) {
    let next;
    const location = new URL(path, origin);
    location.replace = href => { next = new URL(href, origin).href; };
    const document = {getElementById: id => {
      if (id === 'login') return start ? {href: origin + '/auth/login'} : null;
      if (id === 'home') return {href: origin + '/'};
    }};
    vm.runInNewContext(script, {document, location, sessionStorage, URL});
    return next;
  }
  return {items, start: path => navigate(true, path), finish: () => navigate(false, '/auth/return')};
}

test('separate tabs resume once, without sending business URLs or auth parameters to login', () => {
  const task = tab(), calendar = tab();
  const date = '/?status=open&cal=day&date=2026-12-20&who=7';
  assert.equal(task.start('/tasks/42?view=talk&code=ignored&next=/logout#talk'), origin + '/auth/login?resume=1');
  assert.equal(calendar.start(date), origin + '/auth/login?resume=1');
  assert.deepEqual([...task.items.values()], ['/tasks/42?view=talk#talk']);
  assert.equal(calendar.finish(), origin + date);
  assert.equal(task.finish(), origin + '/tasks/42?view=talk#talk');
  assert.equal(task.items.size, 0);
  assert.equal(task.finish(), origin + '/');
  task.start('/tasks/42?view=log&all=1#e7');
  assert.equal(task.finish(), origin + '/tasks/42?view=log&all=1#e7');
});

test('only known reading views and anchors are restored', () => {
  const t = tab();
  t.start('/mine?view=wrap#unknown');
  assert.equal(t.finish(), origin + '/mine?view=wrap');
  for (const target of ['//other.example.test', '/auth/callback', '/auth/login', '/logout', '/files/1', '/api/v1/me']) {
    t.start('/mine');
    t.items.set(t.items.keys().next().value, target);
    assert.equal(t.finish(), origin + '/');
    assert.equal(t.items.size, 0);
  }
});
