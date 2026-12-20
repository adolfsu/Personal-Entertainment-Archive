/* 首页下拉和作品库共用的本地搜索、筛选与排序。 */
(() => {
  function localCalendarDate(date) {
    return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
  }

  function timeCutoff(preset, now = new Date()) {
    if (preset === "y") return `${now.getFullYear()}-01-01`;
    if (preset === "m12") {
      const lastYear = new Date(now.getFullYear() - 1, now.getMonth(), now.getDate());
      if (lastYear.getMonth() !== now.getMonth()) lastYear.setDate(0); // 闰日对应上一年 2 月末。
      return localCalendarDate(lastYear);
    }
    if (preset === "y3") return `${now.getFullYear() - 3}-01-01`;
    return null;
  }

  // 空格分隔的词允许跨字段，顺序不限。每次输入只拆词一次。
  function compileQuery(query) {
    const q = query.trim().toLowerCase();
    if (!q) return null;
    const words = q.split(/\s+/);
    if (words.length === 1) return text => text.includes(q);
    return text => words.every(word => text.includes(word));
  }

  function create(seriesById = () => null) {
    // 按对象缓存，替换作品后自动失效。仅标题检索无需读取经历和资料。
    const searchTexts = new WeakMap();

    function searchText(item, scope, isSeries = false) {
      let cached = searchTexts.get(item);
      if (!cached) {
        const titles = isSeries ? [item.name, item.originalTitle] : [item.title, item.originalTitle, ...(item.aliases || [])];
        cached = {title: titles.join(" ").toLowerCase()};
        searchTexts.set(item, cached);
      }
      if (scope !== "full") return cached.title;
      if (cached.full === undefined) {
        const parts = isSeries ? [cached.title, item.summary, ...(item.tags || [])]
          : [cached.title, ...(item.tags || []), item.summary];
        if (!isSeries) {
          for (const creator of item.creators || []) parts.push((creator?.role ?? "") + (creator?.name ?? ""));
          for (const fields of [item.infobox, item.userFields]) {
            for (const field of fields || []) parts.push((field?.key ?? "") + (field?.value ?? ""));
          }
          for (const entry of item.experiences || []) parts.push(entry?.content);
          for (const link of item.seriesLinks || []) parts.push(seriesById(link?.id)?.name);
          if (!item.seriesLinks?.length && item.primarySeriesId) parts.push(seriesById(item.primarySeriesId)?.name);
        }
        cached.full = parts.join(" ").toLowerCase();
      }
      return cached.full;
    }

    function matchingWorks(works, query, scope, filters) {
      const matches = compileQuery(query);
      const cutoff = filters && timeCutoff(filters.time);
      return works.filter(work => {
        if (filters) {
          if (filters.cat !== "all" && work.category !== filters.cat) return false;
          if (filters.status !== "all" && work.status !== filters.status) return false;
          if (cutoff && (work.createdAt || "").slice(0, 10) < cutoff) return false;
        }
        return !matches || matches(searchText(work, scope));
      });
    }

    function matchingSeries(series, query, scope) {
      const matches = compileQuery(query);
      return series.filter(item => !matches || matches(searchText(item, scope, true)));
    }

    function visibleWorks(works, filters) {
      const list = matchingWorks(works, filters.q, filters.searchScope, filters);
      const sort = filters.sort;
      list.sort((a, b) => {
        if (sort === "scoreDesc") return (b.rating ?? -1) - (a.rating ?? -1);
        if (sort === "scoreAsc") return (a.rating ?? 99) - (b.rating ?? 99);
        if (sort === "title") return (a.title || "").localeCompare(b.title || "", "zh");
        if (sort === "activity") return (b.lastExperienceAt || b.createdAt || "").localeCompare(a.lastExperienceAt || a.createdAt || "");
        return (b.createdAt || "").localeCompare(a.createdAt || "");
      });
      return list;
    }

    function invalidate(work) {
      searchTexts.delete(work);
    }

    return { matchingWorks, matchingSeries, visibleWorks, invalidate };
  }

  const localSearch = { create, localCalendarDate, timeCutoff, compileQuery };
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, { localSearch });
  if (typeof module !== "undefined" && module.exports) module.exports = localSearch;
})();
