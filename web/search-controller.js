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
  const findExistingWorkForExternal = (it) => {
    if (!it) return null;
    const extUrl = String(it.draft?.source?.url || it.ref?.url || "").trim();
    const extId = it.ref?.id != null ? String(it.ref.id) : "";
    const candidates = [it.title, it.subtitle].map(normTitleKey).filter(Boolean);
    return S.works.find(w => {
      if (w.category !== it.category) return false;
      const wUrl = String(w.source?.url || "").trim();
      if (extUrl && wUrl && wUrl === extUrl) return true;
      if (extId && w.source?.name === it.source && w.source?.id != null && String(w.source.id) === extId) return true;
      const wTitles = [w.title, w.originalTitle, ...(w.aliases || [])].map(normTitleKey).filter(Boolean);
      return candidates.some(t => wTitles.includes(t));
    }) || null;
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
    const counts = new Map();
    for (const it of extSearch.items) counts.set(it.category, (counts.get(it.category) || 0) + 1);
    const knownCats = new Set(CAT_ORDER);
    const extraCats = [...counts.keys()].filter(k => !knownCats.has(k));
    const chips = [
      { key: "all", label: `全部 (${extSearch.items.length})`, count: extSearch.items.length },
      ...[...CAT_ORDER, ...extraCats].map(k => {
        const count = counts.get(k) || 0;
        return { key: k, label: `${catLabel(k)} (${count})`, count };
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
          const existing = findExistingWorkForExternal(it);
          const cLabel = it.categoryLabel || catLabel(it.category);
          const sLabel = it.sourceLabel || S.sourceLabels[it.source] || it.source;
          return `<div class="ext-item" data-ext-idx="${origIdx}">
            <div class="ext-thumb">${it.cover ? `<img src="${esc(it.cover)}" loading="lazy" decoding="async" alt="" onerror="this.style.display='none'">` : `<span>${esc(cLabel)}</span>`}</div>
            <div class="ext-copy">
              <div class="ext-badges">
                <span class="ext-cat-badge" data-cat="${esc(it.category)}">${esc(cLabel)}</span>
                <span class="ext-src-badge">${esc(sLabel)}</span>
                ${it.year ? `<span class="ext-year">${esc(it.year)}</span>` : ""}
              </div>
              <div class="ext-title"><b>${esc(it.title)}</b>${it.subtitle ? `<small>${esc(it.subtitle)}</small>` : ""}</div>
              <div class="ext-meta">${esc(it.meta || "")}${it.coverMissing ? " · 该来源无封面" : ""}</div>
            </div>
            <div class="ext-actions">
              ${existing
                ? `<button type="button" class="btn btn-xs" data-ext-open="${esc(existing.id)}">已在库中 · 查看</button>
                   <button type="button" class="btn btn-xs btn-ghost" data-ext-add="${origIdx}">仍要添加</button>`
                : `<button type="button" class="btn btn-primary btn-xs" data-ext-add="${origIdx}">一键添加</button>`}
            </div>
          </div>`;
        }).join("")}</div>`
      : `<div class="search-drop-empty">${extSearch.catFilter === "all"
          ? `未在外部数据源中找到「${esc(extSearch.keyword)}」的匹配作品；可展开右上角数据源状态或点击右上「添加作品」粘贴链接导入。`
          : `「${esc(catLabel(extSearch.catFilter))}」分类暂未搜到「${esc(extSearch.keyword)}」的匹配结果；可尝试英文/原名关键词或点击右上「添加作品」粘贴链接导入。`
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
      extSearch.items = result.items || [];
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
    if (input) input.placeholder = isFull ? "搜标题、创作者、系列、经历等…（按 / 聚焦）" : "搜标题、原名、别名…（按 / 聚焦）";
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
      const it = extSearch.items[Number(addBtn.dataset.extAdd)];
      addFromExternalSearch(it, addBtn);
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

  return function refreshLocalSearch() {
    if (!extSearch.active && !el("#searchDropdown")?.hidden) renderSearchDropdown();
  };
}
