"""Self-contained local article preview. Render only the fixed, validated paper vocabulary."""
from html import escape
import json

from bounty.daily_math import mathml
from bounty.daily_paper import BASIS, valid_link

STYLE = """
:root{font:17px/1.85 system-ui,"PingFang SC",sans-serif;color:#162f37;background:#f8f8f4;--ink:#0c6159;--line:#d5dfdb}
*{box-sizing:border-box}body{margin:0}main{width:min(750px,91vw);margin:auto;padding:30px 0 65px;overflow-wrap:anywhere}
header,footer{border-top:3px solid var(--ink);padding-top:14px}header,small,summary,footer{font-size:.82rem;color:#48615f}
header{display:flex;justify-content:space-between}a{color:var(--ink);text-underline-offset:4px}h1,h2{font-family:"Songti SC",serif}
h1{font-size:clamp(1.75rem,5vw,2.35rem);line-height:1.35;margin:30px 0 10px}h2{border-top:1px solid var(--line);padding-top:25px;line-height:1.45;margin-top:48px}
h2 span{color:var(--ink);font:500 .86rem system-ui;margin-right:12px}h3{font-size:1.05rem;margin:0 0 14px}
.lead{border-left:4px solid var(--ink);font-size:1.13rem;padding:8px 0 8px 20px;margin:24px 0 34px}
p{margin:1.15em 0 .4em}.tag{font:600 .74rem/1.55 system-ui;border-radius:5px;display:inline-block;padding:2px 7px;vertical-align:2px;margin-right:9px;color:#15594f;background:#def1e9}
.experiment{color:#193f79;background:#e0eafa}.literature{color:#5c4784;background:#eeeafa}
.inference,.illustration{color:#805217;background:#faedd0}.uncertain{color:#8c343c;background:#fae4e6}
figure,.math{margin:26px 0;background:white;padding:clamp(14px,3.5vw,25px);border-radius:12px;border:1px solid var(--line)}
blockquote,figcaption,details,.ref,dl,footer{font-size:.86rem}blockquote{margin:.5rem 0;color:#4d6165}summary{cursor:pointer}
figcaption{line-height:1.65;color:#38575c;margin-top:12px}.ref{display:block}.equation{font-size:1.38em;padding:12px;overflow:auto}
dl{display:grid;grid-template-columns:minmax(48px,auto) 1fr;gap:6px 16px;border-top:1px solid var(--line);padding-top:12px}dt{max-width:34vw;overflow:auto}dd{margin:0}
ol{list-style:none;padding:0;margin:0;text-align:center}li{background:#e8f3ef;color:#114d48;border-radius:8px;padding:9px 12px}
.arrow{text-align:center;color:var(--ink);display:block}.plot{overflow-x:auto}svg{width:100%;display:block}.stage{margin:26px 0 0;color:var(--ink)}label{display:flex;gap:12px;align-items:center;flex-wrap:wrap}input{accent-color:var(--ink);min-width:95px;flex:1;height:38px}
output{font-variant-numeric:tabular-nums}table{border-collapse:collapse;font-size:.8rem;width:100%;text-align:right;font-variant-numeric:tabular-nums}
th,td{padding:6px 3px;border-bottom:1px solid var(--line)}th:first-child,td:first-child{text-align:left}footer{margin-top:45px}
@media(max-width:480px){:root{font-size:16px}dl{gap:4px 9px}table{font-size:.74rem}}
"""

CHART = r"""
for (const box of document.querySelectorAll('[data-plot]')) {
  const d = JSON.parse(box.dataset.plot), svg = box.querySelector('svg');
  const inputs = Array.from(box.querySelectorAll('input'));
  const fmt = v => Number(v.toPrecision(4)).toString();
  const palette = ['#04665d','#b14b2b','#4054af','#93518e'];
  function node(tag, attrs, text) {
    const child = document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [key,value] of Object.entries(attrs)) child.setAttribute(key,String(value));
    if (text !== undefined) child.textContent = text;
    svg.appendChild(child);
    return child;
  }
  function draw() {
    svg.replaceChildren();
    let groups=d.series;
    if (inputs.length) {
      const [a,b=0] = inputs.map(input => {
        input.parentElement.querySelector('output').textContent = input.value;
        return Number(input.value);
      });
      function fn(x) {
        if (d.fn === 'quadratic') return a*(x-b)**2;
        if (d.fn === 'gaussian') return Math.exp(-(((x-b)/a)**2)/2);
        return a*x+b;
      }
      groups=[{points:Array.from({length:121},(_,i)=>{
        const x=d.x_min+(d.x_max-d.x_min)*i/120;
        return [x,fn(x)];
      })}];
    }
    const bars=['bar','distribution'].includes(d.kind);
    const pairs=groups.flatMap(g=>g.points), xs=pairs.map(p=>p[0]), ys=pairs.map(p=>p[1]);
    const labels=Array.from(new Set(xs));
    const size=s=>Array.from(String(s)).reduce((n,c)=>n+(/[^\x00-\x7f]/.test(c)?12:6.5),0);
    const L=/[%％]|百分/.test(d.y_label)?34:54;
    const minWidth=bars?labels.length*Math.max(35,...labels.map(s=>size(s)/4+8))+L+10:0;
    const W=Math.max(minWidth,235,Math.floor(svg.parentElement.clientWidth));
    const R=W-(bars?10:15), T=18, B=210, w=R-L, stride=w/labels.length;
    function wrap(label) {
      if(size(label)<=stride-3) return [label];
      const lines=[''];
      for(const c of label){
        const i=lines.length-1;
        if(size(lines[i]+c)>stride-3) lines.push(c);
        else lines[i]+=c;
      }
      return lines;
    }
    const H=242+(bars?14*(Math.max(...labels.map(l=>wrap(l).length))-1):0);
    svg.setAttribute('viewBox',[0,0,W,H].join(' '));
    svg.style.width=W+'px';
    let x0=bars?0:Math.min(...xs), x1=bars?1:Math.max(...xs);
    let y0=Math.min(0,...ys), y1=Math.max(0,...ys);
    if(x1===x0){x0-=1;x1+=1}
    if(y0===y1)y1+=1;
    const percent=/[%％]|百分/.test(d.y_label) && y0>=0 && y1<=100;
    const unit=10**Math.floor(Math.log10((y1-y0)/4));
    const tick=percent?25:([1,2,5,10].find(n=>4*n*unit>=y1-y0)||10)*unit;
    y0=percent?0:Math.floor(y0/tick)*tick;
    y1=percent?100:Math.ceil(y1/tick)*tick;
    const x=v=>bars?L+(labels.indexOf(v)+.5)*stride:L+w*(v-x0)/(x1-x0);
    const y=v=>B-(B-T)*(v-y0)/(y1-y0);
    const txt=(x,y,s,where='middle')=>node('text',{x,y,'text-anchor':where,'font-size':11,fill:'#435b61'},s);
    for (let i=0;i<=Math.round((y1-y0)/tick);i++) {
      const v=y0+tick*i;
      node('line',{x1:L,x2:R,y1:y(v),y2:y(v),stroke:'#dce6e1'});
      txt(L-5,y(v)+4,fmt(v),'end');
    }
    node('path',{d:'M'+L+' '+T+'V'+B+'M'+L+' '+y(0)+'H'+R,stroke:'#78938d',fill:'none'});
    if (bars) {
      for (const label of labels){
        const el=txt(x(label),B+19,'');
        wrap(label).forEach((line,index)=>{
          const part=document.createElementNS(svg.namespaceURI,'tspan');
          part.setAttribute('x',x(label)); part.setAttribute('dy',index?14:0);
          part.textContent=line;
          el.appendChild(part);
        });
      }
    } else {
      for(let i=0;i<=4;i++){
        const v=x0+(x1-x0)*i/4;
        txt(x(v),B+19,fmt(v),i===4?'end':'middle');
      }
    }
    groups.forEach((group,i)=>{
      const color=palette[i], pts=group.points;
      if (!bars && d.kind!=='scatter') node('polyline',{points:pts.map(([a,b])=>x(a)+','+y(b)).join(' '),
        fill:'none',stroke:color,'stroke-width':2.6,'stroke-linejoin':'round'});
      if (inputs.length) return;
      for (const [a,b] of pts) {
        const bar=stride*.78/groups.length;
        const el=bars?node('rect',{x:x(a)-stride*.39+i*bar,y:Math.min(y(0),y(b)),width:bar,
          height:Math.abs(y(0)-y(b)),fill:color}):node('circle',{cx:x(a),cy:y(b),r:4,fill:color});
        const tip=document.createElementNS(svg.namespaceURI,'title');
        tip.textContent=a+' · '+b;
        el.appendChild(tip);
      }
    });
  }
  box.querySelectorAll('.legend').forEach((el,i)=>el.style.color=palette[i]);
  inputs.forEach(input=>input.addEventListener('input',draw));
  window.addEventListener('resize',draw);
  draw();
}
"""


def link(title, url):
    if not valid_link(url):
        return escape(title)
    return f'<a rel="noreferrer noopener" href="{escape(url)}">{escape(title)}</a>'


def plot(b):
    if b['kind'] == 'flow':
        parts = ['<li>' + escape(step) + '</li>' for step in b['steps']]
        return '<ol>' + ''.join(s + ('<span class="arrow" aria-hidden="true">↓</span>'
                                     if i+1 < len(parts) else '') for i, s in enumerate(parts)) + '</ol>'
    labels = '　'.join(f'<span class="legend">● {escape(s["name"])}</span>' for s in b.get('series', []))
    controls = ''.join(f'<label>{escape(s["label"])}<input type="range" min="{s["min"]}" max="{s["max"]}" '
                       f'step="{s["step"]}" value="{s["value"]}"><output>{s["value"]}</output></label>'
                       for s in b.get('sliders', []))
    points = ''.join('<tr><td>'+escape(s['name'])+'</td><td>'+escape(str(x))+'</td><td>'+escape(str(y))+'</td></tr>'
                     for s in b.get('series', []) for x, y in s['points'])
    values = ('<details><summary>查看数值</summary><table><tr><th>组别</th><th>' + escape(b['x_label']) +
              '</th><th>' + escape(b['y_label']) + '</th></tr>' + points + '</table></details>') if points else ''
    return (f'<div data-plot="{escape(json.dumps(b, ensure_ascii=False))}"><small>{labels}</small>'
            f'<div class="plot"><svg role="img" aria-label="{escape(b["title"])}"></svg></div>'
            f'<small>横轴　{escape(b["x_label"])}　 ·　纵轴　{escape(b["y_label"])}</small>'
            + controls + values + '</div>')


def block(b):
    quote = ('<details><summary>查看原文</summary><blockquote>' + escape(b['quote']) +
             '</blockquote></details>') if b['quote'] else ''
    if b.get('type') == 'figure':
        tag = '论文数据' if b['mode']=='paper' else '示意图'
        if b['mode'] == 'paper' and b['kind'] == 'flow':
            tag = '论文流程'
        return (f'<figure><h3><span class="tag {b["mode"]}">{tag}</span>{escape(b["title"])}</h3>' +
                plot(b) + '<figcaption>' + escape(b['caption']) + '</figcaption>' + quote + '</figure>')
    badge = f'<span class="tag {b["basis"]}">{BASIS[b["basis"]]}</span>'
    refs = ''.join('<span class="ref">↗ '+link(r['title'],r['url'])+'</span>' for r in b['refs'])
    if b.get('type') == 'formula':
        glossary = ''.join('<dt>'+mathml(s['symbol'])+'</dt><dd>'+escape(s['meaning'])+'</dd>' for s in b['symbols'])
        return ('<div class="math">'+badge+'<div class="equation">'+mathml(b['latex'], 'block')+
                '</div><dl>'+glossary+'</dl><p>'+escape(b['intuition'])+'</p>'+quote+refs+'</div>')
    heading = '<h3 class="stage">'+escape(b['heading'])+'</h3>' if b.get('heading') else ''
    return heading + '<p>' + badge + escape(b['text']) + '</p>' + quote + refs


def usage(bill):
    def number(value):
        return '未知' if value is None else f'{value:,}'
    lines = ['<footer><h3>本篇用量</h3><table><tr><th>模型</th><th>输入</th><th>其中缓存</th>'
             '<th>输出</th><th>搜索</th><th>美元</th></tr>']
    for item in bill:
        cells = ''.join('<td>'+number(item[k])+'</td>' for k in ('input','cached','output','searches'))
        lines.append(f'<tr><td>{escape(item["model"])}</td>{cells}<td>{item["usd"]:.5f}</td></tr>')
    total = sum((r['input'] or 0)+(r['output'] or 0) for r in bill)
    note = '有调用未返回用量，计入预留金额。已知' if any(r['estimated'] for r in bill) else '合计'
    lines.append(f'</table><p>{note} {total:,} token，计入预算 {sum(r["usd"] for r in bill):.6f} 美元。'
                 '输出含推理，缓存已包含在输入中。</p></footer>')
    return ''.join(lines)


def render(result, *, editor=False):
    title, detail = escape(result['title_zh']), result['detail']
    source = escape(result.get('coverage') or ('依据摘要' if result['material'] == 'abstract' else '依据论文节选'))
    head = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            'style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            f'<title>{title}</title><style>{STYLE}</style><main><header><b>实验室早报　/　论文精读</b>'
            f'<time>{escape(result["day"])}</time></header><h1>{title}</h1><small>{source}　·　' +
            link(result['title'], result['url']) + '</small><p class="lead">' + escape(detail['takeaway']) + '</p>')
    body = ''.join(f'<h2><span>0{i}</span>{escape(s["label"])}</h2>'+''.join(map(block, s['blocks']))
                   for i, s in enumerate(detail['sections'], 1))
    end = ''.join('<h3>'+escape(b['label'])+'</h3>'+block(b) for b in detail['quick'])
    if detail.get('omitted'):
        end += f'<p>有 {detail["omitted"]} 处没能核实，已去掉</p>'
    if editor:
        if result.get('editor_notes'):
            end += '<h2>核对说明</h2>' + ''.join('<p>'+escape(s)+'</p>' for s in result['editor_notes'])
        end += usage(result['usage'])
    return (head + body + '<h2>快速核对</h2>' + end +
            '</main><script>'+CHART+'</script></html>')
