// Only restore Mission reading views. The destination page still checks access.
(() => {
  const key = 'mission.login.return';
  const pages = [
    [/^\/$/, 'q tag category project status effort place medal unlock scope cal need mine page date who'],
    [/^\/tasks\/\d+$/, 'view all split'],
    [/^\/mine$/, 'view'],
  ];

  function readingPage(path) {
    if (!path || !path.startsWith('/') || path.startsWith('//')) return '';
    const url = new URL(path, location.origin);
    const page = pages.find(([pattern]) => pattern.test(url.pathname));
    if (!page || url.origin !== location.origin) return '';
    const keep = page[1].split(' ');
    for (const name of [...url.searchParams.keys()]) {
      if (!keep.includes(name)) url.searchParams.delete(name);
    }
    if (!/^#(need|main|talk|log|results|files|context|topics|progress|full|pieces|split|work|hand|extend|phase|e\d+)$/.test(url.hash)) url.hash = '';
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
