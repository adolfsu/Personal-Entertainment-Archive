const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');

function app(fetch) {
  const elements = new Map();
  const element = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      hidden: true, innerHTML: '', className: '', style: {setProperty() {}},
      classList: { contains: () => false, toggle() {}, add() {}, remove() {} },
      setAttribute() {}, addEventListener() {}, querySelectorAll: () => [],
    });
    return elements.get(selector);
  };
  const context = vm.createContext({
    fetch, AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    getComputedStyle: () => ({gridTemplateColumns:"150px 150px"}),
    localStorage: { getItem: () => null },
    requestAnimationFrame: callback => callback(),
    window: { addEventListener() {} },
    document: { querySelector: element, querySelectorAll: () => [], addEventListener() {} },
  });
  vm.runInContext(fs.readFileSync(path.join(root, 'web/presentation-core.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(root, 'web/exhibit-cards.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(root, 'web/immersive-audio.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(root, 'web/home-feed.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(root, 'web/collection.js'), 'utf8'), context);
  const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');
  vm.runInContext(source.replace(/applyAppearance\(false\);\s*boot\(\);\s*$/, ''), context);
  vm.runInContext('renderTabs=()=>{};renderStatusChips=()=>{};renderStats=()=>{};', context);
  return { run: code => vm.runInContext(code, context), elements };
}
const response = data => ({ ok: true, json: async () => data });
const snapshot = score => ({ works: [{ id: 'w', title: '作品', rating: score }],
  series: [{ id: 's', name: '系列', memberCount: 1, avgRating: score }], settings: {}, undoAvailable: true });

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
  for (const f of ['web/presentation-core.js','web/exhibit-cards.js','web/immersive-audio.js','web/home-feed.js','web/collection.js']) {
    vm.runInContext(fs.readFileSync(path.join(root, f), 'utf8'), context);
  }
  const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');
  vm.runInContext(source.replace(/applyAppearance\(false\);\s*boot\(\);\s*$/, ''), context);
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
  for (const f of ['web/presentation-core.js','web/exhibit-cards.js','web/immersive-audio.js','web/home-feed.js','web/collection.js']) {
    vm.runInContext(fs.readFileSync(path.join(root, f), 'utf8'), context);
  }
  const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8');
  vm.runInContext(source.replace(/applyAppearance\(false\);\s*boot\(\);\s*$/, ''), context);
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
