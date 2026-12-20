const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function load(files) {
  const ctx = vm.createContext({URL, setTimeout, clearTimeout});
  for (const file of files) vm.runInContext(fs.readFileSync(path.join(__dirname, '../web', file), 'utf8'), ctx);
  return ctx.ArchiveV2;
}

test('browse sessions keep order, navigate, and reconcile deleted works', () => {
  const {browse} = load(['browse-session.js']);
  const session = browse.create(['a', 'b', 'c'], 'b', 'fullscreen');
  assert.equal(session.page, 'work');
  assert.equal(session.surface, 'fullscreen');
  assert.equal(browse.adjacent(session, -1), 'a');
  assert.equal(browse.adjacent(session, 1), 'c');
  assert.equal(browse.reconcile(session, ['a', 'c']), true);
  assert.deepEqual(Array.from(session.ids), ['a', 'c']);
  assert.equal(session.currentId, 'c');
  assert.equal(browse.reconcile(session, []), false);
});

test('background loader prefers dedicated image, then local cover, then default', async () => {
  const {backgrounds} = load(['immersive-background.js']);
  const events = [];
  const images = [];
  const loader = backgrounds.createLoader({timeout: 50, imageFactory: () => {
    const image = {naturalWidth: 100, naturalHeight: 100, set src(value) { this.url = value; images.push(this); }, removeAttribute() {}};
    setTimeout(() => image.onload(), 0);
    return image;
  }});
  loader.load({immersiveBackgroundUrl: 'https://example.com/bg.jpg', coverUrl: '/covers/local.jpg'}, (image, kind) => events.push([image && image.url, kind]));
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(events, [[null, 'default'], ['https://example.com/bg.jpg', 'dedicated']]);
  assert.equal(images.length, 1);
});

test('immersive content escapes user fields and limits recent records', () => {
  const {immersive} = load(['immersive.js']);
  const html = immersive.workContent({title:'<作品>', summary:'<简介>', rating:8.5, status:'active', userFields:[{key:'进度',value:'2/10'}], experiences:[{id:'1',date:'2026',status:'active',content:'<记录>'}]}, {category:'书',status:'进行中',recordStatus:()=> '进行中'});
  assert.match(html, /&lt;作品&gt;/);
  assert.match(html, /&lt;简介&gt;/);
  assert.match(html, /&lt;记录&gt;/);
  assert.doesNotMatch(html, /<script/i);
});

test('complete immersive content includes archive fields, series links, and escapes values', () => {
  const {immersive} = load(['immersive.js']);
  const html = immersive.completeWorkContent({
    id:'work',title:'<作品>',originalTitle:'Original',category:'book',status:'active',year:2025,rating:8.5,
    summary:'<简介>',tags:['<标签>'],source:{label:'来源',url:'https://example.com/item'},
    infobox:[{key:'作者',value:'<作者>'}],userFields:[{key:'进度',value:'12章'}],
    experiences:[{id:'e',date:'2026-01-01',status:'active',content:'<记录>'},
                 {id:'f',date:'2026-01-01',status:'completed',content:'同日第二条'}],currentExperienceId:'f',
    ratingRef:7.5,ratingMeta:{votes:29},
    ratingHistory:[{date:'2021-02-03',score:6,reason:'导入初评'},{at:'2026-01-01T12:00:00',score:8.5,reason:'<原因>'}],
  },{category:'出版书',status:'在读',recordStatus:()=> '在读'},[{id:'s',name:'系列',role:'正传'}]);
  for(const value of ['&lt;作品&gt;','&lt;简介&gt;','&lt;标签&gt;','&lt;作者&gt;','&lt;记录&gt;','&lt;原因&gt;','系列','来源']) assert.match(html,new RegExp(value));
  assert.match(html,/data-im-series="s"/);
  assert.match(html,/7\.5 · 29 人/);
  assert.match(html,/当前状态.*同日第二条.*&lt;记录&gt;/s);
  assert.match(html,/<time>2026-01-01 12:00<\/time>.*<time>2021-02-03<\/time>/s);
  assert.doesNotMatch(html,/<script/i);
});

function backgroundHarness() {
  const {backgrounds} = load(['immersive-background.js']);
  const images = [], displayed = [], timers = new Map();
  let timerId = 0;
  const loader = backgrounds.createLoader({
    imageFactory: () => { const img = {naturalWidth: 100, naturalHeight: 60, removeAttribute() { this.cancelled = true; }}; images.push(img); return img; },
    schedule: (callback, ms) => { timers.set(++timerId, {callback, ms}); return timerId; },
    unschedule: id => timers.delete(id),
  });
  return {loader, images, displayed, timers,
    display: (img, kind) => displayed.push([img?.src || null, kind]),
    tick: ms => { const [id, timer] = [...timers].find(([,item]) => item.ms === ms) || []; assert.ok(timer, `missing ${ms}ms timer`); timers.delete(id); timer.callback(); },
  };
}

test('local slideshow decodes one image ahead, waits for the interval and cancels stale decoding', async () => {
  const h = backgroundHarness(), urls = ['/covers/a.png', '/covers/b.png', '/covers/c.png'];
  h.loader.load({immersiveBackgroundUrls:urls}, h.display, {immersive_background_interval:3});
  h.images[0].onload();
  assert.equal(h.images.length, 1);
  h.tick(2200);
  const next = h.images[1];
  next.decode = () => Promise.resolve();
  next.onload();
  await Promise.resolve();
  assert.equal(h.displayed.at(-1)[0], urls[0]);
  assert.equal(h.images.length, 2);
  h.tick(800);
  assert.equal(h.displayed.at(-1)[0], urls[1]);
  h.tick(2200);
  const slow = h.images[2];
  let finish;
  slow.decode = () => new Promise(resolve => { finish = resolve; });
  slow.onload();
  h.tick(800);
  h.loader.cancel();
  finish();
  await Promise.resolve();
  assert.equal(slow.cancelled, true);
  assert.equal(h.displayed.at(-1)[0], urls[1]);
  assert.equal(h.timers.size, 0);
});

test('failed preload skips the broken image at the deadline and timeout keeps the visible one', async () => {
  const h = backgroundHarness(), urls = ['/covers/a.png', '/covers/b.png', '/covers/c.png'];
  h.loader.load({immersiveBackgroundUrls: urls}, h.display);
  h.images[0].onload();
  h.tick(11200);
  h.images[1].decode = () => Promise.reject(new Error('unreadable'));
  h.images[1].onload();
  await Promise.resolve();
  assert.equal(h.images.length, 2);
  h.tick(800);
  assert.equal(h.images[2].src, urls[2]);
  h.tick(6000);
  assert.equal(h.images[2].cancelled, true);
  assert.equal(h.displayed.at(-1)[0], urls[0]);
  assert.equal(h.timers.size, 0);
});

test('multiple backgrounds follow saved order, wrap, honor interval, and stop on cancel', () => {
  const h = backgroundHarness(), urls = ['https://example.com/a', 'https://example.com/b', 'https://example.com/c'];
  h.loader.load({immersiveBackgroundUrls: urls}, h.display, {immersive_background_interval: 7});
  assert.equal(h.images[0].src, urls[0]); h.images.at(-1).onload();
  for (const expected of [urls[1], urls[2], urls[0]]) {
    h.tick(7000); assert.equal(h.images.at(-1).src, expected); h.images.at(-1).onload();
  }
  assert.equal(h.displayed.length, 5);
  h.loader.cancel(); assert.equal(h.timers.size, 0);
});
test('background switching respects the new three-second minimum', () => {
  const h = backgroundHarness();
  h.loader.load({immersiveBackgroundUrls:['https://example.com/a','https://example.com/b']}, h.display, {immersive_background_interval:1});
  h.images[0].onload();
  assert.equal([...h.timers.values()].some(timer => timer.ms === 3000), true);
  h.loader.cancel();
});

test('failed slideshow images are skipped while the last visible image stays in place', () => {
  const h = backgroundHarness();
  h.loader.load({immersiveBackgroundUrls:['https://example.com/a','https://example.com/b','https://example.com/c']}, h.display);
  h.images[0].onload(); h.tick(12000); h.images[1].onerror();
  assert.equal(h.images.at(-1).src, 'https://example.com/c');
  assert.equal(h.displayed.at(-1)[0], 'https://example.com/a');
  h.images.at(-1).onload(); h.tick(12000);
  assert.equal(h.images.at(-1).src, 'https://example.com/a');
  h.loader.cancel();
});

test('random backgrounds never immediately repeat and cancelling rejects stale loads', () => {
  const h = backgroundHarness();
  h.loader.load({immersiveBackgroundUrls:['https://example.com/a','https://example.com/b','https://example.com/c']}, h.display, {immersive_background_order:'random', immersive_background_interval:5});
  h.images[0].onload();
  for (let i = 0; i < 15; i++) {
    const previous = h.displayed.at(-1)[0]; h.tick(5000);
    assert.notEqual(h.images.at(-1).src, previous); h.images.at(-1).onload();
  }
  h.tick(5000); const stale = h.images.at(-1).onload;
  h.loader.cancel(); stale();
  assert.equal(h.displayed.length, 17); assert.equal(h.timers.size, 0);
});

test('all failed backgrounds fall back to cover and single images never schedule rotation', () => {
  const h = backgroundHarness();
  h.loader.load({immersiveBackgroundUrls:['https://example.com/a','https://example.com/b'], coverUrl:'/covers/local.jpg'}, h.display);
  h.images[0].onerror(); h.images[1].onerror();
  assert.equal(h.images[2].src, '/covers/local.jpg'); h.images[2].onload();
  assert.deepEqual(h.displayed.at(-1), ['/covers/local.jpg', 'cover']); assert.equal(h.timers.size, 0);
  h.loader.load({immersiveBackgroundUrl:'https://example.com/old.jpg'}, h.display);
  h.images.at(-1).onload(); assert.equal(h.timers.size, 0);
});

test('immersive cover view transition morphs when startViewTransition is available and cleans up', async () => {
  const originImg = {
    hidden: false, complete: true, naturalWidth: 200,
    style: { viewTransitionName: '' },
    getBoundingClientRect: () => ({ width: 120, height: 180, top: 40, left: 40, bottom: 220, right: 160 }),
    setAttribute() {}, removeAttribute() {},
  };
  const posterImg = {
    hidden: false, complete: true, naturalWidth: 400, decoding: 'async',
    style: { viewTransitionName: '' },
    getBoundingClientRect: () => ({ width: 280, height: 420, top: 80, left: 100, bottom: 500, right: 380 }),
    setAttribute() {}, removeAttribute() {},
  };
  const originCard = { dataset: { id: 'w1' }, querySelector: sel => sel === '.exhibit-cover img' ? originImg : null };
  const rootClasses = new Set();
  let vtCalls = 0, vtNameDuringSwapSrc = '', vtNameDuringSwapDst = '', finishResolve = null;
  const mockRoot = {
    hidden: true, innerHTML: '', dataset: {},
    classList: { contains: () => false, remove() {}, toggle() {} },
    setAttribute() {},
    querySelector: sel => {
      if (sel.includes('im-poster')) return posterImg;
      if (sel === '.im-filmstrip') return null;
      return { value: '', scrollTop: 0, append() {}, replaceChildren() {}, getBoundingClientRect() { return { bottom: 0 }; }, querySelectorAll: () => [], children: [] };
    },
    querySelectorAll: () => [],
  };
  const mockDocument = {
    activeElement: { id: '', closest: () => null },
    documentElement: { classList: { add: c => rootClasses.add(c), remove: c => rootClasses.delete(c) } },
    body: { style: { overflow: '' }, classList: { add() {}, remove() {} } },
    querySelector: () => null,
    querySelectorAll: sel => sel.includes('#wall') ? [originCard] : [],
    startViewTransition(cb) {
      vtCalls++;
      vtNameDuringSwapSrc = originImg.style.viewTransitionName;
      cb();
      vtNameDuringSwapDst = posterImg.style.viewTransitionName;
      return { finished: new Promise(res => { finishResolve = res; }) };
    },
    dispatchEvent() {},
  };
  const ctx = vm.createContext({
    URL, setTimeout, clearTimeout, setInterval, clearInterval,
    innerWidth: 1280, innerHeight: 800,
    requestAnimationFrame: cb => cb(),
    cancelAnimationFrame() {},
    history: { state: null, scrollRestoration: 'auto', pushState() {}, replaceState() {}, back() {} },
    window: { addEventListener() {}, scrollY: 0 },
    document: mockDocument,
    matchMedia: () => ({ matches: false }),
    Event: function(t) { this.type = t; },
  });
  for (const f of ['browse-session.js','immersive-background.js','work-gallery.js','series-immersive.js','immersive-audio.js','immersive.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../web', f), 'utf8'), ctx);
  }
  ctx.ArchiveV2.backgrounds = { createLoader: () => ({ load() {}, cancel() {} }) };
  ctx.ArchiveV2.seriesImmersive = { createBackgrounds: () => ({ cancel() {}, current: () => ({}) }) };
  ctx.ArchiveV2.gallery = { create: () => ({ mount() {}, reset() {}, closeViewer() {}, viewer: () => null }), collect: () => null };
  ctx.ArchiveV2.audioPlayer = { setTarget() {}, close() {}, destroy() {} };
  const ctrl = ctx.ArchiveV2.immersive.create({
    root: mockRoot,
    getWork: id => (id === 'w1' || id === 'w2') ? { id, title: '测试作品', category: 'anime', status: 'active', coverUrl: '/c.jpg' } : null,
    getWorks: () => [{ id: 'w1' }, { id: 'w2' }],
    getLabels: () => ({ category: '动漫', status: '在看', recordStatus: s => s }),
    captureOrigin: () => ({ view: 'archive', scrollY: 0 }),
    restoreOrigin: () => {},
    mainRoots: () => [],
  });
  ctrl.open(['w1', 'w2'], 'w1', 'fullscreen');
  assert.equal(vtCalls, 1);
  assert.equal(vtNameDuringSwapSrc, 'pea-cover');
  assert.equal(vtNameDuringSwapDst, 'pea-cover');
  assert.equal(originImg.style.viewTransitionName, '');
  assert.equal(posterImg.decoding, 'sync');
  assert.equal(rootClasses.has('is-cover-vt'), true);
  assert.equal(mockRoot.dataset.coverVtEntered, 'true');
  finishResolve();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(posterImg.style.viewTransitionName, '');
  assert.equal(rootClasses.has('is-cover-vt'), false);
  // Keep coverVtEntered after vt.finished so .im-card does not replay @keyframes im-appear!
  assert.equal(mockRoot.dataset.coverVtEntered, 'true');

  // Navigating or closing clears coverVtEntered cleanly
  ctrl.close();
  assert.equal(vtCalls, 2);
  assert.equal(ctrl.isOpen(), false);
  assert.equal(mockRoot.dataset.coverVtEntered, undefined);
  finishResolve();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(originImg.style.viewTransitionName, '');

  // Dedicated backdrop loads finishing mid-transition wait until vt.finished before hiding .im-art
  let bgLoaderCb = null;
  const mockScene = { isConnected: true, dataset: {}, children: [], append() {}, getBoundingClientRect() {}, replaceChildren() {} };
  const origQuerySelector = mockRoot.querySelector;
  mockRoot.querySelector = sel => sel === '.im-scene' ? mockScene : origQuerySelector(sel);
  ctx.ArchiveV2.backgrounds = { createLoader: () => ({ load(work, cb) { bgLoaderCb = cb; }, cancel() {} }) };
  const ctrlBg = ctx.ArchiveV2.immersive.create({
    root: mockRoot,
    getWork: id => id === 'w1' ? { id: 'w1', title: '测试作品', category: 'anime', status: 'active', coverUrl: '/c.jpg', immersiveBackgroundUrl: 'https://example.com/bg.jpg' } : null,
    getWorks: () => [{ id: 'w1' }],
    getLabels: () => ({ category: '动漫', status: '在看', recordStatus: s => s }),
    captureOrigin: () => ({ view: 'archive', scrollY: 0 }),
    restoreOrigin: () => {},
    mainRoots: () => [],
  });
  ctrlBg.open(['w1'], 'w1', 'fullscreen');
  bgLoaderCb({ src: 'https://example.com/bg.jpg', classList: { add() {}, remove() {}, contains: () => false }, addEventListener() {}, remove() {} }, 'dedicated');
  assert.notEqual(mockScene.dataset.background, 'dedicated');
  finishResolve();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(mockScene.dataset.background, 'dedicated');
  ctrlBg.close();
  finishResolve();
  await new Promise(r => setTimeout(r, 0));
});

test('categoryDetail mounts immediately even with pending dedicated background and refreshes in place', async () => {
  const work = {
    id: 'b1', title: '测试出版书', category: 'book', status: 'active', year: 2026,
    coverUrl: '/covers/b1.jpg', immersiveBackgroundUrl: 'https://example.com/dedicated.jpg',
    summary: '简介', experiences: [{ id: 'e1', date: '2026-12-01', status: 'active', content: '初读' }],
  };
  let savedCount = 0;
  const host = {
    isConnected: true, hidden: false, innerHTML: '', dataset: {},
    classList: { contains: () => false, add() {}, remove() {}, toggle() {} },
    closest: () => mockRoot,
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  const card = { innerHTML: '' };
  const scroller = { hidden: true, scrollTop: 42 };
  const sidePrev = { disabled: false }, sideNext = { disabled: false };
  const toggleBtn = { hidden: true, textContent: '', focus() {} };
  const mockRoot = {
    hidden: true, innerHTML: '', dataset: {},
    classList: { contains: () => false, remove() {}, toggle() {} },
    setAttribute() {},
    querySelector: sel => {
      if (sel === '.im-category-detail') return host;
      if (sel === '.im-card') return card;
      if (sel === '.im-scroll') return scroller;
      if (sel === '.im-side-prev') return sidePrev;
      if (sel === '.im-side-next') return sideNext;
      if (sel === "[data-im-action='category-archive']") return toggleBtn;
      if (sel === '.im-scene') return { isConnected: true, dataset: {}, children: [], append() {}, getBoundingClientRect() {}, replaceChildren() {} };
      return null;
    },
    querySelectorAll: () => [],
  };
  const fakeImages = [];
  class FakeImage {
    set src(value) { this._src = value; fakeImages.push(this); }
    get src() { return this._src; }
  }
  const ctx = vm.createContext({
    URL, setTimeout, clearTimeout, setInterval, clearInterval,
    innerWidth: 1280, innerHeight: 800,
    requestAnimationFrame: cb => cb(),
    cancelAnimationFrame() {},
    Image: FakeImage,
    history: { state: null, scrollRestoration: 'auto', pushState() {}, replaceState() {}, back() {} },
    window: { addEventListener() {}, scrollY: 0 },
    document: {
      activeElement: null,
      body: { style: { overflow: '' }, classList: { add() {}, remove() {} } },
      querySelector: () => null, querySelectorAll: () => [],
    },
    matchMedia: () => ({ matches: false }),
    Event: function(t) { this.type = t; },
  });
  for (const f of ['browse-session.js','immersive-background.js','work-gallery.js','series-immersive.js','immersive-audio.js','immersive.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../web', f), 'utf8'), ctx);
  }
  const calls = [];
  let savedCommentHook = null;
  ctx.ArchiveV2.backgrounds = { createLoader: () => ({ load() {}, cancel() {} }) };
  ctx.ArchiveV2.seriesImmersive = { createBackgrounds: () => ({ cancel() {}, current: () => ({}) }) };
  ctx.ArchiveV2.gallery = { create: () => ({ mount() {}, reset() {}, closeViewer() {}, viewer: () => null }), collect: () => null };
  ctx.ArchiveV2.audioPlayer = { setTarget() {}, close() {}, destroy() {} };
  ctx.ArchiveV2.categoryDetail = {
    categories: new Set(['book', 'manga', 'novel', 'shortdrama']),
    mount(opts) {
      calls.push({ type: 'mount', work: opts.work, cover: opts.cover });
      savedCommentHook = opts.saveComment;
      return {
        id: opts.work.id,
        capture: () => ({ sid: 'notes', off: 1 }),
        update(uOpts) { calls.push({ type: 'update', ...uOpts }); return true; },
        destroy() { calls.push({ type: 'destroy' }); },
      };
    },
  };
  const ctrl = ctx.ArchiveV2.immersive.create({
    root: mockRoot,
    getWork: id => id === 'b1' ? work : null,
    getWorks: () => [work],
    getLabels: () => ({ category: '出版书', status: '在读', recordStatus: s => s }),
    getBackgroundSettings: () => ({ work_detail_layout: 'feature' }),
    onAddExperience: async (id, entry) => {
      savedCount++;
      work.experiences.push({ id: `e${savedCount + 1}`, ...entry });
      return true;
    },
    captureOrigin: () => ({ view: 'archive', scrollY: 0 }),
    restoreOrigin: () => {},
    mainRoots: () => [],
  });
  ctrl.open(['b1'], 'b1', 'fullscreen');
  // 即使背景图加载器尚未触发，也立即挂载分类详情（cover 初始为 null）
  assert.equal(calls.length, 1);
  assert.equal(calls[0].type, 'mount');
  assert.equal(mockRoot.dataset.workLayout, 'feature');

  // 封面探针加载完成后应原地调用 update({ coverOnly: true })，而不是销毁重建
  assert.equal(fakeImages.length, 1);
  fakeImages[0].naturalWidth = 600;
  fakeImages[0].naturalHeight = 900;
  fakeImages[0].onload();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].type, 'update');
  assert.equal(calls[1].coverOnly, true);

  // 保存评论与 ctrl.refresh() 均应走 update() 原地刷新，无 destroy
  const ok = await savedCommentHook('b1', { date: '2026-12-04', status: 'active', content: '新笔记' });
  assert.equal(ok, true);
  assert.equal(calls[2].type, 'update');
  assert.equal(calls[2].coverOnly, false);

  ctrl.refresh();
  assert.equal(calls[3].type, 'update');
  assert.equal(calls.some(c => c.type === 'destroy'), false);
  assert.equal(scroller.scrollTop, 42);
  ctrl.close();
  assert.equal(calls.at(-1).type, 'destroy');
});

test('all frontend stylesheets declare and live cleanly inside @layer cascade boundaries', () => {
  const html = fs.readFileSync(path.join(__dirname, '../web/index.html'), 'utf8');
  const links = [...html.matchAll(/href="\/static\/([^"?]+\.css)/g)].map(m => m[1]);
  assert.equal(links.length >= 11, true);
  const styleCss = fs.readFileSync(path.join(__dirname, '../web/style.css'), 'utf8');
  assert.match(styleCss, /@layer\s+tokens\s*,\s*base\s*,\s*components\s*,\s*pages\s*,\s*immersive\s*,\s*themes\s*,\s*overrides\s*;/);

  const validLayers = new Set(['tokens', 'base', 'components', 'pages', 'immersive', 'themes', 'overrides']);
  for (const file of links) {
    const css = fs.readFileSync(path.join(__dirname, '../web', file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    let depth = 0, buf = '', layerBlocks = 0;
    for (let i = 0; i < css.length; i++) {
      const ch = css[i];
      if (ch === '{') {
        if (depth === 0) {
          const header = buf.trim().replace(/^@layer\s+[a-z,\s]+;/gi, '').trim();
          const match = header.match(/^@layer\s+([a-z-]+)$/i);
          assert.ok(match && validLayers.has(match[1]), `${file} has unlayered top-level block: ${header}`);
          layerBlocks++;
        }
        buf = '';
        depth++;
      } else if (ch === '}') {
        depth--;
        assert.equal(depth >= 0, true, `${file} has extra closing brace`);
        buf = '';
      } else {
        buf += ch;
      }
    }
    assert.equal(depth, 0, `${file} has unclosed brace`);
    assert.equal(layerBlocks >= 1, true, `${file} must wrap styles in @layer`);
    const trailing = buf.trim().replace(/^@layer\s+[a-z,\s]+;/gi, '').trim();
    assert.equal(trailing, '', `${file} has unlayered trailing text: ${trailing}`);
  }
});
