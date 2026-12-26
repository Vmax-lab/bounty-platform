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
  function navigate(mode, path, click) {
    let next, onClick;
    const location = new URL(path, origin);
    location.replace = href => { next = new URL(href, origin).href; };
    const document = {
      currentScript: {dataset: {return: mode}},
      addEventListener(event, handler) { if (event === 'click') onClick = handler; },
      getElementById(id) {
        if (id === 'login' && mode === 'login') return {href: origin + '/auth/login'};
        if (id === 'home') return {href: origin + '/'};
      },
    };
    vm.runInNewContext(script, {document, location, sessionStorage, URL});
    if (click) {
      assert.equal(next, undefined, 'reading a page must not trigger a redirect');
      onClick({button: 0, target: {closest: () => true}, ...click});
    }
    return next;
  }
  return {
    items, start: path => navigate('login', path), finish: () => navigate('finish', '/auth/return'),
    leave: (path, click = {}) => navigate('remember', path, click),
    resume: () => navigate('resume', '/resume?next=https://other.example.test/#talk'),
  };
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

test('resume a document, filters, notes, posts and the CLI approval step only', () => {
  const t = tab();
  for (const [requested, expected = requested] of [
    ['/?from=home'], ['/library/2?rev=3#who'], ['/library/asks/4#q5'],
    ['/library?where=author:one&where=tag:two&view=table#lib-asked'],
    ['/tasks/archive?kind=team&scope=mine'], ['/tasks/42/edit'], ['/notes/u/3?before=5#n2'],
    ['/team/work/4?period=week#w-tasks'], ['/talk/9#p54'], ['/project?name=book#who'],
    ['/cli?login=1#login', '/cli#login'], ['/talk/new?task=3&body=omit', '/talk/new?task=3'],
    ['/library/new?task=3&title=omit&body=omit', '/library/new?task=3'],
  ]) {
    assert.equal(t.start(requested), origin + '/auth/login?resume=1', requested);
    assert.equal(t.finish(), origin + expected);
  }
  for (const path of ['/files/2/bytes', '/tasks/calendar', '/library/asks/4/state']) {
    assert.equal(t.start(path), origin + '/auth/login');
    assert.equal(t.items.size, 0);
  }
});

test('a morning paper link resumes, but nothing that acts on it', () => {
  const t = tab();
  for (const [requested, expected = requested] of [
    ['/daily'], ['/daily/2026-12-25'], ['/daily/item/41'], ['/daily/archive'],
    ['/daily/archive?q=cloth&kind=paper&tag=VLA&saved=1&page=2'],
    ['/daily?topic=gs&format=json', '/daily'], ['/daily/item/41?format=json&saved=1', '/daily/item/41'],
    ['/daily/archive?q=cloth&format=json&next=/logout', '/daily/archive?q=cloth'],
  ]) {
    assert.equal(t.start(requested), origin + '/auth/login?resume=1', requested);
    assert.equal(t.finish(), origin + expected);
  }
  for (const path of ['/daily/item/41/save', '/daily/item/41/detail', '/daily/item/41/talk', '/daily/item/41/task', '/daily/item/41/status',
    '/daily/', '/daily/item', '/daily/item/', '/daily/item/x', '/daily/item/41/', '/daily/2026-12-2', '/daily/2026-12-255', '/daily/2026-12-25/x',
    '/daily/archive/2', '/dailyx', '/x/daily']) {
    assert.equal(t.start(path), origin + '/auth/login', path);
    assert.equal(t.items.size, 0);
  }
});

test('two tabs return from settings once, independently of login and its pending target', () => {
  const one = tab(), two = tab();
  const date = '/?cal=day&date=2026-12-22&who=7';
  one.start('/notes#n1');
  one.leave('/tasks/42?view=talk&code=omit#talk');
  two.leave(date);
  assert.deepEqual([...one.items.values()], ['/notes#n1', '/tasks/42?view=talk#talk']);
  assert.equal(two.resume(), origin + date);
  assert.equal(one.resume(), origin + '/tasks/42?view=talk#talk');
  assert.equal(one.resume(), origin + '/');
  assert.equal(one.finish(), origin + '/notes#n1');
  assert.equal(one.items.size + two.items.size, 0);
});

test('only a normal same-tab click on a marked settings link saves the current view', () => {
  const t = tab();
  t.leave('/mine?view=wrap');
  for (const click of [{target: {closest: () => null}}, {metaKey: true}, {shiftKey: true},
    {ctrlKey: true}, {altKey: true}, {button: 1}, {defaultPrevented: true}]) {
    t.leave('/notes', click);
  }
  assert.equal(t.resume(), origin + '/mine?view=wrap');
  t.leave('/mine');
  t.leave('/files/2/bytes');
  assert.equal(t.resume(), origin + '/');
  t.leave('/library/4?rev=1#main');
  t.leave('/cli?login=1#login');
  assert.equal(t.resume(), origin + '/cli#login');
});

test('portal returns discard unrecognized stored destinations and ignore URL parameters', () => {
  const t = tab();
  for (const path of ['//other.example.test/', '/resume', '/auth/return', '/signed-out', '/logout', '/api/v1/me', '/files/2']) {
    t.leave('/mine');
    t.items.set(t.items.keys().next().value, path);
    assert.equal(t.resume(), origin + '/');
    assert.equal(t.items.size, 0);
  }
});
