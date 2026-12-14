/* 任务页：从别处点过来的链接（#talk、#full、#results……）直接把那一栏展开。没有脚本时，自己点开照样能看。 */
(() => {
  const open = (id, focus) => {
    const box = id && document.getElementById(id);
    if (!box || box.tagName !== 'DETAILS') return false;
    box.open = true;
    box.scrollIntoView({behavior: document.documentElement.dataset.motion === 'off' ? 'auto' : 'smooth'});
    if (focus) box.querySelector('summary')?.focus({preventScroll: true});
    return true;
  };
  document.querySelectorAll('[data-open-fold]').forEach(link => link.addEventListener('click', event => {
    if (open(link.hash.slice(1), true)) event.preventDefault();
  }));
  open(location.hash.slice(1));
  addEventListener('hashchange', () => open(location.hash.slice(1)));
})();
