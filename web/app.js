/* 娱乐档案 · 前端逻辑（原生 JS，无依赖） */
const GENERIC_STATUS = { not_started: "未开始", planned: "计划中", active: "进行中", completed: "已完成", paused: "搁置", dropped: "弃坑" };
const CAT_ORDER = ["anime", "manga", "game", "novel", "book", "movie", "shortdrama"];
const ICONS = {
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  search: '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>',
  archive: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="4"/><path d="M5 8v12h14V8M10 12h4"/></svg>',
  close: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  more: '<svg viewBox="0 0 24 24"><circle cx="12" cy="5" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="12" cy="19" r="1.4"/></svg>',
  back: '<svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg>',
};

const S = {
  version: "", works: [], series: [], seriesKinds: {}, seriesRoles: {}, settings: {}, categories: [], sourceLabels: {},
  filters: { cat: "all", status: "all", time: "all", sort: "recent", q: "", group: "flat", searchScope: "title" },
  currentSeriesId: null,
  view: "home",
  seriesRating: 8,
  add: createWorkDraft(),
  seriesDraft: null,
  backups: [], undoAvailable: false, dataState: "normal", syncPending: false, revision: null,
};
let immersiveView = null;
let musicSearch = "";
let musicCategory = "all";
let musicPlaylistOpen = false;
let audioDockCollapsed = false;
try { audioDockCollapsed = localStorage.getItem("grdag_audio_dock_collapsed") === "true"; } catch (_) {}
const audioPlayer = ArchiveV2.audio.create({
  onChange: updateAudioPlayerUI,
  onNavigate: navigateAudioTrack,
});
ArchiveV2.audioPlayer = audioPlayer;
document.addEventListener("visibilitychange", () => audioPlayer.visibility(document.hidden));
document.addEventListener("archive-audio-preview", () => {
  if (["playing", "loading"].includes(audioPlayer.snapshot().state)) audioPlayer.play();
});

/* ------------------------------------------------------------ 外观（明暗 / 主题） */
const APPEARANCE = {
  scale: ["100", "115", "130", "150"].includes(localStorage.getItem("grdag_ui_scale")) ? localStorage.getItem("grdag_ui_scale") : "100",
  mode: localStorage.getItem("grdag_mode") || "dark",
  theme: localStorage.getItem("grdag_theme") || "stage",
  size: localStorage.getItem("grdag_size") || "small",
};
const SIZE_LABEL = { small: "小", medium: "中", large: "大" };
const MODE_ICON = {
  dark: '<svg viewBox="0 0 24 24"><path d="M20 14.5A8 8 0 0 1 9.5 4a8.2 8.2 0 1 0 10.5 10.5z"/></svg>',
  light: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4.2"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.7 5.7l1.4 1.4M16.9 16.9l1.4 1.4M18.3 5.7l-1.4 1.4M7.1 16.9l-1.4 1.4"/></svg>',
};
const THEME_ICON = {
  stage: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="13" rx="1.5"/><path d="M8 21h8M12 17v4"/></svg>',
  shelf: '<svg viewBox="0 0 24 24"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H19v16H6.5A2.5 2.5 0 0 0 4 21.5z"/><path d="M4 18.5A2.5 2.5 0 0 1 6.5 16H19"/><path d="M8 7h7M8 10h5"/></svg>',
};

function applyAppearance(save = true) {
  document.documentElement.dataset.uiScale = APPEARANCE.scale;
  document.documentElement.dataset.mode = APPEARANCE.mode;
  document.documentElement.dataset.theme = APPEARANCE.theme;
  document.documentElement.dataset.size = APPEARANCE.size;
  if (save) {
    try {
      localStorage.setItem("grdag_mode", APPEARANCE.mode);
      localStorage.setItem("grdag_theme", APPEARANCE.theme);
      localStorage.setItem("grdag_size", APPEARANCE.size);
      localStorage.setItem("grdag_ui_scale", APPEARANCE.scale);
    } catch (e) {}
  }
  const mBtn = el("#modeBtn");
  if (mBtn) {
    mBtn.innerHTML = MODE_ICON[APPEARANCE.mode] || MODE_ICON.dark;
    mBtn.title = APPEARANCE.mode === "dark" ? "当前深色，点击切浅色" : "当前浅色，点击切深色";
  }
  const tBtn = el("#themeBtn");
  if (tBtn) {
    tBtn.innerHTML = THEME_ICON[APPEARANCE.theme] || THEME_ICON.stage;
    tBtn.title = APPEARANCE.theme === "stage" ? "当前展厅主题，点击切书架" : "当前书架主题，点击切展厅";
  }
  elAll("#setModeSeg button").forEach(b => { const on = b.dataset.v === APPEARANCE.mode; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  elAll("#setThemeSeg button").forEach(b => { const on = b.dataset.v === APPEARANCE.theme; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  elAll("#sizeSeg button").forEach(b => { const on = b.dataset.size === APPEARANCE.size; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
  applyWallDensity();
}

function setMode(mode) {
  APPEARANCE.mode = mode === "light" ? "light" : "dark";
  applyAppearance();
  toast(APPEARANCE.mode === "dark" ? "已切到深色模式" : "已切到浅色模式");
}

function setTheme(theme) {
  APPEARANCE.theme = theme === "shelf" ? "shelf" : "stage";
  applyAppearance();
  toast(APPEARANCE.theme === "shelf" ? "已切到书架主题" : "已切回展厅主题");
}

/* 主页每行显示数量：小 = 现有自动列数；中 = 约 75%；大 = 约 50%。
   展厅用固定列数精确控制；书架由 CSS 按 data-size 放大书本尺寸。 */
function measureWall(wall) {
  // 测量前临时取消跨列，避免旧的双列系列在单列布局中制造隐式列。
  wall.style.setProperty("--exhibit-series-span", "1");
  wall.style.gridTemplateColumns = "";
  if (APPEARANCE.theme === "stage" && APPEARANCE.size !== "small") {
    const raw = getComputedStyle(wall).gridTemplateColumns;
    const base = raw && raw !== "none" ? raw.trim().split(/\s+/).length : 1;
    const factor = APPEARANCE.size === "medium" ? 0.75 : 0.5;
    wall.style.gridTemplateColumns = `repeat(${Math.max(1, Math.round(base * factor))}, minmax(0, 1fr))`;
  }
  const style = getComputedStyle(wall);
  const columns = style.gridTemplateColumns.trim().split(/\s+/).filter(value => /px$/.test(value));
  const rowGap = style.rowGap;
  wall.style.setProperty("--exhibit-series-span", columns.length > 1 ? "2" : "1");
  if (!columns.length) return 0;
  wall.style.setProperty("--exhibit-column-width", columns[0]);
  wall.style.setProperty("--wall-row-gap", rowGap);
  wall.style.setProperty("--wall-columns", columns.length);
  return columns.length;
}

function applyWallDensity() {
  const wall = el("#wall");
  if (!wall || !wall.offsetWidth) return;
  const columns = measureWall(wall);
  const previous = wall.firstElementChild?.dataset.columns;
  if (columns && previous && Number(previous) !== columns) {
    const focused = wall.contains(document.activeElement) ? document.activeElement : null;
    groupWallCards(wall, elAll(".exhibit-work", wall), columns);
    focused?.focus({preventScroll:true});
  }
}

function setSize(size) {
  APPEARANCE.size = ["small", "medium", "large"].includes(size) ? size : "small";
  applyAppearance();
  const raw = getComputedStyle(el("#wall")).gridTemplateColumns;
  const n = (raw && raw !== "none") ? raw.trim().split(/\s+/).filter(Boolean).length : 0;
  toast(n ? `每行显示约 ${n} 部（${SIZE_LABEL[APPEARANCE.size]}）` : `已切到${SIZE_LABEL[APPEARANCE.size]}显示`);
}

let densityTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(densityTimer);
  densityTimer = setTimeout(applyWallDensity, 150);
});

const el = (sel, root = document) => root.querySelector(sel);
const elAll = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtScore(v) { return (v == null || v === "") ? "" : Number(v).toFixed(1); }

/* 版本号展示：有效版本显示 v1.2.3，读不到时显示「版本未标注」而不是「v未标注」。 */
function versionText(v) {
  const s = String(v == null ? "" : v).trim();
  return (s && s !== "未标注") ? `v${s}` : "版本未标注";
}

const {
  api, dataQueue, applySnapshot, reloadAll, applyChanges, applyWork, replaceSeries,
  findWork, seriesById, seriesIndex, localSearch, matchingWorks,
} = ArchiveV2.archiveState;
const { openSettings, closeSettings, bindSettings } = ArchiveV2.settings;
const backupManager = ArchiveV2.backupManager.create({
  api, el, elAll, esc, toast, confirmDialog, closeSettings,
  findWork, seriesById, getWorks: () => S.works, catLabel, statusLabel,
  openModal() {
    if (modalIsOpen("#exchangeModal")) return true;
    if (activeOverlayRoot()) return false;
    rememberOverlayFocus();
    setModalState("#exchangeModal", true);
    focusAfterRender("#exchangeClose");
    return true;
  },
  closeModal() {
    if (!modalIsOpen("#exchangeModal")) return;
    setModalState("#exchangeModal", false);
    restoreOverlayFocus();
  },
  openSettings() {
    openSettings();
    el("#settingsTab-backup").click();
    requestAnimationFrame(() => el("#davUrl")?.focus());
  },
  getBackups: () => S.backups,
  setBackups: backups => { S.backups = backups; },
});
let refreshLocalSearch;

let toastTimer = null;
function toast(msg, isErr, opts = {}) {
  const t = el("#toast");
  if (!t) return;
  clearTimeout(toastTimer);
  t.innerHTML = "";
  const span = document.createElement("span");
  span.textContent = msg;
  t.appendChild(span);
  const hasUndo = Boolean(opts && opts.undo && S.undoAvailable);
  t.classList.toggle("has-undo", hasUndo);
  if (hasUndo) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "toast-undo";
    btn.textContent = "撤销";
    btn.onclick = () => {
      t.classList.remove("show", "has-undo");
      doUndo();
    };
    t.appendChild(btn);
  }
  t.classList.toggle("err", !!isErr);
  t.classList.add("show");
  toastTimer = setTimeout(() => t.classList.remove("show", "has-undo"), hasUndo ? 5000 : 2800);
}

let confirmResolver = null;
function closeConfirmDialog(result = false) {
  const modal = el("#confirmModal");
  if (!modal || !modal.classList.contains("show")) return;
  setModalState("#confirmModal", false);
  restoreOverlayFocus();
  const parent = activeOverlayRoot();
  if (parent && !parent.contains(document.activeElement)) overlayFocusItems(parent)[0]?.focus();
  const resolve = confirmResolver;
  confirmResolver = null;
  if (resolve) resolve(result);
}

function confirmDialog({ title = "确认操作", message = "", confirmText = "确认", cancelText = "取消", danger = false, requireInput = "" } = {}) {
  const modal = el("#confirmModal");
  if (!modal) return Promise.resolve(false);
  if (confirmResolver) closeConfirmDialog(false);
  rememberOverlayFocus();
  el("#confirmTitle").textContent = title;
  el("#confirmMessage").textContent = message;
  const okBtn = el("#confirmOk");
  const cancelBtn = el("#confirmCancel");
  const closeBtn = el("#confirmClose");
  const wrap = el("#confirmInputWrap");
  const input = el("#confirmInput");
  const label = el("#confirmInputLabel");
  okBtn.textContent = confirmText;
  cancelBtn.textContent = cancelText;
  okBtn.className = danger ? "btn btn-danger" : "btn btn-primary";
  if (requireInput) {
    wrap.hidden = false;
    label.textContent = `请输入「${requireInput}」以确认：`;
    input.value = "";
    okBtn.disabled = true;
    input.oninput = () => { okBtn.disabled = input.value.trim() !== requireInput; };
  } else {
    wrap.hidden = true;
    input.value = "";
    input.oninput = null;
    okBtn.disabled = false;
  }
  setModalState("#confirmModal", true);
  return new Promise(resolve => {
    confirmResolver = resolve;
    okBtn.onclick = () => closeConfirmDialog(true);
    cancelBtn.onclick = () => closeConfirmDialog(false);
    closeBtn.onclick = () => closeConfirmDialog(false);
    modal.onclick = ev => { if (ev.target === modal) closeConfirmDialog(false); };
    setTimeout(() => {
      if (confirmResolver === resolve && !modal.contains(document.activeElement)) (requireInput ? input : okBtn)?.focus();
    }, 30);
  });
}

/* ------------------------------------------------------------ 初始化 */
async function boot() {
  const data = await api("/api/bootstrap");
  if (!ArchiveV2.core.validSnapshot(data)) { toast("无法连接本地服务，请确认 server.py 正在运行", true); return; }
  applySnapshot(data);
  S.seriesKinds = data.seriesKinds || {};
  S.seriesRoles = data.seriesRoles || {};
  refreshAudioCatalog();
  syncAudioDock(audioPlayer.snapshot());
  S.version = data.version || "未标注";
  S.versionFile = data.versionFile || "";
  S.versionStale = Boolean(data.versionStale);
  const sub = el("#brandSub");
  if (sub) sub.textContent = `PERSONAL ARCHIVE · ${versionText(S.version)}`;
  document.title = `娱乐档案 ${versionText(S.version)} · 个人档案馆`;
  setAppView("home", false);
  if (S.dataState === "corrupt") { backupManager.showCorrupt(data); return; }
  bindGlobal();
  if (data.exchangeIssue) toast(data.exchangeIssue, true);
  const exchangeStartup = backupManager.exchange.startup();
  ArchiveV2.settings.checkForUpdate({startup:true, exchangeStartup});
}

function refreshAudioCatalog() {
  audioPlayer.setCatalog(ArchiveV2.audio.playlist(S.works, S.series));
  updateAudioQueue();
}

function filteredAudioCatalog() {
  const query = musicSearch.trim().toLocaleLowerCase();
  return audioPlayer.catalog().filter(track => (musicCategory === "all" || track.category === musicCategory) &&
    (!query || [track.title, track.artist, track.workTitle].some(value => String(value || "").toLocaleLowerCase().includes(query))));
}

function syncAudioDock(state) {
  const dock = el("#audioMiniDock");
  if (!dock?.dataset) return;
  const isPlaying = state.state === "playing";
  const isBusyPlay = ["playing", "loading"].includes(state.state);
  const hasTrack = Boolean(state.track);
  const canStep = state.queueCount >= 2 && state.mode !== "immersive";
  const modeLabel = ({ global: "全局", immersive: "沉浸", playlist: "歌单" })[state.mode] || "音乐";
  dock.dataset.state = state.state || "empty";
  dock.dataset.playing = String(isPlaying);
  dock.dataset.hasTrack = String(hasTrack);
  const showPill = hasTrack && !audioDockCollapsed;
  dock.dataset.dockMode = showPill ? "pill" : "orb";
  const titleEl = dock.querySelector("[data-dock-title]");
  if (titleEl) titleEl.textContent = state.track?.title || "未选择歌曲";
  const metaEl = dock.querySelector("[data-dock-meta]");
  if (metaEl) {
    if (state.error) metaEl.textContent = state.error;
    else if (state.state === "blocked") metaEl.textContent = "点击播放以允许音乐";
    else if (state.state === "loading") metaEl.textContent = "正在加载…";
    else {
      const owner = state.track?.artist || state.track?.workTitle || "";
      metaEl.textContent = [modeLabel, owner].filter(Boolean).join(" · ") || "打开音乐列表";
    }
  }
  const toggleBtn = dock.querySelector('[data-dock-action="toggle"]');
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-label", isBusyPlay ? "暂停" : "播放");
    toggleBtn.title = isBusyPlay ? "暂停音乐" : "播放音乐";
    toggleBtn.disabled = state.mode === "immersive" && !state.target;
  }
  const prevBtn = dock.querySelector('[data-dock-action="previous"]');
  if (prevBtn) prevBtn.disabled = !canStep;
  const nextBtn = dock.querySelector('[data-dock-action="next"]');
  if (nextBtn) nextBtn.disabled = !canStep;
  const launch = el("#audioPlayerLaunch");
  if (launch) {
    launch.dataset.playing = String(isPlaying);
    launch.title = hasTrack ? `${state.track.title || "背景音乐"} · 点击展开播放条` : "打开音乐播放器";
    launch.setAttribute("aria-label", hasTrack ? `展开迷你音乐播放器：${state.track.title || "背景音乐"}` : "打开音乐播放器");
  }
}

function setAudioDockCollapsed(collapsed) {
  audioDockCollapsed = Boolean(collapsed);
  try { localStorage.setItem("grdag_audio_dock_collapsed", String(audioDockCollapsed)); } catch (_) {}
  syncAudioDock(audioPlayer.snapshot());
}

function updateAudioPlayerUI(state) {
  const bar = el("#audioPlayer");
  if (bar?.querySelector) {
    bar.dataset.playing = String(state.state === "playing");
    bar.querySelector("[data-player-title]").textContent = state.track?.title || "未选择歌曲";
    bar.querySelector("[data-player-artist]").textContent = state.track?.artist || state.track?.workTitle || "打开音乐列表";
    bar.querySelector("[data-player-status]").textContent = state.error || (state.state === "blocked" ? "点击播放以允许音乐" : state.state === "loading" ? "正在加载" : "");
    const toggle = bar.querySelector('[data-player-action="toggle"]');
    toggle.textContent = ["playing", "loading"].includes(state.state) ? "暂停" : "播放";
    toggle.setAttribute("aria-label", toggle.textContent);
    toggle.disabled = state.mode === "immersive" && !state.target;
    bar.querySelector('[data-player-action="previous"]').disabled = state.queueCount < 2 || state.mode === "immersive";
    bar.querySelector('[data-player-action="next"]').disabled = state.queueCount < 2 || state.mode === "immersive";
    bar.querySelector("[data-player-mode-label]").textContent = ({global:"全局", immersive:"沉浸", playlist:"歌单"})[state.mode] || "音乐";
    bar.querySelector("[data-player-volume]").value = Math.round(state.volume * 100);
    bar.querySelector("[data-player-volume-value]").textContent = `${Math.round(state.volume * 100)}%`;
  }
  elAll("[data-audio-mode]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.audioMode === state.mode)));
  const shuffle = el("#musicShuffle"); if (shuffle) shuffle.checked = state.shuffle;
  syncAudioDock(state);
  if (musicPlaylistOpen) renderAudioPlaylist();
}

function renderAudioPlaylist() {
  const box = el("#musicTrackList");
  if (!box?.dataset) return;
  const tracks = filteredAudioCatalog();
  const mode = audioPlayer.snapshot().mode;
  box.innerHTML = tracks.length ? tracks.map((track, index) => `<button type="button" class="music-track${audioPlayer.snapshot().track?.id === track.id ? " is-current" : ""}" data-audio-track="${esc(track.id)}">
    <span class="music-track-index">${String(index + 1).padStart(2, "0")}</span>
    <span class="music-track-copy"><strong>${esc(track.title)}</strong><small>${esc(track.artist || "未知演唱者")} · ${esc(track.workTitle)}</small></span>
    <span class="music-track-bind">${esc(track.workTitle)}</span>
  </button>`).join("") : `<p class="music-empty">${audioPlayer.catalog().length ? "没有匹配的歌曲" : "尚无已绑定音乐的作品"}</p>`;
  box.dataset.mode = mode;
  el("#musicCount").textContent = `${tracks.length} 首歌曲`;
}

function updateAudioQueue() {
  renderAudioPlaylist();
}

function openAudioPlaylist() {
  if (!modalIsOpen("#musicModal")) rememberOverlayFocus();
  musicPlaylistOpen = true;
  el("#musicShuffle").checked = audioPlayer.snapshot().shuffle;
  setModalState("#musicModal", true);
  elAll("[data-audio-mode]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.audioMode === audioPlayer.snapshot().mode));
  });
  renderAudioPlaylist();
  focusAfterRender("#musicSearch");
}

function closeAudioPlaylist() {
  if (!modalIsOpen("#musicModal")) return;
  musicPlaylistOpen = false;
  setModalState("#musicModal", false);
  restoreOverlayFocus();
}

function navigateAudioTrack(track) {
  if (!track?.workId) return toast("这首歌尚未绑定作品", true);
  ensureImmersive();
  if (immersiveView.isOpen()) immersiveView.playWork(track.workId);
  else immersiveView.open([track.workId], track.workId, "fullscreen", "音乐播放列表");
}

function updateUndoBtn() {
  const btn = el("#undoBtn");
  if (!btn) return;
  btn.disabled = !S.undoAvailable || S.dataState === "corrupt";
  btn.title = btn.disabled ? "没有可撤销的操作" : "撤销上一步";
}

async function doUndo() {
  if (!S.undoAvailable) return toast("没有可撤销的操作", true);
  const r = await api("/api/undo", { method: "POST", body: {} });
  if (!r.ok) return toast(r.error || "撤销失败", true);
  toast(`已撤销上一步，当前 ${r.works} 部作品`);
}

function refreshViews({changedCards, categoriesChanged = true, recordOnly = false} = {}) {
  if (S.currentSeriesId && !seriesById(S.currentSeriesId)) closeDrawer();
  if (!recordOnly) {
    refreshAudioCatalog();
    syncAudioDock(audioPlayer.snapshot());
  }
  const ctx = el("#topbarContext");
  if (ctx) ctx.textContent = topbarContextText(S.view);
  if (categoriesChanged) ArchiveV2.collection?.sidebar();
  renderCurrentView(changedCards, categoriesChanged);
  refreshLocalSearch?.();
  if (S.currentSeriesId) {
    S.seriesRating = seriesById(S.currentSeriesId)?.rating ?? 8;
    renderSeriesDrawer();
  }
  if (immersiveView) immersiveView.refresh();
}

function renderCurrentView(changedCards, categoriesChanged = true) {
  if (S.view === "home") return renderHome();
  if (S.view !== "archive") return ArchiveV2.collection?.render(S.view);
  if (categoriesChanged) {
    renderTabs();
    renderStatusChips();
  }
  renderStats();
  renderWall(changedCards);
}

const CAT_LABEL_FALLBACK = { anime: "动漫", manga: "漫画", game: "游戏", novel: "网文", book: "出版书", movie: "影视剧", shortdrama: "短剧" };
function catLabel(key) {
  const c = S.categories.find(x => x.key === key);
  return c ? c.label : (CAT_LABEL_FALLBACK[key] || key);
}
function statusLabel(work) {
  const cat = S.categories.find(c => c.key === work.category);
  return (cat && cat.statuses[work.status]) || GENERIC_STATUS[work.status] || "未开始";
}
function genericLabel(key) {
  return GENERIC_STATUS[key] || key;
}

/* ------------------------------------------------------------ 筛选与墙 */
function renderTabs() {
  const counts = { all: S.works.length };
  CAT_ORDER.forEach(k => counts[k] = 0);
  S.works.forEach(w => { counts[w.category] = (counts[w.category] || 0) + 1; });
  const tabs = [["all", "全部"]].concat(CAT_ORDER.map(k => [k, catLabel(k)]));
  el("#tabs").innerHTML = tabs.map(([k, label]) =>
    `<button class="tab ${S.filters.cat === k ? "active" : ""}" data-cat="${k}" aria-pressed="${S.filters.cat === k}">${esc(label)}<span class="count">${counts[k] || 0}</span></button>`
  ).join("");
  elAll("#tabs .tab").forEach(b => b.onclick = () => {
    S.filters.cat = b.dataset.cat;
    S.filters.status = "all";
    renderTabs(); renderStatusChips(); renderWall();
    ArchiveV2.collection?.sidebar();
  });
}

function renderStatusChips() {
  const keys = ["all", "active", "completed", "planned", "paused", "dropped", "not_started"];
  const cat = S.filters.cat;
  const labels = { all: "全部状态" };
  keys.slice(1).forEach(k => labels[k] = cat === "all" ? genericLabel(k) : ((S.categories.find(c => c.key === cat) || {}).statuses || GENERIC_STATUS)[k]);
  el("#statusChips").innerHTML = keys.map(k =>
    `<button class="chip ${S.filters.status === k ? "active" : ""}" data-status="${k}" aria-pressed="${S.filters.status === k}">${esc(labels[k])}</button>`
  ).join("");
  elAll("#statusChips .chip").forEach(b => b.onclick = () => {
    S.filters.status = b.dataset.status;
    renderStatusChips(); renderWall();
  });
}

function visibleWorks() {
  return localSearch.visibleWorks(S.works, S.filters);
}

function seriesNameOf(w) { const s = w.primarySeriesId ? seriesById(w.primarySeriesId) : null; return s ? s.name : ""; }

function wallCard(item) {
  if (item.type === "series") return ArchiveV2.cards.seriesCard(item.entity, item);
  const work = item.entity;
  return ArchiveV2.cards.workCard(work, {
    category: catLabel(work.category), status: statusLabel(work), series: seriesNameOf(work),
  });
}

// 一组包含若干完整行，避免 Edge 为数千个独立的屏外区域逐一计算布局。
function groupWallCards(wall, cards, columns) {
  const groups = document.createDocumentFragment();
  const batchSize = columns * 10;
  for (let start = 0; start < cards.length; start += batchSize) {
    const group = document.createElement("div");
    group.className = "exhibit-batch";
    group.dataset.columns = columns;
    const batch = cards.slice(start, start + batchSize);
    group.style.setProperty("--rows", Math.ceil(batch.length / columns));
    if (typeof batch[0] === "string") group.innerHTML = batch.join("");
    else group.append(...batch);
    groups.append(group);
  }
  wall.replaceChildren(groups);
}

function renderWall(changedCards) {
  const wall = el("#wall");
  const list = visibleWorks();
  const items = ArchiveV2.core.exhibitionItems(list, S.series, S.filters, seriesIndex);
  // 排序或筛选变化会移动卡片，顺序一致时只替换受影响的节点，保留其他封面。
  const cards = changedCards && wall.querySelectorAll(".exhibit-work, .exhibit-series");
  if (cards && items.length && cards.length === items.length && items.every((item, i) =>
    cards[i].dataset[item.type === "series" ? "sid" : "id"] === item.entity.id)) {
    items.forEach((item, i) => {
      if (changedCards.has(item.entity.id)) cards[i].outerHTML = wallCard(item);
    });
    return;
  }
  const hasSeries = items.some(item => item.type === "series");
  wall.className = "wall exhibit-grid" + (hasSeries ? " has-series" : "");
  const columns = !hasSeries && items.length >= 100 ? measureWall(wall) : 0;
  if (!items.length) {
    wall.innerHTML = `<div class="empty">${ICONS.archive}<div>${S.works.length ? "当前筛选下没有作品" : "档案还是空的。点右上角「添加作品」，从 Bangumi / 豆瓣 / 微信读书 / Steam 拉取信息，或粘贴链接自动填写。"}</div></div>`;
  } else if (columns) {
    groupWallCards(wall, items.map(wallCard), columns);
  } else {
    wall.innerHTML = items.map(wallCard).join("");
  }
  ArchiveV2.cards.bindWall(wall, {
    openWork: openCurrentWork,
    openSeries: openCurrentSeries,
    openImmersive, openSeriesImmersive,
  });
  el("#enterExhibit").disabled = !list.length;
  if (!columns) applyWallDensity();
  requestAnimationFrame(() => {
    if (wall.isConnected) applyWallDensity();
  });
}

function openImmersive(id = null, surface = "overlay") {
  const list = visibleWorks();
  const entities = ArchiveV2.core.exhibitionItems(list, S.series, S.filters, seriesIndex).map(item => ({ type: item.type, id: item.entity.id }));
  if (!entities.length) return toast("当前筛选下没有可浏览的作品");
  const selected = id ? entities.find(item => item.id === id) : entities[0];
  const current = selected || entities[0];
  ensureImmersive();
  if (current.type === "series") {
    const filtered = S.filters.cat !== "all" || S.filters.status !== "all" || S.filters.time !== "all" || S.filters.q.trim();
    immersiveView.openSeries(current.id, surface, filtered ? list.filter(work => work.primarySeriesId === current.id).map(work => work.id) : null, entities);
  } else {
    const workIds = entities.filter(item => item.type === "work").map(item => item.id);
    immersiveView.open(workIds, current.id, surface, "全部作品", entities);
  }
}

function openSeriesImmersive(id, surface = "overlay") {
  if (!seriesById(id)) return;
  if (el("#seriesManager")?.classList.contains("show")) closeDrawer();
  ensureImmersive();
  if (S.view === "archive" || (S.view === "home" && surface === "fullscreen")) {
    const list = visibleWorks();
    const entities = ArchiveV2.core.exhibitionItems(list, S.series, S.filters, seriesIndex).map(item => ({ type: item.type, id: item.entity.id }));
    const flat = S.view === "archive" && S.filters.group === "flat" && entities.length > 0;
    if (flat || entities.some(item => item.type === "series" && item.id === id)) {
      const filtered = S.filters.cat !== "all" || S.filters.status !== "all" || S.filters.time !== "all" || S.filters.q.trim();
      return immersiveView.openSeries(id, surface, filtered ? list.filter(work => work.primarySeriesId === id).map(work => work.id) : null, entities);
    }
    if (S.view === "home" && surface === "fullscreen") {
      const homeQueue = activeHomeWorks();
      const queue = homeQueue.map(work => ({type:"work",id:work.id}));
      if (queue.length) return immersiveView.openSeries(id, surface, null, queue);
    }
  }
  immersiveView.openSeries(id, surface);
}

function ensureImmersive() {
  if (!immersiveView) {
    immersiveView = ArchiveV2.immersive.create({
      root: el("#immersiveRoot"), getWork: findWork, getWorks: () => S.works,
      getSeries: seriesById, getSeriesLinks: work => (work.seriesLinks || []).map(link => ({id:link.id,name:seriesById(link.id)?.name || "（系列已删除）",role:S.seriesRoles[link.role] || link.role})),
      openEdit: openImmersiveEdit,
      onManageSeries: id => openSeries(id),
      getBackgroundSettings: () => S.settings || {},
      onRateWork: async (id, score, reason) => {
        const result = await api(`/api/works/${id}/rating`, { method: "POST", body: { score, reason } });
        if (!result.ok) return toast(result.error || "评分保存失败", true);
        toast("评分已记录");
      },
      onAddExperience: async (id, experience) => {
        const result = await api(`/api/works/${id}/experience`, { method: "POST", body: experience });
        if (!result.ok) { toast(result.error || "经历添加失败", true); return false; }
        toast("经历已添加");
        return true;
      },
      onEditExperience: (id, experienceId) => openExperienceEditor("works", id, experienceId),
      onDeleteExperience: async (id, experienceId) => {
        if (!experienceId) return;
        const result = await api(`/api/works/${id}/experience/${encodeURIComponent(experienceId)}`, { method: "DELETE" });
        if (!result.ok) return toast(result.error || "经历删除失败", true);
        toast("经历已删除", false, { undo: true });
      },
      onAddUserField: async (id, key, value) => {
        const work = findWork(id), name = key.trim(), text = value.trim();
        if (!work || !name || !text) return toast("字段名和值都要填写", true);
        const result = await api(`/api/works/${id}`, { method: "PATCH", body: { userFields: [...(work.userFields || []), { key: name, value: text }] } });
        if (!result.ok) return toast(result.error || "字段添加失败", true);
        toast("字段已添加");
      },
      onDeleteWork: async id => {
        const work = findWork(id);
        if (!work) return;
        const ok = await confirmDialog({
          title: "删除作品",
          message: `确定删除《${work.title}》？该作品的评分与经历记录会一起删除。`,
          confirmText: "删除作品",
          danger: true,
        });
        if (!ok) return;
        const result = await api(`/api/works/${id}`, { method: "DELETE" });
        if (!result.ok) return toast(result.error || "删除失败", true);
        toast("作品已删除", false, { undo: true });
      },
      onOpenSeries: id => immersiveView?.enterRelatedSeries(id),
      notify: toast,
      getLabels: work => ({ category: catLabel(work.category), status: statusLabel(work), series: seriesNameOf(work),
        statusOptions: (S.categories.find(category => category.key === work.category) || {}).statuses || GENERIC_STATUS,
        recordStatus: status => ((S.categories.find(category => category.key === work.category) || {}).statuses || GENERIC_STATUS)[status] || status }),
      mainRoots: () => [el("#topbar"), el("#appSidebar"), el("#sidebarScrim"), el(".skip-link"), el("#syncNotice"), el("#homeView"), el("#archiveView"), el("#seriesView")].filter(Boolean),
      captureOrigin: workId => {
        const active = document.activeElement;
        if (S.view === "series") {
          const tile = elAll("#seriesCollection [data-collection-series]").find(card => card.dataset.collectionSeries === workId);
          return { view: S.view, scrollY: window.scrollY, seriesTileId: tile?.dataset.collectionSeries, offset: tile?.getBoundingClientRect().top };
        }
        if (S.view === "home") {
          const button = active.closest('[data-home-action="immersive"], [data-collection-work]');
          return { view: S.view, scrollY: window.scrollY, focusId: active.id, workId,
            fromHistory: !!button?.dataset.collectionWork, offset: button?.getBoundingClientRect().top };
        }
        const cards = elAll("#wall .card, #wall .series-card");
        const work = findWork(workId);
        const anchor = active.closest(".card, .series-card") || cards.find(card =>
          card.dataset.id === workId || card.dataset.sid === workId || card.dataset.sid === work?.primarySeriesId);
        return { view: S.view, scrollY: window.scrollY, focusId: active.id,
          workId: anchor?.dataset.id, seriesId: anchor?.dataset.sid, offset: anchor?.getBoundingClientRect().top };
      },
      restoreOrigin: saved => requestAnimationFrame(() => {
        if (!saved) return;
        if (S.view !== saved.view) setAppView(saved.view || "archive", false);
        let anchor;
        if (saved.view === "series") {
          anchor = elAll("#seriesCollection [data-collection-series]").find(card => card.dataset.collectionSeries === saved.seriesTileId);
        } else if (saved.view === "home") {
          const selector = saved.fromHistory ? "[data-collection-work]" : '[data-home-action="immersive"]';
          anchor = elAll(selector, el("#homeView")).find(button =>
            (button.dataset.homeId || button.dataset.collectionWork) === saved.workId);
        } else {
          anchor = elAll("#wall .card, #wall .series-card").find(card =>
            saved.workId ? card.dataset.id === saved.workId : saved.seriesId && card.dataset.sid === saved.seriesId);
        }
        if (anchor && saved.offset != null) window.scrollTo(0, window.scrollY + anchor.getBoundingClientRect().top - saved.offset);
        else window.scrollTo(0, saved.scrollY);
        const target = (saved.focusId && document.getElementById(saved.focusId)) ||
          anchor || el(saved.view === "series" ? '#seriesCollection [aria-pressed="true"]' : saved.view === "home" ? "#homeView [data-home-action]" : "#enterExhibit");
        target?.focus({ preventScroll: true });
      }),
    });
  }
}

function renderStats() {
  const rated = S.works.filter(w => w.rating != null);
  const avg = rated.length ? (rated.reduce((s, w) => s + w.rating, 0) / rated.length) : null;
  const active = S.works.filter(w => w.status === "active").length;
  el("#stats").innerHTML = [
    `<span><b>${S.works.length}</b>部作品</span>`,
    S.series.length ? `<span><b>${S.series.length}</b>个系列</span>` : "",
    `<span><b>${rated.length}</b>部已评分</span>`,
    avg != null ? `<span><b>${avg.toFixed(2)}</b>平均分</span>` : "",
    `<span><b>${active}</b>部进行中</span>`,
  ].join("");
}

/* ------------------------------------------------------------ 首页进行中作品 */
let homeHiddenDraft = null;

function activeHomeWorks() {
  return ArchiveV2.homeFeed.activeWorks(S.works, S.settings?.home_hidden_work_ids);
}

function homeRecentRecord(work) {
  const records = work.experiences || [];
  const current = work.currentExperienceId && records.find(entry => entry.id === work.currentExperienceId);
  return current || records.at(-1) || null;
}

function renderHome() {
  ArchiveV2.collection?.home();
}

function topbarContextText(view) {
  const titles = ArchiveV2.collection?.headings || { home: "正在进行", archive: "作品库" };
  if (view === "home") {
    const n = activeHomeWorks().length;
    return n ? `正在进行 · ${n} 部在看` : "正在进行";
  }
  if (view === "archive") return `作品库 · 共 ${S.works.length} 部`;
  if (view === "series") return `系列宇宙 · ${S.series.length} 个系列`;
  return titles[view] || "正在进行";
}

function setAppView(view, scroll = true) {
  const titles = ArchiveV2.collection?.headings || {home:"正在进行",archive:"作品库"};
  S.view = Object.hasOwn(titles, view) ? view : "home";
  const shell = el("#appShell");
  if (shell) shell.dataset.view = S.view;
  for (const key of Object.keys(titles)) {
    const section = el(`#${key}View`);
    if (section) section.hidden = S.view !== key;
  }
  document.documentElement.dataset.homeSnap = "false";
  const ctx = el("#topbarContext");
  if (ctx) ctx.textContent = topbarContextText(S.view);
  const drop = el("#searchDropdown");
  if (drop) drop.hidden = true;
  elAll("[data-app-nav]").forEach(button => {
    const current = button.dataset.appNav === S.view;
    if (current) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  ArchiveV2.collection?.sidebar();
  renderCurrentView();
  closeSidebar();
  if (scroll) window.scrollTo({ top: 0, behavior: "auto" });
}

function openHomeImmersive(id) {
  const list = activeHomeWorks();
  const currentId = id || list[0]?.id;
  if (!currentId || !list.some(work => work.id === currentId)) return toast("首页没有可浏览的进行中作品");
  ensureImmersive();
  immersiveView.open(list.map(work => work.id), currentId, "fullscreen", "正在进行", list.map(work => ({type:"work",id:work.id})));
}

function renderHiddenWorksManager() {
  const body = el("#hiddenWorksBody");
  if (!body) return;
  const hidden = ArchiveV2.homeFeed.normalizeHidden(homeHiddenDraft || []);
  const active = ArchiveV2.homeFeed.sortRecent(S.works.filter(work => work.status === "active"));
  const inactiveHidden = ArchiveV2.homeFeed.hiddenWorks(S.works, hidden).filter(work => work.status !== "active");
  body.innerHTML = `<div class="home-manager-group"><h3>首页展示</h3><p class="muted-note">取消勾选的进行中作品会从首页隐藏，作品状态和展厅内容不变。</p>${active.length ? active.map(work => `<label class="home-manager-row"><span class="home-manager-title">${esc(work.title)}</span><small>${esc(catLabel(work.category))}</small><input type="checkbox" data-home-visible="${esc(work.id)}" ${hidden.includes(work.id) ? "" : "checked"}><span class="home-checkmark"></span></label>`).join("") : `<div class="muted-note">当前没有进行中的作品。</div>`}</div>
    <div class="home-manager-group"><h3>已隐藏的非进行中作品</h3>${inactiveHidden.length ? inactiveHidden.map(work => `<div class="home-manager-row"><span class="home-manager-title">${esc(work.title)}</span><small>${esc(statusLabel(work))}</small><button class="btn btn-sm" data-home-restore="${esc(work.id)}">移出隐藏名单</button></div>`).join("") : `<div class="muted-note">没有已隐藏的非进行中作品。</div>`}</div>`;
  elAll("[data-home-visible]", body).forEach(input => input.onchange = () => {
    homeHiddenDraft = ArchiveV2.homeFeed.setHidden(homeHiddenDraft, input.dataset.homeVisible, !input.checked);
  });
  elAll("[data-home-restore]", body).forEach(button => button.onclick = () => {
    homeHiddenDraft = ArchiveV2.homeFeed.setHidden(homeHiddenDraft, button.dataset.homeRestore, false);
    renderHiddenWorksManager();
  });
}

function openHomeManager() {
  if (!modalIsOpen("#hiddenWorksModal")) rememberOverlayFocus();
  homeHiddenDraft = ArchiveV2.homeFeed.normalizeHidden(S.settings?.home_hidden_work_ids);
  renderHiddenWorksManager();
  setModalState("#hiddenWorksModal", true);
  focusAfterRender("#hiddenWorksClose");
}

function closeHomeManager() {
  if (!modalIsOpen("#hiddenWorksModal")) return;
  homeHiddenDraft = null;
  setModalState("#hiddenWorksModal", false);
  restoreOverlayFocus();
}

async function saveHomeManager() {
  const hidden = ArchiveV2.homeFeed.normalizeHidden(homeHiddenDraft);
  const button = el("#hiddenWorksSave");
  button.disabled = true;
  try {
    const result = await api("/api/settings", { method: "POST", body: { home_hidden_work_ids: hidden } });
    if (!result.ok) return toast(result.error || "首页设置保存失败", true);
    closeHomeManager();
    toast("首页作品设置已保存");
  } finally { button.disabled = false; }
}

function syncSidebarToggle() {
  const mobile = window.matchMedia("(max-width: 900px)").matches;
  const expanded = mobile ? document.body.classList.contains("sidebar-open") : document.documentElement.dataset.sidebarCollapsed !== "true";
  const label = expanded ? (mobile ? "关闭导航" : "收起导航") : "打开导航";
  const button = el("#sidebarToggle");
  button.setAttribute("aria-expanded", String(expanded));
  button.setAttribute("aria-label", label);
  button.title = label;
}

function toggleSidebar() {
  if (window.matchMedia("(max-width: 900px)").matches) {
    if (document.body.classList.contains("sidebar-open")) closeSidebar();
    else openSidebar();
    return;
  }
  const collapsed = document.documentElement.dataset.sidebarCollapsed !== "true";
  document.documentElement.dataset.sidebarCollapsed = String(collapsed);
  try { localStorage.setItem("grdag_sidebar_collapsed", String(collapsed)); } catch (_) { /* 本次收起状态仍然生效。 */ }
  syncSidebarToggle();
  applyWallDensity();
}

function openSidebar() {
  document.body.classList.add("sidebar-open");
  el("#sidebarScrim").hidden = false;
  syncSidebarToggle();
  focusAfterRender("#navHome");
}

function closeSidebar() {
  document.body.classList.remove("sidebar-open");
  el("#sidebarScrim").hidden = true;
  syncSidebarToggle();
}

async function setHomeWorkHidden(id, shouldHide, button) {
  if (button) button.disabled = true;
  const current = ArchiveV2.homeFeed.normalizeHidden(S.settings?.home_hidden_work_ids);
  const home_hidden_work_ids = ArchiveV2.homeFeed.setHidden(current, id, shouldHide);
  try {
    const result = await api("/api/settings", { method: "POST", body: { home_hidden_work_ids } });
    if (!result.ok) return toast(result.error || "首页设置保存失败", true);
    toast(shouldHide ? "已从首页隐藏，可在管理中恢复" : "作品已显示在首页");
  } finally { if (button) button.disabled = false; }
}

function handleHomeAction(event) {
  const button = event.target.closest("[data-home-action]");
  if (!button) return;
  const action = button.dataset.homeAction, id = button.dataset.homeId;
  if (action === "immersive") openHomeImmersive(id);
  else if (action === "hide" && id) setHomeWorkHidden(id, true, button);
  else if (action === "manage") openHomeManager();
  else if (action === "archive") setAppView("archive");
  else if (action === "add") openAdd();
}

function openCurrentWork(id) {
  if (!findWork(id)) return;
  if (el("#seriesManager")?.classList.contains("show")) closeDrawer();
  ensureImmersive();
  if (immersiveView.isOpen()) return immersiveView.playWork(id);
  const list = S.view === "home" ? activeHomeWorks() :
    S.view === "archive" ? visibleWorks() : S.works;
  const works = list.some(work => work.id === id) ? list : [findWork(id), ...list];
  const entities = S.view !== "archive" ? works.map(work => ({type:"work",id:work.id})) :
    ArchiveV2.core.exhibitionItems(works, S.series, S.filters, seriesIndex).map(item => ({type:item.type,id:item.entity.id}));
  const focused = entities.find(item => item.id === id);
  if (focused?.type === "series") return immersiveView.openSeries(id, "fullscreen", null, entities);
  immersiveView.open(entities.filter(item => item.type === "work").map(item => item.id), id, "fullscreen", S.view === "archive" ? "全部作品" : (ArchiveV2.collection?.headings[S.view] || "正在进行"), entities);
}

function openCurrentSeries(id) {
  if (!seriesById(id)) return;
  openSeriesImmersive(id, "fullscreen");
}

/* ------------------------------------------------------------ 系列管理面板 */
const overlayFocusStack = [];
function rememberOverlayFocus() {
  const a = document.activeElement;
  // 触发按钮已禁用或被重绘时也要占一层，避免关闭确认框误弹出父层的焦点。
  overlayFocusStack.push(a && a !== document.body ? a : null);
}
function restoreOverlayFocus() {
  const a = overlayFocusStack.pop();
  if (a && document.contains(a)) a.focus({ preventScroll: true });
}
function setSeriesManagerState(open) {
  const drawer = el("#seriesManager"), backdrop = el("#seriesManagerBackdrop");
  if (drawer) { drawer.classList.toggle("show", open); drawer.setAttribute("aria-hidden", open ? "false" : "true"); }
  if (backdrop) { backdrop.classList.toggle("show", open); backdrop.setAttribute("aria-hidden", open ? "false" : "true"); }
}
function focusAfterRender(sel) {
  requestAnimationFrame(() => { const t = el(sel); if (t) t.focus({ preventScroll: true }); });
}

const seriesUi = {
  sid: null,
  tab: "members",
  pickerQ: "",
  pickerCat: "all",
  pickerRole: "main",
  pickerSelected: new Set(),
};

function openSeries(sid, keepFocus = false) {
  const s = seriesById(sid);
  if (!s) return;
  if (seriesUi.sid !== sid) {
    seriesUi.sid = sid;
    seriesUi.tab = "members";
    seriesUi.pickerQ = "";
    seriesUi.pickerCat = "all";
    seriesUi.pickerRole = "main";
    seriesUi.pickerSelected = new Set();
  }
  const wasOpen = el("#seriesManager").classList.contains("show");
  if (!wasOpen && !keepFocus) rememberOverlayFocus();
  S.currentSeriesId = sid;
  S.seriesRating = s.rating == null ? 8 : s.rating;
  setSeriesManagerState(true);
  renderSeriesDrawer();
  if (!wasOpen) focusAfterRender("#seriesManagerClose");
}

function closeDrawer() {
  if (!el("#seriesManager").classList.contains("show")) return;
  ArchiveV2.bgmEditor.stop(el('#seriesManager'));
  restoreOverlayFocus();
  setSeriesManagerState(false);
  S.currentSeriesId = null;
}

function sparkline(history) {
  if (!history || history.length < 2) return "";
  const n = history.length;
  const W = 320, H = 64, pad = 8;
  const x = i => pad + (i * (W - pad * 2)) / (n - 1);
  const y = v => H - pad - (Math.max(0, Math.min(10, v)) / 10) * (H - pad * 2);
  let d = "";
  history.forEach((h, i) => { d += `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(h.score).toFixed(1)} `; });
  const dots = history.map((h, i) => `<circle class="spark-dot" cx="${x(i).toFixed(1)}" cy="${y(h.score).toFixed(1)}" r="2.6"/>`).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="评分变化趋势">
    <line class="spark-base" x1="${pad}" y1="${y(5)}" x2="${W - pad}" y2="${y(5)}"/>
    <path class="spark-line" d="${d}" fill="none"/>
    ${dots}
  </svg>`;
}

function renderSeriesDrawer() {
  const s = seriesById(S.currentSeriesId);
  if (!s) return;
  if (seriesUi.sid !== s.id) {
    seriesUi.sid = s.id;
    seriesUi.tab = "members";
    seriesUi.pickerQ = "";
    seriesUi.pickerCat = "all";
    seriesUi.pickerRole = "main";
    seriesUi.pickerSelected = new Set();
  }
  const hist = s.ratingHistory || [];
  const exps = (s.experiences || []).slice().reverse();
  const coverSrc = s.coverUrl || (s.members.find(m => m.coverUrl) || {}).coverUrl || "";
  el("#seriesManagerHead").innerHTML = `
    <div class="series-manager-cover${coverSrc ? " has-cover" : ""}">
      <div class="cover-fallback"><span>系列</span></div>
      ${coverSrc ? `<img src="${esc(coverSrc)}" alt="">` : ""}
    </div>
    <div style="min-width:0;flex:1">
      <h2 class="series-manager-title" id="seriesManagerTitle">${esc(s.name)}</h2>
      <div class="series-manager-sub">${esc([s.kindLabel, s.yearRange, s.memberCount ? `${s.memberCount} 部作品` : "空系列",
        ...(s.creators || []).map(c => c.role + " " + c.name)].filter(Boolean).join(" · "))}</div>
      <div class="series-manager-tags">
        <span class="pill" data-status="${s.baseStatus}">${esc(s.baseStatusLabel)}</span>
        ${(s.tags || []).slice(0, 6).map(t => `<span class="tag">${esc(t)}</span>`).join("")}
        <button type="button" class="btn btn-sm" id="seriesEnterExhibit">沉浸浏览 ↗</button>
      </div>
    </div>
    <button class="icon-btn series-manager-close" id="seriesManagerClose" title="关闭" aria-label="关闭系列管理">${ICONS.close}</button>`;

  const body = el("#seriesManagerBody");
  const pct = s.memberCount ? Math.round((s.completedCount / s.memberCount) * 100) : 0;
  const pickList = S.works.filter(w => !(w.seriesLinks || []).some(l => l.id === s.id));
  const pickIds = new Set(pickList.map(w => w.id));
  for (const id of [...seriesUi.pickerSelected]) {
    if (!pickIds.has(id)) seriesUi.pickerSelected.delete(id);
  }
  const activeTab = ["members", "rating", "info"].includes(seriesUi.tab) ? seriesUi.tab : "members";

  const html = [];
  /* 顶部紧凑概览条 */
  html.push(`<div class="series-overview-strip">
    <div class="prog"><div class="prog-bar" style="width:${pct}%"></div><span>已完成 ${esc(s.progress)}</span></div>
    <div class="series-stat-pills">
      <span>成员 <b>${s.memberCount}</b></span>
      <span>已完成 <b>${s.completedCount}</b></span>
      <span>进行中 <b>${s.activeCount}</b></span>
      <span>成员均分 <b>${s.avgRating != null ? `${fmtScore(s.avgRating)}（${s.ratedCount}/${s.memberCount}）` : "暂无"}</b></span>
      <span>系列评分 <b>${s.rating != null ? fmtScore(s.rating) : "未评"}</b></span>
      ${s.yearRange ? `<span>年代 <b>${esc(s.yearRange)}</b></span>` : ""}
      ${s.catMix.length ? `<span>分布 <b>${esc(s.catMix.map(c => `${c.label} ${c.count}`).join(" · "))}</b></span>` : ""}
    </div>
    ${s.summary ? `<div class="series-overview-summary" title="${esc(s.summary)}">${esc(s.summary)}</div>` : ""}
  </div>`);

  /* 3 标签页切换 */
  html.push(`<div class="seg series-tabs" role="tablist" aria-label="系列管理分区">
    <button type="button" role="tab" class="${activeTab === "members" ? "on" : ""}" aria-selected="${activeTab === "members"}" data-series-tab="members">成员管理 (${s.memberCount})</button>
    <button type="button" role="tab" class="${activeTab === "rating" ? "on" : ""}" aria-selected="${activeTab === "rating"}" data-series-tab="rating">评分与历程</button>
    <button type="button" role="tab" class="${activeTab === "info" ? "on" : ""}" aria-selected="${activeTab === "info"}" data-series-tab="info">系列资料与视听</button>
  </div>`);

  /* 面板一：成员管理 */
  html.push(`<div class="series-panel" data-series-panel="members" ${activeTab !== "members" ? "hidden" : ""}>
    <section class="section">
      <div class="section-head"><h3>系列成员</h3><div class="line"></div><span class="hint">可直接改角色、调顺序、点击看作品</span></div>
      ${s.members.length ? `<div class="member-list">${s.members.map((m, idx) => `
        <div class="member-row" data-wid="${m.id}" tabindex="0" role="button" aria-label="查看成员《${esc(m.title)}》">
          <span class="member-order">${String(idx + 1).padStart(2, "0")}</span>
          <div class="mr-cover${m.coverUrl ? " has-cover" : ""}">
            <div class="cover-fallback"><span>${esc(catLabel(m.category))}</span></div>
            ${m.coverUrl ? `<img src="${esc(m.coverUrl)}" loading="lazy" decoding="async" alt="">` : ""}
          </div>
          <div class="mr-main">
            <div class="mr-title">${esc(m.title)}</div>
            <div class="mr-meta">${esc([catLabel(m.category), m.year].filter(Boolean).join(" · "))}</div>
          </div>
          <select class="member-role-select mini" data-msrole="${m.id}" aria-label="修改 ${esc(m.title)} 在系列中的定位">
            ${Object.entries(S.seriesRoles).map(([k, v]) => `<option value="${k}" ${m.role === k ? "selected" : ""}>${esc(v)}</option>`).join("")}
          </select>
          <span class="pill" data-status="${m.status}">${esc(m.statusLabel)}</span>
          <span class="mr-score ${m.rating == null ? "none" : ""}">${m.rating == null ? "—" : fmtScore(m.rating)}</span>
          <div class="member-actions">
            <button type="button" class="btn btn-xs" data-msmove="-1" data-wid="${m.id}" title="上移" aria-label="上移 ${esc(m.title)}" ${idx === 0 ? "disabled" : ""}>↑</button>
            <button type="button" class="btn btn-xs" data-msmove="1" data-wid="${m.id}" title="下移" aria-label="下移 ${esc(m.title)}" ${idx === s.members.length - 1 ? "disabled" : ""}>↓</button>
            <button type="button" class="btn btn-xs" data-msdel="${m.id}">移出</button>
          </div>
        </div>`).join("")}</div>` : `<div class="muted-note">还没有成员。用下方搜索勾选框把已有作品批量加进来。</div>`}
    </section>

    <section class="section member-picker">
      <div class="section-head"><h3>批量添加成员</h3><div class="line"></div><span class="hint" id="memberPickCount">可选 ${pickList.length} 部</span></div>
      <div class="member-picker-filters">
        <input id="memberPickerSearch" value="${esc(seriesUi.pickerQ)}" placeholder="按标题 / 原名 / 标签筛选不在本系列的作品…" autocomplete="off">
        <select id="memberPickerCat" class="mini" aria-label="按分类筛选可选作品">
          <option value="all" ${seriesUi.pickerCat === "all" ? "selected" : ""}>全部分类</option>
          ${CAT_ORDER.map(k => `<option value="${k}" ${seriesUi.pickerCat === k ? "selected" : ""}>${esc(catLabel(k))}</option>`).join("")}
        </select>
      </div>
      <div class="member-picker-list" id="memberPickerList"></div>
      <div class="member-picker-actions">
        <button type="button" class="btn btn-xs" id="memberSelectAll">全选当前筛选</button>
        <button type="button" class="btn btn-xs" id="memberClearSel">清空选择</button>
        <div class="member-picker-spacer"></div>
        <select id="memberRole" class="mini" aria-label="加入后的角色定位">${Object.entries(S.seriesRoles).map(([k, v]) => `<option value="${k}" ${k === seriesUi.pickerRole ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        <button type="button" class="btn btn-primary btn-sm" id="memberAdd" disabled>批量加入 (0)</button>
      </div>
    </section>
  </div>`);

  /* 面板二：评分与历程 */
  html.push(`<div class="series-panel" data-series-panel="rating" ${activeTab !== "rating" ? "hidden" : ""}>
    <section class="section">
      <div class="section-head"><h3>系列评分</h3><div class="line"></div><span class="hint">独立于成员评分</span></div>
      <div class="rating-top">
        <div class="rating-big ${s.rating == null ? "none" : ""}">${s.rating == null ? "未评分" : fmtScore(s.rating)}</div>
        <div class="rating-meta">${hist.length ? `共修改 ${hist.length} 次` : "还没有系列评分"}<br>10 分制，0.5 步进</div>
      </div>
      <div class="rating-controls">
        <input type="range" id="sRatingRange" min="0" max="10" step="0.5" value="${S.seriesRating}">
        <div class="score-num" id="sRatingNum">${fmtScore(S.seriesRating)}</div>
      </div>
      <div class="rating-controls">
        <input class="reason" id="sRatingReason" placeholder="本次修改原因（可选）">
        <button class="btn btn-primary btn-sm" id="sRatingSave">记录评分</button>
      </div>
      ${sparkline(hist)}
      ${hist.length ? `<div class="history">${hist.slice().reverse().map(h => `
        <div class="history-row">
          <div class="t">${esc((h.at || h.date || "").replace("T", " ").slice(0, 16))}</div>
          <div class="delta">${h.prev == null ? "初评" : `<span class="${h.score >= h.prev ? "up" : "down"}">${fmtScore(h.prev)} → </span>`}<b>${fmtScore(h.score)}</b></div>
          <div class="r" title="${esc(h.reason || "")}">${esc(h.reason || "")}</div>
        </div>`).join("")}</div>` : ""}
    </section>

    <section class="section">
      <div class="section-head"><h3>系列经历</h3><div class="line"></div><span class="hint">跨作品的整体记录</span></div>
      <div class="exp-form">
        <input type="date" id="sExpDate" value="${ArchiveV2.localSearch.localCalendarDate(new Date())}">
        <select id="sExpStatus"><option value="">（不设状态）</option>${Object.entries(GENERIC_STATUS).filter(([k]) => k !== "not_started").map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>
        <textarea id="sExpText" placeholder="如：开始补这个系列 / 先把正传打完（可空）"></textarea>
        <button class="btn btn-sm" id="sExpAdd">添加</button>
      </div>
      ${exps.length ? `<div class="timeline">${exps.map(e => `
        <div class="tl-item" ${e.status ? `data-status="${e.status}"` : ""}>
          <div class="tl-head">
            <span class="d">${esc(e.date || "")}</span>
            ${e.status ? `<span class="pill" data-status="${e.status}">${esc(genericLabel(e.status))}</span>` : ""}
            <button type="button" class="tl-edit" data-sedit="${esc(e.id)}">修改</button>
            <button type="button" class="tl-del" data-sdel="${esc(e.id)}">删除</button>
          </div>
          ${e.content ? `<div class="tl-body">${esc(e.content)}</div>` : ""}
        </div>`).join("")}</div>` : `<div class="muted-note">还没有系列级经历。</div>`}
    </section>
  </div>`);

  /* 面板三：系列资料与视听 */
  html.push(`<div class="series-panel" data-series-panel="info" ${activeTab !== "info" ? "hidden" : ""}>
    <section class="section">
      <div class="section-head"><h3>系列信息与视听</h3><div class="line"></div></div>
      <div class="form-grid">
        <div class="form-item"><label>名称</label><input id="sName" value="${esc(s.name)}"></div>
        <div class="form-item"><label>原名</label><input id="sOrig" value="${esc(s.originalTitle || "")}"></div>
        <div class="form-item"><label>系列类型</label><select id="sKind">${Object.entries(S.seriesKinds).map(([k, v]) => `<option value="${k}" ${s.kind === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
        <div class="form-item"><label>标签（逗号分隔）</label><input id="sTags" value="${esc((s.tags || []).join("，"))}"></div>
        <div class="form-item full"><label>代表图 URL（可留空，自动用成员封面）</label><input id="sCover" value="${esc(s.coverUrl || "")}" placeholder="粘贴主视觉 / Logo 图片 URL"><label class="btn btn-sm cover-file-choice">选择本地图片<input id="sCoverFile" type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden></label><p id="sCoverNote" class="muted-note">保存前可先选择并预览；旧系列封面会保留。</p></div>
        ${ArchiveV2.backgroundEditor.form(s, 'sBackgrounds', '系列沉浸背景图片')}
        ${ArchiveV2.bgmEditor.form(s, 'seriesBgm')}
        <div class="form-item full"><label>系列简介</label><textarea id="sSummary" style="min-height:90px">${esc(s.summary || "")}</textarea></div>
        <div class="form-item full"><label>备注</label><input id="sNote" value="${esc(s.note || "")}"></div>
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:12px">
        <button class="btn btn-primary btn-sm" id="sSave">保存系列信息</button>
        <button class="btn btn-danger btn-sm" id="sDelete">删除系列</button>
      </div>
    </section>
  </div>`);

  ArchiveV2.bgmEditor.stop(body);
  body.innerHTML = html.join("");
  const seriesCoverFile = el("#sCoverFile");
  if (seriesCoverFile) seriesCoverFile.onchange = async () => {
    const file = seriesCoverFile.files?.[0];
    seriesCoverFile.value = "";
    if (!file) return;
    const note = el("#sCoverNote");
    if (note) note.textContent = "正在上传系列封面预览…";
    try {
      const response = await fetch("/api/covers/local", {method: "POST", headers: ArchiveV2.backgroundEditor.imageHeaders(file), body: file});
      const result = await response.json();
      if (!response.ok || !result.ok || !result.image?.url) throw Error(result.error || "封面上传失败");
      el("#sCover").value = result.image.url;
      if (note) note.textContent = "系列封面替换预览已就绪；点击保存后生效。";
    } catch (error) {
      if (note) note.textContent = error.message || "封面上传失败";
      toast(note?.textContent || "封面上传失败", true);
    }
  };
  ArchiveV2.bgmEditor.bind(body, 'seriesBgm', toast);
  ArchiveV2.backgroundEditor.bind(body, 'sBackgrounds', toast);

  el("#seriesManagerClose").onclick = closeDrawer;
  el("#seriesEnterExhibit").onclick = () => openSeriesImmersive(s.id);

  elAll("[data-series-tab]", body).forEach(btn => btn.onclick = () => {
    const next = btn.dataset.seriesTab;
    seriesUi.tab = next;
    elAll("[data-series-tab]", body).forEach(tabBtn => {
      const on = tabBtn.dataset.seriesTab === next;
      tabBtn.classList.toggle("on", on);
      tabBtn.setAttribute("aria-selected", String(on));
    });
    elAll("[data-series-panel]", body).forEach(panel => {
      panel.hidden = panel.dataset.seriesPanel !== next;
    });
  });

  const filteredPickList = () => {
    const q = (seriesUi.pickerQ || "").trim().toLowerCase();
    return pickList.filter(w => {
      if (seriesUi.pickerCat !== "all" && w.category !== seriesUi.pickerCat) return false;
      if (!q) return true;
      const hay = [w.title, w.originalTitle, ...(w.aliases || []), ...(w.tags || [])].join(" ").toLowerCase();
      return hay.includes(q);
    });
  };
  const syncPickerSummary = (matched) => {
    const validSelected = [...seriesUi.pickerSelected].filter(id => pickIds.has(id));
    const countEl = el("#memberPickCount", body);
    if (countEl) countEl.textContent = matched.length === pickList.length
      ? `可选 ${pickList.length} 部 · 已选 ${validSelected.length}`
      : `匹配 ${matched.length} / ${pickList.length} 部 · 已选 ${validSelected.length}`;
    const addBtn = el("#memberAdd", body);
    if (addBtn) {
      addBtn.disabled = !validSelected.length;
      addBtn.textContent = `批量加入 (${validSelected.length})`;
    }
    const selAllBtn = el("#memberSelectAll", body);
    if (selAllBtn) selAllBtn.disabled = !matched.length;
    const clearBtn = el("#memberClearSel", body);
    if (clearBtn) clearBtn.disabled = !validSelected.length;
  };
  const renderMemberPicker = () => {
    const listBox = el("#memberPickerList", body);
    const matched = filteredPickList();
    syncPickerSummary(matched);
    if (!listBox) return;
    if (!pickList.length) {
      listBox.innerHTML = `<div class="muted-note" style="padding:8px">库中全部作品都已加入本系列。</div>`;
      return;
    }
    if (!matched.length) {
      listBox.innerHTML = `<div class="muted-note" style="padding:8px">没有符合当前筛选条件的可选作品。</div>`;
      return;
    }
    const visibleSlice = matched.slice(0, 80);
    listBox.innerHTML = visibleSlice.map(w => {
      const checked = seriesUi.pickerSelected.has(w.id);
      const otherCount = (w.seriesLinks || []).length;
      const meta = [catLabel(w.category), w.year, statusLabel(w), otherCount ? `已属 ${otherCount} 个其他系列` : ""].filter(Boolean).join(" · ");
      return `<label class="member-pick-item${checked ? " is-selected" : ""}">
        <input type="checkbox" data-pick-id="${esc(w.id)}" ${checked ? "checked" : ""}>
        <span class="member-pick-thumb">${w.coverUrl ? `<img src="${esc(w.coverUrl)}" loading="lazy" decoding="async" alt="">` : esc(catLabel(w.category))}</span>
        <span class="member-pick-copy"><b>${esc(w.title)}</b><small>${esc(meta)}</small></span>
      </label>`;
    }).join("") + (matched.length > visibleSlice.length
      ? `<div class="muted-note" style="padding:6px 8px">当前显示前 ${visibleSlice.length} 部，输入关键词可进一步筛选（共匹配 ${matched.length} 部）。</div>`
      : "");
    elAll("[data-pick-id]", listBox).forEach(cb => cb.onchange = () => {
      const id = cb.dataset.pickId;
      if (cb.checked) seriesUi.pickerSelected.add(id);
      else seriesUi.pickerSelected.delete(id);
      cb.closest(".member-pick-item")?.classList.toggle("is-selected", cb.checked);
      syncPickerSummary(filteredPickList());
    });
  };
  renderMemberPicker();

  const pickSearchInput = el("#memberPickerSearch", body);
  if (pickSearchInput) pickSearchInput.oninput = () => {
    seriesUi.pickerQ = pickSearchInput.value;
    renderMemberPicker();
  };
  const pickCatSelect = el("#memberPickerCat", body);
  if (pickCatSelect) pickCatSelect.onchange = () => {
    seriesUi.pickerCat = pickCatSelect.value;
    renderMemberPicker();
  };
  const pickRoleSelect = el("#memberRole", body);
  if (pickRoleSelect) pickRoleSelect.onchange = () => {
    seriesUi.pickerRole = pickRoleSelect.value;
  };
  el("#memberSelectAll", body).onclick = () => {
    for (const w of filteredPickList()) seriesUi.pickerSelected.add(w.id);
    renderMemberPicker();
  };
  el("#memberClearSel", body).onclick = () => {
    seriesUi.pickerSelected.clear();
    renderMemberPicker();
  };
  el("#memberAdd", body).onclick = async () => {
    const workIds = [...seriesUi.pickerSelected].filter(id => pickIds.has(id));
    if (!workIds.length) return toast("请先勾选要加入的作品", true);
    const btn = el("#memberAdd", body);
    btn.disabled = true; btn.textContent = "加入中…";
    const r = await api(`/api/series/${s.id}/members`, { method: "POST", body: { workIds, role: seriesUi.pickerRole } });
    if (!r.ok) { btn.disabled = false; renderMemberPicker(); return toast(r.error || "添加失败", true); }
    seriesUi.pickerSelected.clear();
    toast(`已加入 ${workIds.length} 部作品`);
  };

  const rng = el("#sRatingRange");
  rng.oninput = () => { S.seriesRating = parseFloat(rng.value); el("#sRatingNum").textContent = fmtScore(S.seriesRating); };
  el("#sRatingSave").onclick = async () => {
    const r = await api(`/api/series/${s.id}/rating`, { method: "POST", body: { score: S.seriesRating, reason: el("#sRatingReason").value } });
    if (!r.ok) return toast(r.error || "保存失败", true);
    toast("评分已记录");
  };
  elAll(".member-row", body).forEach(row => {
    row.onclick = (ev) => {
      if (ev.target.closest("button, select, input, label, option")) return;
      openCurrentWork(row.dataset.wid);
    };
    row.onkeydown = (ev) => {
      if (ev.target.closest("button, select, input")) return;
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openCurrentWork(row.dataset.wid); }
    };
  });
  elAll("[data-msrole]", body).forEach(sel => {
    sel.onclick = (ev) => ev.stopPropagation();
    sel.onchange = async (ev) => {
      ev.stopPropagation();
      const wid = sel.dataset.msrole;
      const role = sel.value;
      sel.disabled = true;
      const r = await api(`/api/series/${s.id}/members/${wid}`, { method: "PATCH", body: { role } });
      sel.disabled = false;
      if (!r.ok) return toast(r.error || "角色修改失败", true);
      toast("成员角色已更新");
    };
  });
  elAll("[data-msmove]", body).forEach(btn => btn.onclick = async (ev) => {
    ev.stopPropagation();
    const wid = btn.dataset.wid;
    const delta = Number(btn.dataset.msmove);
    const order = s.members.map(m => m.id);
    const idx = order.indexOf(wid);
    const target = idx + delta;
    if (idx < 0 || target < 0 || target >= order.length) return;
    [order[idx], order[target]] = [order[target], order[idx]];
    btn.disabled = true;
    const r = await api(`/api/series/${s.id}`, { method: "PATCH", body: { memberOrder: order } });
    if (!r.ok) { btn.disabled = false; return toast(r.error || "调整顺序失败", true); }
    toast("成员顺序已更新");
  });
  elAll("[data-msdel]", body).forEach(b => b.onclick = async (ev) => {
    ev.stopPropagation();
    const r = await api(`/api/series/${s.id}/members/${b.dataset.msdel}`, { method: "DELETE" });
    if (!r.ok) return toast(r.error || "移出失败", true);
    toast("已移出", false, { undo: true });
  });
  el("#sExpAdd").onclick = async () => {
    const body2 = { date: el("#sExpDate").value, status: el("#sExpStatus").value, content: el("#sExpText").value };
    const r = await api(`/api/series/${s.id}/experience`, { method: "POST", body: body2 });
    if (!r.ok) return toast(r.error || "添加失败", true);
    toast("经历已添加");
  };
  elAll("[data-sedit]", body).forEach(b => b.onclick = () => openExperienceEditor("series", s.id, b.dataset.sedit));
  elAll("[data-sdel]", body).forEach(b => b.onclick = async () => {
    const r = await api(`/api/series/${s.id}/experience/${encodeURIComponent(b.dataset.sdel)}`, { method: "DELETE" });
    if (!r.ok) return toast(r.error || "删除失败", true);
    toast("经历已删除", false, { undo: true });
  });
  el("#sSave").onclick = async () => {
    let bgm, backgrounds;
    try { backgrounds = ArchiveV2.backgroundEditor.read(body, 'sBackgrounds'); bgm = await ArchiveV2.bgmEditor.read(body, 'seriesBgm'); } catch (error) { return toast(error.message, true); }
    const payload = {
      name: el("#sName").value.trim(), originalTitle: el("#sOrig").value.trim(),
      kind: el("#sKind").value, summary: el("#sSummary").value.trim(),
      tags: el("#sTags").value.split(/[，,]/).map(x => x.trim()).filter(Boolean),
      note: el("#sNote").value.trim(),
      bgm,
      immersiveBackgroundUrls: backgrounds,
    };
    const cov = el("#sCover").value.trim();
    if (cov) payload.cover = cov;
    if (!payload.name) return toast("系列名称不能为空", true);
    const r = await api(`/api/series/${s.id}`, { method: "PATCH", body: payload });
    if (!r.ok) return toast(r.error || "保存失败", true);
    toast(r.coverReport ? "已保存，封面待补。" + r.coverReport.reason : "已保存", !!r.coverReport);
  };
  el("#sDelete").onclick = async () => {
    const ok = await confirmDialog({
      title: "删除系列",
      message: `删除系列《${s.name}》？成员作品不会被删，只会解除归属。`,
      confirmText: "删除系列",
      danger: true,
    });
    if (!ok) return;
    const r = await api(`/api/series/${s.id}`, { method: "DELETE" });
    if (!r.ok) return toast(r.error || "删除失败", true);
    closeDrawer(); toast("系列已删除", false, { undo: true });
  };
}

/* ------------------------------------------------------------ 浮层状态 */
function setModalState(selector, open) {
  const m = el(selector);
  if (!m) return;
  m.classList.toggle("show", open);
  m.setAttribute("aria-hidden", open ? "false" : "true");
}
function modalIsOpen(selector) {
  const m = el(selector);
  return !!(m && m.classList.contains("show"));
}
function overlayFocusItems(root) {
  return Array.from(root.querySelectorAll('a[href],button,input,select,textarea,summary,[tabindex]'))
    .filter(x => x.tabIndex >= 0 && !x.matches(':disabled') && !x.closest('[inert], [hidden]') &&
      x.getClientRects().length && getComputedStyle(x).visibility !== 'hidden');
}
function activeOverlayRoot() {
  for (const sel of ["#confirmModal", "#exchangeModal", "#experienceModal", "#addModal", "#seriesModal", "#settingsModal", "#hiddenWorksModal", "#musicModal"]) {
    if (modalIsOpen(sel)) return el(`${sel} .modal-box`);
  }
  if (el("#seriesManager")?.classList.contains("show")) return el("#seriesManager");
  if (immersiveView) return immersiveView.overlayRoot();
  return null;
}

function closeExperienceEditor() {
  if (!modalIsOpen("#experienceModal") || el("#experienceSave").disabled) return;
  setModalState("#experienceModal", false);
  restoreOverlayFocus();
}

function openExperienceEditor(collection, ownerId, recordId) {
  const isSeries = collection === "series";
  const owner = isSeries ? seriesById(ownerId) : findWork(ownerId);
  const record = owner?.experiences?.find(entry => entry.id === recordId);
  if (!record) return toast("找不到这条经历，请刷新后重试", true);
  const labels = isSeries ? {"":"不设状态", ...GENERIC_STATUS} :
    S.categories.find(category => category.key === owner.category)?.statuses || GENERIC_STATUS;
  const status = el("#experienceStatus"), content = el("#experienceContent");
  const save = el("#experienceSave"), error = el("#experienceError");
  el("#experienceContext").textContent = `《${isSeries ? owner.name : owner.title}》 · ${record.date || "日期未记录"}`;
  status.innerHTML = Object.entries(labels).map(([key, label]) => `<option value="${esc(key)}">${esc(label)}</option>`).join("");
  status.value = record.status || (isSeries ? "" : "not_started");
  content.value = record.content || "";
  const initialStatus = status.value, initialContent = content.value;
  error.textContent = "";
  rememberOverlayFocus();
  setModalState("#experienceModal", true);
  focusAfterRender("#experienceContent");
  el("#experienceForm").onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    if (status.value === initialStatus && content.value === initialContent) return closeExperienceEditor();
    const body = {original:{status:record.status || "", content:record.content || ""}};
    if (status.value !== initialStatus) body.status = status.value;
    if (content.value !== initialContent) body.content = content.value.trim();
    save.disabled = status.disabled = content.disabled = el("#experienceCancel").disabled = true;
    save.textContent = "保存中…";
    error.textContent = "";
    try {
      const path = `/api/${collection}/${encodeURIComponent(ownerId)}/experience/${encodeURIComponent(recordId)}`;
      const result = await api(path, {method:"PATCH", body});
      if (!result.ok) {
        error.textContent = result.error || "修改失败，请重试";
        return;
      }
    } finally {
      save.disabled = status.disabled = content.disabled = el("#experienceCancel").disabled = false;
      save.textContent = "保存修改";
    }
    closeExperienceEditor();
    toast("经历已修改", false, {undo:true});
  };
}

/* ------------------------------------------------------------ 新建系列 */
function openSeriesModal(opts = {}) {
  if (!modalIsOpen("#seriesModal")) rememberOverlayFocus();
  const draft = { mode: "create", attachTo: opts.attachTo || null };
  S.seriesDraft = draft;
  el("#seriesModalTitle").textContent = "新建系列";
  el("#seriesBody").innerHTML = `
    <div class="form-grid">
      <div class="form-item"><label>系列名称</label><input id="nsName" placeholder="例如 弹丸论破"></div>
      <div class="form-item"><label>原名</label><input id="nsOrig" placeholder="例如 ダンガンロンパ"></div>
      <div class="form-item"><label>系列类型</label><select id="nsKind">${Object.entries(S.seriesKinds).map(([k, v]) => `<option value="${k}" ${k === "mixed" ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
      <div class="form-item"><label>标签（逗号分隔）</label><input id="nsTags" placeholder="如 悬疑，推理"></div>
      <div class="form-item full"><label>系列简介（只写系列是什么，不写单部剧情）</label><textarea id="nsSummary" style="min-height:90px"></textarea></div>
      <div class="form-item full"><label>代表图 URL（可留空）</label><input id="nsCover" placeholder="主视觉 / Logo 图片地址"></div>
    </div>
    <div class="tip">成员是手动添加的：创建后到系列集合页添加成员，或编辑作品时调整所属系列。</div>`;
  el("#seriesSave").disabled = false;
  setModalState("#seriesModal", true);
  setTimeout(() => { if (S.seriesDraft === draft) el("#nsName")?.focus(); }, 30);
}

async function saveSeriesDraft() {
  const draft = S.seriesDraft, button = el("#seriesSave");
  if (!draft || button.disabled) return;
  const name = (el("#nsName").value || "").trim();
  if (!name) return toast("系列名称不能为空", true);
  const payload = {
    name, originalTitle: (el("#nsOrig").value || "").trim(), kind: el("#nsKind").value,
    tags: (el("#nsTags").value || "").split(/[，,]/).map(x => x.trim()).filter(Boolean),
    summary: (el("#nsSummary").value || "").trim(),
    cover: (el("#nsCover").value || "").trim() || undefined,
  };
  const attach = draft.attachTo;
  button.disabled = true;
  try {
    const r = await api("/api/series", { method: "POST", body: payload });
    if (r.ok && attach) {
      await api(`/api/series/${r.series.id}/members`, { method: "POST", body: { workIds: [attach], role: "main" } });
    }
    // 弹窗和按钮会复用，旧请求只完成原草稿的写入和同步。
    if (S.seriesDraft !== draft) return;
    if (!r.ok) return toast(r.error || "创建失败", true);
    closeSeriesModal();
    openCurrentSeries(r.series.id);
    toast("系列已创建");
  } finally {
    if (S.seriesDraft === draft) button.disabled = false;
  }
}

function closeSeriesModal() {
  if (!modalIsOpen("#seriesModal")) return;
  S.seriesDraft = null;
  restoreOverlayFocus();
  setModalState("#seriesModal", false);
}

/* ------------------------------------------------------------ 全局事件 */
function bindGlobal() {
  el("#syncRetry").onclick = async () => {
    const btn = el("#syncRetry");
    btn.disabled = true;
    try {
      if (await reloadAll()) toast("数据已同步");
    } finally { btn.disabled = false; }
  };
  refreshLocalSearch = bindSearch();
  bindSettings();
  elAll("#sortSelect").forEach(s => s.onchange = (e) => { S.filters.sort = e.target.value; renderWall(); });
  elAll("#timeSelect").forEach(s => s.onchange = (e) => { S.filters.time = e.target.value; renderWall(); });
  el("#addBtn").onclick = openAdd;
  el("#musicOpenBtn").onclick = openAudioPlaylist;
  document.addEventListener("archive-music-open", openAudioPlaylist);
  el("#audioPlayerLaunch").onclick = () => {
    const snap = audioPlayer.snapshot();
    if (snap.track && audioDockCollapsed) setAudioDockCollapsed(false);
    else openAudioPlaylist();
  };
  el("#audioMiniDock")?.addEventListener("click", event => {
    const action = event.target.closest("[data-dock-action]")?.dataset.dockAction;
    if (!action || action === "expand") return;
    if (action === "playlist") openAudioPlaylist();
    else if (action === "collapse") setAudioDockCollapsed(true);
    else if (action === "toggle") audioPlayer.play();
    else if (action === "previous") audioPlayer.previous();
    else if (action === "next") audioPlayer.next();
  });
  el("#audioPlayer").addEventListener("click", event => {
    const action = event.target.closest("[data-player-action]")?.dataset.playerAction;
    if (action === "open") openAudioPlaylist();
    else if (action === "toggle") audioPlayer.play();
    else if (action === "next") audioPlayer.next();
    else if (action === "previous") audioPlayer.previous();
  });
  el("#audioPlayer").querySelector("[data-player-volume]").oninput = event => audioPlayer.setVolume(Number(event.target.value) / 100);
  el("#musicClose").onclick = closeAudioPlaylist;
  el("#musicCancel").onclick = closeAudioPlaylist;
  el("#musicModal").onclick = event => { if (event.target.id === "musicModal") closeAudioPlaylist(); };
  elAll("[data-audio-mode]").forEach(button => button.onclick = () => {
    audioPlayer.setMode(button.dataset.audioMode, filteredAudioCatalog());
  });
  el("#musicSearch").oninput = event => { musicSearch = event.target.value; updateAudioQueue(); };
  el("#musicCategory").onchange = event => { musicCategory = event.target.value; updateAudioQueue(); };
  el("#musicShuffle").onchange = event => audioPlayer.setShuffle(event.target.checked);
  el("#musicStart").onclick = () => {
    if (!audioPlayer.playAll(filteredAudioCatalog())) toast("没有可播放的歌曲", true);
  };
  el("#musicTrackList").onclick = event => {
    const track = event.target.closest("[data-audio-track]");
    if (!track) return;
    audioPlayer.playTrack(track.dataset.audioTrack, filteredAudioCatalog());
  };
  el("#musicTrackList").onkeydown = event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const track = event.target.closest("[data-audio-track]");
    if (!track) return;
    event.preventDefault();
    audioPlayer.playTrack(track.dataset.audioTrack, filteredAudioCatalog());
  };
  el("#undoBtn").onclick = doUndo;
  el("#modeBtn").onclick = () => setMode(APPEARANCE.mode === "dark" ? "light" : "dark");
  el("#themeBtn").onclick = () => setTheme(APPEARANCE.theme === "stage" ? "shelf" : "stage");
  elAll("[data-app-nav]").forEach(button => button.onclick = () => setAppView(button.dataset.appNav));
  ArchiveV2.collection?.bind();
  el("#sidebarToggle").onclick = toggleSidebar;
  window.matchMedia("(max-width: 900px)").addEventListener("change", closeSidebar);
  el("#sidebarScrim").onclick = closeSidebar;
  el("#homeView").onclick = handleHomeAction;
  el("#hiddenWorksClose").onclick = closeHomeManager;
  el("#hiddenWorksCancel").onclick = closeHomeManager;
  el("#hiddenWorksSave").onclick = saveHomeManager;
  el("#hiddenWorksModal").onclick = event => { if (event.target.id === "hiddenWorksModal") closeHomeManager(); };
  elAll("#sizeSeg button").forEach(b => b.onclick = () => setSize(b.dataset.size));
  el("#newSeriesBtn").onclick = () => openSeriesModal();
  el("#enterExhibit").onclick = () => openImmersive(null, "fullscreen");
  el("#seriesClose").onclick = closeSeriesModal;
  el("#seriesCancel").onclick = closeSeriesModal;
  el("#seriesModal").onclick = (e) => { if (e.target.id === "seriesModal") closeSeriesModal(); };
  el("#seriesSave").onclick = saveSeriesDraft;
  el("#experienceCancel").onclick = closeExperienceEditor;
  el("#experienceModal").onclick = event => { if (event.target.id === "experienceModal") closeExperienceEditor(); };
  el("#seriesManagerBackdrop").onclick = closeDrawer;
  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Tab") {
      const root = activeOverlayRoot();
      if (root) {
        const items = overlayFocusItems(root);
        if (items.length) {
          const first = items[0], last = items[items.length - 1];
          if (!root.contains(document.activeElement)) { e.preventDefault(); first.focus(); return; }
          if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); return; }
          if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); return; }
        }
      }
    }
    if (e.key === "Escape") {
      if (el("#confirmModal")?.classList.contains("show")) closeConfirmDialog(false);
      else if (modalIsOpen("#exchangeModal")) backupManager.exchange.close();
      else if (modalIsOpen("#experienceModal")) closeExperienceEditor();
      else if (el("#addModal").classList.contains("show")) closeAdd();
      else if (el("#seriesModal").classList.contains("show")) closeSeriesModal();
      else if (el("#settingsModal").classList.contains("show")) closeSettings();
      else if (el("#hiddenWorksModal").classList.contains("show")) closeHomeManager();
      else if (el("#musicModal").classList.contains("show")) closeAudioPlaylist();
      else if (S.currentSeriesId) closeDrawer();
      else if (immersiveView?.isOpen()) immersiveView.close();
      else if (document.body.classList.contains("sidebar-open")) closeSidebar();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey) {
      const tag = (document.activeElement.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || document.activeElement.isContentEditable) return;
      if (activeOverlayRoot()) return;
      e.preventDefault();
      doUndo();
      return;
    }
    if (e.key === "/" && !activeOverlayRoot() && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
      e.preventDefault(); el("#searchInput").focus();
    }
  });
}

applyAppearance(false);
boot();
