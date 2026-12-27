const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');

const html = fs.readFileSync(path.join(root, 'web/index.html'), 'utf8');
const assets = Array.from(html.matchAll(/(?:src|href)=["']\/static\/([^"'?]+\.(?:js|css))([^"']*)["']/g));
const scripts = assets.map(match => match[1]).filter(name => name.endsWith('.js'));

function loadApp(context) {
  for (const file of scripts) {
    let code = fs.readFileSync(path.join(root, 'web', file), 'utf8');
    if (file === 'app.js') code = code.replace(/applyAppearance\(false\);\s*boot\(\);\s*$/, '');
    vm.runInContext(code, context, {filename:file});
  }
}

test('首页按顺序加载本地脚本，全部 JS 和 CSS 版本与 VERSION 一致', () => {
  const version = fs.readFileSync(path.join(root, 'VERSION'), 'utf8').trim();
  assert.equal(scripts.at(-1), 'app.js');
  assert.ok(assets.some(match => match[1].endsWith('.css')));
  assert.equal(new Set(scripts).size, scripts.length);
  for (const [, file, query] of assets) {
    assert.equal(query, '?v=' + version, file);
    assert.ok(fs.statSync(path.join(root, 'web', file)).isFile(), file);
  }
});

function app(fetch) {
  const elements = new Map();
  const element = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      hidden: true, innerHTML: '', className: '', value:'', style: {setProperty() {}},
      isConnected:true, attributes:new Map(),
      classList: { values:new Set(), contains(k) { return this.values.has(k); },
        toggle(k, on = !this.contains(k)) { if (on) this.add(k); else this.remove(k); return on; },
        add(...keys) { keys.forEach(k => this.values.add(k)); }, remove(...keys) { keys.forEach(k => this.values.delete(k)); } },
      setAttribute(k, v) { this.attributes.set(k, String(v)); }, getAttribute(k) { return this.attributes.get(k); },
      removeAttribute(k) { this.attributes.delete(k); }, focus() { context.document.activeElement = this; },
      addEventListener(type, handler) { this['on' + type] = handler; },
      querySelectorAll: () => [], contains: () => false, scrollIntoView() {},
    });
    return elements.get(selector);
  };
  const context = vm.createContext({
    fetch, AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    getComputedStyle: node => ({gridTemplateColumns:"150px 150px", visibility:node?.style?.visibility || 'visible'}),
    localStorage: { getItem: () => null },
    requestAnimationFrame: callback => callback(),
    window: { addEventListener() {} },
    document: { querySelector: element, querySelectorAll: () => [], addEventListener() {}, body:{},
      contains: node => node.isConnected, documentElement:{dataset:{}} },
  });
  loadApp(context);
  vm.runInContext('renderTabs=()=>{};renderStatusChips=()=>{};renderStats=()=>{};', context);
  return { run: code => vm.runInContext(code, context), elements, el:element };
}
const response = data => ({ ok: true, json: async () => data });
const snapshot = score => ({ works: [{ id: 'w', title: '作品', rating: score }],
  series: [{ id: 's', name: '系列', memberCount: 1, avgRating: score }], settings: {}, undoAvailable: true });

function reviewMetrics(a) {
  a.run('ArchiveV2.collection.render("insights")');
  const html = a.elements.get('#insightsCollection').innerHTML;
  return Object.fromEntries([...html.matchAll(/data-review-metric="(\w+)">(\d+)</g)].map(([, key, value]) => [key, Number(value)]));
}

test('年度回顾按记录日期合并评分和经历，闰日连续且同一作品的重复完成只计一次', () => {
  const a = app();
  a.run(`S.works = [
    {id:'a',category:'book',status:'active',experiences:[
      {date:'2024-02-28',status:'completed',createdAt:'2026-01-02'},
      {date:'2024-02-29',status:'completed'}, {date:'2024-02-29',status:'active'},
      {date:'2023-12-31',status:'completed'}, {date:'2025-02-29',status:'completed'}
    ],ratingHistory:[{date:'2024-02-28',score:0}, {at:'2024-03-01T23:00:00-08:00',score:7}]},
    {id:'b',category:'movie',status:'completed',ratingHistory:[{date:'2024-03-01',score:9}, {at:'旧日期无效',date:'2024-03-04',score:'8.5'}]},
    {id:'c',status:'completed',experiences:[{date:'0000-00-00',status:'completed'}]}
  ]`);
  const before = a.run('JSON.stringify(S.works)');
  assert.deepEqual(reviewMetrics(a), {days:4, streak:3, works:2, completed:1, experiences:3, ratings:4});
  assert.match(a.elements.get('#insightsCollection').innerHTML, /value="2024" selected/);
  assert.equal(a.run('JSON.stringify(S.works)'), before);
});

test('年度回顾空档案禁用跳转，记录更新后重算天数和可用入口', () => {
  const a = app();
  assert.deepEqual(reviewMetrics(a), {days:0, streak:0, works:0, completed:0, experiences:0, ratings:0});
  const markup = () => a.elements.get('#insightsCollection').innerHTML;
  assert.match(markup(), /data-review-journey="experience" disabled/);
  assert.match(markup(), /data-review-journey="rating" disabled/);
  a.run(`S.works = [{id:'a',ratingHistory:[{date:'2020-12-31',score:7},{date:'2021-01-01',score:8}]}]`);
  assert.deepEqual(reviewMetrics(a), {days:1, streak:1, works:1, completed:0, experiences:0, ratings:1});
  assert.match(markup(), /value="2021" selected/);
  assert.match(markup(), /data-review-journey="rating">/);
  assert.match(markup(), /data-review-journey="experience" disabled/);
});

test('顶栏搜索输入法选字不触发跳转，确认查询后才进入作品库', () => {
  const a = app();
  a.run(`S.view = 'home'; S.filters.q = '山'; setAppView = view => { S.view = view; }; bindSearch();`);
  const input = a.elements.get('#searchInput');
  for (const flags of [{isComposing:true}, {keyCode:229}]) {
    input.onkeydown({key:'Enter', ...flags});
    assert.equal(a.run('S.view'), 'home');
  }
  input.onkeydown({key:'Enter', preventDefault() {}});
  assert.equal(a.run('S.view'), 'archive');
});

test('late link and search results cannot refill a closed or different editor', async () => {
  for (const operation of ['doRefillParse()', 'pickRefill(0)']) {
    for (const closeOnly of [true, false]) {
      const calls = [];
      let finish;
      const a = app(url => {
        calls.push(url);
        return new Promise(resolve => { finish = resolve; });
      });
      a.run(`toast=()=>{}; modalIsOpen=()=>true;
        el('#rfLink').value='https://example.org/a';
        S.add={mode:'edit', editId:'A', category:'movie', refItems:[{ref:{}}]}`);
      const job = a.run(operation);
      a.run(closeOnly ? 'modalIsOpen=()=>false' : `S.add={mode:'edit',editId:'B'}`);
      finish(response({ok:true, draft:{title:'A'}}));
      await job;
      assert.deepEqual(calls, [operation === 'pickRefill(0)' ? '/api/resolve' : '/api/web-import']);
    }
  }
});

test('切换录入对象会取消旧查询并解除旧表单的提交锁', () => {
  const a = app();
  a.run(`modalIsOpen=()=>true; renderAdd=focusAfterRender=()=>{};
    const lookup=new AbortController(); S.add.lookup=lookup;
    el('#addFoot').inert=el('#addBody').inert=true;
    openEdit({id:'b',title:'乙',source:{name:'manual'}})`);
  assert.equal(a.run('lookup.signal.aborted'), true);
  assert.equal(a.run('el("#addBody").inert || el("#addFoot").inert'), false);
  assert.equal(a.run('S.add.editId'), 'b');
  a.run('openAdd()');
  assert.equal(a.run('S.add.editId'), null);
  assert.equal(a.run('S.add.draft'), null);
});

test('局部响应缺少成员编号时整库同步，读失败也不会写入半组变更', async () => {
  const a = app(async path => response(path === '/api/bootstrap' ? {ok:false} : {
    ok:true, baseRevision:'before', revision:'after', series:{id:'s',name:'新系列'},
    changedWorks:[{id:'a',title:'新标题'}, {title:'缺少编号'}],
  }));
  a.run(`S.works=[{id:'a',title:'旧标题'}]; S.series=[{id:'s',name:'原系列'}];
    S.revision='before'; refreshViews=()=>{}`);
  const result = await a.run('api("/api/series/s/members",{method:"POST"})');
  assert.equal(result.ok, true);
  assert.equal(a.run('S.syncPending'), true);
  assert.equal(a.run('S.revision'), 'before');
  assert.equal(a.run('S.works.length'), 1);
  assert.equal(a.run('findWork("a").title'), '旧标题');
  assert.equal(a.run('seriesById("s").name'), '原系列');
});

test('设置写入后以整库读回为准，读取失败时仍显示已保存值', async () => {
  for (const available of [true,false]) {
    const a = app(async path => response(path === '/api/settings'
      ? {ok:true,settings:{home_hidden_work_ids:['a']}}
      : available ? {...snapshot(8),settings:{home_hidden_work_ids:['b']}} : {ok:false}));
    a.run('toast=refreshViews=()=>{}');
    await a.run('setHomeWorkHidden("a",true)');
    assert.equal(a.run('S.settings.home_hidden_work_ids[0]'), available ? 'b' : 'a');
    assert.equal(a.run('S.syncPending'), !available);
  }
});

test('switching works during a music upload cancels the pending form save', async () => {
  const calls = [];
  const a = app(url => { calls.push(url); return response({ok:false}); });
  a.run(`modalIsOpen=()=>true; toast=()=>{};
    S.add={mode:'edit',editId:'A'}; el('#fTitle').value='作品甲';
    ArchiveV2.backgroundEditor={read:()=>[]};
    ArchiveV2.bgmEditor={read:()=>new Promise(resolve=>window.finish=resolve)}`);
  const job = a.run('saveWork()');
  assert.equal(a.el('#addClose').disabled, true);
  assert.equal(a.run('typeof window.finish'), 'function');
  a.run(`S.add={mode:'edit',editId:'B'}; window.finish(null)`);
  await job;
  assert.deepEqual(calls, []);
});

test('home uses the current experience for same-day imports and falls back to the last entry', () => {
  const a = app();
  a.run(`const records = [{id:'a', date:'2026-01-02'}, {id:'b', date:'2026-01-02'}]`);
  assert.equal(a.run(`homeRecentRecord({experiences:records,currentExperienceId:'b'}).id`), 'b');
  assert.equal(a.run(`homeRecentRecord({experiences:records,currentExperienceId:'a'}).id`), 'a');
  assert.equal(a.run('homeRecentRecord({experiences:records}).id'), 'b');
  assert.equal(a.run('homeRecentRecord({})'), null);
});

test('shared local search covers full work fields and every linked series, with immediate index updates', () => {
  const a = app(async () => response({ok:true}));
  a.run(`S.series=[{id:'s1',name:'银河系列',members:[{id:'w'}]},{id:'s2',name:'深海系列',members:[{id:'w'}]}];
    S.works=[{id:'w',title:'片名',originalTitle:'Original',aliases:['别名'],creators:[{role:'导演',name:'创作者独词'}],
      tags:['标签独词'],summary:'简介独词',experiences:[{content:'经历独词'}],infobox:[{key:'资料键',value:'资料独词'}],
      userFields:[{key:'自定义键',value:'自定义独词'}],seriesLinks:[{id:'s1'},{id:'s2'}]},
      {id:'legacy',title:'旧档案',category:'book'}];
    S.filters={cat:'all',status:'all',time:'all',sort:'recent',q:'',searchScope:'full'};`);
  const checks = ['创作者独词','标签独词','简介独词','经历独词','资料独词','自定义独词','银河系列','深海系列','资料键','自定义键','导演创作者'];
  for (const query of checks) {
    a.run(`S.filters.q=${JSON.stringify(query)}`);
    assert.deepEqual(Array.from(a.run('visibleWorks()'), work => work.id), ['w'], query);
    assert.deepEqual(Array.from(a.run(`matchingWorks(${JSON.stringify(query)},'full')`), work => work.id), ['w'], query);
  }
  a.run(`S.filters.q='  oRiGINal  '; S.filters.searchScope='title'`);
  assert.deepEqual(Array.from(a.run('visibleWorks()'), work => work.id), ['w']);
  a.run(`S.filters.q='创作者独词'; S.filters.searchScope='title'`);
  assert.equal(a.run('visibleWorks().length'), 0);
  a.run(`S.filters.searchScope='full'; S.filters.q='银河系列';
    replaceSeries({...seriesById('s1'),name:'新系列名'});`);
  assert.equal(a.run('visibleWorks().length'), 0);
  a.run(`S.filters.q='新系列名'`);
  assert.equal(a.run('visibleWorks().length'), 1);
  a.run(`applyWork({...findWork('w'),summary:'已更新的新简介'})`);
  a.run(`S.filters.q='简介独词'`);
  assert.equal(a.run('visibleWorks().length'), 0);
  a.run(`S.filters.q='已更新的新简介'`);
  assert.equal(a.run('visibleWorks().length'), 1);
  assert.equal(a.run("findWork('legacy').title"), '旧档案');
});

test('title queries skip full text and a rating change reuses other members’ cached text', () => {
  const a = app();
  a.run(`let reads=0;
    S.works=[{id:'a',title:'甲',seriesLinks:[{id:'s'}]},
      {id:'b',title:'乙',seriesLinks:[{id:'s'}],get summary(){reads++;return '独词'}}];
    S.series=[{id:'s',name:'原名',members:[{id:'a'},{id:'b'}]}];
    S.revision='before'; refreshViews=()=>{};
    matchingWorks('乙','title')`);
  assert.equal(a.run('reads'), 0);
  a.run(`matchingWorks('独词','full');
    applyChanges({baseRevision:'before',revision:'after',work:{...findWork('a'),rating:8},
      relatedSeries:[{...seriesById('s'),avgRating:8}]},'/api/works/a/rating');
    matchingWorks('原名','full')`);
  assert.equal(a.run('reads'), 1);
  assert.equal(a.run(`findWork('a').rating`), 8);
  assert.equal(a.run(`seriesById('s').avgRating`), 8);
});

test('failed snapshot refresh still applies member removals, deletion and clear to local search', async () => {
  const a = app(async path => {
    if (path === '/api/bootstrap') return response({ok:false});
    if (path.endsWith('/members/a')) return response({ok:true, series:{id:'s',name:'系列',members:[]},
      changedWorks:[{id:'a',title:'作品',seriesLinks:[]}]});
    return response({ok:true});
  });
  a.run(`refreshViews=()=>{}; S.works=[{id:'a',title:'作品',seriesLinks:[{id:'s'}]}];
    S.series=[{id:'s',name:'系列',members:[{id:'a'}]}]`);
  assert.equal(a.run(`matchingWorks('系列','full').length`), 1);
  await a.run(`api('/api/series/s/members/a',{method:'DELETE'})`);
  assert.equal(a.run(`matchingWorks('系列','full').length`), 0);
  await a.run(`api('/api/works/a',{method:'DELETE'})`);
  assert.equal(a.run(`findWork('a')`), undefined);
  await a.run(`api('/api/clear-data',{method:'POST'})`);
  assert.equal(a.run(`seriesById('s')`), null);
  assert.equal(a.run(`matchingWorks('作品','title').length`), 0);
});

test('only the last refill selection writes even when an earlier lookup ignores cancellation', async () => {
  let finish;
  const writes = [], previews = [];
  const a = app(async (url, options) => {
    if (url === '/api/resolve') return new Promise(resolve => { finish = resolve; });
    if (url === '/api/bootstrap') return response(snapshot(9));
    const body = JSON.parse(options.body);
    if (url === '/api/sources/preview') {
      previews.push(body.draft.title);
      return response({ok:true, previewId:body.draft.title, baseRevision:'r', fields:[{key:'title',incoming:body.draft.title}]});
    }
    assert.equal(url, '/api/works/w/refill');
    assert.deepEqual(body, {previewId:'second',baseRevision:'r',fields:['title']});
    writes.push(body.previewId);
    return response({ok:true, work:{id:'w', title:body.previewId}});
  });
  a.run(`toast=renderAdd=renderWall=()=>{}; modalIsOpen=()=>true;
    S.add={mode:'edit',editId:'w',category:'book',refItems:[{ref:{}},{draft:{title:'second'}}]}`);
  const first = a.run('pickRefill(0)');
  await a.run('pickRefill(1)');
  finish(response({ok:true, draft:{title:'first'}}));
  await first;
  assert.deepEqual(previews, ['second']);
  assert.deepEqual(writes, []);
  assert.equal(a.run('S.undoAvailable'), false);
  await a.run(`focusAfterRender=()=>{}; const apply=()=>saveRefill(S.add, S.add.refillPreview, ['title']); Promise.all([apply(),apply()])`);
  assert.deepEqual(writes, ['second']);
  assert.equal(a.run('S.add.draft.title'), 'second');
});

test('字段差异只预选空白，保留手改和零分，来源评分与个人评分分开', () => {
  const a = app();
  const html = a.run(`refillPreviewHTML({fields:[
    {key:'title',current:'手写',incoming:'<外部标题>',locked:true,selected:true},
    {key:'summary',current:'',incoming:'概要',selected:true},
    {key:'ratingRef',current:0,currentMeta:{source:'IMDb',total:0},incoming:9,incomingMeta:{source:'TMDB',total:15}},
    {key:'creators',current:[],incoming:[{role:'作者',name:'甲'}]},
    {key:'infobox',current:[],incoming:[{key:'平台',value:'主机'}]}
  ]})`);
  assert.match(html, /data-rf-field="summary" checked/);
  assert.doesNotMatch(html, /data-rf-field="(?:title|ratingRef)" checked|<外部标题>/);
  assert.match(html, /手动保护/);
  for (const value of ['&lt;外部标题&gt;','0 / 10 · IMDb · 0 人','9 / 10 · TMDB · 15 人','作者：甲','平台：主机']) assert.ok(html.includes(value));
  assert.equal(a.run(`ArchiveV2.immersive.fieldSource({source:{name:'tmdb'}}, 'cover')`), '来源未记录');
  assert.equal(a.run(`ArchiveV2.immersive.fieldSource({provenance:{v:1,fields:{title:{via:'manual',locked:true}}}}, 'title')`), '手动 · 已保护');
  assert.match(a.run(`ArchiveV2.immersive.fieldSource({provenance:{v:1,refs:{r1:{provider:'cinemeta'}},fields:{ratingRef:{ref:'r1',via:'api',origin:'IMDb'}}}}, 'ratingRef')`), /cinemeta · API · 评分方：IMDb/);
});

test('已有草稿不被回填覆盖；预览失效不自动重试，关闭后不提交旧预览', async () => {
  const calls = [];
  const a = app(async url => { calls.push(url); return response({ok:false,error:'预览过期'}); });
  a.run(`modalIsOpen=()=>true; toast=()=>{}; S.add=createWorkDraft({mode:'edit',editId:'a',formDirty:true,draft:{title:'手写'}})`);
  await a.run(`applyRefill(S.add, {title:'候选'})`);
  assert.deepEqual(calls, []);
  await a.run(`S.add.formDirty=false; const previous = S.add; const p=S.add.refillPreview={previewId:'draft',baseRevision:'r'};
    saveRefill(S.add,p,['summary'])`);
  assert.equal(a.elements.get('#rfError').textContent, '预览过期');
  assert.equal(a.run('S.add.draft.title'), '手写');
  await a.run(`S.add=createWorkDraft({mode:'edit',editId:'b'}); saveRefill(previous,p,['summary'])`);
  assert.deepEqual(calls, ['/api/works/a/refill']);
});

test('浮层焦点包括折叠标题，排除隐藏、禁用和负序号控件；取消确认返回父层', async () => {
  const a = app();
  const active = () => a.run('document.activeElement');
  const root = a.el('#settingsModal .modal-box');
  const nodes = ['button', 'summary', 'hidden', 'inert', 'disabled', 'negative', 'folded', 'invisible'].map(id =>
    Object.assign(a.el('#' + id), { id, tabIndex:id === 'negative' ? -1 : 0,
      matches:sel => sel === ':disabled' && id === 'disabled',
      closest:sel => ['hidden','inert'].includes(id) && sel.includes('[' + id + ']') ? root : null,
      getClientRects:() => id === 'folded' ? [] : [{}] }));
  nodes.at(-1).style.visibility = 'hidden';
  root.querySelectorAll = selector => nodes.filter(n => n.id !== 'summary' || selector.includes('summary'));
  root.contains = node => nodes.includes(node);
  const timers = [];
  a.run('setTimeout = fn => window.schedule(fn); el("#menuBtn").focus(); rememberOverlayFocus(); setModalState("#settingsModal", true)');
  a.run('window').schedule = callback => timers.push(callback);
  assert.deepEqual(Array.from(a.run('overlayFocusItems(activeOverlayRoot())'), node => node.id), ['button','summary']);
  const answer = a.run('document.activeElement=document.body; confirmDialog({message:"放弃更改？"})');
  assert.equal(a.run('overlayFocusStack.length'), 2);
  a.el('#confirmCancel').onclick();
  assert.equal(await answer, false);
  assert.equal(active(), nodes[0]);
  timers.forEach(fn => fn());
  assert.equal(active(), nodes[0], '确认框已关闭，迟到的焦点回调不得抢焦点');
  a.run('restoreOverlayFocus()');
  assert.equal(active(), a.el('#menuBtn'));
});

const settingsTab = (a, key) => a.el(`[data-settings-tab="${key}"]`);
const settingsPanel = (a, key) => a.el(`[data-settings-panel="${key}"]`);
const flushUI = () => new Promise(setImmediate);

function prepareSettingsControls(a) {
  for (const key of ['appearance','network','backup','media','about','danger']) {
    settingsTab(a,key).dataset = {settingsTab:key};
    settingsPanel(a,key).dataset = {settingsPanel:key};
  }
  for (const id of ['settingsBody','settingsModal','settingsNotice','saveSettings']) a.el('#'+id).dataset = {};
}

function openSettingsFixture(a) {
  prepareSettingsControls(a);
  a.run(`toast = applyAppearance = refreshViews = () => {};
    S.settings = {proxy:'auto', backup_keep:30, work_detail_layout:'card',
      immersive_background_order:'ordered', immersive_background_interval:12};
    bindSettings(); el('#menuBtn').focus()`);
  const controls = {setProxy:'auto', setKeep:'30', setWorkDetailLayout:'card', setBackgroundOrder:'ordered', setBackgroundInterval:'12'};
  for (const [key, value] of Object.entries(controls)) a.el('#'+key).value = value;
  a.el('#menuBtn').onclick();
}

test('设置只显示当前面板，键盘可切换，代理、备份、更新和来源按需读取', async () => {
  const calls = [];
  const a = app(async url => { calls.push(url); return response({ok:true, backups:[], providers:[]}); });
  openSettingsFixture(a);
  const markup = a.el('#settingsBody').innerHTML;
  const panels = ['appearance', 'network', 'backup', 'media', 'about', 'danger'];
  const expectPanel = key => {
    for (const value of panels) {
      assert.ok(markup.includes(`data-settings-tab="${value}"`));
      assert.ok(markup.includes(`data-settings-panel="${value}"`));
      assert.equal(settingsTab(a,value).getAttribute('aria-selected'), String(key === value));
      assert.equal(settingsTab(a,value).tabIndex, key === value ? 0 : -1);
      assert.equal(settingsPanel(a,value).hidden, key !== value);
    }
    assert.equal(a.el('#saveSettings').hidden, ['media','about','danger'].includes(key));
  };
  expectPanel('appearance');
  assert.match(markup, /data-settings-panel="danger"[^>]*>(?:(?!<\/section>)[\s\S])*id="wipeAll"/);
  const move = (from, key, to) => {
    let prevented = false;
    settingsTab(a,from).onkeydown({key, preventDefault(){ prevented = true; }});
    assert.ok(prevented);
    expectPanel(to);
    assert.equal(a.run('document.activeElement'), settingsTab(a,to));
  };
  move('appearance', 'End', 'danger');
  move('danger', 'Home', 'appearance');
  move('appearance', 'ArrowRight', 'network');
  await flushUI();
  assert.deepEqual(calls, []);
  await a.el('#checkProxy').onclick();
  assert.deepEqual(calls, ['/api/proxy/check']);
  for (const key of ['backup', 'media', 'backup', 'about', 'appearance', 'about']) {
    settingsTab(a,key).onclick();
    expectPanel(key);
  }
  await flushUI();
  assert.deepEqual(calls, ['/api/proxy/check', '/api/backups', '/api/upscale/status', '/api/upscale/catalog', '/api/update/status']);
  settingsTab(a,'network').onclick();
  a.el('#sourcePanel').open = true;
  a.el('#sourcePanel').ontoggle();
  await flushUI();
  assert.deepEqual(calls.slice(5).sort(), ['/api/sources/config', '/api/sources/health']);
});

test('分区保留常规草稿，双击只提交变化字段，保存不丢独立配置和粘贴内容', async () => {
  const writes = [];
  const a = app(async (url, options) => {
    if (url === '/api/settings') writes.push(JSON.parse(options.body));
    return response(url === '/api/bootstrap' ? snapshot(8) : {ok:true, backups:[], providers:[],
      tmdb:{enabled:true, globalSearch:false, apiHost:'api.themoviedb.org', credentialSource:'none'}});
  });
  openSettingsFixture(a);
  const change = (id, value) => {
    const target = a.el('#' + id);
    target.value = value;
    target.oninput?.({target});
    target.onchange?.({target});
    a.el('#settingsBody').oninput({target});
  };
  change('setBackgroundInterval', '18');
  settingsTab(a, 'backup').onclick();
  change('setKeep','45');
  change('recPaste','尚未导入的旧记录');
  settingsTab(a, 'network').onclick();
  change('setProxy', 'direct');
  a.el('#sourcePanel').open = true;
  a.el('#sourcePanel').ontoggle();
  await flushUI();
  change('tmdbToken', '仅本次模拟输入');
  a.el('#tmdbOptions').oninput();
  settingsTab(a, 'appearance').onclick();
  assert.equal(a.el('#setBackgroundInterval').value, '18');
  assert.equal(a.el('#setKeep').value, '45');
  assert.equal(a.el('#setProxy').value, 'direct');
  for (const key of ['appearance', 'backup', 'network']) assert.equal(settingsTab(a,key).dataset.dirty, 'true');
  const button = a.el('#saveSettings');
  assert.equal(button.disabled, false);
  await Promise.all([button.onclick(), button.onclick()]);
  assert.deepEqual(writes, [{proxy:'direct', backup_keep:45, immersive_background_interval:18}]);
  assert.ok(a.run('modalIsOpen("#settingsModal")'));
  assert.equal(a.el('#recPaste').value, '尚未导入的旧记录');
  assert.equal(a.el('#tmdbToken').value, '仅本次模拟输入');
  const closing = a.el('#settingsClose').onclick();
  assert.ok(a.run('modalIsOpen("#confirmModal")'));
  a.el('#confirmCancel').onclick();
  await closing;
  assert.ok(a.run('modalIsOpen("#settingsModal")'));
  assert.equal(a.el('#recPaste').value, '尚未导入的旧记录');
  const confirmed = a.el('#settingsClose2').onclick();
  a.el('#confirmOk').onclick();
  await confirmed;
  assert.equal(a.run('modalIsOpen("#settingsModal")'), false);
  assert.equal(a.el('#tmdbToken').value, '');
  assert.equal(writes.length, 1);
});

test('其他分区输入无效时返回对应页并聚焦，不提交；明确拒写后可重试', async () => {
  const writes = [];
  const a = app(async (url, options) => {
    if (url === '/api/settings') {
      writes.push(JSON.parse(options.body));
      return response(writes.length === 1 ? {ok:false,error:'模拟保存失败'} : {ok:true});
    }
    return response(url === '/api/bootstrap' ? snapshot(8) : {ok:true,backups:[]});
  });
  openSettingsFixture(a);
  settingsTab(a,'backup').onclick();
  const keep = a.el('#setKeep');
  keep.value = '0';
  keep.checkValidity = () => Number(keep.value) >= 5;
  let invalid = 0;
  keep.reportValidity = () => { invalid++; };
  a.el('#settingsBody').oninput({target:keep});
  settingsTab(a,'appearance').onclick();
  await a.el('#saveSettings').onclick();
  assert.equal(invalid, 1);
  assert.equal(settingsPanel(a,'backup').hidden, false);
  assert.equal(a.run('document.activeElement'), keep);
  assert.deepEqual(writes, []);
  keep.value = '40';
  a.el('#settingsBody').oninput({target:keep});
  await a.el('#saveSettings').onclick();
  assert.match(a.el('#settingsNotice').textContent, /模拟保存失败/);
  assert.equal(keep.value, '40');
  assert.equal(a.el('#saveSettings').disabled, false);
  await a.el('#saveSettings').onclick();
  assert.deepEqual(writes, [{backup_keep:40}, {backup_keep:40}]);
  assert.equal(a.run('modalIsOpen("#settingsModal")'), false);
});

test('设置提交期间关闭再打开，旧响应不得关闭新草稿或重置新控件', async () => {
  const writes = [];
  let finish;
  const a = app(async (url, options) => {
    if (url === '/api/settings') {
      writes.push(JSON.parse(options.body));
      return new Promise(resolve => { finish = resolve; });
    }
    return response({...snapshot(8), settings:{proxy:'direct'}});
  });
  openSettingsFixture(a);
  settingsTab(a,'network').onclick();
  const old = a.el('#setProxy');
  old.value = 'direct';
  a.el('#settingsBody').oninput({target:old});
  const saving = a.el('#saveSettings').onclick();
  await flushUI();
  assert.deepEqual(writes, [{proxy:'direct'}]);
  await a.el('#settingsClose').onclick();
  assert.equal(a.run('modalIsOpen("#settingsModal")'), false);
  // 新内容替换旧节点，页脚仍是原来的保存按钮。
  old.isConnected = false;
  a.elements.delete('#setProxy');
  openSettingsFixture(a);
  const input = a.el('#setKeep');
  input.value = '46';
  a.el('#settingsBody').oninput({target:input});
  finish(response({ok:true, settings:{proxy:'direct'}}));
  await saving;
  assert.ok(a.run('modalIsOpen("#settingsModal")'));
  assert.equal(a.el('#setKeep').value, '46');
  assert.equal(a.el('#saveSettings').disabled, false);
  assert.equal(writes.length, 1);
});

async function tmdbPanel(reply, overrides = {}) {
  const config = {enabled:true, globalSearch:true, apiHost:'api.themoviedb.org', configured:true,
    credentialSource:'session', available:true, ...overrides};
  const calls = [];
  const a = app(async (url, options) => {
    if (url === '/api/sources/config') return response({ok:true, tmdb:config});
    if (url === '/api/sources/health') return response({ok:true, providers:[]});
    if (url === '/api/update/status') return response({ok:true});
    calls.push([url, JSON.parse(options.body)]);
    const result = reply(url, config);
    return {ok:result.ok, json:async () => result};
  });
  prepareSettingsControls(a);
  a.run(`modalIsOpen=()=>true; focusAfterRender=applyAppearance=backupManager.bindSettings=()=>{};
    S.settings.proxy='direct'; openSettings();
    el('[data-settings-tab="network"]').onclick();
    Object.assign(el('#sourcePanel'),{isConnected:true,open:true}); el('#sourcePanel').ontoggle()`);
  await new Promise(resolve => setImmediate(resolve));
  return {get:id => a.elements.get('#'+id), calls};
}

test('TMDB 测试显示实际连接方式和超时建议，不把超时误作凭据错误', async () => {
  const replies = [
    {ok:false, code:'timeout', route:'system', error:'响应超时'},
    {ok:false, code:'proxy_timeout', route:'manual', error:'响应超时'},
    {ok:true, route:'direct'},
  ];
  const {get, calls} = await tmdbPanel((_, tmdb) => ({tmdb, ...replies.shift()}));
  assert.equal(calls.length, 0);
  assert.equal(get('tmdbCredential').textContent, '本次会话已配置');
  assert.equal(get('tmdbTest').disabled, false);
  for (const [route, expected] of [['系统代理', /超时.*网络/], ['应用内代理', /代理.*超时/], ['直接连接', /^连接成功。$/]]) {
    await get('tmdbTest').onclick();
    assert.match(get('tmdbStatus').textContent, expected);
    assert.doesNotMatch(get('tmdbStatus').textContent, /令牌|认证失败/);
    assert.ok(get('tmdbRoute').textContent.includes(route));
    assert.equal(get('tmdbTest').disabled, false);
    assert.equal(get('tmdbOptions').disabled, false);
    assert.deepEqual(calls.at(-1), ['/api/sources/tmdb/test', {}]);
  }
  assert.match(get('settingsBody').innerHTML, /系统代理.*优先/);
  assert.match(get('settingsBody').innerHTML, /底部.*保存设置/);
});

test('TMDB 配置只显示安全诊断，主机、令牌和环境变量状态保持独立', async () => {
  const secret = 'synthetic-private-token';
  let code = 'config_storage';
  const {get} = await tmdbPanel(() => ({ok:false, code, route:secret, error:secret}));
  const panelText = () => ['tmdbRoute','tmdbStatus','tmdbCredential'].map(id => get(id).textContent).join(' ');
  for (const [kind, expected] of [['config_storage',/配置目录/], ['config_token',/只读令牌/], ['other',/未保存/]]) {
    code = kind;
    get('tmdbToken').value = secret;
    get('tmdbOptions').oninput();
    assert.equal(get('tmdbTest').disabled, true);
    await get('tmdbSave').onclick();
    assert.equal(get('tmdbToken').value, '');
    assert.match(get('tmdbStatus').textContent, expected);
    assert.ok(!panelText().includes(secret));
  }
  for (const [kind, expected] of [['dns', /DNS/], ['tls', /TLS/], ['proxy', /代理/], ['auth', /只读令牌/]]) {
    code = kind;
    await get('tmdbTest').onclick();
    assert.match(get('tmdbStatus').textContent, expected);
    assert.ok(!panelText().includes(secret));
  }
  const env = await tmdbPanel(() => ({ok:false, code:'auth', route:'system'}), {credentialSource:'environment'});
  assert.ok(env.get('tmdbClear').disabled && env.get('tmdbToken').disabled);
  await env.get('tmdbTest').onclick();
  assert.match(env.get('tmdbStatus').textContent, /环境.*重启/);
  const blocked = await tmdbPanel(() => {}, {apiHost:'api.tmdb.org', available:false});
  assert.ok(blocked.get('tmdbTest').disabled);
  assert.match(blocked.get('tmdbHostNote').textContent, /未核实.*api\.themoviedb\.org/);
});

test('TMDB API 候选先确认身份，提交只带预览标识，不降级为普通写入', async () => {
  const calls = [];
  const a = app(async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    if (url === '/api/tmdb/preview') return response({ok:true,draft:{title:'同名剧集',source:{name:'tmdb',type:'tv',id:'101'}}});
    return response({ok:false,error:'已过期'});
  });
  a.run(`modalIsOpen=()=>true; renderAdd=toast=()=>{}; el('#tmdbPreview').querySelector=()=>null;
    el('#tmdbSearchLink').removeAttribute=()=>{};
    S.add=createWorkDraft({category:'movie',step:2,items:[{draft:{source:{name:'tmdb'},apiPreviewId:'api-1'}}]})`);
  await a.run('pickItem(0)');
  assert.deepEqual(calls, [['/api/tmdb/preview',{apiPreviewId:'api-1',targetId:null}]]);
  assert.match(a.elements.get('#tmdbPreview').innerHTML, /电视剧/);
  await a.run(`el('#tmdbUse').onclick(); sourceImport.saveTmdbCreate(S.add,S.add.draft,null)`);
  assert.equal(calls.length,2);
  assert.equal(calls[1][0],'/api/tmdb/import');
  assert.equal(calls[1][1].apiPreviewId,'api-1');
  assert.equal(calls[1][1].mode,'merge');
  assert.equal(Object.hasOwn(calls[1][1],'json'),false);
});

test('优书回填保留手动清空项，保存附原始元数据而非个人记录或后续手改', async () => {
  let payload;
  const a = app(async (url, options) => {
    if (url === '/api/youshu/preview') return response({ok:true,draft:{title:'原候选',summary:'候选简介',
      source:{name:'youshu',id:'123'},ratingRef:8.3,ratingMeta:{source:'优书网',total:4},
      userFields:[{key:'私人',value:'内容'}],experiences:[{content:'记录'}],rating:4,bgm:{title:'音乐'}}});
    payload = JSON.parse(options.body);
    return response({ok:false,error:'测试不落盘'});
  });
  a.run(`modalIsOpen=()=>true; toast=renderAdd=()=>{};
    S.add=createWorkDraft({mode:'edit',category:'novel',editId:'w',draft:{title:'在库',summary:'',
      provenance:{v:1,fields:{summary:{via:'manual',locked:true}}}}});
    ArchiveV2.backgroundEditor={read:()=>[]}; ArchiveV2.bgmEditor={read:async()=>null};
    for (const key of ['#fCreators','#fOriginal','#fYear','#fTags','#fSummary','#coverUrlInput']) el(key).value=''`);
  await a.run(`sourceImport.importJsonInput(JSON.stringify({source:{name:'youshu'}}), {refill:true})`);
  a.run(`el('#youshuMerge').onclick()`);
  assert.equal(a.run('S.add.draft.summary'), '');
  assert.equal(payload, undefined);
  await a.run(`el('#fTitle').value='手动改名'; saveWork()`);
  assert.equal(payload.title, '手动改名');
  assert.deepEqual(payload.originalDraft,{title:'原候选',summary:'候选简介',source:{name:'youshu',id:'123'},
    ratingRef:8.3,ratingMeta:{source:'优书网',total:4}});
});

test('a pending save blocks double submission and a failed save can be retried', async () => {
  let attempts = 0;
  const a = app(async () => { attempts++; return response({ok:false, error:'retry'}); });
  a.run(`modalIsOpen=()=>true; toast=()=>{}; S.add={mode:'edit',editId:'w',draft:{}};
    for (const key of ['#fTitle','#fCreators','#fOriginal','#fYear','#fTags','#fSummary','#coverUrlInput']) el(key).value='';
    el('#fTitle').value='work';
    ArchiveV2.backgroundEditor={read:()=>[]}; ArchiveV2.bgmEditor={read:async()=>null}`);
  await a.run('Promise.all([saveWork(), saveWork()])');
  assert.equal(attempts, 1);
  assert.equal(a.run('el("#addFoot").inert'), false);
  await a.run('saveWork()');
  assert.equal(attempts, 2);
});

test('successful writes refresh works and authoritative series, previews do not', async () => {
  const calls = [];
  const a = app(async (url) => {
    calls.push(url);
    return response(url === '/api/bootstrap' ? snapshot(9) : { ok: true, work: { id: 'w', rating: 9 } });
  });
  a.run('renderWall=()=>{}');
  await a.run('api("/api/works/w/rating", {method:"POST",body:{score:9}})');
  assert.equal(a.run('S.series[0].avgRating'), 9);
  assert.equal(a.run('S.works[0].rating'), 9);
  await a.run('api("/api/tmdb/preview", {method:"POST",body:{}})');
  assert.deepEqual(calls, ['/api/works/w/rating', '/api/bootstrap', '/api/tmdb/preview']);
});

test('write requests and snapshots are serialized; later state wins', async () => {
  const calls = [];
  let score = 0;
  const a = app(async (url, opts) => {
    calls.push(url);
    if (url !== '/api/bootstrap') score = JSON.parse(opts.body).score;
    await new Promise(resolve => setTimeout(resolve, 5));
    return response(url === '/api/bootstrap' ? snapshot(score) : { ok: true });
  });
  a.run('renderWall=()=>{}');
  await a.run('Promise.all([api("/api/works/w/rating",{method:"POST",body:{score:4}}),api("/api/works/w/rating",{method:"POST",body:{score:8}})])');
  assert.deepEqual(calls, ['/api/works/w/rating', '/api/bootstrap', '/api/works/w/rating', '/api/bootstrap']);
  assert.equal(a.run('S.series[0].avgRating'), 8);
});

test('saved mutation stays successful when refresh fails; retry updates both collections', async () => {
  let unavailable = true;
  let writes = 0;
  const a = app(async url => {
    if (url === '/api/bootstrap') {
      if (unavailable) throw Error('offline');
      return response(snapshot(7));
    }
    writes++;
    return response({ ok: true, work: { id: 'w', rating: 7 } });
  });
  a.run('renderWall=()=>{}');
  const result = await a.run('api("/api/works/w",{method:"PATCH",body:{title:"作品"}})');
  assert.equal(result.ok, true);
  assert.equal(a.run('S.syncPending'), true);
  assert.equal(a.elements.get('#syncNotice').hidden, false);
  unavailable = false;
  assert.equal(await a.run('reloadAll()'), true);
  assert.equal(writes, 1);
  assert.equal(a.run('S.syncPending'), false);
  assert.equal(a.run('S.series[0].avgRating'), 7);
});

test('跨窗口更名后同步失败，再次写入仍整库同步并重建系列搜索索引', async () => {
  const calls = [];
  let reads = 0;
  const a = app(async url => {
    calls.push(url);
    if (url === '/api/bootstrap') {
      if (++reads === 1) throw Error('offline');
      return response({revision:'synced', undoAvailable:true,
        works:[{id:'w', title:'甲', rating:9, seriesLinks:[{id:'s'}]}, {id:'another', title:'乙'}],
        series:[{id:'s', name:'最终名称', members:[{id:'w'}]}]});
    }
    if (url === '/api/series/s') {
      return response({ok:true, baseRevision:'elsewhere', revision:'renamed',
        series:{id:'s', name:'临时名称', members:[{id:'w'}]}});
    }
    return response({ok:true, baseRevision:'local', revision:'rated',
      work:{id:'w', title:'甲', rating:9, seriesLinks:[{id:'s'}]}, relatedSeries:[]});
  });
  a.run("refreshViews=()=>{}; S.revision='local'; S.works=[{id:'w',title:'甲',seriesLinks:[{id:'s'}]}];" +
        "S.series=[{id:'s',name:'旧名称',members:[{id:'w'}]}]");
  assert.equal(a.run("matchingWorks('旧名称','full').length"), 1);
  await a.run("api('/api/series/s',{method:'PATCH',body:{name:'临时名称'}})");
  assert.equal(a.run('S.syncPending'), true);
  assert.equal(a.run("matchingWorks('旧名称','full').length"), 0);
  assert.equal(a.run("matchingWorks('临时名称','full').length"), 1);
  await a.run("api('/api/works/w/rating',{method:'POST',body:{score:9}})");
  assert.deepEqual(calls, ['/api/series/s', '/api/bootstrap', '/api/works/w/rating', '/api/bootstrap']);
  assert.equal(a.run('S.syncPending'), false);
  assert.equal(a.run('S.revision'), 'synced');
  assert.equal(a.run("findWork('another').title"), '乙');
  assert.equal(a.run("matchingWorks('临时名称','full').length"), 0);
  assert.equal(a.run("matchingWorks('最终名称','full')[0].id"), 'w');
});

test('设置页重开和整库同步后，过期请求不能覆盖新快照', async () => {
  const responses = [];
  const a = app(() => new Promise(resolve => responses.push(resolve)));
  const list = '#settingsModal.show #backupList';
  const older = a.run('backupManager.loadBackups()');
  a.elements.delete(list);
  const newer = a.run('backupManager.loadBackups()');
  responses[1](response({ok:true, backups:[{kind:'write', name:'new.json', size:12}]}));
  await newer;
  responses[0](response({ok:true, backups:[]}));
  await older;
  assert.equal(a.run('S.backups[0].name'), 'new.json');
  assert.match(a.elements.get(list).innerHTML, /new.json/);
  const late = a.run('backupManager.loadBackups()');
  a.run('backupManager.syncBackups([{kind:"write",name:"after.json",size:34}])');
  responses[2](response({ok:true, backups:[]}));
  await late;
  assert.equal(a.run('S.backups[0].name'), 'after.json');
  assert.match(a.elements.get(list).innerHTML, /after.json/);
});

test('恢复预览迟到时不覆盖新窗口、其他分区或已有确认；正常和损坏档案仍可确认', async () => {
  for (const action of ['reopen','leave','back','confirm','normal','corrupt']) {
    const a = app();
    const calls = [], prompts = [];
    const button = a.el('#restoreSample');
    const backups = [{name:'sample.json',kind:'write',size:12}];
    const panel = settingsPanel(a,'backup');
    panel.hidden = action === 'corrupt';
    panel.dataset = {};
    let finish;
    const manager = a.run('ArchiveV2.backupManager.create')({
      api: (url, options) => { calls.push([url,options.body.name]); return new Promise(resolve => { finish = resolve; }); },
      el:a.el, elAll:() => [button], esc:String, toast(){}, getBackups:() => backups, setBackups(){},
      confirmDialog:async ({title}) => { prompts.push(title); return false; },
    });
    button.setAttribute(action === 'corrupt' ? 'data-crestore' : 'data-restore', 'sample.json');
    if (action === 'corrupt') manager.showCorrupt({backups});
    else { manager.bindSettings(); manager.syncBackups(backups); }
    const pending = button.onclick();
    if (action === 'reopen') { button.isConnected = false; a.elements.delete('#settingsModal.show #backupList'); }
    if (action === 'leave') panel.hidden = true;
    if (action === 'back') a.el('.settings-nav').onkeydown({key:'ArrowLeft'});
    if (action === 'confirm') a.el('#confirmModal').classList.add('show');
    finish({ok:true,current:{works:1,series:1},stats:{works:2,series:1}});
    await pending;
    assert.deepEqual(prompts, ['normal','corrupt'].includes(action) ? ['恢复备份'] : [], action);
    assert.deepEqual(calls, [['/api/backups/preview','sample.json']]);
    assert.equal(button.disabled, false);
  }
});

test('快照清单读取失败时保留历史列表，重试成功后显示最新结果', async () => {
  let fails = true;
  const a = app(async () => response(fails ? {ok:false} : {ok:true, backups:[]}));
  a.run('S.backups=[{kind:"daily",name:"daily.json",size:42}]');
  await a.run('backupManager.loadBackups()');
  const box = a.elements.get('#settingsModal.show #backupList');
  const error = a.elements.get('#backupError');
  assert.equal(a.run('S.backups[0].name'), 'daily.json');
  assert.match(box.innerHTML, /daily.json/);
  assert.equal(error.hidden, false);
  fails = false;
  await a.run('backupManager.loadBackups()');
  assert.equal(a.run('S.backups.length'), 0);
  assert.match(box.innerHTML, /还没有自动快照/);
  assert.equal(error.hidden, true);
});

test('恢复已提交但刷新失败时，系列数量不会进入系列索引，重试只读档案', async () => {
  const calls = [];
  let fails = true;
  const a = app(async path => {
    calls.push(path);
    if (path === '/api/backups/restore') return response({ok:true, count:1, series:2});
    return response(fails ? {ok:false} : snapshot(6));
  });
  a.run('refreshViews=()=>{}; S.series=[{id:"old",name:"旧系列"}]; S.undoAvailable=true');
  const result = await a.run('api("/api/backups/restore",{method:"POST",body:{confirm:"恢复"}})');
  assert.equal(result.ok, true);
  assert.equal(a.run('S.syncPending'), true);
  assert.equal(a.run('S.undoAvailable'), false);
  assert.deepEqual(Array.from(a.run('S.series'), item => item.id), ['old']);
  fails = false;
  assert.equal(await a.run('reloadAll()'), true);
  assert.equal(a.run('seriesById("s").avgRating'), 6);
  assert.deepEqual(calls, ['/api/backups/restore', '/api/bootstrap', '/api/bootstrap']);
});

test('failed mutation does not refresh and does not poison the queue', async () => {
  let count = 0;
  const a = app(async url => {
    if (url === '/api/bootstrap') return response(snapshot(6));
    count++;
    return response(count === 1 ? { ok: false, error: 'rejected' } : { ok: true });
  });
  a.run('renderWall=()=>{}');
  assert.equal((await a.run('api("/api/works",{method:"POST",body:{}})')).ok, false);
  assert.equal((await a.run('api("/api/works",{method:"POST",body:{}})')).ok, true);
  assert.equal(a.run('S.works[0].rating'), 6);
});

test('malformed snapshot preserves the previous complete state', async () => {
  const a = app(async () => response({ works: [], ok: true }));
  a.run('S.works=[{id:"old"}];S.series=[{id:"old-series"}];S.syncPending=true');
  assert.equal(await a.run('reloadAll()'), false);
  assert.equal(a.run('S.works[0].id'), 'old');
  assert.equal(a.run('S.series[0].id'), 'old-series');
});

test('the library defaults to flat works and empty series remain accessible in the series view', () => {
  const a = app(async () => response({}));
  a.run('S.series=[{id:"empty",name:"空系列",memberCount:0,members:[],catMix:[],baseStatus:"not_started",baseStatusLabel:"未开始"}];renderWall()');
  assert.doesNotMatch(a.elements.get('#wall').innerHTML, /data-sid="empty"/);
  a.run('ArchiveV2.collection.render("series")');
  assert.match(a.elements.get('#seriesCollection').innerHTML, /data-collection-series="empty"/);
});

test('work entries on both home and archive open immersive browsing', () => {
  const a = app(async () => response({}));
  a.run('S.works=[{id:"w",title:"作品",category:"book"}];let opened=[];ensureImmersive=()=>{immersiveView={isOpen:()=>false,open:(ids,id,surface,source)=>opened.push(`immersive:${id}:${surface}:${source}`)}}');
  a.run('S.view="home";openCurrentWork("w")');
  a.run('S.view="archive";openCurrentWork("w")');
  assert.deepEqual(Array.from(a.run('opened')), ['immersive:w:fullscreen:正在进行','immersive:w:fullscreen:全部作品']);
});

test('fullscreen browse entities follow folded-series and flat-work wall order', () => {
  const a = app(async () => response({}));
  a.run('S.works=[{id:"a",title:"成员一",category:"book",primarySeriesId:"s"},{id:"b",title:"独立作品",category:"book"},{id:"c",title:"成员二",category:"book",primarySeriesId:"s"}];S.series=[{id:"s",name:"系列",memberCount:2,members:[{id:"a"},{id:"c"}]}];S.filters={cat:"all",status:"all",time:"all",q:"",group:"series"};let opened=[];ensureImmersive=()=>{immersiveView={open:(ids,id,surface,source,entities)=>opened.push({kind:"works",ids:Array.from(ids),id,surface,entities:Array.from(entities)}),openSeries:(id,surface,matched,entities)=>opened.push({kind:"series",id,surface,entities:Array.from(entities)})}}');
  a.run('openImmersive(null,"fullscreen")');
  assert.equal(a.run('opened[0].kind'), 'series');
  assert.deepEqual(Array.from(a.run('opened[0].entities'), item => [item.type,item.id]), [['series','s'],['work','b']]);
  a.run('S.filters.group="flat";openImmersive(null,"fullscreen")');
  assert.equal(a.run('opened[1].kind'), 'works');
  assert.deepEqual(Array.from(a.run('opened[1].entities'), item => [item.type,item.id]), [['work','a'],['work','b'],['work','c']]);
});

test('opening a visible series card carries the same folded wall queue as browse current results', () => {
  const a = app(async () => response({}));
  a.run('S.works=[{id:"a",title:"成员",category:"book",primarySeriesId:"s",status:"active",createdAt:"2026-11-23"},{id:"b",title:"独立",category:"book",status:"active",createdAt:"2026-11-23"}];S.series=[{id:"s",name:"系列",memberCount:1,members:[{id:"a"}]}];ArchiveV2.core.exhibitionItems=()=>S.filters.group==="flat"?S.works.map(entity=>({type:"work",entity})): [{type:"series",entity:{id:"s"}},{type:"work",entity:{id:"b"}}];S.view="archive";S.filters={cat:"all",status:"all",time:"all",q:"",sort:"recent",group:"series"};visibleWorks=()=>S.works;let opened=[];ensureImmersive=()=>{immersiveView={openSeries:(id,surface,matched,entities)=>opened.push({id,surface,entities:Array.from(entities||[])})}}');
  a.run('openSeriesImmersive("s","fullscreen")');
  assert.equal(a.run('opened[0].id'), 's');
  assert.deepEqual(Array.from(a.run('opened[0].entities'), item => [item.type,item.id]), [['series','s'],['work','b']]);
  a.run('S.filters.group="flat";openSeriesImmersive("s","fullscreen")');
  assert.deepEqual(Array.from(a.run('opened[1].entities'), item => [item.type,item.id]), [['work','a'],['work','b']]);
});

test('all persisted entity mutation routes share the update entry', () => {
  const a = app(async () => response({}));
  for (const route of ['/api/works/w/refill','/api/series/s/members','/api/tmdb/import',
    '/api/import','/api/import-records','/api/undo','/api/backups/restore','/api/clear-data','/api/recover/new-start']) {
    assert.equal(a.run(`ArchiveV2.core.isMutation(${JSON.stringify(route)},"POST")`), true);
  }
  for (const route of ['/api/search','/api/search/all','/api/resolve','/api/tmdb/preview','/api/youshu/preview','/api/backups/preview']) {
    assert.equal(a.run(`ArchiveV2.core.isMutation(${JSON.stringify(route)},"POST")`), false);
  }
  assert.equal(a.run('ArchiveV2.core.isMutation("/api/series/s/members/w","PATCH")'), true);
});

test('external search dropdown triggers from local footer, keeps game category, and survives detached click targets', async () => {
  const dropListeners = {};
  const docListeners = {};
  const elements = new Map();
  const makeEl = sel => {
    if (!elements.has(sel)) {
      const listeners = sel === '#searchDropdown' ? dropListeners : {};
      elements.set(sel, {
        value: '', hidden: true, innerHTML: '', className: '', scrollTop: 0, dataset: {},
        style: { setProperty() {} },
        classList: { contains: () => false, toggle() {}, add() {}, remove() {} },
        setAttribute() {}, removeAttribute() {}, focus() {},
        addEventListener(ev, fn) { listeners[ev] = fn; },
        querySelector() { return makeEl(sel + '>*'); },
        querySelectorAll: () => [],
      });
    }
    return elements.get(sel);
  };
  const payload = {
    ok: true,
    items: [
      { category: 'anime', categoryLabel: '动漫', source: 'bangumi', sourceLabel: 'Bangumi', title: '测试番剧', year: '2025', ref: { id: 1 } },
    ],
    errors: [{ category: 'game', categoryLabel: '游戏', source: 'steam', sourceLabel: 'Steam', error: '响应超时' }],
  };
  const context = vm.createContext({
    fetch: async () => response(payload),
    AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    getComputedStyle: () => ({ gridTemplateColumns: '150px 150px' }),
    localStorage: { getItem: () => null },
    requestAnimationFrame: callback => callback(),
    window: { addEventListener() {}, matchMedia: () => ({ addEventListener() {} }) },
    document: {
      activeElement: { tagName: 'BODY' }, body: { classList: { contains: () => false } },
      querySelector: makeEl, querySelectorAll: () => [],
      addEventListener(ev, fn) { docListeners[ev] = fn; },
    },
  });
  loadApp(context);
  vm.runInContext('renderTabs=()=>{};renderStatusChips=()=>{};renderStats=()=>{};renderWall=()=>{};', context);
  vm.runInContext('S.filters.q="测试";bindGlobal();', context);

  // 1. Clicking [data-drop-ext] inside #searchDropdown re-renders drop synchronously (detaching target)
  const drop = elements.get('#searchDropdown');
  drop.hidden = false;
  let propStopped = false;
  dropListeners.click({
    stopPropagation() { propStopped = true; },
    target: { closest: sel => sel === '[data-drop-ext]' ? { dataset: { dropExt: '1' } } : null },
  });
  assert.equal(propStopped, true);
  // Wait for async fetch('/api/search/all') to resolve
  await new Promise(r => setTimeout(r, 10));
  assert.equal(drop.hidden, false);
  assert.match(drop.innerHTML, /data-ext-cat="game"/);
  assert.match(drop.innerHTML, /游戏 \(0\)/);

  // 2. Clicking [data-ext-cat="game"] filters cleanly and does NOT hide dropdown
  propStopped = false;
  dropListeners.click({
    stopPropagation() { propStopped = true; },
    target: { closest: sel => sel === '[data-ext-cat]' ? { dataset: { extCat: 'game' } } : null },
  });
  assert.equal(propStopped, true);
  assert.equal(drop.hidden, false);
  assert.match(drop.innerHTML, /「游戏」分类暂未搜到/);
  assert.match(drop.innerHTML, /Steam：响应超时/);

  // 3. Real click outside .search still closes the dropdown
  docListeners.click({ target: { closest: () => null }, composedPath: () => [] });
  assert.equal(drop.hidden, true);
});

test('mini audio dock syncs track metadata, play state, collapse toggle, and dispatch controls', () => {
  const elements = new Map();
  const makeChild = (key) => ({
    textContent: '', disabled: false, attributes: {}, dataset: {},
    setAttribute(k, v) { this.attributes[k] = v; },
  });
  const dockChildren = new Map();
  const dockQuery = sel => {
    if (!dockChildren.has(sel)) dockChildren.set(sel, makeChild(sel));
    return dockChildren.get(sel);
  };
  let dockClickHandler = null;
  const dockEl = {
    dataset: {},
    querySelector: dockQuery,
    addEventListener(ev, fn) { if (ev === 'click') dockClickHandler = fn; },
  };
  const launchEl = { dataset: {}, attributes: {}, title: '', setAttribute(k, v) { this.attributes[k] = v; } };
  elements.set('#audioMiniDock', dockEl);
  elements.set('#audioPlayerLaunch', launchEl);

  const makeEl = sel => {
    if (elements.has(sel)) return elements.get(sel);
    const mock = {
      hidden: true, innerHTML: '', className: '', dataset: {}, value: '', textContent: '', checked: false,
      style: { setProperty() {} },
      classList: { contains: () => false, toggle() {}, add() {}, remove() {} },
      setAttribute() {}, removeAttribute() {}, addEventListener() {}, focus() {},
      querySelector(sub) { return makeEl(`${sel} ${sub}`); },
      querySelectorAll: () => [],
    };
    elements.set(sel, mock);
    return mock;
  };
  const stored = new Map();
  const context = vm.createContext({
    fetch: async () => response({}),
    AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    getComputedStyle: () => ({ gridTemplateColumns: '150px 150px' }),
    localStorage: { getItem: k => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v) },
    requestAnimationFrame: callback => callback(),
    window: { addEventListener() {}, matchMedia: () => ({ addEventListener() {} }) },
    document: {
      activeElement: { tagName: 'BODY' },
      body: { classList: { contains: () => false } },
      querySelector: makeEl, querySelectorAll: () => [], addEventListener() {},
    },
  });
  loadApp(context);
  vm.runInContext('renderTabs=()=>{};renderStatusChips=()=>{};renderStats=()=>{};renderWall=()=>{};bindGlobal();', context);

  // Sync active playing track in global mode
  context.updateAudioPlayerUI({
    state: 'playing',
    mode: 'global',
    volume: 0.3,
    shuffle: false,
    queueCount: 3,
    target: { title: '星海之诗', artist: '歌手A', workTitle: '星海' },
    track: { title: '星海之诗', artist: '歌手A', workTitle: '星海' },
  });
  assert.equal(dockEl.dataset.playing, 'true');
  assert.equal(dockEl.dataset.hasTrack, 'true');
  assert.equal(dockEl.dataset.dockMode, 'pill');
  assert.equal(dockChildren.get('[data-dock-title]').textContent, '星海之诗');
  assert.equal(dockChildren.get('[data-dock-meta]').textContent, '全局 · 歌手A');
  assert.equal(dockChildren.get('[data-dock-action="previous"]').disabled, false);
  assert.equal(dockChildren.get('[data-dock-action="next"]').disabled, false);
  assert.equal(launchEl.dataset.playing, 'true');

  // Collapse button switches dock to orb and persists preference
  dockClickHandler({ target: { closest: () => ({ dataset: { dockAction: 'collapse' } }) } });
  assert.equal(stored.get('grdag_audio_dock_collapsed'), 'true');
  assert.equal(dockEl.dataset.dockMode, 'orb');

  // Re-expanding via launch orb restores pill when a track is present
  vm.runInContext('audioPlayer.snapshot = () => ({ track: { title: "星海之诗" }, state: "playing", mode: "global", volume: 0.3, queueCount: 3 });', context);
  launchEl.onclick();
  assert.equal(stored.get('grdag_audio_dock_collapsed'), 'false');
  assert.equal(dockEl.dataset.dockMode, 'pill');
});
