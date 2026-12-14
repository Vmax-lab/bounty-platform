/* 任务页：分工、成果、讨论、动态几栏原地切换（没有脚本时，页签是普通链接，照样能用）。 */
(() => {
  const work = document.querySelector('[data-work]');
  if (!work) return;
  const panes = [...work.querySelectorAll('[data-pane]')];
  const tabs = [...work.querySelectorAll('.work-tabs [data-open-pane]')];

  function open(key, link) {
    if (!panes.some(pane => pane.dataset.pane === key)) return false;
    panes.forEach(pane => { pane.hidden = pane.dataset.pane !== key; });
    tabs.forEach(tab => tab.dataset.openPane === key ? tab.setAttribute('aria-current', 'true') : tab.removeAttribute('aria-current'));
    if (link) history.replaceState(null, '', link.href);
    return true;
  }

  document.querySelectorAll('[data-open-pane]').forEach(link => link.addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || !open(link.dataset.openPane, link)) return;
    event.preventDefault();
    if (!work.contains(link)) {   // 从旁边的「交成果」过来：滚到表单，直接能写
      work.scrollIntoView({behavior: document.documentElement.dataset.motion === 'off' ? 'auto' : 'smooth'});
      work.querySelector('[data-pane]:not([hidden]) textarea')?.focus({preventScroll: true});
    }
  }));

  // 以前的链接（…#talk、#pieces）直接打开那一栏
  if (open(location.hash.slice(1)) && location.hash !== '#work') work.scrollIntoView();
})();
