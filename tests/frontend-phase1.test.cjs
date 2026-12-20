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
  loadApp(context);
  vm.runInContext('renderTabs=()=>{};renderStatusChips=()=>{};renderStats=()=>{};', context);
  return { run: code => vm.runInContext(code, context), elements };
}
const response = data => ({ ok: true, json: async () => data });
const snapshot = score => ({ works: [{ id: 'w', title: '作品', rating: score }],
  series: [{ id: 's', name: '系列', memberCount: 1, avgRating: score }], settings: {}, undoAvailable: true });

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
    S.add={mode:'edit',editId:'A'};
    ArchiveV2.backgroundEditor={read:()=>[]};
    ArchiveV2.bgmEditor={read:()=>new Promise(resolve=>window.finish=resolve)}`);
  const job = a.run('saveWork()');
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
  const writes = [];
  const a = app(async (url, options) => {
    if (url === '/api/resolve') return new Promise(resolve => { finish = resolve; });
    if (url === '/api/bootstrap') return response(snapshot(9));
    const {draft} = JSON.parse(options.body);
    writes.push(draft.title);
    return response({ok:true, work:{id:'w', ...draft}, kept:{experiences:0}});
  });
  a.run(`toast=renderAdd=renderWall=()=>{}; modalIsOpen=()=>true;
    S.add={mode:'edit',editId:'w',category:'book',refItems:[{ref:{}},{draft:{title:'second'}}]}`);
  const first = a.run('pickRefill(0)');
  await a.run('pickRefill(1)');
  finish(response({ok:true, draft:{title:'first'}}));
  await first;
  assert.deepEqual(writes, ['second']);
  assert.equal(a.run('S.add.draft.title'), 'second');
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
