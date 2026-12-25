/* 存成图片和学期绘卷。
   图片在浏览器里现场画：先拼一张纯 SVG（不引用任何外部资源），再画到 canvas 上导出 PNG，不经过服务器。
   手机浏览器经常不支持直接下载，所以导出后先弹出预览，可以长按保存。 */
(() => {
  const feel = window.bounty || {play() { return null; }, sfx() {}, toast() {}, countTo(el, to) { el.textContent = to; return Promise.resolve(); }, motionOn: () => false, B: 'ease', C: 'ease', D: 'ease'};
  const FONT = "'Hiragino Sans','PingFang SC','Noto Sans CJK SC','Source Han Sans SC','Microsoft YaHei',sans-serif";
  const NUM = "'Helvetica Neue',Helvetica,Arial,sans-serif";
  const esc = text => String(text ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const template = document.querySelector('template[data-medal-template]');
  // 把页面里的勋章 SVG 嵌进大图：只改位置和大小
  const medalAt = (key, x, y, size) => (template?.content.querySelector(`[data-key="${key}"]`)?.innerHTML || '')
    .replace('<svg ', `<svg x="${x}" y="${y}" width="${size}" height="${size}" `);
  const today = () => { const d = new Date(); return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`; };

  // 印章：四个字两列、三个字一列，从右往左读
  function sealSvg(name, color, x, y, size) {
    const chars = [...name];
    if (!chars.length) return '';
    const cols = chars.length === 4 ? 2 : 1;
    const rows = Math.ceil(chars.length / cols);
    const cell = (size - 24) / Math.max(rows, cols);
    const w = cols * cell + 24;
    const h = rows * cell + 24;
    const text = chars.map((ch, i) => {
      const col = cols - 1 - Math.floor(i / rows);
      const row = i % rows;
      return `<text x="${x + 12 + col * cell + cell / 2}" y="${y + 12 + row * cell + cell * 0.82}" font-size="${cell * 0.9}" font-weight="900" text-anchor="middle" fill="${color}">${esc(ch)}</text>`;
    }).join('');
    return `<g transform="rotate(-6 ${x + w / 2} ${y + h / 2})"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10" fill="#FFFDF7" stroke="${color}" stroke-width="6"/>${text}</g>`;
  }

  function plateImage(d) {
    const W = 1200, H = 720;
    const accent = d.hue === '#F2B700' ? '#2866B1' : '#F2B700';
    const medals = (d.medals || []).slice(0, 3).map((key, i) =>
      `<circle cx="${64 + i * 168 + 70}" cy="${470 + 70}" r="76" fill="#fff"/>${medalAt(key, 64 + i * 168, 470, 140)}`).join('');
    const empty = Array.from({length: 3 - Math.min(3, (d.medals || []).length)}, (_, i) =>
      `<circle cx="${64 + ((d.medals || []).length + i) * 168 + 70}" cy="540" r="66" fill="none" stroke="#fff" stroke-width="5" stroke-dasharray="14 12"/>`).join('');
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
      <style>text{font-family:${FONT}}.num{font-family:${NUM}}</style>
      <defs><clipPath id="c"><rect width="${W}" height="${H}" rx="56"/></clipPath><clipPath id="b"><rect x="780" y="190" width="340" height="340" rx="22"/></clipPath></defs>
      <g clip-path="url(#c)">
        <rect width="${W}" height="${H}" fill="${d.hue}"/>
        ${d.build && window.yuiBlocks ? `<rect x="766" y="176" width="368" height="368" rx="32" fill="#fff"/><g clip-path="url(#b)">${window.yuiBlocks.markup(d.build).replace('<svg ', '<svg x="780" y="190" width="340" height="340" ')}</g>` : `
        <g transform="translate(80 0) scale(4)">
          <path d="M280 180H150A130 130 0 0 1 280 50Z" fill="${accent}"/>
          <circle cx="168" cy="34" r="3.4" fill="#fff"/><circle cx="180" cy="34" r="3.4" fill="#fff"/><circle cx="191" cy="34" r="3.4" fill="#fff"/>
          <path d="M198 34H246" stroke="#fff" stroke-width="6.8" stroke-linecap="round"/><circle cx="152" cy="34" r="7" fill="#1B1D2A"/>
        </g>`}
        ${d.complete ? `<rect x="14" y="14" width="${W - 28}" height="${H - 28}" rx="44" fill="none" stroke="#F2B700" stroke-width="12"/><rect x="34" y="34" width="${W - 68}" height="${H - 68}" rx="30" fill="none" stroke="#fff" stroke-width="3"/>` : ''}
      </g>
      <rect x="64" y="64" width="150" height="56" rx="28" fill="#fff"/><text class="num" x="139" y="102" font-size="30" font-weight="800" text-anchor="middle" fill="#1B1D2A">Lv.${d.level}</text>
      <rect x="226" y="64" width="${40 + [...d.level_name].length * 30}" height="56" rx="28" fill="#1B1D2A"/><text x="${246 + [...d.level_name].length * 15}" y="101" font-size="28" font-weight="800" text-anchor="middle" fill="#fff">${esc(d.level_name)}</text>
      ${d.complete ? `<rect x="${246 + [...d.level_name].length * 30 + 16}" y="64" width="150" height="56" rx="28" fill="#F2B700"/><text x="${246 + [...d.level_name].length * 30 + 91}" y="101" font-size="28" font-weight="800" text-anchor="middle" fill="#1B1D2A">全收集</text>` : ''}
      <text x="64" y="330" font-size="128" font-weight="800" fill="#fff">${esc(d.name)}</text>
      ${d.title ? sealSvg(d.title.name, d.title.color, d.build ? 620 : 1000, 60, d.build ? 120 : 150) : ''}
      ${medals}${empty}
      <text x="64" y="${H - 40}" font-size="24" font-weight="700" fill="#fff" fill-opacity=".85">結 YUI · ${d.total} 枚勋章 · ${d.xp} 经验 · ${today()}</text>
    </svg>`;
    return {svg, w: W, h: H};
  }

  function wrap(text, size, maxLines = 3) {
    const lines = [];
    let line = '';
    for (const ch of [...String(text || '')]) {
      line += ch;
      if (line.length >= size) { lines.push(line); line = ''; }
    }
    if (line) lines.push(line);
    return lines.slice(0, maxLines);
  }

  function recapImage(d) {
    const W = 1080, H = 1520;
    const projs = (d.projects || []).slice(0, 5);
    const totalShare = projs.reduce((s, p) => s + Math.max(1, p.share_pct || 1), 0) || 1;
    let rx = 80;
    const barW = 920;
    const ribbon = projs.map((p, idx) => {
      const segW = idx === projs.length - 1 ? Math.max(12, 80 + barW - rx) : Math.max(18, Math.round(barW * Math.max(1, p.share_pct || 1) / totalShare) - 4);
      const rect = `<rect x="${rx}" y="618" width="${segW}" height="20" rx="10" fill="${esc(p.color || '#2866B1')}"/>`;
      rx += segW + 4;
      return rect;
    }).join('');

    const projRows = projs.map((p, i) => {
      const y = 696 + i * 70;
      const head = [...(p.headline || '')].slice(0, 22).join('') + ([...(p.headline || '')].length > 22 ? '…' : '');
      return `<circle cx="96" cy="${y - 10}" r="9" fill="${esc(p.color || '#2866B1')}"/>
        <text x="122" y="${y}" font-size="30" font-weight="800" fill="#fff">${esc(p.name)}</text>
        <text x="996" y="${y}" font-size="26" font-weight="800" text-anchor="end" fill="#fff" fill-opacity=".75" class="num">${p.share_pct || 0}%</text>
        <text x="122" y="${y + 32}" font-size="22" font-weight="600" fill="#fff" fill-opacity=".68">${esc(head)}</text>`;
    }).join('');

    const medalsY = projs.length ? Math.max(980, 696 + projs.length * 70 + 36) : 780;
    const medals = (d.medals || []).slice(0, 6).map(([key, n], i) =>
      `${medalAt(key, 80 + i * 154, medalsY, 118)}<text class="num" x="${80 + i * 154 + 59}" y="${medalsY + 150}" font-size="26" font-weight="800" text-anchor="middle" fill="#fff">×${n}</text>`).join('');

    const quoteY = medalsY + (d.medals?.length ? 215 : 40);
    const quote = d.quote ? wrap(`「${d.quote.text}」`, 18, 2) : [];
    const taglineLines = d.tagline ? wrap(d.tagline, 20, 2) : [];
    const firstMetric = d.done ? [d.done, '个任务'] : [d.steps || 0, '份贡献'];
    const modeTag = d.has_private ? (d.mode === 'full' ? ' · 个人完整版' : ' · 公开分享版') : '';

    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
      <style>text{font-family:${FONT}}.num{font-family:${NUM}}</style>
      <rect width="${W}" height="${H}" fill="#1B1D2A"/>
      <circle cx="965" cy="120" r="195" fill="#E54465"/>
      <rect x="830" y="${H - 240}" width="250" height="240" fill="#2866B1"/>
      <path d="M${W} ${H}H860A220 220 0 0 1 ${W} ${H - 220}Z" fill="#F2B700"/>
      ${[0, 1, 2, 3, 4].map(i => `<circle cx="${520 + i * 28}" cy="112" r="6" fill="#fff"/>`).join('')}
      <rect x="80" y="84" width="${60 + [...d.term].length * 28}" height="56" rx="28" fill="#F2B700"/>
      <text x="${110 + [...d.term].length * 14}" y="122" font-size="28" font-weight="800" text-anchor="middle" fill="#1B1D2A">${esc(d.term)}</text>
      ${d.seal ? sealSvg(d.seal, '#D9383A', 838, 174, 152) : ''}
      <text x="80" y="264" font-size="92" font-weight="800" fill="#fff">${esc(d.name)}</text>
      ${taglineLines.length
        ? taglineLines.map((line, i) => `<text x="80" y="${330 + i * 44}" font-size="32" font-weight="800" fill="#FFF6D6">${esc(line)}</text>`).join('')
        : `<text x="80" y="330" font-size="34" font-weight="700" fill="#fff" fill-opacity=".7">的这一学期</text>`}
      ${[firstMetric, [`+${d.gained}`, '经验'], [d.helped, '位队友']].map(([n, unit], i) =>
        `<text class="num" x="${80 + i * 316}" y="512" font-size="108" font-weight="700" fill="#fff">${n}</text><text x="${80 + i * 316}" y="566" font-size="30" font-weight="700" fill="#fff" fill-opacity=".72">${unit}</text>`).join('')}
      ${ribbon}
      ${projRows}
      ${medals}
      ${quote.map((line, i) => `<text x="80" y="${quoteY + i * 48}" font-size="34" font-weight="800" fill="#FFF6D6">${esc(line)}</text>`).join('')}
      ${d.quote ? `<text x="80" y="${quoteY + quote.length * 48 + 8}" font-size="24" font-weight="700" fill="#fff" fill-opacity=".68">— ${esc(d.quote.by)}</text>` : ''}
      <text x="80" y="${H - 64}" font-size="26" font-weight="700" fill="#fff" fill-opacity=".85">結 YUI · Lv.${d.level} ${esc(d.level_name)}${modeTag} · ${today()}</text>
    </svg>`;
    return {svg, w: W, h: H};
  }

  async function savePng({svg, w, h}, filename) {
    const url = URL.createObjectURL(new Blob([svg], {type: 'image/svg+xml;charset=utf-8'}));
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      canvas.getContext('2d').drawImage(img, 0, 0, w, h);
      const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      preview(URL.createObjectURL(png), filename);
    } catch {
      feel.toast('<span>这个浏览器画不出图片，换 Chrome 或 Edge 试试</span>');
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  function preview(src, filename) {
    const dialog = document.createElement('dialog');
    dialog.className = 'share-dialog';
    dialog.innerHTML = `<img alt="${esc(filename)}" src="${src}"><p>手机上长按图片也能保存。</p>
      <div class="share-actions"><a class="btn" download="${esc(filename)}" href="${src}">下载图片</a><button type="button" class="btn btn-line">关闭</button></div>`;
    document.body.append(dialog);
    dialog.querySelector('button').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => { dialog.remove(); URL.revokeObjectURL(src); });
    dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
    dialog.showModal();
    feel.sfx('tap');
  }

  const read = id => { try { return JSON.parse(document.getElementById(id).textContent); } catch { return null; } };
  document.querySelector('[data-save-plate]')?.addEventListener('click', () => {
    const data = read('plate-data');
    if (data) savePng(plateImage(data), `結YUI-名牌-${data.name}.png`);
  });

  /* ---------- 学期绘卷：公开分享版 / 个人完整版实时切换 ---------- */
  let shareMode = 'public';
  const recapRaw = read('recap-data');
  const activeRecap = () => {
    if (!recapRaw) return null;
    if (recapRaw.public && recapRaw.full) return recapRaw[shareMode] || recapRaw.public;
    return recapRaw;
  };

  function syncPreview(d) {
    const card = document.querySelector('[data-recap-preview]');
    if (!card || !d) return;
    const tagEl = card.querySelector('[data-rc-tagline]');
    if (tagEl) tagEl.textContent = d.tagline || '';
    const ribbonEl = card.querySelector('[data-rc-ribbon]');
    if (ribbonEl && d.projects) {
      ribbonEl.innerHTML = d.projects.map(p => `<span style="flex:${p.share_pct} 0 6px;--pc:${esc(p.color)}"></span>`).join('');
    }
    const projsEl = card.querySelector('[data-rc-projs]');
    if (projsEl && d.projects) {
      projsEl.innerHTML = d.projects.slice(0, 5).map(p =>
        `<li><span class="rp-name" style="--pc:${esc(p.color)}"><i aria-hidden="true"></i>${esc(p.name)}</span><span class="rp-pct">${p.share_pct}%</span></li>`).join('');
    }
    const quoteEl = card.querySelector('[data-rc-quote]');
    if (quoteEl) {
      if (d.quote) {
        quoteEl.hidden = false;
        quoteEl.innerHTML = `「${esc(d.quote.text)}」<cite>— ${esc(d.quote.by)}</cite>`;
      } else {
        quoteEl.hidden = true;
      }
    }
    const footEl = card.querySelector('[data-rc-foot]');
    if (footEl) {
      const suffix = d.has_private ? (d.mode === 'full' ? ' · 个人完整版' : ' · 公开版') : '';
      footEl.textContent = `結 YUI · Lv.${d.level} ${d.level_name}${suffix}`;
    }
    const hint = document.querySelector('[data-share-hint]');
    if (hint) {
      hint.textContent = shareMode === 'full'
        ? '当前为个人完整版（含私密项目名称），适合自己留档。'
        : '私密项目已自动折叠为「内部专项」，可直接发群或朋友圈。';
    }
  }

  document.querySelectorAll('[data-share-mode]').forEach(btn => btn.addEventListener('click', () => {
    shareMode = btn.dataset.shareMode === 'full' ? 'full' : 'public';
    document.querySelectorAll('[data-share-mode]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
    syncPreview(activeRecap());
    feel.sfx('tap');
  }));

  document.querySelector('[data-save-recap]')?.addEventListener('click', () => {
    const data = activeRecap();
    if (!data) return;
    const tag = data.has_private && data.mode === 'full' ? '-完整版' : '';
    savePng(recapImage(data), `結YUI-${data.term}绘卷-${data.name}${tag}.png`);
  });

  /* ---------- 称号墙：点一下，印章先盖下去再提交 ---------- */
  document.querySelectorAll('[data-title-form]').forEach(form => form.addEventListener('submit', event => {
    const seal = form.querySelector('.hanko');
    const motion = feel.play(seal, [{transform: 'scale(1.5) rotate(-20deg)', opacity: .4}, {transform: 'scale(.92) rotate(-6deg)', opacity: 1, offset: .6}, {transform: 'rotate(-6deg)'}], {duration: 300, easing: feel.D});
    feel.sfx('stamp');
    if (!motion) return;
    event.preventDefault();
    motion.finished.then(() => HTMLFormElement.prototype.submit.call(form));
  }));

  /* ---------- 学期绘卷：翻屏动效、数字计数、印章落印音效、章节书签高亮 ---------- */
  const slides = document.querySelectorAll('.slide');
  if (slides.length) {
    if (!('IntersectionObserver' in window) || !feel.motionOn()) slides.forEach(slide => slide.classList.add('in'));
    else {
      const seen = new IntersectionObserver(entries => entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        const slide = entry.target;
        slide.classList.add('in');
        seen.unobserve(slide);
        slide.querySelectorAll('[data-count]').forEach(el => {
          const to = Number(el.dataset.count);
          if (to > 1) feel.countTo(el, to, {from: 0, duration: 900, onTick: k => feel.sfx('tick', {pitch: 1 + k * 0.6})});
        });
        if (slide.querySelector('[data-recap-seal]')) setTimeout(() => feel.sfx('stamp'), 280);
      }), {threshold: 0.25});
      slides.forEach(slide => seen.observe(slide));
    }

    const railLinks = [...document.querySelectorAll('.recap-rail a')];
    if (railLinks.length && 'IntersectionObserver' in window) {
      const byId = new Map(railLinks.map(a => [a.getAttribute('href').slice(1), a]));
      const track = new IntersectionObserver(entries => {
        const hit = entries.filter(e => e.isIntersecting).sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
        if (!hit || !byId.has(hit.target.id)) return;
        railLinks.forEach(a => a.classList.toggle('active', a === byId.get(hit.target.id)));
      }, {threshold: [0.25, 0.55]});
      slides.forEach(s => { if (s.id && byId.has(s.id)) track.observe(s); });
    }
  }

  /* ---------- 编纂进行中：轻轮询进度，完成后自动刷新 ---------- */
  const root = document.querySelector('[data-recap-poll]');
  if (root) {
    const pollUrl = root.dataset.recapPoll;
    const progressEl = root.querySelector('[data-recap-progress]');
    let tries = 0;
    const timer = setInterval(async () => {
      tries += 1;
      if (tries > 60) { clearInterval(timer); return; }
      try {
        const res = await fetch(pollUrl, {headers: {'Accept': 'application/json'}});
        if (!res.ok) return;
        const info = await res.json();
        if (info.state === 'ready' || info.state === 'failed') {
          clearInterval(timer);
          location.reload();
        } else if (progressEl && info.total_projects) {
          progressEl.textContent = `图书管理员正在编纂绘卷（已完成 ${info.ready_projects}/${info.total_projects} 条战线）…`;
        }
      } catch { /* 网络偶发波动时静默跳过 */ }
    }, 5000);
  }
})();
