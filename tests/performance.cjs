// node tests/performance.cjs [200 500 1000 3000]，与 browser-smoke.cjs 共用 Playwright 和 Python 配置。
// 用 --small-covers 对照预先缩小的封面。Windows 下 --memory 可采样滚动后的渲染和 GPU 进程私有内存。
// 每个规模使用独立临时档案，三次重启服务和浏览器上下文。
const assert = require('node:assert/strict');
const {spawn, execFileSync} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
// 所有子进程（包括浏览器和采样器）均不继承个人来源配置。
delete process.env.PEA_TMDB_READ_TOKEN;
delete process.env.PEA_PROVIDER_CONFIG_DIR;
const {chromium} = require(process.env.PEA_PLAYWRIGHT || 'playwright');

const source = path.resolve(__dirname, '..');
const args = process.argv.slice(2);
const sizes = args.filter(arg => !['--small-covers', '--memory'].includes(arg)).map(Number);
const width = args.includes('--small-covers') ? 240 : 800;

async function browserMemory(browser) {
  const session = await browser.newBrowserCDPSession();
  const {processInfo} = await session.send('SystemInfo.getProcessInfo');
  await session.detach();
  const ids = processInfo.filter(p => ['renderer', 'GPU'].includes(p.type)).map(p => p.id);
  const sample = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
    '$sampleIds = [int[]]($env:PEA_BENCHMARK_IDS.Split(","))\n' +
    '(Get-Process -Id $sampleIds -ErrorAction SilentlyContinue | Measure-Object -Property PrivateMemorySize64 -Sum).Sum'],
    {env:{...process.env, PEA_BENCHMARK_IDS:ids.join(',')}, windowsHide:true, encoding:'utf8'});
  assert.ok(Number(sample) > 0, '无法采样浏览器内存');
  return Number(sample) / 1048576;
}

async function makeCover(browser) {
  const page = await browser.newPage();
  try {
    const jpg = await page.evaluate(width => {
      const canvas = document.createElement('canvas');
      canvas.width = 800;
      canvas.height = 1200;
      const ctx = canvas.getContext('2d');
      const image = ctx.createImageData(canvas.width, canvas.height);
      let seed = 42;
      for (let i = 0; i < image.data.length; i += 4) {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        const noise = seed >>> 26;
        image.data[i] = 50 + noise;
        image.data[i + 1] = 90 + noise;
        image.data[i + 2] = 160 + noise;
        image.data[i + 3] = 255;
      }
      ctx.putImageData(image, 0, 0);
      const out = document.createElement('canvas');
      out.width = width;
      out.height = width * 1.5;
      out.getContext('2d').drawImage(canvas, 0, 0, out.width, out.height);
      return out.toDataURL('image/jpeg', 0.85).split(',')[1];
    }, width);
    return Buffer.from(jpg, 'base64');
  } finally {
    await page.close();
  }
}

function prepare(base, count, cover) {
  for (const file of ['web', 'VERSION', 'server.py', 'update_release.py']) {
    fs.cpSync(path.join(source, file), path.join(base, file), {recursive:true});
  }
  const modules = path.join(source, 'archive_core');
  if (fs.existsSync(modules)) {
    fs.cpSync(modules, path.join(base, 'archive_core'), {recursive:true, filter: file => file === modules || file.endsWith('.py')});
  }
  const covers = path.join(base, 'data', 'covers');
  fs.mkdirSync(covers, {recursive:true});
  const categories = ['book','movie','anime','manga','novel','game','shortdrama'];
  const series = Array.from({length:count / 10}, (_, i) => ({id:`s${i}`, name:`系列第${i}组`, kind:'mixed'}));
  const works = Array.from({length:count}, (_, i) => {
    const name = `cover-${i}.jpg`;
    // 各作品 URL 独立，复用测试图的磁盘空间。
    const group = i - i % 500;
    if (i === group) fs.writeFileSync(path.join(covers, name), cover);
    else fs.linkSync(path.join(covers, `cover-${group}.jpg`), path.join(covers, name));
    const createdAt = new Date(Date.UTC(2025, 0, 1) - i * 60000).toISOString();
    const seriesLinks = [{id:`s${Math.floor(i / 10)}`, role:'main'}];
    if (i % 7 === 0) seriesLinks.push({id:`s${(Math.floor(i / 10) + 1) % series.length}`, role:'sequel'});
    return {
      id:`w${i}`, category:categories[i % categories.length], title:`作品第${i}册`, originalTitle:`Volume ${i}`,
      aliases:[`别名${i}`], tags:[`标签${i % 20}组`], summary:'仅供本地性能验收的合成作品简介。'.repeat(8),
      creators:[{role:'作者',name:`作者第${i}名`}], infobox:[{key:'出版',value:'资料样本'}],
      userFields:[{key:'版本',value:`版本第${i}种`}], cover:`covers/${name}`, year:'2025', seriesLinks,
      rating:7, ratingHistory:[{at:createdAt,score:7}], createdAt, updatedAt:createdAt,
      experiences:Array.from({length:4}, (_, j) => ({id:`e${i}-${j}`, date:`2025-02-0${j + 1}`, createdAt,
        status:i % 10 === 0 ? 'active' : 'completed', content:'隔离档案测试经历。'.repeat(4) + `记录第${i}条` })),
    };
  });
  return Buffer.from(JSON.stringify({version:2, works, series}, null, 1));
}

// 在页面内计时，跨过两帧以包含样式与布局。仅等待首屏可见封面，避免主动触发屏外下载。
async function measure({count, score}) {
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  async function paint() { await frame(); await frame(); }
  async function waitFor(predicate, label) {
    for (let attempt = 0; attempt < 120; attempt++) {
      if (predicate()) return;
      await frame();
    }
    throw Error(label);
  }
  const visibleCovers = async selector => {
    const pictures = [];
    for (const image of document.querySelectorAll(selector)) {
      const rect = image.getBoundingClientRect();
      if (rect.top >= innerHeight) break;
      if (rect.bottom > 0 && rect.width) pictures.push(image.decode());
    }
    if (!pictures.length) throw Error('首屏封面为空');
    await Promise.all(pictures);
    await paint();
  };
  const input = document.querySelector('#searchInput');
  const wall = document.querySelector('#wall');
  const wallCards = () => wall.querySelectorAll('.exhibit-work');
  const fill = value => {
    input.value = value;
    input.dispatchEvent(new Event('input', {bubbles:true}));
  };
  const result = {};
  await visibleCovers('#homeHero img');
  result.home = performance.now();
  result.bootstrap = performance.getEntriesByName(location.origin + '/api/bootstrap')[0].duration;
  document.querySelector('#searchScopeBtn').click();
  const keys = ['作者第71名', '记录第55条', '标签3组', '没有匹配项', '版本第99种', '系列第1组'];
  let start = performance.now();
  fill(keys[0]);
  result.firstSearch = performance.now() - start;
  start = performance.now();
  for (let i = 0; i < 5; i++) for (const key of keys) fill(key);
  result.search = (performance.now() - start) / (5 * keys.length);
  fill('');
  if (wall.children.length) throw Error('首页输入重建了隐藏作品墙');
  await paint();
  start = performance.now();
  document.querySelector('#navArchive').click();
  await paint();
  result.wall = performance.now() - start;
  await visibleCovers('#wall .exhibit-work img');
  result.wallCovers = performance.now() - start;
  if (wallCards().length !== count) throw Error('作品墙数量不符');
  const height = wall.offsetHeight;
  const intervals = [];
  let last = await frame();
  for (let i = 0; i < 60; i++) {
    scrollBy(0, 80);
    const now = await frame();
    intervals.push(now - last);
    last = now;
  }
  if (scrollY < 4500) throw Error('滚动距离不足');
  result.scrollP95 = intervals.sort((a,b) => a - b)[56];
  result.slowFrames = intervals.filter(ms => ms > 33.5).length;
  await visibleCovers('#wall .exhibit-work img');
  const covers = performance.getEntriesByType('resource').filter(r => r.name.includes('/covers/'));
  result.coverRequests = covers.length;
  result.coverMiB = covers.reduce((sum, r) => sum + r.transferSize, 0) / 1048576;
  if (window.browserMemory) result.edgeMiB = await window.browserMemory();
  if (Math.abs(wall.offsetHeight - height) > 2) throw Error(`滚动时作品墙高度发生变化：${height} -> ${wall.offsetHeight}`);
  scrollTo(0, 0);
  await paint();
  start = performance.now();
  fill('作者第71名');
  await paint();
  result.filter = performance.now() - start;
  const matches = wallCards();
  if (matches.length !== 1 || matches[0].dataset.id !== 'w71') throw Error('全文结果错误');
  start = performance.now();
  fill('');
  await paint();
  result.reset = performance.now() - start;
  const [firstCard, sibling] = wallCards();
  start = performance.now();
  firstCard.click();
  await paint();
  result.detail = performance.now() - start;
  const range = document.querySelector('[data-im-score-range]');
  range.value = score;
  range.dispatchEvent(new Event('input', {bubbles:true}));
  start = performance.now();
  document.querySelector('[data-im-action="save-rating"]').click();
  await dataQueue(() => {});
  result.ratingCommit = performance.now() - start;
  await paint();
  result.rating = performance.now() - start;
  result.ratingHTTP = performance.getEntriesByName(location.origin + '/api/works/w0/rating')[0].duration;
  if (S.works[0].rating !== score || Number(wall.querySelector('.exhibit-rating').textContent) !== score ||
      !sibling.isConnected || performance.getEntriesByName(location.origin + '/api/bootstrap').length !== 1) {
    throw Error('评分或局部刷新校验失败');
  }
  start = performance.now();
  document.querySelector('.im-queue-btn').click();
  await paint();
  result.queue = performance.now() - start;
  const track = document.querySelector('.im-film-track');
  if (track.children.length !== count || track.querySelector('.is-current')?.dataset.imFilmId !== 'w0') {
    throw Error('浏览队列数量或当前项错误');
  }
  document.querySelector('[data-im-action="close"]').click();
  await waitFor(() => document.querySelector('#immersiveRoot').hidden, '关闭详情后沉浸层仍可见');
  await paint();
  const originalAppearance = {theme:APPEARANCE.theme, size:APPEARANCE.size};
  for (const theme of ['stage', 'shelf']) {
    for (const size of ['small', 'medium', 'large']) {
      APPEARANCE.theme = theme;
      APPEARANCE.size = size;
      applyAppearance(false);
      await paint();
      const cards = wallCards();
      const first = cards[0].getBoundingClientRect();
      const last = cards[count - 1].getBoundingClientRect();
      if (!first.width || Math.abs(first.height - last.height) > 1 || last.top <= first.bottom) {
        throw Error(`作品墙首尾卡片布局异常：${theme}/${size}`);
      }
    }
  }
  Object.assign(APPEARANCE, originalAppearance);
  applyAppearance(false);
  await paint();
  scrollTo(0, document.documentElement.scrollHeight);
  await paint();
  const lastCard = wallCards()[count - 1];
  if (lastCard.dataset.id !== `w${count - 1}`) throw Error('长列表末尾作品缺失');
  lastCard.focus();
  const originTop = lastCard.getBoundingClientRect().top;
  lastCard.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
  await waitFor(() => !document.querySelector('#immersiveRoot').hidden, '末尾作品键盘打开失败');
  await paint();
  start = performance.now();
  document.querySelector('[data-im-action="close"]').click();
  await waitFor(() => document.querySelector('#immersiveRoot').hidden, '末尾作品详情无法关闭');
  await paint();
  result.restoreOrigin = performance.now() - start;
  const restoredTop = lastCard.getBoundingClientRect().top;
  if (document.activeElement.dataset.id !== `w${count - 1}` || Math.abs(restoredTop - originTop) > 3) {
    throw Error(`长列表末尾打开详情后没有还原焦点或卡片位置：${originTop} -> ${restoredTop}`);
  }
  return result;
}

async function trial(browser, base, count, score, before) {
  const page = await browser.newPage({viewport:{width:1440,height:900}, reducedMotion:'reduce'});
  await page.addInitScript(() => performance.setResourceTimingBufferSize(10000));
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  if (args.includes('--memory')) await page.exposeFunction('browserMemory', () => browserMemory(browser));
  const control = path.join(base, '.pea-control');
  const archive = path.join(base, 'data', 'library.json');
  fs.writeFileSync(archive, before);
  const start = performance.now();
  const child = spawn(process.env.PEA_PYTHON || 'python', ['-B','-X','utf8','-u','server.py'], {
    cwd:base, windowsHide:true, stdio:['ignore','pipe','inherit'],
    env:{...process.env, PEA_PROVIDER_CONFIG_DIR:path.join(path.dirname(base), 'config'),
      GRDAG_BASE_DIR:base, GRDAG_NO_BROWSER:'1', GRDAG_SKIP_PROXY_DETECT:'1', GRDAG_PORT:'0'},
  });
  const exited = once(child, 'close');
  const lines = readline.createInterface({input:child.stdout});
  let service;
  try {
    for await (const line of lines) if (line.includes('http://127.0.0.1:')) break;
    service = JSON.parse(fs.readFileSync(path.join(control, 'service.json'), 'utf8'));
    assert.equal(service.pid, child.pid);
    const startup = performance.now() - start;
    await page.goto(`http://127.0.0.1:${service.port}`);
    await page.waitForFunction(n => document.querySelector('#searchInput').oninput && S.works.length === n, count);
    const result = await page.evaluate(measure, {count,score});
    result.startup = startup;
    const session = await page.context().newCDPSession(page);
    await session.send('HeapProfiler.collectGarbage');
    result.heapMiB = (await session.send('Runtime.getHeapUsage')).usedSize / 1048576;
    assert.deepEqual(errors, []);
    assert.equal(JSON.parse(fs.readFileSync(archive, 'utf8')).works[0].rating, score);
    const backupDir = path.join(base, 'backups');
    const latest = fs.readdirSync(backupDir).filter(name => name.startsWith('library_')).sort().at(-1);
    assert.ok(before.equals(fs.readFileSync(path.join(backupDir, latest))), '写前快照与原档案不一致');
    return result;
  } finally {
    await page.close();
    if (service) fs.writeFileSync(path.join(control, 'stop-' + service.stop), '');
    else if (child.exitCode === null) child.kill();
    const [code] = await exited;
    if (service) assert.equal(code, 0);
  }
}

async function main() {
  const browser = await chromium.launch({channel:'msedge', headless:true});
  try {
    const cover = await makeCover(browser);
    console.log(`Edge ${browser.version()} · ${width} × ${width * 1.5} JPEG · ${cover.length} bytes · 中位数，时间单位 ms`);
    for (const count of sizes.length ? sizes : [200,500,1000,3000]) {
      assert.ok(Number.isInteger(count) && count >= 100 && count % 10 === 0);
      const temp = fs.realpathSync(os.tmpdir());
      const root = fs.mkdtempSync(path.join(temp, 'pea-performance-'));
      try {
        const base = path.join(root, 'app');
        fs.mkdirSync(base);
        const before = prepare(base, count, cover);
        const rows = [];
        for (const score of [8.5,9,9.5]) {
          const row = await trial(browser, base, count, score, before);
          if (process.env.PEA_PERF_VERBOSE) console.log(count, score, JSON.stringify(row));
          rows.push(row);
        }
        const median = {};
        for (const key of Object.keys(rows[0])) {
          median[key] = Number(rows.map(row => row[key]).sort((a,b) => a - b)[1].toFixed(2));
        }
        console.log(count, JSON.stringify(median));
      } finally {
        assert.equal(path.dirname(fs.realpathSync(root)), temp);
        assert.ok(path.basename(root).startsWith('pea-performance-'));
        fs.rmSync(root, {recursive:true, force:true, maxRetries:3});
      }
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
