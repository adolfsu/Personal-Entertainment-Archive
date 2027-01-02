// node tests/update-smoke.cjs [旧程序目录 [过渡版目录]]。无参数时自测模拟后续包。
// 模块版可传一个 v1.21.0 或 v1.22.0 目录，或依次传 v1.20.1、v1.21.0，按真实升级顺序验收。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cp = require("node:child_process");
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
    cover:"covers/sample.jpg", extra:{旧字段:"保留"}}], series:[]};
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
    fs.writeFileSync(version, next);
    const index = path.join(incoming, "web/index.html");
    fs.writeFileSync(index, fs.readFileSync(index, "utf8").replaceAll("?v=" + current, "?v=" + next));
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

// 用本地附件替换网络读取。仅重试场景还会持续拒绝替换失败状态，其余写入照常执行。
const fixtureServer = [
  "import shutil, json, os, server, update_release as u",
  "from pathlib import Path",
  'u.fetch_release = lambda: json.loads(Path(os.environ["PEA_SMOKE_META"]).read_bytes())',
  'u.download_package = lambda release, path: shutil.copyfile(os.environ["PEA_SMOKE_ZIP"], path)',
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

async function runScenario(browser, root, scenario, expected, installed, target, previous) {
  const oldVersion = versionOf(installed);
  const live = previous?.live || path.join(root, "live");
  const incoming = path.join(root, "release"), dist = path.join(root, "dist");
  if (!previous) copyApp(installed, live);
  copyApp(target, incoming);
  prepareRelease(incoming, scenario, installed === target);
  const entry = scenario === "missing-schema" ? ["-c", omitSchema] : ["update_release.py"];
  // 构建、安装、回退只沿用临时根直接子目录或当前场景的配置，绝不继承用户令牌。
  const isolated = {...process.env, PEA_TMDB_READ_TOKEN:"", PEA_PROVIDER_CONFIG_DIR:providerConfig(root),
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
  if (scenario === "tamper") fs.appendFileSync(zip, Buffer.from([1]));
  const manifest = JSON.parse(fs.readFileSync(meta, "utf8"));
  const newVersion = versionOf(incoming);
  assert.equal(manifest.version, newVersion);
  if (target === source) {
    const suffix = "/releases/download/v" + newVersion + "/pea-update.zip";
    assert.equal(manifest.packageType, "update");
    assert.equal(manifest.downloadUrl, "https://github.com/adolfsu/Personal-Entertainment-Archive" + suffix);
    assert.equal(manifest.mirrorDownloadUrl, "https://cnb.cool/adolfsu/Personal-Entertainment-Archive/-" + suffix);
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
      PEA_SMOKE_ZIP:zip, PEA_SMOKE_META:meta, PEA_SMOKE_SCENARIO:scenario}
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
    let retryJob;
    if (scenario === "state-retry") {
      const install = page.locator("#updateInstall"), check = page.locator("#updateCheck");
      const start = async () => {
        const [response] = await Promise.all([page.waitForResponse(origin + "/api/update/install"), install.click()]);
        assert.equal(response.status(), 202);
        const {ok, job} = await response.json();
        assert.ok(ok && job);
        return job;
      };
      const size = fs.statSync(zip).size;
      fs.appendFileSync(zip, Buffer.from([1]));
      const failedJob = await start();
      await page.locator("#updateStatus").getByText(/大小或 SHA-256 不匹配/).waitFor();
      assert.ok(output.includes("denied failed state " + failedJob), "未触发失败状态写入故障");
      const failure = await request("/api/update/status");
      assert.equal(failure.job, failedJob);
      assert.equal(failure.phase, "failed");
      assert.match(failure.message, /大小或 SHA-256 不匹配/);
      assert.ok(await check.isEnabled() && await install.isDisabled());
      assert.deepEqual(readService(), first);
      assert.deepEqual(contents(live, preserved), before);
      assert.deepEqual(contents(live, program), original);
      // 修复模拟发布附件，用户重新检查后再安装。第二次轮询只接受新任务的结果。
      fs.truncateSync(zip, size);
      await check.click();
      await page.locator("#updateStatus").getByText("可更新到 v" + newVersion + "。").waitFor();
      retryJob = await start();
      assert.notEqual(retryJob, failedJob);
    } else await page.locator("#updateInstall").click();
    const state = await until(async () => {
      const result = await request("/api/update/status");
      if (previous && result.job === previous.job) return false;
      if (retryJob && result.job !== retryJob) return false;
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
  const scenarios = [["success", "installed"], ["tamper", "failed"], ["rollback", "rolled-back"]];
  if (versionOf(installed) === "1.20.1") scenarios.push(["module-rejected", "failed"], ["missing-module", "rolled-back"]);
  else scenarios.push(["module-install", "installed"], ["module-rollback", "rolled-back"]);
  if (installed === target) scenarios.push(["state-retry", "installed"]);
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
        const result = await runScenario(browser, root, scenario, expected, installed, target, resume);
        if (scenario === "success" && target !== source) previous = result;
        else cleanup(temp, root);
        if (resume) cleanup(temp, resume.root);
      }
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
