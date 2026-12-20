// Run with Node and Playwright. PEA_PLAYWRIGHT and PEA_PYTHON override module and Python paths.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const path = require('node:path');
const readline = require('node:readline');
const { chromium } = require(process.env.PEA_PLAYWRIGHT || 'playwright');

async function runFixture(browser, name, check) {
  const script = path.join(__dirname, `run_browser_${name}.py`);
  const child = spawn(process.env.PEA_PYTHON || 'python', ['-B', '-X', 'utf8', script], {
    windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PEA_BROWSER_AUTOMATED: '1', PEA_SEARCH_FIXTURE: check === checkSearch ? '1' : '' },
  });
  const exited = once(child, 'close');
  const output = readline.createInterface({ input: child.stdout });
  const firstLine = output[Symbol.asyncIterator]().next();
  const page = await browser.newPage({
    viewport: {width: 1500, height: 1200},
    reducedMotion: name === 'phase1' ? 'reduce' : 'no-preference',
    timezoneId: 'Asia/Hong_Kong',
  });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  try {
    const {value: url} = await firstLine;
    assert.ok(url, `${name} fixture failed to start`);
    await check(page, url);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
    child.stdin.end();
    const [status] = await exited;
    assert.equal(status, 0, `${name} fixture exit`);
  }
}

async function checkPage(page, url) {
  await page.goto(url);
  if (await page.locator('#run').count()) await page.click('#run');
  await page.waitForFunction(() => /^(PASS|FAIL)/.test(document.querySelector('#result').textContent), null, {timeout: 40000});
  const result = await page.textContent('#result');
  assert.match(result, /^PASS/);
  console.log(new URL(url).pathname, result);
}

async function checkSearch(page, url) {
  await page.goto(new URL(url).origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  const input = page.locator('#searchInput'), button = page.locator('#searchExternalBtn');
  const drop = page.locator('#searchDropdown');
  const queries = [];
  page.on('request', request => {
    if (request.url().endsWith('/api/search/all')) queries.push(request.postDataJSON().keyword);
  });
  await input.fill('旧查询');
  await button.click();
  await button.click();
  await drop.getByText('旧查询 快速结果').waitFor();
  assert.equal(await button.getAttribute('aria-busy'), 'true');
  await input.fill('新查询');
  const start = Date.now();
  await button.click();
  await drop.getByText('新查询 快速结果').waitFor();
  const first = Date.now() - start;
  await drop.locator('[data-ext-cat="book"]').click();
  await page.waitForSelector('#searchExternalBtn[aria-busy]', {state:'detached'});
  const total = Date.now() - start;
  assert.deepEqual(queries, ['旧查询', '新查询']);
  assert.equal(await drop.locator('[data-ext-cat="book"]').getAttribute('aria-selected'), 'true');
  assert.doesNotMatch(await drop.textContent(), /旧查询/);
  await drop.locator('[data-ext-cat="all"]').click();
  assert.deepEqual(await drop.locator('.ext-title b').allTextContents(), ['新查询', '新查询 快速结果']);
  await page.route('**/api/resolve', async route => {
    assert.equal(route.request().postDataJSON().ref.id, '42');
    await route.fulfill({json:{ok:true, draft:{title:'提前添加 快速结果'}}});
  });
  await input.fill('提前添加');
  await button.click();
  await drop.locator('[data-ext-add]').first().click();
  await page.waitForSelector('#fTitle');
  assert.equal(await page.inputValue('#fTitle'), '提前添加 快速结果');
  assert.ok(await drop.isHidden());
  console.log(`PASS：模拟慢源 1500ms，首批 ${first}ms，全部 ${total}ms，重复点击、切词、筛选与提前添加`);
}

async function checkLocalSearch(page, url) {
  const origin = new URL(url).origin;
  const post = async (path, data) => (await page.request.post(origin + path, {data})).json();
  const {series: main} = await post('/api/series', {name:'主系列独词'});
  const {series: extra} = await post('/api/series', {name:'附加系列独词'});
  const {work} = await post('/api/works', {
    category:'book', title:'旧标题', originalTitle:'Local Original', aliases:['别名独词'],
    creators:[{role:'导演',name:'创作者独词'}], tags:['标签独词'], summary:'简介独词',
    infobox:[{key:'资料键',value:'资料独词'}], userFields:[{key:'自定义键',value:'自定义独词'}],
    firstExperience:{date:'2026-01-02',status:'active',content:'经历独词'},
    seriesLinks:[{id:main.id},{id:extra.id}],
  });
  const workPath = `/api/works/${work.id}`, seriesPath = `/api/series/${extra.id}`;
  let snapshots = 0;
  page.on('request', request => { if (request.url().endsWith('/api/bootstrap')) snapshots++; });
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  const input = page.locator('#searchInput'), drop = page.locator('#searchDropdown');
  const homeWork = page.locator('#homeView [data-home-action="immersive"]').first();
  await homeWork.click();
  await page.click('[data-im-action="close"]');
  await page.waitForFunction(id => document.activeElement.dataset.homeId === id, work.id);
  const ids = type => drop.locator(`[data-drop-type="${type}"]`).evaluateAll(nodes => nodes.map(node => node.dataset.dropId));
  const mutate = async (path, method, body) => {
    const result = await page.evaluate(args => api(args.path, args), {path, method, body});
    assert.equal(result.ok, true, `${method} ${path} ${result.error || ''}`);
  };
  const verify = async (keyword, expected = [work.id], series = []) => {
    await input.fill(`  ${keyword}  `);
    assert.deepEqual(await ids('work'), expected.slice(0, 6), keyword);
    assert.deepEqual(await ids('series'), series.slice(0, 3), keyword);
    const [all, archive] = await page.evaluate(() => [matchingWorks(S.filters.q, S.filters.searchScope), visibleWorks()]
      .map(list => list.map(item => item.id).sort()));
    assert.deepEqual(all, [...expected].sort(), keyword);
    assert.deepEqual(archive, all, keyword);
  };
  for (const keyword of ['旧标题','lOcAl ORIGinal','别名独词']) await verify(keyword);
  await verify('创作者独词', []);
  await drop.locator('[data-drop-full]').click();
  assert.deepEqual(await ids('work'), [work.id]);
  for (const keyword of ['标签独词','简介独词','经历独词','资料独词','自定义独词']) await verify(keyword);
  await verify('主系列独词', [work.id], [main.id]);
  await verify('附加系列独词', [work.id], [extra.id]);
  await mutate(seriesPath, 'PATCH', {name:'改名新词'});
  assert.deepEqual(await ids('work'), []);
  await verify('附加系列独词', []);
  await verify('改名新词', [work.id], [extra.id]);
  await mutate(`${seriesPath}/members/${work.id}`, 'DELETE');
  await verify('改名新词', [], [extra.id]);
  await mutate(`${seriesPath}/members`, 'POST', {workIds:[work.id]});
  assert.deepEqual(await ids('work'), [work.id]);
  await mutate(workPath, 'PATCH', {title:'新标题'});
  await verify('旧标题', []);
  await verify('新标题');
  await mutate(`${workPath}/experience/${work.experiences[0].id}`, 'PATCH', {content:'修改后经历'});
  await verify('经历独词', []);
  await verify('修改后经历');
  assert.equal(snapshots, 1);
  assert.equal(await page.locator('#wall .card').count(), 0);
  await mutate(workPath, 'DELETE');
  await verify('新标题', []);
  await mutate('/api/undo', 'POST', {});
  await verify('新标题');
  const {work: other} = await post('/api/works', {title:'另一窗口新增'});
  await mutate(`${workPath}/rating`, 'POST', {score:8});
  assert.equal(snapshots, 4);
  await verify('另一窗口新增', [other.id]);
  await mutate(seriesPath + '/members', 'POST', {workIds:[other.id]});
  await verify('改名新词', [work.id, other.id], [extra.id]);
  await mutate(seriesPath, 'PATCH', {name:'待撤销的系列名'});
  assert.deepEqual(await ids('work'), []);
  await verify('待撤销的系列名', [work.id, other.id], [extra.id]);
  await mutate('/api/undo', 'POST', {});
  assert.deepEqual(await ids('work'), []);
  assert.deepEqual(await ids('series'), []);
  await verify('改名新词', [work.id, other.id], [extra.id]);
  await verify('主系列独词', [work.id], [main.id]);
  await mutate(seriesPath + '/members/' + other.id, 'DELETE');
  await verify('改名新词', [work.id], [extra.id]);

  const works = Array.from({length:8}, (_, index) => ({id:`w${index}`, title:`批量词${index}`, rating:index,
    category:index < 2 ? 'book' : 'movie', createdAt:index ? '2000-01-01' : new Date().getFullYear() + '-01-01',
    experiences:index ? [] : [{status:'completed', date:'2025-01-01'}]}));
  const series = Array.from({length:4}, (_, index) => ({id:`s${index}`, name:`批量词系列${index}`}));
  await mutate('/api/import', 'POST', {mode:'replace', data:{version:2,works,series}});
  await verify('新标题', []);
  await verify('批量词', works.map(w => w.id), series.map(s => s.id));
  assert.match(await drop.locator('[data-drop-all]').innerText(), /8 部/);
  await input.press('ArrowDown');
  assert.equal(await drop.locator('.is-active').getAttribute('data-drop-id'), 's0');
  await input.press('ArrowUp');
  assert.equal(await drop.locator('.is-active').getAttribute('data-drop-ext'), '1');
  await input.press('ArrowUp');
  await input.press('Enter');
  const wallIds = () => page.locator('#wall [data-id]').evaluateAll(nodes => nodes.map(node => node.dataset.id));
  assert.equal((await wallIds()).length, 8);
  await page.click('#tabs [data-cat="book"]');
  await page.selectOption('#sortSelect', 'scoreDesc');
  assert.deepEqual(await wallIds(), ['w1','w0']);
  await page.click('#statusChips [data-status="completed"]');
  assert.deepEqual(await wallIds(), ['w0']);
  await page.click('#statusChips [data-status="all"]');
  await page.selectOption('#timeSelect', 'y');
  assert.deepEqual(await wallIds(), ['w0']);
  await page.selectOption('#timeSelect', 'all');
  await page.click('#tabs [data-cat="all"]');
  await page.click('#navHome');
  const backup = await page.evaluate(() => S.backups.find(item => item.kind === 'write'));
  await mutate('/api/backups/restore', 'POST', {kind:'write',name:backup.name,confirm:'恢复'});
  assert.equal(await page.isDisabled('#undoBtn'), true);
  await verify('批量词', []);
  await verify('改名新词', [work.id], [extra.id]);
  await mutate(seriesPath, 'DELETE');
  assert.equal(await page.isEnabled('#undoBtn'), true);
  await verify('改名新词', []);
  await verify('主系列独词', [work.id], [main.id]);
  await input.press('ArrowDown');
  await input.press('ArrowDown');
  await input.press('Enter');
  await page.waitForFunction(() => document.querySelector('#immersiveTitle')?.textContent === '新标题');
  await page.click('[data-im-action="close"]');
  await page.waitForSelector('#immersiveRoot', {state:'hidden'});
  await mutate('/api/clear-data', 'POST', {confirm:'清空全部'});
  assert.deepEqual(await page.evaluate(() => [S.backups.length,S.undoAvailable]), [0,false]);
  await verify('主系列独词', []);
  assert.equal(await page.evaluate(id => findWork(id), work.id), undefined);
  assert.equal(await page.evaluate(id => seriesById(id), main.id), null);
  const {series: linked} = await page.evaluate(() => api('/api/series', {method:'POST',body:{name:'新建系列'}}));
  const beforeCreate = snapshots;
  const created = await page.evaluate(id => api('/api/works', {
    method:'POST', body:{title:'新入库', category:'book', seriesLinks:[{id}]},
  }), linked.id);
  assert.equal(snapshots, beforeCreate);
  await verify('新建系列', [created.work.id], [linked.id]);
  assert.equal(await page.textContent('#sidebarArchiveSummary'), '1 件收藏 · 1 个系列');
  await page.route('**/api/bootstrap', route => route.abort(), {times:1});
  await mutate('/api/works/' + created.work.id, 'DELETE');
  assert.equal(await page.isVisible('#syncNotice'), true);
  assert.equal(await page.textContent('#sidebarArchiveSummary'), '0 件收藏 · 1 个系列');
  assert.equal(await page.evaluate(id => seriesById(id).memberCount, linked.id), 0);
  await verify('新建系列', [], [linked.id]);
  await page.click('#syncRetry');
  await page.waitForSelector('#syncNotice', {state:'hidden'});
  await verify('新入库', []);
  console.log('PASS：本地搜索字段与作品 ID、截断、键盘、筛选排序、局部编辑、多系列、跨窗口、删除、撤销、导入与恢复、新建及删除失联重试');
}

async function checkSeriesCreate(page, url) {
  const origin = new URL(url).origin;
  const create = origin + '/api/series', bootstrap = origin + '/api/bootstrap';
  const isCreate = request => request.method() === 'POST' && request.url() === create;
  const drain = () => page.evaluate(() => dataQueue(() => {}));
  const read = async () => {
    // 独立回读临时档案，不计入页面的刷新请求。每日备份和恢复前快照不参与撤销。
    const data = await (await page.request.get(bootstrap)).json();
    assert.equal(data.dataState, 'normal');
    return {series:data.series.map(s => [s.id, s.name]), revision:data.revision, undo:data.undoAvailable,
      writes:data.backups.filter(item => item.kind === 'write').map(item => item.name)};
  };
  const open = async name => {
    await page.click('#newSeriesBtn');
    await page.fill('#nsName', name);
  };
  const save = page.locator('#seriesSave');
  let posts = 0, reads = 0;
  page.on('request', request => {
    if (isCreate(request)) posts++;
    if (request.method() === 'GET' && request.url() === bootstrap) reads++;
  });
  for (const scenario of ['连点', '只关', '重开', '拒写', '同步失败']) {
    await page.goto(origin);
    await page.waitForFunction(() => document.querySelector('#newSeriesBtn').onclick);
    await page.click('#navSeries');
    const name = scenario + 'A';
    await open(name);
    const before = await read();
    assert.deepEqual([before.series, before.writes, before.undo], [[], [], false]);
    posts = reads = 0;
    if (scenario === '拒写') {
      // 仅把第一次转发的名称置空，由临时服务在写入前明确拒绝。
      await page.route(create, async route => {
        const response = await route.fetch({postData:{name:''}});
        await route.fulfill({response});
      }, {times:1});
      const rejected = page.waitForResponse(response => isCreate(response.request()));
      await save.click();
      assert.equal((await rejected).status(), 400);
      await drain();
      assert.deepEqual(await read(), before);
      assert.equal(await page.inputValue('#nsName'), name);
      assert.ok(await save.isVisible() && await save.isEnabled());
    }
    if (scenario === '同步失败') {
      await page.route(bootstrap, route => route.fulfill({status:503, json:{ok:false}}), {times:1});
    }
    // 暂扣首个成功响应。先确认 A 已落盘，用户才关闭弹窗或换一份草稿。
    let capture;
    const intercepted = new Promise(resolve => { capture = resolve; });
    await page.route(create, route => capture(route), {times:1});
    const [route] = await Promise.all([intercepted, page.waitForRequest(isCreate),
      scenario === '连点' ? save.dblclick() : save.click()]);
    const response = await route.fetch();
    const {ok, series} = await response.json();
    assert.ok(ok && series.id);
    const written = await read();
    assert.deepEqual(written.series, [[series.id, name]]);
    assert.equal(written.writes.length, 1);
    assert.equal(written.undo, true);
    const closed = scenario === '只关' || scenario === '重开';
    if (closed) await page.click('#seriesClose');
    if (scenario === '重开') {
      await open('草稿B');
      assert.ok(await save.isEnabled());
    }
    await route.fulfill({response});
    await drain();
    assert.equal(posts, scenario === '拒写' ? 2 : 1, `${scenario}：创建请求数`);
    assert.equal(await page.isVisible('#immersiveRoot'), !closed, `${scenario}：跳转详情`);
    assert.equal(await page.isVisible('#seriesModal.show'), scenario === '重开');
    assert.deepEqual(await page.evaluate(() => S.series.map(s => s.id)), [series.id]);
    if (closed) assert.ok(await page.isVisible('#seriesView'));
    else assert.equal(await page.evaluate(() => history.state.archiveImmersive.seriesId), series.id);
    if (scenario === '重开') {
      assert.equal(await page.inputValue('#nsName'), '草稿B');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'nsName');
      assert.ok(await save.isEnabled());
      await page.fill('#nsName', '草稿B继续编辑');
      assert.equal(await page.inputValue('#nsName'), '草稿B继续编辑');
    }
    if (scenario === '同步失败') {
      assert.equal(reads, 1);
      await page.click('#immersiveRoot [data-im-action="close"]');
      assert.equal(await page.evaluate(() => S.syncPending), true);
      const retry = [];
      const record = request => {
        if (request.url().startsWith(origin + '/api/')) retry.push([request.method(), request.url()]);
      };
      page.on('request', record);
      await page.click('#syncRetry');
      await drain();
      page.off('request', record);
      assert.deepEqual(retry, [['GET', bootstrap]]);
      assert.deepEqual([posts, reads], [1, 2]);
      assert.ok(await page.isHidden('#syncNotice'));
      assert.equal(await page.evaluate(() => S.syncPending), false);
    }
    assert.deepEqual(await read(), written, `${scenario}：额外写入或快照`);
    const undo = await (await page.request.post(origin + '/api/undo', {data:{}})).json();
    assert.deepEqual([undo.ok, undo.remaining], [true, 0]);
    const restored = await read();
    assert.deepEqual([restored.series, restored.writes, restored.undo], [[], [], false]);
  }
  console.log('PASS：新建系列连点、保存时关闭与重开、拒写重试、重新同步及一次撤销');
}

async function checkImages(page, url) {
  await page.goto(new URL(url).origin);
  const results = await page.evaluate(async () => {
    const canvas = document.createElement('canvas');
    canvas.width = 640;
    canvas.height = 360;
    const ctx = canvas.getContext('2d');
    async function upload(color) {
      ctx.fillStyle = color;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      const body = await new Promise(resolve => canvas.toBlob(resolve));
      const response = await fetch('/api/backgrounds/local', {method:'POST', body});
      return (await response.json()).image.url;
    }
    const urls = [await upload('teal'), await upload('orange')];
    const src = new URL(urls[0], location.href).href;
    for (let i = 0; i < 2; i++) {
      const response = await fetch(src);
      await response.arrayBuffer();
    }
    const controller = ArchiveV2.seriesImmersive.createBackgrounds();
    const seen = [];
    await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('local slideshow stalled')), 9000);
      controller.start({immersiveBackgroundUrls:urls}, [], img => {
        seen.push([controller.current().sharedUrl, img?.naturalWidth]);
        if (seen.length === 2) {
          clearTimeout(timeout);
          resolve();
        }
      }, {immersive_background_interval:3});
    });
    controller.cancel();
    const sizes = performance.getEntriesByName(src).filter(entry => entry.initiatorType === 'fetch').map(entry => entry.transferSize);
    return {urls, seen, sizes};
  });
  assert.deepEqual(results.seen, results.urls.map(src => [src, 640]));
  assert.ok(results.sizes[0] > 0);
  assert.equal(results.sizes[1], 0);
  console.log(`PASS：本地背景两次读取传输 ${results.sizes.join(' / ')} 字节，系列轮播保留相对地址`);
}

async function checkManualAndDates(page, url) {
  const origin = new URL(url).origin;
  await page.clock.setFixedTime(new Date('2026-04-12T00:30:00+08:00'));
  const works = ['2025-04-11','2025-04-12'].map((day,i) => ({id:`m${i}`,title:`测试 ${day}`,category:'game',
    createdAt:day+'T20:00:00',rating:7,ratingHistory:[{date:'2020-01-02',score:7,reason:'导入初评'}]}));
  const response = await page.request.post(origin+'/api/import', {data:{mode:'replace',data:{works}}});
  assert.equal(response.status(),200);
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.click('#navArchive');
  await page.selectOption('#timeSelect','m12');
  assert.deepEqual(await page.locator('#wall [data-id]').evaluateAll(cards=>cards.map(card=>card.dataset.id)),['m1']);
  await page.click('#wall [data-id="m1"]');
  assert.equal(await page.textContent('.im-rating-history time'),'2020-01-02');
  await page.click('[data-im-action="close"]');
  await page.waitForSelector('#immersiveRoot',{state:'hidden'});
  await page.click('#addBtn');
  await page.click('#addManual');
  assert.equal(await page.inputValue('#fCategory'),'');
  await page.fill('#fTitle','手填游戏');
  await page.click('#saveWork');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'fCategory');
  await page.selectOption('#fCategory','book');
  await page.selectOption('#fFirstStatus','completed');
  await page.fill('#fFirstContent','一周目');
  await page.selectOption('#fCategory','game');
  assert.equal(await page.inputValue('#fTitle'),'手填游戏');
  assert.equal(await page.textContent('#fFirstStatus option:checked'),'已通关');
  await page.click('#saveWork');
  await page.waitForFunction(()=>document.querySelector('#immersiveTitle')?.textContent==='手填游戏');
  const work=(await (await page.request.get(origin+'/api/bootstrap')).json()).works.at(-1);
  assert.deepEqual([work.category,work.status,work.experiences[0].content],['game','completed','一周目']);
  console.log('PASS：香港时区最近十二个月边界、旧评分日期、手动入库分类及状态切换');
}

async function checkMusic(page, url) {
  const origin = new URL(url).origin;
  // 只在本机生成三秒静音 WAV，由 Edge 的原生音频元素播放。
  const wave = Buffer.alloc(44 + 3 * 8000 * 2);
  wave.write('RIFF'); wave.writeUInt32LE(wave.length-8,4); wave.write('WAVEfmt ',8);
  wave.writeUInt32LE(16,16); wave.writeUInt16LE(1,20); wave.writeUInt16LE(1,22);
  wave.writeUInt32LE(8000,24); wave.writeUInt32LE(16000,28); wave.writeUInt16LE(2,32);
  wave.writeUInt16LE(16,34); wave.write('data',36); wave.writeUInt32LE(wave.length-44,40);
  await page.route('https://example.org/*.wav', route=>route.fulfill({contentType:'audio/wav',body:wave}));
  for (const title of ['甲','乙']) {
    const response = await page.request.post(origin+'/api/works',{data:{title,category:'game',
      bgm:{title:`乐曲${title}`,src:`https://example.org/${title==='甲'?'a':'b'}.wav`}}});
    assert.equal(response.status(),200);
  }
  await page.goto(origin);
  await page.waitForFunction(()=>document.querySelector('#musicOpenBtn').onclick);
  await page.click('#musicOpenBtn');
  await page.fill('#musicSearch','乐曲乙');
  const snapshot=()=>page.evaluate(()=>audioPlayer.snapshot());
  assert.equal((await snapshot()).mode,'immersive');
  assert.equal((await snapshot()).track,null);
  await page.click('#musicStart');
  await page.waitForFunction(()=>audioPlayer.snapshot().state==='playing');
  const playing=await snapshot();
  assert.deepEqual([playing.mode,playing.track.title,playing.queueCount],['global','乐曲乙',1]);
  await page.click('#musicStart');
  assert.equal((await snapshot()).state,'playing');
  await page.click('#audioPlayer [data-player-action="toggle"]');
  assert.equal((await snapshot()).state,'paused');
  await page.click('#musicStart');
  await page.waitForFunction(()=>audioPlayer.snapshot().state==='playing');
  await page.fill('#musicSearch','');
  await page.click('[data-audio-mode="playlist"]');
  await page.waitForFunction(()=>document.querySelector('#immersiveTitle')?.textContent==='乙');
  await page.click('#musicClose');
  await page.waitForFunction(()=>document.querySelector('#immersiveTitle')?.textContent==='甲' && audioPlayer.snapshot().state==='playing');
  console.log('PASS：原生音频播放、按搜索结果播放全部、暂停与恢复、歌单沉浸自动切换');
}

async function checkEditor(page, url) {
  const origin = new URL(url).origin;
  const tmdb = (title, id) => ({title, source: {name:'tmdb', url:`https://www.themoviedb.org/movie/${id}`}});
  const first = tmdb('原电影', 101), second = tmdb('已有电影', 202);
  for (const json of [first, second]) {
    const response = await page.request.post(origin + '/api/tmdb/import', {data:{json, rating:8}});
    assert.equal(response.status(), 200);
  }
  const works = async () => (await (await page.request.get(origin + '/api/bootstrap')).json()).works;
  const [original] = await works();
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.click('#addBtn');
  await page.click('#addBody [data-cat="movie"]');
  await page.fill('#addLink', JSON.stringify(first));
  await page.click('#parseLink');
  await page.click('#tmdbUse');
  await page.click('#addBack2');
  assert.equal(await page.locator('#tmdbUse').count(), 0);
  await page.fill('#addKeyword', '关键词');
  await page.click('#addBody [data-src="douban"]');
  assert.equal(await page.inputValue('#addKeyword'), '关键词');
  await page.click('#addBack');
  await page.click('#addBody [data-cat="book"]');
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/web-import', async route => {
    await pending;
    await route.fulfill({json:{ok:true, draft:{title:'过期结果'}}});
  });
  await page.fill('#addLink', 'https://example.org/slow');
  const started = page.waitForRequest('**/api/web-import');
  await page.click('#parseLink');
  await started;
  await page.click('#addManual');
  await page.fill('#fTitle', '手动新作');
  release();
  await page.fill('#fRating', '11');
  await page.click('#saveWork');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'fRating');
  await page.fill('#fRating', '8.5');
  await page.route('**/api/works', route => route.fulfill({json:{ok:false, error:'请重试'}}), {times:1});
  const failedSave = page.waitForResponse('**/api/works');
  await page.click('#saveWork');
  await failedSave;
  await page.waitForFunction(() => !document.querySelector('#addFoot').inert);
  assert.equal(await page.textContent('#saveWork'), '保存入库');
  assert.equal((await works()).length, 2);
  await page.click('#saveWork');
  await page.waitForSelector('#immersiveTitle');
  const saved = await works();
  assert.equal(saved.length, 3);
  assert.equal(saved[2].title, '手动新作');
  assert.equal(saved[2].rating, 8.5);
  assert.equal(saved[2].source.name, 'manual');
  assert.equal(saved[2].category, 'book');
  await page.click('[data-im-action="close"]');
  await page.waitForSelector('#immersiveRoot', {state:'hidden'});
  await page.click('#navArchive');
  const edit = async (id = original.id) => {
    await page.click(`#wall [data-id="${id}"]`);
    await page.click('[data-im-action="edit"]');
    await page.click('[data-edit-tab="refill"]');
  };
  await edit();
  await page.fill('#rfLink', JSON.stringify(second));
  await page.click('#rfParse');
  await page.waitForSelector('#tmdbOpenMatch');
  assert.equal(await page.locator('#tmdbMerge,#tmdbOverwrite').count(), 0);
  await page.click('#tmdbOpenMatch');
  await page.click('#confirmOk');
  await page.waitForFunction(() => document.querySelector('#immersiveTitle')?.textContent === '已有电影');
  assert.deepEqual(await works(), saved);
  await page.click('[data-im-action="close"]');
  await page.waitForSelector('#immersiveRoot', {state:'hidden'});
  await edit();
  await page.fill('#rfLink', JSON.stringify(tmdb('新电影', 303)));
  await page.click('#rfParse');
  await page.click('#tmdbOverwrite');
  await page.click('#confirmCancel');
  assert.deepEqual(await works(), saved);
  await page.click('#tmdbOverwrite');
  await page.click('#confirmOk');
  await page.waitForSelector('#addModal', {state:'hidden'});
  const updated = await works();
  assert.equal(updated[0].source.id, '303');
  assert.equal(updated[0].rating, 8);
  assert.deepEqual(updated.slice(1), saved.slice(1));

  const novel = await page.request.post(origin + '/api/works', {data:{
    title:'原小说', category:'novel', rating:7.5, firstExperience:{status:'active',content:'第一章'},
  }});
  assert.equal(novel.status(), 200);
  const {work} = await novel.json();
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.click('#navArchive');
  await edit(work.id);
  await page.fill('#rfLink', JSON.stringify({
    title:'测试小说', category:'novel', source:{name:'youshu',url:'https://www.youshu.me/book/123'},
    ratingRef:8.3, ratingMeta:{source:'优书网',total:'53'},
  }));
  await page.click('#rfParse');
  await page.waitForSelector('#youshuOverwrite');
  assert.match(await page.textContent('#tmdbPreview'), /8\.3（53 人）/);
  await page.click('#youshuOverwrite');
  assert.equal(await page.inputValue('#fTitle'), '测试小说');
  assert.deepEqual((await works()).at(-1), work);
  await page.click('#saveWork');
  await page.waitForSelector('#addModal', {state:'hidden'});
  const current = (await works()).at(-1);
  assert.deepEqual([current.source.name,current.ratingRef,current.ratingMeta], ['youshu',8.3,{source:'优书网',total:53}]);
  assert.equal(current.rating, 7.5);
  assert.deepEqual(current.ratingHistory, work.ratingHistory);
  assert.deepEqual(current.experiences, work.experiences);
  console.log('PASS：重新搜索、来源切换、延迟解析、手动入库、冲突跳转、确认换绑与优书网来源评分');
}

async function checkExperiences(page, url) {
  const origin = new URL(url).origin;
  const post = async (path, data) => (await page.request.post(origin + path, {data})).json();
  const {work} = await post('/api/works', {title:'作品甲', category:'book', firstExperience:{date:'2021-02-03', status:'active', content:'错字'}});
  const other = (await post('/api/works', {title:'作品乙'})).work;
  const {series} = await post('/api/series', {name:'测试系列'});
  await post(`/api/series/${series.id}/members`, {workIds:[work.id]});
  await post(`/api/series/${series.id}/experience`, {date:'2021-02-01', content:'系列记录'});
  let snapshots = 0;
  page.on('request', request => { if (request.url().endsWith('/api/bootstrap')) snapshots++; });
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.locator('#searchInput').pressSequentially('作品甲');
  assert.equal(await page.locator('#wall .card').count(), 0);
  await page.press('#searchInput', 'Enter');
  assert.equal(await page.locator('#wall .card').count(), 1);
  await page.fill('#searchInput', '');
  const otherCard = await page.locator(`#wall [data-id="${other.id}"]`).elementHandle();
  await page.click(`#wall [data-id="${work.id}"]`);
  const edit = '[data-im-action="edit-experience"]';
  await page.click(edit);
  assert.equal(await page.inputValue('#experienceContent'), '错字');
  await page.fill('#experienceContent', '取消修改');
  await page.keyboard.press('Escape');
  await page.click(edit);
  assert.equal(await page.inputValue('#experienceContent'), '错字');
  await page.fill('#experienceContent', '已经读完');
  await page.selectOption('#experienceStatus', 'completed');
  const save = async () => {
    await page.click('#experienceSave');
    await page.waitForSelector('#experienceModal', {state:'hidden'});
  };
  await save();
  assert.equal(await page.textContent('.im-record p'), '已经读完');
  assert.equal(await page.textContent('.im-record time'), '2021-02-03');
  assert.equal(await page.evaluate(() => S.series[0].completedCount), 1);
  await page.click('[data-im-action="close"]');
  await page.waitForSelector('#immersiveRoot', {state:'hidden'});
  assert.equal(await otherCard.evaluate(node => node.isConnected), true);
  assert.equal(await page.getAttribute(`#wall [data-id="${work.id}"] .exhibit-status`, 'data-status'), 'completed');
  await page.click('#navJourney');
  await page.click('[data-edit-record]');
  await page.selectOption('#experienceStatus', 'active');
  await save();
  assert.equal(snapshots, 1);
  await page.click('#navHome');
  assert.match(await page.innerText('#homeHero'), /作品甲/);
  await page.click('#navSeries');
  await page.click(`[data-collection-series="${series.id}"]`);
  await page.click('[data-im-action="manage-series"]');
  await page.click('[data-series-tab="rating"]');
  await page.click('[data-sedit]');
  await page.fill('#experienceContent', '改过的系列记录');
  await save();
  assert.equal(await page.textContent('.tl-body'), '改过的系列记录');
  assert.equal(snapshots, 1);
  await page.click('#toast .toast-undo');
  await page.waitForFunction(() => document.querySelector('.tl-body')?.textContent === '系列记录');
  assert.equal(snapshots, 2);
  await post('/api/works', {title:'另一个窗口新增'});
  await page.click('[data-sedit]');
  await page.fill('#experienceContent', '第二次修改');
  await save();
  assert.equal(snapshots, 3);
  assert.equal(await page.evaluate(() => S.works.length), 3);
  await page.click('[data-sedit]');
  const record = await page.evaluate(() => S.series[0].experiences[0]);
  const endpoint = `${origin}/api/series/${series.id}/experience/${record.id}`;
  const external = await page.request.patch(endpoint, {data:{content:'另一窗口的修改'}});
  assert.equal(external.status(), 200);
  await page.fill('#experienceContent', '本窗口的草稿');
  await page.click('#experienceSave');
  await page.waitForSelector('#experienceError:not(:empty)');
  assert.equal(await page.inputValue('#experienceContent'), '本窗口的草稿');
  await page.fill('#experienceContent', record.content);
  await page.selectOption('#experienceStatus', 'active');
  await save();
  assert.equal(await page.textContent('.tl-body'), '另一窗口的修改');
  assert.equal(await page.evaluate(() => S.series[0].experiences[0].status), 'active');
  console.log('PASS：经历修改、取消、撤销、系列进度、局部刷新与跨窗口同步');
}

async function checkBackup(page, url) {
  const origin = new URL(url).origin;
  const create = title => page.request.post(origin + '/api/works', {data:{title, category:'book'}});
  await create('备份时的作品');
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.click('#menuBtn');
  const jsonDownload = page.waitForEvent('download');
  await page.click('#expJson');
  const jsonFile = await jsonDownload;
  const jsonBytes = await require('node:fs/promises').readFile(await jsonFile.path());
  assert.equal(JSON.parse(jsonBytes).works[0].title, '备份时的作品');
  const jsonUpload = page.waitForResponse('**/api/import');
  await page.setInputFiles('#impFile', {name:'export.json', mimeType:'application/json', buffer:jsonBytes});
  assert.equal((await (await jsonUpload).json()).count, 1);
  await page.waitForFunction(() => !document.querySelector('#impFile').disabled);
  await page.route('**/api/backups', route => route.abort(), {times:1});
  await page.click('#settingsClose');
  await page.click('#menuBtn');
  await page.waitForSelector('#backupRetry:visible');
  assert.equal(await page.locator('#backupList [data-rkind="daily"]').count(), 1);
  await page.click('#backupRetry');
  await page.waitForSelector('#backupRetry', {state:'hidden'});
  const download = page.waitForEvent('download');
  await page.click('#expZip');
  const file = await download;
  const backup = {name:'backup.zip', mimeType:'application/zip', buffer:await require('node:fs/promises').readFile(await file.path())};
  await create('备份之后的作品');
  const upload = async (mode, data) => {
    await page.selectOption('#impMode', mode);
    const pending = page.waitForResponse('**/api/import');
    await page.setInputFiles('#impFile', data);
    if (mode === 'replace') await page.click('#confirmOk');
    const response = await pending;
    assert.equal(response.request().headers()['content-type'], 'application/zip');
    await page.waitForFunction(() => !document.querySelector('#impFile').disabled);
    return response.json();
  };
  assert.equal((await upload('merge', {...backup, buffer:Buffer.from('bad')})).ok, false);
  let continueUpload;
  const paused = new Promise(resolve => { continueUpload = resolve; });
  await page.route('**/api/import', async route => {
    await paused;
    await route.continue();
  }, {times:1});
  const uploading = upload('merge', backup);
  try {
    await page.waitForSelector('#importStatus:visible');
    await page.click('#settingsClose');
    await page.click('#menuBtn');
    await page.waitForSelector('#importStatus:visible');
    assert.equal(await page.isDisabled('#impFile'), true);
    assert.equal(await page.isDisabled('#impMode'), true);
  } finally {
    continueUpload();
  }
  assert.equal((await uploading).count, 2);
  assert.equal(await page.isHidden('#importStatus'), true);
  assert.equal(await page.isHidden('#backupRetry'), true);
  assert.equal((await upload('replace', backup)).count, 1);
  const snapshot = await (await page.request.get(origin + '/api/bootstrap')).json();
  assert.deepEqual(snapshot.works.map(work => work.title), ['备份时的作品']);
  assert.equal(snapshot.undoAvailable, true);

  await page.click('#backupList [data-rkind="daily"]');
  await page.waitForSelector('#confirmModal.show');
  assert.match(await page.textContent('#confirmMessage'), /恢复后只能撤销此后的修改/);
  await create('预览后另一窗口新增的作品');
  const conflict = page.waitForResponse('**/api/backups/restore');
  await page.click('#confirmOk');
  const rejected = await conflict;
  assert.equal(rejected.status(), 409);
  assert.match((await rejected.json()).error, /重新预览/);
  const refreshed = await (await page.request.get(origin + '/api/bootstrap')).json();
  assert.equal(refreshed.works.length, 2);
  assert.ok(!refreshed.backups.some(item => item.kind === 'pre-restore'));
  await page.click('#backupList [data-rkind="daily"]');
  await page.waitForSelector('#confirmModal.show');
  assert.match(await page.textContent('#confirmMessage'), /当前档案：2 部作品/);
  const restored = page.waitForResponse('**/api/backups/restore');
  await page.click('#confirmOk');
  assert.equal((await (await restored).json()).count, 1);
  await page.waitForSelector('#backupList [data-rkind="pre-restore"]');
  assert.equal(await page.isDisabled('#undoBtn'), true);
  const writeCount = () => page.locator('#backupList [data-rkind="write"]').count();
  const before = await writeCount();
  const importRecords = async text => {
    await page.fill('#recPaste', text);
    const pending = page.waitForResponse('**/api/import-records');
    await page.click('#recImport');
    const result = await (await pending).json();
    await page.evaluate(() => dataQueue(() => {}));
    return result;
  };
  await page.click('#recPasteBtn');
  const repeated = await importRecords('标题,分类\n备份时的作品,出版书');
  assert.deepEqual([repeated.created,repeated.updated,repeated.experiences], [0,0,0]);
  assert.equal(await page.isDisabled('#undoBtn'), true);
  assert.equal(await writeCount(), before);
  const records = '标题,分类,经历日期,经历状态,经历内容\n作品甲,游戏,2024/5/1,在玩,记录\n作品甲,游戏,2024/5/1,已通关,记录';
  const added = await importRecords(records);
  assert.deepEqual([added.created,added.experiences], [1,2]);
  assert.equal(await page.isEnabled('#undoBtn'), true);
  await page.waitForFunction(n => document.querySelectorAll('#backupList [data-rkind="write"]').length === n, before + 1);
  assert.equal(await page.evaluate(() => S.works.at(-1).status), 'completed');
  await page.click('#wipeAll');
  assert.equal(await page.isDisabled('#confirmOk'), true);
  await page.fill('#confirmInput', '清空全部');
  const cleared = page.waitForResponse('**/api/clear-data');
  await page.click('#confirmOk');
  const result = await (await cleared).json();
  assert.equal(result.cleared.works, 2);
  assert.equal(result.cleared.backups, before + 3);
  await page.waitForSelector('#settingsModal', {state:'hidden'});
  assert.equal(await page.isDisabled('#undoBtn'), true);
  await page.reload();
  await page.waitForFunction(() => document.querySelector('#menuBtn').onclick);
  await page.click('#menuBtn');
  await page.waitForSelector('#backupList .muted-note');
  assert.equal(await page.isDisabled('#undoBtn'), true);
  let releaseSave;
  const hold = new Promise(resolve => { releaseSave = resolve; });
  await page.route('**/api/settings', async route => {
    const saved = await route.fetch();
    await hold;
    await route.fulfill({response:saved});
  }, {times:1});
  await page.fill('#setKeep', '37');
  const pending = page.waitForRequest('**/api/settings');
  await page.click('#saveSettings');
  try {
    await pending;
    assert.equal(await page.isDisabled('#saveSettings'), true);
    await page.click('#settingsClose');
    await page.click('#menuBtn');
    await page.fill('#setKeep', '43');
  } finally {
    releaseSave();
  }
  await page.evaluate(() => dataQueue(() => {}));
  assert.equal(await page.evaluate(() => S.settings.backup_keep), 37);
  assert.equal(await page.isVisible('#settingsModal'), true);
  assert.equal(await page.inputValue('#setKeep'), '43');
  assert.equal(await page.isEnabled('#saveSettings'), true);
  await page.click('#saveSettings');
  await page.waitForSelector('#settingsModal', {state:'hidden'});
  assert.equal(await page.evaluate(() => S.settings.backup_keep), 43);
  console.log('PASS：JSON 与完整 ZIP、快照清单重试、导入中重开设置、损坏包重试、合并与覆盖、跨窗口恢复冲突、撤销边界、重复导入、清空确认及保存中重开设置');
}

async function main() {
  const browser = await chromium.launch({channel:'msedge', headless:true});
  try {
    const suites = {
      phase1: ['phase1', checkPage],
      narrow: ['phase1', (page, url) => checkPage(page, url + '?narrow')],
      phase2: ['phase2', (page, url) => checkPage(page, url + '?matrix')],
      backgrounds: ['backgrounds', checkPage],
      images: ['phase1', checkImages],
      search: ['phase1', checkSearch],
      'local-search': ['phase1', checkLocalSearch],
      series: ['series', checkPage],
      'series-create': ['phase1', checkSeriesCreate],
      editor: ['phase1', checkEditor],
      manual: ['phase1', checkManualAndDates],
      music: ['phase1', checkMusic],
      experiences: ['phase1', checkExperiences],
      backup: ['phase1', checkBackup],
    };
    const selected = process.argv.length > 2 ? process.argv.slice(2) : Object.keys(suites);
    const results = await Promise.allSettled(selected.map(name => runFixture(browser, ...suites[name])));
    for (const [index, result] of results.entries()) {
      if (result.status === 'rejected') {
        console.error(selected[index], result.reason);
        process.exitCode = 1;
      }
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
