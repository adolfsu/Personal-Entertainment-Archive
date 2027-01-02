// node tests/update-smoke.cjs [旧程序目录 [过渡版目录]]。无参数时自测模拟后续包。
// 模块版可传一个 v1.21.0 或 v1.22.0 目录，或依次传 v1.20.1、v1.21.0，按真实升级顺序验收。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cp = require("node:child_process");
const { createHash } = require("node:crypto");
const { chromium } = require(process.env.PEA_PLAYWRIGHT || "playwright");
const source = path.resolve(__dirname, "..");
const versionOf = folder => fs.readFileSync(path.join(folder, "VERSION"), "utf8").trim();
const hasModules = folder => fs.existsSync(path.join(folder, "archive_core"));
const coreModules = ["__init__.py", "schema.py", "storage.py", "backup.py", "catalog.py", "sources.py", "http_api.py"];
const sourceModules = ["douban_game.py", "provenance.py", "provider_config.py", "source_health.py", "tmdb_api.py"];
const exchangeModules = ["assistant_exchange.py", "bundle_ledger.py", "cover_pack.py", "exchange_sync.py", "exchange_reports.py", "jianguoyun.py"];

function moduleFiles(folder) {
  // 旧模块版还没有数据源扩展；逐端核对清单，避免只测到新旧目录的共同子集。
  const expected = /^1\.22\.\d+$/.test(versionOf(folder)) ? coreModules : [...coreModules, ...sourceModules];
  const modules = path.join(folder, "archive_core");
  if (folder === source) expected.push(...exchangeModules);
  else if (fs.existsSync(path.join(modules, "assistant_exchange.py"))) expected.push("assistant_exchange.py");
  assert.ok(fs.lstatSync(modules).isDirectory(), "模块目录不能是链接");
  const files = fs.readdirSync(modules, {withFileTypes:true}).filter(entry => entry.name.endsWith(".py"));
  assert.ok(files.every(entry => entry.isFile()), "模块必须是普通文件");
  assert.deepEqual(files.map(entry => entry.name).sort(), [...expected].sort(), "请复核该版本的模块复制清单");
  return expected;
}

function upgradePath() {
  const args = process.argv.slice(2).map(folder => path.resolve(folder));
  assert.ok(args.length <= 2, "最多指定旧版和过渡版两个程序目录");
  const [installed = source, bridge] = args;
  if (bridge) {
    assert.equal(versionOf(installed), "1.20.1");
    assert.equal(versionOf(bridge), "1.21.0");
    assert.ok(!hasModules(installed) && !hasModules(bridge), "原版和过渡版不能带后端模块");
    assert.ok(hasModules(source), "两段验收的目标必须是模块版");
    return [[installed, bridge], [bridge, source]];
  }
  assert.ok(versionOf(installed) !== "1.20.1" || !hasModules(source), "v1.20.1 不能直升模块版，请追加 v1.21.0 过渡版目录");
  return [[installed, source]];
}
const python = process.env.PEA_PYTHON || "python";
const names = ["web", "server.py", "update_release.py", "VERSION", "启动.bat", "desktop.ps1", "启动命令行.bat", "README.md", "使用说明.md", "CHANGELOG.md", "发布说明.md"];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function until(fn) {
  const deadline = Date.now() + 35000;
  while (Date.now() < deadline) {
    try { const value = await fn(); if (value) return value; } catch {}
    await pause(150);
  }
  throw Error("Timed out waiting for update");
}

function zipNames(archive) {
  const script = "import json,sys,zipfile; print(json.dumps(zipfile.ZipFile(sys.argv[1]).namelist()))";
  const result = cp.spawnSync(python, ["-c", script, archive], {encoding:"utf8", windowsHide:true});
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

function extractZip(archive, target) {
  fs.mkdirSync(target, {recursive:true});
  const script = "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])";
  const result = cp.spawnSync(python, ["-c", script, archive, target], {encoding:"utf8", windowsHide:true});
  assert.equal(result.status, 0, result.stderr);
}

async function checkCompletePackage(root) {
  const dist = path.join(root, "dist"), live = path.join(root, "empty");
  const env = {...process.env, GRDAG_BASE_DIR:live, GRDAG_PORT:"0", GRDAG_NO_BROWSER:"1",
    GRDAG_SKIP_PROXY_DETECT:"1", PEA_TMDB_READ_TOKEN:"", PEA_PROVIDER_CONFIG_DIR:path.join(root, "config")};
  const built = cp.spawnSync(python, ["-B", "update_release.py", "build-full", "--out", dist], {
    cwd:source, windowsHide:true, encoding:"utf8", env
  });
  assert.equal(built.status, 0, built.stderr);
  const version = versionOf(source);
  const metadata = JSON.parse(fs.readFileSync(path.join(dist, "pea-full-" + version + ".json"), "utf8"));
  assert.equal(metadata.packageType, "full");
  assert.equal(metadata.version, version);
  const archive = path.join(dist, metadata.package);
  const names = zipNames(archive);
  assert.ok(names.includes("pea-full.json"));
  assert.ok(names.includes("runtime/python/python.exe"));
  assert.ok(names.includes("娱乐档案.exe"));
  assert.ok(names.every(name => !/^(data|backups|config|settings)(\/|\.|$)/i.test(name)), names.join("\n"));
  extractZip(archive, live);
  assert.equal(fs.existsSync(path.join(live, "data")), false);
  const control = path.join(live, ".pea-control");
  const record = path.join(control, "service.json");
  const child = cp.spawn(path.join(live, "runtime", "python", "python.exe"), ["-B", "server.py"], {
    cwd:live, windowsHide:true, env
  });
  try {
    const service = await until(() => fs.existsSync(record) && JSON.parse(fs.readFileSync(record, "utf8")));
    assert.equal(service.pid, child.pid);
    const response = await fetch("http://127.0.0.1:" + service.port + "/api/bootstrap", {signal:AbortSignal.timeout(5000)});
    assert.equal(response.status, 200);
    const snapshot = await response.json();
    assert.equal(snapshot.version, version);
    assert.deepEqual(snapshot.works, []);
    fs.writeFileSync(path.join(control, "stop-" + service.stop), "");
    await until(() => child.exitCode !== null && !fs.existsSync(record));
    assert.equal(child.exitCode, 0);
    console.log("full", version, "empty archive started and stopped");
  } finally {
    if (child.exitCode === null) child.kill();
  }
}

function copyApp(folder, target) {
  fs.mkdirSync(target);
  for (const name of names) fs.cpSync(path.join(folder, name), path.join(target, name), {recursive:true});
  const modules = path.join(folder, "archive_core");
  if (fs.existsSync(modules)) {
    const dest = path.join(target, "archive_core");
    fs.mkdirSync(dest);
    for (const name of moduleFiles(folder)) fs.copyFileSync(path.join(modules, name), path.join(dest, name));
  }
}

function contents(folder, entries) {
  const files = new Map();
  function visit(name) {
    const file = path.join(folder, name);
    if (fs.statSync(file).isDirectory()) {
      for (const child of fs.readdirSync(file)) visit(path.join(name, child));
    } else files.set(name, fs.readFileSync(file));
  }
  for (const name of entries) if (fs.existsSync(path.join(folder, name))) visit(name);
  return files;
}

function seedArchive(live) {
  const library = {version:2, works:[{id:"w", title:"跨版本作品", category:"book", rating:8,
    cover:"covers/sample.jpg", experiences:[{date:"2020-05-02", content:"升级前的阅读记录"}],
    extra:{旧字段:"保留"}}], series:[]};
  for (const [name, data] of [
    ["data/library.json", JSON.stringify(library, null, 2)],
    ["data/covers/sample.jpg", "cover fixture"], ["data/audio/sample.mp3", "music fixture"],
    ["backups/library_20260101_123456.json", '{"works":[]}'],
    ["backups/.undo-boundary", "library_20260101_123456.json"], ["runtime/keep", "runtime fixture"],
  ]) {
    const file = path.join(live, name);
    fs.mkdirSync(path.dirname(file), {recursive:true});
    fs.writeFileSync(file, data);
  }
}

function prepareRelease(incoming, scenario, simulate) {
  if (simulate) {
    const version = path.join(incoming, "VERSION");
    const current = fs.readFileSync(version, "utf8").trim();
    const [major, minor, patch] = current.split(".").map(Number);
    const next = [major, minor, patch + 1].join(".");
    if (scenario === "same") return;
    fs.writeFileSync(version, next);
    fs.writeFileSync(path.join(incoming, "CHANGELOG.md"), "## [" + next + "]\n本次修复预览 <测试>\n");
    const index = path.join(incoming, "web/index.html");
    fs.writeFileSync(index, fs.readFileSync(index, "utf8").replaceAll("?v=" + current, "?v=" + next));
    if (scenario === "health-failure") {
      const server = path.join(incoming, "server.py");
      const code = fs.readFileSync(server, "utf8");
      assert.ok(code.includes("httpd.archive_ready = work_count"));
      fs.writeFileSync(server, code.replace("httpd.archive_ready = work_count", "httpd.archive_ready = False and work_count"));
    }
    if (scenario === "success") {
      // 仅在模拟新版中替换坚果云网络传输，实际执行同步检查、回执及镜像生成逻辑。
      const script = path.join(incoming, "server.py");
      const stub = [
        'from types import SimpleNamespace',
        'from pathlib import Path',
        'sink = Path(os.environ["PEA_TEST_EXCHANGE"])',
        '_exchange.config.client = lambda: SimpleNamespace(destination="fixture", ensure=lambda: None,',
        '    list_bundles=lambda: [], upload=lambda name, data: (sink / name).write_bytes(data))',
      ].join("\n");
      const main = 'if __name__ == "__main__":';
      fs.writeFileSync(script, fs.readFileSync(script, "utf8").replace(main, stub + "\n" + main));
    }
    return;
  }
  if (["success", "tamper", "state-retry", "missing-schema"].includes(scenario)) return;
  const server = path.join(incoming, "server.py");
  const entry = 'if __name__ == "__main__":';
  const code = fs.readFileSync(server, "utf8");
  assert.ok(code.includes(entry));
  let check = "raise SystemExit(21)";
  if (scenario === "missing-module") {
    // 构建目录里有该依赖。根目录散放的 Python 文件会被打包清单略过。
    fs.writeFileSync(path.join(incoming, "archive_schema_fixture.py"), "LIB_VERSION = 2\n");
    check = "import archive_schema_fixture";
  } else if (scenario.startsWith("module-")) {
    const modules = path.join(incoming, "archive_core");
    fs.mkdirSync(modules, {recursive:true});
    fs.closeSync(fs.openSync(path.join(modules, "__init__.py"), "a"));
    const probe = scenario === "module-rollback" ? 'raise RuntimeError("module startup failure")' : 'from pathlib import Path\nPath("module-loaded").touch()';
    fs.writeFileSync(path.join(modules, "probe.py"), probe);
    check = "import archive_core.probe";
  }
  fs.writeFileSync(server, code.replace(entry, entry + "\n    " + check));
}

// 只替换联网传输，保留新版的清单解析、双源下载、校验和状态持久化。
const fixtureServer = [
  "import shutil, json, os, time, server, update_release as u",
  "from pathlib import Path",
  'meta = Path(os.environ["PEA_SMOKE_META"])',
  'package = Path(os.environ["PEA_SMOKE_ZIP"])',
  'scenario = os.environ["PEA_SMOKE_SCENARIO"]',
  'def local_release(url, hosts):',
  '    assert u.is_safe_download(url, hosts)',
  '    mirror = hosts == u.CNB_HOSTS',
  '    source = "CNB" if mirror else "GitHub"',
  '    file = meta if url.endswith(u.METADATA) else package',
  '    with (meta.parent / "requests.log").open("a", encoding="utf-8") as log:',
  '        print(source, file.suffix, file=log)',
  '    if scenario == "offline":',
  '        time.sleep(0.6)',
  '        raise TimeoutError()',
  '    if file == package and not mirror and scenario == "mirror":',
  '        raise u.HTTPError(url, 503, "unavailable", None, None)',
  '    return file.open("rb")',
  'if os.environ["PEA_SMOKE_CURRENT"] == "1":',
  '    u.open_release = local_release',
  '    config = server._exchange.config.path',
  '    config.parent.mkdir(parents=True, exist_ok=True)',
  '    config.write_text(json.dumps(dict(url="https://dav.invalid/", account="test@example.invalid", folder="Test-Sync")))',
  '    (config.parent / "credential.fixture").write_bytes(b"placeholder")',
  'else:',
  '    u.fetch_release = lambda: json.loads(meta.read_bytes())',
  '    u.download_package = lambda release, path: shutil.copyfile(package, path)',
  'if os.environ["PEA_SMOKE_SCENARIO"] == "state-retry":',
  '    state = Path(os.environ["GRDAG_BASE_DIR"]) / ".pea-updates" / "state.json"',
  '    replace = os.replace',
  '    def deny_failed(src, dst, *args, **kwargs):',
  '        if Path(dst) == state:',
  '            data = json.loads(Path(src).read_bytes())',
  '            if data.get("phase") == "failed":',
  '                print("denied failed state", data["job"], flush=True)',
  '                raise PermissionError("simulated failed state replacement")',
  '        return replace(src, dst, *args, **kwargs)',
  '    os.replace = deny_failed',
  "raise SystemExit(server.main() or 0)"
].join("\n");

// 仅在本次临时发包副本模拟遗漏真实模块。按正常入口构建、校验，遗漏文件不进入包。
const omitSchema = [
  "from pathlib import Path",
  "import server, update_release",
  "schema = Path('archive_core/schema.py')",
  "omitted = schema.rename('schema.omitted')",
  "try:",
  "    update_release.main()",
  "finally:",
  "    omitted.rename(schema)",
].join("\n");

function providerConfig(root) {
  const configured = process.env.PEA_PROVIDER_CONFIG_DIR;
  if (configured && path.isAbsolute(configured) && path.dirname(path.resolve(configured)) === path.resolve(os.tmpdir())) {
    try {
      const resolved = fs.realpathSync(configured);
      if (fs.lstatSync(configured).isDirectory() && path.dirname(resolved) === fs.realpathSync(os.tmpdir())) return resolved;
    } catch { /* 不读取无效目录的配置，改用本次场景目录。 */ }
  }
  return path.join(root, "config");
}

async function checkDownload(page, origin, request, scenario, dist, live, manifest) {
  const calls = () => fs.readFileSync(path.join(dist, "requests.log"), "utf8").trim().split(/\r?\n/);
  const downloads = () => calls().filter(line => line.endsWith(".zip"));
  const status = () => request("/api/update/status");
  const about = async () => {
    if (scenario === "success") await page.locator("#sidebarToggle").click();
    await page.locator("#menuBtn").click();
    await page.locator('#settingsModal [data-settings-tab="about"]').click();
  };
  const dialog = page.locator("#confirmModal.show");
  const startup = page.waitForResponse(origin + "/api/update/check?startup=1");
  await page.goto(origin);
  await page.waitForFunction(() => document.getElementById("sidebarArchiveSummary").textContent.trim());
  if (scenario === "offline") {
    await page.locator("#searchInput").fill("跨版本作品");
    await page.locator('#searchDropdown [data-drop-id="w"]').waitFor();
    await page.keyboard.press("Escape");
  }
  const result = await (await startup).json();
  if (["offline", "same", "bad-manifest"].includes(scenario)) {
    assert.equal(result.status, scenario === "same" ? "current" : "skipped");
    assert.equal(await dialog.count(), 0);
    assert.ok(!await page.locator("#toast.err.show").count());
    const count = calls().length;
    const again = page.waitForResponse(origin + "/api/update/check?startup=1");
    await page.reload();
    await again;
    assert.equal(calls().length, count, "同一服务刷新页面不应再次访问发布源");
    await about();
    await page.locator("#updateCheck").click();
    const message = {same:/没有比当前版本更新/, offline:/暂时无法检查更新/, "bad-manifest":/官方仓库或版本/};
    await page.locator("#updateStatus").getByText(message[scenario]).waitFor();
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(downloads(), []);
    assert.equal((await status()).job, undefined);
    return;
  }
  await dialog.waitFor();
  assert.match(await page.locator("#confirmTitle").innerText(), /发现新版本/);
  assert.ok((await page.locator("#confirmTitle").innerText()).includes(manifest.version));
  assert.ok((await page.locator("#confirmMessage").innerText()).includes("本次修复预览 <测试>"));
  assert.deepEqual(calls(), ["GitHub .json"]);
  const root = path.join(live, ".pea-updates");
  const zip = path.join(dist, "pea-update.zip");
  const size = fs.statSync(zip).size;
  if (scenario === "state-retry") fs.appendFileSync(zip, Buffer.from([1]));
  if (scenario === "success") {
    await dialog.getByText("现在更新").click();
    await page.locator("#toast").getByText("已就绪，重启后更新").waitFor();
    await about();
  } else {
    await dialog.getByText("稍后").click();
    assert.equal((await status()).job, undefined);
    await about();
    await page.locator("#updateCheck").click();
    await dialog.waitFor();
    assert.deepEqual(downloads(), []);
    await dialog.getByText("现在更新").click();
  }
  if (scenario === "tamper" || scenario === "state-retry") {
    await page.locator("#updateStatus").getByText(/SHA-256/).waitFor();
    const failed = await status();
    assert.equal(failed.phase, "failed");
    assert.deepEqual(fs.readdirSync(root), ["state.json"]);
    assert.deepEqual(downloads(), ["GitHub .zip"]);
    await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {value:{writeText(text){ window.report = text; }}}));
    await page.locator("#updateCopy").click();
    const report = await page.evaluate(() => window.report);
    for (const text of [failed.job, "SHA-256", "处理方", "下一步", "批次", "回执"]) assert.ok(report.includes(text));
    assert.ok(!report.includes(live));
    if (scenario === "tamper") return;
    assert.equal(JSON.parse(fs.readFileSync(path.join(root, "state.json"), "utf8")).phase, "downloading");
    fs.truncateSync(zip, size);
    await page.locator("#updateCheck").click();
    await dialog.getByText("现在更新").click();
  }
  await page.locator("#updateStatus").getByText("已就绪，重启后更新").waitFor();
  const ready = await status();
  assert.equal(ready.phase, "ready");
  assert.equal(ready.sha256, manifest.sha256);
  const job = path.join(root, ready.job);
  assert.deepEqual(fs.readdirSync(job).sort(), ["pea-update.json", "pea-update.zip"]);
  assert.deepEqual(fs.readFileSync(path.join(job, "pea-update.zip")), fs.readFileSync(zip));
  if (scenario === "mirror") {
    assert.deepEqual(downloads(), ["GitHub .zip", "CNB .zip"]);
    const count = calls().length;
    await page.reload();
    await about();
    await page.locator("#updateStatus").getByText("已就绪，重启后更新").waitFor();
    assert.equal(calls().length, count);
    assert.equal(await dialog.count(), 0);
  }
}

function checksums(root, names) {
  return new Map([...contents(root, names)].map(([name, data]) => [name, createHash("sha256").update(data).digest("hex")]));
}

async function restartReady({page, live, root, incoming, isolated, first, child, control, readService,
                             scenario, program, original, preserved, manifest, request, origin}) {
  const updates = path.join(live, ".pea-updates");
  const state = () => JSON.parse(fs.readFileSync(path.join(updates, "state.json"), "utf8"));
  const work = path.join(updates, state().job);
  const archive = checksums(live, preserved), config = checksums(root, ["config"]);
  assert.ok([...config.keys()].some(name => name.endsWith("jianguoyun.json")));
  fs.writeFileSync(path.join(control, "stop-" + first.stop), "");
  await until(() => child.exitCode !== null);
  const exchange = fs.mkdtempSync(path.join(root, "sync-"));
  const fault = [
    "import os, server",
    "from pathlib import Path",
    "replace = os.replace",
    "def fail_midway(src, dst):",
    '    if Path(src).parent.name == "new" and Path(src).name == "web":',
    '        assert Path("server.py").is_file() and Path("VERSION").read_text().strip() != server.VERSION',
    '        Path("fault-confirmed").touch()',
    '        raise PermissionError("fixture")',
    "    return replace(src, dst)",
    "os.replace = fail_midway",
    "raise SystemExit(server.main() or 0)",
  ].join("\n");
  const entry = scenario === "move-failure" ? ["-c", fault] : ["server.py"];
  const launcher = cp.spawn(python, ["-B", ...entry], {cwd:live, windowsHide:true, stdio:"ignore",
    env:{...isolated, GRDAG_BASE_DIR:live, GRDAG_PORT:String(first.port), PEA_TEST_EXCHANGE:exchange}});
  try {
    const done = await until(() => ["installed", "rolled-back", "failed"].includes(state().phase) && state());
    const success = scenario === "success";
    assert.equal(done.phase, success ? "installed" : "rolled-back", done.message);
    const version = success ? manifest.version : first.version;
    const active = readService();
    assert.equal(active.instance, done.job);
    assert.equal(active.port, first.port);
    assert.notEqual(active.pid, first.pid);
    const snapshot = await request("/api/bootstrap");
    assert.equal(snapshot.version, version);
    assert.equal(snapshot.versionStale, false);
    assert.equal(snapshot.dataState, "normal");
    assert.equal(snapshot.works[0].title, "跨版本作品");
    assert.equal(snapshot.works[0].experiences[0].content, "升级前的阅读记录");
    assert.equal((await request("/api/exchange/config")).folder, "Test-Sync");
    assert.deepEqual(checksums(live, preserved), archive);
    assert.deepEqual(checksums(root, ["config"]), config);
    assert.deepEqual(contents(live, program), success ? contents(incoming, program) : original);
    // 新版成功启动时模拟无发布；回退后验证服务优先返回错误报告。
    if (success) {
      await page.route("**/api/update/check?startup=1", route => route.fulfill({json:{ok:true, status:"skipped"}}));
    }
    await page.reload();
    await page.waitForFunction(v => typeof S !== "undefined" && S.version === v && S.works.length === 1, version);
    assert.ok((await page.locator("#brandSub").textContent()).includes(version));
    if (success) {
      assert.deepEqual(contents(path.join(work, "previous"), program), original);
      const sync = await fetch(origin + "/api/exchange/check", {method:"POST", body:"{}",
        headers:{Origin:origin, "Content-Type":"application/json"}}).then(response => response.json());
      assert.ok(sync.ok && sync.mirrorUploaded, sync.error || JSON.stringify(sync.errors));
      const mirror = fs.readdirSync(exchange).find(name => name.startsWith("mirror_snapshot_"));
      assert.equal(JSON.parse(fs.readFileSync(path.join(exchange, mirror))).works[0].title, "跨版本作品");
    } else {
      await page.locator("#toast").getByText(/已恢复上一版/).waitFor();
      if (scenario === "move-failure") assert.ok(fs.existsSync(path.join(live, "fault-confirmed")));
      assert.equal(done.report.operation, scenario === "move-failure" ? "替换程序文件" : "新版启动自检");
      assert.ok(!JSON.stringify(done.report).includes(root));
      await page.locator("#menuBtn").click();
      await page.locator('[data-settings-tab="about"]').click();
      await page.locator("#updateIssueDetails").getByText(/已回退/).waitFor();
    }
    console.log(scenario, done.phase, version, "matching SHA-256 files", archive.size, "config", config.size);
  } finally {
    if (fs.existsSync(path.join(control, "service.json"))) fs.writeFileSync(path.join(control, "stop-" + readService().stop), "");
    await until(() => launcher.exitCode !== null);
  }
}

async function runScenario(browser, root, scenario, expected, installed, target, previous) {
  const oldVersion = versionOf(installed);
  const live = previous?.live || path.join(root, "live");
  const incoming = path.join(root, "release"), dist = path.join(root, "dist");
  if (!previous) copyApp(installed, live);
  if (installed === target && ["move-failure", "health-failure"].includes(scenario)) {
    // 即便回退检查分支发生回归，也禁止测试副本访问实际发布源。
    fs.appendFileSync(path.join(live, "update_release.py"),
      "\nif os.environ.get('PEA_UPDATE_INSTANCE'):\n    fetch_release = lambda: None\n");
  }
  copyApp(target, incoming);
  prepareRelease(incoming, scenario, installed === target);
  const entry = scenario === "missing-schema" ? ["-c", omitSchema] : ["update_release.py"];
  // 构建、安装、回退只沿用临时根直接子目录或当前场景的配置，绝不继承用户令牌。
  const isolated = {...process.env, PEA_TMDB_READ_TOKEN:"",
    PEA_PROVIDER_CONFIG_DIR:installed === target ? path.join(root, "config") : providerConfig(root),
    GRDAG_PORT:"0", GRDAG_NO_BROWSER:"1", GRDAG_SKIP_PROXY_DETECT:"1"};
  const built = cp.spawnSync(python, ["-B", ...entry, "build", "--out", dist], {
    cwd:incoming, windowsHide:true, encoding:"utf8", env:{...isolated, GRDAG_BASE_DIR:incoming}
  });
  assert.equal(built.status, 0, built.stderr);
  const zip = path.join(dist, "pea-update.zip"), meta = path.join(dist, "pea-update.json");
  const updateNames = zipNames(zip);
  assert.ok(updateNames.includes("pea-update.json"));
  assert.ok(updateNames.every(name => !/^(data|backups|runtime|config|settings)(\/|\.|$)/i.test(name)), updateNames.join("\n"));
  assert.ok(!updateNames.includes("pea-full.json"));
  if (scenario === "tamper") {
    const bytes = fs.readFileSync(zip);
    bytes[0] ^= 1;
    fs.writeFileSync(zip, bytes);
  }
  const manifest = JSON.parse(fs.readFileSync(meta, "utf8"));
  const newVersion = versionOf(incoming);
  assert.equal(manifest.version, newVersion);
  if (target === source) {
    const suffix = "/releases/download/v" + newVersion + "/pea-update.zip";
    assert.equal(manifest.packageType, "update");
    assert.equal(manifest.downloadUrl, "https://github.com/adolfsu/Personal-Entertainment-Archive" + suffix);
    assert.equal(manifest.mirrorDownloadUrl, "https://cnb.cool/adolfsu/Personal-Entertainment-Archive/-" + suffix);
  }
  if (scenario === "bad-manifest") {
    fs.writeFileSync(meta, JSON.stringify({...manifest, downloadUrl:"https://example.org/foreign.zip"}));
  }
  const program = [...names, "archive_core"];
  const hadModules = fs.existsSync(path.join(live, "archive_core"));
  const original = contents(live, program);
  if (previous) assert.deepEqual(original, contents(installed, program));
  else seedArchive(live);
  const control = path.join(live, ".pea-control");
  const record = path.join(control, "service.json");
  const readService = () => JSON.parse(fs.readFileSync(record, "utf8"));
  const mobile = scenario === "success";
  const page = await browser.newPage({viewport:mobile ? {width:390,height:844} : {width:1360,height:900}, reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  const child = cp.spawn(python, ["-B", "-c", fixtureServer], {
    cwd:live, windowsHide:true,
    env:{...isolated, GRDAG_BASE_DIR:live,
      PEA_SMOKE_ZIP:zip, PEA_SMOKE_META:meta, PEA_SMOKE_SCENARIO:scenario,
      PEA_SMOKE_CURRENT:installed === target ? "1" : "0"}
  });
  let output = "";
  child.stdout.on("data", x => output += x);
  child.stderr.on("data", x => output += x);
  try {
    const first = await until(readService);
    assert.equal(first.pid, child.pid);
    const origin = "http://127.0.0.1:" + first.port;
    const request = endpoint => fetch(origin + endpoint, {signal:AbortSignal.timeout(1500)}).then(response => response.json());
    const health = await request("/api/update/health");
    assert.equal(health.version, oldVersion);
    const preserved = ["data", "backups", "runtime"];
    const before = contents(live, preserved);
    if (previous) assert.deepEqual(before, previous.before);
    if (installed === target) {
      await checkDownload(page, origin, request, scenario, dist, live, manifest);
      assert.deepEqual(readService(), first);
      assert.deepEqual(contents(live, program), original);
      assert.deepEqual(contents(live, preserved), before);
      assert.equal((await request("/api/update/health")).version, oldVersion);
      if (["success", "move-failure", "health-failure"].includes(scenario)) {
        await restartReady({page, live, root, incoming, isolated, first, child, control, readService,
          scenario, program, original, preserved, manifest, request, origin});
      }
      console.log(scenario, "OK · archive preserved");
      return;
    }
    // 历史程序的安装器可能重启到当前页面，隔离新版的启动检查。
    await page.route("**/api/update/check?startup=1", route => route.fulfill({json:{ok:true, status:"skipped"}}));
    await page.goto(origin);
    await page.waitForFunction(() => document.getElementById("sidebarArchiveSummary").textContent.trim());
    if (mobile) await page.locator("#sidebarToggle").click();
    await page.locator("#menuBtn").click();
    // 第一段可能运行旧版，旧设置页没有分组导航。
    const about = page.locator('#settingsModal [data-settings-tab="about"]');
    if (await about.count()) await about.click();
    await page.locator("#updateCheck").click();
    await page.locator("#updateStatus").getByText("可更新到 v" + newVersion + "。").waitFor();
    await page.evaluate(() => { window.confirm = () => false; });
    await page.locator("#updateInstall").click();
    // 取消不应创建任务。连续升级保留第一段的已安装状态，普通场景没有旧任务。
    assert.equal((await request("/api/update/status")).job, previous?.job);
    await page.evaluate(() => { window.confirm = () => true; });
    await page.locator("#updateInstall").click();
    const state = await until(async () => {
      const result = await request("/api/update/status");
      if (previous && result.job === previous.job) return false;
      return ["installed", "failed", "rolled-back"].includes(result.phase) && result;
    });
    assert.equal(state.phase, expected, state.message);
    const job = path.join(live, ".pea-updates", state.job);
    const final = readService();
    const version = expected === "installed" ? newVersion : oldVersion;
    const after = await request("/api/update/health");
    assert.equal(final.port, first.port);
    assert.equal(after.version, version);
    assert.equal(after.instance, final.instance);
    const index = await fetch(origin + "/", {signal:AbortSignal.timeout(3000)});
    assert.equal(await index.text(), fs.readFileSync(path.join(live, "web/index.html"), "utf8"));
    const snapshot = await request("/api/bootstrap");
    assert.equal(snapshot.version, version);
    assert.equal(snapshot.versionStale, false);
    assert.equal(snapshot.works[0].extra.旧字段, "保留");
    assert.equal(snapshot.undoAvailable, false);
    assert.deepEqual(contents(live, preserved), before);
    assert.deepEqual(contents(live, program), expected === "installed" ? contents(incoming, program) : original);
    if (expected === "failed") {
      assert.deepEqual(final, first);
      assert.ok(!fs.existsSync(path.join(job, "new")));
      assert.ok(!fs.existsSync(path.join(job, "runner.py")));
      const reason = scenario === "tamper" ? /校验|大小/ : /不允许的文件/;
      assert.match(state.message, reason);
      await page.locator("#updateStatus").getByText(reason).waitFor();
    } else {
      assert.equal(final.instance, state.job);
      assert.notEqual(final.instance, first.instance);
      assert.deepEqual(fs.readFileSync(path.join(job, "runner.py")), original.get("update_release.py"));
      // 等待设置页自动重载，确认安装或回退后的脚本能真正启动并检索原档案。
      await page.waitForFunction(expectedVersion => typeof S !== "undefined" && S.version === expectedVersion &&
        S.works.some(work => work.id === "w") && !document.querySelector("#updateCheck")?.isConnected, version);
      await page.locator("#searchInput").fill("跨版本作品");
      await page.locator('#searchDropdown [data-drop-id="w"]').waitFor();
      if (expected === "installed") assert.deepEqual(contents(path.join(job, "previous"), program), original);
      if (scenario === "module-install") assert.ok(fs.existsSync(path.join(live, "module-loaded")));
      if (expected === "rolled-back") assert.equal(fs.existsSync(path.join(live, "archive_core")), hadModules);
      if (scenario === "missing-schema") {
        assert.match(fs.readFileSync(path.join(job, "update.log"), "utf8"), /ModuleNotFoundError.*archive_core\.schema/);
        assert.ok(!fs.existsSync(path.join(job, "new/archive_core/schema.py")));
      }
      if (scenario === "module-rollback" || scenario === "missing-module") {
        const reason = scenario === "missing-module" ? /ModuleNotFoundError.*archive_schema_fixture/ : /module startup failure/;
        assert.match(fs.readFileSync(path.join(job, "update.log"), "utf8"), reason);
      }
    }
    console.log(oldVersion, "->", newVersion, scenario, state.phase, "port", first.port, "preserved", before.size);
    return {root, live, before, job:state.job};
  } catch (error) {
    console.error(scenario, root, output);
    throw error;
  } finally {
    await page.close();
    if (fs.existsSync(record)) {
      fs.writeFileSync(path.join(control, "stop-" + readService().stop), "");
      await until(() => !fs.existsSync(record));
    } else if (child.exitCode === null) child.kill();
  }
}

function scenariosFor(installed, target) {
  if (installed === target) {
    return ["success", "move-failure", "health-failure", "mirror", "tamper", "bad-manifest", "offline", "same", "state-retry"].map(name => [name]);
  }
  const scenarios = [["success", "installed"], ["tamper", "failed"], ["rollback", "rolled-back"]];
  if (versionOf(installed) === "1.20.1") scenarios.push(["module-rejected", "failed"], ["missing-module", "rolled-back"]);
  else scenarios.push(["module-install", "installed"], ["module-rollback", "rolled-back"]);
  if (hasModules(target)) scenarios.push(["missing-schema", "rolled-back"]);
  return scenarios;
}

function cleanup(temp, root) {
  assert.equal(path.dirname(fs.realpathSync(root)), temp);
  assert.ok(path.basename(root).startsWith("pea-update-smoke-"));
  fs.rmSync(root, {recursive:true, maxRetries:5, retryDelay:200});
}

(async () => {
  const stages = upgradePath();
  const browser = await chromium.launch({channel:"msedge", headless:true});
  try {
    const temp = fs.realpathSync(os.tmpdir());
    const firstInstall = fs.mkdtempSync(path.join(temp, "pea-update-smoke-full-"));
    try { await checkCompletePackage(firstInstall); }
    finally { cleanup(temp, firstInstall); }
    let previous;
    for (const [installed, target] of stages) {
      for (const [scenario, expected] of scenariosFor(installed, target)) {
        const root = fs.mkdtempSync(path.join(temp, "pea-update-smoke-"));
        // 第二段成功用例从实际安装的过渡版继续，其他用例各用一份独立模拟档案。
        const resume = scenario === "success" && previous;
        let result;
        try {
          result = await runScenario(browser, root, scenario, expected, installed, target, resume);
        } catch (error) {
          cleanup(temp, root);
          throw error;
        }
        if (scenario === "success" && target !== source) previous = result;
        else cleanup(temp, root);
        if (resume) cleanup(temp, resume.root);
      }
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
