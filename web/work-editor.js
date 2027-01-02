/* 作品录入窗口共用 S.add。打开新草稿时终止上一轮查询，保存前后核对草稿对象。 */
const sourceImport = ArchiveV2.sourceImport;
const EXPECT_FIELDS = {
  anime: ["放送开始", "话数", "导演", "制作"],
  manga: ["连载杂志", "册数", "作者"],
  game: ["平台", "游戏类型", "发行日期", "开发商"],
  novel: ["作者", "字数"],
  book: ["出版社", "页数", "ISBN"],
  movie: ["上映日", "片长", "导演"],
  shortdrama: ["集数", "上线日期"],
};

/* 站外搜索：只生成平台搜索入口，不参与解析。
   关键词占位符固定为 {q}，渲染时统一用 encodeURIComponent 编码。 */
const EXTERNAL_SEARCH_PLATFORMS = {
  movie: [
    { label: "爱奇艺", template: "https://www.iqiyi.com/so/q_{q}" },
    { label: "腾讯视频", template: "https://v.qq.com/x/search/?q={q}" },
    { label: "优酷", template: "https://search.youku.com/search_video?keyword={q}" },
    { label: "哔哩哔哩", template: "https://search.bilibili.com/all?keyword={q}" },
  ],
  novel: [
    { label: "起点中文网", template: "https://www.qidian.com/search?kw={q}" },
    { label: "番茄小说", template: "https://fanqienovel.com/search/{q}" },
    { label: "刺猬猫", template: "https://www.ciweimao.com/get-search-book-list/0-0-0-0-0-0/全部/{q}/1" },
  ],
};

function externalSearchUrl(platform, keyword) {
  return platform.template.replace("{q}", encodeURIComponent(keyword));
}

function externalSearchLinksHTML(platforms, keyword) {
  if (!keyword) return "";
  return platforms.map(p => `<a class="source-tab external-search-link" href="${esc(externalSearchUrl(p, keyword))}" target="_blank" rel="noopener noreferrer" aria-label="在 ${esc(p.label)} 搜索 ${esc(keyword)}">${ICONS.search}<span>${esc(p.label)}</span></a>`).join("");
}

function externalSearchHTML() {
  return `<div class="external-search" id="externalSearch">
    <div class="external-search-head">
      <h4>站外搜索</h4>
      <span class="hint" id="externalSearchHint"></span>
    </div>
    <div class="source-row external-search-platforms" id="externalSearchPlatforms"></div>
  </div>`;
}

function bindExternalSearch(input, platforms) {
  const links = el("#externalSearchPlatforms");
  const hint = el("#externalSearchHint");
  const sync = () => {
    const keyword = input.value.trim();
    links.style.display = keyword ? "" : "none";
    links.innerHTML = externalSearchLinksHTML(platforms, keyword);
    hint.textContent = keyword ? "在新标签页搜索当前作品名" : "输入作品名后即可搜索";
  };
  input.addEventListener("input", sync);
  sync();
}

/* ------------------------------------------------------------ 新增 / 编辑 */
function isCurrentAdd(a) {
  return S.add === a && modalIsOpen("#addModal");
}

function cancelAddLookup(a) {
  a.lookup?.abort();
  a.lookup = null;
}

function clearAddPreview(a) {
  cancelAddLookup(a);
  a.tmdbPreview = a.youshuPreview = null;
  a.tmdbRaw = a.youshuRaw = a.tmdbApiPreviewId = "";
  a.refillPreview = null;
  const refill = el("#rfPreview");
  if (refill) refill.innerHTML = "";
  const save = el("#saveWork");
  if (save) save.disabled = false;
  const preview = el("#tmdbPreview");
  if (preview) preview.innerHTML = "";
}

function resetAddDraft(a) {
  clearAddPreview(a);
  a.tmdbSelection = a.youshuApplied = a.draft = null;
  a.items = [];
}

// 搜索、详情、解析和预览共享一个请求标识。即使旧响应已到达也要检查它是否仍有效。
async function lookupAdd(a, path, body, button, loadingText) {
  if (a.busy || !isCurrentAdd(a)) return null;
  clearAddPreview(a);
  const controller = new AbortController();
  a.lookup = controller;
  if (button) {
    const html = button.innerHTML;
    button.disabled = true;
    button.textContent = loadingText;
    controller.signal.addEventListener("abort", () => {
      button.disabled = false;
      button.innerHTML = html;
    }, {once:true});
  }
  const result = await api(path, {method:"POST", body, signal:controller.signal});
  if (!isCurrentAdd(a) || a.lookup !== controller) return null;
  cancelAddLookup(a);
  return result;
}

async function submitAdd(a, write) {
  if (a.busy || !isCurrentAdd(a)) return;
  cancelAddLookup(a);
  a.busy = true;
  const body = el("#addBody"), foot = el("#addFoot");
  const close = el("#addClose");
  body.inert = foot.inert = true;
  if (close) close.disabled = true;
  try {
    return await write();
  } finally {
    a.busy = false;
    if (S.add === a) {
      body.inert = foot.inert = false;
      if (close) close.disabled = false;
    }
  }
}

function createWorkDraft(values = {}) {
  return {
    step: 1, category: null, source: null, items: [], draft: null,
    mode: "create", editId: null, busy: false, refItems: [], refSource: null,
    tmdbRaw: "", tmdbPreview: null, youshuRaw: "", youshuPreview: null, youshuApplied: null,
    ...values,
  };
}

function openWorkDraft(values) {
  cancelAddLookup(S.add);
  if (modalIsOpen("#addModal")) ArchiveV2.bgmEditor.stop(el("#addBody"));
  else rememberOverlayFocus();
  S.add = createWorkDraft(values);
  el("#addBody").inert = el("#addFoot").inert = false;
  el("#addModal").classList.toggle("is-editing", S.add.mode === "edit");
  const close = el("#addClose");
  if (close) { close.disabled = false; close.onclick = closeAdd; }
  setModalState("#addModal", true);
  renderAdd();
}

// 顶栏和单源搜索都必须先经 TMDB 的身份匹配、预览和换绑确认。
function openTmdbApiDraft(draft, editor = null) {
  if (!draft?.apiPreviewId || draft.source?.name !== "tmdb") return toast("TMDB 预览已失效，请重新获取", true);
  if (!editor) openWorkDraft({step:2, category:"movie", source:"tmdb", keyword:draft.title});
  else if (!isCurrentAdd(editor) || editor.category !== "movie") return;
  return sourceImport.previewTmdb("", draft.apiPreviewId);
}

function hasUnsavedWorkEdits(a) {
  if (a.mode !== "edit" || (!a.formDirty && !a.youshuApplied)) return false;
  toast("有未保存的修改，请先保存再重新获取资料。", true);
  return true;
}

function openAdd() {
  openWorkDraft();
}

function clearPastedSource(a) {
  a.pastedLink = "";
  a.gameRaw = null;
  a.pasteOpen = false;
}

async function confirmDiscardWork(a, target = "close") {
  if (a.busy || a.confirming) return false;
  const pasted = a.pastedLink?.trim() || a.gameRaw?.trim();
  if (!a.formDirty && !a.youshuApplied && (target === "search" || !pasted)) return true;
  cancelAddLookup(a);
  a.confirming = true;
  try {
    const [title, message] = {
      category:["返回选择分类？", "返回后会清除当前分类的粘贴内容和预览，保留搜索关键词。"],
      search:["返回并放弃填写内容？", "当前表单的修改不会保留，搜索关键词仍在。"],
      close:["放弃未保存的内容？", "关闭后，尚未保存的作品资料和个人记录将丢失。"],
    }[target];
    const ok = await confirmDialog({
      title, message, confirmText:"放弃修改", cancelText:"继续填写", danger:true,
    });
    return ok && isCurrentAdd(a);
  } finally { a.confirming = false; }
}

async function closeAdd() {
  const a = S.add;
  if (!isCurrentAdd(a) || a.busy || a.confirming) return;
  if (await confirmDiscardWork(a)) finishAdd(a);
}

// 保存成功、已确认打开已有条目等程序退出不能再次弹出放弃确认。
function finishAdd(a) {
  if (!isCurrentAdd(a)) return;
  cancelAddLookup(a);
  el("#addBody").inert = el("#addFoot").inert = false;
  ArchiveV2.bgmEditor.stop(el('#addBody'));
  restoreOverlayFocus();
  setModalState("#addModal", false);
  el("#addModal").classList.remove("is-editing");
  if (a.returnToImmersive) {
    const scroll = a.returnToImmersive.scrollTop;
    requestAnimationFrame(() => { if (S.add === a && !a.saving) immersiveView?.editReturned(scroll); });
  }
}

function openEdit(w) {
  openEditWithReturn(w, null);
}

function openImmersiveEdit(work, scrollTop) {
  openEditWithReturn(work, {scrollTop});
}

function openEditWithReturn(w, returnToImmersive) {
  const source = w.source?.name || null;
  openWorkDraft({
    step: 3, mode: "edit", editId: w.id, category: w.category,
    source, refSource: source, draft: JSON.parse(JSON.stringify(w)), returnToImmersive,
  });
}

function workSourceHTML(a, edit = false) {
  const sources = S.categories.find(item => item.key === a.category)?.sources || [];
  const current = edit ? a.refSource : a.source;
  const active = sources.includes(current) ? current : sources[0];
  if (edit) a.refSource = active;
  else a.source = active;
  const key = edit ? "rf" : "add";
  const query = edit ? a.draft?.title : a.keyword;
  const bookmark = sourceImport.supportsUnifiedBookmarklet(a.category);
  const platforms = edit || a.category === "novel" ? EXTERNAL_SEARCH_PLATFORMS[a.category] : null;
  return `<section class="work-lookup" aria-label="${edit ? "重新获取作品信息" : "搜索作品"}">
    <h3 class="work-heading">${edit ? "重新获取资料" : esc(catLabel(a.category)) + " · 搜索资料"}</h3>
    ${edit ? '<p class="work-help">先对照资料，再选择要更新的字段。个人评分和经历会保留。</p>' : ""}
    <div class="search-row">
      <input id="${key}Keyword" aria-label="作品名称" value="${esc(query || "")}" placeholder="输入作品名称" autocomplete="off">
      <button type="button" class="btn btn-primary" id="${key}Search">${ICONS.search} 搜索</button>
    </div>
    <div class="source-row" id="${key}Sources" role="group" aria-label="搜索来源">
      ${sources.map(s => `<button type="button" class="source-tab ${s === active ? "active" : ""}" data-${edit ? "rfsrc" : "src"}="${esc(s)}" aria-pressed="${s === active}">${esc(S.sourceLabels[s] || s)}</button>`).join("")}
    </div>
    ${a.category === "novel" ? `<p class="work-help" id="webSourceHint"${active === "web" ? "" : " hidden"}>按书名查找起点或番茄的作品页面。找不到时也可以粘贴链接。</p>` : ""}
    ${bookmark ? '<div class="tmdb-preview" id="tmdbPreview"></div>' : ""}
    ${edit ? '<div id="rfPreview"></div>' : ""}
    <div class="results" id="${key}Results" aria-label="搜索结果" aria-live="polite"></div>
    <details class="work-options" id="${key}Paste"${!edit && a.pasteOpen ? " open" : ""}>
      <summary tabindex="0">粘贴链接${bookmark ? "或书签资料" : edit ? "" : "或资料 JSON"}</summary>
      <div class="link-row">
        <input id="${key}Link" aria-label="作品链接或资料" value="${esc(a.pastedLink || "")}" placeholder="${bookmark ? "粘贴链接或书签 JSON" : edit ? "粘贴作品链接" : "粘贴作品链接或资料 JSON"}">
        <button type="button" class="btn" id="${edit ? "rfParse" : "parseLink"}">解析</button>
      </div>
      ${bookmark ? sourceImport.tmdbImportHTML(a) : ""}
    </details>
    ${sourceImport.gamePasteHTML(a)}
    ${platforms ? `<details class="work-options"><summary tabindex="0">在其他平台查找</summary>${externalSearchHTML()}</details>` : ""}
  </section>`;
}

function bindWorkSource(a, edit = false) {
  const key = edit ? "rf" : "add";
  const input = el(`#${key}Keyword`), link = el(`#${key}Link`);
  const search = edit ? doRefillSearch : doSearch, parse = edit ? doRefillParse : doParseLink;
  const enter = fn => event => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229 || event.repeat) return;
    event.preventDefault();
    fn();
  };
  const paste = el(`#${key}Paste`);
  paste.ontoggle = () => { if (isCurrentAdd(a) && paste.isConnected) a.pasteOpen = paste.open; };
  input.onkeydown = enter(search);
  input.oninput = () => {
    if (!edit) a.keyword = input.value;
    clearAddPreview(a);
  };
  link.onkeydown = enter(parse);
  link.oninput = () => { a.pastedLink = link.value; clearAddPreview(a); };
  el(`#${key}Search`).onclick = search;
  el(edit ? "#rfParse" : "#parseLink").onclick = parse;
  const tabs = elAll(edit ? "[data-rfsrc]" : "[data-src]", el("#addBody"));
  const render = edit ? renderRefillResults : renderResults;
  tabs.forEach(button => button.onclick = () => {
    const next = edit ? button.dataset.rfsrc : button.dataset.src;
    if ((edit ? a.refSource : a.source) === next) return;
    clearAddPreview(a);
    if (edit) { a.refSource = next; a.refItems = []; }
    else { a.source = next; a.items = []; a.keyword = input.value; }
    tabs.forEach(tab => {
      tab.classList.toggle("active", tab === button);
      tab.setAttribute("aria-pressed", String(tab === button));
    });
    const hint = el("#webSourceHint");
    if (hint) hint.hidden = next !== "web";
    render();
  });
  if ((edit || a.category === "novel") && EXTERNAL_SEARCH_PLATFORMS[a.category]) {
    bindExternalSearch(input, EXTERNAL_SEARCH_PLATFORMS[a.category]);
  }
  if (sourceImport.supportsUnifiedBookmarklet(a.category)) sourceImport.bindTmdbImport(a);
  sourceImport.bindGamePaste(a);
  render();
}

function renderAdd() {
  const a = S.add;
  const steps = el("#addSteps");
  const edit = a.mode === "edit";
  steps.hidden = edit;
  steps.innerHTML = edit ? "" : ["选分类", "取资料", "确认入库"].map((name, index) =>
    `<span${a.step === index + 1 ? ' class="on" aria-current="step"' : ""}><b>${index + 1}</b> ${name}</span>`).join("");
  el("#addTitle").textContent = edit ? "编辑作品" : "添加作品";
  const body = el("#addBody");
  body.scrollTop = 0;
  body.oninput = body.onchange = null;
  if (a.step === 1) {
    body.innerHTML = `<h3 class="work-heading">选择作品分类</h3>
    <p class="work-help">选择分类后可搜索资料，也可以直接手动填写。</p>
    <div class="cat-grid">${CAT_ORDER.map(k => {
      const c = S.categories.find(x => x.key === k) || {};
      return `<button class="cat-choice" data-cat="${k}"><div class="c-label">${esc(c.label || k)}</div><div class="c-src">${esc((c.sources || []).map(s => S.sourceLabels[s] || s).join(" / "))}</div></button>`;
    }).join("")}</div>`;
    elAll(".cat-choice", body).forEach(b => b.onclick = () => {
      resetAddDraft(a);
      a.category = b.dataset.cat;
      a.source = S.categories.find(x => x.key === a.category)?.sources[0];
      a.step = 2;
      renderAdd();
    });
    el("#addFoot").innerHTML = `<button class="btn btn-ghost" id="addCancel">取消</button><button class="btn" id="addManual">跳过，手动填写</button>`;
    el("#addCancel").onclick = closeAdd;
    el("#addManual").onclick = () => startManualDraft(a, a.keyword?.trim());
  } else if (a.step === 2) {
    body.innerHTML = workSourceHTML(a);
    bindWorkSource(a);
    el("#addFoot").innerHTML = `<button class="btn btn-ghost" id="addBack">${ICONS.back} 上一步</button><button class="btn" id="addManual">跳过，手动填写</button>`;
    el("#addBack").onclick = async () => {
      if (!await confirmDiscardWork(a, "category") || !isCurrentAdd(a)) return;
      resetAddDraft(a);
      clearPastedSource(a);
      a.category = a.source = null;
      a.step = 1;
      renderAdd();
    };
    el("#addManual").onclick = () => startManualDraft(a, el("#addKeyword").value.trim());
  } else {
    renderForm();
  }
  const step = a.step;
  const target = step === 1 ? "#addBody .cat-choice" : step === 2 ? "#addKeyword" : "#fTitle";
  requestAnimationFrame(() => {
    if (!isCurrentAdd(a) || step !== a.step || a.confirming || (step === 2 && (a.tmdbPreview || a.youshuPreview))) return;
    el(target)?.focus?.({preventScroll:true});
  });
}

function startManualDraft(a, title = "") {
  resetAddDraft(a);
  if (!a.category && CAT_ORDER.includes(S.filters.cat)) a.category = S.filters.cat;
  a.draft = { title, source: {name: "manual", label: "手动"}, tags: [], creators: [], infobox: [], userFields: [] };
  a.step = 3;
  renderAdd();
}

function renderResults() {
  const a = S.add;
  const box = el("#addResults");
  if (!box) return;
  if (!a.items.length) { box.innerHTML = '<p class="work-empty">输入名称后搜索，或从下方粘贴资料。</p>'; return; }
  box.innerHTML = a.items.map((it, i) => `
    <div class="result" data-i="${i}" tabindex="0" role="button" aria-label="选用 ${esc(it.title)}">
      <div class="result-cover">${it.cover ? `<img src="${esc(it.cover)}" loading="lazy" decoding="async" onerror="this.style.display='none'">` : ""}</div>
      <div class="result-main">
        <div class="result-title">${esc(it.title)}${it.subtitle ? ` <span style="color:var(--lenso-label-tertiary);font-size:11px">${esc(it.subtitle)}</span>` : ""}</div>
        <div class="result-meta">${esc([it.meta, it.year].filter(Boolean).join(" · "))}${it.coverMissing ? " · 该来源无封面" : ""}</div>
      </div>
    </div>`).join("");
  elAll(".result", box).forEach(r => {
    r.onclick = () => pickItem(Number(r.dataset.i));
    r.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickItem(Number(r.dataset.i)); } };
  });
}

async function doSearch() {
  const a = S.add;
  const kw = (el("#addKeyword").value || "").trim();
  if (!kw) return toast("请输入关键词", true);
  a.items = [];
  renderResults();
  const r = await lookupAdd(a, "/api/search", { category: a.category, source: a.source, keyword: kw }, el("#addSearch"), "搜索中…");
  if (!r) return;
  if (!r.ok) return toast(r.error || "搜索失败", true);
  a.items = r.items || [];
  renderResults();
  if (!a.items.length) toast("这个来源没搜到，换个来源或粘贴链接试试");
}

async function pickItem(i) {
  const a = S.add;
  const it = a.items[i];
  if (!it) return;
  if (it.draft?.source?.name === "tmdb") return openTmdbApiDraft(it.draft, a);
  if (it.draft) { clearAddPreview(a); a.draft = it.draft; a.step = 3; return renderAdd(); }
  toast("正在读取条目详情…");
  const r = await lookupAdd(a, "/api/resolve", { source: it.ref?.source || a.source, ref: it.ref, category: a.category });
  if (!r) return;
  if (!r.ok || !r.draft) return toast(r.error || "读取失败", true);
  if (r.draft.source?.name === "tmdb") return openTmdbApiDraft(r.draft, a);
  a.draft = r.draft; a.step = 3; renderAdd();
}

async function doParseLink() {
  const a = S.add;
  clearAddPreview(a);
  const input = (el("#addLink").value || "").trim();
  if (!input) return toast("请粘贴链接或书签 JSON", true);
  if (input.charAt(0) === "{" || input.charAt(0) === "[") {
    return sourceImport.importJsonInput(input, { refill: false });
  }
  const r = await lookupAdd(a, "/api/web-import", { input, category: a.category }, el("#parseLink"), "解析中…");
  if (!r) return;
  if (!r.ok || !r.draft) return toast(r.error || "解析失败", true);
  a.draft = r.draft; a.step = 3; renderAdd();
  if (r.warnings && r.warnings.length) toast(`${r.sourceLabel || "导入"}：${r.warnings.join("；")}`, true);
  else toast(`${r.sourceLabel || "导入"}：已识别，请核对字段`);
}

function firstStatusOptions(category, selected = "active") {
  const statuses = S.categories.find(item => item.key === category)?.statuses || GENERIC_STATUS;
  return Object.entries(statuses).filter(([key]) => key !== "not_started").map(([key, label]) =>
    `<option value="${key}" ${key === selected ? "selected" : ""}>${esc(label)}</option>`).join("");
}

function renderForm() {
  ArchiveV2.bgmEditor.stop(el('#addBody'));
  const a = S.add;
  const d = a.draft || {};
  const body = el("#addBody");
  const cat = a.category;
  const infoboxKeys = (d.infobox || []).map(i => i.key);
  const manual = a.mode === "create" && d.source?.name === "manual";
  const reading = a.mode === "create" && d.source?.name === "weread";
  const choices = reading ? ["book", "novel"] : CAT_ORDER;
  const gaps = manual || reading ? [] : (EXPECT_FIELDS[cat] || []).filter(k => !infoboxKeys.includes(k));
  const coverSrc = sourceImport.draftCoverSrc(d);
  const hasCover = Boolean(coverSrc);
  const isEdit = a.mode === "edit";
  const media = `
      <div class="cover-preview">
        <div class="cp-box">${hasCover ? `<img id="cpImg" src="${esc(coverSrc)}" onerror="this.style.display='none'">` : `<div class="cover-fallback"><span>${esc(catLabel(cat) || "待选分类")}</span></div>`}</div>
        <div class="cp-info">
          <div>封面来源：${esc(isEdit ? ArchiveV2.immersive.fieldSource(d, "cover") : (d.source?.label || d.source?.name || "手动"))}</div>
          <div>${d.cover ? "已有本地封面，保存时保留" : (d.coverUrl ? "保存时会尝试下载到本地" : "没有封面，卡片会显示分类占位图")}</div>
          <input id="coverUrlInput" class="reason" aria-label="替换封面的图片链接" placeholder="粘贴图片链接替换封面" value="">
          <label class="btn btn-sm cover-file-choice">选择本地图片<input id="coverFile" type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden></label>
          <p id="coverReplaceNote" class="muted-note">选择后先预览；保存时替换，旧封面文件会保留，可用撤销恢复。</p>
        </div>
      </div>
      <div class="form-grid">
        ${ArchiveV2.backgroundEditor.form(d, 'fImmersiveBackgrounds')}
        ${ArchiveV2.bgmEditor.form(d, 'workBgm')}
      </div>`;
  const tabs = [["basic", "基础资料"], ["visual", "视觉与音乐"], ["refill", "重新获取"]];
  body.innerHTML = `
    ${isEdit ? `<div class="seg edit-tabs" role="tablist" aria-label="编辑分区">${tabs.map(([key,label]) =>
      `<button type="button" role="tab" data-edit-tab="${key}" id="workTab-${key}" aria-controls="workPanel-${key}">${label}</button>`).join("")}</div>` : ""}
    <div ${isEdit ? 'role="tabpanel" id="workPanel-basic" aria-labelledby="workTab-basic" data-edit-panel="basic"' : 'class="work-confirm"'}>
      <div class="form-grid work-primary">
        <div class="form-item"><label for="fTitle">作品标题</label><input id="fTitle" required placeholder="请输入标题" value="${esc(d.title || "")}"></div>
        ${manual || reading ? `<div class="form-item"><label for="fCategory">${reading ? "微信读书分类（可调整）" : "作品分类"}</label>
          <select id="fCategory" required>${manual ? '<option value="">请选择分类</option>' : ""}${choices.map(key =>
            `<option value="${key}" ${key === cat ? "selected" : ""}>${esc(catLabel(key))}</option>`).join("")}</select></div>` :
          `<div class="form-item"><span class="work-caption">作品分类</span><div class="work-category">${esc(catLabel(cat))}<small>${esc(d.source?.label || S.sourceLabels?.[d.source?.name] || "")}</small></div></div>`}
        ${isEdit ? "" : `<div class="form-item"><label for="fRating">个人评分（可留空）</label>
          <input type="number" id="fRating" min="0" max="10" step="0.5" placeholder="0–10，支持半分"></div>
        <div class="form-item"><label for="fFirstStatus">初始状态</label>
          <select id="fFirstStatus">${firstStatusOptions(cat)}</select></div>
        <div class="form-item full"><label for="fFirstContent">第一条经历（可留空）</label>
          <input id="fFirstContent" placeholder="例如：刚读完第一章"></div>`}
      </div>
      ${sourceImport.gameFactsHTML(d)}
      <div class="form-grid work-metadata">
        <div class="form-section-title full"><span>补充资料</span><small>可稍后在编辑中完善</small></div>
        <div class="form-item"><label for="fOriginal">原名 / 副标题</label><input id="fOriginal" value="${esc(d.originalTitle || "")}"></div>
        <div class="form-item"><label for="fYear">年份</label><input id="fYear" value="${esc(d.year || "")}"></div>
        <div class="form-item"><label for="fTags">标签（逗号分隔）</label><input id="fTags" value="${esc((d.tags || []).join("，"))}"></div>
        <div class="form-item"><label for="fCreators">创作者（角色：名字，分号分隔）</label><input id="fCreators" value="${esc((d.creators || []).map(c => c.role + "：" + c.name).join("；"))}"></div>
        <div class="form-item full"><label for="fSummary">简介</label><textarea id="fSummary" rows="3">${esc(d.summary || "")}</textarea></div>
      </div>
      ${isEdit ? `<details class="rf-locks work-options"><summary tabindex="0">字段来源与保护</summary>
        <p class="muted-note">手动修改会自动保护。也可勾选未改动的字段，点击「保存修改」后保护现值。重新获取时仍可逐项确认替换。</p>
        ${d.provenanceWarning ? `<p class="tmdb-warning">${esc(d.provenanceWarning)}</p>` : ""}
        ${Object.entries(ArchiveV2.immersive.fieldLabels).map(([key, name]) => {
          const locked = d.provenance?.v === 1 && d.provenance.fields?.[key]?.locked;
          return `<label><input type="checkbox" data-lock-field="${key}"${locked ? " checked disabled" : ""}>${name}<small>${esc(ArchiveV2.immersive.fieldSource(d,key))}</small></label>`;
        }).join("")}</details>` : ""}
      ${gaps.length || d.infobox?.length ? `<p class="tip">${d.infobox?.length ? `已有 ${d.infobox.length} 项来源资料。` : ""}${gaps.length ? `可稍后补充：${esc(gaps.join("、"))}。` : ""}</p>` : ""}
    </div>
    ${isEdit ? `<div data-edit-panel="visual" role="tabpanel" id="workPanel-visual" aria-labelledby="workTab-visual" hidden>${media}</div>
      <div data-edit-panel="refill" role="tabpanel" id="workPanel-refill" aria-labelledby="workTab-refill" hidden>${workSourceHTML(a, true)}</div>` :
      `<details id="workMedia" class="work-options"><summary tabindex="0">封面、背景与音乐 <small>可选</small></summary>${media}</details>`}`;

  el("#addFoot").innerHTML = isEdit
    ? `<button class="btn btn-ghost" id="addCancel">取消</button><button class="btn btn-primary" id="saveWork">保存修改</button>`
    : `<button class="btn btn-ghost" id="addBack2">${ICONS.back} 上一步</button><button class="btn btn-primary" id="saveWork">保存入库</button>`;
  body.oninput = body.onchange = event => {
    if (isEdit && event.target.closest('[data-edit-panel="refill"]')) return;
    a.formDirty = true;
    if (isEdit && (a.refillPreview || a.tmdbPreview || a.youshuPreview)) clearAddPreview(a);
  };
  if (isEdit) {
    const buttons = elAll("[data-edit-tab]", body);
    const setEditTab = tab => {
      if (tab !== "refill") cancelAddLookup(a);
      if (tab !== "visual") ArchiveV2.bgmEditor.stop(body);
      buttons.forEach(btn => {
        const on = btn.dataset.editTab === tab;
        btn.classList.toggle("on", on);
        btn.setAttribute("aria-selected", String(on));
        btn.tabIndex = on ? 0 : -1;
      });
      elAll("[data-edit-panel]", body).forEach(panel => {
        panel.hidden = panel.dataset.editPanel !== tab;
      });
      el("#saveWork").disabled = tab === "refill" && Boolean(a.refillPreview);
      body.scrollTop = 0;
    };
    buttons.forEach((btn, index) => {
      btn.onclick = () => setEditTab(btn.dataset.editTab);
      btn.onkeydown = event => {
        if (event.isComposing || event.keyCode === 229) return;
        const n = buttons.length;
        const next = {ArrowLeft:(index+n-1)%n, ArrowRight:(index+1)%n, Home:0, End:n-1}[event.key];
        if (next == null) return;
        event.preventDefault();
        setEditTab(buttons[next].dataset.editTab);
        buttons[next].focus();
      };
    });
    setEditTab("basic");
  }

  const cancelBtn = el("#addCancel"); if (cancelBtn) cancelBtn.onclick = closeAdd;
  const category = el("#fCategory");
  if (category) category.onchange = () => {
    a.category = category.value;
    const status = el("#fFirstStatus");
    status.innerHTML = firstStatusOptions(a.category, status.value);
    const fallback = el(".cover-fallback span", body);
    if (fallback) fallback.textContent = catLabel(a.category) || "待选分类";
  };
  const b2 = el("#addBack2"); if (b2) b2.onclick = async () => {
    if (!await confirmDiscardWork(a, "search") || !isCurrentAdd(a)) return;
    ArchiveV2.bgmEditor.stop(body);
    a.formDirty = false;
    resetAddDraft(a);
    if (a.category !== cat) clearPastedSource(a);
    if (manual) a.source = S.categories.find(item => item.key === a.category)?.sources[0];
    a.step = a.category ? 2 : 1;
    renderAdd();
  };
  ArchiveV2.bgmEditor.bind(body, 'workBgm', toast);
  ArchiveV2.backgroundEditor.bind(body, 'fImmersiveBackgrounds', toast, urls => {
    if (a.draft !== d || !isCurrentAdd(a)) return;
    d.immersiveBackgroundUrls = urls;
    a.formDirty = true;
  });
  const coverFile = el("#coverFile");
  if (coverFile) coverFile.onchange = async () => {
    const file = coverFile.files?.[0];
    coverFile.value = "";
    if (!file) return;
    const note = el("#coverReplaceNote");
    if (note) note.textContent = "正在上传并生成替换预览…";
    try {
      const response = await fetch("/api/covers/local", {method: "POST", headers: ArchiveV2.backgroundEditor.imageHeaders(file), body: file});
      const result = await response.json();
      if (!response.ok || !result.ok || !result.image?.url) throw Error(result.error || "封面上传失败");
      d.cover = result.image.url;
      d.coverUrl = "";
      const input = el("#coverUrlInput");
      if (input) input.value = result.image.url;
      const image = el("#cpImg");
      if (image) { image.src = result.image.url; image.style.display = ""; }
      else {
        const box = el(".cp-box");
        if (box) box.innerHTML = '<img id="cpImg" src="' + esc(result.image.url) + '" alt="封面替换预览">';
      }
      a.formDirty = true;
      if (note) note.textContent = "替换预览已就绪；点击保存后生效，旧封面文件保留，可撤销。";
    } catch (error) {
      if (note) note.textContent = error.message || "封面上传失败";
      toast(note?.textContent || "封面上传失败", true);
    }
  };
  el("#saveWork").onclick = saveWork;
  if (isEdit) bindWorkSource(a, true);
  else el("#workMedia").ontoggle = event => {
    if (!event.target.open) ArchiveV2.bgmEditor.stop(body);
  };
}

/* 重新获取作品信息：只更新元数据，保留个人记录 */
async function doRefillSearch() {
  const a = S.add;
  const kw = (el("#rfKeyword").value || "").trim();
  if (!kw) return toast("请输入关键词", true);
  const src = a.refSource || ((S.categories.find(c => c.key === a.category) || {}).sources || [])[0];
  const list = (S.categories.find(c => c.key === a.category) || {}).sources || [];
  const useSrc = list.includes(src) ? src : list[0];
  a.refItems = [];
  renderRefillResults();
  const r = await lookupAdd(a, "/api/search", { category: a.category, source: useSrc, keyword: kw }, el("#rfSearch"), "搜索中…");
  if (!r) return;
  if (!r.ok) return toast(r.error || "搜索失败", true);
  a.refSource = useSrc;
  a.refItems = r.items || [];
  renderRefillResults();
  if (!a.refItems.length) toast("这个来源没搜到，换个来源或粘贴链接");
}

function renderRefillResults() {
  const box = el("#rfResults");
  if (!box) return;
  const items = S.add.refItems || [];
  if (!items.length) {
    box.innerHTML = '<p class="work-empty">选择搜索结果后可预览差异，不会直接保存。</p>';
    return;
  }
  box.innerHTML = items.map((it, i) => `
      <div class="result" data-rfi="${i}" tabindex="0" role="button" aria-label="预览 ${esc(it.title)} 的资料差异">
      <div class="result-cover">${it.cover ? `<img src="${esc(it.cover)}" loading="lazy" decoding="async" onerror="this.style.display='none'">` : ""}</div>
      <div class="result-main">
        <div class="result-title">${esc(it.title)}${it.subtitle ? ` <span style="color:var(--lenso-label-tertiary);font-size:11px">${esc(it.subtitle)}</span>` : ""}</div>
        <div class="result-meta">${esc([it.meta, it.year].filter(Boolean).join(" · "))}${it.coverMissing ? " · 该来源无封面" : ""}</div>
      </div>
      <span class="refill-tag">预览差异</span>
    </div>`).join("");
  elAll("[data-rfi]", box).forEach(r => {
    r.onclick = () => pickRefill(Number(r.dataset.rfi));
    r.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickRefill(Number(r.dataset.rfi)); } };
  });
}

async function pickRefill(i) {
  const a = S.add;
  const it = (a.refItems || [])[i];
  if (!it) return;
  let draft = it.draft;
  if (!draft) {
    toast("正在读取条目详情…");
    const r = await lookupAdd(a, "/api/resolve", { source: it.ref?.source || a.refSource, ref: it.ref, category: a.category });
    if (!r) return;
    if (!r.ok || !r.draft) return toast(r.error || "读取失败", true);
    draft = r.draft;
  }
  if (draft.source?.name === "tmdb") return openTmdbApiDraft(draft, a);
  await applyRefill(a, draft);
}

async function doRefillParse() {
  const a = S.add;
  clearAddPreview(a);
  const input = (el("#rfLink").value || "").trim();
  if (!input) return toast("请粘贴链接", true);
  if (input.charAt(0) === "{" || input.charAt(0) === "[") {
    return sourceImport.importJsonInput(input, { refill: true });
  }
  const r = await lookupAdd(a, "/api/web-import", { input, category: a.category }, el("#rfParse"), "解析中…");
  if (!r) return;
  if (!r.ok || !r.draft) return toast(r.error || "解析失败", true);
  await applyRefill(a, r.draft);
}

function refillValue(key, value, meta) {
  if (value == null || value === "" || (Array.isArray(value) && !value.length)) return '<span class="muted-note">空白</span>';
  if (key === "cover") {
    const url = String(value);
    const src = /^https?:\/\//i.test(url) ? `/api/img?url=${encodeURIComponent(url)}`
      : /^\/?covers\//.test(url) ? sourceImport.draftCoverSrc({cover:url}) : "";
    return src ? `<img class="rf-cover" src="${esc(src)}" loading="lazy" alt="封面预览">` : "封面无法预览";
  }
  if (key === "ratingRef") {
    const votes = meta?.total ?? meta?.votes;
    return esc([`${value} / 10`, meta?.source, votes == null ? "" : `${votes} 人`].filter(Boolean).join(" · "));
  }
  if (Array.isArray(value)) {
    return esc(value.map(item => {
      if (key === "creators") return [item?.role, item?.name].filter(Boolean).join("：");
      if (key === "infobox") return `${item?.key || ""}：${item?.value ?? ""}`;
      return String(item);
    }).join(key === "infobox" ? "\n" : "、"));
  }
  return esc(value);
}

function refillPreviewHTML(preview) {
  const fields = preview.fields;
  const rows = fields.map(field => {
    const {key, current, incoming, currentMeta, incomingMeta} = field;
    const label = ArchiveV2.immersive.fieldLabels[key];
    return `<div class="rf-row">
      <label><input type="checkbox" data-rf-field="${esc(key)}"${field.selected && !field.locked ? " checked" : ""}>${esc(label)}${field.locked ? " · 手动保护" : ""}</label>
      <div><small>当前 · ${esc(field.currentSource || "来源未记录")}</small><div>${refillValue(key, current, currentMeta)}</div></div>
      <div><small>候选 · ${esc(field.incomingSource || "来源未记录")}</small><div>${refillValue(key, incoming, incomingMeta)}</div></div>
    </div>`;
  }).join("");
  return `<section class="rf-compare" aria-labelledby="rfCompareTitle">
    <h4 id="rfCompareTitle" tabindex="-1">核对资料差异</h4>
    <p class="muted-note">${rows ? "默认仅补空。勾选后将采用候选资料，包括你明确选中的手动保护项。" : "没有可更新的字段。"}</p>
    ${(preview.warnings || []).map(text => `<p class="tmdb-warning">${esc(text)}</p>`).join("")}
    ${rows}
    <p role="alert" id="rfError"></p>
    <div class="rf-actions"><button type="button" class="btn btn-sm" id="rfCancel">保留当前</button>
      <button type="button" class="btn btn-sm" id="rfRefresh">重新预览</button>
      ${rows ? '<button type="button" class="btn btn-sm" id="rfDefaults">只补空</button><button type="button" class="btn btn-sm btn-primary" id="rfApply">采用所选</button>' : ""}
    </div></section>`;
}

async function applyRefill(a, draft) {
  if (!isCurrentAdd(a) || a.mode !== "edit" || !a.editId || hasUnsavedWorkEdits(a)) return;
  const origin = document.activeElement;
  const preview = await lookupAdd(a, "/api/sources/preview", { id:a.editId, draft });
  if (!preview) return;
  if (!preview.ok || !preview.previewId || !Array.isArray(preview.fields)) return toast(preview.error || "无法预览资料", true);
  a.refillPreview = preview;
  const box = el("#rfPreview");
  box.innerHTML = refillPreviewHTML(preview);
  el("#saveWork").disabled = true;
  el("#rfCancel").onclick = () => {
    clearAddPreview(a);
    (origin?.isConnected ? origin : el("#rfKeyword"))?.focus();
  };
  el("#rfRefresh").onclick = () => applyRefill(a, draft);
  const inputs = elAll("[data-rf-field]", box);
  if (inputs.length) {
    const apply = el("#rfApply");
    const selected = () => inputs.filter(input => input.checked).map(input => input.dataset.rfField);
    const sync = () => { apply.disabled = !selected().length; };
    inputs.forEach(input => input.onchange = sync);
    el("#rfDefaults").onclick = () => { inputs.forEach(input => input.checked = input.defaultChecked); sync(); };
    apply.onclick = () => saveRefill(a, preview, selected());
    sync();
  }
  el("#rfCompareTitle")?.focus?.();
}

async function saveRefill(a, preview, fields) {
  if (!isCurrentAdd(a) || a.refillPreview !== preview || a.busy || !fields.length || hasUnsavedWorkEdits(a)) return;
  const body = { previewId:preview.previewId, baseRevision:preview.baseRevision, fields };
  const r = await submitAdd(a, () => api(`/api/works/${a.editId}/refill`, {method:"POST", body}));
  if (!r || !isCurrentAdd(a) || a.refillPreview !== preview) return;
  if (!r.ok) {
    el("#rfError").textContent = r.error || "更新失败，请重新预览";
    return;
  }
  const warnings = r.coverReport?.reason || (r.warnings || []).join("；");
  if (r.changed === false) return toast(warnings || "资料未变更", Boolean(warnings));
  a.draft = JSON.parse(JSON.stringify(r.work));
  clearAddPreview(a);
  a.refItems = [];
  clearPastedSource(a);
  renderAdd();
  toast(warnings || "已更新所选资料，个人记录已保留", Boolean(warnings));
}

async function saveWork() {
  const a = S.add;
  if (a.busy || !isCurrentAdd(a)) return;
  if (!el("#fTitle").value.trim()) {
    if (a.mode === "edit") el('[data-edit-tab="basic"]')?.click();
    el("#fTitle").focus();
    return toast("标题不能为空", true);
  }
  // 在表单进入 inert 状态前校验，让浏览器能聚焦到有误的输入框。
  if (a.mode === "create") {
    const category = el("#fCategory");
    if (category && !category.reportValidity()) return;
    if (!el("#fRating").reportValidity()) return;
  }
  const btn = el("#saveWork");
  const label = btn.textContent;
  btn.textContent = "保存中…";
  try {
    return await submitAdd(a, () => saveWorkForm(a));
  } finally {
    btn.textContent = label;
  }
}

// 仅传原始候选元数据，供服务端比较手改；不复制个人记录、背景图和音乐。
function originalSourceDraft(candidate) {
  const keys = [...Object.keys(ArchiveV2.immersive.fieldLabels), "coverUrl", "ratingMeta", "source"];
  return Object.fromEntries(keys.filter(key => Object.hasOwn(candidate, key)).map(key => [key, candidate[key]]));
}

async function saveWorkForm(a) {
  let bgm, backgrounds;
  try {
    backgrounds = ArchiveV2.backgroundEditor.read(el('#addBody'), 'fImmersiveBackgrounds');
    bgm = await ArchiveV2.bgmEditor.read(el('#addBody'), 'workBgm');
  } catch (error) {
    if (isCurrentAdd(a)) {
      if (a.mode === "edit") el('[data-edit-tab="visual"]')?.click();
      else el("#workMedia").open = true;
      toast(error.message, true);
    }
    return;
  }
  if (!isCurrentAdd(a)) return;
  const title = el("#fTitle").value.trim();
  if (!title) return toast("标题不能为空", true);
  const creatorsRaw = el("#fCreators").value.trim();
  const creators = creatorsRaw ? creatorsRaw.split(/[；;]/).map(p => {
    const m = p.split(/[：:]/);
    return m.length > 1 ? { role: m[0].trim(), name: m.slice(1).join(":").trim() } : { role: "创作者", name: p.trim() };
  }) : [];
  const draft = Object.assign({}, a.draft, {
    title,
    originalTitle: el("#fOriginal").value.trim(),
    year: el("#fYear").value.trim(),
    tags: el("#fTags").value.split(/[，,]/).map(s => s.trim()).filter(Boolean),
    summary: el("#fSummary").value.trim(),
    immersiveBackgroundUrls: backgrounds,
    bgm,
    creators,
  });
  const coverInput = el("#coverUrlInput");
  if (coverInput && coverInput.value.trim()) {
    draft.coverUrl = coverInput.value.trim();
    draft.coverReferer = "";
  }
  if (a.mode === "edit") {
    const payload = { title: draft.title, originalTitle: draft.originalTitle, year: draft.year, tags: draft.tags, summary: draft.summary, creators: draft.creators, immersiveBackgroundUrls: draft.immersiveBackgroundUrls, bgm:draft.bgm };
    const lockFields = elAll("[data-lock-field]:checked:not(:disabled)").map(input => input.dataset.lockField);
    if (lockFields.length) payload.lockFields = lockFields;
    if (coverInput && coverInput.value.trim()) payload.cover = coverInput.value.trim();
    if (a.youshuApplied) {
      payload.originalDraft = originalSourceDraft(a.youshuApplied.draft);
      if (draft.source && typeof draft.source === "object") payload.source = draft.source;
      if (Array.isArray(draft.infobox)) payload.infobox = draft.infobox;
      if (draft.ratingRef != null) {
        payload.ratingRef = draft.ratingRef;
        payload.ratingMeta = draft.ratingMeta || {};
      }
      if (!draft.cover && /^https?:\/\//i.test(draft.coverUrl || "")) {
        // PATCH 会先继承现有的空 cover 字段；这里直接传 cover，避免 normalize_work 把空 cover 当成已指定而跳过 coverUrl。
        payload.cover = draft.coverUrl;
        payload.coverReferer = draft.coverReferer || "";
        payload.coverProxy = false;
      }
    }
    const r = await api(`/api/works/${a.editId}`, { method: "PATCH", body: payload });
    if (!isCurrentAdd(a)) return;
    if (!r.ok) return toast(r.error || "保存失败", true);
    const immersiveReturn = a.returnToImmersive;
    if (immersiveReturn) a.saving = true;
    finishAdd(a);
    if (immersiveReturn) requestAnimationFrame(() => immersiveView?.editReturned(immersiveReturn.scrollTop));
    toast(r.coverReport ? "已保存，封面待补。" + r.coverReport.reason : "已保存", !!r.coverReport);
    return;
  }
  const ratingInput = el("#fRating");
  const rating = ratingInput.value === "" ? null : ratingInput.valueAsNumber;
  if (a.tmdbSelection?.draft === a.draft) return sourceImport.saveTmdbCreate(a, draft, rating);
  if (a.draft.source?.name && a.draft.source.name !== "manual") {
    draft.originalDraft = originalSourceDraft(a.draft);
  }
  draft.rating = rating;
  if (draft.source?.name === "weread") draft.category = a.category;
  const body = { category: a.category, draft };
  const st = el("#fFirstStatus");
  if (st) body.draft.firstExperience = { status: st.value, content: (el("#fFirstContent") || {}).value || "" };
  const r = await api("/api/works", { method: "POST", body });
  if (!isCurrentAdd(a)) return;
  if (!r.ok) return toast(r.error || "保存失败", true);

  finishAdd(a);
  toast(r.coverReport ? "已入库，封面待补。" + r.coverReport.reason : "已入库", !!r.coverReport);
  openCurrentWork(r.work.id);
}
