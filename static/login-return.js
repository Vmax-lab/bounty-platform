// Only restore Mission reading views. The destination page still checks access.
(() => {
  const key = 'mission.login.return';
  const pages = [
    [/^\/$/, 'q tag category project status effort place medal unlock scope cal need mine page date who'],
    [/^\/tasks\/\d+$/, 'view all split'],
    [/^\/mine$/, 'view'],
    [/^\/project$/, 'name view who'],
    [/^\/tasks\/archive$/, 'scope status kind q'],
    [/^\/tasks\/new$/, 'kind project from_note'],
    [/^\/(?:tasks\/(?:trash|\d+\/edit)|tags|honors|big|shame|cli)$/, ''],
    [/^\/talk$/, 'q scope offset'],
    [/^\/talk\/new$/, 'task'],
    [/^\/talk\/\d+$/, ''],
    [/^\/notes(?:\/(?:at|team|[un]\/\d+))?$/, 'before scope task'],
    [/^\/team\/work(?:\/\d+)?$/, 'period'],
    [/^\/library$/, 'queue q shelved at project where view sort all'],
    [/^\/library\/\d+$/, 'rev'],
    [/^\/library\/new$/, 'task project folder at ask'],
    [/^\/library\/(?:leads|asks\/\d+|\d+\/(?:edit|share))$/, ''],
    [/^\/recap$/, 'term'],
    [/^\/play\/blocks$/, 'id'],
    [/^\/play\/lines$/, 'level'],
    [/^\/play\/stamp$/, 'mode'],
    [/^\/play(?:\/lines\/(?:daily(?:\/\d{4}-\d{2}-\d{2}\/\d+)?|random(?:\/\d+)?))?$/, ''],
  ];

  const anchors = new Set([
    'main', 'need', 'dirs', 'talk', 'log', 'results', 'files', 'context', 'topics', 'progress', 'full',
    'pieces', 'split', 'work', 'hand', 'extend', 'phase', 'who', 'jot', 'todos', 'reply', 'lib-asked',
    'lib-tree', 'drop', 'case', 'titles', 'week', 'team', 'together', 'w-medals', 'w-tasks', 'login',
  ]);

  function readingPage(path) {
    if (!path || !path.startsWith('/') || path.startsWith('//')) return '';
    const url = new URL(path, location.origin);
    const page = pages.find(([pattern]) => pattern.test(url.pathname));
    if (!page || url.origin !== location.origin) return '';
    const keep = page[1].split(' ');
    for (const name of [...url.searchParams.keys()]) {
      if (!name || !keep.includes(name)) url.searchParams.delete(name);
    }
    if (!anchors.has(url.hash.slice(1)) && !/^#[enpq]\d+$/.test(url.hash)) url.hash = '';
    return url.pathname + url.search + url.hash;
  }

  const login = document.getElementById('login');
  if (login) {
    const to = new URL(login.href);
    try {
      const target = readingPage(location.pathname + location.search + location.hash);
      if (target) {
        sessionStorage.setItem(key, target);
        to.searchParams.set('resume', '1');
      }
    } catch { /* Storage unavailable: use the normal login. */ }
    location.replace(to.href);
  } else {
    let to;
    try {
      const target = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      to = readingPage(target);
    } catch { /* Missing or invalid target: go to Discover. */ }
    location.replace(to || document.getElementById('home').href);
  }
})();
