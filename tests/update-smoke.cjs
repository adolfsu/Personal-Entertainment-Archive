// node tests/update-smoke.cjs [旧程序目录]，省略目录时测试本版更新器和模拟后续包。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cp = require("node:child_process");
const { chromium } = require(process.env.PEA_PLAYWRIGHT || "playwright");
const source = path.resolve(__dirname, "..");
const installedSource = process.argv[2] ? path.resolve(process.argv[2]) : source;
const oldVersion = fs.readFileSync(path.join(installedSource, "VERSION"), "utf8").trim();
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

function copyApp(folder, target) {
  fs.mkdirSync(target);
  for (const name of names) fs.cpSync(path.join(folder, name), path.join(target, name), {recursive:true});
  const modules = path.join(folder, "archive_core");
  if (fs.existsSync(modules)) {
    fs.cpSync(modules, path.join(target, "archive_core"), {recursive:true, filter: file => file === modules || file.endsWith(".py")});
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

function prepareRelease(incoming, scenario) {
  if (installedSource === source) {
    const version = path.join(incoming, "VERSION");
    const current = fs.readFileSync(version, "utf8").trim();
    const [major, minor, patch] = current.split(".").map(Number);
    const next = [major, minor, patch + 1].join(".");
    fs.writeFileSync(version, next);
    const index = path.join(incoming, "web/index.html");
    fs.writeFileSync(index, fs.readFileSync(index, "utf8").replaceAll("?v=" + current, "?v=" + next));
  }
  if (scenario === "success" || scenario === "tamper" || scenario === "state-retry") return;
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

async function runScenario(browser, root, scenario, expected) {
  const live = path.join(root, "live"), incoming = path.join(root, "release"), dist = path.join(root, "dist");
  copyApp(installedSource, live);
  copyApp(source, incoming);
  prepareRelease(incoming, scenario);
  const built = cp.spawnSync(python, ["-B", "update_release.py", "build", "--out", dist], {
    cwd:incoming, windowsHide:true, encoding:"utf8", env:{...process.env, GRDAG_BASE_DIR:incoming}
  });
  assert.equal(built.status, 0, built.stderr);
  const zip = path.join(dist, "pea-update.zip"), meta = path.join(dist, "pea-update.json");
  if (scenario === "tamper") fs.appendFileSync(zip, Buffer.from([1]));
  const newVersion = JSON.parse(fs.readFileSync(meta, "utf8")).version;
  const program = [...names, "archive_core"];
  const hadModules = fs.existsSync(path.join(live, "archive_core"));
  const original = contents(live, program);
  seedArchive(live);
  const control = path.join(live, ".pea-control");
  const record = path.join(control, "service.json");
  const readService = () => JSON.parse(fs.readFileSync(record, "utf8"));
  const mobile = scenario === "success";
  const page = await browser.newPage({viewport:mobile ? {width:390,height:844} : {width:1360,height:900}, reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  const child = cp.spawn(python, ["-B", "-c", fixtureServer], {
    cwd:live, windowsHide:true,
    env:{...process.env, GRDAG_BASE_DIR:live, GRDAG_PORT:"0", GRDAG_NO_BROWSER:"1", GRDAG_SKIP_PROXY_DETECT:"1",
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
    await page.goto(origin);
    await page.waitForFunction(() => document.getElementById("sidebarArchiveSummary").textContent.trim());
    if (mobile) await page.locator("#sidebarToggle").click();
    await page.locator("#menuBtn").click();
    await page.locator("#updateCheck").click();
    await page.locator("#updateStatus").getByText("可更新到 v" + newVersion + "。").waitFor();
    await page.evaluate(() => { window.confirm = () => false; });
    await page.locator("#updateInstall").click();
    assert.equal((await request("/api/update/status")).job, undefined);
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
      await page.waitForFunction(expectedVersion => S.version === expectedVersion &&
        S.works.some(work => work.id === "w") && !document.querySelector("#updateCheck")?.isConnected, version);
      await page.locator("#searchInput").fill("跨版本作品");
      await page.locator('#searchDropdown [data-drop-id="w"]').waitFor();
      if (expected === "installed") assert.deepEqual(contents(path.join(job, "previous"), program), original);
      if (scenario === "module-install") assert.ok(fs.existsSync(path.join(live, "module-loaded")));
      if (expected === "rolled-back") assert.equal(fs.existsSync(path.join(live, "archive_core")), hadModules);
      if (scenario === "module-rollback" || scenario === "missing-module") {
        const reason = scenario === "missing-module" ? /ModuleNotFoundError.*archive_schema_fixture/ : /module startup failure/;
        assert.match(fs.readFileSync(path.join(job, "update.log"), "utf8"), reason);
      }
    }
    console.log(oldVersion, "->", newVersion, scenario, state.phase, "port", first.port, "preserved", before.size);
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

(async () => {
  const scenarios = [["success", "installed"], ["tamper", "failed"], ["rollback", "rolled-back"]];
  if (oldVersion === "1.20.1") scenarios.push(["module-rejected", "failed"], ["missing-module", "rolled-back"]);
  else scenarios.push(["module-install", "installed"], ["module-rollback", "rolled-back"]);
  if (installedSource === source) scenarios.push(["state-retry", "installed"]);
  const browser = await chromium.launch({channel:"msedge", headless:true});
  try {
    const temp = fs.realpathSync(os.tmpdir());
    for (const [scenario, expected] of scenarios) {
      const root = fs.mkdtempSync(path.join(temp, "pea-update-smoke-"));
      await runScenario(browser, root, scenario, expected);
      assert.equal(path.dirname(fs.realpathSync(root)), temp);
      assert.ok(path.basename(root).startsWith("pea-update-smoke-"));
      fs.rmSync(root, {recursive:true, maxRetries:5, retryDelay:200});
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
