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
    let release;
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
      if (!result.ok || !result.job || check.disabled || !check.isConnected) return;
      status.textContent = result.message;
      if (result.phase === "downloading" || result.phase === "restarting") follow(result.job);
    });
  }

  function openSettings() {
    if (!modalIsOpen("#settingsModal")) rememberOverlayFocus();
    const st = S.settings || {};
    el("#settingsBody").innerHTML = `
      <div class="section-head"><h3>外观</h3><div class="line"></div></div>
      <div class="option-line">
        <span class="opt-label">明暗</span>
        <div class="seg" id="setModeSeg"><button data-v="dark">深色</button><button data-v="light">浅色</button></div>
      </div>
      <div class="option-line" style="margin-bottom:16px">
        <span class="opt-label">主题</span>
        <div class="seg" id="setThemeSeg"><button data-v="stage">展厅（默认）</button><button data-v="shelf">书架</button></div>
      </div>
      <div class="option-line" style="margin-bottom:16px">
        <label class="opt-label" for="setWorkDetailLayout">无大图详情</label>
        <select id="setWorkDetailLayout" class="mini">
          <option value="card">卡片 · 左图右文</option>
          <option value="exhibit"${st.work_detail_layout === "exhibit" ? " selected" : ""}>展厅 · 左文右图</option>
          <option value="feature"${st.work_detail_layout === "feature" ? " selected" : ""}>分类特色</option>
        </select>
      </div>
      <div class="option-line" style="margin-bottom:16px">
        <label class="opt-label" for="setUiScale">界面缩放</label>
        <select id="setUiScale" class="mini">${["100", "115", "130", "150"].map(value => `<option value="${value}"${value === APPEARANCE.scale ? " selected" : ""}>${value}%${value === "100" ? "（默认）" : ""}</option>`).join("")}</select>
      </div>
      <div class="form-item" style="margin-bottom:14px">
        <label>代理设置（Bangumi、AniList 需要）</label>
        <div class="search-row" style="margin:0">
          <input id="setProxy" value="${esc(st.proxy || "auto")}" placeholder="auto / direct / http://127.0.0.1:7897">
          <button class="btn btn-sm" id="checkProxy">检查代理</button>
        </div>
        <div class="tip" id="proxyState">auto = 自动探测本机常见代理端口；当前：${esc(window.__proxy || "未知")}</div>
      </div>
      <div class="form-item" style="margin-bottom:14px">
        <label>写前快照保留份数（每日自动备份固定保留 15 天）</label>
        <input id="setKeep" type="number" min="5" max="200" value="${esc(st.backup_keep || 30)}">
      </div>
      <div class="section-head" style="margin-top:20px"><h3>沉浸背景</h3><div class="line"></div></div>
      <div class="option-line"><label class="opt-label" for="setBackgroundOrder">播放方式</label><select id="setBackgroundOrder" class="mini"><option value="ordered" ${st.immersive_background_order !== "random" ? "selected" : ""}>按作品行顺序</option><option value="random" ${st.immersive_background_order === "random" ? "selected" : ""}>随机切换</option></select></div>
      <div class="form-item" style="margin-bottom:14px"><label for="setBackgroundInterval">切换间隔（秒）</label><input id="setBackgroundInterval" type="number" min="3" max="300" step="1" value="${esc(Math.max(3, Number(st.immersive_background_interval) || 12))}"><div class="tip">全局生效，范围 3 到 300 秒。</div></div>
      ${backupManager.settingsHTML}
      <div class="section-head" style="margin-top:22px"><h3>素材整理</h3><div class="line"></div></div>
      <div class="media-cleanup-actions"><button type="button" class="btn" id="mediaOrganize">按分类整理素材</button></div>
      <p class="tip" id="mediaOrganizeStatus" role="status"></p>
      <div class="section-head" style="margin-top:22px"><h3>素材清理</h3><div class="line"></div></div>
      <div class="media-cleanup">
        <div class="media-cleanup-actions">
          <button type="button" class="btn" id="mediaScan">检查闲置素材</button>
          <button type="button" class="btn" id="mediaStage" disabled>移入暂存区</button>
        </div>
        <p class="tip" id="mediaStatus" role="status"></p>
        <details id="mediaDetails" hidden><summary>候选文件</summary><ul id="mediaFiles"></ul></details>
        <p class="tip">位置：<code id="mediaFolder">data/素材暂存区</code></p>
      </div>
      ${backupManager.clearHTML}
      <div class="section-head" style="margin-top:22px"><h3>关于与更新</h3><div class="line"></div></div>
      <div class="muted-note">娱乐档案 ${esc(versionText(S.version))}</div>
      ${versionStaleNote()}
      <div class="media-cleanup-actions" style="margin-top:8px">
        <a class="btn btn-sm" href="https://github.com/adolfsu/Personal-Entertainment-Archive" target="_blank" rel="noopener noreferrer">GitHub</a>
        <a class="btn btn-sm" href="https://cnb.cool/adolfsu/Personal-Entertainment-Archive" target="_blank" rel="noopener noreferrer">CNB</a>
        <button type="button" class="btn btn-sm" id="updateCheck">检查更新</button>
        <button type="button" class="btn btn-sm" id="updateInstall" disabled>更新并重启</button>
      </div>
      <p class="tip" id="updateStatus" role="status"></p>
      <p class="tip update-notes" id="updateNotes" hidden></p>
      <div class="muted-note" style="margin-top:6px">所有数据只存在这台电脑上</div>`;
    setModalState("#settingsModal", true);
    applyAppearance(false);
    focusAfterRender("#settingsClose");
    bindMediaCleanup();
    bindSettingsSave();
    bindProjectUpdate();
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
    async function showProxy(useCache) {
      checkProxy.disabled = true;
      proxyState.textContent = "检查中…";
      const r = await api("/api/proxy/check", { method: "POST", body: {useCache} });
      checkProxy.disabled = false;
      if (!proxyState.isConnected) return;
      if (!r.ok) { proxyState.textContent = r.error || "检查失败"; return; }
      window.__proxy = r.proxy || r.state;
      proxyState.textContent = "当前：" + window.__proxy;
    }
    checkProxy.onclick = () => showProxy(false);
    if ((st.proxy || "auto") === "auto") showProxy(true);
    backupManager.bindSettings();
  }

  function closeSettings() {
    if (!modalIsOpen("#settingsModal")) return;
    restoreOverlayFocus();
    setModalState("#settingsModal", false);
  }

  function bindSettingsSave() {
    const button = el("#saveSettings");
    const proxy = el("#setProxy");
    button.disabled = false;
    button.onclick = async () => {
      if (button.disabled) return;
      const body = {
        proxy: proxy.value.trim() || "auto",
        backup_keep: Number(el("#setKeep").value) || 30,
        work_detail_layout: el("#setWorkDetailLayout").value,
        immersive_background_order: el("#setBackgroundOrder").value,
        immersive_background_interval: Math.max(3, Math.min(300, Number(el("#setBackgroundInterval").value) || 12)),
      };
      button.disabled = true;
      try {
        const result = await api("/api/settings", { method: "POST", body });
        // 页脚按钮一直存在，重开设置时输入框会替换。旧回调只能操作原表单。
        if (!proxy.isConnected || !modalIsOpen("#settingsModal")) return;
        if (!result.ok) return toast(result.error || "保存失败", true);
        toast("设置已保存");
        closeSettings();
      } finally {
        if (proxy.isConnected) button.disabled = false;
      }
    };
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
