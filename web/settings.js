/* 设置、代理、素材整理与更新。备份操作由 backupManager 管理。 */
(() => {
  /* 设置面板里的「需要重启」提示：区分「版本号变了」和「版本号文件读不出来」两种情况。 */
  function versionStaleNote() {
    if (!S.versionStale) return "";
    const fileLabel = versionText(S.versionFile);
    const tip = fileLabel === "版本未标注"
      ? "项目目录里的 VERSION 文件缺失或格式不正确，重启程序后会显示「版本未标注」"
      : `项目目录里的 VERSION 已是 ${fileLabel}，重启程序后才会生效`;
    return `<div class="muted-note" style="margin-top:6px;color:var(--lenso-system-orange)">${esc(tip)}</div>`;
  }

  function bindMediaCleanup() {
    const scan = el("#mediaScan"), stage = el("#mediaStage"), status = el("#mediaStatus");
    const folder = el("#mediaFolder"), details = el("#mediaDetails"), list = el("#mediaFiles");
    let preview = null;
    const organize = el("#mediaOrganize"), organizeStatus = el("#mediaOrganizeStatus");
    const sizeLabel = bytes => bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
    const busy = value => {
      organize.disabled = value;
      scan.disabled = value;
      stage.disabled = value || !preview?.files.length;
    };
    organize.onclick = async () => {
      busy(true);
      preview = null;
      details.hidden = true;
      status.textContent = "";
      organizeStatus.textContent = "正在备份和整理素材…";
      const result = await api("/api/media-organize", { method: "POST", body: { organize: true } });
      if (!result.ok) {
        organizeStatus.textContent = result.error || "整理失败，请重试";
      } else {
        const counts = `已归类 ${result.covers} 张图片、${result.audio} 首音乐。以后保存作品时自动归类。`;
        const missing = result.missing.length ? ` 有 ${result.missing.length} 个已绑定素材找不到本地文件。` : "";
        const skipped = result.skipped.length ? ` 有 ${result.skipped.length} 个文件留在原处，可关闭播放后重试。` : "";
        const backup = result.backup ? ` 备份已保存到 ${result.backup}` : "";
        organizeStatus.textContent = counts + missing + skipped + backup;
      }
      busy(false);
    };
    scan.onclick = async () => {
      preview = null;
      busy(true);
      details.hidden = true;
      status.textContent = "正在检查…";
      const result = await api("/api/media-cleanup");
      if (!result.ok) status.textContent = result.error || "素材检查失败";
      else {
        preview = result;
        folder.textContent = result.folder;
        const images = result.files.filter(file => file.kind === "covers").length;
        const music = result.files.length - images;
        const held = [result.backupOnly && `备份仍需 ${result.backupOnly} 个`, result.recent && `24 小时内新增或重新选用 ${result.recent} 个`].filter(Boolean);
        status.textContent = (result.files.length ? `图片 ${images} 张，音乐 ${music} 首，共 ${sizeLabel(result.bytes)}。` : "没有可移入暂存区的素材。") +
          (held.length ? `已保留：${held.join("、")}。` : "");
        list.innerHTML = result.files.map(file => `<li><code>${esc([file.kind, file.bucket, file.name].filter(Boolean).join("/"))}</code><span>${sizeLabel(file.bytes)}</span></li>`).join("");
        details.hidden = !result.files.length;
        details.open = false;
      }
      busy(false);
    };
    stage.onclick = async () => {
      if (!preview?.files.length || !confirm(`将这 ${preview.files.length} 个文件移入素材暂存区？文件不会被删除。`)) return;
      busy(true);
      status.textContent = "正在移入暂存区…";
      const result = await api("/api/media-cleanup/stage", { method: "POST", body: { token: preview.token } });
      preview = null;
      details.hidden = true;
      if (!result.ok) status.textContent = result.error || "未能移入暂存区，请重新检查";
      else {
        folder.textContent = result.folder;
        status.textContent = `已移入 ${result.moved} 个文件（${sizeLabel(result.bytes)}）。` + (result.skipped.length ? `有 ${result.skipped.length} 个文件未移动，可重新检查。` : "");
      }
      busy(false);
    };
  }

  function bindProjectUpdate() {
    const check = el("#updateCheck"), install = el("#updateInstall"), status = el("#updateStatus");
    const notes = el("#updateNotes");
    let release, checked = false;
    function busy(value) {
      check.disabled = value;
      install.disabled = value || !release;
    }
    async function follow(job) {
      busy(true);
      const end = Date.now() + 210000;
      while (check.isConnected && Date.now() < end) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!check.isConnected) return;
        const result = await api("/api/update/status");
        if (!check.isConnected) return;
        if (!result.ok || result.job !== job) continue;
        status.textContent = result.message;
        if (result.phase === "installed" || result.phase === "rolled-back") {
          status.textContent += "，正在刷新页面…";
          await new Promise(resolve => setTimeout(resolve, 1000));
          if (check.isConnected) location.reload();
          return;
        }
        if (result.phase === "failed") {
          busy(false);
          return;
        }
      }
      status.textContent = "服务暂未恢复，请稍后刷新查看结果。";
      busy(false);
    }
    check.onclick = async () => {
      if (check.disabled) return;
      checked = true;
      release = null;
      notes.hidden = true;
      busy(true);
      status.textContent = "正在检查官方发布…";
      const result = await api("/api/update/check");
      if (!result.ok) status.textContent = result.error || "检查更新失败";
      else if (result.status === "unreleased") status.textContent = "暂未发布可自动安装的更新包。";
      else if (result.status === "current") status.textContent = "没有比当前版本更新的发布。";
      else if (result.status === "incompatible") status.textContent = `v${result.release.version} 需要手动升级，请查看发布说明。`;
      else if (result.status === "available") {
        release = result.release;
        status.textContent = `可更新到 v${release.version}。`;
        notes.textContent = release.notes || "";
        notes.hidden = !release.notes;
      }
      busy(false);
    };
    install.onclick = async () => {
      if (!release || !confirm(`安装 v${release.version} 并重启？请先保存正在编辑的内容。`)) return;
      const target = release;
      release = null;
      busy(true);
      status.textContent = "正在准备更新…";
      const result = await api("/api/update/install", { method: "POST", body: { version: target.version, sha256: target.sha256 } });
      if (result.ok) return follow(result.job);
      status.textContent = result.error || "未能启动更新，请重新检查";
      busy(false);
    };
    api("/api/update/status").then(result => {
      if (!result.ok || !result.job || checked || !check.isConnected) return;
      status.textContent = result.message;
      if (result.phase === "downloading" || result.phase === "restarting") follow(result.job);
    });
  }

  function bindDesktopControls() {
    if (!window.PEA_DESKTOP) return;
    const state = el("#desktopStatus");
    const refresh = async () => {
      try { const result = await window.PEA_DESKTOP.action("status"); state.textContent = result.text || "服务状态暂不可用"; }
      catch (error) { state.textContent = error.message || "无法读取服务状态"; }
    };
    el("#desktopRefresh").onclick = refresh;
    el("#desktopRestart").onclick = async () => {
      if (!confirm("重启本地服务？请先保存正在编辑的内容。")) return;
      try { const result = await window.PEA_DESKTOP.action("restart"); state.textContent = result.text; }
      catch (error) { state.textContent = error.message || "重启失败"; }
    };
    el("#desktopStop").onclick = async () => {
      if (!confirm("停止本地服务？当前未保存的编辑内容将无法提交。")) return;
      try { const result = await window.PEA_DESKTOP.action("stop"); state.textContent = result.text; }
      catch (error) { state.textContent = error.message || "停止失败"; }
    };
    el("#desktopDiagnostics").onclick = async () => {
      try { const result = await window.PEA_DESKTOP.action("status"); await navigator.clipboard.writeText(result.text || "本地服务暂未就绪"); state.textContent = "诊断信息已复制到剪贴板。"; }
      catch (error) { state.textContent = error.message || "复制诊断信息失败"; }
    };
    for (const [id, action] of [["desktopProject","project"],["desktopData","data"],["desktopBackups","backups"],["desktopLogs","logs"],["desktopLogFile","log_file"]]) {
      el(`#${id}`).onclick = async () => { try { await window.PEA_DESKTOP.action(action); } catch (error) { state.textContent = error.message || "无法打开位置"; } };
    }
    refresh();
  }

  function bindUpscaleControls() {
    const panel = panelFor("media");
    const status = el("#upscaleStatus"), groupsEl = el("#upscaleGroups");
    let catalog = null, job = null, selected = null, timer = null, active = true;
    const busy = () => !!job?.active;
    function render() {
      if (!catalog) return;
      groupsEl.innerHTML = catalog.groups.map(group => `<label class="option-line"><input type="radio" name="upscaleGroup" value="${esc(group.id)}" ${selected === group.id ? "checked" : ""} ${busy() ? "disabled" : ""}><span>${esc(group.label)} · ${esc(group.span)} · ${group.count} 张 · 推荐 ${group.recommended}px</span></label>`).join("");
      const group = catalog.groups.find(row => row.id === selected);
      const height = Number(el("#upscaleHeight").value);
      el("#upscaleStart").disabled = busy() || !job?.tested || !group || !group.eligible[String(height)];
      el("#upscaleCancel").disabled = !busy() || job.phase === "committing";
      el("#upscaleIssues").hidden = !(job?.issues?.length);
      el("#upscaleExcluded").textContent = Object.entries(catalog.excluded || {}).map(([name, count]) => `未纳入：${name} ${count}`).join("，");
      groupsEl.querySelectorAll("input").forEach(input => input.onchange = () => { selected = input.value; render(); });
    }
    async function catalogLoad() {
      const result = await api("/api/upscale/catalog");
      if (!result.ok) { status.textContent = result.error || "分组读取失败"; return; }
      if (!Array.isArray(result.groups)) { status.textContent = result.error || "分组读取失败"; return; }
      catalog = result;
      if (!catalog.groups.some(row => row.id === selected)) selected = catalog.groups.find(row => row.count)?.id || catalog.groups[0]?.id;
      render();
    }
    async function poll() {
      if (!active || !panel.isConnected) { clearInterval(timer); timer = null; return; }
      const result = await api("/api/upscale/status");
      if (!result.ok) { status.textContent = result.error || "状态读取失败"; return; }
      job = result;
      status.textContent = `${result.tested ? "显卡检测通过" : result.present ? "组件已找到，待检测" : "首次使用可安装高清化组件（约 9 MB）"} · ${result.total > 0 ? `${result.done}/${result.total} · ` : ""}${result.message || ""}`;
      render();
      if (!result.active && ["finished","failed","cancelled"].includes(result.phase)) { await catalogLoad(); }
    }
    async function action(name, body = {}) {
      status.textContent = "正在执行…";
      const result = await api(`/api/upscale/${name}`, {method:"POST", body});
      if (!result.ok) { status.textContent = result.error || "操作失败"; return; }
      if (result.phase) job = result;
      await poll();
    }
    el("#upscaleInstall").onclick = () => action("install");
    el("#upscaleDetect").onclick = () => action("detect");
    el("#upscaleFolder").onclick = async () => {
      if (!window.PEA_DESKTOP) { status.textContent = "选择本机目录需要桌面版"; return; }
      try { const chosen = await window.PEA_DESKTOP.action("choose_upscale_folder"); if (chosen.folder) await action("detect", {folder:chosen.folder}); }
      catch (error) { status.textContent = error.message || "无法选择目录"; }
    };
    el("#upscaleRefresh").onclick = catalogLoad;
    el("#upscaleHeight").onchange = render;
    el("#upscaleStart").onclick = () => { const group = catalog?.groups.find(row => row.id === selected); if (group) action("start", {group:group.id, height:Number(el("#upscaleHeight").value), token:group.token}); };
    el("#upscaleCancel").onclick = () => action("cancel");
    el("#upscaleIssues").onclick = () => { el("#upscaleIssueText").textContent = job?.issues?.join("\n") || ""; el("#upscaleIssueDetails").hidden = false; el("#upscaleIssueDetails").open = true; };
    timer = setInterval(poll, 900);
    Promise.all([poll(), catalogLoad()]);
    return () => { active = false; if (timer !== null) clearInterval(timer); timer = null; };
  }

  const sourcesHTML = `
    <details id="sourcePanel" class="source-settings">
      <summary>TMDB 与来源健康 <small>单独保存</small></summary>
      <h4>TMDB 影视资料</h4>
      <p class="tip">TMDB 配置单独保存。关闭后仍可使用 TMDB 书签和手动录入。</p>
      <fieldset id="tmdbOptions" aria-label="TMDB 搜索设置" disabled>
        <div class="source-switches">
          <label><input type="checkbox" id="tmdbEnabled">启用影视手动搜索</label>
          <label><input type="checkbox" id="tmdbGlobalSearch">也参与顶栏外部搜索</label>
        </div>
        <div class="form-item">
          <label for="tmdbHost">API 主机</label>
          <select id="tmdbHost" aria-describedby="tmdbHostNote">
            <option value="api.tmdb.org">api.tmdb.org（待核实）</option>
            <option value="api.themoviedb.org">api.themoviedb.org（推荐）</option>
          </select>
          <div class="tip" id="tmdbHostNote"></div>
        </div>
        <div class="form-item">
          <label for="tmdbToken">只读访问令牌 · <span id="tmdbCredential">未读取</span></label>
          <input id="tmdbToken" type="password" autocomplete="off" spellcheck="false" autocapitalize="none"
            placeholder="留空保留原令牌" aria-describedby="tmdbTokenNote">
          <div class="tip" id="tmdbTokenNote"></div>
        </div>
        <div class="media-cleanup-actions">
          <button type="button" class="btn btn-sm btn-primary" id="tmdbSave">保存 TMDB 配置</button>
          <button type="button" class="btn btn-sm" id="tmdbTest" disabled>测试连接</button>
          <button type="button" class="btn btn-sm" id="tmdbClear" disabled>清除令牌</button>
        </div>
      </fieldset>
      <p class="tip">适用的系统代理优先，否则使用已保存的应用内代理。更改代理后，请先点底部「保存设置」。</p>
      <p class="tip" role="status" id="tmdbStatus"></p>
      <p class="tip" id="tmdbRoute" aria-live="polite"></p>
      <h4>来源健康记录</h4>
      <p class="tip">同一渠道的同类操作连续失败 3 次标红。刷新只读本机记录，不联网。书签和离线粘贴不计入统计。</p>
      <div class="media-cleanup-actions">
        <button type="button" class="btn btn-sm" id="sourceHealthRefresh">刷新记录</button>
        <button type="button" class="btn btn-sm" id="sourceHealthReset">清除诊断记录</button>
      </div>
      <p class="tip" id="sourceHealthStatus" role="status"></p>
      <div id="sourceHealthList"></div>
    </details>`;

  function sourceHealthRow(provider) {
    const names = {qidian:"起点", fanqie:"番茄", ciweimao:"刺猬猫", bing:"必应", douban_game:"豆瓣游戏"};
    const states = {ok:"正常", empty:"正常 · 无匹配", partial:"部分可用", failed:"请求失败", skipped:"已跳过"};
    const reasons = {rate_limited:"访问限流", auth:"请检查凭据", access_denied:"访问受限", challenge:"需要验证",
      timeout:"请求超时", network:"网络异常", upstream:"服务异常", parse_changed:"响应结构变化", unknown:"暂无法判定"};
    const operations = {search:"搜索", detail:"详情", link:"链接", image:"图片", check:"连接测试"};
    const channels = {default:"通用", all:"全部", web:"网页", image:"图片", tv:"剧集", series:"系列", movie:"影视"};
    const time = value => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("zh-CN") : "暂无";
    const report = row => {
      const state = row.alert ? "需关注" : states[row.status] || (row.lastAttemptAt ? "暂无法判定" : "尚未检测");
      const count = Number(row.consecutiveFailures) || 0;
      const cooldown = Date.parse(row.cooldownUntil) > Date.now() ? `冷却至 ${time(row.cooldownUntil)}` : "";
      return [state, reasons[row.lastErrorCode], count ? `连续失败 ${count} 次` : "", cooldown].filter(Boolean).join(" · ");
    };
    const name = S.sourceLabels[provider.source] || names[provider.source] || provider.source;
    const buckets = (provider.buckets || []).map(row => {
      const channel = channels[row.channel] || S.categories.find(c => c.key === row.channel)?.label || row.channel;
      return `<li data-alert="${!!row.alert}">${esc(channel)} · ${esc(operations[row.operation] || row.operation)}：${esc(report(row))}</li>`;
    }).join("");
    return `<details class="source-record" data-provider="${esc(provider.source)}" data-alert="${!!provider.alert}">
      <summary><span>${esc(name)}</span><span>${esc(report(provider))}</span></summary>
      <p class="tip">最近请求：${esc(time(provider.lastAttemptAt))}<br>最近成功：${esc(time(provider.lastSuccessAt))}</p>
      ${buckets ? `<ul>${buckets}</ul>` : ""}
    </details>`;
  }

  // 只展示固定枚举对应的文案；代理地址、令牌和上游原始错误不应进入提示。
  const tmdbRoutes = {system:"系统代理", manual:"应用内代理", direct:"直接连接", simulated:"模拟连接", none:"未发起请求"};
  function tmdbFailure(action, code, environment) {
    if (action === "config") {
      switch (code) {
        case "config_token": return "配置未保存。请输入 TMDB 只读令牌，不要填写 API Key 或 Bearer 前缀。";
        case "config_environment": return "令牌来自环境变量，请在启动环境中修改并重启服务。";
        case "config_storage": return "配置未保存。请检查本机配置目录是否可写，且位于项目目录之外。";
        case "config_invalid": return "配置未保存。请核对 TMDB 开关和 API 主机。";
        default: return "配置未保存，请重新读取配置后再试。";
      }
    }
    if (action !== "test") return "无法读取配置，请收起后重新展开。";
    switch (code) {
      case "timeout": return "TMDB 响应超时。请检查网络和代理设置后重试。";
      case "proxy_timeout": return "连接代理超时。请检查代理是否运行、配置是否已保存。";
      case "proxy": return "代理连接失败。请检查代理配置及其是否支持 HTTP CONNECT。";
      case "dns": return "DNS 解析失败。请检查网络和域名解析设置。";
      case "tls": return "TLS 安全连接失败。请检查系统时间和证书是否有效。";
      case "network": return "无法连接 TMDB。请检查网络和代理设置。";
      case "auth": case "access_denied":
        return (code === "auth" ? "TMDB 认证失败。" : "TMDB 拒绝访问。") + (environment
          ? "请在启动环境中核对只读令牌，更换后重启服务。"
          : "请核对只读令牌及访问权限，更换令牌后保存配置再试。");
      case "rate_limited": return "TMDB 限制了请求频率，请稍后再试。";
      case "upstream": return "TMDB 服务暂不可用，请稍后再试。";
      case "parse_changed": return "TMDB 返回的资料格式异常，暂时无法确认连接。";
      case "not_found": return "TMDB 测试接口不存在，请核对 API 主机。";
      case "skipped": return "本次未测试。请确认已启用 TMDB，或等待冷却结束。";
      default: return "未能确认连接，请检查本机服务后重试。";
    }
  }

  // 共用独立队列，让关闭后重开的面板能读到上一次保存或清除的结果，不进入档案写队列。
  let sourceQueue;
  function bindSourceSettings(onChange) {
    const panel = el("#sourcePanel"), options = el("#tmdbOptions"), status = el("#tmdbStatus");
    const route = el("#tmdbRoute");
    const enabled = el("#tmdbEnabled"), global = el("#tmdbGlobalSearch"), host = el("#tmdbHost");
    const token = el("#tmdbToken"), test = el("#tmdbTest"), clear = el("#tmdbClear");
    const refresh = el("#sourceHealthRefresh"), reset = el("#sourceHealthReset"), health = el("#sourceHealthStatus");
    const current = () => panel.isConnected && modalIsOpen("#settingsModal");
    const enqueue = sourceQueue ||= ArchiveV2.core.createQueue();
    const post = body => ({method:"POST", body});
    let saved;

    async function loadHealth(remove = false) {
      if (refresh.disabled) return;
      refresh.disabled = reset.disabled = true;
      health.textContent = remove ? "正在清除…" : "正在读取本机记录…";
      try {
        const result = await enqueue(() => remove ? api("/api/sources/health/reset", post({})) : api("/api/sources/health"));
        if (!current()) return;
        if (!result.ok || !Array.isArray(result.providers)) {
          health.textContent = remove ? "清除失败，请重试。" : "无法读取记录，请刷新重试。";
          return;
        }
        el("#sourceHealthList").innerHTML = result.providers.map(sourceHealthRow).join("");
        health.textContent = result.persistent === false ? "统计暂不可保存，仅在本次服务运行期间有效。" :
          remove ? "已清除诊断记录。" : result.providers.length ? "" : "暂无记录。";
      } finally { refresh.disabled = reset.disabled = false; }
    }
    refresh.onclick = () => loadHealth();
    reset.onclick = async () => {
      if (await confirmDialog({title:"清除诊断记录", message:"仅清除本机的来源健康记录，不修改个人档案或令牌。", confirmText:"清除", danger:true}) && current()) {
        await loadHealth(true);
      }
    };

    const dirtyConfig = () => !!saved && (enabled.checked !== saved.enabled || global.checked !== saved.globalSearch ||
      host.value !== saved.apiHost || !!token.value);
    function updateActions() {
      const dirty = dirtyConfig();
      global.disabled = !enabled.checked;
      clear.disabled = saved.credentialSource !== "session" || dirty;
      test.disabled = !saved.available || dirty;
      el("#tmdbHostNote").textContent = host.value === "api.tmdb.org"
        ? "短域名尚未核实，暂不发送令牌。请选择 api.themoviedb.org 并保存后再测试。图片主机固定为 image.tmdb.org。"
        : "测试连接只检查已保存的 API 主机，不测试图片主机 image.tmdb.org。";
      if (dirty) route.textContent = "";
      status.textContent = dirty ? "请在这里单独保存 TMDB 配置。" : saved.reason || "";
      onChange();
    }
    function showConfig(config) {
      saved = config;
      enabled.checked = config.enabled;
      global.checked = config.globalSearch;
      host.value = config.apiHost;
      token.disabled = config.credentialSource === "environment";
      el("#tmdbCredential").textContent = token.disabled ? "来自环境变量" : config.configured ? "本次会话已配置" : "未配置";
      el("#tmdbTokenNote").textContent = token.disabled ? "请在启动环境中修改或清除令牌，再重启服务。" :
        "保存后仅本次服务有效。收起此栏会清空未保存的令牌，切换分组不会。请勿填写 API Key 或 Bearer 前缀。";
      updateActions();
    }
    async function configure(action, body) {
      const testing = action === "test";
      options.disabled = true;
      token.value = "";
      route.textContent = "";
      status.textContent = testing ? "正在测试 TMDB 连接，请稍候…" : body ? "正在保存…" : "正在读取配置…";
      try {
        const result = await enqueue(() => body ? api(`/api/sources/tmdb/${action}`, post(body)) : api("/api/sources/config"));
        if (action === "config" && result.ok && result.tmdb) ArchiveV2.archiveState.applySourceConfig(result);
        if (!current()) return;
        if (testing && Object.hasOwn(tmdbRoutes, result.route)) route.textContent = `本次测试：${tmdbRoutes[result.route]}`;
        if (!result.ok || !result.tmdb) {
          if (saved) updateActions();
          status.textContent = tmdbFailure(action, result.code, saved?.credentialSource === "environment");
          return;
        }
        showConfig(result.tmdb);
        const message = testing ? "连接成功。" : body?.clearToken ? "已清除会话令牌。" : body ? "已保存。" : "";
        status.textContent = message + (result.tmdb.reason || "");
      } finally {
        options.disabled = !saved;
        if (current()) onChange();
        if (testing && current()) loadHealth();
      }
    }
    options.oninput = () => {
      if (!saved || options.disabled) return;
      if (!enabled.checked) global.checked = false;
      updateActions();
    };
    el("#tmdbSave").onclick = () => {
      const body = {enabled:enabled.checked, globalSearch:enabled.checked && global.checked, apiHost:host.value};
      if (!token.disabled && token.value.trim()) body.token = token.value.trim();
      return configure("config", body);
    };
    test.onclick = () => configure("test", {});
    clear.onclick = async () => {
      if (await confirmDialog({title:"清除令牌", message:"清除本机服务中的 TMDB 只读令牌？已保存的作品不会受影响。", confirmText:"清除", danger:true}) && current()) {
        await configure("config", {clearToken:true});
      }
    };
    panel.ontoggle = () => {
      if (!panel.open) {
        token.value = "";
        if (saved && !options.disabled) updateActions();
      } else if (current()) {
        if (!saved) configure();
        loadHealth();
      }
    };
    return dirtyConfig;
  }

  const groups = [
    ["appearance", "外观与显示", "M12 2a10 10 0 1 0 0 20V2a10 10 0 1 1 0 20"],
    ["network", "网络与来源", "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0h20M12 2c-6 5-6 15 0 20 6-5 6-15 0-20Z"],
    ["backup", "数据与备份", "M4 8V4h16v4H4Zm1 0v12h14V8M10 12h4"],
    ["media", "素材管理", "M3 4h18v16H3zM3 16l5-5 6 6 4-4 3 3M16 8a1 1 0 1 0 .01 0"],
    ["about", "关于与更新", "M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20ZM12 11v6M12 7v.5"],
    ["danger", "危险操作", "M12 3 2 21h20ZM12 10v4M12 17v.5"],
  ];
  const tabFor = key => el(`[data-settings-tab="${key}"]`);
  const panelFor = key => el(`[data-settings-panel="${key}"]`);
  const fields = [
    ["appearance", "setWorkDetailLayout", "work_detail_layout"],
    ["appearance", "setBackgroundOrder", "immersive_background_order"],
    ["appearance", "setBackgroundInterval", "immersive_background_interval"],
    ["network", "setProxy", "proxy"],
    ["backup", "setKeep", "backup_keep"],
  ];
  let settingsView;

  function settingsHTML(st) {
    const appearance = `
      <div class="settings-caption"><h4>界面偏好</h4><span>立即生效</span></div>
      <div class="option-line">
        <span class="opt-label">明暗</span>
        <div class="seg" id="setModeSeg"><button data-v="dark">深色</button><button data-v="light">浅色</button></div>
      </div>
      <div class="option-line" style="margin-bottom:16px">
        <span class="opt-label">主题</span>
        <div class="seg" id="setThemeSeg"><button data-v="stage">展厅（默认）</button><button data-v="shelf">书架</button></div>
      </div>
      <div class="option-line">
        <label class="opt-label" for="setUiScale">界面缩放</label>
        <select id="setUiScale" class="mini">${["100", "115", "130", "150"].map(value => `<option value="${value}"${value === APPEARANCE.scale ? " selected" : ""}>${value}%${value === "100" ? "（默认）" : ""}</option>`).join("")}</select>
      </div>
      <div class="settings-caption"><h4>作品详情与沉浸背景</h4><span>需保存设置</span></div>
      <div class="option-line">
        <label class="opt-label" for="setWorkDetailLayout">无大图详情</label>
        <select id="setWorkDetailLayout" class="mini">
          <option value="card">卡片 · 左图右文</option>
          <option value="exhibit"${st.work_detail_layout === "exhibit" ? " selected" : ""}>展厅 · 左文右图</option>
          <option value="feature"${st.work_detail_layout === "feature" ? " selected" : ""}>分类特色</option>
        </select>
      </div>
      <div class="option-line"><label class="opt-label" for="setBackgroundOrder">背景播放方式</label>
        <select id="setBackgroundOrder" class="mini"><option value="ordered" ${st.immersive_background_order !== "random" ? "selected" : ""}>按作品行顺序</option><option value="random" ${st.immersive_background_order === "random" ? "selected" : ""}>随机切换</option></select>
      </div>
      <div class="option-line"><label class="opt-label" for="setBackgroundInterval">切换间隔（3 – 300 秒）</label>
        <input id="setBackgroundInterval" type="number" min="3" max="300" required value="${esc(Math.max(3, Number(st.immersive_background_interval) || 12))}">
      </div>`;
    const network = `
      <div class="settings-caption"><h4>本机代理</h4><span>需保存设置</span></div>
      <div class="form-item">
        <label for="setProxy">代理设置（Bangumi、AniList、TMDB）</label>
        <div class="search-row" style="margin:0">
          <input id="setProxy" value="${esc(st.proxy || "auto")}" placeholder="auto / direct / http://127.0.0.1:7897">
          <button class="btn btn-sm" id="checkProxy">检查已保存代理</button>
        </div>
        <p class="tip">auto 使用自动检测，direct 使用直接连接。TMDB API 与助手导入的 TMDB 海报优先遵循系统代理；无系统代理时才采用手动保存的本机 HTTP 代理。检查按钮不测试 TMDB。</p>
        <div class="tip" id="proxyState" role="status">当前：${esc(window.__proxy || "尚未检测")}</div>
      </div>
      ${sourcesHTML}`;
    const backup = `
      <div class="settings-caption"><h4>自动快照</h4><span>需保存设置</span></div>
      <div class="option-line"><label class="opt-label" for="setKeep">写前快照保留份数（5 – 200）</label>
        <input id="setKeep" type="number" min="5" max="200" required value="${esc(st.backup_keep || 30)}">
      </div>
      <p class="tip">每天另存一份，固定保留 15 天。下面的导入与恢复单独执行。</p>
      ${backupManager.settingsHTML}`;
    const media = `
      <div class="settings-caption"><h4>大图高清化</h4><span>可选的本机 GPU 工具</span></div>
      <p class="tip" id="upscaleStatus" role="status">正在读取组件状态…</p>
      <div class="media-cleanup-actions"><button type="button" class="btn btn-sm" id="upscaleInstall">一键安装组件</button><button type="button" class="btn btn-sm" id="upscaleDetect">检测此电脑</button><button type="button" class="btn btn-sm" id="upscaleFolder">选择已有目录</button><button type="button" class="btn btn-sm" id="upscaleRefresh">刷新分组</button></div>
      <div id="upscaleGroups"></div><p class="tip" id="upscaleExcluded"></p>
      <div class="media-cleanup-actions"><label>目标高度 <select id="upscaleHeight"><option>1080</option><option>1440</option><option>2160</option><option>2880</option></select></label><button type="button" class="btn btn-sm btn-primary" id="upscaleStart" disabled>整组高清化</button><button type="button" class="btn btn-sm" id="upscaleCancel" disabled>取消本批</button><button type="button" class="btn btn-sm" id="upscaleIssues" hidden>失败明细</button></div>
      <details id="upscaleIssueDetails" hidden><summary>失败明细</summary><pre id="upscaleIssueText"></pre></details>
      <div class="settings-caption"><h4>素材整理</h4><span>单独执行</span></div>
      <p class="tip">先备份，再将图片与音乐按作品分类整理。</p>
      <div class="media-cleanup-actions"><button type="button" class="btn" id="mediaOrganize">按分类整理素材</button></div>
      <p class="tip" id="mediaOrganizeStatus" role="status"></p>
      <div class="settings-caption"><h4>素材清理</h4><span>先检查，再确认</span></div>
      <div class="media-cleanup">
        <div class="media-cleanup-actions">
          <button type="button" class="btn" id="mediaScan">检查闲置素材</button>
          <button type="button" class="btn" id="mediaStage" disabled>移入暂存区</button>
        </div>
        <p class="tip" id="mediaStatus" role="status"></p>
        <details id="mediaDetails" hidden><summary>候选文件</summary><ul id="mediaFiles"></ul></details>
        <p class="tip">位置：<code id="mediaFolder">data/素材暂存区</code></p>
      </div>
      `;
    const about = `
      ${window.PEA_DESKTOP ? `<div class="settings-caption"><h4>桌面服务</h4><span>原控制台功能</span></div><p class="tip" id="desktopStatus" role="status">正在读取服务状态…</p><div class="media-cleanup-actions"><button type="button" class="btn btn-sm" id="desktopRefresh">刷新状态</button><button type="button" class="btn btn-sm" id="desktopRestart">重启服务</button><button type="button" class="btn btn-sm" id="desktopStop">停止服务</button><button type="button" class="btn btn-sm" id="desktopDiagnostics">复制诊断</button><button type="button" class="btn btn-sm" id="desktopProject">项目目录</button><button type="button" class="btn btn-sm" id="desktopData">数据目录</button><button type="button" class="btn btn-sm" id="desktopBackups">备份目录</button><button type="button" class="btn btn-sm" id="desktopLogs">日志目录</button><button type="button" class="btn btn-sm" id="desktopLogFile">打开 app.log</button></div>` : ""}
      <div class="settings-caption"><h4>娱乐档案</h4><span>${esc(versionText(S.version))}</span></div>
      ${versionStaleNote()}
      <div class="media-cleanup-actions" style="margin-top:8px">
        <a class="btn btn-sm" href="https://github.com/adolfsu/Personal-Entertainment-Archive" target="_blank" rel="noopener noreferrer">GitHub</a>
        <a class="btn btn-sm" href="https://cnb.cool/adolfsu/Personal-Entertainment-Archive" target="_blank" rel="noopener noreferrer">CNB</a>
        <button type="button" class="btn btn-sm" id="updateCheck">检查更新</button>
        <button type="button" class="btn btn-sm" id="updateInstall" disabled>更新并重启</button>
      </div>
      <p class="tip" id="updateStatus" role="status"></p>
      <p class="tip update-notes" id="updateNotes" hidden></p>
      <p class="tip">点击「检查更新」才会联网查询正式版本。安装更新前请先保存草稿。</p>`;
    const panels = {appearance, network, backup, media, about, danger:backupManager.clearHTML};
    return `<div class="settings-nav" role="tablist" aria-label="设置分组" aria-orientation="vertical">
      ${groups.map(([key, title, path]) => `<button type="button" role="tab" id="settingsTab-${key}" data-settings-tab="${key}" aria-controls="settingsPage-${key}">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>${title}</button>`).join("")}
    </div>
    ${groups.map(([key, title]) => `<section id="settingsPage-${key}" role="tabpanel" data-settings-panel="${key}"
      aria-labelledby="settingsTab-${key}" hidden><h3>${title}</h3>${panels[key]}</section>`).join("")}
    <div id="settingsNotice" role="status" hidden></div>`;
  }

  function openSettings() {
    if (modalIsOpen("#settingsModal") && settingsView) return;
    if (!modalIsOpen("#settingsModal")) rememberOverlayFocus();
    const body = el("#settingsBody");
    body.innerHTML = settingsHTML(S.settings || {});
    setModalState("#settingsModal", true);
    applyAppearance(false);
    bindMediaCleanup();
    const sourcesDirty = bindSourceSettings(() => { if (settingsView === view) view.update(); });
    const view = bindSettingsSave(sourcesDirty);
    settingsView = view;
    body.oninput = body.onchange = view.update;
    backupManager.bindSettings();
    view.select("appearance");
    requestAnimationFrame(() => {
      if (settingsView === view && !modalIsOpen("#confirmModal")) tabFor("appearance").focus();
    });
    el("#setModeSeg").onclick = (e) => {
      const b = e.target.closest("button[data-v]");
      if (b) setMode(b.dataset.v);
    };
    el("#setThemeSeg").onclick = (e) => {
      const b = e.target.closest("button[data-v]");
      if (b) setTheme(b.dataset.v);
    };
    el("#setUiScale").onchange = event => {
      APPEARANCE.scale = event.target.value;
      applyAppearance();
    };
    const checkProxy = el("#checkProxy"), proxyState = el("#proxyState");
    checkProxy.onclick = async () => {
      if (checkProxy.disabled) return;
      checkProxy.disabled = true;
      proxyState.textContent = "检查中…";
      const r = await api("/api/proxy/check", { method: "POST", body: {useCache:false} });
      checkProxy.disabled = false;
      if (settingsView !== view) return;
      if (!r.ok) { proxyState.textContent = r.error || "检查失败"; return; }
      window.__proxy = r.proxy || r.state;
      proxyState.textContent = "当前：" + window.__proxy;
    };
  }

  async function closeSettings() {
    const view = settingsView;
    if (!view || !modalIsOpen("#settingsModal") || view.confirming) return;
    const drafts = view.unsaved();
    if (drafts.length) {
      view.confirming = true;
      const discard = await confirmDialog({title:"放弃未保存的内容？",
        message:`${drafts.join("、")}尚未处理。关闭后将丢弃这些草稿，已生效的外观偏好不会撤回。`,
        confirmText:"放弃并关闭", cancelText:"继续编辑", danger:true});
      view.confirming = false;
      if (!discard || settingsView !== view) return;
    }
    settingsView = null;
    view.stopMediaPolling();
    el("#davPassword").value = el("#tmdbToken").value = el("#recPaste").value = "";
    restoreOverlayFocus();
    setModalState("#settingsModal", false);
  }

  function bindSettingsSave(sourcesDirty) {
    const save = el("#saveSettings"), notice = el("#settingsNotice");
    const values = () => Object.fromEntries(fields.map(([, id, key]) => [key, el(`#${id}`).value]));
    let saved = values(), pending, active;
    const opened = new Set();
    let stopUpscalePolling = null;
    const changes = current => fields.filter(([, , key]) => current[key] !== (pending || saved)[key]);
    const hasPaste = () => !!el("#recPaste").value?.trim();
    function unsaved() {
      const drafts = [];
      if (changes(values()).length) drafts.push("常规设置");
      if (sourcesDirty()) drafts.push("TMDB 配置");
      if (backupManager.exchange.dirty()) drafts.push("坚果云同步设置");
      if (hasPaste()) drafts.push("粘贴的旧记录");
      return drafts;
    }
    function update() {
      const changed = changes(values());
      const titles = [];
      for (const [key, title] of groups) {
        const standard = changed.some(([group]) => group === key);
        if (standard) titles.push(title);
        const dirty = standard || (key === "network" && sourcesDirty()) ||
          (key === "backup" && (hasPaste() || backupManager.exchange.dirty()));
        const tab = tabFor(key);
        tab.dataset.dirty = String(dirty);
        tab.setAttribute("aria-label", dirty ? `${title}，未保存` : title);
      }
      save.disabled = !!pending || !changed.length;
      const hints = [];
      if (pending) hints.push("正在保存常规设置…");
      if (active !== "backup" && el("#importStatus").textContent) hints.push("备份导入中 · 前往数据与备份查看");
      if (titles.length) hints.push(`待保存：${titles.join("、")}`);
      if (sourcesDirty()) hints.push("TMDB 配置需单独保存");
      if (backupManager.exchange.dirty()) hints.push("坚果云同步设置需单独保存");
      if (hasPaste()) hints.push("旧记录尚未导入");
      notice.textContent = hints.join(" · ");
      notice.hidden = !hints.length;
    }
    function select(key) {
      active = key;
      for (const [name] of groups) {
        const tab = tabFor(name);
        tab.setAttribute("aria-selected", String(name === key));
        tab.tabIndex = name === key ? 0 : -1;
        panelFor(name).hidden = name !== key;
      }
      save.hidden = !fields.some(([name]) => name === key);
      if (key === "backup" && (!opened.has(key) || panelFor(key).dataset.refresh)) backupManager.loadBackups();
      if (key === "about" && !opened.has(key)) bindProjectUpdate();
      if (key === "about" && !opened.has(key) && window.PEA_DESKTOP) bindDesktopControls();
      if (key === "media" && !stopUpscalePolling) stopUpscalePolling = bindUpscaleControls();
      if (key !== "media" && stopUpscalePolling) { stopUpscalePolling(); stopUpscalePolling = null; }
      opened.add(key);
      update();
    }
    groups.forEach(([key], index) => {
      const tab = tabFor(key);
      tab.onclick = () => select(key);
      tab.onkeydown = event => {
        const last = groups.length - 1;
        const next = {ArrowRight:index+1, ArrowDown:index+1, ArrowLeft:index-1, ArrowUp:index-1, Home:0, End:last}[event.key];
        if (!Number.isInteger(next) || event.isComposing) return;
        event.preventDefault();
        const [key] = groups[(next + groups.length) % groups.length];
        select(key);
        tabFor(key).focus();
      };
    });
    const view = {select, update, unsaved, stopMediaPolling: () => { if (stopUpscalePolling) stopUpscalePolling(); stopUpscalePolling = null; }};
    save.onclick = async () => {
      if (pending || save.disabled || save.hidden) return;
      const current = values(), changed = changes(current), body = {};
      if (!changed.length) return;
      for (const [group, id, key] of changed) {
        const input = el(`#${id}`);
        if (input.checkValidity && !input.checkValidity()) {
          select(group);
          input.focus();
          input.reportValidity();
          return;
        }
        const value = current[key];
        body[key] = key === "proxy" ? value.trim() || "auto" :
          key === "backup_keep" || key === "immersive_background_interval" ? Number(value) : value;
      }
      const from = active;
      pending = current;
      update();
      let result;
      try {
        result = await api("/api/settings", { method:"POST", body });
      } finally {
        pending = null;
        if (settingsView === view) update();
      }
      if (settingsView !== view) return;
      if (!result.ok) {
        const [group, id] = changed[0];
        select(group);
        el(`#${id}`).focus();
        notice.hidden = false;
        notice.textContent = `${result.error || "保存失败，请重试"} · ${notice.textContent}`;
        return;
      }
      saved = current;
      update();
      toast(sourcesDirty() ? "常规设置已保存，TMDB 配置仍需单独保存" : "常规设置已保存");
      if (from === active && !unsaved().length && !view.confirming && !modalIsOpen("#confirmModal")) closeSettings();
    };
    return view;
  }

  function bindSettings() {
    el("#menuBtn").onclick = openSettings;
    el("#settingsClose").onclick = closeSettings;
    el("#settingsClose2").onclick = closeSettings;
    el("#settingsModal").onclick = (e) => { if (e.target.id === "settingsModal") closeSettings(); };
  }

  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {
    settings: { openSettings, closeSettings, bindSettings },
  });
})();
