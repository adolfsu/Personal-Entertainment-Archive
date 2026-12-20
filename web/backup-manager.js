/* 备份管理与损坏恢复。档案写入和整库刷新统一经过应用的请求队列。 */
(() => {
  const settingsHTML = `
    <div class="section-head" style="margin-top:20px"><h3>导出与恢复</h3><div class="line"></div></div>
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      <button class="btn" id="expJson">导出 JSON</button>
      <button class="btn" id="expZip">导出完整 ZIP（封面 / 背景 / 音乐）</button>
      <label class="btn" style="cursor:pointer">导入备份<input type="file" id="impFile" accept=".json,.zip,application/json,application/zip" style="display:none"></label>
      <select class="mini" id="impMode"><option value="merge">合并</option><option value="replace">覆盖</option></select>
    </div>
    <div class="tip" id="importStatus" role="status" hidden></div>
    <div class="section-head" style="margin-top:22px"><h3>导入旧记录</h3><div class="line"></div></div>
    <div class="tip">支持 CSV 和 JSON。标题与分类相同的行合并为一部作品。经历按日期、内容和状态去重，日期可留空。完整表头见 CSV 模板。</div>
    <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:8px">
      <a class="btn" href="/api/template.csv">下载 CSV 模板</a>
      <label class="btn" style="cursor:pointer">选择文件<input type="file" id="recFile" accept=".csv,.json,.txt" style="display:none"></label>
      <button class="btn" id="recPasteBtn">粘贴文本导入</button>
    </div>
    <textarea id="recPaste" class="reason" style="display:none;width:100%;min-height:120px;margin-top:10px" placeholder="把 CSV 或 JSON 粘贴到这里"></textarea>
    <div style="display:none;gap:10px;margin-top:8px" id="recImportRow">
      <button class="btn btn-primary btn-sm" id="recImport">开始导入</button>
    </div>
    <div class="backup-list" id="backupList"></div>
    <div id="backupError" hidden><button class="btn btn-sm" id="backupRetry">快照列表更新失败，点击重试</button></div>`;
  const clearHTML = `
    <div class="section-head" style="margin-top:22px"><h3>清空数据</h3><div class="line"></div></div>
    <div class="danger-box">
      <div class="tip">执行前会把档案、本地图片、音乐和历史快照打包到项目外的 <b>娱乐档案_备份</b> 文件夹。清空后保留代理设置和备份份数。</div>
      <button class="btn btn-danger" id="wipeAll">清空全部数据</button>
    </div>`;

  function create({ api, el, elAll, esc, toast, confirmDialog, closeSettings, getBackups, setBackups }) {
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
          button.disabled = true;
          try {
            const ok = await restoreBackup(button.getAttribute(kindAttr), button.getAttribute(nameAttr));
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
      el("#backupError").hidden = true;
      renderBackups(box, backups);
    }

    async function loadBackups() {
      const box = el("#settingsModal.show #backupList");
      if (!box) return;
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
    async function restoreBackup(kind, name) {
      const p = await api("/api/backups/preview", { method: "POST", body: { kind, name } });
      if (!p.ok) { toast(p.error || "备份不可用", true); return false; }
      const cur = p.current || {}, st = p.stats || {};
      let msg = `备份内容：${st.works} 部作品 / ${st.series} 个系列\n当前档案：${cur.works} 部作品 / ${cur.series} 个系列`;
      if (p.warnings && p.warnings.length) msg += `\n\n注意：\n· ${p.warnings.join("\n· ")}`;
      msg += "\n\n恢复前会自动保存当前状态的安全快照。恢复后只能撤销此后的修改，旧快照仍可手动恢复。确定恢复这个备份？";
      if (!await confirmDialog({ title: "恢复备份", message: msg, confirmText: "确认恢复" })) return false;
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
      status.textContent = message;
      status.hidden = !message;
      el("#impFile").disabled = el("#impMode").disabled = Boolean(message);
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

    async function doImportRecords(text, label) {
      if (!text || !text.trim()) return toast("内容是空的", true);
      const r = await api("/api/import-records", { method: "POST", body: { text } });
      if (!r.ok) return toast(r.error || "导入失败", true);
      toast(`${label}：新增 ${r.created} 部、补充 ${r.updated} 部、写入经历 ${r.experiences} 条`);
    }

    function bindSettings() {
      el("#wipeAll").onclick = async () => {
        const ok = await confirmDialog({
          title: "清空全部数据",
          message: "将清空全部作品、经历、评分、系列、本地图片和音乐，以及写前、每日、恢复前和已撤销快照。\n可导入项目外的清空前全量备份 ZIP 恢复档案和素材。",
          confirmText: "清空全部",
          danger: true,
          requireInput: "清空全部",
        });
        if (!ok) return;
        const btn = el("#wipeAll");
        btn.disabled = true; btn.textContent = "清理中…";
        const r = await api("/api/clear-data", { method: "POST", body: { confirm: "清空全部" } });
        btn.disabled = false; btn.textContent = "清空全部数据";
        if (!r.ok) return toast(r.error || "清空失败", true);

        closeSettings();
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
      el("#recImport").onclick = () => doImportRecords(el("#recPaste").value, "粘贴内容");
      el("#backupRetry").onclick = loadBackups;
      loadBackups();
    }

    return { settingsHTML, clearHTML, bindSettings, showCorrupt, uploadBackup, syncBackups, loadBackups };
  }

  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, { backupManager: { create } });
})();
