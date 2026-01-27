"""Shared HTML for the offline evidence reports. Never load external assets or executable data."""
from __future__ import annotations

import html
import json


def esc(value):
    return html.escape(str(value))


def table(headers, rows):
    header = "".join(f"<th scope='col'>{esc(x)}</th>" for x in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(x)}</td>" for x in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>"


def document(title, category, deck, content, data, script=""):
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<title>{esc(title)} · deadreckon</title><style>{CSS}</style></head><body>
<main>
<header><b>deadreckon</b><span>{esc(category)}</span></header>
<h1>{esc(title)}</h1><p class="deck">{esc(deck)}</p>
{content}
<footer>deadreckon &nbsp; / &nbsp; simulated navigation &nbsp; / &nbsp; practice results</footer>
</main>
<script type="application/json" id="evidence">{payload}</script>
<script>const data=JSON.parse(document.getElementById('evidence').textContent);{script}</script>
</body></html>"""


CSS = """
:root{color-scheme:light;--ink:#172d32;--green:#006d62;--red:#a94222;--line:#cfdbd7;--paper:#f4f7f5}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1100px;margin:auto;padding:24px 36px 52px}header,footer,.row{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}
header{padding:8px 0 16px;border-bottom:2px solid var(--ink)}header b{font-size:22px;letter-spacing:-1px}header span,footer,.label{font:12px/1.5 ui-monospace,monospace;text-transform:uppercase;letter-spacing:1px;color:var(--green)}
h1{letter-spacing:-.045em;line-height:1.07;font-size:clamp(32px,5vw,60px);margin:38px 0 16px;max-width:960px}
h2{letter-spacing:-.025em;font-size:24px;margin:36px 0 12px}h3{font-size:18px;margin:18px 0 8px}p{margin:8px 0 16px;max-width:76ch}
.deck{font-size:19px;max-width:805px;color:#3f5b5d}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:24px 0}
.card,.plot,.scroll{background:white;border:1px solid var(--line);border-radius:10px}.card,.plot{padding:18px}.card b{display:block;font-size:30px;line-height:1.3;letter-spacing:-1px}
.scroll{overflow-x:auto}table{font-size:14px;width:100%;border-collapse:collapse;white-space:nowrap}td,th{text-align:right;padding:10px 14px;border-bottom:1px solid #e5eae8}th{font-size:13px;background:#e7eeeb}td:first-child,th:first-child{text-align:left}tbody tr:last-child td{border:0}
.good{color:var(--green)}.bad{color:var(--red)}.small,small,details{font-size:14px;color:#46615f}code,pre{font:13px/1.6 ui-monospace,SFMono-Regular,monospace}pre{background:var(--ink);color:#e6f8ee;padding:16px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere}
select,button{font:inherit;color:var(--ink);background:#fff;border:1px solid #91a7a1;border-radius:6px;padding:7px 11px;max-width:100%}label{display:block;font-weight:600}
button,select,summary{cursor:pointer}button:hover{background:#e7eeeb}input[type=range]{width:100%;accent-color:var(--green)}
svg{width:100%;height:auto;display:block;margin:12px 0}details{margin:12px 0}footer{border-top:1px solid var(--line);margin-top:40px;padding-top:18px}
@media(max-width:640px){main{padding:12px 15px 32px}.row{gap:8px}.plot{padding:10px}.deck{font-size:17px}.cards{grid-template-columns:1fr 1fr;gap:8px}.card{padding:12px}.card b{font-size:24px}td,th{padding:8px 10px}}
@media print{body{background:white}main{padding:0}.scroll{overflow:visible}table{font-size:10px}td,th{padding:4px}.plot,table{break-inside:avoid}}
"""


def viewer(options, heading="Replay a flight", caption=""):
    choices = "".join(f"<option value='{i}'>{esc(label)}</option>" for i, label in enumerate(options))
    return f"""
<h2>{esc(heading)}</h2><div class="plot">
<div class="row"><select id="flight" aria-label="Select replay">{choices}</select>
<div><button id="play">Play</button> <button id="reset">Reset</button></div></div>
<p class="small" id="about"></p>
<div class="row"><strong id="time"></strong><span class="bad" id="event"></span></div>
<div id="graph"></div>
<input type="range" id="tick" aria-label="Time in replay" min="0" step="1" value="0">
<div class="row small"><span>← Earlier</span><span id="clock"></span><span>Later →</span></div>
<p class="small" id="uncertainty"></p>
<p class="small">{esc(caption)}</p></div>"""


# replay(i) returns a series, observed event interval and event markers. Null breaks a line.
PLAYER = r"""
const el=id=>document.getElementById(id);
const chart=el('graph'), slider=el('tick'), selection=el('flight');
const ns='http://www.w3.org/2000/svg', green='#006d62', rust='#b64928', ink='#233d42';
let frame, timer, cursors=[], values=[];
function item(parent,tag,attrs,text){
  const n=document.createElementNS(ns,tag);
  Object.entries(attrs).forEach(([a,v])=>n.setAttribute(a,v));
  if(text!==undefined)n.textContent=text;
  parent.appendChild(n); return n;
}
function axis(label, lines, floor=0) {
  const {t,on,off}=frame, width=Math.max(290,Math.floor(chart.clientWidth)), left=48, right=width-14;
  const svg=item(chart,'svg',{viewBox:'0 0 '+width+' 155',role:'img','aria-label':label});
  const vals=lines.flatMap(x=>x.y.filter(Number.isFinite));
  let low=Math.min(...vals), high=Math.max(...vals);
  if(!vals.length){low=0;high=1;}
  if(floor!==null)low=Math.min(floor,low);
  const pad=Math.max(0.25, (high-low)*0.06);
  high+=pad; if(low!==0)low-=pad;
  const x=u=>left+(u-t[0])*(right-left)/(t[t.length-1]-t[0]),y=v=>124-95*(v-low)/(high-low);
  const range=Math.max(high-low,1);
  const format=v=>v.toFixed(range>30?0:range>5?1:2);
  const interval=(a,b,fill)=>item(svg,'rect',{x:x(a),y:29,width:Math.max(0,x(b)-x(a)),height:95,fill});
  if(off>on)interval(on,off,'#fff0dc');
  for(let k=0;k<t.length;k++)if(frame.gaps[k]){
    interval((t[k]+(t[k-1]??t[k]))/2,(t[k]+(t[k+1]??t[k]))/2,'#e0e4e7');
  }
  const txt=(a,b,s,c=ink,align='start')=>item(svg,'text',{x:a,y:b,fill:c,'font-size':12,'text-anchor':align},s);
  txt(0,14,label);
  [low,(low+high)/2,high].forEach(v=>{
    item(svg,'line',{x1:left,y1:y(v),x2:right,y2:y(v),stroke:'#cbd7d7'});
    txt(left-6,y(v)+4,format(v),ink,'end');
  });
  const marks=[t[0],0,off,t[t.length-1]];
  let last=-100;
  for(const m of [...new Set(marks)].sort((a,b)=>a-b))if(m>=t[0]&&m<=t[t.length-1]&&x(m)-last>35){
    txt(x(m),145,Math.round(m)+'s',ink,'middle');last=x(m);
  }
  lines.forEach((line,i)=>{
    let d='',move=true;
    line.y.forEach((v,k)=>{
      if(Number.isFinite(v)){d+=(move?'M':'L')+x(t[k]).toFixed(2)+' '+y(v).toFixed(2)+' ';move=false;}
      else move=true;
    });
    item(svg,'path',{d,stroke:line.color,'stroke-width':2,'stroke-dasharray':i?'5 3':'none',fill:'none'});
    values.push([txt(right-i*110,14,'',line.color,'end'),line]);
  });
  cursors.push([item(svg,'line',{y1:24,y2:129,stroke:ink,'stroke-width':1.4}),x]);
}
function draw(){
  const {t,p,q,scale,label,on,off,events}=frame, i=Number(slider.value), now=t[i];
  cursors.forEach(([c,x])=>{c.setAttribute('x1',x(now));c.setAttribute('x2',x(now));});
  values.forEach(([node,line])=>node.textContent=line.label+' '+(Number.isFinite(line.y[i])?line.y[i].toFixed(1)+' m':'—'));
  el('time').textContent=(now>0?'+':'')+now.toFixed(1)+' s';
  el('event').textContent=[now>=on&&now<off?'Fault active':'',q[i]?'':'No valid estimate',
    ...events.filter(e=>e.at!==null&&now>=e.at).map(e=>e.label+' at +'+e.at.toFixed(1)+' s')].filter(Boolean).join(' · ');
  el('clock').textContent='Sample '+(i+1)+' of '+t.length;
  el('uncertainty').textContent=label+' — '+(Number.isFinite(scale[i])?scale[i].toFixed(2):'unavailable')+
    '  ·  True N/E '+p[i].slice(0,2).map(x=>x.toFixed(1)).join(' / ')+' m  ·  Estimated N/E '+
    (q[i]?q[i].slice(0,2).map(x=>x.toFixed(1)).join(' / ')+' m':'unavailable');
}
function graphs(){
  chart.replaceChildren();cursors=[];values=[];
  const {t,p,q}=frame;
  frame.gaps=q.map(v=>!v);
  axis('Horizontal error',[{label:'Error',color:rust,y:p.map((v,i)=>q[i]?Math.hypot(q[i][0]-v[0],q[i][1]-v[1]):null)}]);
  axis('Height',[{label:'Truth',color:green,y:p.map(v=>-v[2])},{label:'Nav',color:rust,y:q.map(v=>v?-v[2]:null)}],null);
  draw();
}
function pause(){clearInterval(timer);timer=null;el('play').textContent='Play';}
function choose(){
  pause();frame=replay(Number(selection.value));slider.max=frame.t.length-1;
  slider.value=Math.max(0,frame.t.findIndex(v=>v>=-2));
  el('about').textContent=frame.about;graphs();
}
el('reset').onclick=choose;selection.onchange=choose;slider.oninput=()=>{pause();draw();};
el('play').onclick=()=>{
  if(timer){pause();return;}
  if(slider.value===slider.max)slider.value=0;
  el('play').textContent='Pause';
  timer=setInterval(()=>{slider.stepUp();draw();if(slider.value===slider.max)pause();},
    Math.max(30,500*(frame.t[1]-frame.t[0])));
};
window.addEventListener('resize',graphs);
choose();
"""
