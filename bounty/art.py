"""页面上的图形。大任务是一片海：一份分工一道浪，浪的样子就是它做到哪了，做完的越多太阳升得越高。"""
from markupsafe import Markup, escape

INK = '#1B1D2A'
ORDER = {'done': 0, 'review': 1, 'active': 2, 'open': 3}   # 从底下往上堆：做完的垫底，缺人的浮在最上面
STEP = .62      # 后一排比前一排高出几个半径


def _rows(n, r_of):
    """n 道浪分几排堆得最大：每一排比前一排少一道，坐在前一排的缝里。返回 (排数, 最底排几道, 半径)。"""
    best = (1, n, 0)
    for rows in range(1, min(n, 6) + 1):
        wide = -(-(n + rows * (rows - 1) // 2) // rows)
        if wide < rows:
            break
        r = r_of(rows, wide)
        if r > best[2]:
            best = (rows, wide, r)
    return best


def sea(waves, width=560, height=104, biggest=46):
    """waves 是 [(状态, 名字, 链接或空)]。每一排是单独一层，晃动时只移动整层，不重画里面的图形。
    一起返回这堆浪原本的宽和高，太阳按它定位。"""
    waves = sorted(waves, key=lambda wave: ORDER[wave[0]])
    rows, wide, r = _rows(len(waves), lambda rows, wide: min(biggest, width / (2 * wide), height / (1 + STEP * (rows - 1))))
    line, box_w, box_h = max(1.6, r * .075), 2 * wide * r, r * (1 + STEP * (rows - 1)) + 2
    layers, at = [], 0
    for k in range(rows):
        shapes = []
        for i in range(min(wide - k, len(waves) - at)):
            status, name, href = waves[at]
            x, y = box_w - r - 2 * r * i - r * k, box_h - r * STEP * k
            rings = ''.join(f'<circle class="r" cx="{x:.1f}" cy="{y:.1f}" r="{r * part:.1f}"/>' for part in (.72, .46, .2))
            dash = f' stroke-dasharray="{line * 2.4:.1f} {line * 2:.1f}"' if status == 'open' else ''
            shape = (f'<circle class="b" cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}"/>{rings}'
                     f'<circle class="o" cx="{x:.1f}" cy="{y:.1f}" r="{r - line / 2:.1f}"{dash}/>')
            if href:   # 下面的分工列表里有同样的链接，键盘不用在这里再走一遍
                shape = f'<a href="{escape(href)}" tabindex="-1"><title>{escape(name)}</title>{shape}</a>'
            shapes.append(f'<g class="w {status}" style="--i:{at}">{shape}</g>')
            at += 1
        layers.append(f'<svg class="sea-row" style="--k:{k};max-width:{box_w:.0f}px" viewBox="0 0 {box_w:.1f} {box_h:.1f}" '
                      f'stroke-width="{line:.1f}">{"".join(shapes)}</svg>')
    return dict(rows=Markup(''.join(reversed(layers))), w=round(box_w), h=round(box_h))


def poster(kind, task_id):
    """任务海报上的构图：半天内是「点」，一两天是「线」，一周左右是「面」，各有几种。"""
    shapes = POSTERS[kind][task_id % len(POSTERS[kind])]
    # 每个图形：往哪边让开一点（跟着鼠标走），和画法
    drawn = ''.join(f'<g class="fl" style="--i:{i};--fx:{x}px;--fy:{y}px">{shape}</g>' for i, (x, y, shape) in enumerate(shapes))
    return Markup(f'<svg class="poster" viewBox="0 0 400 180" preserveAspectRatio="xMaxYMid slice" aria-hidden="true">{drawn}</svg>')


def _dots(xs, ys, r=5):
    return ''.join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="#fff"/>' for x in xs for y in ys)


def _bar(x1, y1, x2, y2, w, color):
    return f'<path d="M{x1} {y1} {x2} {y2}" stroke="{color}" stroke-width="{w}" stroke-linecap="round"/>'


SUN = 'var(--sun)'
POSTERS = {
    'light': (
        ((6, -4, '<circle cx="338" cy="104" r="84" fill="#fff"/>'), (-12, 6, f'<circle cx="222" cy="52" r="16" fill="{INK}"/>'),
         (-8, -8, f'<circle cx="250" cy="142" r="8" fill="{SUN}"/>')),
        ((-6, 0, _dots((214, 244, 274, 304, 334, 364), (38, 68, 98, 128, 158))), (10, -6, f'<circle cx="319" cy="83" r="38" fill="{INK}"/>'),
         (14, -10, f'<circle cx="319" cy="83" r="13" fill="{SUN}"/>')),
        ((4, 4, '<circle cx="352" cy="60" r="96" fill="#fff"/>'), (8, 6, f'<circle cx="352" cy="60" r="52" fill="{SUN}"/>'),
         (-12, 8, f'<circle cx="236" cy="132" r="22" fill="{INK}"/>')),
    ),
    'standard': (
        ((10, -6, _bar(292, 196, 372, -16, 30, '#fff')), (-8, 6, _bar(246, 196, 326, -16, 12, INK)), (-14, 10, f'<circle cx="222" cy="58" r="13" fill="{SUN}"/>')),
        ((8, 0, _bar(292, 74, 420, 74, 26, '#fff')), (0, 0, _dots((214, 240, 264), (74,), 8)), (-8, 0, _bar(250, 128, 340, 128, 10, INK)),
         (-14, 0, f'<circle cx="222" cy="128" r="8" fill="{SUN}"/>')),
        ((6, 8, '<path d="M214 196A132 132 0 0 1 420 84" fill="none" stroke="#fff" stroke-width="26"/>'),
         (10, 4, f'<path d="M268 196A84 84 0 0 1 420 138" fill="none" stroke="{INK}" stroke-width="11"/>'), (-10, -8, f'<circle cx="258" cy="46" r="14" fill="{SUN}"/>')),
        ((8, 0, _bar(364, 54, 364, 200, 24, '#fff')), (4, 0, _bar(324, 98, 324, 200, 24, '#fff')), (-4, 0, _bar(284, 34, 284, 200, 24, INK)),
         (-8, 0, _bar(244, 124, 244, 200, 24, '#fff')), (0, -12, f'<circle cx="324" cy="44" r="15" fill="{SUN}"/>')),
        ((-6, -10, f'<circle cx="304" cy="76" r="54" fill="{SUN}"/>'), (10, 0, _bar(236, 92, 430, 92, 9, '#fff')), (-10, 0, _bar(212, 118, 372, 118, 13, INK)),
         (14, 0, _bar(254, 150, 430, 150, 19, '#fff'))),
        ((8, 6, '<path d="M206 154 264 62 322 130 420 18" fill="none" stroke="#fff" stroke-width="22" stroke-linecap="round" stroke-linejoin="round"/>'),
         (-6, -8, f'<circle cx="264" cy="62" r="21" fill="{INK}"/>'), (6, -6, f'<circle cx="322" cy="130" r="13" fill="{SUN}"/>')),
    ),
    'major': (
        ((10, 0, '<path d="M310 -10A100 100 0 0 1 310 190Z" fill="#fff"/>'), (-4, 0, f'<rect x="276" y="34" width="14" height="112" rx="7" fill="{INK}"/>'),
         (-10, 0, '<rect x="248" y="52" width="9" height="76" rx="4.5" fill="#fff"/>'), (-16, 0, f'<rect x="222" y="68" width="9" height="44" rx="4.5" fill="{SUN}"/>')),
        ((6, 6, '<path d="M420 190H250A150 150 0 0 1 400 40H420Z" fill="#fff"/>'), (-8, 8, f'<rect x="206" y="112" width="70" height="70" fill="{INK}"/>'),
         (-6, -10, f'<circle cx="252" cy="62" r="26" fill="{SUN}"/>')),
        ((12, 0, '<path d="M292 190 356 -10H420V190Z" fill="#fff"/>'), (-6, 8, f'<path d="M204 190 278 92V190Z" fill="{INK}"/>'),
         (-8, -8, f'<path d="M226 60A30 30 0 0 1 286 60Z" fill="{SUN}"/>')),
    ),
}


def look(hue, on='#fff'):
    """一块颜色配什么字色、什么点缀色。橙底上的太阳换成红的，黄在橙上看不清。"""
    return dict(hue=hue, on=on, sun='#E54465' if hue in ('#F39800', '#F2B700') else '#F2B700')
