// Only restore Mission reading views. The destination page still checks access.
(() => {
  const action = document.currentScript.dataset.return;
  // A login can happen during a portal visit. Each trip consumes only its own target.
  const key = action === 'remember' || action === 'resume' ? 'mission.portal.return' : 'mission.login.return';
  const pages = [
    [/^\/$/, 'from q tag category project status effort place medal unlock scope cal need mine page date who'],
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
    [/^\/daily(?:\/\d{4}-\d{2}-\d{2}|\/item\/\d+)?$/, ''],
    [/^\/daily\/archive$/, 'q kind tag saved page'],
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

  function remember() {
    try {
      sessionStorage.removeItem(key);
      const target = readingPage(location.pathname + location.search + location.hash);
      if (!target) return false;
      sessionStorage.setItem(key, target);
      return true;
    } catch { return false; }
  }

  if (action === 'remember') {
    document.addEventListener('click', event => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      if (event.target.closest('.top a[data-portal-return]')) remember();
    });
  } else if (action === 'login') {
    const to = new URL(document.getElementById('login').href);
    if (remember()) to.searchParams.set('resume', '1');
    location.replace(to.href);
  } else if (action === 'finish' || action === 'resume') {
    let to;
    try {
      const target = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      to = readingPage(target);
    } catch { /* Missing or invalid target: go to Discover. */ }
    location.replace(to || document.getElementById('home').href);
  }
})();
