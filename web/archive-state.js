/* 同一档案的写入与刷新共用队列。S 和页面绘制入口由 app.js 提供。 */
(() => {
  const UNDOABLE_PATH = /^\/api\/(works|series|import|import-records|tmdb\/import|assistant\/apply)(\/|$)/;
  const dataQueue = ArchiveV2.core.createQueue();

  // 完整快照替换数组，局部响应只替换原位置或追加。两种路径共用同一个 ID 索引。
  function createLookup(items) {
    const indexes = new WeakMap();
    function positions(list) {
      let index = indexes.get(list);
      if (!index) {
        index = new Map();
        list.forEach((item, i) => index.set(item.id, i));
        indexes.set(list, index);
      }
      return index;
    }
    return {
      get(id) {
        const list = items();
        return list[positions(list).get(id)];
      },
      put(item) {
        const list = items();
        const index = positions(list);
        const position = index.get(item.id) ?? list.length;
        list[position] = item;
        index.set(item.id, position);
      },
    };
  }

  const worksById = createLookup(() => S.works);
  const seriesIndex = createLookup(() => S.series);
  const localSearch = ArchiveV2.localSearch.create(seriesById);
  function seriesById(id) { return seriesIndex.get(id) || null; }
  function findWork(id) { return worksById.get(id); }

  function matchingWorks(query, scope, filters) {
    return localSearch.matchingWorks(S.works, query, scope, filters);
  }

  function applyWork(work) {
    worksById.put(work);
  }

  function replaceSeries(series, changedCards) {
    const previous = seriesById(series.id);
    seriesIndex.put(series);
    // 成员增删会同时返回 changedWorks。只有更名需要刷新未被替换的成员作品。
    if (previous?.name === series.name) return;
    for (const members of [previous?.members, series.members]) {
      for (const member of members || []) {
        changedCards?.add(member.id);
        localSearch.invalidate(findWork(member.id));
      }
    }
  }

  async function api(path, opts = {}) {
    const method = (opts.method || "GET").toUpperCase();
    if (!ArchiveV2.core.isMutation(path, method)) return requestApi(path, opts);
    return dataQueue(async () => {
      const out = await requestApi(path, opts);
      if (out.ok !== true || out.changed === false) return out;
      syncUndoState(path, method, out);
      if (!applyChanges(out, path) && !await refreshSnapshot(true) && S.syncPending) {
        applyPendingChanges(out, path, method);
      }
      return out;
    });
  }

  async function requestApi(path, opts = {}) {
    if (opts.zipFile) return backupManager.uploadBackup(path, opts);
    const o = { headers: { "Content-Type": "application/json" } };
    if (opts.onResults && typeof TextDecoderStream === "function") o.headers.Accept = "application/x-ndjson";
    if (opts.method) o.method = opts.method;
    if (opts.body) o.body = JSON.stringify(opts.body);
    if (opts.signal) o.signal = opts.signal;
    const controller = path === "/api/bootstrap" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), 15000) : null;
    if (controller) o.signal = controller.signal;
    try {
      const res = await fetch(path, o);
      if (res.ok && opts.onResults && res.headers?.get("Content-Type")?.includes("application/x-ndjson")) {
        return await readSearchResults(res.body, opts.onResults);
      }
      const out = await res.json();
      if (!res.ok) return { ...out, ok: false, error: out.error || "本地服务请求失败" };
      return out;
    } catch (e) {
      return { ok: false, error: "请求未完成，请刷新确认数据状态后再试" };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function readSearchResults(body, onResults) {
    const reader = body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) return {ok:false, error:"搜索连接中断，已保留返回的结果"};
        const lines = (buffer + value).split("\n");
        buffer = lines.pop();
        for (const line of lines) {
          if (!line) continue;
          const result = JSON.parse(line);
          if (!result.stats.pending) return result;
          onResults(result);
        }
      }
    } finally {
      reader.releaseLock();
    }
  }

  /* 写入后立即同步撤销按钮。恢复和清空后，旧快照退出当前撤销序列。 */
  function syncUndoState(path, method, res) {
    if (path === "/api/import-records" && !res.created && !res.updated) return;
    if (method !== "GET" && UNDOABLE_PATH.test(path)) {
      S.undoAvailable = true;
    } else if (path === "/api/undo" && typeof res.remaining === "number") {
      S.undoAvailable = res.remaining > 0;
    } else if (["/api/clear-data", "/api/backups/restore", "/api/recover/new-start"].includes(path)) {
      S.undoAvailable = false;
    } else {
      return;
    }
    updateUndoBtn();
  }

  function reloadAll() {
    return dataQueue(() => refreshSnapshot(false));
  }

  function validItems(items) {
    return Array.isArray(items) && items.every(item => typeof item?.id === "string" && item.id.trim());
  }

  // 恢复和撤销的 series 是数量。先核对整组实体，再更新数组、卡片和全文搜索缓存。
  function updateEntities(out) {
    const works = out.work ? [out.work] : out.changedWorks ?? [];
    const series = out.series?.id ? [out.series] : out.relatedSeries ?? [];
    if (!validItems(works) || !validItems(series)) return null;
    const changedCards = new Set();
    let categoriesChanged = false;
    for (const work of works) {
      if (findWork(work.id)?.category !== work.category) categoriesChanged = true;
      changedCards.add(work.id);
      applyWork(work);
    }
    for (const item of series) {
      changedCards.add(item.id);
      replaceSeries(item, changedCards);
    }
    return {changedCards, categoriesChanged};
  }

  function applyChanges(out, path) {
    if (S.syncPending || !S.revision || !out.revision || out.baseRevision !== S.revision) return false;
    if (!out.series?.id && !(out.work && Array.isArray(out.relatedSeries))) return false;
    const changes = updateEntities(out);
    if (!changes) return false;
    S.revision = out.revision;
    const recordOnly = /\/(rating|experience)(\/|$)/.test(path);
    refreshViews({...changes, recordOnly});
    return true;
  }

  // 写入已提交但快照读取失败。显示已知结果，版本号只在完整同步后推进。
  function applyPendingChanges(out, path, method) {
    updateEntities(out);
    if (path === "/api/settings" && out.settings) S.settings = out.settings;
    const deletedWork = method === "DELETE" && path.match(/^\/api\/works\/([^/]+)$/);
    if (deletedWork) S.works = S.works.filter(w => w.id !== deletedWork[1]);
    const deletedSeries = method === "DELETE" && path.match(/^\/api\/series\/([^/]+)$/);
    if (deletedSeries) {
      S.series = S.series.filter(s => s.id !== deletedSeries[1]);
      if (validItems(out.works)) S.works = out.works;
    }
    if (path === "/api/clear-data" || path === "/api/recover/new-start") { S.works = []; S.series = []; }
    if (modalIsOpen("#settingsModal")) backupManager.loadBackups();
    refreshViews();
  }

  function proxyLabel(data) {
    if (data.proxySource === "direct") return "直连";
    if (data.proxySource === "auto:pending") return "使用时自动检测";
    return data.proxyActive || "未探测到可用代理";
  }

  // 配置只影响可选来源；不重建录入表单，也不把本机配置并入档案设置。
  function applySourceConfig(data) {
    if (!Array.isArray(data?.categories)) return;
    const changed = data.tmdb || JSON.stringify(S.categories) !== JSON.stringify(data.categories);
    S.categories = data.categories;
    if (data.sourceLabels) S.sourceLabels = data.sourceLabels;
    if (changed) {
      refreshLocalSearch?.(true);
      if (S.add?.lookup) cancelAddLookup(S.add);
    }
  }

  function applySnapshot(data) {
    applySourceConfig(data);
    S.works = data.works;
    S.series = data.series;
    S.revision = data.revision;
    S.settings = data.settings || S.settings;
    window.__proxy = proxyLabel(data);
    S.undoAvailable = Boolean(data.undoAvailable);
    S.dataState = data.dataState || "normal";
    backupManager.syncBackups(data.backups || []);
    S.syncPending = false;
    el("#syncNotice").hidden = true;
    updateUndoBtn();
  }

  async function refreshSnapshot(afterMutation) {
    const data = await requestApi("/api/bootstrap");
    if (!ArchiveV2.core.validSnapshot(data)) {
      if (afterMutation || S.syncPending) {
        S.syncPending = true;
        el("#syncNotice").hidden = false;
      } else toast(data.error || "刷新失败", true);
      return false;
    }
    applySnapshot(data);
    if (S.dataState === "corrupt") { backupManager.showCorrupt(data); return false; }
    refreshViews();
    return true;
  }

  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, {
    archiveState: { api, dataQueue, applySnapshot, applySourceConfig, reloadAll, applyChanges, applyWork, replaceSeries,
      findWork, seriesById, seriesIndex, localSearch, matchingWorks },
  });
})();
