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

// 由真实顶栏控制器处理流式批次、分类切换和点击，只模拟 DOM 与本机请求。
function externalSearchHarness(works) {
  const elements = new Map();
  const el = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value:'', hidden:true, innerHTML:'', classList:{add(){}, remove(){}},
      addEventListener(type, fn) { this[type] = fn; }, setAttribute(){}, removeAttribute(){},
    });
    return elements.get(selector);
  };
  const requests = [], drafts = [], previews = [];
  const labels = {anime:'动漫', manga:'漫画', movie:'影视剧', novel:'网文', book:'出版书'};
  let stream, finish;
  const ctx = vm.createContext({
    el, AbortController, document:{addEventListener(){}}, CAT_ORDER:Object.keys(labels),
    S:{works, filters:{q:'加地秀树'}, sourceLabels:{douban:'豆瓣', tmdb:'TMDB'}},
    catLabel:key => labels[key], esc:String, modalIsOpen:() => false,
    openWorkDraft:value => drafts.push(value), openTmdbApiDraft:value => previews.push(value),
    api(path, options) {
      if (path === '/api/search/all') {
        stream = options.onResults;
        return new Promise(resolve => { finish = resolve; });
      }
      assert.equal(path, '/api/resolve');
      const {category, source, ref} = options.body;
      requests.push([category, source, ref.kind, ref.id ?? ref.book?.bookId]);
      if (source === 'weread') return Promise.resolve({ok:true, draft:{category, title:ref.book.title,
        creators:[{role:'作者', name:ref.book.author}], source:{name:source, id:ref.book.bookId}}});
      return Promise.resolve({ok:true, draft:{title:ref.title, year:ref.year, apiPreviewId:'sample',
        source:{name:source, type:ref.kind, id:ref.id}}});
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../web/search-controller.js'), 'utf8'), ctx);
  ctx.bindSearch();
  const drop = el('#searchDropdown');
  const click = (attr, dataset) => drop.click({target:{closest:selector => selector === `[data-ext-${attr}]` ? {dataset} : null}});
  el('#searchInput').value = '加地秀树';
  el('#searchExternalBtn').click();
  return {drop, requests, drafts, previews,
    stream:items => stream({items, stats:{pending:1}}),
    // 模拟 API 和控制器处于两个 VM 上下文；到下一事件循环再断言，等待跨域 Promise 微任务全部完成。
    async finish(items) { finish({ok:true, items, stats:{pending:0}}); await new Promise(setImmediate); },
    filter:extCat => click('cat', {extCat}),
    async add(extAdd, extReading) { click('add', {extAdd, extReading}); await new Promise(setImmediate); },
  };
}

test('外部搜索保留同名两季，流式去重，按所选影视条目编号读取和添加', async () => {
  const h = externalSearchHarness([]);
  const seasons = ['2016','2017'].map(year => ({title:'加地秀树', year, source:'douban', category:'movie',
    aggregateCategory:'movie', ref:{source:'douban', kind:'movie', id:'9000' + year, title:'加地秀树', year}}));
  h.stream([seasons[0], {...seasons[0]}]);
  assert.match(h.drop.innerHTML, /影视剧 \(1\)/);
  await h.finish([...seasons, {...seasons[1]}, {...seasons[0], category:'anime'}]);
  assert.match(h.drop.innerHTML, /影视剧 \(2\)/);
  assert.match(h.drop.innerHTML, /动漫 \(0\)/);
  assert.match(h.drop.innerHTML, /漫画 \(0\)/);
  assert.equal((h.drop.innerHTML.match(/data-cat="movie"/g) || []).length, 2);
  h.filter('manga');
  assert.doesNotMatch(h.drop.innerHTML, /data-ext-add=/);
  h.filter('movie');
  assert.match(h.drop.innerHTML, /2016.*2017/s);
  await h.add('1');
  assert.deepEqual(h.requests, [['movie','douban','movie','90002017']]);
  assert.equal(h.drafts.length, 1);
  assert.equal(h.drafts[0].category, 'movie');
  assert.equal(h.drafts[0].draft.source.id, '90002017');
  assert.equal(h.drop.hidden, true);
});

test('同名或跨站同号不是绑定；TMDB 同号电影与剧集分开并走专用预览', async () => {
  const h = externalSearchHarness([{id:'film', title:'同名', category:'movie', source:{name:'tmdb', type:'movie', id:'101'}}]);
  const rows = ['movie','tv'].map(kind => ({title:'同名', category:'movie', source:'tmdb', ref:{source:'tmdb', kind, id:'101'}}));
  rows.push({title:'同名', category:'movie', source:'douban', ref:{source:'douban', kind:'movie', id:'101'}});
  await h.finish([...rows, {title:'同名', category:'movie', source:'douban', ref:{kind:'movie'}}]);
  assert.match(h.drop.innerHTML, /影视剧 \(4\)/);
  assert.equal(h.drop.innerHTML.match(/已在库中/g).length, 1);
  assert.equal(h.drop.innerHTML.match(/同名候选/g).length, 3);
  await h.add('1');
  assert.deepEqual(h.requests, [['movie','tmdb','tv','101']]);
  assert.equal(h.previews[0].source.type, 'tv');
  assert.equal(h.drafts.length, 0);
});

function weReadRow(bookId, categoryEvidence, category = 'book') {
  const book = {bookId, title:'同名书', author:'合成作者', finished:1};
  return {source:'weread', category, title:book.title, ref:{source:'weread', book}, categoryEvidence,
    aggregateCategory:categoryEvidence === 'novel' ? 'novel' : 'book',
    categoryNeedsChoice:['unknown','conflict'].includes(categoryEvidence)};
}

test('微信读书：出版证据优先于网文任务顺序，保留同名异号，旧库存分类不变', async () => {
  const existing = {category:'novel', id:'old', title:'旧作', source:{name:'weread', id:'103'}};
  const h = externalSearchHarness([existing]);
  const published = weReadRow('101', 'publisher', 'novel');
  h.stream([published]);
  assert.match(h.drop.innerHTML, /data-cat="book">出版书/);
  await h.finish([published, {...published, category:'book'}, weReadRow('102','novel'), weReadRow('103','isbn')]);
  assert.match(h.drop.innerHTML, /网文 \(1\)/);
  assert.match(h.drop.innerHTML, /出版书 \(2\)/);
  assert.match(h.drop.innerHTML, /data-ext-open="old">已在库中/);
  assert.equal(existing.category, 'novel');
  h.filter('book');
  await h.add('0');
  assert.deepEqual(h.requests, [['book','weread',undefined,'101']]);
  assert.equal(h.drafts[0].category, 'book');
  assert.equal(h.drafts[0].draft.creators[0].name, '合成作者');
});

test('微信读书：未知或冲突只列一次待确认，明确选出版书或网文才打开草稿', async () => {
  for (const [reason, selected] of [['unknown','book'], ['conflict','novel']]) {
    const h = externalSearchHarness([]);
    const item = weReadRow('104', reason);
    await h.finish([item,{...item, category:'novel'}]);
    assert.match(h.drop.innerHTML, /书籍·待确认 \(1\)/);
    assert.match(h.drop.innerHTML, /出版书 \(0\)/);
    assert.match(h.drop.innerHTML, /网文 \(0\)/);
    assert.match(h.drop.innerHTML, /data-ext-reading="book".*data-ext-reading="novel"/s);
    await h.add('0');
    assert.equal(h.requests.length, 0);
    await h.add('0', selected);
    assert.deepEqual(h.requests, [[selected,'weread',undefined,'104']]);
    assert.equal(h.drafts[0].category, selected);
    assert.equal(h.drafts[0].draft.category, selected);
  }
});

// 使用真实录入、书签控制器。只解析模板中的选项和控件；不模拟样式或浏览器布局。
function workHarness() {
  const elements = new Map(), calls = [], decisions = [];
  let focused, opened = false;
  function el(key) {
    if (key === '#saveWork' && !el('#addFoot').innerHTML.includes('id="saveWork"')) return null;
    if (!elements.has(key)) elements.set(key, {
      value:'', innerHTML:'', style:{}, dataset:{}, attributes:{}, classList:{toggle(){}, remove(){}, add(){}},
      setAttribute(name,value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; },
      focus() { focused = key; }, click() { return this.onclick?.(); }, reportValidity:() => true, addEventListener() {}, scrollIntoView() {},
      querySelector:() => null, querySelectorAll:() => [], closest:() => null,
    });
    return elements.get(key);
  }
  const body = el('#addBody');
  let html = '', options = [];
  Object.defineProperty(body, 'innerHTML', {
    get:() => html,
    set(value) {
      for (const [,id] of html.matchAll(/\bid="([\w-]+)"/g)) elements.delete('#' + id);
      html = value;
      options = [];
      for (const [tag,name,val] of value.matchAll(/<[^>]+\bdata-(cat|src|rfsrc|edit-tab|edit-panel)="([\w-]+)"[^>]*>/g)) {
        const node = el(`[data-${name}="${val}"]`);
        node.dataset[name.replace(/-([a-z])/g, (_,c) => c.toUpperCase())] = val;
        if (val === 'refill' && name === 'edit-panel') elements.set('#workPanel-refill', node);
        options.push({node, name, val, tag});
      }
      for (const [,id,val] of value.matchAll(/<input[^>]*\bid="([\w-]+)"[^>]*\bvalue="([^"]*)"/g)) el('#' + id).value = val;
    },
  });
  const elAll = sel => options.filter(({name,val,tag}) => sel.split(/,\s*/).some(part =>
    part === `[data-${name}]` || part === `[data-${name}="${val}"]` || (part === '.cat-choice' && tag.includes('cat-choice'))
  )).map(option => option.node);
  const labels = {book:'出版书', novel:'网文', movie:'影视剧', game:'游戏'};
  const S = {add:{}, filters:{}, sourceLabels:{douban:'豆瓣', weread:'微信读书', steam:'Steam'},
    categories:Object.entries(labels).map(([key,label]) => ({key, label, sources:key === 'game' ? ['steam'] : ['douban','weread']}))};
  const editor = {stop(){}, form:(_,id) => `<div id="${id}"></div>`, bind(){}, read:() => []};
  const ctx = vm.createContext({S, el, elAll, AbortController, ICONS:{}, esc:String, catLabel:key => labels[key],
    CAT_ORDER:Object.keys(labels), GENERIC_STATUS:{active:'进行中',completed:'已完成'},
    ArchiveV2:{immersive:{fieldLabels:{title:'标题'},fieldSource:() => '手动'}, bgmEditor:editor, backgroundEditor:editor},
    modalIsOpen:selector => selector === '#addModal' && opened, setModalState:(_id,value) => { opened = value; },
    rememberOverlayFocus(){}, restoreOverlayFocus(){}, focusAfterRender:sel => el(sel).focus(),
    requestAnimationFrame:fn => fn(), toast(){}, confirmDialog:async () => decisions.shift(),
    api:async (url, opts) => { calls.push([url,opts.body]); return {ok:false}; },
  });
  for (const script of ['source-import.js','work-editor.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../web', script), 'utf8'), ctx, {filename:script});
  }
  return {el, ctx, calls, decisions, focused:() => focused, opened:() => opened};
}

test('添加作品：切换来源保留关键词与粘贴文本，选字不搜索，手填把个人记录放在可选媒体之前', async () => {
  const {ctx, el, calls, focused, opened, decisions} = workHarness();
  const active = name => {
    const steps = el('#addSteps');
    assert.equal(steps.hidden, false);
    assert.equal(steps.innerHTML.match(/aria-current="step"/g)?.length, 1);
    assert.match(steps.innerHTML, new RegExp('aria-current="step"[^>]*><b>\\d</b>\\s*' + name));
  };
  ctx.openAdd();
  active('选分类');
  el('[data-cat="book"]').onclick();
  active('取资料');
  assert.equal(focused(), '#addKeyword');
  const lookup = el('#addBody').innerHTML;
  assert.match(lookup, /id="addKeyword"[\s\S]*id="addResults"[\s\S]*<details[^>]*id="addPaste"[^>]*>[\s\S]*id="addLink"/);
  const input = el('#addKeyword'), link = el('#addLink');
  input.value = '   星河  ';
  input.oninput();
  link.value = '尚未解析的资料';
  link.oninput();
  for (const field of [input, link]) for (const flags of [{isComposing:true},{keyCode:229},{repeat:true}]) {
    field.onkeydown({key:'Enter', ...flags});
  }
  el('[data-src="weread"]').onclick();
  assert.equal(el('#addKeyword'), input);
  assert.equal(el('#addLink').value, '尚未解析的资料');
  assert.equal(ctx.S.add.source, 'weread');
  assert.equal(calls.length, 0);
  el('#addManual').onclick();
  active('确认入库');
  assert.equal(el('#fTitle').value, '星河');
  assert.equal(focused(), '#fTitle');
  const form = el('#addBody').innerHTML;
  const media = form.match(/<details[^>]*id="workMedia"[^>]*>/);
  assert.ok(media && !media[0].includes(' open'));
  for (const id of ['fTitle','fCategory','fRating','fFirstStatus','fFirstContent']) {
    assert.ok(form.slice(0, media.index).includes(`id="${id}"`), id);
  }
  for (const id of ['coverUrlInput','fImmersiveBackgrounds','workBgm']) {
    assert.ok(form.slice(media.index).includes(`id="${id}"`), id);
  }
  const note = el('#fFirstContent');
  note.value = '我的经历';
  el('#addBody').oninput({target:note});
  decisions.push(false, false, true);
  await el('#addBack2').onclick();
  assert.equal(el('#fFirstContent').value, '我的经历');
  await el('#addClose').onclick();
  assert.ok(opened());
  await el('#addClose').onclick();
  assert.ok(!opened());
  assert.deepEqual(decisions, []);
  assert.deepEqual(calls, []);
});

test('第二步返回分类：取消保留原稿，确认清除粘贴与旧预览，跨分类只带搜索词', async () => {
  for (const [category, id, next] of [['movie','addLink','game'], ['game','gameRaw','book']]) {
    const {ctx, el, decisions, calls} = workHarness();
    ctx.openAdd();
    el(`[data-cat="${category}"]`).onclick();
    const keyword = el('#addKeyword'), pasted = el('#' + id), draft = ctx.S.add;
    keyword.value = '星尘';
    keyword.oninput();
    pasted.value = '只属于当前分类的合成资料';
    pasted.oninput();
    const preview = draft.tmdbPreview = {draft:{title:'旧预览'}};
    draft.pasteOpen = true;
    decisions.push(false, true);
    await el('#addBack').onclick();
    assert.equal(draft.step, 2);
    assert.equal(el('#' + id), pasted);
    assert.equal(pasted.value, '只属于当前分类的合成资料');
    assert.equal(draft.tmdbPreview, preview);
    await el('#addBack').onclick();
    assert.equal(draft.step, 1);
    assert.deepEqual(decisions, []);
    assert.equal(draft.pastedLink, '');
    assert.equal(draft.gameRaw, null);
    assert.equal(draft.pasteOpen, false);
    assert.equal(draft.tmdbPreview, null);
    el(`[data-cat="${next}"]`).onclick();
    assert.equal(el('#addKeyword').value, '星尘');
    assert.equal(el('#addLink').value, '');
    assert.doesNotMatch(el('#addBody').innerHTML, /只属于当前分类的合成资料|旧预览/);
    assert.deepEqual(calls, []);
  }
});

test('录入：游戏离线粘贴同级，编辑隐藏步骤、保留三分区和独立资料预览', () => {
  const {ctx, el, focused} = workHarness();
  ctx.openAdd();
  el('[data-cat="game"]').onclick();
  const body = el('#addBody');
  assert.match(body.innerHTML, /id="addPaste"[\s\S]*?<\/details>\s*<details[^>]*id="gamePaste"/);
  ctx.openEdit({id:'a', title:'测试剧集', category:'movie'});
  assert.equal(el('#addSteps').hidden, true);
  assert.ok(!body.innerHTML.includes('id="fRating"'));
  assert.ok(!body.innerHTML.includes('id="workMedia"'));
  assert.match(body.innerHTML, /id="tmdbPreview"[\s\S]*id="rfPreview"[\s\S]*id="rfResults"[\s\S]*id="rfPaste"/);
  const title = el('#fTitle');
  title.value = '修改后';
  const basic = el('[data-edit-tab="basic"]');
  basic.onkeydown({key:'End', preventDefault(){}});
  assert.equal(focused(), '[data-edit-tab="refill"]');
  assert.equal(el('[data-edit-tab="refill"]').tabIndex, 0);
  assert.equal(basic.tabIndex, -1);
  for (const key of ['visual','refill','basic']) {
    el(`[data-edit-tab="${key}"]`).onclick();
    for (const name of ['basic','visual','refill']) assert.equal(el(`[data-edit-panel="${name}"]`).hidden, name !== key);
    assert.equal(el('#fTitle').value, '修改后');
  }
});

test('查看已绑定的作品：等同步期间改输入、离开回填或另开确认，旧回调不得关窗或跳转', async () => {
  for (const action of ['edit','leave','back','confirm','reopen','nextFrame','normal']) {
    const {ctx, el, opened, decisions} = workHarness();
    const match = {id:'old',title:'已有作品'};
    let finish, current, confirming = false;
    const openedWorks = [], frames = [];
    ctx.modalIsOpen = selector => selector === '#confirmModal' ? confirming : selector === '#addModal' && opened();
    ctx.api = async () => ({ok:true,match,conflict:'已绑定',draft:{title:'候选',source:{name:'tmdb',type:'tv',id:'123'}}});
    ctx.findWork = () => current;
    ctx.reloadAll = () => new Promise(resolve => { finish = resolve; });
    ctx.openCurrentWork = id => openedWorks.push(id);
    ctx.openEdit({id:'w',category:'movie',title:'编辑中的作品'});
    el('[data-edit-tab="refill"]').onclick();
    await ctx.ArchiveV2.sourceImport.previewTmdb('', 'sample');
    decisions.push(true);
    const pending = el('#tmdbOpenMatch').onclick();
    await new Promise(setImmediate);
    assert.equal(typeof finish, 'function');
    ctx.requestAnimationFrame = fn => frames.push(fn);
    if (action === 'edit') { el('#rfLink').value = '新的资料'; el('#rfLink').oninput(); }
    if (action === 'leave' || action === 'back') el('[data-edit-tab="basic"]').onclick();
    if (action === 'back') el('[data-edit-tab="refill"]').onclick();
    if (action === 'confirm') confirming = true;
    if (action === 'reopen') { await ctx.closeAdd(); ctx.openAdd(); }
    current = match;
    finish(true);
    await pending;
    if (action === 'nextFrame') { assert.equal(opened(), false); ctx.openAdd(); }
    frames.forEach(fn => fn());
    assert.equal(opened(), action !== 'normal', action);
    assert.deepEqual(openedWorks, action === 'normal' ? ['old'] : [], action);
    if (action === 'edit') assert.equal(el('#rfLink').value, '新的资料');
  }
});

test('编辑首开：标题不合法定位至基础资料，保存期间禁关且成功后不再询问放弃', async () => {
  const {ctx, el, focused, opened} = workHarness();
  ctx.openEdit({id:'w', category:'book', title:'原书名'});
  const save = el('#saveWork');
  el('[data-edit-tab="visual"]').onclick();
  el('#fTitle').value = ' ';
  await save.onclick();
  assert.equal(focused(), '#fTitle');
  assert.equal(el('[data-edit-panel="basic"]').hidden, false);
  el('#fTitle').value = '修订书名';
  el('#addBody').oninput({target:el('#fTitle')});
  let confirmations = 0, finish;
  ctx.confirmDialog = async () => { confirmations++; return false; };
  ctx.api = (url, opts) => {
    assert.equal(url, '/api/works/w');
    assert.equal(opts.body.title, '修订书名');
    return new Promise(resolve => { finish = resolve; });
  };
  const pending = save.onclick();
  await new Promise(setImmediate);
  assert.ok(el('#addClose').disabled);
  await ctx.closeAdd();
  assert.ok(opened());
  finish({ok:true});
  await pending;
  assert.equal(confirmations, 0);
  assert.equal(opened(), false);
});

test('微信读书：手选网文可改为出版书，表单与作者保留，保存时内外分类一致', async () => {
  const {ctx, el} = workHarness();
  const saved = [];
  ctx.api = async (path, opts) => { saved.push(opts.body); return {ok:false}; };
  ctx.openWorkDraft({step:3, mode:'create', category:'novel', source:'weread',
    draft:{category:'novel', title:'原题', source:{name:'weread',id:'101'}, creators:[{role:'作者',name:'甲'}]}});
  const form = el('#addBody').innerHTML;
  assert.match(form, /value="novel" selected>网文/);
  assert.match(form, /value="book"/);
  assert.doesNotMatch(form, /value="movie"/);
  assert.match(form, /作者：甲/);
  el('#fTitle').value = '修改后的书名';
  el('#fCreators').value = '作者：甲';
  el('#fFirstContent').value = '我写的经历';
  el('#fFirstStatus').value = 'completed';
  el('#fCategory').value = 'book';
  el('#fCategory').onchange();
  assert.equal(el('#addBody').innerHTML, form);
  await ctx.saveWork();
  assert.equal(saved.length, 1);
  const {category,draft} = saved[0];
  assert.deepEqual([category,draft.category,draft.title,draft.creators[0].name,draft.firstExperience.content],
    ['book','book','修改后的书名','甲','我写的经历']);
});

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
  assert.match(html,/data-im-action="jump-experience".*data-im-experience-content/s);
  assert.match(html,/data-im-action="jump-rating".*data-im-score-range/s);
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
