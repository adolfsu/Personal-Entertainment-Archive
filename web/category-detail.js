/* 分类特色沿用 V3.2 的书页、阅读与放映布局，使用作品库中的真实档案。 */
(() => {
  'use strict';
  const categories = new Set(['book', 'manga', 'novel', 'shortdrama']);
  /*
   Lucide icons
   ISC License
   
   Copyright (c) 2026 Lucide Icons and Contributors
   
   Permission to use, copy, modify, and/or distribute this software for any
   purpose with or without fee is hereby granted, provided that the above
   copyright notice and this permission notice appear in all copies.
   
   THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
   WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
   MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
   ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
   WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
   ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
   OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
   
   —-
   
   The following Lucide icons are derived from the Feather project:
   
   airplay, alert-circle, alert-octagon, alert-triangle, aperture, arrow-down-circle, arrow-down-left, arrow-down-right, arrow-down, arrow-left-circle, arrow-left, arrow-right-circle, arrow-right, arrow-up-circle, arrow-up-left, arrow-up-right, arrow-up, at-sign, calendar, cast, check, chevron-down, chevron-left, chevron-right, chevron-up, chevrons-down, chevrons-left, chevrons-right, chevrons-up, circle, clipboard, clock, code, columns, command, compass, corner-down-left, corner-down-right, corner-left-down, corner-left-up, corner-right-down, corner-right-up, corner-up-left, corner-up-right, crosshair, database, divide-circle, divide-square, dollar-sign, download, external-link, feather, frown, hash, headphones, help-circle, info, italic, key, layout, life-buoy, link-2, link, loader, lock, log-in, log-out, maximize, meh, minimize, minimize-2, minus-circle, minus-square, minus, monitor, moon, more-horizontal, more-vertical, move, music, navigation-2, navigation, octagon, pause-circle, percent, plus-circle, plus-square, plus, power, radio, rss, search, server, share, shopping-bag, sidebar, smartphone, smile, square, table-2, tablet, target, terminal, trash-2, trash, triangle, tv, type, upload, x-circle, x-octagon, x-square, x, zoom-in, zoom-out
   
   The MIT License (MIT) (for the icons listed above)
   
   Copyright (c) 2013-present Cole Bemis
   
   Permission is hereby granted, free of charge, to any person obtaining a copy
   of this software and associated documentation files (the "Software"), to deal
   in the Software without restriction, including without limitation the rights
   to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
   copies of the Software, and to permit persons to whom the Software is
   furnished to do so, subject to the following conditions:
   
   The above copyright notice and this permission notice shall be included in all
   copies or substantial portions of the Software.
   
   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
   IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
   FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
   LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
   SOFTWARE.
  */
  const icons = {
  "BookOpen": "<path d=\"M12 7v14\"/><path d=\"M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z\"/>",
  "PanelsTopLeft": "<rect width=\"18\" height=\"18\" x=\"3\" y=\"3\" rx=\"2\"/><path d=\"M3 9h18\"/><path d=\"M9 21V9\"/>",
  "BookMarked": "<path d=\"M10 2v8l3-3 3 3V2\"/><path d=\"M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20\"/>",
  "Clapperboard": "<path d=\"m12.296 3.464 3.02 3.956\"/><path d=\"M20.2 6 3 11l-.9-2.4c-.3-1.1.3-2.2 1.3-2.5l13.5-4c1.1-.3 2.2.3 2.5 1.3z\"/><path d=\"M3 11h18v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z\"/><path d=\"m6.18 5.276 3.1 3.899\"/>",
  "PenLine": "<path d=\"M13 21h8\"/><path d=\"M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z\"/>",
  "ChevronDown": "<path d=\"m6 9 6 6 6-6\"/>",
  "ChevronRight": "<path d=\"m9 18 6-6-6-6\"/>",
  "ChevronLeft": "<path d=\"m15 18-6-6 6-6\"/>",
  "ArrowUp": "<path d=\"m5 12 7-7 7 7\"/><path d=\"M12 19V5\"/>",
  "ArrowDown": "<path d=\"M12 5v14\"/><path d=\"m19 12-7 7-7-7\"/>",
  "Plus": "<path d=\"M5 12h14\"/><path d=\"M12 5v14\"/>",
  "Heart": "<path d=\"M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5\"/>",
  "MessageCircle": "<path d=\"M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719\"/>",
  "Star": "<path d=\"M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z\"/>",
  "Forward": "<path d=\"m15 17 5-5-5-5\"/><path d=\"M4 18v-2a4 4 0 0 1 4-4h12\"/>",
  "List": "<path d=\"M3 5h.01\"/><path d=\"M3 12h.01\"/><path d=\"M3 19h.01\"/><path d=\"M8 5h13\"/><path d=\"M8 12h13\"/><path d=\"M8 19h13\"/>",
  "SendHorizontal": "<path d=\"M3.714 3.048a.498.498 0 0 0-.683.627l2.843 7.627a2 2 0 0 1 0 1.396l-2.842 7.627a.498.498 0 0 0 .682.627l18-8.5a.5.5 0 0 0 0-.904z\"/><path d=\"M6 12h16\"/>",
  "UserRound": "<circle cx=\"12\" cy=\"8\" r=\"5\"/><path d=\"M20 21a8 8 0 0 0-16 0\"/>",
  "LockKeyhole": "<circle cx=\"12\" cy=\"16\" r=\"1\"/><rect x=\"3\" y=\"10\" width=\"18\" height=\"12\" rx=\"2\"/><path d=\"M7 10V7a5 5 0 0 1 10 0v3\"/>",
  "X": "<path d=\"M18 6 6 18\"/><path d=\"m6 6 12 12\"/>",
  "ArrowUpRight": "<path d=\"M7 7h10v10\"/><path d=\"M7 17 17 7\"/>"
};
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);
  const ico = name => '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">' + (icons[name] || '') + '</svg>';
  const textBtn = (name, label, action, cls = 'line-btn') =>
    '<button type="button" class="' + cls + '" data-act="' + action + '">' + ico(name) + esc(label) + '</button>';
  function mount({host, work:initialWork, labels:initialLabels, cover:initialCover, position, navigation:initialNavigation = {}, preferences, openArchive, saveComment, bindImages, notify:toast}) {
  let cur = initialWork;
  let curLabels = initialLabels;
  let curNavigation = initialNavigation;
  const hostRoot = host.closest('.immersive-layer');
  const $ = (selector, root = host) => root.querySelector(selector);
  const $$ = (selector, root = host) => [...root.querySelectorAll(selector)];
  const ratioOf = image => image && image.naturalWidth && image.naturalHeight ? image.naturalWidth / image.naturalHeight : 2 / 3;
  let coverRatio = ratioOf(initialCover);
  host.dataset.category = cur.category;
  const print = cur.category === 'book' || cur.category === 'manga';
  host.innerHTML = `<header class="category-workbar">
    <h1 id="category-work-title">${esc(cur.title)}</h1>
    <div class="category-tools">
      <div class="category-work-navigation" role="group" aria-label="切换作品">
        <button type="button" class="ic" data-im-action="previous" aria-label="前一个展示项目" title="前一个展示项目" ${curNavigation.previous ? '' : 'disabled'}>${ico('ChevronLeft')}</button>
        <button type="button" class="ic" data-im-action="next" aria-label="下一个展示项目" title="下一个展示项目" ${curNavigation.next ? '' : 'disabled'}>${ico('ChevronRight')}</button>
      </div>
      <select class="category-type" title="书页字号" aria-label="书页字号" ${print ? '' : 'hidden'}>
        ${['小', '标准', '大'].map((label, value) => `<option value="${value}" ${value === preferences.typeSize ? 'selected' : ''}>字号 · ${label}</option>`).join('')}
      </select>
      <button type="button" class="category-add" data-act="add" aria-label="记经历" title="记经历">${ico('PenLine')}<span>记经历</span></button>
    </div>
  </header>
  <nav class="category-sections" aria-label="作品目录"></nav>
  <div class="category-stage"></div><footer class="category-dock"></footer>
  <span class="sr category-announcement" role="status"></span>`;
const iconBtn=(name,title,action,more='')=>'<button class="ic" title="'+esc(title)+'" aria-label="'+esc(title)+'" data-act="'+action+'" '+more+'>'+ico(name)+'</button>';
const fmtDate=d=>String(d||'').replaceAll('-','.');
const rating=w=>w.rating==null?'':Number(w.rating).toFixed(1);
const fullsrc=w=>/^https?:\/\//i.test(w.source?.url||'')?w.source.url:'';
const linkSource=w=>fullsrc(w)?'<a class="linkish" href="'+esc(fullsrc(w))+'" target="_blank" rel="noopener noreferrer">'+ico('ArrowUpRight')+'查看来源</a>':'';
const factRows=rows=>'<dl class="facts">'+rows.filter(([k,v])=>k&&v).map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd></div>').join('')+'</dl>';
const tags=(w,n=4)=>[...new Set((w.tags||[]).filter(k=>k&&k!==w.title))].slice(0,n);
function frameRoom() {
  const style = getComputedStyle(stage);
  return Math.max(1, stage.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom));
}
function pagePosition(page) {
  const [key, off] = page.segments?.[0] || ['', 0];
  return {sid: page.sid || page.kind, key, off};
}
function pageForPosition(pages, pos) {
  if (!pos) return 0;
  const inSection = page => (page.sid || page.kind) === pos.sid;
  const exact = pages.findIndex(page => inSection(page) &&
    page.segments?.some(([key, start, end]) => key === pos.key && start <= pos.off && pos.off < end));
  return exact >= 0 ? exact : Math.max(0, pages.findIndex(inSection));
}

function printInfo(w){let main=w.title,sub='';const parts=w.title.split(/[：:]/);if(parts.length>1){main=parts[0];sub=parts.slice(1).join('：')}else if(/[（(]/.test(main)){const a=main.split(/[（(]/);main=a[0];sub=a.slice(1).join('（').replace(/[)）]$/,'')}
return {main,sub,palette:['#728d93','#ae9476','#96482e','#5c716c']}}
function editions(w){return fields(w).filter(f=>/^版本[:：]/.test(f.key)).map(f=>{const props={};for(const m of String(f.value).matchAll(/(?:^|、)k:([^、]+)、v:(.*?)(?=、k:|$)/g))props[m[1]]=m[2];return {name:f.key.replace(/^版本[:：]/,''),props}})}
const mesh=()=>'<div class="dotrail" aria-hidden="true"></div>';
function mstats(w){return '<div class="manga-stats">'+[['册数','册'],['话数','话']].filter(([k])=>field(w,k)).map(([k,u])=>'<div><strong>'+esc(field(w,k))+'</strong><small>'+u+'</small></div>').join('')+'</div>'}
function front(w,m){if(m)return '<div class="manga-front"><div class="issue-line"><span>MANGA ARCHIVE</span><span>'+esc(w.year)+'</span></div><h2>连载档案<small>COMICS COLLECTION</small></h2>'+mstats(w)+'<div class="manga-credit"><b>'+esc(who(w))+' ／ '+esc(field(w,'出版社'))+'</b><span>'+esc(field(w,'连载杂志'))+'</span></div>'+mesh()+'</div>';const t=printInfo(w);return '<div class="title-sheet"><div class="title-top"><i></i>'+esc(who(w))+'</div><div><h2 class="'+(t.main.length>7?'long':'')+'">'+esc(t.main)+'</h2>'+(t.sub?'<p class="subtitle">'+esc(t.sub)+'</p>':'')+'</div><div class="title-imprint"><div class="palette">'+t.palette.map(c=>'<i style="background:'+c+'"></i>').join('')+'</div><span>'+esc(field(w,'出版社'))+'</span></div></div>'}
function paperBlocks(w,m){const text=(w.summary||'').trim();
const p=(str,key,cls='prose')=>({str,key,cls}),h=(html,key,keep=false)=>({html,key,keep}),s=(id,label,en,blocks,title=label)=>({id,label,en,title,blocks:blocks.filter(Boolean)});
const story = (text || '暂无简介。').split(/(?:\r\n?|\n)+/u)
  .filter(paragraph => paragraph.trim())
  .map((paragraph, index) => p(paragraph, 'story-' + index));
const d=(k,v)=>v?h('<div class="datum"><span>'+esc(k)+'</span><b>'+esc(v)+'</b></div>','field-'+k):null;
const picstrip=(cls)=>w.coverUrl?h('<figure class="'+cls+'"><img src="'+esc(w.coverUrl)+'" alt="" data-im-poster><figcaption>封面局部</figcaption></figure>','detail-art'):null;
const exps=records(w,true),notes=[];exps.forEach((e,i)=>{const k=e.id||[e.date,i].join('-');notes.push({...p(e.content||'记录状态更新','rec-'+k,'record-body'),dated:fmtDate(e.date),state:status(e)});(e.imageUrls||[]).forEach((u,j)=>notes.push(h('<img class="note-photo" loading="lazy" decoding="async" alt="经历配图" src="'+esc(u)+'">','photo-'+k+'-'+j)))});
if(!exps.length)notes.push(p('还没有阅读经历。','empty'));
notes.push(h('<div class="paper-actions">'+(rating(w)?'<span class="paper-score"><small>个人评分 </small>'+rating(w)+'<small> / 10</small></span>':'<span></span>')+textBtn('Plus','记经历','add','note-add')+'</div>','add-note'));
const noteSection=s('notes',m?'卷末手记':'阅读手记','PERSONAL JOURNAL',notes);
if(m){const v=editions(w);const versionBlocks=v.map(({name,props},i)=>h('<div class="edition"><div class="strip-line"><b>'+esc(name)+'</b><span>'+esc(props['语言']||'')+'</span></div><strong>'+esc(props['版本名']||w.title)+'</strong><div class="edition-meta">'+esc([props['册数']?(/^\d+$/.test(props['册数'])?props['册数']+' 册':props['册数']):'',props['书系']||props['出品方']].filter(Boolean).join(' ／ '))+'</div><footer><span>'+esc(props['出版社']||props['出品方']||'')+'</span><span>'+esc(fmtDate(props['发售日']))+'</span></footer></div>','version'+i));
const meta=['连载杂志','开始','结束','发售日','出版社'].map(k=>d(k,field(w,k)));
const picture=picstrip('manga-art');
const figures=field(w,'册数')||field(w,'话数') ? mstats(w) : '';
const strip=picture&&figures ? '<div class="manga-guide-strip">'+picture.html+figures+'</div>' : (picture?.html||figures);
return [
  s('guide','作品档案','STORY FILE',[
    strip ? h(strip,'detail-art') : null,
    ...story
  ]),
  v.length ? s('editions','版本对照','PUBLISHED EDITIONS',versionBlocks) : null,
  s('colophon','连载资料','SERIES INDEX',meta.some(Boolean)?meta:[p('暂无连载资料。','empty')]),
  noteSection
].filter(Boolean)}
const others=['作者','译者','出版社','页数','出版日期','ISBN'].map(k=>d(k,field(w,k)));if(w.source?.label)others.push(d('档案来源',w.source.label));if(fullsrc(w))others.push(h(linkSource(w),'link'));
const guide=s('guide','导读','READING NOTES',story,printInfo(w).sub||'作品简介');
guide.endArt=picstrip('book-strip')?.html;
return [
  guide,
  noteSection,
  s('colophon','出版资料','COLOPHON',others.some(Boolean)?others:[p('暂无出版资料。','empty')])
].filter(Boolean)}
function makePaper(anchor){const m=mode==='manga',ratio=coverRatio;stage.className='category-stage paper-stage';
dock.innerHTML='<div class="dock-lead">'+ico(m?'PanelsTopLeft':'BookOpen')+'<b id="spread-label"></b><span class="sub-label">· '+(m?'右开本':'左开本')+'</span>'+iconBtn('List','作品目录','toc')+'</div><div class="dock-meter"><i></i></div><div class="dock-nav">'+iconBtn('ChevronLeft',m?'下一页':'上一页',m?'next':'prev')+'<span class="page-count"></span>'+iconBtn('ChevronRight',m?'上一页':'下一页',m?'prev':'next')+'</div>';
const available=stage.clientWidth, room=frameRoom();
const cols=available>=620 && (available/room>1.04 || available>=820) ? 2 : 1;
// A very shallow window can scroll the paper while the page controls stay in reach.
const height=Math.min(Math.max(room,248/ratio),available/cols/ratio), width=height*ratio;
const standardSize=Math.max(16,Math.min(36,8+width*.031));
stage.innerHTML='<div id="volume" class="volume"><div class="leaves'+(m?' rtl':'')+'"></div></div>';
const vol=$('#volume');Object.entries({'--pw':width+'px','--ph':height+'px','--cols':cols,'--textsize':(standardSize*[.88,1,1.18][typeSize]).toFixed(2)+'px'}).forEach(([k,v])=>vol.style.setProperty(k,v));
const classes='leaf '+(m?'manga':'book');const inner=(content,left,n)=>'<div class="sheet-inner"><div class="leaf-area">'+content+'</div><footer class="folio"><span>'+esc(left)+'</span><i>'+String(n).padStart(2,'0')+'</i></footer></div>';
const measure=document.createElement('article');measure.className=classes+' measure';measure.setAttribute('aria-hidden','true');measure.inert=true;measure.innerHTML=inner('','测量',1);vol.append(measure);
const area=$('.leaf-area',measure);const fits=html=>{area.innerHTML=html;const edge=area.getBoundingClientRect().bottom;return Array.from(area.children).every(c=>c.getBoundingClientRect().bottom<=edge+.2)&&area.scrollHeight<=area.clientHeight+1};
const pages=[{sid:'cover',label:'封面',type:'cover',html:art(cur),segments:[]},{sid:'title',label:m?'卷首':'扉页',type:'front',html:front(cur,m),segments:[]}];const raw=paperBlocks(cur,m);
const phtml=(block,t)=>{const txt='<p class="'+block.cls+'" data-content="'+esc(block.key)+'">'+esc(t)+'</p>';return block.dated?'<div class="reader-entry'+(block.str.length>85?' long':'')+'"><div class="entry-tag"><b>'+esc(block.dated.slice(5)||block.dated)+'</b><small>'+esc([block.dated.slice(0,4),block.state].filter(Boolean).join(' · '))+'</small></div>'+txt+'</div>':txt};
for(const sec of raw){if(!sec.blocks.length)continue;measure.dataset.sid=sec.id;let page=0,html='',segs=[],count=0;
const head=()=>page?'<div class="continuation">'+esc(sec.label)+' · 续</div>':'<div class="sec-kicker">'+sec.en+'</div><h3 class="page-title">'+esc(sec.title)+'</h3>';
const start=()=>{html=head();segs=[];count=0};const push=()=>{if(!count)return;pages.push({sid:sec.id,label:sec.label,html,type:'flow',segments:segs});page++;start()};
const append=(b,markup,a,z)=>{html+=markup;segs.push([b.key,a,z]);count++};start();
for(let bi=0;bi<sec.blocks.length;bi++){const b=sec.blocks[bi];if(b.html!==undefined){const next=sec.blocks[bi+1];const lead=b.keep&&next?.str?phtml(next,Array.from(next.str).slice(0,17).join('')):'';if(count&&!fits(html+b.html+lead))push();append(b,b.html,0,1);continue}
const chars=Array.from(b.str);let at=0;while(at<chars.length){const frag=end=>phtml(b,chars.slice(at,end).join(''));if(fits(html+frag(chars.length))){append(b,frag(chars.length),at,chars.length);break}
let lo=at,hi=chars.length;while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(fits(html+frag(mid)))lo=mid;else hi=mid-1}
const line=Math.max(5,Math.floor(area.clientWidth/parseFloat(getComputedStyle(vol).getPropertyValue('--textsize'))));if(count&&lo-at<line){push();continue}
let z=lo;if(chars.length-z<line&&z-at>line*2)z=Math.max(at+1,z-line);while(z>at+1&&(/^[，。！？、；：）》」』”’】]/.test(chars[z]||'')||/^[（《「『“‘【]$/.test(chars[z-1])))z--;
if(z<=at){if(count){push();continue}z=at+1}append(b,frag(z),at,z);at=z;push()}
}
// The cover detail can use space left on the last text page, but never adds a page.
if (sec.endArt && count && fits(html + sec.endArt)) html += sec.endArt;
push()}
measure.remove();
const ix=pageForPosition(pages,anchor);
paper={pages,vol,cols,m,classes,inner,at:Math.floor(ix/cols)*cols,focus:ix,position:anchor||pagePosition(pages[ix])};
indexFor([...new Map(pages.map(p=>[p.sid,p.label]))],pages[ix].sid);
showPages();
const controls='button,a,input,textarea,select,label,[contenteditable="true"]';
const direction=x=>((x-vol.getBoundingClientRect().left)<vol.offsetWidth/2?-1:1)*(m?-1:1);
const canTurn=d=>!!paper&&!paper.turn&&paper.at+d*cols>=0&&paper.at+d*cols<paper.pages.length;
let touch=null,swiped=-Infinity;
vol.addEventListener('touchstart',e=>{const t=e.changedTouches[0];touch=e.touches.length===1&&!e.target.closest(controls)?[t.clientX,t.clientY]:null},{passive:true});
vol.addEventListener('touchcancel',()=>{touch=null},{passive:true});
vol.addEventListener('touchend',e=>{if(!touch)return;const t=e.changedTouches[0],dx=t.clientX-touch[0],dy=t.clientY-touch[1];touch=null;if(Math.abs(dx)>38&&Math.abs(dx)>Math.abs(dy)*1.3){swiped=performance.now();paperTurn((dx<0?1:-1)*(m?-1:1))}},{passive:true});
vol.onpointermove=e=>{if(e.pointerType!=='mouse')return;const d=direction(e.clientX),valid=!e.target.closest(controls)&&canTurn(d);vol.style.cursor=valid?'pointer':'';if(valid)vol.title=d>0?'下一页':'上一页';else vol.removeAttribute('title')};
vol.onclick=e=>{if(e.button!==0||e.target.closest(controls)||performance.now()-swiped<420)return;const sel=window.getSelection();if(sel&&!sel.isCollapsed&&vol.contains(sel.anchorNode))return;const d=direction(e.clientX);if(canTurn(d))paperTurn(d)};
vol.tabIndex=0;
vol.setAttribute('role','group');
vol.setAttribute('aria-label',cur.title+'，书页');
vol.setAttribute('aria-description',m?'点左侧或按左方向键翻到下一页':'点右侧或按右方向键翻到下一页')}
function paperAnchor(){return paper.turn?.destination || paper.position}
function leafHTML(pr,index,side){
  const p=pr.pages[index];if(!p)return '<div class="'+pr.classes+' blank-leaf" aria-hidden="true"><i></i></div>';
  const fold=pr.cols===2&&p.type!=='cover'?(side===1?' fold-left':' fold-right'):'';
  return '<article class="'+pr.classes+' '+p.type+fold+'" data-sid="'+p.sid+'" data-pg="'+index+'" aria-label="'+esc(p.label+'，第 '+(index+1)+' 页')+'">'+(p.type==='flow'?pr.inner(p.html,p.label,index+1):p.html)+'</article>';
}
function showPages(){
  const pr=paper;if(!pr)return;const {pages,vol,cols,at,m}=pr;
  const visible=Math.min(cols,pages.length-at);
  vol.classList.toggle('single-end',visible<cols);
  $('.leaves',vol).innerHTML=Array.from({length:visible},(_,j)=>leafHTML(pr,at+j,m?cols-1-j:j)).join('');
  const end=Math.min(at+cols,pages.length);$('.page-count',dock).textContent=(at+1)+(end>at+1?'–'+end:'')+' / '+pages.length;$('#spread-label').textContent=pages[pr.focus].label;$('.dock-meter i',dock).style.width=(end/pages.length*100)+'%';$('[data-act="prev"]',dock).disabled=at===0;$('[data-act="next"]',dock).disabled=end>=pages.length;activeIndex(pages[pr.focus].sid);say($('#spread-label').textContent+'，'+$('.page-count',dock).textContent);
}
function turnTo(target,focus){
  const pr=paper;if(!pr||target<0||target>=pr.pages.length)return;
  if(pr.turn){pr.turn.queued=[target,focus];return}
  const destination=pagePosition(pr.pages[focus]);
  const commit=()=>{pr.at=target;pr.focus=focus;pr.position=destination;stage.scrollTop=0;showPages()};
  if(target===pr.at||matchMedia('(prefers-reduced-motion: reduce)').matches||!Element.prototype.animate){commit();return}
  const left=(target>pr.at)!==pr.m,vol=pr.vol,leaves=$('.leaves',vol),rig=document.createElement('div');
  const fullSpread=pr.cols===2 && pr.at+1<pr.pages.length && target+1<pr.pages.length;
  rig.className='turn-rig '+(left?'toward-left':'toward-right')+(fullSpread?'':' single-turn');rig.inert=true;rig.setAttribute('aria-hidden','true');
  const tracks=[],t={queued:null,destination};pr.turn=t;vol.setAttribute('aria-busy','true');leaves.inert=true;
  const run=(node,frames)=>{const a=node.animate(frames,{duration:pr.cols===2?640:540,easing:'cubic-bezier(.38,.06,.32,.97)',fill:'both'});tracks.push(a);return a};
  let motion;
  if(pr.cols===2 && !fullSpread){
    // The unpaired final leaf slides to the centre as the preceding spread recedes.
    const oldWidth=vol.getBoundingClientRect().width;
    const newCount=Math.min(pr.cols,pr.pages.length-target);
    rig.className='turn-rig end-turn';
    rig.innerHTML='<div class="leaves'+(pr.m?' rtl':'')+'">'+Array.from({length:newCount},(_,j)=>leafHTML(pr,target+j,pr.m?newCount-1-j:j)).join('')+'</div>';
    vol.append(rig);
    const endWidth=newCount*parseFloat(vol.style.getPropertyValue('--pw'));
    rig.style.width=endWidth+'px';
    rig.style.left=((oldWidth-endWidth)/2)+'px';
    run(leaves,[{opacity:1},{opacity:0}]);
    motion=run(rig,[{opacity:0,transform:'translateX('+(left?4:-4)+'%)'},{opacity:1,transform:'none'}]);
  }else if(fullSpread){
    // The stationary half stays on the old spread; the reverse of the turning leaf lands on it.
    const side=left?1:0,other=1-side,ix=(at,s)=>at+(pr.m?1-s:s);
    rig.innerHTML='<div class="turn-under">'+leafHTML(pr,ix(target,side),side)+'</div><div class="turn-sheet"><div class="turn-face recto">'+leafHTML(pr,ix(pr.at,side),side)+'</div><div class="turn-face verso">'+leafHTML(pr,ix(target,other),other)+'</div></div>';
    vol.append(rig);
    for(const face of $$('.turn-face',rig)){const shade=document.createElement('i');shade.className='turn-ink';face.append(shade);run(shade,[{opacity:0},{opacity:.20,offset:.48},{opacity:0}])}
    motion=run($('.turn-sheet',rig),[{transform:'rotateY(0deg)'},{transform:'rotateY('+(left?-180:180)+'deg)'}]);
  }else{
    // A narrow viewport shows the new page only behind the advancing fold.
    rig.innerHTML='<div class="turn-reveal">'+leafHTML(pr,target,0)+'</div><div class="turn-crease"><i></i></div>';vol.append(rig);
    const crease=$('.turn-crease',rig);
    run(crease,[{transform:'translateX('+(left?'100%':'0%')+')'},{transform:'translateX('+(left?'0%':'100%')+')'}]);
    run($('i',crease),[{transform:'scaleX(0)'},{transform:'scaleX(1)',offset:.50},{transform:'scaleX(0)'}]);
    motion=run($('.turn-reveal',rig),[{clipPath:left?'inset(0 0 0 100%)':'inset(0 100% 0 0)'},{clipPath:'inset(0 0% 0 0%)'}]);
  }
  const clean=()=>{for(const a of tracks)a.cancel();rig.remove();leaves.inert=false;vol.removeAttribute('aria-busy');pr.turn=null};
  t.abort=clean;motion.finished.then(()=>{if(paper!==pr||pr.turn!==t)return;const queued=t.queued;commit();clean();if(queued)turnTo(...queued)},()=>{});
}
function paperTurn(d){if(paper&&!paper.turn){const n=paper.at+d*paper.cols;turnTo(n,n)}}
function paperJump(id){if(!paper)return;const i=paper.pages.findIndex(p=>p.sid===id);if(i>=0)turnTo(Math.floor(i/paper.cols)*paper.cols,i)}

const mobileNow = () => stage.clientWidth <= 760 || (stage.clientWidth <= 980 && frameRoom() <= 380);
const novelSections = [['work','作品'],['story','作品简介'],['facts','作品资料'],['notes','阅读经历']];

function novelView() {
  const sc = host.classList.contains('compact-reader') ? stage : novState.scroll;
  return {sc, line: sc.getBoundingClientRect().top + 12, top: sc.scrollTop};
}
function novelScrollTo(view, top) {
  view.sc.scrollTo({top, behavior:'instant'});
}
function novelTextRange(el, offset) {
  const text = el.firstChild;
  const range = document.createRange();
  range.setStart(text, offset);
  range.setEnd(text, Math.min(offset + 1, text.length));
  return range.getBoundingClientRect();
}
function novelPosition() {
  const view = novelView();
  if (view.top < 1) return {sid:'work', start:true};
  const atEnd = view.sc.scrollHeight - view.sc.clientHeight - view.top < 2;
  const notes = novState.marks.find(node => node.dataset.nloc === 'notes');
  if (atEnd && notes.getBoundingClientRect().top > view.line) {
    return {sid:'notes', key:'notes', shift:0};
  }
  const el = novState.marks.find(node => node.getBoundingClientRect().bottom > view.line) || novState.marks.at(-1);
  const rect = el.getBoundingClientRect(), em = parseFloat(getComputedStyle(el).fontSize);
  const pos = {sid:el.closest('[id^="n-"]').id.slice(2), key:el.dataset.nloc};
  if (el.matches('p') && el.firstChild?.nodeType === Node.TEXT_NODE && el.firstChild.length && rect.top <= view.line) {
    let lo = 0, hi = el.firstChild.length - 1;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (novelTextRange(el, mid).bottom > view.line) hi = mid;
      else lo = mid + 1;
    }
    pos.off = lo;
    pos.shift = (novelTextRange(el, lo).top - view.line) / em;
  } else if (rect.top < view.line) {
    pos.fraction = Math.min(1, (view.line - rect.top) / Math.max(1, rect.height));
  } else {
    pos.shift = (rect.top - view.line) / em;
  }
  return pos;
}
function syncNovelPosition() {
  if (!novState || geometry() !== lastSize) return;
  novState.position = novelPosition();
  activeIndex(novState.position.sid);
}
function restoreNovel(pos) {
  const view = novelView();
  const el = novState.marks.find(node => node.dataset.nloc === pos?.key);
  if (!el || pos?.start) novelScrollTo(view, 0);
  else {
    const rect = el.getBoundingClientRect();
    const anchorY = Number.isInteger(pos.off) && el.firstChild?.nodeType === Node.TEXT_NODE
      ? novelTextRange(el, Math.min(pos.off, el.firstChild.length - 1)).top
      : rect.top + (pos.fraction || 0) * rect.height;
    const shift = (pos.shift || 0) * parseFloat(getComputedStyle(el).fontSize);
    novelScrollTo(view, view.top + anchorY - view.line - shift);
  }
  novState.position = pos || {sid:'work',start:true};
  novState.restoredTop = novelView().top;
  activeIndex(novState.position.sid);
}
function sizeNovel(anchor) {
  host.classList.toggle('compact-reader', mobileNow());
  stage.style.setProperty('--frame-height', frameRoom()+'px');
  restoreNovel(anchor);
}
function novJump(id) {
  if (id === 'work') { restoreNovel({sid:'work',start:true}); return; }
  const el = $('#n-'+id+' h3');
  if (el) restoreNovel({sid:id, key:el.dataset.nloc, shift:0});
}
function makeNovel(anchor) {
  const w = cur, rec = records(w), latest = rec.find(entry => entry.id === w.currentExperienceId) || rec[0], author = who(w);
  const platform = field(w,'阅读平台'), state = field(w,'连载状态') || field(w,'状态');
  const size = wordCount(field(w,'字数'));
  const paragraphs = (w.summary || '暂无简介。').split(/(?<=\n)|(?<=[。！？…])(?=[ \t]+\S)/u).filter(p => p.trim());
  const chips = [platform,state].filter(Boolean).map(x=>'<span>'+esc(x)+'</span>').join('');
  const facts = [['档案主创',author], ['来源所列作者',field(w,'作者')!==author && field(w,'作者')], ['阅读平台',platform],
    ['作品状态',state],['字数',size && size.toLocaleString('en-US')+' 字'],['档案来源',w.source?.label],['我的评分',rating(w) && rating(w)+' / 10']];
  const heading = (id, en, title) => '<div class="ser-heading"><span class="eyebrow">'+en+'</span><h3 data-nloc="'+id+'">'+title+'</h3></div>';
  const metric = size ? '<div class="ser-metric" data-nloc="length"><b>'+(size>=10000?(size/10000).toFixed(1):size)+'</b><span>'+(size>=10000?'万字':'字')+'</span><small>作品字数</small></div>' : '';
  const reading = '<div><h3>'+esc(curLabels.status)+'</h3>'+(latest?'<time>'+esc(fmtDate(latest.date))+'</time>':'')+'</div>';
  stage.className = 'category-stage device-stage serial-stage';
  stage.innerHTML = '<article class="serial"><header class="serial-head"><b>SERIAL / 书目</b><span>个人藏书</span></header>'+
    '<div class="serial-scroll" tabindex="0" aria-label="连载书目"><div id="n-work"><div class="serial-intro"><div class="serial-work" data-nloc="title">'+art(w)+
    '<div><span class="eyebrow">连载书架</span><h2>'+esc(w.title)+'</h2><p>'+esc(author)+'</p><div class="ser-meta">'+chips+'</div></div></div>'+metric+'</div>'+
    '<section class="reading-band" data-nloc="reading"><span class="eyebrow">我的阅读</span>'+reading+textBtn('ArrowDown','阅读经历','nov-notes','linkish')+'</section></div>'+
    '<section id="n-story" class="ser-section">'+heading('story','ABOUT','作品简介')+'<div class="ser-prose">'+paragraphs.map((p,i)=>'<p data-nloc="para-'+i+'">'+esc(p)+'</p>').join('')+'</div>'+
    '<div class="tagline">'+tags(w,3).map(x=>'<span>'+esc(x)+'</span>').join('')+'</div></section>'+
    '<section id="n-facts" class="ser-section">'+heading('facts','BOOK DATA','作品资料')+factRows(facts)+'</section>'+
    '<section id="n-notes" class="ser-section">'+heading('notes','MY JOURNAL','阅读经历')+(rec.map(noteRow).join('')||'<p>还没有阅读记录。</p>')+'</section></div>'+
    '<footer class="serial-foot">'+textBtn('PenLine','记经历','add','linkish')+linkSource(w)+'</footer></article>';
  for (const row of $$('.serial .facts > div')) row.dataset.nloc = 'field-'+row.firstElementChild.textContent;
  $$('.serial .journal-row').forEach((row,i) => {
    $('time',row).dataset.nloc = 'date-'+rec[i].id;
    $('p',row).dataset.nloc = 'note-'+rec[i].id;
  });
  const sc = $('.serial-scroll');
  novState = {scroll:sc, marks:$$('[data-nloc]',sc), position:null};
  indexFor(novelSections,anchor?.sid||'work');
  dock.innerHTML = '<div class="dock-lead">'+ico('BookMarked')+'<b>连载书架</b></div>'+textBtn('List','目录','toc','linkish');
  sizeNovel(anchor);
  sc.addEventListener('scroll',trackNovelScroll,{passive:true});
}
function trackNovelScroll() {
  if (!novState || geometry() !== lastSize || Math.abs(novelView().top - novState.restoredTop) < 1) return;
  novState.restoredTop = NaN;
  syncNovelPosition();
}
const filmList=[['hero','海报'],['story','故事简介'],['facts','演职资料'],['history','观看经历']];
function actorPairs(w){return (w.creators||[]).map(x=>{const match=x.name?.match(/^(.*?)\s*[（(]\s*饰\s*(.+?)[）)]$/);return match?[match[1],match[2]]:[x.name,x.role]}).filter(([a])=>a)}
function filmBg(w){return '<div class="film-bg" aria-hidden="true">'+art(w,'backfill','')+art(w,'film-art','')+'</div>'}
function rememberReact(){return reactions.get(cur.id)||{like:false,star:false}}
function filmLead(w){const flags=rememberReact();const btn=(icon,label,id,pressed)=>'<button data-act="react" data-val="'+id+'" title="'+label+'" aria-label="'+label+'"'+(typeof pressed==='boolean'?' aria-pressed="'+pressed+'"':'')+(id==='notes'?' aria-expanded="false" aria-controls="film-comments"':'')+'>'+ico(icon)+'</button>';
return '<section class="film-page film-lead" data-type="hero" aria-label="海报">'+filmBg(w)+'<div class="film-text"><button class="film-name" data-act="film-title" aria-label="'+esc('浏览故事简介：'+w.title)+'">'+art(w,'','')+'<span><strong>'+esc(w.title)+'</strong><small>'+esc([w.source?.label,field(w,'集数')].filter(Boolean).join(' · '))+'</small></span>'+ico('ChevronDown')+'</button></div><div class="reacts">'+btn('Heart','点赞','like',flags.like)+btn('MessageCircle','评论','notes')+btn('Star','收藏','star',flags.star)+btn('Forward','分享','share')+'</div></section>'}
function makeDrama(anchor) {
  const w = cur;
  stage.className = 'category-stage device-stage';
  stage.innerHTML = '<article class="film-shell"><div class="film-pager" tabindex="0" aria-label="短剧逐屏详情"></div><div class="comment-host" id="film-comments" hidden></div></article>';
  const pager = $('.film-pager'), shell = $('.film-shell');
  const slides = [{kind:'hero',html:filmLead(w)}];
  drama = {at:0,pager,shell,slides,position:pagePosition(slides[0]),comments:null};
  filmDock();
  const room = frameRoom(), available = stage.clientWidth;
  stage.style.setProperty('--frame-height',Math.max(220,room)+'px');
  shell.style.setProperty('--poster-ratio',Math.max(.56,Math.min(.82,coverRatio)));
  shell.classList.toggle('landscape-film',room<=356 && available>=480);
  const probe = document.createElement('section');
  probe.className = 'film-page film-measure';
  probe.setAttribute('aria-hidden','true');
  probe.inert = true;
  shell.append(probe);
  const colors = {story:['故事简介','SYNOPSIS'],facts:['演职资料','CREDITS'],history:['观看经历','MY JOURNAL']};
  function words(kind,body,part) {
    const action = kind==='history' ? textBtn('Plus','记经历','add') : '';
    return '<div class="screen-words"><header><span class="eyebrow">'+colors[kind][1]+(part?' · 续':'')+'</span><h2>'+colors[kind][0]+'</h2></header>'+body+action+'</div>';
  }
  function fits(kind,body,part) {
    probe.dataset.type = kind;
    probe.innerHTML = words(kind,body,part);
    const box = probe.firstElementChild;
    const end = box.getBoundingClientRect().bottom - parseFloat(getComputedStyle(box).paddingBottom);
    return box.scrollHeight <= box.clientHeight+1 && box.lastElementChild.getBoundingClientRect().bottom <= end+.75;
  }
  function grouping(kind,items) {
    let body = '', part = 0, segments = [];
    function append(key,start,end,html) {
      body += html;
      segments.push([key,start,end]);
    }
    function emit() {
      if (!segments.length) return;
      const label = colors[kind][0]+(part?'，续页':'');
      slides.push({kind,segments,html:'<section class="film-page" data-type="'+kind+'" aria-label="'+label+'">'+filmBg(w)+words(kind,body,part)+'</section>'});
      part++;
      body = '';
      segments = [];
    }
    for (const item of items) {
      if (item.html) {
        if (body && !fits(kind,body+item.html,part)) emit();
        append(item.key,0,1,item.html);
        continue;
      }
      const chars = Array.from(item.str);
      let from = 0;
      while (from < chars.length) {
        const fragment = end => item.make(esc(chars.slice(from,end).join('')));
        if (fits(kind,body+fragment(chars.length),part)) { append(item.key,from,chars.length,fragment(chars.length)); break; }
        let lo = from, hi = chars.length;
        while (lo < hi) {
          const mid = Math.ceil((lo+hi)/2);
          if (fits(kind,body+fragment(mid),part)) lo=mid; else hi=mid-1;
        }
        if (body && lo-from < 10) { emit(); continue; }
        let end = Math.max(from+1,lo);
        while (end>from+1 && /^[，。！？、；：）》」』”’】]$/.test(chars[end]||'')) end--;
        append(item.key,from,end,fragment(end));
        from = end;
        emit();
      }
    }
    emit();
  }
  grouping('story',[{key:'synopsis',str:w.summary||'暂无故事简介。',make:s=>'<p data-film-story>'+s+'</p>'}]);
  const episodes = field(w,'集数'), date = fmtDate(field(w,'上线日期'));
  const credits = actorPairs(w).map(([a,b],i)=>({key:'actor-'+i,html:'<div class="credit-line"><b>'+esc(a)+'</b><span>'+esc(b)+'</span></div>'}));
  if (episodes || date) credits.unshift({key:'release',html:'<div class="episode"><b>'+esc(episodes)+'</b><span>'+esc(date?date+' 上线':'')+'</span></div>'});
  grouping('facts',credits.length ? credits : [{key:'empty',html:'<p>暂无演职资料。</p>'}]);
  const entries = records(w,true);
  grouping('history',entries.length ? entries.map(e=>({
    key:'entry-'+e.id, str:e.content||'记录状态更新',
    make:s=>'<div class="film-record"><header><time>'+esc(fmtDate(e.date))+'</time><small>'+esc(status(e))+'</small></header><p>'+s+'</p></div>'
  })) : [{key:'empty',html:'<p>尚无观看记录。</p>'}]);
  probe.remove();
  pager.innerHTML = slides.map(slide=>slide.html).join('');
  indexFor(filmList,'hero');
  const index = pageForPosition(slides,anchor);
  filmGo(index,true,anchor);
  pager.onscroll = () => {
    const d = drama;
    if (d?.pager!==pager || d.comments || geometry()!==lastSize) return;
    const next = Math.max(0,Math.min(slides.length-1,Math.round(pager.scrollTop/pager.clientHeight)));
    if (next !== d.at) { d.at=next; d.position=pagePosition(slides[next]); filmDock(); }
  };
  if (anchor?.comments) openFilmComments(anchor.comments);
}
function filmDock(){const d=drama;if(!d)return;const sl=d.slides[d.at],label=filmList.find(x=>x[0]===sl.kind)?.[1]||'海报';activeIndex(sl.kind);
if(!$('#film-section',dock))dock.innerHTML='<div class="dock-lead">'+ico('Clapperboard')+'<b id="film-section"></b></div><div class="dock-nav">'+iconBtn('ArrowUp','上一屏','film-up')+'<span class="page-count"></span>'+iconBtn('ArrowDown','下一屏','film-down')+'</div>';
$('#film-section',dock).textContent=label;$('.page-count',dock).textContent=(d.at+1)+' / '+d.slides.length;$('[data-act=film-up]',dock).disabled=!!d.comments||d.at===0;$('[data-act=film-down]',dock).disabled=!!d.comments||d.at===d.slides.length-1}
function filmGo(index,instant=false,position=null){
  const d=drama;if(!d||d.comments)return;
  index=Math.max(0,Math.min(index,d.slides.length-1));
  d.at=index;d.position=position?{sid:position.sid,key:position.key,off:position.off}:pagePosition(d.slides[index]);
  d.pager.scrollTo({top:d.pager.children[index].offsetTop,behavior:instant||matchMedia('(prefers-reduced-motion:reduce)').matches?'instant':'smooth'});
  filmDock();say($('#film-section',dock).textContent);
}
function dramaJump(id){if(drama?.comments)closeFilmComments(true,false);if(!drama)return;const ix=drama.slides.findIndex(s=>s.kind===id);if(ix>=0)filmGo(ix)}
async function react(b){const key=b.dataset.val;if(key==='like'||key==='star'){const f=rememberReact();f[key]=!f[key];reactions.set(cur.id,f);b.setAttribute('aria-pressed',String(f[key]));say(key==='like'?(f[key]?'已点赞':'取消点赞'):(f[key]?'已收藏':'取消收藏'))}else if(key==='notes')openFilmComments();else{const url=fullsrc(cur);if(!url){toast('暂无可分享的来源链接');return}try{await navigator.clipboard.writeText(url);toast('已复制来源链接')}catch{window.open(url, '_blank', 'noopener,noreferrer')}}}

function commentAnchor(){
  const c=drama?.comments;if(!c||c.closing)return null;
  return {top:c.list.scrollTop,editing:document.activeElement===c.input,selection:[c.input.selectionStart,c.input.selectionEnd]};
}
function paintComments(c){
  const entries=records(cur,true).reverse();
  c.count.textContent=String(entries.length);
  c.list.innerHTML=entries.length?entries.map(e=>'<li class="comment-row"><span class="comment-avatar" aria-hidden="true">'+ico('UserRound')+'</span><div class="comment-body"><div class="comment-author">我</div><p>'+esc(e.content||'记录状态更新')+'</p>'+(e.imageUrls||[]).map(x=>'<img class="comment-photo" loading="lazy" decoding="async" src="'+esc(x)+'" alt="经历配图">').join('')+'<div class="comment-meta"><time datetime="'+esc(e.date)+'">'+esc(fmtDate(e.date))+'</time>'+(status(e)?'<span>'+esc(status(e))+'</span>':'')+'</div></div></li>').join(''):'<li class="comments-empty">'+ico('MessageCircle')+'<span>还没有评论</span></li>';
}
function openFilmComments(anchor){
  const d=drama;if(!d||d.comments)return;
  const host=$('#film-comments',d.shell);
  host.innerHTML='<button type="button" class="comments-shade" data-act="close-comments" tabindex="-1" aria-hidden="true"></button><section class="comments-sheet" role="region" aria-labelledby="comments-title" tabindex="-1"><header class="comments-head"><div class="comments-handle" aria-hidden="true"><i></i></div><div class="comments-heading"><h2 id="comments-title">评论 <small class="comments-count"></small></h2><span class="comments-private">'+ico('LockKeyhole')+'仅自己可见</span><button class="comments-close" type="button" data-act="close-comments" title="关闭评论区" aria-label="关闭评论区">'+ico('X')+'</button></div></header><ul class="comments-list" aria-label="我的评论" tabindex="0"></ul><form class="comment-compose"><label class="sr" for="film-comment-input">写评论</label><textarea id="film-comment-input" name="comment" rows="1" placeholder="写下你的观后感…" required></textarea><button class="comment-send" type="submit" title="发送评论" aria-label="发送评论">'+ico('SendHorizontal')+'</button></form><span class="comment-feedback" role="status"></span></section>';
  const c=d.comments={host,sheet:$('.comments-sheet',host),list:$('.comments-list',host),count:$('.comments-count',host),input:$('textarea',host),send:$('.comment-send',host),closing:false};
  const key=cur.id,form=$('form',host),trigger=$('.reacts [data-val=notes]',d.pager);
  c.input.value=filmDrafts.get(key)||'';paintComments(c);
  const sync=()=>{c.send.disabled=commentWrites.has(key)||!c.input.value.trim();c.input.style.height='auto';c.input.style.height=Math.min(c.input.scrollHeight+2,78)+'px'};
  host.hidden=false;d.shell.classList.add('comments-open');trigger.setAttribute('aria-expanded','true');d.pager.inert=true;filmDock();sync();
  c.input.addEventListener('input',()=>{filmDrafts.set(key,c.input.value);sync()});
  c.input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();if(!c.send.disabled)form.requestSubmit()}});
  form.addEventListener('submit',async e=>{
    e.preventDefault();const content=c.input.value.trim();if(!content||drama!==d||c.closing||commentWrites.has(key))return;
    commentWrites.add(key);
    filmDrafts.delete(key);
    c.input.value='';
    sync();
    const saved = await saveComment(key, {date: localDay(), status: cur.status === 'not_started' ? 'active' : cur.status, content});
    commentWrites.delete(key);
    if (!saved && !filmDrafts.has(key)) filmDrafts.set(key, content);
    hostRoot?.dispatchEvent(new Event('category-comment-settled'));
  });
  c.sync=()=>{if(!c.input.value)c.input.value=filmDrafts.get(key)||'';sync()};
  const handle=$('.comments-handle',host);let down=null;
  handle.onpointerdown=e=>{if(e.button!==0)return;down=e.clientY;handle.setPointerCapture(e.pointerId)};
  handle.onpointermove=e=>{if(down!==null)c.sheet.style.transform='translateY('+Math.max(0,e.clientY-down)+'px)'};
  handle.onpointerup=e=>{if(down===null)return;const dy=e.clientY-down;down=null;if(dy>36)closeFilmComments();else c.sheet.style.removeProperty('transform')};
  handle.onpointercancel=()=>{down=null;c.sheet.style.removeProperty('transform')};
  if(!anchor&&!matchMedia('(prefers-reduced-motion: reduce)').matches)c.entry=c.sheet.animate([{transform:'translateY(100%)'},{transform:'translateY(0)'}],{duration:230,easing:'cubic-bezier(.17,.73,.24,1)'});
  c.list.scrollTop=anchor?.top||0;
  if(anchor?.editing){c.input.focus({preventScroll:true});if(anchor.selection)c.input.setSelectionRange(...anchor.selection)}
  else c.sheet.focus({preventScroll:true});
}
function closeFilmComments(instant=false,refocus=true){
  const d=drama,c=d?.comments;if(!c||c.closing&&!instant)return;
  const finish=()=>{
    if(drama!==d||d.comments!==c)return;
    c.host.hidden=true;c.host.replaceChildren();d.comments=null;d.pager.inert=false;d.shell.classList.remove('comments-open');
    filmDock();
    const trigger=$('.reacts [data-val=notes]',drama.pager);trigger.setAttribute('aria-expanded','false');if(refocus)trigger.focus({preventScroll:true});
  };
  if(instant||matchMedia('(prefers-reduced-motion: reduce)').matches){finish();return}
  const start=getComputedStyle(c.sheet).transform;c.entry?.cancel();c.closing=true;
  const exit=c.sheet.animate([{transform:start==='none'?'translateY(0)':start},{transform:'translateY(102%)'}],{duration:165,easing:'ease-in',fill:'forwards'});
  exit.finished.then(finish,()=>{});
}

  const stage = $('.category-stage'), dock = $('.category-dock');
  const sections = $('.category-sections'), announcement = $('.category-announcement');
  const say = message => { announcement.textContent = message; };
  const mode = cur.category;
  let paper = null, drama = null, novState = null;
  let lastSize = '', frame = 0;
  let typeSize = preferences.typeSize;
  const {filmDrafts, reactions, commentWrites} = preferences;
  const localDay = () => {
    const day = new Date();
    return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-');
  };
  const fields = work => work.infobox || [];
  const field = (work, key) => String(fields(work).find(entry => entry.key === key)?.value ?? '');
  const who = work => work.creators?.[0]?.name || field(work, '作者');
  const records = (work, ascending = false) => {
    const items = (work.experiences || []).slice();
    return ascending ? items : items.reverse();
  };
  const status = entry => curLabels.recordStatus(entry?.status) || '';
  const art = (w, cls = '', alt = w.title + '封面') => w.coverUrl
    ? '<img draggable="false" class="' + cls + '" src="' + esc(w.coverUrl) + '" alt="' + esc(alt) + '" data-im-poster>'
    : '<span class="fallback-art ' + cls + '">' + esc(w.title) + '</span>';
  const noteRow = e => '<div class="journal-row"><time>' + esc(fmtDate(e.date)) + '</time><small>' + esc(status(e)) + '</small><p>' +
    esc(e.content || '记录状态更新') + '</p>' + (e.imageUrls || []).map(url => '<img src="' + esc(url) + '" alt="经历配图" loading="lazy" decoding="async">').join('') + '</div>';

  function wordCount(value) {
    const match = value.replace(/[,，\s]/g, '').match(/(\d+(?:\.\d+)?)\s*(万|亿)?/);
    if (!match) return 0;
    return Math.round(Number(match[1]) * ({万: 10000, 亿: 100000000}[match[2]] || 1));
  }
  function indexFor(items, selected) {
    sections.innerHTML = items.map(([key, name]) =>
      '<button type="button" data-act="jump" data-val="' + esc(key) + '">' + esc(name) + '</button>').join('');
    activeIndex(selected);
  }
  function activeIndex(id) {
    for (const button of sections.children) button.setAttribute('aria-current', button.dataset.val === id);
  }
  function capture() {
    if (paper) return {kind:'paper', ...paperAnchor()};
    if (novState) return {kind:'novel', ...novState.position};
    if (drama) return {kind:'drama', ...drama.position, comments:commentAnchor()};
    return null;
  }
  function geometry() {
    return [stage.clientWidth, frameRoom(), mobileNow()].join('/');
  }
  function draw(anchor) {
    paper?.turn?.abort();
    paper = drama = novState = null;
    stage.replaceChildren();
    dock.replaceChildren();
    stage.removeAttribute('style');
    if (mode === 'book' || mode === 'manga') makePaper(anchor);
    else if (mode === 'novel') makeNovel(anchor);
    else makeDrama(anchor);
    lastSize = geometry();
    bindImages();
  }
  function repaint() {
    frame = 0;
    if (!host.isConnected || host.hidden || stage.clientWidth < 1 || geometry() === lastSize) return;
    const anchor = capture(), active = document.activeElement;
    const control = active?.dataset.act;
    const controlValue = active?.dataset.val;
    const target = active?.matches('#volume,.film-pager,.serial-scroll')
      ? active.matches('#volume') ? '#volume' : '.' + active.className : '';
    if (novState) {
      sizeNovel(anchor);
      lastSize = geometry();
    } else {
      draw(anchor);
      if (!drama?.comments) {
        if (target) $(target)?.focus({preventScroll:true});
        else if (control && !active.isConnected) {
          const replacement = $$('[data-act]').find(node => node.dataset.act === control && node.dataset.val === controlValue);
          replacement?.focus({preventScroll:true});
        }
      }
    }
  }
  function changeSize(value) {
    const anchor = capture();
    typeSize = Number(value);
    preferences.typeSize = typeSize;
    try { localStorage.setItem('grdag_category_type_size', String(typeSize)); } catch (_) {}
    draw(anchor);
  }

  host.onclick = event => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const {act, val} = button.dataset;
    switch (act) {
      case 'jump':
        if (paper) paperJump(val);
        else if (novState) novJump(val);
        else dramaJump(val);
        break;
      case 'toc':
        sections.querySelector('[aria-current=true]')?.focus({preventScroll:true});
        break;
      case 'add': openArchive(true); break;
      case 'prev': paperTurn(-1); break;
      case 'next': paperTurn(1); break;
      case 'nov-notes': novJump('notes'); break;
      case 'film-title': filmGo(1); break;
      case 'film-up': filmGo(drama.at - 1); break;
      case 'film-down': filmGo(drama.at + 1); break;
      case 'react': react(button); break;
      case 'close-comments': closeFilmComments(); break;
    }
  };
  $('.category-type').onchange = event => changeSize(event.target.value);
  host.onkeydown = event => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    if (drama?.comments) {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeFilmComments(); }
      return;
    }
    if (event.target.closest('input,textarea,select,[contenteditable]')) return;
    if (paper && ['ArrowLeft','ArrowRight'].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      paperTurn((event.key === 'ArrowRight' ? 1 : -1) * (paper.m ? -1 : 1));
    } else if (drama && ['ArrowUp','ArrowDown'].includes(event.key)) {
      event.preventDefault();
      filmGo(drama.at + (event.key === 'ArrowDown' ? 1 : -1));
    }
  };
  const observer = new ResizeObserver(() => {
    if (!frame && !host.hidden && geometry() !== lastSize) frame = requestAnimationFrame(repaint);
  });
  observer.observe(stage);
  stage.addEventListener('scroll', () => {
    if (novState && host.classList.contains('compact-reader')) trackNovelScroll();
  }, {passive:true});
  function syncCommentDraft() { drama?.comments?.sync(); }
  hostRoot.addEventListener('category-comment-settled', syncCommentDraft);
  function update({work:nextWork, labels:nextLabels, cover:nextCover, navigation:nextNavigation, coverOnly = false} = {}) {
    if (!nextWork || nextWork.id !== cur.id || nextWork.category !== cur.category) return false;
    const prevCoverUrl = cur.coverUrl || '';
    const nextRatio = nextCover ? ratioOf(nextCover) : (nextWork.coverUrl ? coverRatio : 2 / 3);
    const ratioChanged = Math.abs(nextRatio - coverRatio) > 0.01;
    cur = nextWork;
    if (nextLabels) curLabels = nextLabels;
    if (nextNavigation) {
      curNavigation = nextNavigation;
      const prevBtn = $('.category-work-navigation [data-im-action="previous"]');
      const nextBtn = $('.category-work-navigation [data-im-action="next"]');
      if (prevBtn) prevBtn.disabled = !curNavigation.previous;
      if (nextBtn) nextBtn.disabled = !curNavigation.next;
    }
    coverRatio = nextRatio;
    const titleEl = $('#category-work-title');
    if (titleEl && titleEl.textContent !== cur.title) titleEl.textContent = cur.title;
    if (coverOnly && !ratioChanged && (cur.coverUrl || '') === prevCoverUrl) return true;
    draw(capture());
    return true;
  }
  draw(position);
  return {
    id: cur.id,
    capture,
    update,
    destroy() {
      observer.disconnect();
      cancelAnimationFrame(frame);
      paper?.turn?.abort();
      hostRoot?.removeEventListener('category-comment-settled', syncCommentDraft);
    }
  };
  }
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, { categoryDetail: { categories, mount } });
})();
