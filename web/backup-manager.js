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

  function create({ api, el, elAll, esc, toast, confirmDialog, closeSettings, getBackups, setBackups,
                    findWork, seriesById, getWorks, catLabel, statusLabel, openModal, closeModal, openSettings }) {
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

    const opLabels = {create_work:'新建', append_experience:'追加经历', set_rating:'改评分',
      replace_cover:'换封面', update_series:'系列更新'};
    const skipLabels = {matched:'已匹配已有作品', duplicate:'内容重复', conflict:'匹配或内容冲突', skipped:'封面跳过'};
    function ratingChange(item) {
      return `${item.previous ?? '未评分'} → ${item.score}`;
    }
    function workInfo(row, local) {
      const title = local?.title || local?.name || row.title || row.targetWorkId || row.clientWorkKey || '未知作品';
      const refs = [...(row.refs || []), ...Object.values(local?.provenance?.refs || {})];
      const seasonRef = refs.find(r => r.provider === 'tmdb' && r.kind === 'season');
      const source = local?.source;
      const id = seasonRef?.id || (source?.name === 'tmdb' && source.type === 'season' && source.id);
      const label = title.match(/第\s*[零一二三四五六七八九十百0-9]+\s*季|特别篇|\bS\d{1,3}\b/i)?.[0];
      const number = id && String(id).split(':')[1];
      const season = number ? (number === '0' ? '特别篇' : `第${number}季`) : label;
      const category = local?.category || row.category;
      return {title, category, year:local?.year || row.year, season, label,
        family:category + ':' + title.replace(label || '', '').trim().toLowerCase()};
    }
    function groupItems(items) {
      const groups = new Map();
      // 前向引用和建档失败的依赖项也要落到对应的卡片上，不能凭标题合并。
      const targets = new Map(items.filter(i => i.clientWorkKey && i.targetWorkId && i.state !== 'conflict')
        .map(i => [i.clientWorkKey, i.targetWorkId]));
      for (const item of items) {
        const key = item.clientWorkKey || item.targetClientWorkKey;
        const id = item.state === 'conflict' && item.op === 'create_work' ? null : item.targetWorkId || targets.get(key);
        let groupId = 'row:' + item.index;
        if (item.seriesId) groupId = 'series:' + item.seriesId;
        else if (id) groupId = 'work:' + id;
        else if (key) groupId = 'key:' + key;
        if (!groups.has(groupId)) {
          const local = item.seriesId ? seriesById(item.seriesId) : id && findWork(id);
          groups.set(groupId, {local, series:!!item.seriesId, rows:[]});
        }
        groups.get(groupId).rows.push(item);
      }
      const families = new Map();
      function register(info, key) {
        if (!families.has(info.family)) families.set(info.family, new Set());
        families.get(info.family).add(key);
      }
      for (const work of getWorks()) register(workInfo({}, work), 'work:' + work.id);
      for (const [key, group] of groups) {
        const row = group.rows.find(i => i.op === 'create_work') || group.rows[0];
        group.info = workInfo(row, group.local);
        if (!group.series) register(group.info, key);
      }
      for (const group of groups.values()) {
        const {info, rows} = group;
        const warnings = [];
        if (!group.series && families.get(info.family).size > 1) warnings.push('同名作品，请核对年份或季数');
        if (rows.some(i => i.state === 'conflict')) warnings.push('存在冲突，冲突项将跳过');
        if (rows.some(i => i.state === 'failed')) warnings.push('存在无法入库的操作');
        group.warning = warnings.join(' · ');
      }
      return [...groups.values()];
    }
    function detailHTML(i, category) {
      const lines = [];
      if (i.date) lines.push([i.date, statusLabel({category, status:i.status}), i.content].join(' · '));
      if (i.score != null) lines.push(ratingChange(i));
      if (i.name) lines.push(`名称　${i.previousName} → ${i.name}`);
      if (i.description != null) lines.push(`介绍　${i.previousDescription || '无'} → ${i.description || '无'}`);
      if (i.memberOrder) lines.push('成员顺序　' + i.memberOrder.map(id => findWork(id)?.title || id).join(' → '));
      if (i.refs?.length) lines.push('来源　' + i.refs.map(r => [r.provider,r.kind,r.id].join('/')).join('、'));
      if (i.seriesLinks?.length) lines.push('所属系列　' + i.seriesLinks.map(l => seriesById(l.id)?.name || l.id).join('、'));
      const target = [i.clientWorkKey || i.targetClientWorkKey, i.targetWorkId || i.seriesId].filter(Boolean);
      if (target.length) lines.push('目标　' + target.join(' → '));
      if (i.coverReason) lines.push(i.coverReason);
      return `<li><strong>#${esc(i.index)}　${esc(opLabels[i.op] || '未知操作')}</strong> · ${esc(i.reason)}
        ${lines.map(line => `<div>${esc(line)}</div>`).join('')}</li>`;
    }
    function cardHTML({info, local, rows, series, warning}, revised) {
      const {title, category, year, season, label} = info;
      const meta = [series ? '系列' : catLabel(category), year, season !== label && season].filter(Boolean);
      const cover = local?.coverUrl || rows.find(i => i.previousCoverUrl)?.previousCoverUrl;
      const image = /^\/covers\/[^/\\?#]+$/.test(cover) ? `<img alt="" src="${esc(cover)}" onerror="this.hidden=true">` : '';
      const changes = [];
      for (const [op, name] of Object.entries(opLabels)) {
        const items = rows.filter(i => i.op === op);
        if (!items.length) continue;
        const skipped = items.filter(i => skipLabels[i.state]).length;
        const failed = items.filter(i => i.state === 'failed').length;
        const counts = [name + ' ' + items.length];
        if (skipped) counts.push('跳过 ' + skipped);
        if (failed) counts.push('失败 ' + failed);
        changes.push(`<span>${counts.join(' · ')}</span>`);
      }
      const ratings = rows.filter(i => i.score != null && i.state === 'updated');
      const writable = rows.some(i => ['created', 'updated'].includes(i.state) || i.coverStatus === 'pending');
      const check = warning && writable ? '<label class="exchange-verify"><input type="checkbox">已核对目标与可入库项</label>' : '';
      return `<article class="exchange-card${warning || revised ? ' needs-review' : ''}">
        <div class="exchange-poster"><span>${esc(Array.from(title)[0])}</span>${image}</div>
        <div class="exchange-card-info">
          <div class="exchange-heading"><h3>${esc(title)}</h3><small>${esc(meta.join(' · '))}</small></div>
          <div class="exchange-counts">${changes.join('')}${ratings.map(i => `<b>${esc(ratingChange(i))}</b>`).join('')}</div>
          ${revised ? '<strong class="exchange-warning">来源版本不同 · 已按当前档案重新预览</strong>' : ''}
          ${warning ? `<strong class="exchange-warning">${esc(warning)}</strong>` : ''}${check}
          <details><summary>操作详情（${rows.length}）</summary><ol>${rows.map(i => detailHTML(i, category)).join('')}</ol></details>
        </div>
      </article>`;
    }

    const exchange = ArchiveV2.exchange.create({api, el, toast, importBundle, importMuse, cancelPreview,
      openModal, closeModal, openSettings});
    const postMuse = (action, body) => api('/api/assistant/' + action, {method:'POST', body});
    let activePreview = null, requestId = 0;
    function cancelPreview() {
      requestId++;
      if (activePreview) postMuse('cancel', activePreview);
      activePreview = null;
      el('#exchangeApply').onclick = null;
    }
    function renderResult(result, digest, alreadyProcessed = false) {
      exchange.setView();
      const button = el('#museResult'), status = el('#museStatus');
      button.hidden = status.hidden = false;
      const reasons = new Map(), missing = new Set();
      let imported = 0, skipped = 0;
      for (const i of result.items) {
        const failedCover = i.coverStatus === 'failed';
        if (failedCover || (i.state === 'created' && !i.coverStatus)) missing.add(i.title || i.targetWorkId);
        if (i.state === 'failed') continue;
        const coverOnly = i.op === 'replace_cover' || (i.op === 'update_series' && i.changedFields?.length === 1 && i.coverUrl);
        if (i.state === 'created' || i.coverStatus === 'filled' || (i.state === 'updated' && !(coverOnly && failedCover))) {
          imported++;
        } else {
          skipped++;
          const reason = failedCover ? '封面失败' : skipLabels[i.state] || '其他';
          reasons.set(reason, (reasons.get(reason) || 0) + 1);
        }
      }
      const categories = [...reasons].map(([name, count]) => name + ' ' + count).join(' · ');
      status.dataset.success = String(!result.failed && !missing.size && !reasons.has(skipLabels.conflict));
      status.innerHTML = `<h3>${alreadyProcessed ? '此操作包已处理' : '入库结果'}</h3>
        <div class="exchange-totals"><strong>入库 ${imported} 项</strong><span>跳过 ${skipped} 项</span><span>失败 ${esc(result.failed)} 项</span></div>
        ${categories ? `<p>跳过原因　${esc(categories)}</p>` : ''}
        <p>封面待补　${esc([...missing].join('、') || '无')}</p>`;
      button.onclick = () => {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type:'application/json'}));
        link.download = `operation_result_${digest.slice(0, 12)}.json`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      };
    }

    async function importMuse(event) {
      const input = event.target, file = input.files[0];
      input.value = '';
      if (!file) return;
      if (file.size > 2000000) return toast('操作包不能超过 2 MB', true);
      const current = requestId;
      let fileText;
      try {
        // 保留 BOM、换行和空白，使文件和 WebDAV 使用完全相同的 SHA-256。
        const decoder = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true});
        fileText = decoder.decode(await file.arrayBuffer());
      } catch {
        return toast('操作包读取失败，请选择 UTF-8 JSON 文件', true);
      }
      if (current === requestId) await importBundle({fileText});
    }
    function retryPreview(source, error, revision) {
      exchange.setView('需要重新预览', '请核对操作包与当前档案');
      el('#exchangeReview').innerHTML = `<p class="exchange-warning" role="alert">${esc(error)}</p>`;
      const button = el('#exchangeApply');
      button.hidden = button.disabled = false;
      button.textContent = revision ? '按当前版本重新预览' : '重新预览';
      button.onclick = () => importBundle({...source, repreviewRevision:revision});
    }
    async function importBundle(source) {
      cancelPreview();
      const current = requestId;
      exchange.setView('入库预览', '正在读取操作包…');
      const panel = el('#exchangeReview');
      panel.replaceChildren();
      const p = source.name ? await api('/api/exchange/preview', {method:'POST', body:source}) : await postMuse('preview', source);
      const body = {previewId:p.previewId, baseRevision:p.baseRevision};
      if (current !== requestId) {
        if (p.previewId) await postMuse('cancel', body);
        return;
      }
      if (!p.ok) return retryPreview(source, p.error || '无法预览操作包', p.currentRevision);
      if (p.alreadyProcessed) {
        renderResult(p.receipt, p.sha256, true);
        exchange.delivered(null, source.name);
        return toast('此操作包已处理，可下载原回执');
      }
      activePreview = body;
      const groups = groupItems(p.items);
      const works = groups.filter(g => !g.series).length;
      const series = groups.length - works;
      const counts = [works && works + ' 部作品', series && series + ' 个系列', p.items.length + ' 项操作',
        p.skipped && '将跳过 ' + p.skipped + ' 项', p.failed && '无法入库 ' + p.failed + ' 项'];
      exchange.setView('入库预览', counts.filter(Boolean).join(' · '));
      panel.innerHTML = groups.map(g => cardHTML(g, p.sourceRevision !== p.baseRevision)).join('');
      const button = el('#exchangeApply');
      button.textContent = p.changed ? '确认入库' : '确认并生成回执';
      button.hidden = false;
      panel.onchange = () => { button.disabled = !!panel.querySelector('.exchange-verify input:not(:checked)'); };
      panel.onchange();
      button.onclick = async () => {
        if (button.disabled || activePreview !== body) return;
        activePreview = null;
        exchange.setApplying(true);
        button.textContent = '正在处理…';
        try {
          const {exchange:delivery, ...result} = await postMuse('apply', body);
          if (!result.ok) return retryPreview(source, result.error || '档案已更新，请重新预览');
          renderResult(result, p.sha256);
          exchange.delivered(delivery, source.name);
          if (delivery?.errors?.length) toast('本地已处理 · ' + delivery.errors.join(' · '), true);
        } finally {
          exchange.setApplying(false);
        }
      };
    }

    function bindSettings() {
      exchange.bind();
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
