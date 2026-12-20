/* 本地/旧远程背景 → 封面 → 默认；异步结果按版本隔离。 */
(() => {
  function safeRemoteUrl(value) {
    if (typeof value !== "string" || value.length > 4096 || /[\s\x00-\x1f\x7f]/.test(value.trim())) return "";
    try {
      const url = new URL(value.trim());
      return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch (_) { return ""; }
  }
  function safeBackgroundUrl(value) {
    if (typeof value === "string" && /^\/?covers\/[A-Za-z0-9_-]+\.(?:png|jpe?g|webp|gif)$/.test(value.trim())) return "/" + value.trim().replace(/^\//, "");
    return safeRemoteUrl(value);
  }
  function createLoader({ imageFactory = () => new Image(), timeout = 6000, schedule = setTimeout, unschedule = clearTimeout } = {}) {
    let version = 0, cleanup = () => {};
    function cancel() { version++; cleanup(); cleanup = () => {}; }
    function load(work, display, settings = {}, options = {}) {
      cancel();
      const current = version;
      const raw = Array.isArray(work.immersiveBackgroundUrls) ? work.immersiveBackgroundUrls : [work.immersiveBackgroundUrl];
      let urls = [...new Set(raw.map(safeBackgroundUrl).filter(Boolean))];
      const start = urls.indexOf(options.startUrl);
      if (start > 0) urls = [...urls.slice(start), ...urls.slice(0, start)];
      const covers = [...new Set([work.coverUrl, ...(options.fallbackCovers || [])])]
        .filter(url => typeof url === "string" && /^\/covers\/[^/]+$/.test(url));
      const interval = Math.max(3, Math.min(300, Number(settings.immersive_background_interval) || 12)) * 1000;
      const random = settings.immersive_background_order === "random";
      const failedUrls = new Set();
      let position = -1, timer = null, pendingCancel = () => {};
      if (!options.keepCurrent) display(null, "default");
      const alive = () => current === version;
      function makeImage(url, kind, onload, onerror) {
        const img = imageFactory();
        let finished = false;
        const timeoutId = schedule(fail, timeout);
        function detach() { unschedule(timeoutId); img.onload = null; img.onerror = null; }
        function abort() {
          if (finished) return;
          finished = true;
          detach();
          img.removeAttribute("src");
        }
        function fail() {
          if (finished || !alive()) return;
          abort();
          onerror();
        }
        function ready() {
          if (finished || !alive()) return;
          finished = true;
          detach();
          onload(img, kind);
        }
        img.onload = () => {
          if (finished || !alive()) return;
          if (!img.naturalWidth || !img.naturalHeight) { fail(); return; }
          if (img.decode) img.decode().then(ready, fail);
          else ready();
        };
        img.onerror = fail; img.referrerPolicy = "no-referrer"; img.decoding = "async"; img.src = url;
        return abort;
      }
      function selectNext() {
        const candidates = urls.map((url, index) => index).filter(index => index !== position && !failedUrls.has(urls[index]));
        if (!candidates.length) return -1;
        if (random) return candidates[Math.floor(Math.random() * candidates.length)];
        for (let step = 1; step < urls.length; step++) {
          const index = (position + step) % urls.length;
          if (!failedUrls.has(urls[index])) return index;
        }
        return -1;
      }
      function show(img, index) {
        position = index;
        display(img, "dedicated");
        if (alive() && urls.length > 1) queueNext(interval);
      }
      function queueNext(delay) {
        const index = selectNext();
        if (index < 0) return;
        // 只提前准备下一张本地图。到点和解码完成两个条件都满足后才切换。
        const lead = delay && urls[index].startsWith("/covers/") ? 800 : 0;
        function prepare() {
          if (!alive()) return;
          let due = !lead, onDue = null;
          if (lead) timer = schedule(() => {
            due = true;
            if (alive()) onDue?.();
          }, lead);
          function whenDue(action) {
            if (due) action();
            else onDue = action;
          }
          pendingCancel = makeImage(urls[index], "dedicated", img => {
            whenDue(() => show(img, index));
          }, () => {
            failedUrls.add(urls[index]);
            whenDue(() => queueNext(0));
          });
        }
        if (delay) timer = schedule(prepare, delay - lead);
        else prepare();
      }
      function initial(index) {
        if (!alive()) return;
        if (index < urls.length) {
          pendingCancel = makeImage(urls[index], "dedicated", img => show(img, index),
            () => { failedUrls.add(urls[index]); initial(index + 1); });
          return;
        }
        fallback(0);
      }
      function fallback(index) {
        if (!alive()) return;
        if (index < covers.length) pendingCancel = makeImage(covers[index], "cover", (img, kind) => display(img, kind), () => fallback(index + 1));
        else options.onExhausted?.();
      }
      cleanup = () => { unschedule(timer); pendingCancel(); };
      initial(0);
    }
    return { load, cancel };
  }
  globalThis.ArchiveV2 = Object.assign(globalThis.ArchiveV2 || {}, { backgrounds: { safeRemoteUrl, safeBackgroundUrl, createLoader } });
})();
