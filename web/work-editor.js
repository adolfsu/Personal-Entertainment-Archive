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
  a.tmdbRaw = a.youshuRaw = "";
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
  body.inert = foot.inert = true;
  try {
    return await write();
  } finally {
    a.busy = false;
    if (S.add === a) body.inert = foot.inert = false;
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
  setModalState("#addModal", true);
  renderAdd();
  focusAfterRender(S.add.step === 3 ? "#fTitle" : "#addBody .cat-choice, #addBody input");
}

function openAdd() {
  openWorkDraft();
}

function closeAdd() {
  if (!modalIsOpen("#addModal")) return;
  const a = S.add;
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

function renderAdd() {
  const a = S.add;
  el("#addSteps").innerHTML = `<span class="${a.step === 1 ? "on" : ""}">1 分类</span><span class="${a.step === 2 ? "on" : ""}">2 取信息</span><span class="${a.step === 3 ? "on" : ""}">3 填写</span>`;
  const title = a.mode === "edit" ? "编辑作品" : "添加作品";
  el("#addTitle").textContent = title;
  const body = el("#addBody");
  if (a.step === 1) {
    body.innerHTML = `<div class="cat-grid">${CAT_ORDER.map(k => {
      const c = S.categories.find(x => x.key === k) || {};
      return `<button class="cat-choice" data-cat="${k}"><div class="c-label">${esc(c.label || k)}</div><div class="c-src">${esc((c.sources || []).map(s => S.sourceLabels[s] || s).join(" / "))}</div></button>`;
    }).join("")}</div>
    <div class="tip" style="margin-top:14px">选中分类后，下一步可以按来源搜索，也可以直接粘贴 <b>起点 / 番茄 / 刺猬猫 / 豆瓣图书 / Bangumi / Steam</b> 的作品链接，自动填写。</div>`;
    elAll(".cat-choice", body).forEach(b => b.onclick = () => {
      resetAddDraft(a);
      a.category = b.dataset.cat;
      a.source = S.categories.find(x => x.key === a.category)?.sources[0];
      a.step = 2;
      renderAdd();
    });
    el("#addFoot").innerHTML = `<button class="btn btn-ghost" id="addCancel">取消</button><button class="btn" id="addManual">跳过，手动填写</button>`;
    el("#addCancel").onclick = closeAdd;
    el("#addManual").onclick = () => startManualDraft(a);
  } else if (a.step === 2) {
    const cat = S.categories.find(x => x.key === a.category) || {};
    const sources = cat.sources || ["douban"];
    const novelPlatforms = a.category === "novel" ? EXTERNAL_SEARCH_PLATFORMS.novel : [];
    body.innerHTML = `
      <div class="source-row">${sources.map((s, i) => `<button class="source-tab ${a.source === s ? "active" : ""}" data-src="${s}" aria-pressed="${a.source === s}">${esc(S.sourceLabels[s] || s)}${i === 0 ? " · 主" : ""}</button>`).join("")}</div>
      ${sourceImport.supportsUnifiedBookmarklet(a.category) ? sourceImport.tmdbImportHTML(a) : ""}
      <div class="search-row">
        <input id="addKeyword" value="${esc(a.keyword || "")}" placeholder="输入作品名，例如 诡秘之主 / 进击的巨人 / 艾尔登法环">
        <button class="btn btn-primary" id="addSearch">${ICONS.search} 搜索</button>
      </div>
      ${novelPlatforms.length ? externalSearchHTML() : ""}
      ${a.source === "web" ? `<div class="tip">网文兜底：先用必应定位起点 / 番茄的官方书页，再解析。命中不了就直接粘贴链接。</div>` : ""}
      <div class="link-row">
        <input id="addLink" placeholder="粘贴作品链接或书签 JSON（qidian / fanqienovel / ciweimao / douban / bangumi / steam / TMDB / 优书网）">
        <button class="btn" id="parseLink">解析</button>
      </div>
      <div class="results" id="addResults"></div>`;
    const keywordInput = el("#addKeyword");
    keywordInput.addEventListener("input", () => {
      a.keyword = keywordInput.value;
      cancelAddLookup(a);
    });
    el("#addLink").oninput = () => clearAddPreview(a);
    elAll("[data-src]", body).forEach(b => b.onclick = () => {
      resetAddDraft(a);
      a.source = b.dataset.src;
      renderAdd();
    });
    if (novelPlatforms.length) bindExternalSearch(keywordInput, novelPlatforms);
    el("#addSearch").onclick = doSearch;
    keywordInput.onkeydown = e => { if (e.key === "Enter") doSearch(); };
    el("#parseLink").onclick = doParseLink;
    el("#addLink").onkeydown = e => { if (e.key === "Enter") doParseLink(); };
    if (sourceImport.supportsUnifiedBookmarklet(a.category)) sourceImport.bindTmdbImport(a);
    renderResults();
    el("#addFoot").innerHTML = `<button class="btn btn-ghost" id="addBack">${ICONS.back} 上一步</button><button class="btn" id="addManual">跳过，手动填写</button>`;
    el("#addBack").onclick = () => {
      resetAddDraft(a);
      a.category = a.source = null;
      a.step = 1;
      renderAdd();
    };
    el("#addManual").onclick = () => startManualDraft(a, keywordInput.value.trim());
  } else {
    renderForm();
  }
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
  if (!a.items.length) { box.innerHTML = `<div class="muted-note" style="padding:10px 2px">搜索结果会显示在这里。</div>`; return; }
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
  if (it.draft) { clearAddPreview(a); a.draft = it.draft; a.step = 3; return renderAdd(); }
  toast("正在读取条目详情…");
  const r = await lookupAdd(a, "/api/resolve", { source: it.ref?.source || a.source, ref: it.ref, category: a.category });
  if (!r) return;
  if (!r.ok || !r.draft) return toast(r.error || "读取失败", true);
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
  const gaps = manual ? [] : (EXPECT_FIELDS[cat] || []).filter(k => !infoboxKeys.includes(k));
  const rfSources = (S.categories.find(c => c.key === cat) || {}).sources || [];
  const rfCur = rfSources.includes(a.refSource) ? a.refSource : (rfSources[0] || "");
  const extPlatforms = EXTERNAL_SEARCH_PLATFORMS[cat] || [];
  const coverSrc = sourceImport.draftCoverSrc(d);
  const hasCover = Boolean(coverSrc);
  const isEdit = a.mode === "edit";
  body.innerHTML = `
    ${isEdit ? `<div class="seg edit-tabs" role="tablist" aria-label="编辑分区">
      <button type="button" class="on" role="tab" aria-selected="true" data-edit-tab="basic">基础资料</button>
      <button type="button" role="tab" aria-selected="false" data-edit-tab="visual">视觉与音乐</button>
      <button type="button" role="tab" aria-selected="false" data-edit-tab="refill">重新抓取</button>
    </div>` : ""}
    <div data-edit-panel="visual">
      <div class="cover-preview" style="margin-bottom:16px">
        <div class="cp-box">${hasCover ? `<img id="cpImg" src="${esc(coverSrc)}" onerror="this.style.display='none'">` : `<div class="cover-fallback"><span>${esc(catLabel(cat) || "待选分类")}</span></div>`}</div>
        <div class="cp-info">
          <div>封面来自：${esc((d.source && (d.source.label || d.source.name)) || "手动")}</div>
          <div>${d.coverUrl ? "保存时会下载到本地，断网也能显示" : (d.cover ? "已有本地封面，保存时保留" : "没有封面，卡片会显示分类占位图")}</div>
          <div style="margin-top:6px"><input id="coverUrlInput" class="reason" style="width:100%" placeholder="可粘贴封面图片 URL 替换" value=""></div>
        </div>
      </div>
      ${isEdit ? `<div class="form-grid">
        <div class="form-section-title full"><span>沉浸体验</span><small>背景图与背景音乐只影响沉浸浏览</small></div>
        ${ArchiveV2.backgroundEditor.form(d, 'fImmersiveBackgrounds')}
        ${ArchiveV2.bgmEditor.form(d, 'workBgm')}
      </div>` : ""}
    </div>
    <div data-edit-panel="basic">
      <div class="form-grid">
        <div class="form-section-title full"><span>基本资料</span><small>标题、原名、年份、标签与创作者</small></div>
        ${manual ? `<div class="form-item full"><label for="fCategory">作品分类</label>
          <select id="fCategory" required><option value="">请选择分类</option>${CAT_ORDER.map(key =>
            `<option value="${key}" ${key === cat ? "selected" : ""}>${esc(catLabel(key))}</option>`).join("")}</select></div>` : ""}
        <div class="form-item"><label>标题</label><input id="fTitle" value="${esc(d.title || "")}"></div>
        <div class="form-item"><label>原名 / 原名副标</label><input id="fOriginal" value="${esc(d.originalTitle || "")}"></div>
        <div class="form-item"><label>年份</label><input id="fYear" value="${esc(d.year || "")}"></div>
        <div class="form-item"><label>标签（逗号分隔）</label><input id="fTags" value="${esc((d.tags || []).join("，"))}"></div>
        <div class="form-item full"><label>创作者（角色：名字，句号分隔）</label><input id="fCreators" value="${esc((d.creators || []).map(c => c.role + "：" + c.name).join("；"))}"></div>
        ${!isEdit ? `<div class="form-section-title full"><span>沉浸体验</span><small>背景图与背景音乐只影响沉浸浏览</small></div>
        ${ArchiveV2.backgroundEditor.form(d, 'fImmersiveBackgrounds')}
        ${ArchiveV2.bgmEditor.form(d, 'workBgm')}` : ""}
        <div class="form-section-title full"><span>内容与个人记录</span><small>简介和新建时的初始状态</small></div>
        <div class="form-item full"><label>简介</label><textarea id="fSummary" style="min-height:110px">${esc(d.summary || "")}</textarea></div>
        ${a.mode === "create" ? `
        <div class="form-item"><label for="fRating">初始评分（可留空）</label>
          <input type="number" id="fRating" min="0" max="10" step="0.5" placeholder="0–10">
        </div>
        <div class="form-item"><label>第一条经历状态</label>
          <select id="fFirstStatus">${firstStatusOptions(cat)}</select>
        </div>
        <div class="form-item full"><label>第一条经历内容（可留空）</label><input id="fFirstContent" placeholder="如：开始看了 / 刚买 / 朋友推荐"></div>` : ""}
      </div>
      ${gaps.length ? `<div class="tip">这个分类的常见字段还缺：<div class="gap-list">${gaps.map(g => `<span class="gap-chip">${esc(g)}</span>`).join("")}</div>保存后可点「编辑信息」或用「我的字段」补上，不影响使用。</div>` : ""}
      ${(d.infobox || []).length ? `<div class="tip">已抓到 ${d.infobox.length} 项来源字段，会在沉浸详情的「来源详情」里展示。</div>` : ""}
    </div>
    ${isEdit ? `
    <div data-edit-panel="refill" hidden>
      <div class="refill-box" style="margin-top:0">
        <div class="refill-head">
          <h4>重新获取作品信息</h4>
          <span class="hint">覆盖标题 / 原名 / 年份 / 标签 / 简介 / 来源字段 / 封面；评分、经历、我的字段保留</span>
        </div>
        ${sourceImport.supportsUnifiedBookmarklet(a.category) ? sourceImport.tmdbImportHTML(a) : ""}
        <div class="source-row" id="rfSources">${rfSources.map(s =>
          `<button class="source-tab ${rfCur === s ? "active" : ""}" data-rfsrc="${s}" aria-pressed="${rfCur === s}">${esc(S.sourceLabels[s] || s)}</button>`).join("")}</div>
        <div class="search-row">
          <input id="rfKeyword" value="${esc(d.title || "")}" placeholder="用标题搜索该来源">
          <button class="btn btn-primary" id="rfSearch">${ICONS.search} 搜索</button>
        </div>
        ${extPlatforms.length ? externalSearchHTML() : ""}
        <div class="link-row">
          <input id="rfLink" placeholder="粘贴作品链接或 TMDB / 优书网书签 JSON">
          <button class="btn" id="rfParse">解析</button>
        </div>
        <div class="results" id="rfResults"></div>
      </div>
    </div>` : ""}`;

  if (isEdit) {
    const setEditTab = tab => {
      if (tab !== "refill") cancelAddLookup(a);
      elAll("[data-edit-tab]", body).forEach(btn => {
        const on = btn.dataset.editTab === tab;
        btn.classList.toggle("on", on);
        btn.setAttribute("aria-selected", String(on));
      });
      elAll("[data-edit-panel]", body).forEach(panel => {
        panel.hidden = panel.dataset.editPanel !== tab;
      });
    };
    setEditTab("basic");
    elAll("[data-edit-tab]", body).forEach(btn => btn.onclick = () => setEditTab(btn.dataset.editTab));
  }

  el("#addFoot").innerHTML = a.mode === "edit"
    ? `<button class="btn btn-ghost" id="addCancel">取消</button><button class="btn btn-primary" id="saveWork">保存修改</button>`
    : `<button class="btn btn-ghost" id="addBack2">${ICONS.back} 重新搜索</button><button class="btn btn-primary" id="saveWork">保存入库</button>`;
  const cancelBtn = el("#addCancel"); if (cancelBtn) cancelBtn.onclick = closeAdd;
  const category = el("#fCategory");
  if (category) category.onchange = () => {
    a.category = category.value;
    const status = el("#fFirstStatus");
    status.innerHTML = firstStatusOptions(a.category, status.value);
    const fallback = el(".cover-fallback span", body);
    if (fallback) fallback.textContent = catLabel(a.category) || "待选分类";
  };
  const b2 = el("#addBack2"); if (b2) b2.onclick = () => {
    resetAddDraft(a);
    if (category) a.source = S.categories.find(item => item.key === a.category)?.sources[0];
    a.step = a.category ? 2 : 1;
    renderAdd();
  };
  ArchiveV2.bgmEditor.bind(body, 'workBgm', toast);
  ArchiveV2.backgroundEditor.bind(body, 'fImmersiveBackgrounds', toast, urls => { d.immersiveBackgroundUrls = urls; });
  el("#saveWork").onclick = saveWork;
  if (a.mode === "edit") {
    elAll("[data-rfsrc]", body).forEach(x => x.onclick = () => {
      clearAddPreview(a);
      a.refItems = [];
      renderRefillResults();
      a.refSource = x.dataset.rfsrc;
      elAll("#rfSources .source-tab").forEach(t => t.classList.toggle("active", t === x));
    });
    el("#rfSearch").onclick = doRefillSearch;
    el("#rfParse").onclick = doRefillParse;
    el("#rfKeyword").oninput = () => cancelAddLookup(a);
    el("#rfLink").oninput = () => clearAddPreview(a);
    el("#rfKeyword").onkeydown = ev => { if (ev.key === "Enter") doRefillSearch(); };
    el("#rfLink").onkeydown = ev => { if (ev.key === "Enter") doRefillParse(); };
    if (extPlatforms.length) bindExternalSearch(el("#fTitle"), extPlatforms);
    sourceImport.bindTmdbImport(a);
    renderRefillResults();
  }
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
    box.innerHTML = `<div class="muted-note" style="padding:6px 2px">搜到的条目会列在这里，点一条就把信息填进这份记录。</div>`;
    return;
  }
  box.innerHTML = items.map((it, i) => `
    <div class="result" data-rfi="${i}" tabindex="0" role="button" aria-label="用 ${esc(it.title)} 更新信息">
      <div class="result-cover">${it.cover ? `<img src="${esc(it.cover)}" loading="lazy" decoding="async" onerror="this.style.display='none'">` : ""}</div>
      <div class="result-main">
        <div class="result-title">${esc(it.title)}${it.subtitle ? ` <span style="color:var(--lenso-label-tertiary);font-size:11px">${esc(it.subtitle)}</span>` : ""}</div>
        <div class="result-meta">${esc([it.meta, it.year].filter(Boolean).join(" · "))}${it.coverMissing ? " · 该来源无封面" : ""}</div>
      </div>
      <span class="refill-tag">用这条更新</span>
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

async function applyRefill(a, draft) {
  if (!isCurrentAdd(a) || a.mode !== "edit" || !a.editId) return;
  const r = await submitAdd(a, () => api(`/api/works/${a.editId}/refill`, { method: "POST", body: { draft } }));
  if (!r || !isCurrentAdd(a)) return;
  if (!r.ok) return toast(r.error || "更新失败", true);

  a.draft = JSON.parse(JSON.stringify(r.work));
  clearAddPreview(a);
  a.youshuApplied = null;
  a.refItems = [];
  renderAdd();
  toast(`信息已更新；保留评分 ${r.kept.rating == null ? "未评" : fmtScore(r.kept.rating)}、经历 ${r.kept.experiences} 条`);
}

async function saveWork() {
  const a = S.add;
  if (a.busy || !isCurrentAdd(a)) return;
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

async function saveWorkForm(a) {
  let bgm, backgrounds;
  try {
    backgrounds = ArchiveV2.backgroundEditor.read(el('#addBody'), 'fImmersiveBackgrounds');
    bgm = await ArchiveV2.bgmEditor.read(el('#addBody'), 'workBgm');
  } catch (error) {
    if (isCurrentAdd(a)) toast(error.message, true);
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
    if (coverInput && coverInput.value.trim()) payload.cover = coverInput.value.trim();
    if (a.youshuApplied) {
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
    closeAdd();
    if (immersiveReturn) requestAnimationFrame(() => immersiveView?.editReturned(immersiveReturn.scrollTop));
    toast("已保存");
    return;
  }
  const ratingInput = el("#fRating");
  const rating = ratingInput.value === "" ? null : ratingInput.valueAsNumber;
  if (a.tmdbSelection?.draft === a.draft) return sourceImport.saveTmdbCreate(a, draft, rating);
  draft.rating = rating;
  const body = { category: a.category, draft };
  const st = el("#fFirstStatus");
  if (st) body.draft.firstExperience = { status: st.value, content: (el("#fFirstContent") || {}).value || "" };
  const r = await api("/api/works", { method: "POST", body });
  if (!isCurrentAdd(a)) return;
  if (!r.ok) return toast(r.error || "保存失败", true);

  closeAdd(); toast("已入库");
  openCurrentWork(r.work.id);
}
