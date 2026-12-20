/* 顶栏搜索的结果、键盘焦点与异步请求在一次绑定内共享。 */
function bindSearch() {
  let searchDropIndex = -1;
  const extSearch = {
    active: false,
    loading: false,
    keyword: "",
    items: [],
    errors: [],
    stats: null,
    catFilter: "all",
    showErrors: false,
    reqSeq: 0,
    controller: null,
    resolving: false,
  };
  const normTitleKey = s => String(s || "").trim().toLowerCase().replace(/[\s·:：\-—()（）\[\]【】!！?？'"“”‘’]/g, "");
  // 与资料绑定使用同一身份边界。不同站或不同类型的数字 ID 不通用。
  const defaultKinds = {bangumi:"subject", steam:"game", douban_game:"game", cinemeta:"title", weread:"book",
    qidian:"book", fanqie:"book", ciweimao:"book", youshu:"book", bilibili:"season", anilist:"anime", hongguo:"series"};
  const identity = (ref, category, source) => {
    if (!ref || ref.active === false) return null;
    const provider = ref.provider || ref.name || ref.source || source;
    let id = String(ref.id ?? ref.book?.bookId ?? "").trim();
    let kind = ref.kind || ref.type;
    if (provider === "tmdb") {
      if (!kind || !id) {
        const match = /^https:\/\/(?:www\.)?themoviedb\.org\/(movie|tv)\/(\d+)(?:[/?#-]|$)/.exec(ref.url || "");
        if (!match) return null;
        [,kind,id] = match;
      }
      if (!["movie", "tv"].includes(kind)) return null;
      id = id.replace(/^0+/, "");
    }
    if (!provider || !id || id === "0") return null;
    if (provider === "douban") {
      const host = /^https?:\/\/(book|movie)\.douban\.com\//i.exec(ref.url || "");
      kind = host?.[1]?.toLowerCase() || kind || (["book", "manga", "novel"].includes(category) ? "book" : "movie");
    }
    if (Object.hasOwn(defaultKinds, provider)) kind = defaultKinds[provider];
    else if (provider !== "douban" && provider !== "tmdb") return null;
    const format = provider === "cinemeta" ? /^tt\d{5,12}$/ : provider === "weread" ? /^[\w-]{1,64}$/ : /^[1-9]\d{0,24}$/;
    return format.test(id) ? JSON.stringify([provider, kind, id]) : null;
  };
  const itemKey = item => identity(item.ref || item.draft?.source, item.category, item.source);
  // 聚合路由只是用来合并请求。没有分类依据的微信读书结果不能直接按路由入库。
  const resultLabel = key => key === "reading" ? "书籍·待确认" : catLabel(key);
  const uniqueResults = items => {
    const seen = new Set();
    const rows = [];
    for (const item of items) {
      if (item.source !== "weread" && item.aggregateCategory && item.aggregateCategory !== item.category) continue;
      const key = itemKey(item);
      if (key && seen.has(key)) continue;
      if (key) seen.add(key);
      if (item.source === "weread") {
        const suggested = !item.categoryNeedsChoice && ["book", "novel"].includes(item.aggregateCategory);
        rows.push({...item, category:suggested ? item.aggregateCategory : "reading"});
      } else rows.push(item);
    }
    return rows;
  };
  const libraryMatches = () => {
    const bindings = new Map(), titles = new Map();
    for (const work of S.works) {
      const refs = work.provenance?.v === 1 ? Object.values(work.provenance.refs || {}) : [];
      for (const ref of [work.source, ...refs]) {
        const key = identity(ref, work.category);
        if (key) bindings.set(key, work);
      }
      for (const title of [work.title, work.originalTitle, ...(work.aliases || [])]) {
        const key = normTitleKey(title);
        if (key) titles.set(work.category + ":" + key, work);
      }
    }
    return item => {
      const existing = bindings.get(itemKey(item));
      if (existing) return {work:existing, confirmed:true};
      const sameTitle = [item.title, item.subtitle].map(t => titles.get(item.category + ":" + normTitleKey(t))).find(Boolean);
      return sameTitle && {work:sameTitle, confirmed:false};
    };
  };
  const stopExternalSearch = () => {
    extSearch.controller?.abort();
    extSearch.controller = null;
    extSearch.reqSeq++;
    extSearch.loading = false;
    extSearch.resolving = false;
    extSearch.active = false;
    el("#searchExternalBtn")?.removeAttribute("aria-busy");
  };
  const closeSearchDropdown = () => {
    const drop = el("#searchDropdown");
    stopExternalSearch();
    searchDropIndex = -1;
    if (!drop) return;
    drop.hidden = true;
    drop.classList.remove("is-external");
    drop.innerHTML = "";
  };
  const renderExternalDropdown = () => {
    const drop = el("#searchDropdown");
    if (!drop || !extSearch.active) return;
    searchDropIndex = -1;
    drop.classList.add("is-external");
    if (extSearch.loading && !extSearch.items.length) {
      drop.innerHTML = `
        <div class="ext-head">
          <div class="ext-head-title"><b>正在搜索全部外部数据源…</b><small>「${esc(extSearch.keyword)}」· 动漫 / 漫画 / 游戏 / 网文 / 出版书 / 影视剧 / 短剧</small></div>
          <button type="button" class="ext-close-btn" data-ext-close="1">收起</button>
        </div>
        <div class="search-drop-empty">正在并发请求 Bangumi、Steam、豆瓣、微信读书、Cinemeta 等数据源，请稍候…</div>`;
      drop.hidden = false;
      return;
    }
    const match = libraryMatches();
    // 详情在途时后续批次会更新 items；点击只能使用实际展示的那一批。
    extSearch.renderedItems = extSearch.items;
    const counts = new Map();
    for (const it of extSearch.items) counts.set(it.category, (counts.get(it.category) || 0) + 1);
    const knownCats = new Set(CAT_ORDER);
    const extraCats = [...counts.keys()].filter(k => !knownCats.has(k));
    const chips = [
      { key: "all", label: `全部 (${extSearch.items.length})`, count: extSearch.items.length },
      ...[...CAT_ORDER, ...extraCats].map(k => {
        const count = counts.get(k) || 0;
        return { key: k, label: `${resultLabel(k)} (${count})`, count };
      }),
    ];
    const filtered = extSearch.catFilter === "all"
      ? extSearch.items
      : extSearch.items.filter(it => it.category === extSearch.catFilter);

    const errSummary = extSearch.errors.length
      ? `<button type="button" class="ext-err-toggle" data-ext-toggle-err="1">${extSearch.errors.length} 个数据源未返回 ${extSearch.showErrors ? "▴" : "▾"}</button>`
      : "";
    const errPanel = extSearch.showErrors && extSearch.errors.length
      ? `<div class="ext-err-box">${extSearch.errors.map(er => `<div><b>${esc(er.categoryLabel)} · ${esc(er.sourceLabel)}</b>：${esc(er.error)}</div>`).join("")}</div>`
      : "";
    const catErrors = extSearch.catFilter === "all"
      ? []
      : extSearch.errors.filter(er => er.category === extSearch.catFilter);

    const bodyHTML = !filtered.length && extSearch.loading
      ? `<div class="search-drop-empty">正在等待更多来源返回结果…</div>`
      : filtered.length
      ? `<div class="ext-list">${filtered.map(it => {
          const origIdx = extSearch.items.indexOf(it);
          const existing = match(it);
          const cLabel = resultLabel(it.category);
          const sLabel = it.sourceLabel || S.sourceLabels[it.source] || it.source;
          return `<div class="ext-item" data-ext-idx="${origIdx}">
            <div class="ext-thumb">${it.cover ? `<img src="${esc(it.cover)}" loading="lazy" decoding="async" alt="" onerror="this.style.display='none'">` : `<span>${esc(cLabel)}</span>`}</div>
            <div class="ext-copy">
              <div class="ext-badges">
                <span class="ext-cat-badge" data-cat="${esc(it.category)}">${esc(cLabel)}</span>
                <span class="ext-src-badge">${esc(sLabel)}</span>
                ${it.source === "tmdb" ? `<span class="ext-year">${it.ref?.kind === "tv" ? "剧集" : "电影"}</span>` : ""}
                ${it.year ? `<span class="ext-year">${esc(it.year)}</span>` : ""}
              </div>
              <div class="ext-title"><b>${esc(it.title)}</b>${it.subtitle ? `<small>${esc(it.subtitle)}</small>` : ""}</div>
              <div class="ext-meta">${esc(it.meta || "")}${it.coverMissing ? " · 该来源无封面" : ""}</div>
            </div>
            <div class="ext-actions">
              ${it.category === "reading" && !existing?.confirmed
                ? `<button type="button" class="btn btn-primary btn-xs" data-ext-add="${origIdx}" data-ext-reading="book">按出版书添加</button>
                   <button type="button" class="btn btn-xs" data-ext-add="${origIdx}" data-ext-reading="novel">按网文添加</button>`
                : existing
                ? `<button type="button" class="btn btn-xs" data-ext-open="${esc(existing.work.id)}">${existing.confirmed ? "已在库中" : "同名候选"} · 查看</button>
                   ${existing.confirmed && it.source !== "tmdb" ? "" : `<button type="button" class="btn btn-xs btn-ghost" data-ext-add="${origIdx}">${it.source === "tmdb" ? "预览资料" : "仍要添加"}</button>`}`
                : `<button type="button" class="btn btn-primary btn-xs" data-ext-add="${origIdx}">一键添加</button>`}
            </div>
          </div>`;
        }).join("")}</div>`
      : `<div class="search-drop-empty">${extSearch.catFilter === "all"
          ? `未在外部数据源中找到「${esc(extSearch.keyword)}」的匹配作品；可展开右上角数据源状态或点击右上「添加作品」粘贴链接导入。`
          : `「${esc(resultLabel(extSearch.catFilter))}」分类暂未搜到「${esc(extSearch.keyword)}」的匹配结果；可尝试英文/原名关键词或点击右上「添加作品」粘贴链接导入。`
        }${catErrors.length ? `<div class="ext-empty-errors">${catErrors.map(er => `<div>${esc(er.sourceLabel)}：${esc(er.error)}</div>`).join("")}</div>` : ""}</div>`;

    drop.innerHTML = `
      <div class="ext-head">
        <div class="ext-head-title"><b>外部搜全站「${esc(extSearch.keyword)}」</b><small>${extSearch.items.length} 条 · ${extSearch.loading ? `还有 ${extSearch.stats.pending} 项查询进行中…` : "已按分类与来源标注"}</small></div>
        <div class="ext-head-tools">${errSummary}<button type="button" class="ext-close-btn" data-ext-close="1">收起</button></div>
      </div>
      ${errPanel}
      <div class="ext-cat-chips" role="tablist" aria-label="按分类筛选外部搜索结果">
        ${chips.map(c => `<button type="button" class="ext-cat-chip${extSearch.catFilter === c.key ? " is-on" : ""}${c.key !== "all" && !c.count ? " is-zero" : ""}" data-ext-cat="${esc(c.key)}" aria-selected="${extSearch.catFilter === c.key}">${esc(c.label)}</button>`).join("")}
      </div>
      ${bodyHTML}`;
    drop.hidden = false;
  };
  const runExternalSearch = async (rawKw) => {
    const kw = (rawKw != null ? String(rawKw) : (el("#searchInput")?.value || "")).trim();
    if (!kw) {
      toast("请先输入要搜索的作品名称", true);
      el("#searchInput")?.focus();
      return;
    }
    if (extSearch.loading && extSearch.keyword === kw) return;
    stopExternalSearch();
    const controller = new AbortController();
    extSearch.controller = controller;
    extSearch.active = true;
    extSearch.loading = true;
    extSearch.keyword = kw;
    extSearch.items = [];
    extSearch.errors = [];
    extSearch.stats = null;
    extSearch.catFilter = "all";
    extSearch.showErrors = false;
    renderExternalDropdown();
    const extBtn = el("#searchExternalBtn");
    if (extBtn) extBtn.setAttribute("aria-busy", "true");
    const update = result => {
      if (controller.signal.aborted) return;
      extSearch.items = uniqueResults(result.items || []);
      extSearch.errors = result.errors || [];
      extSearch.stats = result.stats || null;
      if (!extSearch.resolving) renderExternalDropdown();
    };
    const r = await api("/api/search/all", {
      method: "POST", body: { keyword: kw }, signal: controller.signal, onResults: update,
    });
    if (controller.signal.aborted) return;
    if (extBtn) extBtn.removeAttribute("aria-busy");
    extSearch.loading = false;
    if (!r.ok) {
      extSearch.errors.push({ categoryLabel: "外部搜索", sourceLabel: "请求失败", error: r.error || "请稍后重试" });
      extSearch.showErrors = true;
      if (!extSearch.resolving) renderExternalDropdown();
      return;
    }
    update(r);
  };
  const addFromExternalSearch = async (it, btn) => {
    if (!it || extSearch.resolving) return;
    const request = ++extSearch.reqSeq;
    let draft = it.draft;
    if (!draft) {
      extSearch.resolving = true;
      const prevText = btn ? btn.textContent : "";
      if (btn) { btn.disabled = true; btn.textContent = "读取中…"; }
      const r = await api("/api/resolve", {
        method: "POST",
        signal: extSearch.controller.signal,
        body: { source: (it.ref || {}).source || it.source, ref: it.ref, category: it.category },
      });
      if (btn) { btn.disabled = false; btn.textContent = prevText || "一键添加"; }
      if (!extSearch.active || request !== extSearch.reqSeq) return;
      extSearch.resolving = false;
      if (modalIsOpen("#addModal")) return;
      if (!r.ok || !r.draft) {
        renderExternalDropdown();
        return toast(r.error || "读取条目详情失败", true);
      }
      draft = r.draft;
    }
    closeSearchDropdown();
    if (it.source === "tmdb" || draft.source?.name === "tmdb") {
      if (!draft.apiPreviewId || !itemKey(it) || itemKey(it) !== identity(draft.source, "movie")) {
        return toast("TMDB 条目身份不一致，请重新搜索", true);
      }
      return openTmdbApiDraft(draft);
    }
    openWorkDraft({
      step: 3,
      category: it.category,
      source: (draft.source || {}).name || it.source,
      keyword: it.title || extSearch.keyword,
      items: [it],
      draft: JSON.parse(JSON.stringify(draft)),
    });
  };
  const searchDropItems = () => [...(el("#searchDropdown")?.querySelectorAll(".search-drop-item,.search-drop-all") || [])];
  const syncSearchDropActive = (nextIndex) => {
    const items = searchDropItems();
    if (!items.length) { searchDropIndex = -1; return; }
    searchDropIndex = ((nextIndex % items.length) + items.length) % items.length;
    items.forEach((item, idx) => {
      const active = idx === searchDropIndex;
      item.classList.toggle("is-active", active);
      item.setAttribute("aria-selected", active ? "true" : "false");
      if (active) item.scrollIntoView?.({ block: "nearest" });
    });
  };
  const syncSearchScopeUI = () => {
    const isFull = S.filters.searchScope === "full";
    const scopeBtn = el("#searchScopeBtn");
    if (scopeBtn) {
      scopeBtn.setAttribute("aria-pressed", String(isFull));
      scopeBtn.textContent = isFull ? "全文" : "仅标题";
    }
    const input = el("#searchInput");
    if (input) {
      input.placeholder = isFull ? "搜标题、创作者、系列、经历等…（按 / 聚焦）" : "搜标题、原名、别名…（按 / 聚焦）";
      input.title = "按 / 聚焦，用空格分隔多个关键词，匹配全部关键词";
    }
  };
  const renderSearchDropdown = () => {
    if (extSearch.active) { renderExternalDropdown(); return; }
    const drop = el("#searchDropdown");
    if (!drop) return;
    drop.classList.remove("is-external");
    searchDropIndex = -1;
    const rawQ = (S.filters.q || "").trim();
    if (!rawQ || S.view === "archive") { drop.hidden = true; drop.innerHTML = ""; return; }
    const isFull = S.filters.searchScope === "full";
    const matchedWorks = matchingWorks(rawQ, S.filters.searchScope);
    const matchedSeries = localSearch.matchingSeries(S.series, rawQ, S.filters.searchScope);
    const items = [
      ...matchedSeries.slice(0, 3).map(s => {
        const cover = s.coverUrl || (s.members || []).find(m => m.coverUrl)?.coverUrl || "";
        const cnt = s.memberCount != null ? s.memberCount : (s.members || []).length;
        return { type: "series", id: s.id, title: s.name, meta: `系列 · ${cnt} 部`, cover, badge: "系列" };
      }),
      ...matchedWorks.slice(0, 6).map(w => ({ type: "work", id: w.id, title: w.title, meta: `${catLabel(w.category)} · ${statusLabel(w)}`, cover: w.coverUrl || "", badge: w.rating != null ? `${w.rating}` : "" })),
    ];
    const extActionBtn = `<button type="button" class="search-drop-all search-drop-ext" role="option" aria-selected="false" data-drop-ext="1">在全部外部数据源中搜索「${esc(rawQ)}」 ↗</button>`;
    if (!items.length) {
      drop.innerHTML = `<div class="search-drop-empty">没有找到${isFull ? "" : "标题"}匹配「${esc(rawQ)}」的作品或系列</div>`
        + (!isFull ? `<button type="button" class="search-drop-all" data-drop-full="1">改用全文搜索「${esc(rawQ)}」 ↗</button>` : "")
        + extActionBtn;
      drop.hidden = false;
      return;
    }
    drop.innerHTML = items.map(item => `
      <button type="button" class="search-drop-item" role="option" aria-selected="false" data-drop-type="${item.type}" data-drop-id="${esc(item.id)}">
        <span class="search-drop-thumb">${item.cover ? `<img src="${esc(item.cover)}" loading="lazy" decoding="async" alt="">` : esc(item.type === "series" ? "系列" : "藏")}</span>
        <span class="search-drop-copy"><b>${esc(item.title)}</b><small>${esc(item.meta)}</small></span>
        ${item.badge ? `<span class="search-drop-badge">${esc(item.badge)}</span>` : ""}
      </button>`).join("")
      + `<button type="button" class="search-drop-all" role="option" aria-selected="false" data-drop-all="1">在作品库查看全部 ${matchedWorks.length} 部作品 ↗</button>`
      + extActionBtn;
    drop.hidden = false;
  };
  el("#searchScopeBtn")?.addEventListener("click", () => {
    stopExternalSearch();
    S.filters.searchScope = S.filters.searchScope === "full" ? "title" : "full";
    syncSearchScopeUI();
    if (S.view === "archive") renderWall();
    renderSearchDropdown();
    el("#searchInput")?.focus();
  });
  el("#searchExternalBtn")?.addEventListener("click", () => {
    runExternalSearch();
  });
  syncSearchScopeUI();
  el("#searchInput").oninput = (e) => {
    stopExternalSearch();
    S.filters.q = e.target.value;
    if (S.view === "archive") renderWall();
    renderSearchDropdown();
  };
  el("#searchInput").onkeydown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const drop = el("#searchDropdown");
    const dropVisible = drop && !drop.hidden;
    if (dropVisible && !extSearch.active && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      const items = searchDropItems();
      if (!items.length) return;
      e.preventDefault();
      if (e.key === "ArrowDown") syncSearchDropActive(searchDropIndex < 0 ? 0 : searchDropIndex + 1);
      else syncSearchDropActive(searchDropIndex < 0 ? items.length - 1 : searchDropIndex - 1);
      return;
    }
    if (e.key === "Enter") {
      if (dropVisible && !extSearch.active && searchDropIndex >= 0) {
        const activeItem = searchDropItems()[searchDropIndex];
        if (activeItem) { e.preventDefault(); activeItem.click(); return; }
      }
      if (S.view !== "archive" && (S.filters.q || "").trim()) {
        e.preventDefault();
        setAppView("archive");
      }
    } else if (e.key === "Escape") {
      if (dropVisible) { closeSearchDropdown(); e.stopPropagation(); }
    }
  };
  el("#searchDropdown")?.addEventListener("click", e => {
    e.stopPropagation?.();
    if (e.target.closest("[data-ext-close]")) { closeSearchDropdown(); return; }
    if (e.target.closest("[data-ext-toggle-err]")) {
      extSearch.showErrors = !extSearch.showErrors;
      renderExternalDropdown();
      return;
    }
    const catBtn = e.target.closest("[data-ext-cat]");
    if (catBtn) {
      extSearch.catFilter = catBtn.dataset.extCat || "all";
      renderExternalDropdown();
      const drop = el("#searchDropdown");
      if (drop) drop.scrollTop = 0;
      return;
    }
    const openBtn = e.target.closest("[data-ext-open]");
    if (openBtn) {
      const wid = openBtn.dataset.extOpen;
      closeSearchDropdown();
      openCurrentWork(wid);
      return;
    }
    const addBtn = e.target.closest("[data-ext-add]");
    if (addBtn) {
      const it = extSearch.renderedItems[Number(addBtn.dataset.extAdd)];
      if (it?.category === "reading") {
        const category = addBtn.dataset.extReading;
        if (category === "book" || category === "novel") addFromExternalSearch({...it, category}, addBtn);
      } else addFromExternalSearch(it, addBtn);
      return;
    }
    const extTrigger = e.target.closest("[data-drop-ext]");
    if (extTrigger) {
      runExternalSearch(S.filters.q);
      return;
    }
    const fullBtn = e.target.closest("[data-drop-full]");
    if (fullBtn) {
      S.filters.searchScope = "full";
      syncSearchScopeUI();
      if (S.view === "archive") renderWall();
      renderSearchDropdown();
      return;
    }
    const allBtn = e.target.closest("[data-drop-all]");
    if (allBtn) { closeSearchDropdown(); setAppView("archive"); return; }
    const item = e.target.closest("[data-drop-type]");
    if (!item) return;
    closeSearchDropdown();
    if (item.dataset.dropType === "series") openCurrentSeries(item.dataset.dropId);
    else openCurrentWork(item.dataset.dropId);
  });
  document.addEventListener("click", e => {
    const drop = el("#searchDropdown");
    if (!drop || drop.hidden) return;
    const path = typeof e.composedPath === "function" ? e.composedPath() : [];
    const inSearch = Boolean(e.target?.closest?.(".search")) || path.some(node => node === drop || node?.classList?.contains?.("search"));
    if (!inSearch) closeSearchDropdown();
  });

  return function refreshLocalSearch(sourcesChanged = false) {
    if (sourcesChanged && extSearch.active) closeSearchDropdown();
    if (!extSearch.active && !el("#searchDropdown")?.hidden) renderSearchDropdown();
  };
}
