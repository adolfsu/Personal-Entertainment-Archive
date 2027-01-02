// Run with Node and Playwright. PEA_PLAYWRIGHT and PEA_PYTHON override module and Python paths.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { chromium } = require(process.env.PEA_PLAYWRIGHT || 'playwright');

async function runFixture(browser, name, check) {
  const script = path.join(__dirname, `run_browser_${name}.py`);
  const sources = [checkSourceCategory, checkSourceHealth, checkSourceMerge, checkTmdbApi, checkDoubanGame];
  const child = spawn(process.env.PEA_PYTHON || 'python', ['-B', '-X', 'utf8', script], {
    windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PEA_BROWSER_AUTOMATED: '1', PEA_SEARCH_FIXTURE: check === checkSearch ? '1' : '',
      PEA_TMDB_READ_TOKEN: '', PEA_PROVIDER_CONFIG_DIR: path.join(os.tmpdir(), 'config'),
      PEA_UPSCALE_FIXTURE: check === checkUpscale ? '1' : '',
      PEA_EXCHANGE_FIXTURE: check === checkExchange ? '1' : '',
      PEA_SOURCE_FIXTURE: sources.includes(check) ? check.name : '' },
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
    if (check === checkWorkUI || check === checkSettingsUI || check === checkExchange || check === checkUpscale) {
      const origin = new URL(url).origin;
      await page.context().route('**/*', route => {
        if (new URL(route.request().url()).origin === origin) return route.continue();
        errors.push('界面测试意外离开临时服务');
        return route.abort();
      });
    }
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

// 来源组共用真实首页与隔离服务。只在 Python 夹具替换上游响应，不改浏览器 API 结果。
async function sourcePage(page, url) {
  const origin = new URL(url).origin;
  const read = async () => {
    const data = await (await page.request.get(origin + '/api/bootstrap')).json();
    assert.equal(data.dataState, 'normal');
    return {revision:data.revision, works:data.works, undo:data.undoAvailable,
      writes:data.backups.filter(b => b.kind === 'write').map(b => b.name)};
  };
  const calls = [];
  page.on('request', request => {
    if (request.url().startsWith(origin + '/api/')) calls.push(new URL(request.url()).pathname);
  });
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#searchInput').oninput);
  const search = async keyword => {
    await page.fill('#searchInput', keyword);
    await page.click('#searchExternalBtn');
    await page.waitForSelector('#searchExternalBtn[aria-busy]', {state:'detached'});
  };
  const settings = async () => {
    await page.click('#menuBtn');
    await settingsTab(page, 'network');
    await page.click('#sourcePanel > summary');
    await page.waitForSelector('#tmdbOptions:enabled');
    await page.waitForSelector('#sourceHealthList [data-provider="douban"]');
  };
  return {read, calls, search, settings};
}

async function checkSourceCategory(page, url) {
  const {read, calls, search} = await sourcePage(page, url);
  const before = await read();
  await search('加地秀树');
  const drop = page.locator('#searchDropdown');
  assert.deepEqual(await drop.locator('.ext-year').allTextContents(), ['2016','2017']);
  assert.deepEqual(await drop.locator('.ext-cat-badge').allTextContents(), ['影视剧','影视剧']);
  for (const key of ['anime','manga']) {
    await drop.locator(`[data-ext-cat="${key}"]`).click();
    assert.equal(await drop.locator('.ext-item').count(), 0);
  }
  await drop.locator('[data-ext-cat="movie"]').click();
  const resolved = page.waitForRequest('**/api/resolve');
  await drop.locator('[data-ext-add]').last().click();
  const {category, ref} = (await resolved).postDataJSON();
  assert.deepEqual([category,ref.id,ref.kind], ['movie','90002017','movie']);
  assert.equal(await page.inputValue('#fYear'), '2017');
  assert.deepEqual(await read(), before);
  await page.click('#saveWork');
  await page.waitForSelector('#addModal', {state:'hidden'});
  const saved = await read();
  assert.equal(saved.works.length, 1);
  const [work] = saved.works;
  assert.deepEqual([work.category,work.title,work.source.name,work.source.id], ['movie','加地秀树','douban','90002017']);
  assert.equal(saved.writes.length, 1);
  await page.goto(new URL(url).origin);
  await page.waitForFunction(() => document.querySelector('#searchInput').oninput);
  await search('加地秀树');
  assert.match(await drop.locator('.ext-item').first().innerText(), /同名候选/);
  assert.match(await drop.locator('.ext-item').last().innerText(), /已在库中/);
  assert.equal(calls.filter(path => path === '/api/works').length, 1);
  console.log('PASS：加地秀树两季只列影视，按所选 ID 入库且不误认同名季');
}

async function checkSourceHealth(page, url) {
  const {read, calls, settings} = await sourcePage(page, url);
  const before = await read();
  assert.ok(!calls.includes('/api/sources/health'));
  const query = keyword => page.evaluate(keyword => api('/api/search', {method:'POST', body:{
    category:'movie', source:'douban', keyword,
  }}), keyword);
  for (let i = 1; i <= 3; i++) {
    await query('模拟超时');
    const status = await (await page.request.get(new URL(url).origin + '/api/sources/health')).json();
    const row = status.providers.find(provider => provider.source === 'douban');
    assert.equal(row.consecutiveFailures, i);
    assert.equal(row.alert, i === 3);
    assert.ok(!JSON.stringify(row).includes('模拟超时'));
  }
  await settings();
  const record = page.locator('#sourceHealthList [data-provider="douban"]');
  assert.equal(await record.getAttribute('data-alert'), 'true');
  assert.deepEqual((await query('模拟空集合')).items, []);
  await page.click('#sourceHealthRefresh');
  await page.waitForSelector('[data-provider="douban"][data-alert="false"]');
  await page.click('#sourceHealthReset');
  await page.click('#confirmOk');
  await page.getByText('已清除诊断记录。', {exact:true}).waitFor();
  assert.deepEqual(await read(), before);
  assert.equal(calls.filter(path => path === '/api/bootstrap').length, 1);
  console.log('PASS：三次独立超时告警、合法空集合恢复、本机诊断清除不写档案');
}

async function checkSourceMerge(page, url) {
  const origin = new URL(url).origin;
  const create = await page.request.post(origin + '/api/works', {data:{category:'book', title:'我的书名', rating:7,
    firstExperience:{status:'active', content:'我的经历'}}});
  const {work} = await create.json();
  const {read, calls} = await sourcePage(page, url);
  const before = await read();
  await page.click('#navArchive');
  await page.click(`#wall [data-id="${work.id}"]`);
  await page.click('[data-im-action="edit"]');
  await page.click('[data-edit-tab="refill"]');
  await page.click('[data-rfsrc="douban"]');
  await page.fill('#rfKeyword', '图书回填');
  await page.click('#rfSearch');
  const pick = page.locator('#rfResults [data-rfi]').first();
  await pick.click();
  const field = key => page.locator(`#rfPreview [data-rf-field="${key}"]`);
  assert.equal(await field('title').isChecked(), false);
  assert.equal(await field('summary').isChecked(), true);
  await page.click('#rfCancel');
  assert.deepEqual(await read(), before);
  await pick.press('Enter');
  await field('title').check();
  await page.click('#rfDefaults');
  assert.equal(await field('title').isChecked(), false);
  const path = `/api/works/${work.id}/refill`;
  const saved = page.waitForResponse(origin + path);
  await page.click('#rfApply');
  assert.ok((await (await saved).json()).ok);
  await page.evaluate(() => dataQueue(() => {}));
  const after = await read();
  assert.equal(calls.filter(p => p === path).length, 1);
  assert.equal(after.writes.length, before.writes.length + 1);
  const [merged] = after.works;
  assert.deepEqual([merged.title,merged.summary,merged.rating,merged.ratingRef], ['我的书名','合成简介',7,8.5]);
  assert.deepEqual(merged.experiences, before.works[0].experiences);
  assert.equal(merged.provenance.refs[merged.provenance.fields.summary.ref].id, '90210');
  assert.ok((await (await page.request.post(origin + '/api/undo', {data:{}})).json()).ok);
  assert.deepEqual((await read()).works, before.works);
  console.log('PASS：回填预览、取消、保留手填及个人经历、采用字段归属和一次撤销');
}

async function checkTmdbApi(page, url) {
  const {read, calls, settings, search} = await sourcePage(page, url);
  const before = await read();
  const token = ['local-fixture', process.pid, Date.now()].join('-');
  await settings();
  assert.equal(await page.textContent('#tmdbCredential'), '未配置');
  assert.ok(await page.isDisabled('#tmdbTest'));
  await page.check('#tmdbEnabled');
  await page.check('#tmdbGlobalSearch');
  await page.selectOption('#tmdbHost', 'api.themoviedb.org');
  await page.fill('#tmdbToken', token);
  await page.click('#tmdbSave');
  await page.getByText('本次会话已配置', {exact:true}).waitFor();
  assert.equal(await page.inputValue('#tmdbToken'), '');
  await page.click('#tmdbTest');
  await page.getByText('连接成功。', {exact:true}).waitFor();
  await page.click('#settingsClose');
  await search('同名演示');
  const rows = page.locator('#searchDropdown .ext-item');
  assert.equal(await rows.count(), 2);
  const tv = rows.filter({hasText:'剧集'});
  const resolved = page.waitForRequest('**/api/resolve');
  await tv.locator('[data-ext-add]').click();
  const {ref} = (await resolved).postDataJSON();
  assert.deepEqual([ref.kind,ref.id], ['tv','101']);
  await page.click('#tmdbUse');
  assert.equal(await page.inputValue('#fTitle'), '同名演示');
  assert.deepEqual(await read(), before);
  await page.click('#saveWork');
  await page.waitForSelector('#addModal', {state:'hidden'});
  assert.deepEqual(calls.filter(p => ['/api/works','/api/tmdb/import'].includes(p)), ['/api/tmdb/import']);
  const saved = await read();
  assert.equal(saved.writes.length, 1);
  assert.deepEqual(saved.works.map(w => [w.source.name,w.source.type,w.source.id]), [['tmdb','tv','101']]);
  assert.ok(!JSON.stringify(saved).includes(token));
  await page.goto(new URL(url).origin);
  await page.waitForFunction(() => document.querySelector('#searchInput').oninput);
  await search('同名演示');
  assert.match(await tv.innerText(), /已在库中/);
  assert.doesNotMatch(await rows.filter({hasText:'电影'}).innerText(), /已在库中/);
  await settings();
  await page.click('#tmdbClear');
  await page.click('#confirmOk');
  await page.getByText('未配置', {exact:true}).first().waitFor();
  await page.waitForFunction(() => !S.categories.find(c => c.key === 'movie').sources.includes('tmdb'));
  assert.deepEqual(await read(), saved);
  console.log('PASS：本机合成令牌配置与清除，电影剧集同号区分，TMDB 专用预览和保存');
}

async function checkDoubanGame(page, url) {
  const {read, calls} = await sourcePage(page, url);
  const before = await read();
  await page.click('#addBtn');
  await page.click('#addBody [data-cat="game"]');
  await page.click('#gamePaste > summary');
  await page.fill('#gameRaw', '标题：合成游戏\n平台：PC / Switch 2\n豆瓣评分（10分制）：8.4\n评分人数：125');
  await page.click('#gamePreview');
  assert.equal(await page.inputValue('#fTitle'), '合成游戏');
  assert.match(await page.innerText('#gameFacts'), /未绑定条目/);
  assert.equal(await page.inputValue('#fRating'), '');
  assert.deepEqual(await read(), before);
  await page.click('#saveWork');
  await page.waitForSelector('#addModal', {state:'hidden'});
  const [work] = (await read()).works;
  assert.deepEqual([work.category,work.source.name,work.ratingRef,work.ratingMeta.total], ['game','douban_game',8.4,125]);
  assert.ok(!work.source.id && !work.source.url && work.rating == null);
  assert.ok(work.infobox.some(item => item.key === '平台' && item.value.includes('Switch 2')));
  assert.ok(!calls.some(path => path.startsWith('/api/search') || path === '/api/resolve'));
  console.log('PASS：豆瓣游戏离线粘贴预览、无编号不绑定、来源分与个人分分离');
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

async function checkReview(page, url) {
  const origin = new URL(url).origin;
  const year = page.locator('#reviewYear'), category = page.locator('#reviewCategory');
  const journey = type => page.locator(`[data-review-journey="${type}"]`);
  const metrics = async expected => {
    const values = await Promise.all(['days','works','completed','experiences','ratings','streak'].map(key =>
      page.locator(`[data-review-metric="${key}"]`).innerText()));
    assert.deepEqual(values, expected.map(String));
    assert.equal(await journey('experience').isEnabled(), expected[3] > 0);
    assert.equal(await journey('rating').isEnabled(), expected[4] > 0);
  };
  const visit = async () => {
    await page.goto(origin);
    await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
    await page.click('#navInsights');
  };
  await visit();
  await metrics([0,0,0,0,0,0]);
  // 同日重复完成、仅有评分、跨时区的年末评分和旧版 date 均以记录日为准。
  const works = [
    {id:'a', category:'book', title:'合成书甲', experiences:[
      {date:'2023-12-31', status:'completed'}, {date:'2024-02-29', status:'active'},
      {date:'2024-03-01', status:'completed'}, {date:'2024-03-01', status:'completed'}],
      ratingHistory:[{date:'2023-12-31', score:7}, {at:'2024-12-31T23:30:00-08:00', score:8.5}]},
    {id:'b', category:'game', title:'合成游戏', experiences:[{date:'2024-02-29', status:'active'}]},
    {id:'c', category:'book', title:'合成书乙', ratingHistory:[{at:'未知', date:'2024-03-01', score:9}]},
  ];
  const imported = await page.request.post(origin + '/api/import', {data:{mode:'replace', data:{version:2, works}}});
  assert.ok((await imported.json()).ok);
  await visit();
  const revision = await page.evaluate(() => S.revision);
  assert.equal(await year.inputValue(), '2024');
  await metrics([3,3,1,4,2,2]);
  await year.selectOption('2023');
  await metrics([1,1,1,1,1,1]);
  await category.selectOption('game');
  await metrics([0,0,0,0,0,0]);
  await year.selectOption('2024');
  await metrics([1,1,0,1,0,1]);
  for (const type of ['experience','rating']) {
    await category.selectOption('book');
    await metrics([3,2,1,3,2,2]);
    if (type === 'rating') {
      await page.setViewportSize({width:375, height:812});
      const layout = await page.evaluate(async () => {
        const initial = document.documentElement.scrollWidth;
        await document.fonts.ready;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        return {initial, width:document.documentElement.scrollWidth, viewport:innerWidth};
      });
      console.log('年度回顾窄屏宽度', layout);
      assert.ok(layout.width <= layout.viewport, JSON.stringify(layout));
    }
    await journey(type).press('Enter');
    assert.ok(await page.isVisible('#journeyView'));
    assert.equal(await page.inputValue('#collectionJourneyCategory'), 'book');
    assert.equal(await page.getAttribute('[data-collection-year="2024"]', 'aria-pressed'), 'true');
    assert.equal(await page.getAttribute(`[data-collection-journey-type="${type}"]`, 'aria-pressed'), 'true');
    const rows = page.locator('#journeyView .collection-journey-record');
    assert.deepEqual(await rows.evaluateAll(nodes => nodes.map(n => n.dataset.collectionWork)),
      type === 'experience' ? ['a','a','a'] : ['a','c']);
    if (type === 'experience') await page.click('#navInsights');
  }
  assert.equal((await (await page.request.get(origin + '/api/bootstrap')).json()).revision, revision);
  console.log('PASS：空档案与年度回顾，经历评分去重、跨年、媒介过滤和窄屏历程跳转');
}

async function checkQuickSearch(page, url) {
  const origin = new URL(url).origin;
  const works = [
    {id:'first', title:'群星手册', category:'book', experiences:[{date:'2024-02-29', content:'海岸散步'}]},
    {id:'second', title:'群星远航', category:'game', aliases:['星舟'], originalTitle:'Flight'},
    {id:'third', title:'第三部', category:'movie', summary:'海岸散步'},
  ];
  const imported = await page.request.post(origin + '/api/import', {data:{mode:'replace', data:{version:2, works}}});
  assert.ok((await imported.json()).ok);
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#searchInput').oninput);
  const input = page.locator('#searchInput');
  const suggestions = page.locator('#searchDropdown [data-drop-type="work"]');
  const ids = () => suggestions.evaluateAll(nodes => nodes.map(node => node.dataset.dropId));
  await input.fill('星舟  FLIGHT');
  assert.deepEqual(await ids(), ['second']);
  await input.fill('群星 海岸');
  assert.deepEqual(await ids(), []);
  await page.click('#searchScopeBtn');
  assert.deepEqual(await ids(), ['first']);
  await input.evaluate(node => {
    node.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}));
    node.value = '星舟 远航';
    node.dispatchEvent(new InputEvent('input', {bubbles:true, isComposing:true}));
    node.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Enter', isComposing:true}));
  });
  assert.ok(await page.isVisible('#homeView'));
  assert.ok(await input.evaluate(node => node === document.activeElement));
  await input.evaluate(node => {
    node.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}));
    node.dispatchEvent(new InputEvent('input', {bubbles:true}));
  });
  assert.deepEqual(await ids(), ['second']);
  await input.press('Enter');
  assert.deepEqual(await page.locator('#wall .exhibit-work').evaluateAll(cards => cards.map(c => c.dataset.id)), ['second']);
  await input.fill('');
  await page.locator('#wall .exhibit-work[data-id="first"]').press('Enter');
  const queue = page.locator('[data-im-film-search]');
  const count = page.locator('[data-im-film-count]');
  const title = page.locator('#immersiveTitle');
  await page.waitForSelector('#immersiveRoot [data-im-action="close"]:focus');
  await page.keyboard.press('/');
  await page.waitForSelector('[data-im-film-search]:focus');
  await queue.fill('无匹配');
  assert.equal(await count.innerText(), '0');
  await queue.press('Enter');
  assert.equal(await title.innerText(), '群星手册');
  await queue.press('Escape');
  await page.waitForSelector('.im-queue-btn:focus');
  assert.ok(await page.isVisible('#immersiveRoot'));
  const full = page.getByRole('button', {name:'完整档案', exact:true});
  if (await full.isVisible()) await full.click();
  await page.click('[data-im-action="jump-experience"]');
  await page.waitForSelector('[data-im-experience-content]:focus');
  await page.click('[data-im-action="jump-rating"]');
  await page.waitForSelector('[data-im-score-range]:focus');
  await page.locator('.im-queue-btn').focus();
  await page.setViewportSize({width:390, height:844});
  await page.keyboard.press('/');
  await page.waitForSelector('[data-im-film-search]:focus');
  await queue.fill('星舟 远航');
  assert.equal(await count.innerText(), '1');
  await queue.press('Enter');
  await page.waitForFunction(() => document.querySelector('#immersiveTitle')?.textContent === '群星远航');
  assert.equal(await page.getAttribute('.im-queue-btn', 'aria-pressed'), 'false');
  assert.equal(await page.inputValue('#searchInput'), '');
  console.log('PASS：多关键词跨字段、中文输入确认、队列无结果、快捷键与窄屏跳转');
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

async function showPaste(page, key) {
  const section = page.locator(`#${key}Paste`);
  if (!await section.evaluate(node => node.open)) await section.locator('summary').first().click();
  await page.waitForSelector(`#${key}Link:visible`);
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
  await showPaste(page, 'add');
  await page.fill('#addLink', JSON.stringify(first));
  await page.click('#parseLink');
  await page.click('#tmdbUse');
  await page.click('#addBack2');
  assert.equal(await page.locator('#tmdbUse').count(), 0);
  await page.fill('#addKeyword', '关键词');
  await page.click('#addBody [data-src="douban"]');
  assert.equal(await page.inputValue('#addKeyword'), '关键词');
  await page.click('#addBack');
  await page.click('#confirmCancel');
  assert.equal(await page.inputValue('#addLink'), JSON.stringify(first));
  await page.click('#addBack');
  await page.click('#confirmOk');
  await page.click('#addBody [data-cat="book"]');
  assert.equal(await page.inputValue('#addKeyword'), '关键词');
  assert.equal(await page.inputValue('#addLink'), '');
  assert.equal(await page.locator('#tmdbUse').count(), 0);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/web-import', async route => {
    await pending;
    await route.fulfill({json:{ok:true, draft:{title:'过期结果'}}});
  });
  await showPaste(page, 'add');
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
    await showPaste(page, 'rf');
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

async function settingsTab(page, key) {
  const tab = page.locator(`[data-settings-tab="${key}"]`);
  await tab.click();
  assert.equal(await tab.getAttribute('aria-selected'), 'true');
  assert.ok(await page.isVisible(`[data-settings-panel="${key}"]`));
  assert.equal(await page.locator('[data-settings-panel]:visible').count(), 1);
  assert.equal(await page.isVisible('#saveSettings'), ['appearance','network','backup'].includes(key));
}

async function checkNarrowModal(page, modal, close) {
  const layout = await page.evaluate(async ({modal, close}) => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const dialog = document.querySelector(modal + ' .modal-box');
    const rect = document.querySelector(close).getBoundingClientRect();
    const box = dialog.getBoundingClientRect();
    return {inside:box.left >= -1 && box.right <= innerWidth + 1, fits:dialog.scrollWidth <= dialog.clientWidth + 1,
      reachable:rect.width > 0 && rect.height > 0 && rect.top >= 0 && rect.left >= 0 &&
        rect.right <= innerWidth + 1 && rect.bottom <= innerHeight + 1};
  }, {modal,close});
  assert.deepEqual(layout, {inside:true, fits:true, reachable:true}, `${modal} 窄屏布局及关闭入口`);
}

async function checkSettingsUI(page, url) {
  const origin = new URL(url).origin;
  const calls = [];
  page.on('request', request => {
    if (request.url().startsWith(origin + '/api/')) calls.push(new URL(request.url()).pathname);
  });
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#menuBtn').onclick);
  await page.click('#menuBtn');
  const appearance = page.locator('[data-settings-tab="appearance"]');
  assert.equal(await appearance.getAttribute('aria-selected'), 'true');
  assert.ok(await page.isVisible('#setUiScale'));
  assert.ok(await page.isDisabled('#saveSettings'));
  assert.ok(await page.isHidden('#wipeAll'));
  await page.selectOption('#setUiScale', '150');
  await page.selectOption('#setWorkDetailLayout', 'exhibit');
  await page.setViewportSize({width:375, height:812});
  assert.equal(await page.getAttribute('html', 'data-ui-scale'), '150');
  await checkNarrowModal(page, '#settingsModal', '#settingsClose');
  assert.ok(!calls.some(path => ['/api/backups','/api/update/status','/api/proxy/check','/api/sources/health'].includes(path)));
  await appearance.press('ArrowRight');
  await page.waitForSelector('[data-settings-tab="network"]:focus');
  assert.ok(await page.isVisible('#setProxy'));
  await page.fill('#setProxy', 'direct');
  assert.ok(!calls.includes('/api/sources/config'));
  await page.click('#sourcePanel > summary');
  await page.waitForSelector('#tmdbOptions:enabled');
  const marker = `ui-fixture-${Date.now()}`;
  await page.fill('#tmdbToken', marker);
  const backups = page.waitForResponse(origin + '/api/backups');
  await settingsTab(page, 'backup');
  assert.ok((await backups).ok());
  assert.equal(await appearance.getAttribute('data-dirty'), 'true');
  await page.fill('#setKeep', '39');
  await settingsTab(page, 'media');
  assert.ok(await page.isVisible('#mediaOrganize'));
  assert.ok(!calls.includes('/api/update/status'));
  const status = page.waitForResponse(origin + '/api/update/status');
  await settingsTab(page, 'about');
  await status;
  assert.ok(await page.isVisible('#updateCheck'));
  await settingsTab(page, 'danger');
  assert.ok(await page.isVisible('#wipeAll'));
  await checkNarrowModal(page, '#settingsModal', '#settingsClose');
  await settingsTab(page, 'appearance');
  assert.equal(await page.inputValue('#setWorkDetailLayout'), 'exhibit');
  await settingsTab(page, 'network');
  assert.equal(await page.inputValue('#setProxy'), 'direct');
  assert.equal(await page.inputValue('#tmdbToken'), marker);
  await settingsTab(page, 'backup');
  assert.equal(await page.inputValue('#setKeep'), '39');
  assert.equal(calls.filter(path => path === '/api/backups').length, 1);
  assert.equal(calls.filter(path => path === '/api/update/check').length, 1, '只允许启动时检查一次更新');
  assert.ok(!calls.some(path => ['/api/proxy/check','/api/clear-data','/api/settings'].includes(path)));
  const pending = page.waitForResponse(origin + '/api/settings');
  await page.click('#saveSettings');
  const response = await pending;
  assert.ok(response.ok());
  const body = response.request().postDataJSON();
  assert.deepEqual([body.proxy,body.backup_keep,body.work_detail_layout], ['direct',39,'exhibit']);
  assert.ok(!JSON.stringify(body).includes(marker));
  await page.evaluate(() => dataQueue(() => {}));
  await page.waitForSelector('[data-settings-tab="network"][data-dirty="true"]');
  assert.ok(await page.isVisible('#settingsModal'));
  assert.ok(await page.isDisabled('#saveSettings'));
  assert.ok(!calls.includes('/api/sources/tmdb/config'));
  await page.click('#settingsClose');
  await page.click('#confirmCancel');
  await settingsTab(page, 'network');
  assert.equal(await page.inputValue('#tmdbToken'), marker);
  await page.keyboard.press('Escape');
  await page.click('#confirmOk');
  await page.waitForSelector('#settingsModal', {state:'hidden'});
  assert.equal(await page.inputValue('#tmdbToken'), '');
  console.log('PASS：设置分组、按需加载、键盘切换、草稿保留、独立保存与窄屏 150%');
}

async function checkWorkUI(page, url) {
  const origin = new URL(url).origin;
  const step = page.locator('#addSteps [aria-current="step"]');
  const searches = [];
  await page.route(origin + '/api/search', route => {
    searches.push(route.request().postDataJSON().keyword);
    return route.fulfill({json:{ok:true,items:[{title:'模拟条目', ref:{source:'douban', id:'1'}}]}});
  });
  await page.addInitScript(() => localStorage.setItem('grdag_ui_scale', '150'));
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#addBtn').onclick);
  await page.click('#addBtn');
  assert.match(await step.innerText(), /选分类/);
  await page.click('#addBody [data-cat="book"]');
  assert.match(await step.innerText(), /取资料/);
  await page.setViewportSize({width:375,height:812});
  assert.equal(await page.getAttribute('html', 'data-ui-scale'), '150');
  await checkNarrowModal(page, '#addModal', '#addClose');
  assert.ok(await page.isHidden('#addLink'));
  await page.fill('#addKeyword', '合成书名');
  await page.locator('#addKeyword').dispatchEvent('keydown', {key:'Enter', isComposing:true});
  assert.equal(await page.evaluate(() => !!S.add.lookup), false);
  await page.press('#addKeyword', 'Enter');
  await page.getByText('模拟条目', {exact:true}).waitFor();
  assert.deepEqual(searches, ['合成书名']);
  await page.press('#addPaste > summary', 'Enter');
  await page.fill('#addLink', '粘贴草稿');
  await page.press('#addPaste > summary', 'Enter');
  assert.ok(await page.isHidden('#addLink'));
  await page.press('#addPaste > summary', 'Enter');
  assert.equal(await page.inputValue('#addLink'), '粘贴草稿');
  await page.click('#addBody [data-src="weread"]');
  assert.equal(await page.inputValue('#addKeyword'), '合成书名');
  assert.equal(await page.inputValue('#addLink'), '粘贴草稿');
  await showPaste(page, 'add');
  await page.fill('#addLink', '');
  await page.click('#addManual');
  assert.match(await step.innerText(), /确认入库/);
  assert.equal(await page.inputValue('#fTitle'), '合成书名');
  assert.equal(await page.inputValue('#fCategory'), 'book');
  await page.fill('#fRating', '8.5');
  await page.fill('#fFirstContent', '合成经历');
  assert.ok(await page.isHidden('#coverUrlInput'));
  await page.press('#workMedia > summary', 'Enter');
  for (const selector of ['#coverUrlInput','#fImmersiveBackgroundsLink','#workBgmMode']) assert.ok(await page.isVisible(selector), selector);
  await page.press('#workMedia > summary', 'Enter');
  await page.click('#addBack2');
  await page.click('#confirmCancel');
  assert.equal(await page.inputValue('#fFirstContent'), '合成经历');
  assert.equal(await page.inputValue('#fRating'), '8.5');
  await checkNarrowModal(page, '#addModal', '#addClose');
  await page.click('#saveWork');
  await page.waitForSelector('#immersiveTitle');
  const saved = (await (await page.request.get(origin + '/api/bootstrap')).json()).works;
  assert.equal(saved.length, 1);
  assert.deepEqual([saved[0].title,saved[0].category,saved[0].rating,saved[0].experiences[0].content],
    ['合成书名','book',8.5,'合成经历']);
  await page.click('[data-im-action="edit"]');
  assert.ok(await page.isHidden('#addSteps'));
  await page.fill('#fTitle', '编辑草稿');
  await page.click('[data-edit-tab="visual"]');
  assert.ok(await page.isVisible('#coverUrlInput'));
  await page.click('[data-edit-tab="refill"]');
  assert.ok(await page.isHidden('#rfLink'));
  await page.click('#rfPaste > summary');
  assert.ok(await page.isVisible('#rfLink'));
  await page.click('[data-edit-tab="basic"]');
  await checkNarrowModal(page, '#addModal', '#addClose');
  await page.click('#addClose');
  await page.click('#confirmCancel');
  assert.equal(await page.inputValue('#fTitle'), '编辑草稿');
  await page.click('#addClose');
  await page.click('#confirmOk');
  await page.waitForSelector('#addModal', {state:'hidden'});
  assert.deepEqual((await (await page.request.get(origin + '/api/bootstrap')).json()).works, saved);
  console.log('PASS：录入步骤、输入法、手填带词、粘贴和可选区、编辑草稿及窄屏 150%');
}

async function checkUpscale(page, url) {
  page.setDefaultTimeout(45000);
  await page.setViewportSize({width:1200, height:840});
  const origin = new URL(url).origin;
  const capture = async name => {
    if (process.env.PEA_UPSCALE_SHOTS) {
      await page.screenshot({path:path.join(process.env.PEA_UPSCALE_SHOTS, name + '.png')});
    }
  };
  await page.addInitScript(() => {
    // 监测实际 Web Audio 节点启动，断开输出以免向外播放。
    window.bells = 0;
    const start = OscillatorNode.prototype.start;
    OscillatorNode.prototype.start = function(...args) {
      window.bells++;
      this.disconnect();
      return start.apply(this, args);
    };
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text => { window.copiedReport = text; }}});
  });
  await page.goto(origin);
  await page.click('#menuBtn');
  await settingsTab(page, 'media');
  const progress = page.locator('#upscaleProgress'), sound = page.locator('#upscaleSound');
  assert.equal(await sound.isChecked(), false);
  await page.click('#upscaleDetect');
  await page.waitForSelector('#upscaleProgress[data-phase="checking"]');
  assert.equal(await page.isVisible('#upscaleBar'), false);
  assert.equal(await page.textContent('#upscalePercent'), '');
  assert.match(await page.textContent('#upscaleCount'), /已处理 0 张/);
  await page.waitForSelector('#upscaleStart:enabled, #upscaleProgress[data-phase="failed"]');
  assert.ok(await page.isEnabled('#upscaleStart'), await progress.textContent());
  await sound.check();
  await page.click('#upscaleStart');
  await page.waitForFunction(() => document.querySelector('#upscaleBar').max === 4);
  await page.waitForFunction(() => document.querySelector('#upscaleBar').value >= 2);
  const midway = await page.locator('#upscaleBar').evaluate(bar => [bar.value, bar.max]);
  assert.ok(midway[0] > 0 && midway[0] < 4);
  assert.equal(await page.textContent('#upscalePercent'), (midway[0] * 25) + '%');
  assert.ok(await page.isEnabled('#upscaleCancel'));
  assert.equal(await page.isVisible('#upscaleBar'), true);
  assert.equal(await page.isVisible('#upscaleStart'), false);
  await capture('PEA-upscale-running');
  await page.waitForSelector('#upscaleProgress[data-phase="finished"]');
  assert.equal(await page.textContent('#upscalePercent'), '100%');
  assert.match(await progress.textContent(), /已保存 4 张/);
  await page.waitForFunction(() => window.bells === 1);
  await page.waitForFunction(() => document.querySelector('#upscaleGroups input[value="1080p"]').parentNode.textContent.includes('4 张'));
  assert.equal(await page.isVisible('#upscaleCancel'), false);
  assert.equal(await page.isVisible('#upscaleStage'), true);
  await page.locator('#toast.show').getByText(/高清化完成 · 1080 px/).waitFor();
  await capture('PEA-upscale-finished');
  await page.click('#settingsClose2');
  await page.click('#menuBtn');
  await settingsTab(page, 'media');
  assert.equal(await sound.isChecked(), true);
  await sound.uncheck();
  await page.selectOption('#upscaleHeight','1440');
  await page.click('#upscaleStart');
  await page.waitForSelector('#upscaleProgress[data-phase="running"]');
  await page.click('#settingsClose');
  await page.locator('#toast.show').getByText(/高清化完成 · 1440 px/).waitFor();
  assert.equal(await page.evaluate(() => window.bells), 1);
  await page.click('#menuBtn');
  await settingsTab(page, 'media');
  assert.equal(await sound.isChecked(), false);
  await sound.check();
  await page.waitForSelector('#upscaleGroups input[value="1440p"]:checked');
  await page.selectOption('#upscaleHeight','2160');
  await page.click('#upscaleStart');
  await page.waitForSelector('#upscaleProgress[data-phase="failed"]');
  assert.equal(await page.textContent('#upscalePercent'), '25%');
  assert.match(await page.textContent('#upscaleStage'), /停在第 2 张/);
  await page.click('#upscaleCopy');
  const report = await page.evaluate(() => window.copiedReport);
  for (const text of ['山间来信','第 2 张','高清化失败','原因','下一步','本地 PEA','批次','回执']) assert.ok(report.includes(text), report);
  assert.doesNotMatch(report, /模拟上游异常|pea-upscale-|ValueError|[A-Z]:\\/);
  assert.equal(await page.evaluate(() => window.bells), 1);
  await page.setViewportSize({width:375,height:812});
  await checkNarrowModal(page, '#settingsModal', '#settingsClose');
  const media = page.locator('#settingsPage-media');
  assert.ok(await media.evaluate(p => p.scrollWidth <= p.clientWidth + 1));
  console.log('PASS：高清化进度 ' + midway.join('/') + ' → 4/4、完成提醒、音效开关、关闭面板后台提醒、失败定位与脱敏复制、窄屏');
}

async function checkExchange(page, url) {
  const origin = new URL(url).origin;
  const read = async () => (await page.request.get(origin + '/api/bootstrap')).json();
  await page.route('**/api/update/check?startup=1', route => route.fulfill({json:{ok:true, status:'current'}}));
  await page.goto(origin);
  await page.click('#menuBtn');
  await settingsTab(page, 'backup');
  assert.equal(await page.locator('#settingsModal #davSync').count(), 0);
  await page.waitForSelector('#davUrl:visible');
  assert.equal(await page.inputValue('#davFolder'), 'PEA-Exchange');
  await page.fill('#davUrl', 'https://dav.invalid/dav/');
  await page.fill('#davAccount', 'test@example.invalid');
  await page.fill('#davPassword', 'fixture-only');
  await page.click('#davTest');
  await page.locator('#davConfigStatus').getByText('连接成功').waitFor();
  await page.click('#davSave');
  await page.waitForFunction(() => document.querySelector('#davPassword').value === '');
  let checks = 0;
  page.on('request', request => { if (request.url().endsWith('/api/exchange/check')) checks++; });
  // 同时发现新版与新操作包，更新提示排在同步预览之后。
  await page.route('**/api/update/check?startup=1', route => route.fulfill({json:{
    ok:true, status:'available', release:{version:'9.9.9', notes:'更新预览测试'}
  }}), {times:1});
  await page.reload();
  await page.waitForSelector('#exchangeModal.show .exchange-card');
  assert.equal(await page.isVisible('#confirmModal'), false);
  assert.equal(await page.textContent('#syncEntryBadge'), '1');
  assert.equal(await page.locator('.exchange-card').count(), 1);
  assert.equal(await page.locator('.exchange-card details[open]').count(), 0);
  assert.equal(await page.locator('.exchange-poster img').count(), 0);
  const message = await page.textContent('#exchangeReview');
  for (const text of ['cw_book', '交换样书', '开卷', '未评分 → 8.5', '追加经历 1', '改评分 1']) assert.ok(message.includes(text));
  assert.equal((await read()).works.length, 0);
  const cancelled = page.waitForResponse(r => r.url().endsWith('/api/assistant/cancel'));
  await page.click('#exchangeClose2');
  assert.ok((await cancelled).ok());
  await page.locator('#confirmModal.show #confirmMessage').getByText(/更新预览测试/).waitFor();
  await page.locator('#confirmCancel').click();
  assert.equal((await read()).works.length, 0);
  assert.ok(await page.isVisible('#syncEntryBtn.has-pending #syncEntryBadge'));
  await page.click('#syncEntryBtn');
  await page.waitForSelector('.exchange-card');
  assert.equal(checks, 1);
  const escaped = page.waitForResponse(r => r.url().endsWith('/api/assistant/cancel'));
  await page.keyboard.press('Escape');
  await page.waitForSelector('#exchangeModal', {state:'hidden'});
  assert.ok((await escaped).ok());
  // 首次预览仍在等待时暂缓并重开，迟到的预览只能取消，不能替换新的确认目标。
  let releasePreview;
  const held = new Promise(resolve => { releasePreview = resolve; });
  await page.route('**/api/exchange/preview', async route => {
    const response = await route.fetch();
    await held;
    await route.fulfill({response});
  }, {times:1});
  const waiting = page.waitForRequest(r => r.url().endsWith('/api/exchange/preview'));
  await page.reload();
  await waiting;
  const lateCancel = page.waitForResponse(r => r.url().endsWith('/api/assistant/cancel'));
  try {
    await page.click('#exchangeClose2');
    await page.click('#syncEntryBtn');
    await page.waitForSelector('.exchange-card');
  } finally {
    releasePreview();
  }
  assert.ok((await lateCancel).ok());
  assert.equal(checks, 2);
  const applied = page.waitForResponse(r => r.url().endsWith('/api/assistant/apply'));
  await page.click('#exchangeApply');
  await page.waitForSelector('#museResult:visible');
  assert.match(await page.textContent('#museStatus'), /入库 3 项/);
  assert.equal(await page.isVisible('#syncEntryBadge'), false);
  const work = (await read()).works[0];
  const result = await (await applied).json();
  assert.ok(work.id && work.id !== 'cw_book');
  assert.deepEqual(result.items.map(item => item.targetWorkId), [work.id, work.id, work.id]);
  assert.deepEqual([work.title, work.experiences[0].date, work.experiences[0].content, work.rating],
    ['交换样书','2026-01-03','开卷',8.5]);
  await page.click('#davSync');
  await page.locator('#davStatus').getByText(/已处理/).waitFor();
  assert.equal(await page.isVisible('#confirmModal'), false);
  await page.click('#coverSync');
  await page.locator('#coverPackStatus').getByText(/跳过 1 部/).waitFor();
  const download = page.waitForEvent('download');
  await page.click('#coverExport');
  assert.match((await download).suggestedFilename(), /^cover_pack_\d+_\d+_\d+\.zip$/);
  const old = {protocolVersion:1, type:'operation_bundle', baseRevision:(await read()).revision,
    operations:[{op:'set_rating', targetWorkId:work.id, score:9}]};
  const file = {name:'v1.json', mimeType:'application/json', buffer:Buffer.from('\ufeff' + JSON.stringify(old) + '\r\n')};
  await page.setInputFiles('#museFile', file);
  await page.waitForSelector('.exchange-card');
  assert.match(await page.textContent('.exchange-counts'), /8.5 → 9/);
  await page.click('#exchangeApply');
  await page.waitForSelector('#museResult:visible');
  await page.waitForFunction(() => !document.querySelector('#museFile').disabled);
  assert.equal((await read()).works[0].rating, 9);
  await page.setInputFiles('#museFile', file);
  await page.locator('#toast').getByText(/此操作包已处理/).waitFor();
  const receipt = page.waitForEvent('download');
  await page.click('#museResult');
  const hash = require('node:crypto').createHash('sha256').update(file.buffer).digest('hex').slice(0,12);
  assert.equal((await receipt).suggestedFilename(), 'operation_result_' + hash + '.json');
  // 使用隔离页面内的剪贴板替身，避免写入用户的系统剪贴板。
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text => { window.copiedReport = text; }}});
  });
  const mixed = {...old, protocolVersion:2, baseRevision:(await read()).revision, operations:[
    {op:'append_experience',targetWorkId:'book-404',date:'2026-12-28',status:'active',content:'不应复制的经历'},
    {op:'create_work',clientWorkKey:'same',work:{title:work.title,category:'book'}},
    {op:'create_work',clientWorkKey:'fresh',work:{title:'山海之间',category:'book',coverUrl:'https://images.example.org/book.png'}},
    {op:'set_rating',targetClientWorkKey:'fresh',score:8},
    {op:'append_experience',targetClientWorkKey:'fresh',date:'2026-12-29',status:'active',content:'已读三页'},
  ]};
  await page.setInputFiles('#museFile', {...file,buffer:Buffer.from(JSON.stringify(mixed))});
  await page.waitForSelector('.exchange-card.needs-review');
  for (const checkbox of await page.locator('.exchange-verify input').all()) await checkbox.check();
  await page.click('#exchangeApply');
  await page.locator('#reportTitle').getByText(/3 项/).waitFor();
  assert.match(await page.textContent('#museStatus'), /封面待补\s+山海之间/);
  const stale = {...old,operations:[{op:'set_rating',targetWorkId:work.id,score:7}]};
  await page.setInputFiles('#museFile', {...file,buffer:Buffer.from(JSON.stringify(stale))});
  await page.locator('#reportTitle').getByText(/4 项/).waitFor();
  await page.click('#copyReport');
  const copied = await page.evaluate(() => window.copiedReport);
  for (const text of ['版本变化','未匹配','疑似重复','封面下载失败','批次','回执 未生成',
    'operation_result_', 'Muse 助手侧记录','欧阳手动操作','山海之间','book-404']) assert.ok(copied.includes(text), text);
  assert.doesNotMatch(copied, /不应复制的经历|已读三页|https:|fixture-only/);
  assert.ok(copied.indexOf('封面待补') < copied.indexOf('封面下载失败'));
  if (process.env.PEA_PRINT_SAMPLE) console.log(copied);
  await page.click('#exchangeClose2');
  await page.click('#syncEntryBtn');
  assert.equal(await page.isVisible('#museStatus'), false);
  await page.waitForFunction(() => !document.querySelector('#davSync').disabled);
  await page.locator('.exchange-issue').filter({hasText:'版本变化'}).getByRole('button').click();
  await page.locator('#reportTitle').getByText(/3 项/).waitFor();
  const conflict = {...old, protocolVersion:2, operations:[
    {op:'set_rating',targetWorkId:work.id,score:9.5},
    {op:'set_rating',targetWorkId:work.id,score:8},
    {op:'append_experience',targetWorkId:work.id,date:'2026-01-03',status:'active',content:'开卷'},
    {op:'replace_cover',targetWorkId:work.id,coverUrl:'https://images.example.org/book.png'},
  ]};
  await page.setInputFiles('#museFile', {...file, buffer:Buffer.from(JSON.stringify(conflict))});
  await page.getByRole('button', {name:'按当前版本重新预览'}).click();
  await page.waitForSelector('.exchange-card.needs-review');
  assert.equal(await page.locator('.exchange-card img').count(), 0);
  assert.ok(await page.isDisabled('#exchangeApply'));
  assert.match(await page.textContent('.exchange-card'), /冲突项将跳过/);
  assert.match(await page.textContent('.exchange-counts'), /改评分 2 · 跳过 1/);
  assert.match(await page.textContent('.exchange-counts'), /追加经历 1 · 跳过 1/);
  await page.check('.exchange-verify input');
  assert.ok(await page.isEnabled('#exchangeApply'));
  await page.click('#exchangeClose2');
  assert.equal((await read()).works[0].rating, 9);
  const checked = page.waitForResponse(r => r.url().endsWith('/api/exchange/check'));
  await page.reload();
  assert.ok((await checked).ok());
  await page.waitForFunction(() => !document.querySelector('#davSync').disabled);
  assert.equal(await page.isVisible('#exchangeModal'), false);
  await page.click('#syncEntryBtn');
  await page.locator('.exchange-issue').filter({hasText:'山海之间'}).waitFor();
  assert.equal(await page.isVisible('#museStatus'), false);
  console.log('PASS：四类报告、复制与处理、刷新保留、隔离坚果云、启动检查与空包静默、暂缓重开、整包入库、封面包、文件去重、版本与评分冲突');
  await page.click('#exchangeClose2');
  const seasons = [];
  for (const title of ['山风 第一季', '山风 第二季']) {
    const response = await page.request.post(origin + '/api/works', {
      headers:{Origin:origin}, data:{category:'movie', title},
    });
    assert.ok(response.ok());
    seasons.push((await response.json()).work.id);
  }
  const seasonCheck = page.waitForResponse(r => r.url().endsWith('/api/exchange/check'));
  await page.reload();
  assert.ok((await seasonCheck).ok());
  await page.locator('#davSync:enabled').waitFor({state:'attached'});
  await page.click('#syncEntryBtn');
  const seasonBundle = {protocolVersion:2, type:'operation_bundle', baseRevision:(await read()).revision,
    operations:[{op:'append_experience', targetWorkId:seasons[1], date:'2027-01-01', status:'active', content:'开播了。'}]};
  await page.setInputFiles('#museFile', {...file, buffer:Buffer.from(JSON.stringify(seasonBundle))});
  const card = page.locator('.exchange-card.needs-review');
  await card.getByText('山风 第二季', {exact:true}).waitFor();
  assert.match(await card.innerText(), /同名作品，请核对年份或季数/);
  assert.ok(await page.isDisabled('#exchangeApply'));
  await card.getByRole('checkbox', {name:'已核对目标与可入库项'}).check();
  await page.click('#exchangeApply');
  await page.waitForSelector('#museResult:visible');
  const saved = (await read()).works;
  assert.deepEqual(seasons.map(id => saved.find(w => w.id === id).experiences.map(e => e.content)), [[], ['开播了。']]);
  console.log('PASS：同名分季需核对目标，确认后经历只写入第二季');
}

async function checkBackup(page, url) {
  const origin = new URL(url).origin;
  const create = async title => {
    const response = await page.request.post(origin + '/api/works', {
      headers:{Origin:origin}, data:{title, category:'book'},
    });
    assert.ok(response.ok(), '创建备份测试作品失败，HTTP ' + response.status());
  };
  await create('备份时的作品');
  await page.goto(origin);
  await page.waitForFunction(() => document.querySelector('#sidebarArchiveSummary').textContent.trim());
  await page.click('#menuBtn');
  await settingsTab(page, 'backup');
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
  await settingsTab(page, 'backup');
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
    await settingsTab(page, 'backup');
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
  await settingsTab(page, 'danger');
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
  await settingsTab(page, 'backup');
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
    await settingsTab(page, 'backup');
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
      'source-category': ['phase1', checkSourceCategory],
      'source-health': ['phase1', checkSourceHealth],
      'source-merge': ['phase1', checkSourceMerge],
      'tmdb-api': ['phase1', checkTmdbApi],
      'douban-game': ['phase1', checkDoubanGame],
      'local-search': ['phase1', checkLocalSearch],
      'quick-search': ['phase1', checkQuickSearch],
      review: ['phase1', checkReview],
      series: ['series', checkPage],
      'series-create': ['phase1', checkSeriesCreate],
      editor: ['phase1', checkEditor],
      manual: ['phase1', checkManualAndDates],
      music: ['phase1', checkMusic],
      experiences: ['phase1', checkExperiences],
      'settings-ui': ['phase1', checkSettingsUI],
      'work-ui': ['phase1', checkWorkUI],
      backup: ['phase1', checkBackup],
      exchange: ['phase1', checkExchange],
      upscale: ['phase1', checkUpscale],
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
