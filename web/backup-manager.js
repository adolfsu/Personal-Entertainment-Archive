/* 备份管理与损坏恢复。档案写入和整库刷新统一经过应用的请求队列。 */
(() => {
  const settingsHTML = `
    <div class="settings-caption"><h4>导出与恢复</h4></div>
    <div class="media-cleanup-actions">
      <button class="btn" id="expJson">导出 JSON</button>
      <button class="btn" id="expZip">导出完整 ZIP</button>
    </div>
    <p class="tip">JSON 只含档案数据。完整 ZIP 还包括封面、背景和音乐。</p>
    <div class="media-cleanup-actions">
      <label class="btn settings-upload">导入备份<input type="file" id="impFile" accept=".json,.zip,application/json,application/zip"></label>
      <select class="mini" id="impMode" aria-label="导入方式"><option value="merge">合并</option><option value="replace">覆盖</option></select>
    </div>
    <div class="tip" id="importStatus" role="status" hidden></div>
    <div class="settings-caption"><h4>Muse · 助手交换</h4></div>
    <p class="tip">镜像含基本资料、经历摘要和已知封面直链，不含图片文件、音乐和设置。镜像不能用来恢复档案。</p>
    <div class="media-cleanup-actions">
      <a class="btn" href="/api/assistant/mirror">导出轻量镜像 JSON</a>
      <label class="btn settings-upload">预览操作包<input type="file" id="museFile" accept=".json,application/json"></label>
      <button class="btn" id="museResult" hidden>下载结果 JSON</button>
    </div>
    <div class="tip" id="museStatus" role="status" hidden></div>
    ${ArchiveV2.exchange.html}
    <div class="settings-caption"><h4>导入旧记录</h4></div>
    <div class="tip">支持 CSV 和 JSON。标题与分类相同的行合并为一部作品。经历按日期、内容和状态去重，日期可留空。完整表头见 CSV 模板。</div>
    <div class="media-cleanup-actions">
      <a class="btn" href="/api/template.csv">下载 CSV 模板</a>
      <label class="btn settings-upload">选择文件<input type="file" id="recFile" accept=".csv,.json,.txt"></label>
      <button class="btn" id="recPasteBtn">粘贴文本导入</button>
    </div>
    <textarea id="recPaste" class="reason" style="display:none;width:100%;min-height:120px;margin-top:10px" placeholder="把 CSV 或 JSON 粘贴到这里"></textarea>
    <div style="display:none;gap:10px;margin-top:8px" id="recImportRow">
      <button class="btn btn-primary btn-sm" id="recImport">开始导入</button>
    </div>
    <div class="settings-caption"><h4>快照与恢复</h4><span>恢复前需确认</span></div>
    <div class="backup-list" id="backupList"><p class="muted-note">正在读取快照…</p></div>
    <div id="backupError" hidden><button class="btn btn-sm" id="backupRetry">快照列表更新失败，点击重试</button></div>`;
  const clearHTML = `
    <div class="danger-box">
      <h4>清空档案与素材</h4>
      <div class="tip">执行前会把档案、本地图片、音乐和历史快照打包到项目外的 <b>娱乐档案_备份</b> 文件夹。清空后保留代理设置和备份份数。</div>
      <button class="btn btn-danger" id="wipeAll">清空全部数据</button>
    </div>`;

  function create({ api, el, elAll, esc, toast, confirmDialog, closeSettings, getBackups, setBackups }) {
    let previewRequest = 0;
    function renderBackups(box, backups, corrupt = false) {
      if (!backups.length) {
        const message = corrupt
          ? "没有找到可用备份。可以先把 data\\library.json 拷出来手动修复，或确认后新建空档案。"
          : "还没有自动快照，第一次修改后就会生成。";
        box.innerHTML = `<div class="muted-note">${message}</div>`;
        return;
      }
      const nameAttr = corrupt ? "data-crestore" : "data-restore";
      const kindAttr = corrupt ? "data-ckind" : "data-rkind";
      box.innerHTML = backups.map(b => `<div class="backup-row">
        <span class="b-kind">${esc(b.label || "备份")}</span>
        <span class="b-time">${esc(b.time)}</span>
        <span class="b-size">${(b.size / 1024).toFixed(0)} KB</span>
        <button class="btn btn-sm${corrupt ? " btn-primary" : ""}" ${nameAttr}="${esc(b.name)}" ${kindAttr}="${esc(b.kind)}">恢复</button>
      </div>`).join("");
      for (const button of elAll(`[${nameAttr}]`, box)) {
        button.onclick = async () => {
          if (button.disabled) return;
          button.disabled = true;
          // 仅设置分区的恢复需要防范切页、重开、新预览和其他确认框；损坏恢复独立运行。
          const request = corrupt ? null : ++previewRequest;
          const current = () => corrupt || (request === previewRequest && button.isConnected &&
            box === el("#settingsModal.show #backupList") && !el('[data-settings-panel="backup"]').hidden &&
            !el("#confirmModal").classList.contains("show"));
          try {
            const ok = await restoreBackup(button.getAttribute(kindAttr), button.getAttribute(nameAttr), current);
            if (ok && corrupt) location.reload();
          } finally {
            button.disabled = false;
          }
        };
      }
    }

    // 设置窗口可重建。全量刷新和新一次请求都会让旧响应失效。
    let listRequest = 0;
    function syncBackups(backups) {
      listRequest++;
      setBackups(backups);
      const box = el("#settingsModal.show #backupList");
      if (!box) return;
      const panel = box.closest?.('[data-settings-panel="backup"]');
      if (panel) delete panel.dataset.refresh;
      el("#backupError").hidden = true;
      renderBackups(box, backups);
    }

    async function loadBackups() {
      const box = el("#settingsModal.show #backupList");
      if (!box) return;
      const panel = box.closest?.('[data-settings-panel="backup"]');
      if (panel?.hidden) { panel.dataset.refresh = "true"; return; }
      if (panel) delete panel.dataset.refresh;
      const request = ++listRequest;
      const result = await api("/api/backups");
      if (request !== listRequest || box !== el("#settingsModal.show #backupList")) return;
      if (!result.ok || !Array.isArray(result.backups)) {
        if (getBackups().length) renderBackups(box, getBackups());
        el("#backupError").hidden = false;
        return;
      }
      syncBackups(result.backups);
    }

    /* 恢复备份的完整流程：预览数量差异和风险 → 用户确认 → 恢复 */
    async function restoreBackup(kind, name, current) {
      const p = await api("/api/backups/preview", { method: "POST", body: { kind, name } });
      if (!current()) return false;
      if (!p.ok) { toast(p.error || "备份不可用", true); return false; }
      const cur = p.current || {}, st = p.stats || {};
      let msg = `备份内容：${st.works} 部作品 / ${st.series} 个系列\n当前档案：${cur.works} 部作品 / ${cur.series} 个系列`;
      if (p.warnings && p.warnings.length) msg += `\n\n注意：\n· ${p.warnings.join("\n· ")}`;
      msg += "\n\n恢复前会自动保存当前状态的安全快照。恢复后只能撤销此后的修改，旧快照仍可手动恢复。确定恢复这个备份？";
      if (!await confirmDialog({ title: "恢复备份", message: msg, confirmText: "确认恢复" }) || !current()) return false;
      const r = await api("/api/backups/restore", { method: "POST", body: { kind, name, confirm: "恢复", revisions: p.revisions } });
      if (!r.ok) { toast(r.error || "恢复失败", true); return false; }
      toast(`已恢复：${r.count} 部作品，安全快照 ${r.safety || "已保存"}`);
      return true;
    }

    /* 主档案损坏：挡住所有操作，只留「从备份恢复」和「新建空档案」两条路 */
    function showCorrupt(data) {
      const box = el("#corruptBlock");
      if (!box) return;
      const f = data.corruptFile || {};
      el("#corruptText").textContent =
        `原因：${data.dataError || "无法读取"}\n` +
        `文件：${f.name || "library.json"}${f.mtime ? " · 修改于 " + f.mtime : ""}` +
        (f.size ? ` · ${(f.size / 1024).toFixed(0)} KB` : "") +
        `\n原文件已完整保留，程序没有覆盖它，也不会在恢复前写入任何数据。`;
      renderBackups(el("#corruptBackups"), data.backups || [], true);
      el("#corruptRetry").onclick = () => location.reload();
      el("#corruptNewBtn").onclick = async () => {
        const ok = await confirmDialog({
          title: "新建空档案",
          message: "这会保留损坏文件（另存为 library.corrupt-时间.json），然后新建一份空档案。",
          confirmText: "新建空档案",
          danger: true,
          requireInput: "新建空档案",
        });
        if (!ok) return;
        const r = await api("/api/recover/new-start", { method: "POST", body: { confirm: "新建空档案" } });
        if (!r.ok) return toast(r.error || "操作失败", true);
        toast(`已新建空档案，损坏文件保留为 ${r.corruptCopy}`);
        setTimeout(() => location.reload(), 800);
      };
      box.hidden = false;
    }

    // 设置弹窗可随时关闭，重新打开时继续展示当前导入进度。
    let importStatus = "";
    function showImportStatus(message) {
      importStatus = message;
      const status = el("#importStatus");
      if (!status) return;
      const changed = !!status.textContent !== !!message;
      status.textContent = message;
      status.hidden = !message;
      el("#impFile").disabled = el("#impMode").disabled = Boolean(message);
      if (changed) status.dispatchEvent(new Event("input", {bubbles:true}));
    }

    function uploadBackup(path, {zipFile, mode}) {
      return new Promise(resolve => {
        const request = new XMLHttpRequest();
        request.open("POST", path);
        request.setRequestHeader("Content-Type", "application/zip");
        request.setRequestHeader("X-Import-Mode", mode);
        request.responseType = "json";
        request.upload.onprogress = event => {
          if (event.lengthComputable && event.total) {
            showImportStatus(`正在上传备份 ${Math.floor(event.loaded * 100 / event.total)}%`);
          }
        };
        request.upload.onload = () => showImportStatus("上传完成，正在校验档案并恢复素材…");
        request.onloadend = () => {
          const response = request.response;
          if (request.status === 200 && response?.ok) resolve(response);
          else resolve({ok:false, error:response?.error || "导入请求未完成，请刷新确认数据状态后再试"});
        };
        request.send(zipFile);
      });
    }

    async function importBackup(event) {
      const input = event.target;
      const file = input.files[0];
      input.value = "";
      if (!file || importStatus) return;
      const mode = el("#impMode").value;
      if (mode === "replace" && !await confirmDialog({ title: "覆盖导入", message: "覆盖会清空当前全部作品，确定继续？", confirmText: "确认覆盖", danger: true })) return;
      const isZip = /\.zip$/i.test(file.name) || /zip/i.test(file.type || "");
      showImportStatus(isZip ? "准备上传备份…" : "正在读取并导入档案…");
      try {
        const options = isZip ? {zipFile:file, mode} : {body:{data:await file.text(), mode}};
        const r = await api("/api/import", {method:"POST", ...options});
        if (!r.ok) return toast(r.error || "导入失败", true);
        toast(`导入完成，当前共 ${r.count} 部` + (r.covers ? `，补回图片 ${r.covers} 张` : "") + (r.audio ? `，补回音乐 ${r.audio} 首` : ""));
      } catch (error) {
        toast(`导入异常，请刷新确认数据状态。${error.message}`, true);
      } finally {
        showImportStatus("");
      }
    }

    let importingRecords = false, clearing = false;
    async function doImportRecords(text, label, paste) {
      if (importingRecords) return;
      if (!text || !text.trim()) return toast("内容是空的", true);
      importingRecords = el("#recImport").disabled = el("#recFile").disabled = true;
      try {
        const r = await api("/api/import-records", { method: "POST", body: { text } });
        if (!r.ok) return toast(r.error || "导入失败", true);
        if (paste?.isConnected && paste.value === text) {
          paste.value = "";
          paste.dispatchEvent(new Event("input", {bubbles:true}));
        }
        toast(`${label}：新增 ${r.created} 部、补充 ${r.updated} 部、写入经历 ${r.experiences} 条`);
      } finally {
        importingRecords = el("#recImport").disabled = el("#recFile").disabled = false;
      }
    }

    let museBusy = false, lastResult = null, lastDigest = '';
    const exchange = ArchiveV2.exchange.create({api, el, toast, importBundle});
    function renderResult() {
      const button = el("#museResult"), status = el("#museStatus");
      if (!button || !status) return;
      button.hidden = status.hidden = !lastResult;
      if (!lastResult) return;
      const { created, updated, skipped, failed } = lastResult;
      status.textContent = `上次确认：新增 ${created} · 更新 ${updated} · 跳过 ${skipped} · 失败 ${failed}`;
      const covers = lastResult.coverSummary;
      if (covers && Object.values(covers).some(Boolean)) {
        status.textContent += `。封面：替换 ${covers.replaced || 0} · 新建 ${covers.created} · 补齐 ${covers.filled} · 跳过 ${covers.skipped} · 失败 ${covers.failed}`;
        const errors = lastResult.items.filter(i => i.coverStatus === "failed");
        for (const item of errors.slice(0, 3)) status.textContent += `；#${item.index} ${item.title}：${item.coverReason}`;
        if (errors.length > 3) status.textContent += "；完整原因见结果 JSON";
      }
      button.onclick = () => {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([JSON.stringify(lastResult, null, 2)], {type:"application/json"}));
        link.download = `operation_result_${lastDigest.slice(0, 12)}.json`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      };
    }

    function museSummary(p) {
      const groups = {created:"新增", updated:"更新", duplicate:"重复", matched:"匹配", conflict:"冲突", failed:"失败"};
      const lines = [p.sourceRevision !== p.baseRevision ? "已按当前版本重新预览。" : "版本一致。",
        "保存新增和更新；封面替换和系列更新会在确认后下载并写入。冲突请另行核对。"];
      for (const [state, label] of Object.entries(groups)) {
        const items = p.items.filter(i => i.state === state);
        lines.push(`\n${label}（${items.length}）`);
        for (const i of items) {
          const detail = i.op === "replace_cover" ? ` 旧图 ${i.previousCoverUrl || "本地封面"} → 新图 ${i.coverUrl || ""}` :
            i.op === "update_series" ? ` ${i.previousDescription || "（无介绍）"} → ${i.description || ""}` :
            i.score != null ? ` ${i.previous ?? "未评"} → ${i.score}` :
            i.date ? ` ${i.date} · ${i.status} · ${i.content}` :
            i.category ? ` ${i.category} ${i.year} ${i.refs.map(r => [r.provider,r.kind,r.id].join("/")).join("、")} ${i.seriesLinks.map(l => l.id).join("、")}` : "";
          const key = i.clientWorkKey || i.targetClientWorkKey;
          const target = key ? ' · ' + key + (i.targetWorkId ? ' → ' + i.targetWorkId : '') : '';
          if (i.op === "replace_cover") lines.push("将替换现有封面：旧图 " + (i.previousCoverUrl || "本地封面") + " → 新图 " + (i.coverUrl || "待下载"));
          if (i.op === "update_series" && i.coverUrl) lines.push("系列封面：旧图 " + (i.previousCoverUrl || "无") + " → 新图 " + i.coverUrl);
          lines.push(`#${i.index} ${i.title || i.targetWorkId || i.op}${target}${detail}：${i.reason}`);
          if (i.coverReason) lines.push(`封面：${i.coverReason}${i.coverUrl ? "\n" + i.coverUrl : ""}`);
        }
      }
      return lines.join("\n");
    }

    function musePreviewHTML(p) {
      const comparisons = p.items.filter(i => (i.op === "replace_cover" || i.op === "update_series") && i.coverUrl);
      const compare = comparisons.map(i => `<div class="muse-cover-compare"><div><span>旧封面</span>${i.previousCoverUrl ? `<img src="${esc(i.previousCoverUrl)}" alt="旧封面" onerror="this.hidden=true">` : "<em>无</em>"}</div><strong>→</strong><div><span>新封面</span><img src="${esc(i.coverUrl)}" alt="新封面" onerror="this.hidden=true"></div></div>`).join("");
      return compare + `<pre class="muse-preview-text">${esc(museSummary(p))}</pre>`;
    }

    async function importMuse(event) {
      const input = event.target, file = input.files[0];
      input.value = '';
      if (!file || museBusy) return;
      if (file.size > 2000000) return toast('操作包不能超过 2 MB', true);
      try {
        // 保留 BOM、换行和空白，使文件和 WebDAV 使用完全相同的 SHA-256。
        const decoder = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true});
        const fileText = decoder.decode(await file.arrayBuffer());
        await importBundle(input, {fileText});
      } catch {
        toast('操作包读取失败，请选择 UTF-8 JSON 文件', true);
      }
    }

    async function importBundle(control, source) {
      if (museBusy) return toast('已有操作包正在预览或导入', true);
      const current = () => control === el('#settingsModal.show #' + control.id) &&
        !control.closest('[data-settings-panel]')?.hidden && !el('#confirmModal').classList.contains('show');
      if (!current()) return;
      museBusy = el('#museFile').disabled = true;
      const post = (action, body) => api('/api/assistant/' + action, {method:'POST', body});
      const preview = body => source.name ? api('/api/exchange/preview', {method:'POST', body}) : post('preview', body);
      try {
        let p = await preview(source);
        if (!current()) return;
        if (!p.ok && p.currentRevision) {
          if (!await confirmDialog({title:'需要重新预览', message:p.error, confirmText:'按当前版本重新预览'}) || !current()) return;
          p = await preview({...source, repreviewRevision:p.currentRevision});
        }
        if (!p.ok) return toast(p.error || '无法预览操作包', true);
        if (p.alreadyProcessed) {
          lastResult = p.receipt;
          lastDigest = p.sha256;
          renderResult();
          exchange.delivered(null, source.name);
          return toast('此操作包已处理，可下载原回执');
        }
        const body = {previewId:p.previewId, baseRevision:p.baseRevision};
        const confirmation = confirmDialog({title:'Muse · 导入预览', message:museSummary(p),
            confirmText:p.changed ? '确认导入' : '确认并生成报告'});
        const confirmMessage = el("#confirmMessage");
        if (confirmMessage && p.items.some(i => (i.op === "replace_cover" || i.op === "update_series") && i.coverUrl)) {
          confirmMessage.innerHTML = musePreviewHTML(p);
        }
        if (!await confirmation || !current()) {
          await post('cancel', body);
          return;
        }
        const {exchange:delivery, ...result} = await post('apply', body);
        if (!result.ok) return toast(result.error || '请重新预览', true);
        lastResult = result;
        lastDigest = p.sha256;
        renderResult();
        exchange.delivered(delivery, source.name);
        if (delivery?.errors.length) return toast('本地已处理 · ' + delivery.errors.join(' · '), true);
        toast(result.coverSummary?.failed ? '档案已处理，部分封面失败，请查看结果' : '结果已生成，可下载 JSON');
      } catch {
        toast('操作未完成，请刷新核对档案', true);
      } finally {
        museBusy = false;
        const active = el('#museFile');
        if (active) active.disabled = false;
      }
    }

    function bindSettings() {
      exchange.bind();
      renderResult();
      el("#museFile").disabled = museBusy;
      el("#museFile").onchange = importMuse;
      previewRequest++;
      const nav = el(".settings-nav");
      nav.addEventListener("click", () => previewRequest++);
      nav.addEventListener("keydown", event => {
        if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) previewRequest++;
      });
      el("#recImport").disabled = el("#recFile").disabled = importingRecords;
      const btn = el("#wipeAll");
      btn.disabled = clearing;
      btn.textContent = clearing ? "清理中…" : "清空全部数据";
      btn.onclick = async () => {
        if (clearing) return;
        const ok = await confirmDialog({
          title: "清空全部数据",
          message: "将清空全部作品、经历、评分、系列、本地图片和音乐，以及写前、每日、恢复前和已撤销快照。\n可导入项目外的清空前全量备份 ZIP 恢复档案和素材。",
          confirmText: "清空全部",
          danger: true,
          requireInput: "清空全部",
        });
        if (!ok || clearing || btn !== el("#wipeAll")) return;
        clearing = btn.disabled = true; btn.textContent = "清理中…";
        let r;
        try {
          r = await api("/api/clear-data", { method: "POST", body: { confirm: "清空全部" } });
        } finally {
          const active = el("#wipeAll");
          clearing = active.disabled = false; active.textContent = "清空全部数据";
        }
        if (!r.ok) return toast(r.error || "清空失败", true);

        if (btn === el("#wipeAll") && !btn.closest?.("[hidden]")) closeSettings();
        if (r.staging) return toast(`已清空，有文件被占用，请检查暂存目录 ${r.staging}`, true);
        toast(`已清空 ${r.cleared.works} 部作品、${r.cleared.series} 个系列、${r.cleared.covers} 张封面；备份：${r.backup}`);
      };
      el("#expJson").onclick = () => location.href = "/api/export";
      el("#expZip").onclick = () => location.href = "/api/export?covers=1";
      showImportStatus(importStatus);
      el("#impFile").onchange = importBackup;
      el("#recPasteBtn").onclick = () => {
        const ta = el("#recPaste");
        const row = el("#recImportRow");
        const closed = ta.style.display === "none";
        ta.style.display = closed ? "block" : "none";
        row.style.display = closed ? "flex" : "none";
        if (closed) ta.focus();
      };
      el("#recFile").onchange = async (ev) => {
        const f = ev.target.files[0];
        if (!f) return;
        ev.target.value = "";
        try {
          await doImportRecords(await f.text(), f.name);
        } catch (error) {
          toast(`导入异常，请刷新确认数据状态。${error.message}`, true);
        }
      };
      const paste = el("#recPaste");
      el("#recImport").onclick = () => doImportRecords(paste.value, "粘贴内容", paste);
      el("#backupRetry").onclick = loadBackups;
    }

    return { settingsHTML, clearHTML, bindSettings, showCorrupt, uploadBackup, syncBackups, loadBackups, exchange };
  }

  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, { backupManager: { create } });
})();
