/* 书签资料预览、补录和已有条目合并。异步操作复用录入窗口的查询标识和提交锁。 */
(() => {
  function tmdbKindLabel(draft) {
    if (draft.source?.type === "season") return "分季";
    return ((draft.source || {}).type === "tv") ? "电视剧" : "电影";
  }
  function tmdbInfoValue(draft, keys) {
    const info = draft.infobox || [];
    const lower = keys.map(k => k.toLowerCase());
    const hit = info.find(i => lower.includes(String(i.key || "").toLowerCase()));
    return hit ? hit.value : "";
  }
  function tmdbCreatorNames(draft, roles) {
    const list = draft.creators || [];
    return list.filter(c => roles.some(r => String(c.role || "").includes(r)))
      .map(c => c.name).filter(Boolean).join("、");
  }
  function supportsUnifiedBookmarklet(category) {
    return category === "movie" || category === "novel";
  }

  const gameTemplate = ["标题", "原名", "豆瓣游戏ID", "平台", "游戏类型", "版本", "开发商", "发行商", "发售日", "豆瓣评分（10分制）", "评分人数", "简介"]
    .map(label => label + "：").join("\n");

  function gamePasteHTML(a) {
    if (a.category !== "game") return "";
    return `<details class="game-paste work-options" id="gamePaste"><summary tabindex="0">豆瓣游戏 · 离线粘贴</summary>
      <p class="muted-note">只填公开资料，一行一项，标题必填。仅在已核实条目时填写 ID。不会联网搜索，也不会把豆瓣评分当成个人评分。</p>
      <label for="gameRaw">游戏资料</label>
      <textarea id="gameRaw" rows="8" spellcheck="false">${esc(a.gameRaw ?? gameTemplate)}</textarea>
      <button class="btn btn-sm" type="button" id="gamePreview">预览资料</button>
      <span id="gameError" role="alert"></span></details>`;
  }

  function bindGamePaste(a) {
    if (a.category !== "game") return;
    const raw = el("#gameRaw"), btn = el("#gamePreview"), error = el("#gameError");
    if (!raw || !btn) return;
    raw.oninput = () => { a.gameRaw = raw.value; clearAddPreview(a); error.textContent = ""; };
    btn.onclick = async () => {
      a.gameRaw = raw.value;
      error.textContent = "";
      const r = await lookupAdd(a, "/api/sources/douban-game/preview", {raw:a.gameRaw}, btn, "预览中…");
      if (!r) return;
      if (!r.ok || !r.draft) { error.textContent = r.error || "请核对游戏资料"; return; }
      if (a.mode === "edit") return applyRefill(a, r.draft);
      a.draft = r.draft;
      a.step = 3;
      renderAdd();
    };
  }

  function gameFactsHTML(draft) {
    if (draft.source?.name !== "douban_game") return "";
    const votes = draft.ratingMeta?.total;
    const rating = draft.ratingRef == null ? "" : `<p>豆瓣评分：${esc(draft.ratingRef)} / 10${votes == null ? "" : `（${esc(votes)} 人）`}</p>`;
    return `<div class="tip" id="gameFacts"><b>豆瓣游戏 · 离线资料</b> · ${draft.source.id ? `ID ${esc(draft.source.id)}` : "未绑定条目"}
      ${rating}${(draft.infobox || []).map(item => `<div>${esc(item.key)}：${esc(item.value)}</div>`).join("")}</div>`;
  }

  function tmdbImportHTML(a) {
    if (!a || !supportsUnifiedBookmarklet(a.category)) return "";
    const isMovie = a.category === "movie";
    return `
      <div class="tmdb-import" id="tmdbImportBox">
        <div class="refill-head">
          <h4>统一资料书签</h4>
          <span class="hint">在 ${isMovie ? "TMDB" : "优书网"} 详情页用书签复制 JSON，粘贴到上方输入框后点「解析」。</span>
        </div>
        <div class="tmdb-bookmark-note">
          <div class="tmdb-bookmark-title"><b>书签：导入个人娱乐档案</b><span>一个书签同时支持 TMDB 与优书网详情页。</span></div>
          <div class="tmdb-bookmark-actions">
            <button class="btn btn-sm" id="tmdbCopyBookmarklet">复制统一书签</button>
            ${isMovie ? `<a class="btn btn-ghost btn-sm tmdb-search-link is-disabled" id="tmdbSearchLink" target="_blank" rel="noopener noreferrer" aria-disabled="true">前往 TMDB 搜索</a>
            <span class="tmdb-search-hint" id="tmdbSearchHint">当前没有标题，请先在搜索框输入作品标题</span>` : `<a class="btn btn-ghost btn-sm tmdb-search-link is-disabled" id="youshuSearchLink" target="_blank" rel="noopener noreferrer" aria-disabled="true">前往优书网搜索</a>
            <span class="tmdb-search-hint" id="youshuSearchHint">当前没有标题，请先在搜索框输入作品标题</span>`}
          </div>
          <div class="tmdb-bookmark-help">Chrome / Edge：右键书签栏 → 添加网页；名称填「导入个人娱乐档案」，网址粘贴刚复制的脚本。之后在 TMDB 或优书网详情页点击该书签，回到这里把复制到的 JSON 粘进输入框。</div>
        </div>
      </div>`;
  }

  function tmdbSearchUrl(keyword) {
    return "https://www.themoviedb.org/search?query=" + encodeURIComponent(keyword);
  }

  function youshuSearchUrl(keyword) {
    return "https://www.youshu.me/modules/article/search.php?searchtype=all&searchkey=" + encodeURIComponent(keyword);
  }

  function currentTmdbTitle(a) {
    const fTitle = el("#fTitle");
    const fValue = fTitle ? (fTitle.value || "").trim() : "";
    if (fValue) return fValue;
    const rfKeyword = el("#rfKeyword");
    const rfValue = rfKeyword ? (rfKeyword.value || "").trim() : "";
    if (rfValue) return rfValue;
    const addKeyword = el("#addKeyword");
    const addValue = addKeyword ? (addKeyword.value || "").trim() : "";
    if (addValue) return addValue;
    if (a && a.draft && (a.draft.title || "").trim()) return a.draft.title.trim();
    if (a && a.tmdbPreview && a.tmdbPreview.draft && (a.tmdbPreview.draft.title || "").trim()) {
      return a.tmdbPreview.draft.title.trim();
    }
    return "";
  }

  function syncTmdbSearchLink(a) {
    const link = el("#tmdbSearchLink");
    const hint = el("#tmdbSearchHint");
    if (!link || !hint) return;
    const keyword = currentTmdbTitle(a);
    if (keyword) {
      link.href = tmdbSearchUrl(keyword);
      link.removeAttribute("aria-disabled");
      link.classList.remove("is-disabled");
      hint.textContent = "使用当前标题搜索 TMDB，在新标签页打开";
    } else {
      link.removeAttribute("href");
      link.setAttribute("aria-disabled", "true");
      link.classList.add("is-disabled");
      hint.textContent = "当前没有标题，请先在搜索框输入作品标题";
    }
  }

  function syncYoushuSearchLink(a) {
    const link = el("#youshuSearchLink");
    const hint = el("#youshuSearchHint");
    if (!link || !hint) return;
    const keyword = currentTmdbTitle(a);
    if (keyword) {
      link.href = youshuSearchUrl(keyword);
      link.removeAttribute("aria-disabled");
      link.classList.remove("is-disabled");
      hint.textContent = "使用当前标题搜索优书网，在新标签页打开";
    } else {
      link.removeAttribute("href");
      link.setAttribute("aria-disabled", "true");
      link.classList.add("is-disabled");
      hint.textContent = "当前没有标题，请先在搜索框输入作品标题";
    }
  }

  async function copyPlainText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch (e) {}
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;left:0;top:0;width:1px;height:1px;opacity:0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) {}
    document.body.removeChild(area);
    if (!ok) throw new Error("浏览器拒绝复制");
  }

  async function copyImportBookmarklet() {
    const btn = el("#tmdbCopyBookmarklet");
    if (btn) { btn.disabled = true; btn.textContent = "读取中…"; }
    try {
      const res = await fetch("/static/import-bookmarklet.js", { cache: "no-store" });
      if (!res.ok) throw new Error("读取统一书签脚本失败");
      const code = (await res.text()).trim();
      if (!code) throw new Error("统一书签脚本为空");
      await copyPlainText("javascript:" + code);
      toast("统一书签已复制。请新建书签「导入个人娱乐档案」，把脚本粘贴到网址栏");
    } catch (e) {
      toast("复制统一书签失败：" + (e && e.message ? e.message : "未知错误"), true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "复制统一书签"; }
    }
  }

  function tmdbPreviewHTML(a) {
    const p = a.tmdbPreview;
    if (!p || !p.draft) return "";
    const d = p.draft;
    if (p.seasons) {
      const { rows, failedSeasons } = p.seasons;
      return `<div class="tmdb-preview-card"><div class="tmdb-preview-main"><h4>${esc(d.title)} · 分季预览</h4><div class="tmdb-preview-facts">
        ${rows.map(r => `<div>${esc(r.title)} · ${esc(r.year)} · ${esc(r.episodes)} 集 · ${esc(r.reason)}</div>`).join("")}</div>
        ${failedSeasons.length ? `<p class="tmdb-warning">获取失败，跳过季号：${failedSeasons.join("、")}</p>` : ""}
        <div class="tmdb-preview-actions"><button type="button" class="btn btn-primary" id="seasonBatch" ${rows.length ? "" : "disabled"}>确认导入系列与各季</button>
        <button type="button" class="btn btn-ghost" id="singleShow">改用整剧条目</button></div></div></div>`;
    }
    const kind = tmdbKindLabel(d);
    const cover = d.previewUrl || d.coverUrl || "";
    const episodes = tmdbInfoValue(d, ["集数"]);
    const runtime = tmdbInfoValue(d, ["时长", "片长"]);
    const directors = tmdbCreatorNames(d, ["导演", "原创", "编剧"]);
    const actors = tmdbCreatorNames(d, ["主演", "演员"]);
    const target = p.target;
    const match = p.match;
    const isEdit = a.mode === "edit";
    const actionText = isEdit
      ? "按保护规则合并到当前作品"
      : (match ? "使用这份资料（保存时更新已有 TMDB 作品）" : "使用这份资料并继续");
    const targetText = target ? `当前作品：${target.title || "未命名"}` : "";
    const matchText = match && !target ? `已有条目：${match.title || "未命名"}${match.year ? `（${match.year}）` : ""}` : "";
    const warnings = (p.warnings || []).map(w => `<div class="tmdb-warning">${esc(w)}</div>`).join("");
    let actions = isEdit
      ? `<button class="btn btn-primary btn-sm" id="tmdbMerge">仅补空字段</button>
         <button class="btn btn-ghost btn-sm" id="tmdbOverwrite">覆盖 TMDB 字段</button>`
      : (match
        ? `<button class="btn btn-primary btn-sm" id="tmdbUse">仅补空字段（更新已有 TMDB 作品）</button>
           <button class="btn btn-ghost btn-sm" id="tmdbUseOverwrite">覆盖已有 TMDB 作品</button>`
        : `<button class="btn btn-primary btn-sm" id="tmdbUse">${esc(actionText)}</button>`);
    if (p.conflict) {
      actions = `<button class="btn btn-primary btn-sm" id="tmdbOpenMatch">查看已有作品</button>`;
    } else if (p.change) {
      actions = `<button class="btn btn-primary btn-sm" id="tmdbOverwrite">更换绑定并覆盖资料</button>`;
    }
    const help = p.conflict || p.change ? "" : isEdit
      ? `<div class="tmdb-merge-help">「仅补空字段」保留已有非空资料；「覆盖 TMDB 字段」会用 TMDB 的非空标题、原名、年份、标签、简介、演职人员、infobox 和封面替换；评分、经历、系列和用户字段仍保留。</div>`
      : (match
        ? `<div class="tmdb-merge-help">保存时会把这份资料写入已有 TMDB 作品；「仅补空字段」保留已有非空资料，「覆盖已有 TMDB 作品」会替换 TMDB 字段，评分、经历、系列和用户字段仍保留。</div>`
        : "");
    return `
      <div class="tmdb-preview-card">
        <div class="tmdb-preview-cover">${cover ? `<img src="${esc(cover)}" alt="" onerror="this.style.display='none'">` : `<div class="cover-fallback"><span>TMDB</span></div>`}</div>
        <div class="tmdb-preview-main">
          <div class="tmdb-preview-title">${esc(d.title || "未命名")} <span class="tmdb-kind">${esc(kind)}</span></div>
          <div class="tmdb-preview-meta">${esc([d.year, `TMDB ${d.source.id}`].filter(Boolean).join(" · "))}${targetText ? ` · ${esc(targetText)}` : ""}${matchText ? ` · ${esc(matchText)}` : ""}</div>
          ${d.summary ? `<div class="tmdb-preview-summary">${esc(d.summary)}</div>` : `<div class="tmdb-preview-summary muted">没有简介</div>`}
          <div class="tmdb-preview-facts">
            ${d.tags && d.tags.length ? `<div><b>标签</b>${esc(d.tags.join("、"))}</div>` : ""}
            ${directors ? `<div><b>导演 / 原创</b>${esc(directors)}</div>` : ""}
            ${actors ? `<div><b>主演</b>${esc(actors)}</div>` : ""}
            ${episodes ? `<div><b>集数</b>${esc(episodes)}</div>` : ""}
            ${runtime ? `<div><b>片长</b>${esc(runtime)}</div>` : ""}
          </div>
          ${warnings}
          ${help}
          <div class="tmdb-preview-actions">
            ${actions}
            <span class="tmdb-import-note">确认前不会写入任何资料</span>
          </div>
        </div>
      </div>`;
  }

  function safeExternalUrl(url) {
    const s = String(url || "").trim();
    return /^https?:\/\//i.test(s) ? s : "";
  }

  function draftCoverSrc(draft) {
    const d = draft || {};
    const remote = d.previewUrl || d.coverUrl || "";
    if (remote) return remote;
    const local = String(d.cover || "").trim();
    if (!local) return "";
    if (/^https?:\/\//i.test(local)) return local;
    return local.startsWith("/") ? local : "/" + local.replace(/^\.?\//, "");
  }

  function youshuPreviewHTML(a) {
    const p = a.youshuPreview;
    if (!p || !p.draft) return "";
    const d = p.draft;
    const target = p.target;
    const match = p.match;
    const cover = d.previewUrl || d.coverUrl || (target && target.coverUrl) || "";
    const author = tmdbCreatorNames(d, ["作者", "原著", "原创", "创作者"]);
    const platform = tmdbInfoValue(d, ["阅读平台"]);
    const status = tmdbInfoValue(d, ["状态"]);
    const words = tmdbInfoValue(d, ["字数"]);
    const score = tmdbInfoValue(d, ["优书评分"]) || (d.ratingRef == null ? "" : String(d.ratingRef));
    const votes = String(d.ratingMeta?.total ?? tmdbInfoValue(d, ["评分人数"]) ?? "");
    const bookCategory = tmdbInfoValue(d, ["分类"]);
    const readLink = safeExternalUrl(tmdbInfoValue(d, ["原书链接"]));
    const isEdit = a.mode === "edit";
    const targetText = target ? `当前作品：${target.title || "未命名"}` : "";
    const matchText = match && !target ? `已有条目：${match.title || "未命名"}${match.source.id ? `（优书 ID ${match.source.id}）` : ""}` : "";
    const warnings = (p.warnings || []).map(w => `<div class="tmdb-warning">${esc(w)}</div>`).join("");
    const actions = isEdit
      ? `<button class="btn btn-primary btn-sm" id="youshuMerge">只补空字段并填入表单</button>
         <button class="btn btn-ghost btn-sm" id="youshuOverwrite">覆盖资料字段（含封面）并填入表单</button>`
      : `<button class="btn btn-primary btn-sm" id="youshuUse">使用这份资料并继续</button>`;
    const help = isEdit
      ? `<div class="tmdb-merge-help">「只补空字段」保留已有非空资料和已有封面；「覆盖资料字段（含封面）」用优书网的非空标题、简介、标签、作者、infobox 和有效封面替换，评分、阅读经历、我的字段和系列仍保留。封面下载失败时保留旧封面。确认后只填入表单，仍需点击「保存修改」。</div>`
      : `<div class="tmdb-merge-help">确认后把资料填入下方表单，不会自动保存；仍需点击「保存入库」。缺失的字段保持为空，不推断年份、原名或别名。</div>`;
    return `
      <div class="tmdb-preview-card">
        <div class="tmdb-preview-cover">${cover ? `<img src="${esc(cover)}" alt="" onerror="this.style.display='none'">` : `<div class="cover-fallback"><span>优书网</span></div>`}</div>
        <div class="tmdb-preview-main">
          <div class="tmdb-preview-title">${esc(d.title || "未命名")} <span class="tmdb-kind">网文</span></div>
          <div class="tmdb-preview-meta">${esc([`优书 ID ${d.source.id}`, platform, bookCategory].filter(Boolean).join(" · "))}${targetText ? ` · ${esc(targetText)}` : ""}${matchText ? ` · ${esc(matchText)}` : ""}</div>
          ${d.summary ? `<div class="tmdb-preview-summary">${esc(d.summary)}</div>` : `<div class="tmdb-preview-summary muted">没有简介</div>`}
          <div class="tmdb-preview-facts">
            ${author ? `<div><b>作者</b>${esc(author)}</div>` : ""}
            ${status ? `<div><b>连载状态</b>${esc(status)}</div>` : ""}
            ${words ? `<div><b>字数</b>${esc(words)}</div>` : ""}
            ${score ? `<div><b>优书评分</b>${esc(score)}${votes ? `（${esc(votes)} 人）` : ""}</div>` : ""}
            ${d.tags && d.tags.length ? `<div><b>标签</b>${esc(d.tags.join("、"))}</div>` : ""}
            ${readLink ? `<div><b>原书</b><a href="${esc(readLink)}" target="_blank" rel="noopener noreferrer">${esc(readLink)}</a></div>` : ""}
          </div>
          ${warnings}
          ${help}
          <div class="tmdb-preview-actions">
            ${actions}
            <span class="tmdb-import-note">确认前不会写入任何资料</span>
          </div>
        </div>
      </div>`;
  }

  function bindYoushuPreview(a) {
    const use = el("#youshuUse");
    if (use) use.onclick = () => applyYoushuDraft("merge");
    const merge = el("#youshuMerge");
    if (merge) merge.onclick = () => applyYoushuDraft("merge");
    const overwrite = el("#youshuOverwrite");
    if (overwrite) overwrite.onclick = () => applyYoushuDraft("overwrite");
  }

  function mergeYoushuInfobox(current, incoming, overwrite) {
    const out = Array.isArray(current) ? JSON.parse(JSON.stringify(current)) : [];
    const index = new Map();
    out.forEach((item, i) => {
      if (item && item.key) index.set(String(item.key), i);
    });
    (incoming || []).forEach(item => {
      if (!item || !item.key || !item.value) return;
      const key = String(item.key);
      const i = index.get(key);
      if (i == undefined) {
        out.push({ key, value: item.value });
        index.set(key, out.length - 1);
      } else if (overwrite || !out[i].value) {
        out[i] = { key, value: item.value };
      }
    });
    return out;
  }

  function applyYoushuDraft(mode) {
    const a = S.add;
    const p = a.youshuPreview;
    if (!p || !p.draft) return;
    if (hasUnsavedWorkEdits(a)) return;
    const d = JSON.parse(JSON.stringify(p.draft));
    const overwrite = mode === "overwrite";
    if (a.mode === "edit") {
      const out = JSON.parse(JSON.stringify(a.draft || {}));
      const locked = key => out.provenance?.v === 1 && out.provenance.fields?.[key]?.locked;
      if (overwrite) {
        if (d.title) out.title = d.title;
        if (d.summary) out.summary = d.summary;
        if (d.tags && d.tags.length) out.tags = d.tags;
        if (d.creators && d.creators.length) out.creators = d.creators;
        out.infobox = mergeYoushuInfobox(out.infobox, d.infobox, true);
        out.source = d.source;
      } else {
        if (!out.title && !locked("title")) out.title = d.title;
        if (!out.summary && !locked("summary")) out.summary = d.summary;
        if (!out.tags?.length && !locked("tags")) out.tags = d.tags;
        if (!out.creators?.length && !locked("creators")) out.creators = d.creators;
        if (!locked("infobox")) out.infobox = mergeYoushuInfobox(out.infobox, d.infobox, false);
        if (!out.source || !(out.source.name) || out.source.name === "manual") out.source = d.source;
      }
      if (d.ratingRef != null && (overwrite || (out.ratingRef == null && !locked("ratingRef")))) {
        out.ratingRef = d.ratingRef;
        out.ratingMeta = d.ratingMeta || {};
      }
      // 「只补空字段」只补空白封面；「覆盖资料字段」在优书网提供有效封面时明确替换。
      if (overwrite) {
        if (d.coverUrl) {
          out.cover = "";
          out.coverUrl = d.coverUrl;
          out.previewUrl = d.previewUrl;
          out.coverReferer = d.coverReferer;
          out.coverProxy = false;
        }
      } else if (!out.cover && !out.coverUrl && d.coverUrl && !locked("cover")) {
        out.coverUrl = d.coverUrl;
        out.previewUrl = d.previewUrl;
        out.coverReferer = d.coverReferer;
        out.coverProxy = false;
      }
      a.draft = out;
      a.youshuApplied = { mode: overwrite ? "overwrite" : "merge", draft: d };
    } else {
      a.draft = d;
      a.youshuApplied = { mode: "new", draft: d };
    }
    a.tmdbRaw = "";
    a.tmdbPreview = null;
    a.youshuRaw = "";
    a.youshuPreview = null;
    a.step = 3;
    renderAdd();
    toast(a.mode === "edit"
      ? "已填入表单，请检查后点击「保存修改」"
      : "已填入表单，请检查后点击「保存入库」");
  }


  function bindTmdbPreview(a) {
    if (a.tmdbPreview?.seasons) {
      const preview = a.tmdbPreview;
      el("#singleShow").onclick = () => {
        delete preview.seasons;
        el("#tmdbPreview").innerHTML = tmdbPreviewHTML(a);
        bindTmdbPreview(a);
      };
      el("#seasonBatch").onclick = async () => {
        const r = await submitAdd(a, () => api("/api/tmdb/import", {method: "POST", body: {
          apiPreviewId: a.tmdbApiPreviewId, seasonBatch: true, baseRevision: preview.baseRevision,
          seasonPreviewId: preview.seasonPreviewId
        }}));
        if (!r || !isCurrentAdd(a)) return;
        if (!r.ok) return toast(r.error || "分季导入失败", true);
        finishAdd(a);
        if (r.coverReport) return toast("部分封面待补。" + r.coverReport.reason, true);
        toast(r.changed ? "系列和分季已保存" : "没有需要新增的季");
      };
      return;
    }
    const openMatch = el("#tmdbOpenMatch");
    const match = a.tmdbPreview?.match;
    const stillSelected = () => match && isCurrentAdd(a) && !a.busy && !a.confirming && !modalIsOpen("#confirmModal") &&
      a.tmdbPreview?.match === match && openMatch.isConnected !== false && !el("#workPanel-refill")?.hidden;
    if (openMatch && match) openMatch.onclick = async () => {
      if (!stillSelected()) return;
      const ok = await confirmDialog({ title: "查看已有作品", message: `将关闭当前编辑窗口并打开《${match.title}》。未保存的修改会丢失。`, confirmText: "前往查看" });
      if (!ok || !stillSelected()) return;
      if (!findWork(match.id)) {
        // 仅取消查看意图，不打断共用的整库同步。离开分区再切回也不可恢复旧跳转。
        cancelAddLookup(a);
        const lookup = new AbortController();
        a.lookup = lookup;
        try {
          if (!await reloadAll() || lookup.signal.aborted || !stillSelected()) return;
        } finally {
          if (a.lookup === lookup) a.lookup = null;
        }
        if (!findWork(match.id)) return toast("已有作品已变更，请重新解析", true);
      }
      finishAdd(a);
      requestAnimationFrame(() => {
        if (S.add === a && !modalIsOpen("#addModal") && !modalIsOpen("#confirmModal")) openCurrentWork(match.id);
      });
    };
    const use = el("#tmdbUse");
    if (use) use.onclick = () => useTmdbDraft("merge");
    const useOverwrite = el("#tmdbUseOverwrite");
    if (useOverwrite) useOverwrite.onclick = () => useTmdbDraft("overwrite");
    const merge = el("#tmdbMerge");
    if (merge) merge.onclick = () => importTmdbToCurrent("merge");
    const overwrite = el("#tmdbOverwrite");
    if (overwrite) overwrite.onclick = () => importTmdbToCurrent("overwrite");
  }

  function bindTmdbImport(a) {
    const box = el("#tmdbImportBox");
    if (!box) return;
    const copyBookmark = el("#tmdbCopyBookmarklet");
    if (copyBookmark) copyBookmark.onclick = copyImportBookmarklet;
    ["#fTitle", "#rfKeyword", "#addKeyword"].forEach(selector => {
      const input = el(selector);
      if (input) input.addEventListener("input", () => {
        syncTmdbSearchLink(a);
        syncYoushuSearchLink(a);
      });
    });
    syncTmdbSearchLink(a);
    syncYoushuSearchLink(a);
    if (a.tmdbPreview) bindTmdbPreview(a);
    if (a.youshuPreview) bindYoushuPreview(a);
  }

  function pasteSourceInfo(raw) {
    try {
      const draft = JSON.parse(raw);
      if (!draft || typeof draft !== "object" || Array.isArray(draft)) return null;
      const source = draft.source && typeof draft.source === "object" ? draft.source : {};
      return { draft, name: String(source.name || "").trim().toLowerCase() };
    } catch (e) {
      return null;
    }
  }

  async function previewYoushu(raw) {
    const a = S.add;
    const r = await lookupAdd(a, "/api/youshu/preview", { json: raw, targetId: a.editId });
    if (!r) return;
    if (!r.ok) {
      a.youshuRaw = "";
      a.youshuPreview = null;
      a.tmdbRaw = "";
      a.tmdbPreview = null;
      const out = el("#tmdbPreview");
      if (out) out.innerHTML = `<div class="tmdb-error">${esc(r.error || "校验失败")}</div>`;
      return toast(r.error || "校验失败", true);
    }
    a.youshuRaw = raw;
    a.youshuPreview = r;
    a.tmdbRaw = "";
    a.tmdbPreview = null;
    const out = el("#tmdbPreview");
    if (out) out.innerHTML = youshuPreviewHTML(a);
    bindYoushuPreview(a);
    out?.querySelector?.("button")?.focus();
  }

  async function previewTmdb(raw, apiPreviewId = "") {
    const a = S.add;
    const input = apiPreviewId ? {apiPreviewId} : {json:raw};
    const r = await lookupAdd(a, "/api/tmdb/preview", { ...input, targetId: a.editId });
    if (!r) return;
    if (!r.ok) {
      a.tmdbPreview = null;
      a.tmdbRaw = "";
      const out = el("#tmdbPreview");
      if (out) out.innerHTML = `<div class="tmdb-error">${esc(r.error || "校验失败")}</div>`;
      return toast(r.error || "校验失败", true);
    }
    a.tmdbRaw = raw;
    a.tmdbApiPreviewId = apiPreviewId;
    a.tmdbPreview = r;
    const out = el("#tmdbPreview");
    if (out) out.innerHTML = tmdbPreviewHTML(a);
    bindTmdbPreview(a);
    syncTmdbSearchLink(a);
    out?.querySelector?.("button")?.focus();
  }

  function useTmdbDraft(mode) {
    const a = S.add;
    if (!a.tmdbPreview || !a.tmdbPreview.draft) return;
    const selectedMode = mode === "overwrite" ? "overwrite" : "merge";
    a.draft = JSON.parse(JSON.stringify(a.tmdbPreview.draft));
    const match = a.tmdbPreview.match && findWork(a.tmdbPreview.match.id);
    const media = {
      immersiveBackgroundUrls: ArchiveV2.backgroundEditor.images(match),
      bgm: ArchiveV2.audio.binding(match),
    };
    Object.assign(a.draft, media);
    a.tmdbSelection = { draft: a.draft, raw: a.tmdbRaw, apiPreviewId: a.tmdbApiPreviewId, mode: selectedMode, targetId: a.tmdbPreview.match?.id, media };
    a.step = 3;
    renderAdd();
  }

  async function importTmdbToCurrent(mode) {
    const a = S.add;
    const preview = a.tmdbPreview;
    if (!preview || preview.conflict || !(a.tmdbRaw || a.tmdbApiPreviewId) || a.mode !== "edit" || !a.editId || a.busy) return;
    if (hasUnsavedWorkEdits(a)) return;
    const overwrite = mode === "overwrite";
    if (preview.change) {
      if (!overwrite) return;
      const ok = await confirmDialog({
        title: "更换 TMDB 绑定",
        message: `将《${preview.target.title}》的来源从 ${preview.change.from} 更换为《${preview.draft.title}》的 ${preview.change.to}，并覆盖作品资料。评分、经历和个人素材会保留。`,
        confirmText: "确认更换并覆盖", danger: true,
      });
      if (!ok || !isCurrentAdd(a) || a.tmdbPreview !== preview) return;
    }
    const r = await submitAdd(a, () => api("/api/tmdb/import", {
      method: "POST",
      body: { ...(a.tmdbApiPreviewId ? {apiPreviewId:a.tmdbApiPreviewId} : {json:a.tmdbRaw}),
        targetId: a.editId, confirmedChange: preview.change, mode },
    }));
    if (!r || !isCurrentAdd(a)) return;
    if (!r.ok) return toast(r.error || "导入失败", true);

    a.tmdbRaw = "";
    a.tmdbPreview = null;
    a.draft = JSON.parse(JSON.stringify(r.work));
    finishAdd(a);
    if (r.coverReport) toast("资料已处理，封面待补。" + r.coverReport.reason, true);
    else toast(r.action === "updated"
      ? (overwrite ? "已用 TMDB 非空字段覆盖，评分、经历、系列和用户字段已保留" : "已按保护规则合并，已有非空资料未覆盖")
      : "已导入");
  }

  async function saveTmdbCreate(a, draft, rating) {
    const selection = a.tmdbSelection;
    const { title, originalTitle, year, tags, summary, creators } = draft;
    const body = {
      ...(selection.apiPreviewId ? {apiPreviewId:selection.apiPreviewId} : {json:selection.raw}),
      mode: selection.mode,
      targetId: selection.targetId,
      overrides: { title, originalTitle, year, tags, summary, creators },
    };
    // 只提交用户改动的个人素材，避免重复导入时用表单默认值覆盖已有绑定。
    for (const key of ["immersiveBackgroundUrls", "bgm"]) {
      if (JSON.stringify(draft[key]) !== JSON.stringify(selection.media[key])) {
        body.overrides[key] = draft[key];
      }
    }
    if (rating !== null) body.rating = rating;
    const st = el("#fFirstStatus");
    if (st) body.firstExperience = { status: st.value, content: (el("#fFirstContent") || {}).value || "" };
    const r = await api("/api/tmdb/import", { method: "POST", body });
    if (!isCurrentAdd(a)) return;
    if (!r.ok) return toast(r.error || "保存失败", true);

    finishAdd(a);
    if (r.coverReport) toast("资料已处理，封面待补。" + r.coverReport.reason, true);
    else toast(r.action === "updated"
      ? (selection.mode === "overwrite" ? "已覆盖已有 TMDB 作品，评分、经历、系列和用户字段已保留" : "已更新相同 TMDB 条目，已有非空资料未覆盖")
      : "已入库");
    openCurrentWork(r.work.id);
  }

  /* 书签 JSON 与网址共用输入框后的统一分流：TMDB / 优书网走原有预览流程，
     其它合法草稿 JSON 走通用导入，保持原有能力不变。 */
  async function importJsonInput(raw, opts = {}) {
    const info = pasteSourceInfo(raw);
    const name = info ? info.name : "";
    const a = S.add;
    if (!info) {
      return toast("JSON 格式不正确，请重新复制书签内容", true);
    }
    if (name === "tmdb" || (!name && (info.draft.tmdbId || info.draft.mediaType))) {
      if (a.category !== "movie") return toast("已识别 TMDB 资料，请到影视作品编辑页导入", true);
      return previewTmdb(raw);
    }
    if (name === "youshu" || (!name && info.draft.youshuId)) {
      if (a.category !== "novel") return toast("已识别优书网资料，请到网文作品编辑页导入", true);
      return previewYoushu(raw);
    }
    if (opts.refill) return toast("重新获取信息只支持 TMDB / 优书网书签 JSON；通用 JSON 请用「导入备份」", true);
    const r = await lookupAdd(a, "/api/web-import", { input: raw, category: a.category }, el("#parseLink"), "解析中…");
    if (!r) return;
    if (!r.ok || !r.draft) return toast(r.error || "解析失败", true);
    a.draft = r.draft;
    a.step = 3;
    renderAdd();
    toast(`${r.sourceLabel || "通用草稿"}：已识别，请核对字段`);
  }

  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {
    sourceImport: { supportsUnifiedBookmarklet, tmdbImportHTML, bindTmdbImport, importJsonInput, draftCoverSrc, saveTmdbCreate,
      gamePasteHTML, bindGamePaste, gameFactsHTML, previewTmdb },
  });
})();
