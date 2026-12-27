/* MusicDock 前端：原生 JS，无构建步骤。所有用户数据都走 textContent，避免 XSS。 */

const APP_BASE = location.pathname === "/m" || location.pathname.startsWith("/m/") ? "/m" : "";
const PUBLIC_WEB = APP_BASE === "/m";
const CMS_ORIGIN = "https://cp.ak129.cn";

function appUrl(path) {
  if (typeof path !== "string") return path;
  if (APP_BASE && (path.startsWith("/api/") || path.startsWith("/static/"))) return APP_BASE + path;
  return path;
}

const nativeFetch = window.fetch.bind(window);
window.fetch = (input, init) => {
  if (typeof input === "string") input = appUrl(input);
  return nativeFetch(input, init);
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const ACTIVE_STATES = new Set(["queued", "resolving", "downloading", "tagging"]);
const SUGGESTIONS = ["晴天 周杰伦", "五月天 温柔", "久石让 summer", "lofi"];
const SOURCE_WEIGHT = {
  netease: 9,
  kuwo: 8,
  qq: 7,
  kugou: 7,
  audius: 5,
  ccmixter: 5,
  wikimedia: 5,
  jamendo: 4,
  fma: 4,
  internetarchive: 3,
  "5sing": 2,
};
const LOW_PRIORITY_WORDS = ["伴奏", "翻唱", "原唱", "cover", "karaoke", "ktv", "纯音乐"];

const state = {
  view: "search",
  // Windows 上「在文件夹中显示」打开的是资源管理器，文案跟着平台走
  isWindows: /windows/i.test(navigator.userAgent || ""),
  isAndroid: Boolean(window.MUSICDOCK_ANDROID || window.MUSICDOCK_MOBILE) || /android|iphone|ipad|ipod|openharmony|harmonyos/i.test(navigator.userAgent || ""),
  sources: [],
  enabled: new Set(),
  results: new Map(),
  order: [],
  selected: new Set(),
  quality: "lossless",
  formatFilter: "all",
  playlists: [],
  playlistLoading: false,
  playlistError: "",
  playlistSourceFilter: "all",
  searchToken: 0,
  searchBackup: null,
  openingPlaylist: false,
  modalPlaylist: null,
  search: {
    active: false,
    done: false,
    keyword: "",
    total: 0,
    expected: 0,
    status: {},
  },
  queue: { active: [], recent: [] },
  library: [],
  settings: null,
  playing: null,
  playQueue: [],
  playQueueTitle: "",
  playIndex: -1,
  playMemory: {},
  playPosition: 0,
  playListKey: "",
  pendingSeek: 0,
  searchHistory: [],
  playMisses: 0,
  unplayable: {},
  heard: false,
  playToken: 0,
  failToastAt: 0,
  resumeNotified: false,
  searchSource: null,
  events: null,
  libraryFilter: "",
  cmsUser: null,
  cmsCsrf: "",
  favorites: [],
  favoriteSaving: false,
  minePlaylists: [],
  minePlaylistId: "",
  minePlaylist: null,
  minePlaylistSaving: false,
  listenDownload: false,
  animatedRows: new Set(),
  lyrics: { lines: [], active: -1, token: 0, open: false, style: "full", from: "", pending: false },
  browse: null,
  browseShown: 240,
  browseReturn: null,
};

let blankTemplate = null;
let homeChartsPayload = null;
let homeChartsLoaded = false;

/* ---------- 小工具 ---------- */

function icon(name, cls = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  if (cls) svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "style") node.setAttribute("style", value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "checked") node.checked = value;
    else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function normalizeMatch(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/[\s\-_·.,，。!！?？()（）\[\]【】'"]+/g, "");
}

function sortResults() {
  const target = normalizeMatch(state.search.keyword);
  const tokens = state.search.keyword
    .split(/\s+/)
    .map(normalizeMatch)
    .filter(Boolean);
  const score = (track) => {
    const title = normalizeMatch(track.title);
    const haystack = title + normalizeMatch(track.artist_text);
    const matched = tokens.filter((token) => haystack.includes(token)).length;
    const titleHits = tokens.filter((token) => title.includes(token)).length;
    const exact = title === target ? 1 : 0;
    const penalty = LOW_PRIORITY_WORDS.some((word) => title.includes(word)) ? 1 : 0;
    return (
      (SOURCE_WEIGHT[track.source] || 3) * 100 +
      exact * 25 -
      penalty * 18 +
      (tokens.length && matched === tokens.length ? 10 : 0) +
      titleHits * 4 +
      matched * 2 +
      (track.lossless ? 3 : 0)
    );
  };
  state.order.sort((a, b) => {
    const left = state.results.get(a);
    const right = state.results.get(b);
    if (!left || !right) return 0;
    return score(right) - score(left);
  });
}

function fmtDuration(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function fmtBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} GB`;
  if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} MB`;
  if (value >= 1024) return `${(value / 1024).toFixed(0)} KB`;
  return `${value} B`;
}

function fmtSpeed(bytesPerSecond) {
  const value = Number(bytesPerSecond) || 0;
  if (value <= 0) return "";
  return `${(value / 1024 / 1024).toFixed(1)} MB/s`;
}

function sourceMeta(key) {
  return state.sources.find((item) => item.key === key) || {
    key,
    name: key,
    short: key,
    accent: "#8d9187",
  };
}

function safeColor(value) {
  return /^#[0-9a-f]{3,8}$/i.test(value || "") ? value : "#8d9187";
}

function toast(title, message = "", kind = "info", timeout = 4200) {
  const container = $("#toasts");
  const node = el(
    "div",
    { class: `toast ${kind === "error" ? "is-error" : kind === "success" ? "is-success" : ""}` },
    el("div", {}, el("strong", { text: title }), message ? el("p", { text: message }) : null)
  );
  container.prepend(node);
  while (container.children.length > 4) container.lastElementChild.remove();
  setTimeout(() => {
    node.style.opacity = "0";
    node.style.transform = "translateX(12px)";
    node.style.transition = "opacity 180ms ease, transform 180ms ease";
    setTimeout(() => node.remove(), 220);
  }, timeout);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (!response.ok) {
    const detail = typeof payload.detail === "string" ? payload.detail : `请求失败（${response.status}）`;
    throw new Error(detail);
  }
  return payload;
}

/* ---------- 启动 ---------- */

async function init() {
  // 旧页面和新脚本混在一起时，缺一个按钮也不能把启动打断，否则上次的记录恢复不出来。
  try {
    blankTemplate = $("#blankState")?.cloneNode(true) || null;
    bindThemeControls();
    bindBackTop();
    bindPhoneChrome();
    bindGlobalEvents();
    applyPublicWebChrome();
    applyLoginLinks();
    bindAccountChrome();
    bindFavoriteList();
    bindMinePlaylists();
    buildSuggestions();
    initAmbient();
    initPlaceholder();
  } catch (error) {
    console.error(error);
  }
  try {
    await Promise.all([loadSources(), loadSettings()]);
  } catch (error) {
    console.error(error);
  }
  if (!PUBLIC_WEB) {
    checkForUpdate({ autoApply: true, quiet: true }).catch((error) => console.error(error));
  }
  try {
    if (!PUBLIC_WEB) connectEvents();
    routeFromHash();
    if (!PUBLIC_WEB) refreshLibraryStats();
    loadAccount().catch((error) => console.error(error));
  } catch (error) {
    console.error(error);
  }
  let restored = false;
  try {
    restored = await restoreSession();
  } catch (error) {
    console.error(error);
  }
  const initialQuery = new URLSearchParams(location.search).get("q");
  if (initialQuery) {
    $("#searchInput").value = initialQuery;
    runSearch(initialQuery);
  } else if (!restored) {
    syncHomeCharts();
    renderResults();
    loadHomeCharts();
  }
}

function bindGlobalEvents() {
  $$("[data-view]").forEach((node) => {
    node.addEventListener("click", (event) => {
      event.preventDefault();
      switchView(node.dataset.view);
    });
  });

  $("#searchForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const keyword = $("#searchInput").value.trim();
    if (!keyword) {
      $("#searchInput").focus();
      return;
    }
    runSearch(keyword);
  });

  $("#clearSearchHistory")?.addEventListener("click", clearSearchHistory);
  $("#searchHistoryList")?.addEventListener("click", (event) => {
    const remove = event.target.closest("[data-remove-history]");
    if (remove) {
      event.preventDefault();
      removeSearchHistory(remove.dataset.removeHistory);
      return;
    }
    const button = event.target.closest("[data-q]");
    if (!button) return;
    $("#searchInput").value = button.dataset.q;
    runSearch(button.dataset.q);
  });

  $("#suggestions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-q]");
    if (!button) return;
    $("#searchInput").value = button.dataset.q;
    runSearch(button.dataset.q);
  });

  $("#qualitySelect").addEventListener("change", (event) => {
    state.quality = event.target.value;
    localStorage.setItem("musicdock.quality", state.quality);
  });

  const savedFormat = localStorage.getItem("musicdock.format");
  if (["all", "flac", "320k", "128k"].includes(savedFormat)) {
    state.formatFilter = savedFormat;
  }
  if ($("#formatFilter")) {
    $("#formatFilter").value = state.formatFilter;
    $("#formatFilter").addEventListener("change", (event) => setFormatFilter(event.target.value));
  }
  syncFormatControls();

  $("#sourceFilter").addEventListener("click", (event) => {
    const chip = event.target.closest("[data-source]");
    if (!chip) return;
    toggleSource(chip.dataset.source);
  });

  $("#results").addEventListener("click", (event) => {
    const suggestion = event.target.closest("[data-q]");
    if (suggestion) {
      $("#searchInput").value = suggestion.dataset.q;
      runSearch(suggestion.dataset.q);
      return;
    }
    const action = event.target.closest("[data-act]");
    if (action) {
      const row = action.closest("[data-uid]");
      const track = state.results.get(row?.dataset.uid);
      if (!track) return;
      if (action.dataset.act === "preview") playTrack(track, { keepIfCurrent: true });
      if (action.dataset.act === "download") enqueueTracks([track]);
      if (action.dataset.act === "favorite") toggleFavorite(track);
      if (action.dataset.act === "playlist") openAddToPlaylist(track);
      return;
    }
    const cover = event.target.closest(".cover, .cover-fallback");
    const row = event.target.closest("[data-uid]");
    if (cover && row && state.playing?.kind === "preview" && state.playing.uid === row.dataset.uid) {
      openNowPlaying();
      return;
    }
    if (!row || event.target.closest("button, input, label, a")) return;
    const picked = state.results.get(row.dataset.uid);
    if (picked) playTrack(picked, { keepIfCurrent: true });
  });

  $("#results").addEventListener("dblclick", (event) => {
    if (event.target.closest("button, input, label, a")) return;
    const row = event.target.closest("[data-uid]");
    const track = state.results.get(row?.dataset.uid);
    if (!track) return;
    playTrack(track, { keepIfCurrent: true });
  });

  $("#results").addEventListener("change", (event) => {
    if (event.target.id === "selectAll") {
      const checked = event.target.checked;
      for (const track of visibleResults()) {
        if (checked) state.selected.add(track.uid);
        else state.selected.delete(track.uid);
      }
      renderResults();
      updateSelectionBar();
      return;
    }
    if (event.target.classList.contains("row-check")) {
      const row = event.target.closest("[data-uid]");
      if (!row) return;
      if (event.target.checked) state.selected.add(row.dataset.uid);
      else state.selected.delete(row.dataset.uid);
      row.classList.toggle("is-selected", event.target.checked);
      updateSelectionBar();
    }
  });

  $("#clearSelection").addEventListener("click", () => {
    state.selected.clear();
    renderResults();
    updateSelectionBar();
  });

  $("#downloadSelected").addEventListener("click", () => {
    const tracks = [...state.selected].map((uid) => state.results.get(uid)).filter(Boolean);
    if (!tracks.length) return;
    enqueueTracks(tracks);
    state.selected.clear();
    renderResults();
    updateSelectionBar();
  });

  $("#queueBtn").addEventListener("click", openQueue);
  $("#retryFailedBtn")?.addEventListener("click", retryAllFailedDownloads);
  $("#clearFailedBtn")?.addEventListener("click", clearFailedDownloads);
  $("#closeQueue").addEventListener("click", closeQueue);
  $("#overlay").addEventListener("click", closeQueue);
  $("#queueFolderBtn").addEventListener("click", openMusicFolder);
  $("#folderBtn").addEventListener("click", openMusicFolder);
  $("#libraryFolderBtn").addEventListener("click", openMusicFolder);
  $("#openFolderBtn").addEventListener("click", openMusicFolder);
  $("#openSiteBtn")?.addEventListener("click", openOfficialSite);
  $("#footerSiteBtn")?.addEventListener("click", openOfficialSite);
  $("#pickFolderBtn")?.addEventListener("click", pickSaveFolder);

  $("#libraryFilter").addEventListener("input", (event) => {
    state.libraryFilter = event.target.value.trim();
    renderLibrary();
  });

  $("#settingsForm").addEventListener("submit", saveSettings);
  $("#listenDownload")?.addEventListener("change", saveListenDownload);
  $("#checkUpdateBtn")?.addEventListener("click", () => {
    checkForUpdate({ autoApply: true, quiet: false });
  });
  $("#libraryList").addEventListener("click", handleLibraryAction);
  $("#libraryList").addEventListener("click", (event) => {
    const cover = event.target.closest(".cover, .cover-fallback");
    const row = event.target.closest("[data-id]");
    if (cover && row && state.playing?.kind === "library" && String(state.playing.id) === row.dataset.id) {
      openNowPlaying();
      return;
    }
    if (event.target.closest("button, input, label, a")) return;
    const item = state.library.find((entry) => String(entry.id) === row?.dataset.id);
    if (!item) return;
    playLibraryItem(item, { list: visibleLibraryItems(), keepIfCurrent: true });
  });
  $("#libraryList").addEventListener("dblclick", (event) => {
    if (event.target.closest("button, input, label, a")) return;
    const row = event.target.closest("[data-id]");
    const item = state.library.find((entry) => String(entry.id) === row?.dataset.id);
    if (!item) return;
    playLibraryItem(item, { list: visibleLibraryItems(), keepIfCurrent: true });
  });

  $("#playlistBtn").addEventListener("click", openPlaylistModal);
  $("#chartsBtn").addEventListener("click", openChartsModal);
  $("#modalClose").addEventListener("click", closeModal);
  $("#modalLayer").addEventListener("click", (event) => {
    if (event.target.id === "modalLayer") closeModal();
  });

  $("#playerToggle")?.addEventListener("click", togglePlayback);
  $("#playerPrev")?.addEventListener("click", () => advancePlayback(-1));
  $("#playerNext")?.addEventListener("click", () => advancePlayback(1));
  $("#playerClose")?.addEventListener("click", closePlayer);
  $("#playerMore")?.addEventListener("click", togglePlayerMore);
  $("#playerLyrics")?.addEventListener("click", toggleLyrics);
  $("#playerQueue")?.addEventListener("click", showPlayingList);
  $("#playerBadge")?.addEventListener("click", showPlayingList);
  $("#playerCoverBtn")?.addEventListener("click", () => openNowPlaying());
  $("#nowPlayingClose")?.addEventListener("click", () => closeNowPlaying());
  $("#lyricsClose")?.addEventListener("click", (event) => {
    event.stopPropagation();
    closeLyrics();
  });
  document.querySelectorAll("[data-desktop-lyrics]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      toggleDesktopLyrics();
    });
  });
  $("#nowPlaying")?.addEventListener("click", (event) => {
    if (event.target.id === "nowPlaying") closeNowPlaying();
  });
  document.querySelectorAll("[data-lyrics-style]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      setLyricsStyle(button.dataset.lyricsStyle);
    });
  });
  $("#playerMeta")?.addEventListener("click", locatePlayingSong);
  $("#playerMeta")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      locatePlayingSong();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (state.lyrics.open) closeLyrics();
    else if (!$("#nowPlaying")?.hidden) closeNowPlaying();
  });
  try {
    const savedStyle = localStorage.getItem(LYRICS_STYLE_KEY);
    if (LYRICS_STYLES.includes(savedStyle)) state.lyrics.style = savedStyle;
  } catch {
    /* 用默认的多行歌词 */
  }
  markLyricsStyleButtons();
  initLyricsDrag();
  revealDesktopLyricsControls();
  window.addEventListener("pagehide", () => {
    // 记录还没恢复完就退出时，不能把空列表写回去，否则上次的搜索和播放列表会被清掉。
    if (!sessionReady) return;
    fetch("/api/session", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sessionSnapshot()),
      keepalive: true,
    }).catch(() => {});
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") saveSession();
    resumeAfterSleep();
  });
  window.addEventListener("pageshow", resumeAfterSleep);
  window.addEventListener("focus", resumeAfterSleep);

  bindVolumeControls();

  $("#playerSeek")?.addEventListener("input", (event) => {
    const audio = $("#audio");
    if (audio && Number.isFinite(audio.duration) && audio.duration > 0) {
      audio.currentTime = (Number(event.target.value) / 1000) * audio.duration;
    }
  });

  const audio = $("#audio");
  if (!audio) return;
  audio.addEventListener("timeupdate", updatePlayerProgress);
  audio.addEventListener("loadedmetadata", () => {
    updatePlayerProgress();
    rejectShortAdvertisement();
  });
  audio.addEventListener("play", () => {
    state.heard = true;
    state.playMisses = 0;
    $("#playerToggle").replaceChildren(icon("pause"));
    $("#playerToggle").setAttribute("aria-label", "暂停");
    document.body.classList.add("is-playing");
  });
  audio.addEventListener("pause", () => {
    $("#playerToggle").replaceChildren(icon("play"));
    $("#playerToggle").setAttribute("aria-label", "播放");
    document.body.classList.remove("is-playing");
    rememberCurrentPlayback();
    flushSessionSave();
  });
  audio.addEventListener("ended", () => {
    if (advancePlayback(1)) return;
    $("#playerToggle").replaceChildren(icon("play"));
    document.body.classList.remove("is-playing");
  });
  audio.addEventListener("error", () => {
    if (!state.playing) return;
    if (audio.error && audio.error.code === 1) return;
    if (fallbackPreviewToProxy(audio)) return;
    notePlaybackFailure("这个音源暂时取不到可播放地址，已跳过。");
  });

  document.addEventListener("keydown", (event) => {
    const tag = document.activeElement?.tagName;
    const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (event.key === "/" && !typing) {
      event.preventDefault();
      switchView("search");
      $("#searchInput").focus();
    }
    if (event.key === "Escape") {
      if (!$("#modalLayer").hidden) closeModal();
      else if ($("#queueDrawer").classList.contains("is-open")) closeQueue();
      else if (!$("#player").hidden) closePlayer();
    }
    if (event.code === "Space" && !typing && state.playing) {
      event.preventDefault();
      togglePlayback();
    }
  });

  window.addEventListener("hashchange", routeFromHash);
}

function buildSuggestions() {
  const container = $("#suggestions");
  container.replaceChildren();
  for (const keyword of SUGGESTIONS) {
    container.append(el("button", { type: "button", dataset: { q: keyword }, text: keyword }));
  }
}

/* ---------- 数据加载 ---------- */

async function loadSources() {
  try {
    const payload = await api("/api/sources");
    state.sources = payload.sources;
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem("musicdock.sources") || "null");
    } catch {
      saved = null;
    }
    const valid = new Set(state.sources.map((source) => source.key));
    const initial = Array.isArray(saved) ? saved.filter((key) => valid.has(key)) : null;
    // 新版本新增的音源（浏览器里从没见过）自动并入默认选择，用户自己关掉的保持关闭
    let known = null;
    try {
      known = JSON.parse(localStorage.getItem("musicdock.sources.known") || "null");
    } catch {
      known = null;
    }
    let merged = initial;
    if (initial && initial.length) {
      const seen = new Set(Array.isArray(known) ? known : initial);
      for (const source of state.sources) {
        if (!seen.has(source.key) && source.default_enabled && !merged.includes(source.key)) {
          merged = [...merged, source.key];
        }
      }
    }
    state.enabled = new Set(
      merged && merged.length ? merged : state.sources.filter((source) => source.default_enabled).map((source) => source.key)
    );
    localStorage.setItem("musicdock.sources.known", JSON.stringify(state.sources.map((source) => source.key)));
    if (merged && merged.length) localStorage.setItem("musicdock.sources", JSON.stringify(merged));
    if (!state.enabled.size) state.enabled.add(state.sources[0].key);
    const defaultsRev = "qq-kugou-on";
    if (localStorage.getItem("musicdock.sources.defaults") !== defaultsRev) {
      state.enabled.add("qq");
      state.enabled.add("kugou");
      localStorage.setItem("musicdock.sources", JSON.stringify([...state.enabled]));
      localStorage.setItem("musicdock.sources.defaults", defaultsRev);
    }
    renderSourceFilter();
    renderSourceBoard();
    renderSourceNotes();
  } catch (error) {
    toast("音源列表加载失败", error.message, "error");
  }
}

async function loadSettings() {
  try {
    const settings = await api("/api/settings");
    state.settings = settings;
    $("#saveDir").value = settings.save_dir;
    $("#concurrency").value = String(settings.concurrency);
    $("#mirrorToggle").checked = settings.mirror_enabled;
    if ($("#filenameFormat")) {
      $("#filenameFormat").value = settings.filename_format || "artist_title";
    }
    const quality = localStorage.getItem("musicdock.quality");
    state.quality = quality || settings.quality_pref || "lossless";
    $("#qualitySelect").value = state.quality;
    $("#defaultQuality").value = settings.quality_pref || "lossless";
    state.listenDownload = Boolean(settings.listen_download);
    if ($("#listenDownload")) $("#listenDownload").checked = state.listenDownload;
    syncFormatControls();
    $("#versionText").textContent = `v${settings.version}`;
    applyAndroidSettingsChrome();
  } catch (error) {
    toast("设置加载失败", error.message, "error");
  }
}

function setUpdateStatus(text) {
  const node = $("#updateStatus");
  if (node) node.textContent = text;
}

async function checkForUpdate({ autoApply = false, quiet = false } = {}) {
  const button = $("#checkUpdateBtn");
  if (button) button.disabled = true;
  setUpdateStatus("正在检查新版本…");
  try {
    const info = await api("/api/update");
    if (!info.newer) {
      setUpdateStatus(`当前是最新版本 v${info.current}。`);
      if (!quiet) toast("已经是最新版本", `当前版本 v${info.current}`, "success");
      return info;
    }
    const note = info.notes ? info.notes : `发现新版本 v${info.latest}`;
    setUpdateStatus(`发现新版本 v${info.latest}，正在下载更新…`);
    toast("发现新版本", `v${info.latest}，正在自动下载更新。`, "info", 5200);
    if (!autoApply) return info;
    const result = await api("/api/update/apply", { method: "POST" });
    if (result.action === "install") {
      setUpdateStatus(result.message || "新版本已下载，请确认安装。");
      toast("请确认安装", result.message || "系统会询问是否安装新版本。", "info", 7200);
      if (window.MusicDockAndroid && typeof window.MusicDockAndroid.installUpdate === "function") {
        window.MusicDockAndroid.installUpdate(result.path || "");
      }
    } else if (result.action === "relaunch") {
      setUpdateStatus(result.message || "更新已准备好，即将重新打开。");
      toast("正在更新", result.message || "音乐坞即将重新打开。", "success", 7200);
    } else {
      setUpdateStatus(result.message || note);
    }
    return result;
  } catch (error) {
    setUpdateStatus(error.message || "检查更新失败");
    if (!quiet) toast("检查更新失败", error.message, "error");
    throw error;
  } finally {
    if (button) button.disabled = false;
  }
}

async function refreshLibraryStats() {
  try {
    const payload = await api("/api/library?limit=1");
    const stats = payload.stats || { count: 0, size: 0 };
    $("#libraryStats").textContent = stats.count
      ? `${stats.count} 首 · ${fmtBytes(stats.size)}${libraryPlaceText()}`
      : "还没有下载记录。";
  } catch {
    /* 统计失败不打扰 */
  }
}

/* ---------- 音源状态 ---------- */

function renderSourceFilter() {
  const container = $("#sourceFilter");
  container.replaceChildren();
  for (const source of state.sources) {
    const on = state.enabled.has(source.key);
    const chip = el(
      "button",
      {
        type: "button",
        class: `chip ${on ? "is-on" : "is-off"}`,
        dataset: { source: source.key },
        title: source.note,
        "aria-pressed": on ? "true" : "false",
      },
      el("span", { class: "dot", style: `--c:${safeColor(source.accent)}` }),
      source.short
    );
    container.append(chip);
  }
}

function renderSourceBoard() {
  const board = $("#sourceBoard");
  board.replaceChildren();
  for (const source of state.sources) {
    const status = state.search.status[source.key] || {};
    let uiState = "idle";
    let label = "待命";
    if (!state.enabled.has(source.key)) {
      uiState = "off";
      label = "关闭";
    } else if (state.search.active && !status.done) {
      uiState = status.error ? "error" : "busy";
      label = status.error ? "失败" : "搜索中";
    } else if (status.done) {
      uiState = status.error ? "error" : "ok";
      label = status.error ? "失败" : `${status.count ?? 0} 首`;
    }
    board.append(
      el(
        "li",
        { dataset: { state: uiState }, title: status.error || source.note || "" },
        el("span", { class: "dot" }),
        el("span", { class: "b-name", text: source.name }),
        el("span", { class: "b-state", text: label })
      )
    );
  }
  const enabled = state.sources.filter((source) => state.enabled.has(source.key));
  if (state.search.active) {
    const done = enabled.filter((source) => state.search.status[source.key]?.done).length;
    $("#sourceSummary").textContent = `${done}/${enabled.length} 已返回`;
  } else if (state.search.done) {
    $("#sourceSummary").textContent = `${state.search.total} 首`;
  } else {
    $("#sourceSummary").textContent = `${enabled.length} / ${state.sources.length} 启用`;
  }
}

function renderSourceNotes() {
  const list = $("#sourceNotes");
  list.replaceChildren();
  for (const source of state.sources) {
    list.append(
      el(
        "li",
        {},
        el("span", { class: "dot", style: `--c:${safeColor(source.accent)}` }),
        el("span", { class: "name", text: source.name }),
        el("span", { text: source.note || (source.supports_lossless ? "支持无损" : "公开音源") })
      )
    );
  }
}

function toggleSource(key) {
  if (state.enabled.has(key)) {
    if (state.enabled.size === 1) {
      toast("至少保留一个音源", "全部关掉就搜不了歌了。", "error");
      return;
    }
    state.enabled.delete(key);
  } else {
    state.enabled.add(key);
  }
  localStorage.setItem("musicdock.sources", JSON.stringify([...state.enabled]));
  renderSourceFilter();
  renderSourceBoard();
}

/* ---------- 搜索 ---------- */

function visibleResults() {
  return state.order
    .map((uid) => state.results.get(uid))
    .filter((track) => track && trackMatchesFormat(track));
}

function trackMatchesFormat(track, format = state.formatFilter) {
  if (!track || !format || format === "all") return true;
  const qualities = track.qualities || [];
  if (format === "flac") return qualities.includes("flac") || track.lossless;
  if (format === "320k") return qualities.includes("320k") || qualities.includes("flac");
  if (format === "128k") return qualities.includes("128k") || qualities.includes("192k") || qualities.includes("320k") || qualities.includes("flac");
  return true;
}

function formatFilterLabel(format = state.formatFilter) {
  return { all: "全部格式", flac: "仅无损", "320k": "320K", "128k": "128K" }[format] || "全部格式";
}

function downloadQuality() {
  if (state.formatFilter === "flac") return "flac";
  if (state.formatFilter === "320k") return "320k";
  if (state.formatFilter === "128k") return "128k";
  return state.quality;
}

function downloadQualityLabel(quality = downloadQuality()) {
  return {
    flac: "仅无损",
    "320k": "320K",
    "128k": "128K",
    lossless: "无损优先",
    best: "最高音质",
    standard: "标准音质",
  }[quality] || quality;
}

function syncFormatControls() {
  const select = $("#formatFilter");
  if (select && select.value !== state.formatFilter) select.value = state.formatFilter;
  const modalSelect = $("#modalFormat");
  if (modalSelect && modalSelect.value !== state.formatFilter) modalSelect.value = state.formatFilter;
  const quality = $("#qualitySelect");
  if (quality) {
    const locked = state.formatFilter !== "all";
    quality.disabled = locked;
    quality.title = locked ? "已按下载格式指定音质，选「全部格式」后可再改音质" : "未指定格式时使用这个音质";
  }
}

function setFormatFilter(value) {
  state.formatFilter = ["all", "flac", "320k", "128k"].includes(value) ? value : "all";
  localStorage.setItem("musicdock.format", state.formatFilter);
  for (const uid of [...state.selected]) {
    const track = state.results.get(uid);
    if (!track || !trackMatchesFormat(track)) state.selected.delete(uid);
  }
  syncFormatControls();
  renderResults();
  updateSelectionBar();
  updateSearchMeta();
  const modal = state.modalPlaylist;
  if (modal?.container?.isConnected) {
    renderPlaylistResult(modal.container, modal.payload, modal.status, modal.options);
  }
}

function looksLikePlaylistUrl(text) {
  const value = text.trim().toLowerCase();
  return (
    value.startsWith("http://") ||
    value.startsWith("https://") ||
    value.includes("music.163.com") ||
    value.includes("kuwo.cn") ||
    value.includes("y.qq.com")
  );
}

let sessionSaveTimer = 0;
let sessionReady = false;

function sessionSnapshot() {
  return {
    keyword: state.search.keyword || $("#searchInput")?.value.trim() || "",
    results: state.order.map((uid) => state.results.get(uid)).filter(Boolean),
    browse: state.browse ? { ...state.browse, returnTo: state.browseReturn || "home" } : null,
    play_queue: (state.playQueue || []).map((entry) => ({ kind: entry.kind, item: entry.item })),
    play_queue_title: state.playQueueTitle || "",
    play_index: state.playIndex,
    playing: state.playing,
    play_position: currentPlayPosition(),
    play_memory: state.playMemory || {},
  };
}

function scheduleSessionSave() {
  // 播放进度会连续触发，不能每次都把计时清掉，否则保存永远排不上。
  if (sessionSaveTimer) return;
  sessionSaveTimer = window.setTimeout(() => {
    sessionSaveTimer = 0;
    saveSession();
  }, 1200);
}

function flushSessionSave() {
  window.clearTimeout(sessionSaveTimer);
  sessionSaveTimer = 0;
  saveSession();
}

async function saveSession() {
  if (!sessionReady) return;
  try {
    await api("/api/session", {
      method: "PUT",
      body: JSON.stringify(sessionSnapshot()),
    });
  } catch {
    /* 下次操作再保存 */
  }
}

function renderSearchHistory() {
  const box = $("#searchHistory");
  const list = $("#searchHistoryList");
  if (!box || !list) return;
  const history = state.searchHistory || [];
  box.hidden = history.length === 0;
  list.replaceChildren();
  for (const keyword of history) {
    list.append(
      el(
        "div",
        { class: "search-history-item" },
        el("button", { type: "button", class: "history-query", dataset: { q: keyword }, text: keyword }),
        el("button", {
          type: "button",
          class: "history-delete",
          dataset: { removeHistory: keyword },
          "aria-label": `删除搜索记录 ${keyword}`,
          text: "×",
        })
      )
    );
  }
}

async function rememberSearchHistory(keyword) {
  const text = String(keyword || "").trim();
  if (!text) return;
  try {
    const payload = await api("/api/session/history", {
      method: "POST",
      body: JSON.stringify({ keyword: text }),
    });
    state.searchHistory = payload.search_history || [];
  } catch {
    state.searchHistory = [text, ...state.searchHistory.filter((item) => item !== text)].slice(0, 30);
  }
  renderSearchHistory();
}

async function removeSearchHistory(keyword) {
  try {
    const payload = await api(`/api/session/history?keyword=${encodeURIComponent(keyword)}`, { method: "DELETE" });
    state.searchHistory = payload.search_history || [];
  } catch (error) {
    toast("删除失败", error.message || "这条搜索记录暂时删不掉。", "error");
    return;
  }
  renderSearchHistory();
}

async function clearSearchHistory() {
  try {
    const payload = await api("/api/session/history", { method: "DELETE" });
    state.searchHistory = payload.search_history || [];
  } catch (error) {
    toast("清空失败", error.message || "搜索记录暂时清不掉。", "error");
    return;
  }
  renderSearchHistory();
}

async function restoreSession() {
  let session;
  try {
    session = await api("/api/session");
  } catch {
    return false;
  }
  state.searchHistory = session.search_history || [];
  state.playMemory = session.play_memory && typeof session.play_memory === "object" ? session.play_memory : {};
  renderSearchHistory();
  const results = Array.isArray(session.results) ? session.results : [];
  if (results.length) {
    state.results.clear();
    state.order = [];
    for (const track of results) {
      const uid = track?.uid || (track?.source && track?.source_id ? `${track.source}:${track.source_id}` : "");
      if (!uid) continue;
      const item = { ...track, uid };
      state.results.set(uid, item);
      state.order.push(uid);
    }
    state.search = {
      active: false,
      done: true,
      keyword: session.keyword || "",
      total: state.order.length,
      expected: 0,
      status: {},
    };
    state.browse = session.browse && typeof session.browse === "object" ? session.browse : null;
    state.browseReturn = state.browse?.returnTo === "search" ? "search" : state.browse ? "home" : null;
    if (session.keyword) $("#searchInput").value = session.keyword;
    document.body.classList.add("has-search");
    rememberTracks(results);
    syncHomeCharts();
    renderPlaylistHits();
    renderResults();
    updateSearchMeta(`已恢复上次的列表，共 ${state.order.length} 首。`);
    revealRememberedSong();
  }
  restorePausedPlayback(session);
  refreshListPlayBar();
  sessionReady = true;
  return state.order.length > 0;
}

function restorePausedPlayback(session) {
  const queue = Array.isArray(session.play_queue) ? session.play_queue : [];
  if (!queue.length) return;
  state.playQueue = queue
    .filter((entry) => entry && (entry.kind === "preview" || entry.kind === "library") && entry.item)
    .map((entry) => ({ kind: entry.kind, item: entry.item }));
  if (!state.playQueue.length) return;
  const index = Number(session.play_index);
  state.playIndex = Number.isInteger(index) && index >= 0 && index < state.playQueue.length ? index : 0;
  const entry = state.playQueue[state.playIndex];
  const item = entry.item;
  state.playPosition = Number(session.play_position) || 0;
  state.pendingSeek = state.playPosition;
  state.playQueueTitle = session.play_queue_title || state.playQueueTitle || "";
  state.playListKey = currentListKey(entry.kind === "library" ? "library" : "");
  if (entry.kind === "library") {
    showPlayer({ ...item, uid: `library:${item.id}`, kind: "library" }, item.quality === "flac" ? "本地无损" : "本地");
  } else {
    rememberTracks([item]);
    showPlayer({ ...item, kind: "preview" }, "试听");
  }
  rememberCurrentPlayback();
}

function runSearch(keyword) {
  rememberSearchHistory(keyword);
  state.searchSource?.close();
  state.browse = null;
  state.browseReturn = null;
  state.searchBackup = null;
  state.playlists = [];
  state.playlistError = "";
  state.playlistLoading = false;
  state.playlistSourceFilter = "all";
  state.searchToken += 1;
  document.body.classList.add("has-search");
  syncHomeCharts();
  const url = new URL(location.href);
  url.searchParams.set("q", keyword);
  history.replaceState(null, "", url);
  state.search = {
    active: true,
    done: false,
    keyword,
    total: 0,
    expected: state.enabled.size,
    status: {},
  };
  state.results.clear();
  state.order = [];
  state.selected.clear();
  state.animatedRows.clear();
  updateSelectionBar();
  document.body.classList.add("is-searching");
  ambientPulse();
  $("#searchBtn").disabled = true;
  $("#searchBtn").textContent = "搜索中";
  renderSourceBoard();
  renderResults();
  renderPlaylistHits();
  updateSearchMeta();
  loadPlaylistHits(keyword, state.searchToken);

  const keys = [...state.enabled].join(",");
  const source = new EventSource(
    appUrl(`/api/search/stream?q=${encodeURIComponent(keyword)}&sources=${encodeURIComponent(keys)}&limit=12`)
  );
  state.searchSource = source;
  let received = false;

  source.onmessage = (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    if (payload.type === "start") {
      for (const item of payload.sources) {
        state.search.status[item.key] = { done: false, count: 0, error: null };
      }
      renderSourceBoard();
      return;
    }
    if (payload.type === "result") {
      received = true;
      state.search.status[payload.source] = {
        done: true,
        count: payload.count,
        error: payload.error,
        ms: payload.ms,
      };
      if (payload.tracks?.length) {
        for (const track of payload.tracks) {
          if (!state.results.has(track.uid)) {
            state.results.set(track.uid, track);
            state.order.push(track.uid);
          }
        }
      }
      state.search.total = state.order.length;
      sortResults();
      renderSourceBoard();
      renderResults();
      updateSearchMeta();
      if (state.order.length) scheduleSessionSave();
      return;
    }
    if (payload.type === "done") {
      finishSearch();
      return;
    }
    if (payload.type === "error") {
      finishSearch(payload.message);
    }
  };

  source.onerror = () => {
    if (!state.search.active) return;
    source.close();
    if (!received) fallbackSearch(keyword);
    else finishSearch("连接中断，已收到部分结果");
  };
}

async function fallbackSearch(keyword) {
  try {
    const keys = [...state.enabled].join(",");
    const payload = await api(
      `/api/search?q=${encodeURIComponent(keyword)}&sources=${encodeURIComponent(keys)}&limit=12`
    );
    for (const [key, result] of Object.entries(payload.results)) {
      state.search.status[key] = { done: true, count: result.count, error: result.error, ms: result.ms };
      for (const track of result.tracks) {
        if (!state.results.has(track.uid)) {
          state.results.set(track.uid, track);
          state.order.push(track.uid);
        }
      }
    }
    state.search.total = state.order.length;
    sortResults();
    finishSearch();
  } catch (error) {
    finishSearch(error.message);
  }
}

function finishSearch(message = "") {
  state.search.active = false;
  state.search.done = true;
  state.searchSource?.close();
  state.searchSource = null;
  document.body.classList.remove("is-searching");
  $("#searchBtn").disabled = false;
  $("#searchBtn").textContent = "搜索";
  renderSourceBoard();
  renderResults();
  renderPlaylistHits();
  updateSearchMeta(message);
  maybeEmptyToast();
  if (state.order.length) scheduleSessionSave();
}

function maybeEmptyToast() {
  if (state.search.active || state.playlistLoading || state.browse) return;
  if (!state.search.done) return;
  if (state.order.length || state.playlists.length) return;
  toast("没有找到结果", "换个关键词，或者少开几个音源再试。歌单名也可以直接搜。", "error");
}

function updateSearchMeta(message = "") {
  const meta = $("#searchMeta");
  if (!meta) return;
  meta.replaceChildren();
  if (state.browse) {
    const shown = visibleResults().length;
    const total = state.order.length;
    const sourceLabel = PLAYLIST_SOURCE_LABEL[state.browse.source] || state.browse.source || "";
    meta.append(
      el(
        "button",
        {
          type: "button",
          class: "text-btn charts-back",
          onclick: restoreBrowse,
        },
        state.browseReturn === "search" ? "← 返回搜索结果" : "← 返回热榜"
      )
    );
    meta.append(el("span", { class: "meta-strong", text: state.browse.title || "歌单" }));
    if (sourceLabel) meta.append(el("span", { text: sourceLabel }));
    meta.append(
      el("span", {
        text:
          state.formatFilter === "all"
            ? `${total} 首`
            : `${shown} 首符合${formatFilterLabel()} · 共 ${total} 首`,
      })
    );
    if (message) meta.append(el("span", { text: message }));
    return;
  }
  const enabledCount = state.enabled.size;
  if (state.search.active) {
    meta.append(el("span", { class: "spinner" }));
    const done = Object.values(state.search.status).filter((item) => item.done).length;
    meta.append(
      el("span", { class: "meta-strong", text: `正在搜索「${state.search.keyword}」` }),
      el("span", { text: `已收到 ${state.search.total} 首 · ${done}/${enabledCount} 个音源返回` })
    );
    if (state.playlistLoading) meta.append(el("span", { text: "正在查找歌单" }));
    return;
  }
  if (state.search.done) {
    const failed = Object.entries(state.search.status).filter(([, value]) => value.error);
    const shown = visibleResults().length;
    meta.append(
      el("span", { class: "meta-strong", text: `「${state.search.keyword}」` }),
      el("span", {
        text:
          state.formatFilter === "all"
            ? `${state.search.total} 首`
            : `${shown} 首符合${formatFilterLabel()} · 共 ${state.search.total} 首`,
      })
    );
    if (state.playlists.length) meta.append(el("span", { text: `${state.playlists.length} 个歌单` }));
    else if (state.playlistLoading) meta.append(el("span", { text: "正在查找歌单" }));
    if (failed.length) {
      meta.append(
        el("span", {
          text: `${failed.length} 个音源失败`,
          title: failed.map(([key, value]) => `${sourceMeta(key).name}: ${value.error}`).join("\n"),
        })
      );
    }
    if (message) meta.append(el("span", { text: message }));
  }
}

/* ---------- 结果渲染 ---------- */

function renderResults() {
  const container = $("#results");
  container.replaceChildren();
  container.classList.toggle(
    "is-empty",
    !state.order.length && !state.search.active && !state.search.done && !state.browse
  );
  syncHomeCharts();

  if (state.search.active && !state.order.length) {
    for (let i = 0; i < 5; i += 1) container.append(skeletonRow(i));
    return;
  }

  if (!state.order.length) {
    if (state.search.done) {
      container.append(emptyResults());
    } else if (!$("#homeCharts") || $("#homeCharts").hidden) {
      container.append(blankTemplate.cloneNode(true));
    }
    return;
  }

  const tracks = visibleResults();
  if (!tracks.length) {
    container.append(formatEmpty());
    return;
  }

  const shown = state.browse ? Math.min(tracks.length, state.browseShown || 240) : tracks.length;
  container.append(listPlayBar(tracks.length, () => playVisibleList(tracks), {
    memory: currentListMemory(),
    onResume: () => playVisibleList(tracks, "preview", { resume: true }),
  }));
  if (shown < tracks.length) {
    container.append(
      el("p", {
        class: "fine playlist-batch-note",
        text: `先显示前 ${shown} 首。播放全部和全选仍包含其余 ${tracks.length - shown} 首。`,
      }),
      el("button", {
        type: "button",
        class: "text-btn",
        style: "margin:0 16px 10px",
        onclick: () => {
          state.browseShown = tracks.length;
          renderResults();
        },
        text: "展开其余歌曲",
      })
    );
  }
  container.append(resultHead());
  const fragment = document.createDocumentFragment();
  tracks.slice(0, shown).forEach((track, index) => fragment.append(trackRow(track, index)));
  container.append(fragment);
}

function resultHead() {
  const allSelected = visibleResults().every((track) => state.selected.has(track.uid));
  return el(
    "div",
    { class: "result-head" },
    el(
      "label",
      { class: "check" },
      el("input", {
        type: "checkbox",
        id: "selectAll",
        checked: allSelected,
        "aria-label": "全选当前结果",
      })
    ),
    el("span", { text: "歌曲" }),
    el("span", { text: "专辑" }),
    el("span", { text: "时长" }),
    el("span", { text: "音质" }),
    el("span", { text: "音源" }),
    el("span", { text: "操作", style: "text-align:right" })
  );
}

function trackRow(track, index = 0) {
  const meta = sourceMeta(track.source);
  const selected = state.selected.has(track.uid);
  const playing = state.playing?.uid === track.uid;
  const isNew = !state.animatedRows.has(track.uid);
  if (isNew) state.animatedRows.add(track.uid);
  const row = el("div", {
    class: `track-row${selected ? " is-selected" : ""}${playing ? " is-playing" : ""}${state.unplayable[track.uid] ? " is-unplayable" : ""}${isNew ? " row-enter" : ""}`,
    title: state.unplayable[track.uid] ? "这首在公开音源里没有可播放的音频" : "点击播放，并从这首按顺序接着播",
    dataset: { uid: track.uid },
    style: `--i:${Math.min(index, 12)}`,
  });
  if (isNew) {
    row.addEventListener("animationend", () => row.classList.remove("row-enter"), { once: true });
  }

  row.append(
    el(
      "label",
      { class: "check" },
      el("input", {
        type: "checkbox",
        class: "row-check",
        checked: selected,
        "aria-label": `选择 ${track.title}`,
      })
    ),
    el(
      "div",
      { class: "track-main" },
      coverNode(track, "cover"),
      el(
        "div",
        { class: "track-text" },
        el("span", { class: "t-title", text: track.title, title: track.title }),
        el("span", { class: "t-artist", text: track.artist_text, title: track.artist_text })
      )
    ),
    el("div", { class: "t-album", text: track.album || "—", title: track.album || "" }),
    el("div", { class: "t-duration", text: track.duration ? fmtDuration(track.duration) : "—" }),
    el(
      "div",
      { class: "col-quality" },
      el("span", {
        class: `badge q-${track.max_quality}`,
        text: track.max_quality === "flac" ? "无损" : track.max_quality_label,
      })
    ),
    el(
      "div",
      { class: "col-source" },
      el(
        "span",
        { class: "source-pill" },
        el("span", { class: "dot", style: `--c:${safeColor(meta.accent)}` }),
        meta.short
      )
    ),
    el(
      "div",
      { class: "row-actions" },
      el(
        "button",
        {
          type: "button",
          class: "row-btn",
          dataset: { act: "preview" },
          title: "试听",
          "aria-label": `试听 ${track.title}`,
        },
        icon("play")
      ),
      el(
        "button",
        {
          type: "button",
          class: `row-btn${isFavorite(track) ? " is-fav" : ""}`,
          dataset: { act: "favorite" },
          title: isFavorite(track) ? "取消收藏" : "收藏",
          "aria-label": `${isFavorite(track) ? "取消收藏" : "收藏"} ${track.title}`,
          "aria-pressed": isFavorite(track) ? "true" : "false",
        },
        icon("heart")
      ),
      PUBLIC_WEB
        ? null
        : el(
            "button",
            {
              type: "button",
              class: "row-btn is-accent",
              dataset: { act: "download" },
              title: "下载",
              "aria-label": `下载 ${track.title}`,
            },
            icon("download")
          ),
      el(
        "button",
        {
          type: "button",
          class: "row-btn",
          dataset: { act: "playlist" },
          title: "加入歌单",
          "aria-label": `把 ${track.title} 加入歌单`,
        },
        icon("plus")
      )
    )
  );
  return row;
}

function skeletonRow(index) {
  return el(
    "div",
    { class: "skeleton-row" },
    el("span"),
    el(
      "div",
      { class: "track-main" },
      el("span", { class: "sk sk-cover" }),
      el("div", { style: "flex:1" }, el("div", { class: "sk sk-title" }), el("div", { class: "sk sk-sub" }))
    ),
    el("span", { class: "sk sk-album" }),
    el("span", { class: "sk sk-duration" }),
    el("span", { class: "sk sk-quality" }),
    el("span", { class: "sk sk-source" }),
    el("span")
  );
}

function emptyResults() {
  return el(
    "div",
    { class: "blank-state" },
    el(
      "div",
      { class: "blank-art", "aria-hidden": "true" },
      ...[28, 54, 42, 72, 46, 62, 34, 58, 40, 68, 44, 60].map((height) =>
        el("span", { style: `--h:${height}%` })
      )
    ),
    el("h2", { text: "没有找到" }),
    el("p", { text: "换个关键词试试，或者打开更多音源。" }),
    el(
      "div",
      { class: "suggestions" },
      ...SUGGESTIONS.slice(0, 3).map((keyword) =>
        el("button", { type: "button", dataset: { q: keyword }, text: keyword })
      )
    )
  );
}

function normalizeCoverUrl(url) {
  let image = String(url || "").trim().replaceAll("{size}", "240");
  if (image.startsWith("//")) image = `https:${image}`;
  else if (/^http:\/\/([^/]+\.)?kugou\.com\//i.test(image)) image = `https://${image.slice(7)}`;
  return /^https?:\/\//i.test(image) ? image : "";
}

function coverNode(track, className) {
  const coverUrl = normalizeCoverUrl(track.cover_url);
  if (coverUrl) {
    const image = el("img", {
      class: className,
      src: coverUrl,
      alt: "",
      loading: "lazy",
      referrerpolicy: "no-referrer",
    });
    image.addEventListener("error", () => {
      image.replaceWith(fallbackCover(className));
    }, { once: true });
    return image;
  }
  return fallbackCover(className);
}

function fallbackCover(className) {
  return el("div", { class: `${className} cover-fallback` }, icon("music"));
}

function updateSelectionBar() {
  const bar = $("#selectionBar");
  const count = state.selected.size;
  bar.hidden = count === 0;
  $("#selectionCount").textContent = String(count);
  const formatNote = $("#selectionFormat");
  if (formatNote) {
    formatNote.textContent = state.formatFilter === "all" ? "" : `· ${formatFilterLabel()}`;
  }
}

function formatEmpty() {
  return el(
    "div",
    { class: "blank-state" },
    el("h2", { text: "这个格式下没有歌曲" }),
    el("p", { text: `当前筛选是${formatFilterLabel()}。可以改成「全部格式」再看。` }),
    el("button", {
      type: "button",
      class: "btn btn-ghost",
      onclick: () => setFormatFilter("all"),
      text: "显示全部格式",
    })
  );
}

/* ---------- 下载 ---------- */

const DOWNLOAD_BATCH = 200;

function trackPayload(track) {
  return {
    uid: track.uid,
    source: track.source,
    source_id: track.source_id,
    title: track.title,
    artists: track.artists || [],
    album: track.album || "",
    duration: track.duration || 0,
    cover_url: track.cover_url || "",
    qualities: track.qualities || [],
  };
}

async function rememberTracks(tracks) {
  const payload = (tracks || []).filter((track) => track && track.source && track.source_id).map(trackPayload);
  if (!payload.length) return;
  try {
    await api("/api/tracks/remember", {
      method: "POST",
      body: JSON.stringify({ tracks: payload }),
    });
  } catch {
    /* 记住失败时，仍按原来的编号去试听 */
  }
}

async function enqueueTracks(tracks, hooks = {}) {
  if (PUBLIC_WEB) {
    toast("网页版先试听", "下载请使用电脑或手机上的音乐坞。边听边下载也只在电脑版和安卓版提供。登录后可以把喜欢的歌收藏或放进歌单。", "info");
    return;
  }
  if (!tracks.length) return;
  const matched = hooks.ignoreFormat ? tracks.filter(Boolean) : tracks.filter((track) => trackMatchesFormat(track));
  const skippedFormat = tracks.length - matched.length;
  if (!matched.length) {
    toast("没有可下载的歌曲", `所选曲目没有${formatFilterLabel()}。换一个格式再试。`, "error");
    return;
  }
  const unique = [];
  const seen = new Set();
  let skippedDuplicate = 0;
  for (const track of matched) {
    if (seen.has(track.uid)) {
      skippedDuplicate += 1;
      continue;
    }
    seen.add(track.uid);
    unique.push(track);
  }
  const quality = downloadQuality();
  let added = 0;
  let skippedSaved = 0;
  let skippedQueued = 0;
  try {
    for (let offset = 0; offset < unique.length; offset += DOWNLOAD_BATCH) {
      const chunk = unique.slice(offset, offset + DOWNLOAD_BATCH);
      const done = Math.min(offset + chunk.length, unique.length);
      if (typeof hooks.onProgress === "function") {
        hooks.onProgress(`正在加入 ${done} / ${unique.length}`);
      }
      const payload = await api("/api/downloads", {
        method: "POST",
        body: JSON.stringify({
          items: chunk.map((track) => trackPayload(track)),
          quality,
        }),
      });
      added += Number(payload.count) || 0;
      skippedSaved += Number(payload.skipped_saved) || 0;
      skippedQueued += Number(payload.skipped_queued) || 0;
      skippedDuplicate += Number(payload.skipped_duplicate) || 0;
    }
  } catch (error) {
    const prefix = added ? `已加入 ${added} 首。` : "";
    toast(
      "加入队列失败",
      `${prefix}${error.message} 已经加入的不会重复，可以再点一次下载，补上下载失败前还没进队列的歌。`,
      "error",
      7000
    );
    throw error;
  }
  const skippedBits = [];
  if (skippedSaved) skippedBits.push(`曲库已有 ${skippedSaved} 首`);
  if (skippedQueued) skippedBits.push(`队列里已有 ${skippedQueued} 首`);
  if (skippedDuplicate) skippedBits.push(`重复 ${skippedDuplicate} 首`);
  if (skippedFormat) skippedBits.push(`不符合当前格式 ${skippedFormat} 首`);
  if (!added) {
    if (!hooks.quiet) {
      toast(
        "没有新的下载",
        skippedBits.length
          ? `已跳过：${skippedBits.join("，")}。不会重复下载。`
          : "这些歌已经在曲库或下载队列里，不会重复下载。",
        "info",
        5600
      );
    }
    return;
  }
  let detail = `已加入 ${added} 首 · ${downloadQualityLabel(quality)}，会按顺序下载`;
  if (skippedBits.length) detail += `。已跳过：${skippedBits.join("，")}`;
  if (hooks.quiet) toast("边听边下载", detail, "success", 2800);
  else toast("已加入队列", detail, "success", added > 80 ? 7000 : 4200);
  ambientPulse();
  if (!hooks.quiet) openQueue();
  refreshQueue();
}

function maybeListenDownload(track) {
  if (PUBLIC_WEB || !state.listenDownload || !track) return;
  enqueueTracks([track], { quiet: true, ignoreFormat: true }).catch(() => {});
}

let queuePoll = 0;

function startQueuePoll() {
  if (queuePoll) return;
  queuePoll = window.setInterval(() => {
    refreshQueue();
  }, 2000);
}

async function refreshQueue() {
  try {
    state.queue = await api("/api/downloads");
    renderQueue();
  } catch {
    /* 下一轮再同步 */
  }
}

let eventRetry = 0;

function connectEvents() {
  startQueuePoll();
  if (state.events) {
    try {
      state.events.close();
    } catch {
      /* 旧连接关掉即可 */
    }
  }
  const events = new EventSource(appUrl("/api/events"));
  state.events = events;
  events.onmessage = (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    if (payload.type === "snapshot") {
      state.queue = payload.data;
      renderQueue();
      const resumed = Number(payload.data?.resumed) || 0;
      if (resumed > 0 && !state.resumeNotified) {
        state.resumeNotified = true;
        toast("继续下载", `已恢复 ${resumed} 首没下完的歌，正在接着下。`, "info", 4200);
      }
      return;
    }
    if (payload.type === "job") {
      applyJob(payload.job);
      return;
    }
    if (payload.type === "job_removed") {
      removeQueueJob(payload.id);
      return;
    }
    if (payload.type === "library") {
      refreshLibraryStats();
      if (state.view === "library") loadLibrary();
    }
  };
  events.onerror = () => {
    if (state.events !== events) return;
    events.close();
    state.events = null;
    window.clearTimeout(eventRetry);
    eventRetry = window.setTimeout(connectEvents, 2000);
  };
}

function currentListedTracks() {
  const tracks = [];
  const seen = new Set();
  const push = (track) => {
    if (!track || !track.uid || seen.has(track.uid)) return;
    seen.add(track.uid);
    tracks.push(track);
  };
  for (const track of state.results.values()) push(track);
  for (const track of state.modalPlaylist?.payload?.tracks || []) push(track);
  for (const entry of state.playQueue || []) {
    if (entry.kind !== "library") push(entry.item);
  }
  return tracks;
}

let sleepResumeTimer = 0;

function resumeAfterSleep() {
  if (document.visibilityState === "hidden") return;
  window.clearTimeout(sleepResumeTimer);
  sleepResumeTimer = window.setTimeout(() => {
    refreshQueue();
    if (!state.events || state.events.readyState === EventSource.CLOSED) connectEvents();
    const tracks = currentListedTracks();
    if (tracks.length) rememberTracks(tracks);
  }, 400);
}

function applyJob(job) {
  const wasDone = state.queue.recent.some((item) => item.id === job.id && item.status === job.status);
  state.queue.active = state.queue.active.filter((item) => item.id !== job.id);
  state.queue.recent = state.queue.recent.filter((item) => item.id !== job.id);
  if (ACTIVE_STATES.has(job.status)) {
    state.queue.active.unshift(job);
  } else {
    state.queue.recent.unshift(job);
    state.queue.recent = state.queue.recent.slice(0, 30);
    if (!wasDone && job.status === "done") {
      toast("下载完成", job.note || `${job.track.title} · ${job.quality_label}`, "success", 5200);
      refreshLibraryStats();
      if (state.view === "library") loadLibrary();
    }
    if (!wasDone && job.status === "failed") {
      const now = Date.now();
      if (now - state.failToastAt > 4500) {
        state.failToastAt = now;
        if (job.error === "存在同名文件，跳过下载") {
          toast("存在同名文件，跳过下载", job.track.title, "info", 4200);
        } else {
          toast("下载失败", `${job.track.title}：${job.error}`, "error", 6200);
        }
      }
    }
  }
  renderQueue();
}

function renderQueue() {
  const activeContainer = $("#queueActive");
  const recentContainer = $("#queueRecent");
  activeContainer.replaceChildren();
  recentContainer.replaceChildren();
  const activeCount = state.queue.active.length;
  const runningCount = state.queue.active.filter((job) => job.status !== "queued").length;
  const queuedCount = activeCount - runningCount;
  $("#queueCount").hidden = activeCount === 0;
  $("#queueCount").textContent = String(activeCount);
  $("#queueSummary").textContent = !activeCount
    ? state.queue.recent.length
      ? "队列空闲"
      : "还没有任务"
    : runningCount
      ? `正在下载 ${runningCount} 首${queuedCount ? `，还有 ${queuedCount} 首排队` : ""}`
      : `${queuedCount} 首排队，马上开始`;

  if (!activeCount) {
    activeContainer.append(el("p", { class: "queue-empty", text: "队列空闲。搜索后点下载即可。" }));
  } else {
    const rank = { downloading: 0, tagging: 1, resolving: 2, queued: 3 };
    const ordered = state.queue.active.slice().sort((a, b) => {
      return (rank[a.status] ?? 9) - (rank[b.status] ?? 9) || (a.created_at || 0) - (b.created_at || 0);
    });
    const visible = ordered.slice(0, 24);
    for (const job of visible) activeContainer.append(queueItem(job, true));
    if (activeCount > visible.length) {
      activeContainer.append(
        el("p", {
          class: "queue-empty",
          text: `还有 ${activeCount - visible.length} 首在排队，会按顺序下载，不会重复加入。`,
        })
      );
    }
  }

  const failedJobs = (state.queue.recent || []).filter((job) => job.status === "failed" && job.error !== "存在同名文件，跳过下载");
  const clearableJobs = (state.queue.recent || []).filter((job) => job.status === "failed" || job.status === "canceled");
  const retryAll = $("#retryFailedBtn");
  if (retryAll) retryAll.hidden = failedJobs.length === 0;
  const clearFailed = $("#clearFailedBtn");
  if (clearFailed) clearFailed.hidden = clearableJobs.length === 0;

  if (!state.queue.recent.length) {
    recentContainer.append(el("p", { class: "queue-empty", text: "还没有完成的任务。" }));
  } else {
    for (const job of state.queue.recent.slice(0, 30)) recentContainer.append(queueItem(job, false));
  }
}

function queueItem(job, active) {
  const percent = Math.max(0, Math.min(100, Number(job.percent) || 0));
  const subtitle = active
    ? job.status === "downloading"
      ? `${fmtBytes(job.bytes_done)} / ${fmtBytes(job.bytes_total)} · ${fmtSpeed(job.speed) || "连接中"}`
      : job.status_text
    : job.status === "done"
      ? `${job.quality_label || ""} · ${fmtBytes(job.bytes_done)}`
      : job.error || job.status_text;
  const canRetry = !active && (job.status === "failed" || job.status === "canceled");
  const sameName = job.error === "存在同名文件，跳过下载";

  const item = el(
    "div",
    { class: `queue-item${canRetry ? " is-retryable" : ""}` },
    coverNode(job.track, "cover"),
    el(
      "div",
      { style: "min-width:0" },
      el("div", { class: "q-title", text: job.track.title, title: job.track.title }),
      el("div", { class: "q-sub", text: `${job.track.artist_text} · ${subtitle}` }),
      active
        ? el(
            "div",
            {},
            el("div", { class: "q-progress" }, el("span", { style: `width:${percent}%` })),
            el(
              "div",
              { class: "q-meta" },
              el("span", { text: job.status === "downloading" ? `${percent.toFixed(1)}%` : job.status_text }),
              el("span", { text: job.note || job.quality_label || "" })
            )
          )
        : null,
      canRetry
        ? el(
            "div",
            { class: "q-actions" },
            sameName
              ? null
              : el(
                  "button",
                  {
                    type: "button",
                    class: "text-btn",
                    onclick: () => retryFailedDownload(job),
                  },
                  "重新下载"
                ),
            el(
              "button",
              {
                type: "button",
                class: "text-btn",
                onclick: () => searchFailedDownload(job),
              },
              "去搜索"
            ),
            el(
              "button",
              {
                type: "button",
                class: "text-btn",
                onclick: () => removeQueueRecord(job),
              },
              "删除"
            )
          )
        : null
    ),
    active
      ? el(
          "button",
          {
            type: "button",
            class: "icon-btn q-cancel",
            title: "取消",
            "aria-label": "取消下载",
            onclick: () => cancelJob(job.id),
          },
          icon("close")
        )
      : el(
          "button",
          {
            type: "button",
            class: "icon-btn q-cancel",
            title: "从队列移除",
            "aria-label": `从队列移除 ${job.track.title}`,
            onclick: () => removeQueueRecord(job),
          },
          icon("close")
        )
  );
  return item;
}

function failedSearchKeyword(job) {
  const title = String(job?.track?.title || "").trim();
  const artist = String(job?.track?.artist_text || (job?.track?.artists || [])[0] || "").trim();
  return [title, artist].filter(Boolean).join(" ");
}

async function retryFailedDownload(job) {
  if (!job?.id) return;
  try {
    const payload = await api(`/api/downloads/${encodeURIComponent(job.id)}/retry`, { method: "POST" });
    if (!payload.count) {
      toast("没有重新加入", "这首歌已经在曲库或下载队列里。", "info", 4200);
      return;
    }
    toast("已重新下载", `${job.track.title} 会再找一遍公开音源。`, "success", 4200);
    refreshQueue();
  } catch (error) {
    toast("重新下载失败", error.message || "这首歌暂时加不回队列。", "error");
  }
}

async function retryAllFailedDownloads() {
  const button = $("#retryFailedBtn");
  if (button) button.disabled = true;
  try {
    const payload = await api("/api/downloads/retry-failed", { method: "POST" });
    if (!payload.count) {
      toast("没有可重试的失败歌曲", "同名跳过的歌不会自动再下。可以点「去搜索」另找公开版本。", "info", 5200);
      return;
    }
    toast("已重新加入队列", `正在重新下载 ${payload.count} 首失败歌曲。`, "success", 4600);
    refreshQueue();
  } catch (error) {
    toast("重试失败", error.message || "失败歌曲暂时加不回队列。", "error");
  } finally {
    if (button) button.disabled = false;
  }
}

function removeQueueJob(jobId) {
  if (!jobId) return;
  state.queue.active = (state.queue.active || []).filter((item) => item.id !== jobId);
  state.queue.recent = (state.queue.recent || []).filter((item) => item.id !== jobId);
  renderQueue();
}

async function removeQueueRecord(job) {
  if (!job?.id) return;
  try {
    await api(`/api/downloads/${encodeURIComponent(job.id)}`, { method: "DELETE" });
    removeQueueJob(job.id);
    toast("已从队列移除", job.track?.title || "这条记录已去掉，本地文件还在。", "success", 3200);
  } catch (error) {
    toast("删除失败", error.message || "这条记录暂时删不掉。", "error");
  }
}

async function clearFailedDownloads() {
  const button = $("#clearFailedBtn");
  if (button) button.disabled = true;
  try {
    const payload = await api("/api/downloads/clear-failed", { method: "POST" });
    if (!payload.count) {
      toast("没有可清除的失败记录", "队列里已经没有失败或取消的任务。", "info", 3600);
      return;
    }
    toast("已清除失败记录", `去掉了 ${payload.count} 条失败或取消的记录，本地文件还在。`, "success", 4200);
    refreshQueue();
  } catch (error) {
    toast("清除失败", error.message || "失败记录暂时清不掉。", "error");
  } finally {
    if (button) button.disabled = false;
  }
}

function searchFailedDownload(job) {
  const keyword = failedSearchKeyword(job);
  if (!keyword) {
    toast("没法搜索", "这首歌没有可用的歌名。", "error");
    return;
  }
  closeQueue();
  switchView("search");
  const input = $("#searchInput");
  if (input) input.value = keyword;
  runSearch(keyword);
}

async function cancelJob(jobId) {
  try {
    await api(`/api/downloads/${jobId}`, { method: "DELETE" });
  } catch (error) {
    toast("取消失败", error.message, "error");
  }
}

function openQueue() {
  $("#queueDrawer").classList.add("is-open");
  $("#queueDrawer").setAttribute("aria-hidden", "false");
  $("#overlay").hidden = false;
  document.body.classList.add("drawer-open");
  renderQueue();
  refreshQueue();
}

function closeQueue() {
  $("#queueDrawer").classList.remove("is-open");
  $("#queueDrawer").setAttribute("aria-hidden", "true");
  $("#overlay").hidden = true;
  document.body.classList.remove("drawer-open");
}

async function openMusicFolder() {
  try {
    await api("/api/open-folder", { method: "POST", body: "{}" });
  } catch (error) {
    toast("无法打开目录", error.message, "error");
  }
}

async function openOfficialSite() {
  if (PUBLIC_WEB) {
    location.href = "https://www.ak129.cn/musicdock/";
    return;
  }
  try {
    await api("/api/open-site", { method: "POST", body: "{}" });
  } catch (error) {
    toast("无法打开官网", error.message || "请在浏览器打开 https://www.ak129.cn/musicdock/", "error");
  }
}

/* ---------- 曲库 ---------- */

async function loadLibrary() {
  const container = $("#libraryList");
  if (!state.library.length) {
    container.replaceChildren(
      ...Array.from({ length: 4 }, () => skeletonRow(0))
    );
  }
  try {
    const payload = await api("/api/library?limit=20000");
    state.library = payload.items;
    const stats = payload.stats || { count: 0, size: 0 };
    const shown = state.library.length;
    $("#libraryStats").textContent = stats.count
      ? `${stats.count} 首 · ${fmtBytes(stats.size)}${shown < stats.count ? ` · 已显示 ${shown} 首` : ""}${libraryPlaceText()}`
      : "还没有下载记录。";
    renderLibrary();
  } catch (error) {
    container.replaceChildren(el("p", { class: "queue-empty", text: `曲库加载失败：${error.message}` }));
  }
}

function renderLibrary() {
  const container = $("#libraryList");
  container.replaceChildren();
  const keyword = state.libraryFilter.toLowerCase();
  const items = state.library.filter((item) => {
    if (!keyword) return true;
    return `${item.title} ${item.artist_text} ${item.album || ""}`.toLowerCase().includes(keyword);
  });

  if (!items.length) {
    container.append(
      el(
        "div",
        { class: "library-empty" },
        el("h2", { text: state.library.length ? "没有匹配的曲目" : "曲库还是空的" }),
        el("p", {
          text: state.library.length ? "换个筛选词试试。" : "去搜索页找一首歌，下载后会出现在这里。",
        }),
        state.library.length
          ? null
          : el(
              "button",
              { class: "btn btn-primary", type: "button", onclick: () => switchView("search") },
              "去搜索"
            )
      )
    );
    return;
  }

  container.append(listPlayBar(items.length, () => playVisibleList(items, "library"), {
    memory: currentListMemory("library"),
    kind: "library",
    onResume: () => playVisibleList(items, "library", { resume: true }),
  }));
  container.append(
    el(
      "div",
      { class: "lib-head" },
      el("span", { text: "歌曲" }),
      el("span", { text: "音质" }),
      el("span", { text: "音源" }),
      el("span", { text: "大小" }),
      el("span", { text: "下载时间" }),
      el("span", { text: "操作", style: "text-align:right" })
    )
  );

  for (const item of items) {
    const meta = sourceMeta(item.source);
    const playing = state.playing?.kind === "library" && String(state.playing.id) === String(item.id);
    const row = el("div", {
      class: `lib-row${playing ? " is-playing" : ""}`,
      dataset: { id: String(item.id) },
    });
    row.append(
      el(
        "div",
        { class: "track-main" },
        coverNode({ cover_url: item.cover_url }, "cover"),
        el(
          "div",
          { class: "track-text" },
          el("span", { class: "t-title", text: item.title, title: item.title }),
          el(
            "span",
            { class: "t-artist" },
            item.artist_text,
            item.exists === false ? el("span", { class: "lib-missing", text: " · 文件已丢失" }) : null
          )
        )
      ),
      el(
        "div",
        {},
        el("span", {
          class: `badge q-${item.quality || "unknown"}`,
          text: item.quality === "flac" ? "无损" : item.quality === "320k" ? "320K" : item.quality === "128k" ? "128K" : "未知",
        })
      ),
      el(
        "div",
        { class: "lib-source" },
        el(
          "span",
          { class: "source-pill" },
          el("span", { class: "dot", style: `--c:${safeColor(meta.accent)}` }),
          meta.short
        )
      ),
      el("div", { class: "lib-size", text: fmtBytes(item.size) }),
      el("div", { class: "lib-date", text: (item.created_at || "").replace("T", " ").slice(0, 16) }),
      el(
        "div",
        { class: "row-actions" },
        el(
          "button",
          { type: "button", class: "row-btn", dataset: { lib: "play", id: String(item.id) }, title: "播放", "aria-label": "播放" },
          icon("play")
        ),
        el(
          "button",
          { type: "button", class: "row-btn", dataset: { lib: "cover", id: String(item.id) }, title: "下载专辑封面", "aria-label": "下载专辑封面" },
          icon("download")
        ),
        el(
          "button",
          { type: "button", class: "row-btn", dataset: { lib: "reveal", id: String(item.id) }, title: state.isWindows ? "在资源管理器中显示" : "在 Finder 中显示", "aria-label": "在文件夹中显示" },
          icon("folder")
        ),
        el(
          "button",
          { type: "button", class: "row-btn", dataset: { lib: "delete", id: String(item.id) }, title: "删除", "aria-label": "删除" },
          icon("trash")
        )
      )
    );
    container.append(row);
  }
}

function coverFilename(header, fallback) {
  if (!header) return fallback;
  const utf8 = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1]);
    } catch {
      return fallback;
    }
  }
  const plain = header.match(/filename="?([^";]+)"?/i);
  return plain ? plain[1] : fallback;
}

async function handleLibraryAction(event) {
  const button = event.target.closest("[data-lib]");
  if (!button) return;
  const id = Number(button.dataset.id);
  const item = state.library.find((entry) => entry.id === id);
  if (!item) return;
  if (button.dataset.lib === "play") {
    playLibraryItem(item, { list: visibleLibraryItems() });
    return;
  }
  if (button.dataset.lib === "cover") {
    try {
      const response = await fetch(`/api/library/${id}/cover`);
      if (!response.ok) {
        let detail = "这首没有可用封面";
        try {
          detail = (await response.json()).detail || detail;
        } catch {}
        throw new Error(detail);
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = coverFilename(
        response.headers.get("Content-Disposition"),
        `${item.artist_text} - ${item.title}.jpg`
      );
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(objectUrl);
      toast("封面已保存", item.title, "success");
    } catch (error) {
      toast("没有取到封面", error.message, "error");
    }
    return;
  }
  if (button.dataset.lib === "reveal") {
    try {
      await api(`/api/library/${id}/reveal`, { method: "POST", body: "{}" });
    } catch (error) {
      toast("无法定位文件", error.message, "error");
    }
    return;
  }
  if (button.dataset.lib === "delete") {
    const ok = await confirmDialog(
      "删除这首？",
      `会同时删除本地文件「${item.title}」。这个操作不能撤销。`
    );
    if (!ok) return;
    // Windows 上正在播放的文件被播放器占着，直接删会失败；
    // 先关掉播放器把文件句柄放掉，等一小会儿再发删除请求。
    if (state.playing && state.playing.kind === "library" && state.playing.id === id) {
      closePlayer();
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    try {
      await api(`/api/library/${id}?delete_file=true`, { method: "DELETE" });
      state.library = state.library.filter((entry) => entry.id !== id);
      renderLibrary();
      refreshLibraryStats();
      toast("已删除", item.title, "success");
    } catch (error) {
      toast("删除失败", error.message, "error");
    }
  }
}

/* ---------- 歌词（顶部单行，可拖动） ---------- */

const LRC_TIME = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
const LYRICS_POS_KEY = "musicdock.lyrics.pos.v2";
const LYRICS_STYLE_KEY = "musicdock.lyrics.style.v2";
const LYRICS_STYLES = ["line", "pair", "full"];

function parseLrc(text) {
  const lines = [];
  for (const raw of String(text || "").split(/\r?\n/)) {
    const stamps = [...raw.matchAll(LRC_TIME)];
    const content = raw.replace(/\[[^\]]*\]/g, "").trim();
    if (!stamps.length || !content) continue;
    for (const match of stamps) {
      const fraction = match[3] ? Number(`0.${match[3].padEnd(3, "0")}`) : 0;
      lines.push({
        time: Number(match[1]) * 60 + Number(match[2]) + fraction,
        text: content,
      });
    }
  }
  return lines.sort((a, b) => a.time - b.time);
}

function currentLyricsStyle() {
  return LYRICS_STYLES.includes(state.lyrics.style) ? state.lyrics.style : "full";
}

function lyricScrollBehavior() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
}

function setLyricText(text, next = "") {
  $("#lyricsText").textContent = text;
  const nextNode = $("#lyricsNext");
  if (!nextNode) return;
  const showNext = currentLyricsStyle() === "pair" && Boolean(next);
  nextNode.hidden = !showNext;
  nextNode.textContent = showNext ? next : "";
}

function markLyricsStyleButtons() {
  const style = currentLyricsStyle();
  document.querySelectorAll("[data-lyrics-style]").forEach((button) => {
    const on = button.dataset.lyricsStyle === style;
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function setLyricsButton(open) {
  const button = $("#playerLyrics");
  button.classList.toggle("is-on", open);
  button.setAttribute("aria-pressed", open ? "true" : "false");
}

function detachedLyricsReady() {
  return Boolean(desktopLyricsBridge());
}

function syncDetachedLyrics() {
  const api = desktopLyricsBridge();
  if (!api) return;
  const show = Boolean(state.lyrics.open && state.playing);
  const action = show ? api.desktop_lyrics_show : api.desktop_lyrics_close;
  if (typeof action !== "function") return;
  Promise.resolve(action.call(api)).catch(() => {});
}

function applyLyricsPresentation() {
  const style = currentLyricsStyle();
  const open = Boolean(state.lyrics.open);
  const float = $("#lyricsFloat");
  if (detachedLyricsReady()) {
    float.hidden = true;
    if (open && style === "full") state.lyrics.from = "lyrics";
    if (!$("#nowPlaying")?.hidden && state.lyrics.from === "lyrics") {
      closeNowPlaying({ keepLyrics: true });
    }
    markLyricsStyleButtons();
    setLyricsButton(open || !$("#nowPlaying")?.hidden);
    syncDetachedLyrics();
    return;
  }
  float.hidden = !(open && (style === "line" || style === "pair"));
  float.classList.toggle("is-pair", style === "pair");
  $("#nowPlayingCard")?.classList.toggle("is-lyrics-focus", open && style === "full");
  markLyricsStyleButtons();
  setLyricsButton(open || !$("#nowPlaying")?.hidden);
  if (open && style === "full") openNowPlaying({ from: "lyrics", focus: false });
  else if (state.lyrics.from === "lyrics") closeNowPlaying({ keepLyrics: true });
  if (!float.hidden) clampLyricsPosition();
}

function resetLyrics() {
  state.lyrics.lines = [];
  state.lyrics.active = -1;
  state.lyrics.token += 1;
  if (state.lyrics.open) setLyricText("正在加载歌词…");
  renderNowPlayingLyrics("正在加载歌词…");
}

function attachTranslations(lines, translated) {
  const extras = parseLrc(translated).filter((line) => line.text && line.text !== "//");
  if (!extras.length) return lines.map((line) => ({ ...line, trans: "" }));
  return lines.map((line) => {
    const hit = extras.find((item) => Math.abs(item.time - line.time) <= 0.4);
    return { ...line, trans: hit ? hit.text : "" };
  });
}

async function loadLyrics() {
  const playing = state.playing;
  if (!playing) return;
  const token = ++state.lyrics.token;
  state.lyrics.lines = [];
  state.lyrics.active = -1;
  if (state.lyrics.open) setLyricText("正在加载歌词…");
  renderNowPlayingLyrics("正在加载歌词…");
  const url =
    playing.kind === "library"
      ? `/api/library/${playing.id}/lyrics`
      : `/api/lyrics/${encodeURIComponent(playing.uid)}`;
  try {
    if (playing.kind !== "library") await rememberTracks([playing]);
    if (token !== state.lyrics.token) return;
    const payload = await api(url);
    if (token !== state.lyrics.token) return;
    const lyricPayload = payload?.lyrics && typeof payload.lyrics === "object" ? payload.lyrics : payload;
    const lines = attachTranslations(parseLrc(lyricPayload?.lrc), lyricPayload?.translated);
    state.lyrics.lines = lines;
    if (!lines.length) {
      setLyricText("这首暂时没有歌词");
      renderNowPlayingLyrics("这首暂时没有歌词");
      return;
    }
    syncLyrics($("#audio").currentTime || 0, true);
    renderNowPlayingLyrics();
  } catch {
    if (token !== state.lyrics.token) return;
    setLyricText("歌词加载失败");
    renderNowPlayingLyrics("歌词加载失败");
  }
}

function syncLyrics(current = 0, force = false) {
  const lines = state.lyrics.lines;
  if (!lines.length) return;
  let index = -1;
  for (let i = 0; i < lines.length; i += 1) {
    if (lines[i].time <= current + 0.12) index = i;
    else break;
  }
  if (index === state.lyrics.active && !force) return;
  state.lyrics.active = index;
  const shown = index >= 0 ? index : 0;
  const next = lines[shown + 1]?.text || "";
  const trans = currentLyricsStyle() === "line" ? "" : lines[shown].trans;
  setLyricText(trans ? `${lines[shown].text}  ${trans}` : lines[shown].text, next);
  highlightNowPlayingLyric(index);
}

function openLyrics() {
  if (!state.playing) {
    toast("还没有在播放", "先点一首歌，再看歌词。", "error");
    return;
  }
  state.lyrics.open = true;
  state.lyrics.from = currentLyricsStyle() === "full" ? "lyrics" : "";
  applyLyricsPresentation();
  if (!detachedLyricsReady()) {
    waitForPywebviewApi().then(() => applyLyricsPresentation()).catch(() => {});
  }
  if (!state.lyrics.lines.length) loadLyrics();
  else {
    syncLyrics($("#audio").currentTime || 0, true);
    renderNowPlayingLyrics();
  }
  if (currentLyricsStyle() === "full" && !detachedLyricsReady()) $("#nowPlayingClose")?.focus();
}

function closeLyrics(options = {}) {
  state.lyrics.open = false;
  const fromLyrics = state.lyrics.from === "lyrics";
  state.lyrics.from = "";
  $("#lyricsFloat").hidden = true;
  if (fromLyrics) closeNowPlaying({ keepLyrics: true });
  setLyricsButton(!$("#nowPlaying")?.hidden);
  if (!options.fromWindow) syncDetachedLyrics();
  $("#playerLyrics")?.focus();
}

function toggleLyrics() {
  if (state.lyrics.open) closeLyrics();
  else openLyrics();
}

function setLyricsStyle(style) {
  if (!LYRICS_STYLES.includes(style)) return;
  state.lyrics.style = style;
  try {
    localStorage.setItem(LYRICS_STYLE_KEY, style);
  } catch {
    /* 样式记不住也不影响这次显示 */
  }
  if (!state.playing) {
    markLyricsStyleButtons();
    return;
  }
  state.lyrics.open = true;
  state.lyrics.from = style === "full" ? "lyrics" : "";
  if (style !== "full") closeNowPlaying({ keepLyrics: true });
  applyLyricsPresentation();
  if (!state.lyrics.lines.length) loadLyrics();
  else {
    syncLyrics($("#audio").currentTime || 0, true);
    renderNowPlayingLyrics();
  }
}

function openNowPlaying(options = {}) {
  if (!state.playing) {
    toast("还没有在播放", "先点一首歌，再看封面和歌词。", "error");
    return;
  }
  const panel = $("#nowPlaying");
  if (!panel) return;
  const from = options.from === "lyrics" ? "lyrics" : "cover";
  state.lyrics.from = from;
  if (from === "lyrics") state.lyrics.open = true;
  panel.hidden = false;
  $("#nowPlayingCard")?.classList.toggle("is-lyrics-focus", from === "lyrics");
  $("#nowPlayingTitle").textContent = state.playing.title || "未在播放";
  $("#nowPlayingArtist").textContent = state.playing.artist_text || "";
  const cover = $("#nowPlayingCover");
  const fallback = $("#nowPlayingFallback");
  const url = normalizeCoverUrl(state.playing.cover_url);
  if (url) {
    cover.hidden = false;
    fallback.hidden = true;
    cover.src = url;
    cover.alt = `${state.playing.title || "歌曲"} 封面`;
    cover.onerror = () => {
      cover.hidden = true;
      fallback.hidden = false;
      fallback.replaceChildren(icon("music"));
    };
  } else if (state.playing.kind === "library" && state.playing.id) {
    cover.hidden = false;
    fallback.hidden = true;
    cover.src = appUrl(`/api/library/${state.playing.id}/cover`);
    cover.alt = `${state.playing.title || "歌曲"} 封面`;
    cover.onerror = () => {
      cover.hidden = true;
      fallback.hidden = false;
      fallback.replaceChildren(icon("music"));
    };
  } else {
    cover.hidden = true;
    cover.removeAttribute("src");
    fallback.hidden = false;
    fallback.replaceChildren(icon("music"));
  }
  markLyricsStyleButtons();
  setLyricsButton(true);
  if (!state.lyrics.lines.length) loadLyrics();
  else {
    renderNowPlayingLyrics();
    syncLyrics($("#audio").currentTime || 0, true);
  }
  if (options.focus !== false) $("#nowPlayingClose")?.focus();
}

function closeNowPlaying(options = {}) {
  const panel = $("#nowPlaying");
  if (panel) panel.hidden = true;
  $("#nowPlayingCard")?.classList.remove("is-lyrics-focus");
  if (!options.keepLyrics && state.lyrics.from === "lyrics") {
    state.lyrics.open = false;
    $("#lyricsFloat").hidden = true;
  }
  if (!options.keepLyrics) state.lyrics.from = "";
  setLyricsButton(Boolean(state.lyrics.open));
  if (!options.keepLyrics) $("#playerLyrics")?.focus();
}

function renderNowPlayingLyrics(message = "") {
  const box = $("#nowPlayingLyrics");
  if (!box || $("#nowPlaying")?.hidden) return;
  box.replaceChildren();
  if (message) {
    box.append(el("p", { class: "fine", text: message }));
    return;
  }
  if (!state.lyrics.lines.length) {
    box.append(el("p", { class: "fine", text: "这首暂时没有歌词" }));
    return;
  }
  state.lyrics.lines.forEach((line, index) => {
    const button = el("button", {
      type: "button",
      class: `now-playing-line${index === state.lyrics.active ? " is-active" : ""}`,
      onclick: () => {
        const audio = $("#audio");
        if (Number.isFinite(line.time)) audio.currentTime = line.time;
      },
    });
    button.append(el("span", { class: "now-playing-original", text: line.text }));
    if (line.trans) button.append(el("span", { class: "now-playing-trans", text: line.trans }));
    box.append(button);
  });
  highlightNowPlayingLyric(state.lyrics.active);
}

function highlightNowPlayingLyric(index) {
  const box = $("#nowPlayingLyrics");
  if (!box || $("#nowPlaying")?.hidden) return;
  [...box.querySelectorAll(".now-playing-line")].forEach((node, lineIndex) => {
    node.classList.toggle("is-active", lineIndex === index);
    node.classList.toggle("is-near", Math.abs(lineIndex - index) === 1);
  });
  const active = box.querySelector(".now-playing-line.is-active");
  active?.scrollIntoView({ block: "center", behavior: lyricScrollBehavior() });
}

function locatePlayingSong(options = {}) {
  if (!state.playing) {
    if (!options.quiet) toast("还没有在播放", "先点一首歌，再定位到列表。", "error");
    return;
  }
  const library = state.playing.kind === "library";
  const targetView = library ? "library" : "search";
  if (state.view !== targetView) switchView(targetView);
  const reveal = () => {
    const row = library
      ? document.querySelector(`.lib-row[data-id="${CSS.escape(String(state.playing.id))}"]`)
      : document.querySelector(`.track-row[data-uid="${CSS.escape(state.playing.uid)}"]`);
    if (!row) {
      if (!options.quiet) toast("这首不在当前列表里", "点播放栏的「播放列表」，可以回到正在播放的歌单。", "info");
      return;
    }
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    row.classList.remove("is-located");
    void row.offsetWidth;
    row.classList.add("is-located");
    window.setTimeout(() => row.classList.remove("is-located"), 1600);
    if (!options.quiet) toast("正在播放", state.playing.title || "这首歌", "success");
  };
  if (!library && state.browse) {
    const tracks = visibleResults();
    const index = tracks.findIndex((track) => track.uid === state.playing.uid);
    if (index >= (state.browseShown || 240)) {
      state.browseShown = tracks.length;
      renderResults();
    }
  }
  if (library && !document.querySelector(`.lib-row[data-id="${CSS.escape(String(state.playing.id))}"]`)) {
    loadLibrary().then(reveal);
    return;
  }
  window.requestAnimationFrame(reveal);
}

function dockLyricsFloat() {
  const node = $("#lyricsFloat");
  node.style.top = "auto";
  node.style.bottom = "";
  node.style.left = "50%";
  node.style.transform = "translateX(-50%)";
}

function clampLyricsPosition() {
  const node = $("#lyricsFloat");
  if (node.hidden || !node.style.left || node.style.left === "50%") return;
  const left = Math.min(
    Math.max(0, parseFloat(node.style.left) || 0),
    Math.max(0, window.innerWidth - node.offsetWidth)
  );
  const top = Math.min(
    Math.max(0, parseFloat(node.style.top) || 0),
    Math.max(0, window.innerHeight - node.offsetHeight)
  );
  node.style.left = `${left}px`;
  node.style.top = `${top}px`;
}

function initLyricsDrag() {
  const node = $("#lyricsFloat");
  try {
    const saved = JSON.parse(localStorage.getItem(LYRICS_POS_KEY) || "null");
    if (saved && Number.isFinite(saved.left) && Number.isFinite(saved.top)) {
      node.style.transform = "none";
      node.style.bottom = "auto";
      node.style.left = `${saved.left}px`;
      node.style.top = `${saved.top}px`;
      clampLyricsPosition();
    } else {
      dockLyricsFloat();
    }
  } catch {
    dockLyricsFloat();
  }

  let dragging = false;
  let startX = 0;
  let startY = 0;
  let originLeft = 0;
  let originTop = 0;

  node.addEventListener("pointerdown", (event) => {
    if (event.button !== undefined && event.button !== 0) return;
    if (event.target.closest("button")) return;
    const rect = node.getBoundingClientRect();
    dragging = true;
    node.classList.add("is-dragging");
    node.style.transform = "none";
    node.style.bottom = "auto";
    node.style.left = `${rect.left}px`;
    node.style.top = `${rect.top}px`;
    originLeft = rect.left;
    originTop = rect.top;
    startX = event.clientX;
    startY = event.clientY;
    try {
      node.setPointerCapture(event.pointerId);
    } catch {
      /* 某些浏览器拿不到指针捕获，不影响拖动 */
    }
    event.preventDefault();
  });

  node.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    const left = Math.min(
      Math.max(0, originLeft + event.clientX - startX),
      Math.max(0, window.innerWidth - node.offsetWidth)
    );
    const top = Math.min(
      Math.max(0, originTop + event.clientY - startY),
      Math.max(0, window.innerHeight - node.offsetHeight)
    );
    node.style.left = `${left}px`;
    node.style.top = `${top}px`;
  });

  const finish = (event) => {
    if (!dragging) return;
    dragging = false;
    node.classList.remove("is-dragging");
    try {
      node.releasePointerCapture(event.pointerId);
    } catch {
      /* 指针已经释放 */
    }
    localStorage.setItem(
      LYRICS_POS_KEY,
      JSON.stringify({
        left: Math.round(parseFloat(node.style.left) || 0),
        top: Math.round(parseFloat(node.style.top) || 0),
      })
    );
  };
  node.addEventListener("pointerup", finish);
  node.addEventListener("pointercancel", finish);
  window.addEventListener("resize", () => {
    clampLyricsPosition();
    fitPlaylistHitScroll($("#playlistHits .playlist-hit-list"));
  });
}

/* ---------- 播放器 ---------- */

function visibleLibraryItems() {
  const keyword = state.libraryFilter.toLowerCase();
  return state.library.filter((item) => {
    if (!keyword) return true;
    return `${item.title} ${item.artist_text} ${item.album || ""}`.toLowerCase().includes(keyword);
  });
}

function listPlayBar(count, onPlay, options = {}) {
  const memory = options.memory;
  const resumeIndex = memory ? rememberedListIndex(memory, null, options.kind === "library" ? "library" : "preview") : -1;
  const canResume = Boolean(memory && resumeIndex >= 0 && typeof options.onResume === "function");
  const title = memory?.title ? `《${memory.title}》` : "上次那首";
  return el(
    "div",
    { class: "list-playbar" },
    el(
      "div",
      { class: "list-play-actions" },
      canResume
        ? el(
            "button",
            {
              type: "button",
              class: "btn btn-primary list-play-all",
              onclick: options.onResume,
            },
            icon("play"),
            `继续播放 · 第 ${resumeIndex + 1} 首`
          )
        : null,
      el(
        "button",
        {
          type: "button",
          class: canResume ? "btn btn-ghost list-play-all" : "btn btn-primary list-play-all",
          onclick: onPlay,
        },
        icon("play"),
        canResume ? "从头播放" : `播放全部 ${count} 首`
      )
    ),
    el("span", {
      class: "fine",
      text: canResume
        ? `上次听到${title}。点其中一首，会从这首按顺序接着播。`
        : "点其中一首，会从这首按顺序播放。也可以点上一首、下一首。",
    })
  );
}

function playVisibleList(list, kind = "preview", options = {}) {
  if (!list.length) {
    toast("没有可播放的歌曲", "这个列表是空的。", "error");
    return;
  }
  let start = 0;
  if (options.resume) {
    const memory = currentListMemory(kind);
    const index = rememberedListIndex(memory, list, kind);
    if (index >= 0) {
      start = index;
      state.pendingSeek = Number(memory.position) || 0;
    }
  } else {
    state.pendingSeek = 0;
  }
  const item = list[start] || list[0];
  if (kind === "library") playLibraryItem(item, { list, playAll: true });
  else playTrack(item, { list, playAll: true });
}

function currentPlayPosition() {
  const audio = $("#audio");
  const current = Number(audio?.currentTime);
  if (Number.isFinite(current) && current > 0) return current;
  return Number(state.playPosition) || 0;
}

function currentListKey(kind = "") {
  if (kind === "library") return "library";
  if (state.browse) {
    const source = state.browse.source || "";
    const id = state.browse.id || "";
    const type = state.browse.kind || "playlist";
    if (source && id) return `${source}:${type}:${id}`;
    if (state.browse.title) return `browse:${source}:${state.browse.title}`;
  }
  const keyword = state.search.keyword || $("#searchInput")?.value.trim() || "";
  return keyword ? `search:${keyword}` : "";
}

function currentListMemory(kind = "") {
  const key = currentListKey(kind);
  let memory = key ? state.playMemory?.[key] : null;
  if (!memory && kind !== "library" && state.browse?.title) {
    memory = state.playMemory?.[`browse:${state.browse.source || ""}:${state.browse.title}`];
  }
  return memory && typeof memory === "object" ? memory : null;
}

function playbackMemoryKey() {
  if (state.playListKey) return state.playListKey;
  return currentListKey(state.playing?.kind === "library" ? "library" : "");
}

function refreshListPlayBar() {
  const current = document.querySelector(".list-playbar");
  if (!current) return;
  if (state.view === "library") {
    const items = visibleLibraryItems();
    if (!items.length) return;
    current.replaceWith(
      listPlayBar(items.length, () => playVisibleList(items, "library"), {
        memory: currentListMemory("library"),
        kind: "library",
        onResume: () => playVisibleList(items, "library", { resume: true }),
      })
    );
    return;
  }
  const tracks = visibleResults();
  if (!tracks.length) return;
  current.replaceWith(
    listPlayBar(tracks.length, () => playVisibleList(tracks), {
      memory: currentListMemory(),
      onResume: () => playVisibleList(tracks, "preview", { resume: true }),
    })
  );
}

function resumePausedTrack(options = {}) {
  const audio = $("#audio");
  if (!audio.getAttribute("src") || audio.paused) {
    togglePlayback();
    return;
  }
  if (!options.keepIfCurrent) togglePlayback();
}

function rememberedListIndex(memory, list, kind = "preview") {
  if (!memory) return -1;
  const rows = list || (kind === "library" ? visibleLibraryItems() : visibleResults());
  if (!rows.length) return -1;
  const uid = String(memory.uid || "");
  const found = rows.findIndex((item) => (kind === "library" ? `library:${item.id}` : item.uid) === uid || (kind === "library" && String(item.id) === uid));
  if (found >= 0) return found;
  const index = Number(memory.index);
  return Number.isInteger(index) && index >= 0 && index < rows.length ? index : -1;
}

function rememberCurrentPlayback() {
  const key = playbackMemoryKey();
  if (!key || !state.playing) return;
  const uid = state.playing.kind === "library" ? `library:${state.playing.id}` : state.playing.uid;
  if (!uid) return;
  const previous = state.playMemory?.[key];
  const next = { ...(state.playMemory || {}) };
  delete next[key];
  next[key] = {
    uid,
    index: Math.max(state.playIndex, 0),
    position: currentPlayPosition(),
    title: state.playing.title || "",
    kind: state.playing.kind === "library" ? "library" : "preview",
  };
  const keys = Object.keys(next);
  if (keys.length > 80) {
    for (const extra of keys.slice(0, keys.length - 80)) delete next[extra];
  }
  state.playMemory = next;
  if (!previous || previous.uid !== uid || previous.index !== next[key].index) refreshListPlayBar();
}

function applyPendingSeek(audio) {
  const seek = Number(state.pendingSeek) || 0;
  state.pendingSeek = 0;
  if (!audio || seek <= 1) return;
  const jump = () => {
    if (Number.isFinite(audio.duration) && audio.duration > 0) {
      audio.currentTime = Math.min(seek, Math.max(audio.duration - 0.4, 0));
    } else {
      audio.currentTime = seek;
    }
  };
  if (audio.readyState >= 1) jump();
  else audio.addEventListener("loadedmetadata", jump, { once: true });
}

function revealRememberedSong() {
  const memory = currentListMemory();
  const index = rememberedListIndex(memory);
  if (index < 0) return;
  if (state.browse && index >= (state.browseShown || 240)) {
    state.browseShown = visibleResults().length;
    renderResults();
  }
  const uid = visibleResults()[index]?.uid;
  if (!uid) return;
  window.requestAnimationFrame(() => {
    const row = document.querySelector(`.track-row[data-uid="${CSS.escape(uid)}"]`);
    row?.scrollIntoView({ block: "center", behavior: "smooth" });
  });
}

function queueForTrack(track) {
  const results = visibleResults();
  if (results.some((item) => item.uid === track.uid)) return results;
  const modalTracks = (state.modalPlaylist?.payload?.tracks || []).filter((item) => trackMatchesFormat(item));
  if (modalTracks.some((item) => item.uid === track.uid)) return modalTracks;
  return [track];
}

function armQueue(list, current, kind) {
  const key = kind === "library" ? String(current.id) : current.uid;
  const index = list.findIndex((item) => (kind === "library" ? String(item.id) : item.uid) === key);
  state.playQueue = list.map((item) => ({ kind, item }));
  state.playQueueTitle = playingListTitle(kind);
  state.playIndex = index >= 0 ? index : 0;
  state.playMisses = 0;
  state.heard = false;
  state.playListKey = currentListKey(kind === "library" ? "library" : "");
  rememberCurrentPlayback();
  scheduleSessionSave();
}

function markPlayingRow() {
  const uid = state.playing?.kind === "preview" ? state.playing.uid : "";
  const libraryId = state.playing?.kind === "library" ? String(state.playing.id) : "";
  document.querySelectorAll(".track-row").forEach((row) => {
    row.classList.toggle("is-playing", Boolean(uid) && row.dataset.uid === uid);
    row.classList.toggle("is-unplayable", Boolean(row.dataset.uid && state.unplayable[row.dataset.uid]));
  });
  document.querySelectorAll(".playlist-item").forEach((row) => {
    row.classList.toggle("is-unplayable", Boolean(row.dataset.uid && state.unplayable[row.dataset.uid]));
  });
  document.querySelectorAll(".lib-row").forEach((row) => {
    row.classList.toggle("is-playing", Boolean(libraryId) && row.dataset.id === libraryId);
  });
}

function playingListTitle(kind) {
  if (kind === "library") return "本地曲库";
  const browseId = String(state.browse?.id || "");
  const browseTitle = String(state.browse?.title || "").trim();
  if (browseTitle && browseId && browseId !== "playing") return browseTitle;
  if (browseId === "playing" && state.playQueueTitle) return state.playQueueTitle;
  const keyword = String(state.search.keyword || "").trim();
  if (keyword) return `搜索「${keyword}」`;
  return state.playQueueTitle || "正在播放";
}

function showPlayingList() {
  const queue = state.playQueue || [];
  if (!queue.length || !state.playing) {
    toast("还没有播放列表", "先播放一首歌，或点「播放全部」。", "info");
    return;
  }
  if (queue[0].kind === "library") {
    switchView("library");
    if (state.libraryFilter) {
      state.libraryFilter = "";
      const filter = $("#libraryFilter");
      if (filter) filter.value = "";
      renderLibrary();
    }
    locatePlayingSong();
    return;
  }
  const tracks = queue.map((entry) => entry.item).filter((item) => item?.uid);
  if (!tracks.length) {
    toast("播放列表是空的", "重新点一首歌后再打开。", "info");
    return;
  }
  switchView("search");
  const same =
    state.order.length === tracks.length && tracks.every((track, index) => state.order[index] === track.uid);
  if (!same) {
    if (!state.searchBackup && (state.order.length || state.search.keyword)) {
      state.searchBackup = {
        order: state.order.slice(),
        results: new Map(state.results),
        playlists: state.playlists.slice(),
        playlistError: state.playlistError,
        playlistSourceFilter: state.playlistSourceFilter,
        search: { ...state.search, status: { ...state.search.status } },
        animated: new Set(state.animatedRows),
      };
      state.browseReturn = "search";
    }
    showChartInResults({
      title: state.playQueueTitle || "正在播放",
      source: "",
      id: "playing",
      kind: "playlist",
      tracks,
    });
  }
  locatePlayingSong();
}

function queueLabel(fallback) {
  const total = state.playQueue.length;
  if (total > 1 && state.playIndex >= 0) return `${state.playIndex + 1}/${total}`;
  return fallback;
}

function showPlayer(entry, badge) {
  const audio = $("#audio");
  state.playing = entry;
  ambientPulse();
  resetLyrics();
  if (state.lyrics.open || !$("#nowPlaying")?.hidden) loadLyrics();
  if (!$("#nowPlaying")?.hidden) openNowPlaying({ from: state.lyrics.from || "cover", focus: false });
  const playerCover = normalizeCoverUrl(entry.cover_url);
  if (playerCover) {
    $("#playerCover").src = playerCover;
    $("#playerCover").hidden = false;
  } else {
    $("#playerCover").removeAttribute("src");
    $("#playerCover").hidden = true;
  }
  $("#playerTitle").textContent = entry.title;
  $("#playerArtist").textContent = entry.artist_text || "";
  $("#playerBadge").textContent = queueLabel(badge);
  $("#player").hidden = false;
  document.body.classList.add("player-open");
  audio.dataset.gen = String(++state.playToken);
  audio.dataset.fail = "";
  markPlayingRow();
  return audio;
}

function notePlaybackFailure(message) {
  const audio = $("#audio");
  if (!audio.dataset.gen || audio.dataset.fail === audio.dataset.gen) return;
  audio.dataset.fail = audio.dataset.gen;
  const queued = (state.playQueue || []).length > 1;
  if (!queued) {
    toast("试听失败", message, "error", 5600);
    $("#playerToggle").replaceChildren(icon("play"));
    document.body.classList.remove("is-playing");
    return;
  }
  state.playMisses += 1;
  if (state.playing?.uid) state.unplayable[state.playing.uid] = true;
  markPlayingRow();
  const paid = /付费|会员/.test(message);
  if (state.playMisses === 1) {
    toast(
      paid ? "有的歌是付费内容" : "有的歌暂时不能试听",
      paid
        ? "酷我、网易云、QQ 音乐和酷狗都没有公开音频时会自动跳过，继续播后面能听的歌。"
        : "会自动跳过，继续播放后面能公开播放的歌。",
      "info",
      4600
    );
  }
  const artist = $("#playerArtist");
  const skippedTitle = state.playing?.title || "这首";
  if (artist) {
    artist.textContent = paid
      ? `已跳过《${skippedTitle}》。这首是付费内容，正在继续…`
      : `已跳过《${skippedTitle}》，正在继续…`;
  }
  if (!advancePlayback(1, true)) {
    $("#playerToggle").replaceChildren(icon("play"));
    document.body.classList.remove("is-playing");
    if (state.heard) {
      toast("列表播放完了", "后面没有能公开试听的歌了。", "info", 3600);
    } else {
      toast(
        "这个列表没有可公开试听的歌",
        "付费歌曲不会改播广告。可以换一首，或先下载再从曲库播放。",
        "error",
        6200
      );
    }
  }
}

function rejectShortAdvertisement() {
  const audio = $("#audio");
  const expected = Number(state.playing?.duration) || 0;
  const actual = audio.duration;
  if (expected < 45 || !Number.isFinite(actual) || actual <= 0 || actual > 25) {
    state.playMisses = 0;
    return;
  }
  audio.pause();
  notePlaybackFailure("这首试听是广告，已跳过。");
}

function advancePlayback(step, quiet = false) {
  const queue = state.playQueue || [];
  if (!queue.length) return false;
  const index = state.playIndex + step;
  if (index < 0 || index >= queue.length) {
    if (!quiet && step > 0) toast("列表播放完了", "已经是最后一首。", "info", 2600);
    return false;
  }
  state.playIndex = index;
  state.pendingSeek = 0;
  rememberCurrentPlayback();
  scheduleSessionSave();
  const entry = queue[index];
  if (entry.kind === "library") playLibraryItem(entry.item, { fromQueue: true });
  else playTrack(entry.item, { fromQueue: true });
  return true;
}

async function playTrack(track, options = {}) {
  if (!options.fromQueue && !options.playAll) state.pendingSeek = 0;
  const samePreview = state.playing?.uid === track.uid && state.playing?.kind === "preview";
  if (!options.fromQueue && !options.playAll && samePreview) {
    resumePausedTrack(options);
    locatePlayingSong({ quiet: true });
    return;
  }
  if (!options.fromQueue) armQueue(options.list || queueForTrack(track), track, "preview");
  if (options.playAll && samePreview) {
    $("#playerBadge").textContent = queueLabel("试听");
    const audio = $("#audio");
    applyPendingSeek(audio);
    if (!audio.getAttribute("src") || audio.paused) {
      if (!audio.getAttribute("src")) {
        playTrack(track, { fromQueue: true });
        return;
      }
      audio.play().catch(() => toast("播放失败", "音频源不可用。", "error"));
    }
    locatePlayingSong({ quiet: true });
    return;
  }
  const audio = showPlayer({ ...track, kind: "preview" }, "试听");
  const token = state.playToken;
  try {
    await rememberTracks([track]);
    if (token !== state.playToken) return;
    const url = appUrl(`/api/preview/${encodeURIComponent(track.uid)}`);
    const probe = await fetch(`${url}?probe=1`);
    if (token !== state.playToken) return;
    if (!probe.ok) {
      let detail = "这个音源暂时没有可播放地址";
      try {
        const payload = await probe.json();
        if (typeof payload.detail === "string" && payload.detail) detail = payload.detail;
      } catch {
        /* 非 JSON 错误页 */
      }
      throw new Error(detail);
    }
    const payload = await probe.json();
    const switched = payload.from || "";
    if (token !== state.playToken) return;
    if (switched) {
      const label = PLAYLIST_SOURCE_LABEL[switched] || switched;
      const from = PLAYLIST_SOURCE_LABEL[track.source] || "原音源";
      $("#playerArtist").textContent = `${track.artist_text} · ${from}不能公开播放，已改用${label}`;
    }
    delete state.unplayable[track.uid];
    markPlayingRow();
    locatePlayingSong({ quiet: true });
    maybeListenDownload(track);
    await startPreviewAudio(audio, payload.url || "", url, token);
  } catch (error) {
    if (token !== state.playToken) return;
    notePlaybackFailure(error.message || "试听加载失败");
  }
}

function directPreviewUrl(url) {
  if (typeof url !== "string") return "";
  if (/^https:\/\//i.test(url)) return url;
  if (/^http:\/\//i.test(url)) {
    return location.protocol === "https:" ? `https://${url.slice(7)}` : url;
  }
  return "";
}

function fallbackPreviewToProxy(audio) {
  const proxy = audio?.dataset?.previewFallback || "";
  if (!audio || audio.dataset.previewMode !== "direct" || !proxy) return false;
  if (state.playing?.kind !== "preview") return false;
  audio.dataset.previewMode = "proxy";
  audio.dataset.previewFallback = "";
  audio.src = proxy;
  applyPendingSeek(audio);
  audio.play().catch(() => {
    if (audio.dataset.gen) notePlaybackFailure("这个音源暂时取不到可播放地址，已跳过。");
  });
  return true;
}

function waitForPreviewReady(audio, token, timeoutMs) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      audio.removeEventListener("loadedmetadata", onReady);
      audio.removeEventListener("playing", onReady);
      audio.removeEventListener("error", onError);
      if (error) reject(error);
      else resolve();
    };
    const onReady = () => finish();
    const onError = () => finish(new Error("直连播放失败"));
    const timer = setTimeout(() => finish(new Error("直连播放超时")), timeoutMs);
    if (token !== state.playToken) {
      finish(new Error("已切换歌曲"));
      return;
    }
    audio.addEventListener("loadedmetadata", onReady);
    audio.addEventListener("playing", onReady);
    audio.addEventListener("error", onError);
  });
}

async function startPreviewAudio(audio, directUrl, proxyUrl, token) {
  const direct = directPreviewUrl(directUrl);
  if (direct) {
    audio.dataset.previewMode = "direct";
    audio.dataset.previewFallback = proxyUrl;
    audio.src = direct;
    applyPendingSeek(audio);
    try {
      const ready = waitForPreviewReady(audio, token, 8000);
      await audio.play();
      await ready;
      if (token !== state.playToken) return;
      audio.dataset.previewFallback = "";
      return;
    } catch (error) {
      if (token !== state.playToken) return;
      if (error && error.name === "NotAllowedError") throw error;
      if (audio.dataset.previewMode === "proxy") return;
      if (!fallbackPreviewToProxy(audio)) throw error;
      return;
    }
  }
  audio.dataset.previewMode = "proxy";
  audio.dataset.previewFallback = "";
  audio.src = proxyUrl;
  applyPendingSeek(audio);
  await audio.play();
}

function playLibraryItem(item, options = {}) {
  if (!options.fromQueue && !options.playAll) state.pendingSeek = 0;
  const sameLibrary = state.playing?.kind === "library" && String(state.playing.id) === String(item.id);
  if (!options.fromQueue && !options.playAll && sameLibrary) {
    resumePausedTrack(options);
    locatePlayingSong({ quiet: true });
    return;
  }
  if (!options.fromQueue) armQueue(options.list || visibleLibraryItems(), item, "library");
  if (options.playAll && sameLibrary) {
    $("#playerBadge").textContent = queueLabel(item.quality === "flac" ? "本地无损" : "本地");
    const audio = $("#audio");
    applyPendingSeek(audio);
    if (!audio.getAttribute("src") || audio.paused) {
      if (!audio.getAttribute("src")) {
        playLibraryItem(item, { fromQueue: true });
        return;
      }
      audio.play().catch(() => toast("播放失败", "音频源不可用。", "error"));
    }
    locatePlayingSong({ quiet: true });
    return;
  }
  const audio = showPlayer(
    { ...item, uid: `library:${item.id}`, kind: "library" },
    item.quality === "flac" ? "本地无损" : "本地"
  );
  audio.src = appUrl(`/api/library/${item.id}/stream`);
  applyPendingSeek(audio);
  audio.play().catch(() => notePlaybackFailure("文件可能已经被移动或删除。"));
  locatePlayingSong({ quiet: true });
}

function savedVolume() {
  const stored = localStorage.getItem("musicdock.volume");
  if (stored == null || stored === "") return 1;
  const raw = Number(stored);
  if (!Number.isFinite(raw)) return 1;
  return Math.min(1, Math.max(0, raw));
}

function applyVolume(volume, persist = true) {
  const audio = $("#audio");
  const range = $("#playerVolumeRange");
  const mute = $("#playerMute");
  const level = Math.min(1, Math.max(0, Number(volume) || 0));
  if (audio) audio.volume = level;
  if (range) range.value = String(Math.round(level * 100));
  if (mute) {
    const silent = level <= 0;
    mute.replaceChildren(icon(silent ? "mute" : "volume"));
    mute.setAttribute("aria-label", silent ? "取消静音" : "静音");
    mute.setAttribute("title", silent ? "取消静音" : "静音");
    mute.setAttribute("aria-pressed", silent ? "true" : "false");
  }
  if (persist) localStorage.setItem("musicdock.volume", String(level));
}

function bindVolumeControls() {
  const range = $("#playerVolumeRange");
  const mute = $("#playerMute");
  if (!range || !mute) return;
  applyVolume(savedVolume(), false);
  range.addEventListener("input", () => {
    applyVolume(Number(range.value) / 100);
  });
  mute.addEventListener("click", () => {
    const audio = $("#audio");
    const current = audio ? audio.volume : savedVolume();
    if (current > 0) {
      mute.dataset.restore = String(current);
      applyVolume(0);
      return;
    }
    const restored = Number(mute.dataset.restore);
    applyVolume(Number.isFinite(restored) && restored > 0 ? restored : 1);
  });
}

function togglePlayback() {
  const audio = $("#audio");
  if (audio.paused) {
    if (!audio.getAttribute("src") && state.playing) {
      const entry = state.playQueue[state.playIndex];
      if (entry?.kind === "library") playLibraryItem(entry.item, { fromQueue: true });
      else playTrack(state.playing, { fromQueue: true });
      return;
    }
    applyPendingSeek(audio);
    audio.play().catch(() => toast("播放失败", "音频源不可用。", "error"));
  } else {
    audio.pause();
  }
}

function updatePlayerProgress() {
  const audio = $("#audio");
  const current = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
  const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
  $("#playerNow").textContent = fmtDuration(current);
  $("#playerTotal").textContent = duration ? fmtDuration(duration) : "--:--";
  if (duration > 0) $("#playerSeek").value = String(Math.round((current / duration) * 1000));
  state.playPosition = current;
  rememberCurrentPlayback();
  scheduleSessionSave();
  syncLyrics(current);
}

function closePlayer() {
  const audio = $("#audio");
  state.playing = null;
  state.playQueue = [];
  state.playQueueTitle = "";
  state.playIndex = -1;
  state.playListKey = "";
  state.playPosition = 0;
  state.pendingSeek = 0;
  state.playMisses = 0;
  state.playToken += 1;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  $("#player").hidden = true;
  state.lyrics.open = false;
  state.lyrics.from = "";
  $("#lyricsFloat").hidden = true;
  setLyricsButton(false);
  closeNowPlaying({ keepLyrics: true });
  syncDetachedLyrics();
  resetLyrics();
  document.body.classList.remove("player-open", "is-playing");
  setPlayerMore(false);
  markPlayingRow();
  scheduleSessionSave();
}

/* ---------- 外观 ---------- */

const THEME_KEY = "musicdock.theme";

function themePreference() {
  const stored = localStorage.getItem(THEME_KEY);
  return stored === "light" || stored === "system" || stored === "dark" ? stored : "dark";
}

function resolvedTheme(preference = themePreference()) {
  if (preference === "light" || preference === "dark") return preference;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function applyTheme(preference = themePreference()) {
  const theme = resolvedTheme(preference);
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme;
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute("content", theme);
  $$('input[name="theme"]').forEach((input) => {
    input.checked = input.value === preference;
  });
  ambientRedraw();
  syncAndroidChrome(theme);
}

function bindThemeControls() {
  applyTheme();
  $$('input[name="theme"]').forEach((input) => {
    input.addEventListener("change", () => {
      if (!input.checked) return;
      localStorage.setItem(THEME_KEY, input.value);
      applyTheme(input.value);
    });
  });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (themePreference() === "system") applyTheme("system");
  });
}

/* ---------- 设置 ---------- */

async function saveSettings(event) {
  event.preventDefault();
  try {
    const payload = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        save_dir: $("#saveDir").value.trim(),
        concurrency: Number($("#concurrency").value),
        mirror_enabled: $("#mirrorToggle").checked,
        quality_pref: $("#defaultQuality").value,
        filename_format: $("#filenameFormat")?.value || "artist_title",
        listen_download: Boolean($("#listenDownload")?.checked),
      }),
    });
    state.listenDownload = Boolean(payload.listen_download);
    state.settings = { ...(state.settings || {}), ...payload };
    $("#qualitySelect").value = $("#defaultQuality").value;
    state.quality = $("#defaultQuality").value;
    localStorage.setItem("musicdock.quality", state.quality);
    syncFormatControls();
    toast("设置已保存", payload.restart_required ? "并发数会在重启服务后生效。" : "已立即生效。", "success");
    refreshLibraryStats();
  } catch (error) {
    toast("保存失败", error.message, "error");
  }
}

/* ---------- 歌单 / 热榜 ---------- */

const PLAYLIST_SOURCE_LABEL = { netease: "网易云", kuwo: "酷我", qq: "QQ 音乐", kugou: "酷狗", "5sing": "5sing", audius: "Audius" };

function syncHomeCharts() {
  const panel = $("#homeCharts");
  if (!panel) return;
  const show =
    state.view === "search" &&
    !state.search.active &&
    !state.search.done &&
    !state.browse &&
    state.order.length === 0;
  panel.hidden = !show;
}

async function loadHomeCharts() {
  const status = $("#homeChartsStatus");
  const body = $("#homeChartsBody");
  if (!status || !body) return;
  status.textContent = "正在加载热榜…";
  try {
    const payload = await api("/api/playlist/browse");
    homeChartsPayload = payload;
    homeChartsLoaded = true;
    const platforms = payload.platforms || [];
    if (!platforms.length) {
      status.textContent = "暂时没有可显示的热榜。也可以点右上角「热榜」。";
      body.replaceChildren();
      return;
    }
    status.textContent = "点开榜单后可勾选批量下载。网易云「热门歌单」不是官方榜。";
    renderChartsBrowse(body, payload, status, "netease", { openInMain: true });
  } catch (error) {
    status.textContent = "加载失败：" + error.message + "。可点右上角「热榜」重试。";
  }
}

async function pickSaveFolder() {
  try {
    await waitForPywebviewApi();
    const apiBridge = window.pywebview && window.pywebview.api;
    if (!apiBridge || typeof apiBridge.pick_folder !== "function") {
      toast("当前窗口不支持选择文件夹", "请手动填写保存目录路径。", "error");
      return;
    }
    const path = await apiBridge.pick_folder();
    if (!path) return;
    $("#saveDir").value = path;
    const payload = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ save_dir: path }),
    });
    state.settings = { ...(state.settings || {}), ...payload };
    toast("已选择并保存目录", path, "success");
    refreshLibraryStats();
  } catch (error) {
    toast("选择文件夹失败", error.message || String(error), "error");
  }
}

function desktopLyricsBridge() {
  const apiBridge = window.pywebview && window.pywebview.api;
  if (!apiBridge || typeof apiBridge.desktop_lyrics_set !== "function") return null;
  return apiBridge;
}

function markDesktopLyricsButtons(pinned) {
  document.querySelectorAll("[data-desktop-lyrics]").forEach((button) => {
    button.hidden = false;
    button.classList.toggle("is-on", pinned);
    button.setAttribute("aria-pressed", pinned ? "true" : "false");
    const label = pinned ? "取消钉住" : "钉在桌面";
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
    if (button.classList.contains("now-playing-pin")) button.textContent = label;
  });
}

window.musicdockSetDesktopLyricsPinned = function musicdockSetDesktopLyricsPinned(pinned) {
  markDesktopLyricsButtons(Boolean(pinned));
};

window.musicdockSetLyricsStyle = function musicdockSetLyricsStyle(style) {
  setLyricsStyle(style);
};

window.musicdockCloseLyrics = function musicdockCloseLyrics() {
  if (!state.lyrics.open) return;
  closeLyrics({ fromWindow: true });
};

window.musicdockSeekLyrics = function musicdockSeekLyrics(time) {
  const audio = $("#audio");
  if (!audio || !Number.isFinite(time)) return;
  audio.currentTime = time;
};

window.musicdockDesktopSnapshot = function musicdockDesktopSnapshot() {
  const audio = $("#audio");
  const playing = state.playing;
  if (!playing) return { has_track: false, style: currentLyricsStyle() };
  if (!state.lyrics.lines.length && !state.lyrics.pending) {
    state.lyrics.pending = true;
    loadLyrics().finally(() => {
      state.lyrics.pending = false;
    });
  }
  return {
    has_track: true,
    kind: playing.kind === "library" ? "library" : "online",
    id: playing.id || 0,
    uid: playing.uid || "",
    title: playing.title || "",
    artist: playing.artist_text || "",
    cover: normalizeCoverUrl(playing.cover_url),
    current: audio && Number.isFinite(audio.currentTime) ? audio.currentTime : 0,
    paused: !audio || audio.paused,
    style: currentLyricsStyle(),
    lyrics_open: Boolean(state.lyrics.open),
    active: state.lyrics.active,
    lines: state.lyrics.lines.map((line) => ({
      time: line.time,
      text: line.text,
      trans: line.trans || "",
    })),
  };
};

async function toggleDesktopLyrics() {
  const apiBridge = desktopLyricsBridge();
  if (!apiBridge) {
    toast("桌面歌词不可用", "请在音乐坞窗口里使用。", "error");
    return;
  }
  try {
    const pinned = await apiBridge.desktop_lyrics_pinned();
    if (!pinned && !state.lyrics.open) openLyrics();
    const next = typeof apiBridge.desktop_lyrics_pin === "function"
      ? await apiBridge.desktop_lyrics_pin(!pinned)
      : await apiBridge.desktop_lyrics_set(!pinned);
    markDesktopLyricsButtons(Boolean(next));
  } catch (error) {
    toast("桌面歌词打开失败", error.message || String(error), "error");
  }
}

async function revealDesktopLyricsControls() {
  try {
    await waitForPywebviewApi();
  } catch {
    return;
  }
  const apiBridge = desktopLyricsBridge();
  if (!apiBridge) return;
  let pinned = false;
  try {
    pinned = Boolean(await apiBridge.desktop_lyrics_pinned());
  } catch {
    pinned = false;
  }
  markDesktopLyricsButtons(pinned);
  if (state.lyrics.open) applyLyricsPresentation();
}

function waitForPywebviewApi(timeoutMs = 2500) {
  if (window.pywebview && window.pywebview.api) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      window.removeEventListener("pywebviewready", onReady);
      if (window.pywebview && window.pywebview.api) resolve();
      else reject(new Error("桌面桥接未就绪"));
    }, timeoutMs);
    function onReady() {
      clearTimeout(timer);
      window.removeEventListener("pywebviewready", onReady);
      resolve();
    }
    window.addEventListener("pywebviewready", onReady);
  });
}

function showChartInResults(payload) {
  state.selected.clear();
  state.results.clear();
  state.order = [];
  state.animatedRows.clear();
  state.search = {
    active: false,
    done: true,
    keyword: "",
    total: payload.tracks.length,
    expected: 0,
    status: {},
  };
  for (const track of payload.tracks) {
    state.results.set(track.uid, track);
    state.order.push(track.uid);
  }
  rememberTracks(payload.tracks);
  document.body.classList.add("has-search");
  state.browseShown = 240;
  if (!state.browseReturn) state.browseReturn = state.searchBackup ? "search" : "home";
  state.browse = {
    title: payload.title || (payload.kind === "playlist" ? "歌单" : "热榜"),
    source: payload.source || "",
    id: String(payload.id || ""),
    kind: payload.kind || "chart",
    returnTo: state.browseReturn,
  };
  syncHomeCharts();
  renderPlaylistHits();
  renderResults();
  updateSelectionBar();
  const note = payload.truncated && payload.truncation_message ? payload.truncation_message : "";
  updateSearchMeta(note);
  revealRememberedSong();
  scheduleSessionSave();
}


async function loadPlaylistHits(keyword, token) {
  if (looksLikePlaylistUrl(keyword)) {
    state.playlists = [];
    state.playlistLoading = false;
    state.playlistError = "";
    renderPlaylistHits();
    return;
  }
  state.playlistLoading = true;
  state.playlistError = "";
  state.playlists = [];
  renderPlaylistHits();
  updateSearchMeta();
  try {
    const payload = await api("/api/playlist/search", {
      method: "POST",
      body: JSON.stringify({
        query: keyword,
        limit_per_source: 1000,
        sources: [...state.enabled],
      }),
    });
    if (token !== state.searchToken) return;
    state.playlists = payload.items || [];
  } catch (error) {
    if (token !== state.searchToken) return;
    state.playlists = [];
    state.playlistError = error.message || "歌单搜索失败";
  } finally {
    if (token === state.searchToken) {
      state.playlistLoading = false;
      renderPlaylistHits();
      updateSearchMeta();
      maybeEmptyToast();
    }
  }
}

function renderPlaylistHits() {
  const box = $("#playlistHits");
  if (!box) return;
  if (state.searchBackup && state.browse) {
    box.hidden = false;
    const kindLabel = state.browse.kind === "playlist" ? "歌单" : "榜单";
    box.replaceChildren(
      el(
        "div",
        { class: "playlist-back" },
        el("button", { type: "button", class: "text-btn", onclick: restoreSearch }, "返回搜索结果"),
        el("span", { class: "fine", text: `正在查看${kindLabel}曲目。用上方「下载格式」筛选后，再勾选下载。` })
      )
    );
    return;
  }
  const show =
    !state.browse &&
    (state.search.active || state.search.done) &&
    (state.playlistLoading || state.playlists.length || state.playlistError);
  if (!show) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  box.hidden = false;
  const sourceCounts = playlistSourceCounts(state.playlists);
  if (state.playlistSourceFilter !== "all" && !sourceCounts.has(state.playlistSourceFilter)) {
    state.playlistSourceFilter = "all";
  }
  const visible = visiblePlaylistHits();
  const countText = state.playlistLoading
    ? "正在查找…"
    : state.playlistSourceFilter === "all"
      ? `${state.playlists.length} 个`
      : `${visible.length} 个 · 共 ${state.playlists.length} 个`;
  const head = el(
    "div",
    { class: "playlist-hits-head" },
    el("h2", { text: "歌单" }),
    el("span", { class: "fine", text: countText })
  );
  box.replaceChildren(head);
  if (state.playlistError && !state.playlists.length) {
    box.append(el("p", { class: "fine", text: `歌单暂时搜不到：${state.playlistError}` }));
    return;
  }
  if (!state.playlists.length) return;
  if (sourceCounts.size > 1) box.append(playlistSourceFilterRow(sourceCounts, state.playlists.length));
  if (!visible.length) {
    box.append(el("p", { class: "fine", text: "这个音源没有歌单。" }));
    return;
  }
  const list = el("div", {
    class: "playlist-hit-list",
    role: "list",
    "aria-label": "搜索到的歌单",
  });
  for (const item of visible) {
    const meta = [
      item.source_label || PLAYLIST_SOURCE_LABEL[item.source] || item.source,
      item.creator || "未知创建者",
    ];
    if (item.track_count) meta.push(`${item.track_count} 首`);
    if (item.play_count) meta.push(`播放 ${formatPlayCount(item.play_count)}`);
    list.append(
      el(
        "button",
        {
          type: "button",
          class: "playlist-search-item",
          onclick: () => openPlaylistFromSearch(item),
        },
        el("div", { class: "pl-search-title", text: item.title, title: item.title }),
        el("div", { class: "pl-search-meta", text: meta.join(" · ") })
      )
    );
  }
  box.append(list);
  if (visible.length > 8) fitPlaylistHitScroll(list);
}

function playlistSourceCounts(items) {
  const counts = new Map();
  for (const item of items || []) {
    const key = item?.source;
    if (!key) continue;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return counts;
}

function visiblePlaylistHits() {
  if (state.playlistSourceFilter === "all") return state.playlists;
  return state.playlists.filter((item) => item.source === state.playlistSourceFilter);
}

function playlistSourceName(source) {
  return sourceMeta(source).short || PLAYLIST_SOURCE_LABEL[source] || source;
}

function playlistSourceFilterRow(counts, total) {
  const row = el("div", {
    class: "playlist-source-filter",
    role: "group",
    "aria-label": "按音源筛选歌单",
  });
  const options = [["all", "全部", total]];
  const ordered = [...counts.keys()].sort((a, b) => {
    const order = ["netease", "kuwo", "qq", "kugou", "5sing", "audius"];
    const ai = order.indexOf(a);
    const bi = order.indexOf(b);
    return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
  });
  for (const source of ordered) {
    options.push([source, playlistSourceName(source), counts.get(source) || 0]);
  }
  for (const [key, label, count] of options) {
    const on = state.playlistSourceFilter === key;
    row.append(
      el(
        "button",
        {
          type: "button",
          class: "charts-chip" + (on ? " is-active" : ""),
          dataset: { playlistSource: key },
          "aria-pressed": on ? "true" : "false",
          "aria-label": key === "all" ? `全部歌单，${count} 个` : `只看${label}歌单，${count} 个`,
          onclick: () => {
            state.playlistSourceFilter = key;
            renderPlaylistHits();
            $(`#playlistHits [data-playlist-source="${key}"]`)?.focus();
          },
        },
        `${label} ${count}`
      )
    );
  }
  return row;
}

function fitPlaylistHitScroll(list) {
  if (!list) return;
  const apply = () => {
    const cards = [...list.children];
    if (cards.length <= 8) {
      list.classList.remove("is-scroll");
      list.style.maxHeight = "";
      return;
    }
    list.classList.add("is-scroll");
    list.style.maxHeight = "none";
    const eighth = cards[7];
    list.style.maxHeight = `${eighth.offsetTop + eighth.offsetHeight}px`;
  };
  window.requestAnimationFrame(apply);
}

async function openPlaylistFromSearch(item) {
  if (state.openingPlaylist) return;
  state.openingPlaylist = true;
  const token = state.searchToken;
  state.searchSource?.close();
  state.searchSource = null;
  if (state.search.active) {
    state.search.active = false;
    state.search.done = true;
    document.body.classList.remove("is-searching");
    const searchButton = $("#searchBtn");
    if (searchButton) {
      searchButton.disabled = false;
      searchButton.textContent = "搜索";
    }
  }
  const backup = {
    order: state.order.slice(),
    results: new Map(state.results),
    playlists: state.playlists.slice(),
    playlistError: state.playlistError,
    playlistSourceFilter: state.playlistSourceFilter,
    search: {
      ...state.search,
      status: { ...state.search.status },
    },
    animated: new Set(state.animatedRows),
  };
  updateSearchMeta("正在打开歌单…");
  try {
    const detail = await api("/api/playlist", {
      method: "POST",
      body: JSON.stringify({ source: item.source, id: item.id, kind: item.kind || "playlist" }),
    });
    if (token !== state.searchToken) return;
    state.searchBackup = backup;
    state.browseReturn = "search";
    showChartInResults(detail);
  } catch (error) {
    if (token !== state.searchToken) return;
    toast("打开歌单失败", error.message, "error");
    updateSearchMeta();
  } finally {
    state.openingPlaylist = false;
  }
}

function restoreSearch() {
  const snap = state.searchBackup;
  if (!snap) return;
  state.searchBackup = null;
  state.browse = null;
  state.browseReturn = null;
  state.results = snap.results;
  state.order = snap.order;
  state.playlists = snap.playlists;
  state.playlistError = snap.playlistError || "";
  state.playlistSourceFilter = snap.playlistSourceFilter || "all";
  state.search = snap.search;
  state.selected.clear();
  state.animatedRows = snap.animated;
  document.body.classList.add("has-search");
  document.body.classList.remove("is-searching");
  const searchButton = $("#searchBtn");
  if (searchButton) {
    searchButton.disabled = false;
    searchButton.textContent = "搜索";
  }
  syncHomeCharts();
  renderPlaylistHits();
  renderResults();
  updateSelectionBar();
  updateSearchMeta();
  scheduleSessionSave();
}

function restoreBrowse() {
  if (state.browseReturn === "search" && state.searchBackup) {
    restoreSearch();
    return;
  }
  state.searchBackup = null;
  state.browse = null;
  state.browseReturn = null;
  state.results.clear();
  state.order = [];
  state.selected.clear();
  state.playlists = [];
  state.playlistError = "";
  state.search = { active: false, done: false, keyword: "", total: 0, expected: 0, status: {} };
  document.body.classList.remove("has-search", "is-searching");
  $("#searchInput").value = "";
  syncHomeCharts();
  renderPlaylistHits();
  renderResults();
  updateSelectionBar();
  updateSearchMeta();
  if (!homeChartsLoaded) loadHomeCharts();
  scheduleSessionSave();
}

function openChartsModal() {
  const status = el("p", { class: "fine", text: "正在加载热榜…" });
  const result = el("div", { id: "chartsResult" });
  openModal({
    title: "热榜",
    body: el("div", {}, status, result),
  });
  loadChartsBrowse(result, status);
}

async function loadChartsBrowse(container, status, preferredSource = "netease", options = {}) {
  try {
    const payload = await api("/api/playlist/browse");
    const platforms = payload.platforms || [];
    if (!platforms.length) {
      status.textContent = "暂时没有可显示的热榜。";
      return;
    }
    status.textContent = "点开榜单或歌单后可勾选批量下载。网易云「热门歌单」不是官方榜。";
    renderChartsBrowse(container, payload, status, preferredSource, options);
  } catch (error) {
    status.textContent = "加载失败：" + error.message;
  }
}

function renderChartsBrowse(container, payload, status, activeSource = "netease", options = {}) {
  const platforms = payload.platforms || [];
  const active = platforms.find((p) => p.source === activeSource) || platforms[0];
  if (!active) {
    container.replaceChildren();
    return;
  }

  const tabs = el("div", { class: "charts-platform-tabs" });
  for (const platform of platforms) {
    const tab = el(
      "button",
      {
        type: "button",
        class: "charts-tab" + (platform.source === active.source ? " is-active" : ""),
        onclick: () => renderChartsBrowse(container, payload, status, platform.source, options),
      },
      platform.source_label || PLAYLIST_SOURCE_LABEL[platform.source] || platform.source
    );
    tabs.append(tab);
  }

  const body = el("div", { class: "charts-body" });
  body.append(el("div", { class: "charts-section-title", text: "热榜" }));

  if (active.source === "kuwo" && (active.chart_groups || []).length) {
    for (const group of active.chart_groups) {
      body.append(el("div", { class: "charts-group-label", text: group.name || "榜单" }));
      body.append(buildChartList(group.items || [], container, status, payload, active.source, false, options));
    }
  } else {
    const charts = active.charts || [];
    if (!charts.length) {
      body.append(el("p", { class: "fine", text: "这个平台暂时没有热榜。" }));
    } else {
      body.append(buildChartList(charts, container, status, payload, active.source, false, options));
    }
  }

  if (active.source === "netease") {
    body.append(el("div", { class: "charts-section-title", text: "热门歌单（非官方）" }));
    const cats = active.playlist_categories || ["全部"];
    const chipRow = el("div", { class: "charts-chip-row", id: "plazaCats" });
    const plazaBox = el("div", { id: "plazaList" });
    for (const cat of cats) {
      chipRow.append(
        el(
          "button",
          {
            type: "button",
            class: "charts-chip" + (cat === "全部" ? " is-active" : ""),
            onclick: async (event) => {
              Array.from(chipRow.querySelectorAll(".charts-chip")).forEach((node) => node.classList.remove("is-active"));
              event.currentTarget.classList.add("is-active");
              plazaBox.replaceChildren(el("p", { class: "fine", text: "正在加载…" }));
              try {
                const plaza = await api("/api/playlist/plaza?cat=" + encodeURIComponent(cat) + "&limit=16&offset=0");
                plazaBox.replaceChildren(
                  buildChartList(plaza.items || [], container, status, payload, "netease", true, options)
                );
                status.textContent = "网易云「" + cat + "」热门歌单 " + (plaza.count || 0) + " 个（非官方）。点开后可勾选下载。";
              } catch (error) {
                plazaBox.replaceChildren(el("p", { class: "fine", text: "加载失败：" + error.message }));
              }
            },
          },
          cat
        )
      );
    }
    plazaBox.append(buildChartList(active.playlists || [], container, status, payload, "netease", true, options));
    body.append(chipRow, plazaBox);
  }

  const notes = el("p", {
    class: "fine",
    text: (payload.notes || []).join(" "),
  });
  container.replaceChildren(tabs, body, notes);
  if (!options.openInMain) {
    const foot = document.querySelector("#modalFoot");
    if (foot) foot.replaceChildren();
  }
}

function buildChartList(items, container, status, browsePayload, platformSource, fromPlaza = false, options = {}) {
  const list = el("div", { class: "playlist-search-list" });
  if (!items.length) {
    list.append(el("p", { class: "fine", text: "暂无内容。" }));
    return list;
  }
  for (const item of items) {
    const meta = [item.source_label || PLAYLIST_SOURCE_LABEL[item.source] || item.source];
    if (item.group) meta.push(item.group);
    if (item.creator) meta.push(item.creator);
    if (item.track_count) meta.push(item.track_count + " 首");
    if (item.play_count) meta.push("播放 " + formatPlayCount(item.play_count));
    if (item.update_frequency) meta.push(item.update_frequency);
    if (item.official) meta.push("官方榜");
    else if (fromPlaza || item.kind === "playlist") meta.push("用户歌单");

    const kind = item.kind || (fromPlaza ? "playlist" : "chart");
    list.append(
      el(
        "button",
        {
          type: "button",
          class: "playlist-search-item",
          onclick: async () => {
            status.textContent = "正在打开「" + item.title + "」…";
            try {
              const detail = await api("/api/playlist", {
                method: "POST",
                body: JSON.stringify({ source: item.source, id: item.id, kind }),
              });
              if (options.openInMain) {
                state.browseReturn = "home";
                showChartInResults(detail);
                return;
              }
              container.replaceChildren();
              const foot = document.querySelector("#modalFoot");
              if (foot) foot.replaceChildren();
              showLoadedPlaylist(container, detail, status, {
                onBack: () => {
                  status.textContent = "点开榜单或歌单后可勾选批量下载。网易云「热门歌单」不是官方榜。";
                  renderChartsBrowse(container, browsePayload, status, platformSource, options);
                },
              });
            } catch (error) {
              status.textContent = "打开失败：" + error.message;
              if (!options.openInMain) {
                renderChartsBrowse(container, browsePayload, status, platformSource, options);
              }
            }
          },
        },
        el("div", { class: "pl-search-title", text: item.title, title: item.title }),
        el("div", { class: "pl-search-meta", text: meta.join(" · ") })
      )
    );
  }
  return list;
}

function openPlaylistModal() {
  const searchForm = el(
    "form",
    { class: "playlist-form", id: "playlistSearchForm" },
    el("input", {
      type: "search",
      id: "playlistQuery",
      placeholder: "输入歌单名，例如：一人一首成名曲",
      autocomplete: "off",
      spellcheck: "false",
    }),
    el("button", { class: "btn btn-primary", type: "submit" }, "搜索")
  );
  const linkForm = el(
    "form",
    { class: "playlist-form", id: "playlistLinkForm" },
    el("input", {
      type: "url",
      id: "playlistUrl",
      placeholder: "或粘贴网易云 / 酷我 / QQ 音乐公开歌单链接",
      autocomplete: "off",
      spellcheck: "false",
    }),
    el("button", { class: "btn btn-ghost", type: "submit" }, "解析链接")
  );
  const status = el(
    "p",
    {
      class: "fine",
      text: "可按名称模糊搜索公开歌单，标题不必和输入完全一致。列表多为用户创建，不一定是平台官方。",
    }
  );
  const result = el("div", { id: "playlistResult" });

  searchForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = $("#playlistQuery").value.trim();
    if (!query) return;
    status.textContent = "正在搜索歌单…";
    modalPlaylistSourceFilter = "all";
    result.replaceChildren();
    $("#modalFoot")?.replaceChildren();
    try {
      const payload = await api("/api/playlist/search", {
        method: "POST",
        body: JSON.stringify({ query, limit_per_source: 8, sources: [...state.enabled] }),
      });
      if (!payload.items?.length) {
        status.textContent = "没有找到相关公开歌单。也可以改粘贴链接试试。";
        return;
      }
      status.textContent = `找到 ${payload.count} 个歌单。点选后可勾选批量下载。`;
      renderPlaylistSearchResults(result, payload, status);
    } catch (error) {
      status.textContent = `搜索失败：${error.message}`;
    }
  });

  linkForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const url = $("#playlistUrl").value.trim();
    if (!url) return;
    status.textContent = "正在解析歌单…";
    result.replaceChildren();
    $("#modalFoot")?.replaceChildren();
    try {
      const payload = await api("/api/playlist", {
        method: "POST",
        body: JSON.stringify({ url }),
      });
      showLoadedPlaylist(result, payload, status);
    } catch (error) {
      status.textContent = `解析失败：${error.message}`;
    }
  });

  openModal({
    title: "导入歌单",
    body: el("div", {}, searchForm, linkForm, status, result),
  });
  setTimeout(() => $("#playlistQuery")?.focus(), 50);
}

function showLoadedPlaylist(container, payload, status, options = {}) {
  const sourceLabel = PLAYLIST_SOURCE_LABEL[payload.source] || payload.source || "";
  const creator = payload.creator ? ` · ${payload.creator}` : "";
  let text = `${payload.title} · ${sourceLabel}${creator} · ${payload.count} 首`;
  if (payload.truncated && payload.truncation_message) {
    text += `（${payload.truncation_message}）`;
  }
  if (payload.official || payload.kind === "chart") {
    text += payload.official ? " · 官方榜" : " · 榜单";
  }
  status.textContent = text;
  rememberTracks(payload.tracks || []);
  renderPlaylistResult(container, payload, status, options);
}

let modalPlaylistSourceFilter = "all";

function renderPlaylistSearchResults(container, payload, status) {
  const items = payload.items || [];
  const counts = playlistSourceCounts(items);
  if (modalPlaylistSourceFilter !== "all" && !counts.has(modalPlaylistSourceFilter)) {
    modalPlaylistSourceFilter = "all";
  }
  const visible = modalPlaylistSourceFilter === "all"
    ? items
    : items.filter((item) => item.source === modalPlaylistSourceFilter);
  const nodes = [];
  if (counts.size > 1) {
    const row = el("div", {
      class: "playlist-source-filter",
      role: "group",
      "aria-label": "按音源筛选歌单",
    });
    const options = [["all", "全部", items.length]];
    for (const source of [...counts.keys()].sort((a, b) => {
      const order = ["netease", "kuwo", "qq", "kugou", "5sing", "audius"];
      const ai = order.indexOf(a);
      const bi = order.indexOf(b);
      return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
    })) {
      options.push([source, playlistSourceName(source), counts.get(source) || 0]);
    }
    for (const [key, label, count] of options) {
      const on = modalPlaylistSourceFilter === key;
      row.append(
        el(
          "button",
          {
            type: "button",
            class: "charts-chip" + (on ? " is-active" : ""),
            "aria-pressed": on ? "true" : "false",
            "aria-label": key === "all" ? `全部歌单，${count} 个` : `只看${label}歌单，${count} 个`,
            onclick: () => {
              modalPlaylistSourceFilter = key;
              renderPlaylistSearchResults(container, payload, status);
            },
          },
          `${label} ${count}`
        )
      );
    }
    nodes.push(row);
  }
  const list = el("div", { class: "playlist-search-list" });
  if (!visible.length) {
    list.append(el("p", { class: "fine", text: "这个音源没有歌单。" }));
  }
  for (const item of visible) {
    const meta = [
      item.source_label || PLAYLIST_SOURCE_LABEL[item.source] || item.source,
      item.creator || "未知创建者",
      `${item.track_count || 0} 首`,
    ];
    if (item.play_count) meta.push(`播放 ${formatPlayCount(item.play_count)}`);
    if (item.official) meta.push("官方");
    const row = el(
      "button",
      {
        type: "button",
        class: "playlist-search-item",
        onclick: async () => {
          status.textContent = `正在打开「${item.title}」…`;
          container.replaceChildren();
          $("#modalFoot")?.replaceChildren();
          try {
            const detail = await api("/api/playlist", {
              method: "POST",
              body: JSON.stringify({ source: item.source, id: item.id }),
            });
            showLoadedPlaylist(container, detail, status);
          } catch (error) {
            status.textContent = `打开失败：${error.message}`;
            renderPlaylistSearchResults(container, payload, status);
          }
        },
      },
      el("div", { class: "pl-search-title", text: item.title, title: item.title }),
      el("div", { class: "pl-search-meta", text: meta.join(" · ") })
    );
    list.append(row);
  }
  const notes = el(
    "p",
    {
      class: "fine",
      text: (payload.notes || []).join(" "),
    }
  );
  nodes.push(list, notes);
  container.replaceChildren(...nodes);
}

function formatPlayCount(value) {
  const n = Number(value) || 0;
  if (n >= 100000000) return `${(n / 100000000).toFixed(1)}亿`;
  if (n >= 10000) return `${(n / 10000).toFixed(1)}万`;
  return String(n);
}

function formatSelectNode(id) {
  const select = el("select", {
    id,
    "aria-label": "下载格式",
    onchange: (event) => setFormatFilter(event.target.value),
  });
  for (const [value, label] of [
    ["all", "全部格式"],
    ["flac", "仅无损"],
    ["320k", "只要 320K"],
    ["128k", "只要 128K"],
  ]) {
    select.append(el("option", { value, text: label, selected: value === state.formatFilter }));
  }
  select.value = state.formatFilter;
  return select;
}

function renderPlaylistResult(container, payload, status, options = {}) {
  state.modalPlaylist = { container, payload, status, options };
  const allTracks = payload.tracks || [];
  if (!allTracks.length) {
    const nodes = [];
    if (typeof options.onBack === "function") {
      nodes.push(el("button", { type: "button", class: "text-btn charts-back", onclick: options.onBack }, "← 返回热榜"));
    }
    nodes.push(el("p", { class: "fine", text: "这个歌单没有可下载的曲目。" }));
    container.replaceChildren(...nodes);
    $("#modalFoot")?.replaceChildren();
    return;
  }
  const tracks = allTracks.filter((track) => trackMatchesFormat(track));
  const selected = new Set(tracks.map((track) => track.uid));
  const headBits = [`${tracks.length} 首`];
  if (state.formatFilter !== "all") headBits.push(`共 ${allTracks.length} 首`);
  if (payload.truncated && payload.truncation_message) {
    headBits.push(payload.truncation_message);
  }
  const tools = el("div", { class: "playlist-result-tools" }, formatSelectNode("modalFormat"));
  if (tracks.length) {
    tools.append(
      el("button", {
        type: "button",
        class: "text-btn",
        onclick: () => {
          const list = tracks.slice();
          closeModal();
          playVisibleList(list);
        },
      }, "播放全部")
    );
    tools.append(
      el(
        "label",
        { class: "check", style: "gap:8px;color:var(--muted)" },
        el("input", {
          type: "checkbox",
          checked: true,
          "aria-label": "全选歌单曲目",
          onchange: (event) => {
            selected.clear();
            if (event.target.checked) tracks.forEach((track) => selected.add(track.uid));
            $$(".pl-check", container).forEach((input) => {
              input.checked = event.target.checked;
            });
            syncDownloadLabel();
          },
        }),
        "全选"
      )
    );
  }
  const head = el(
    "div",
    { class: "playlist-result-head" },
    el("span", { text: headBits.join(" · ") }),
    tools
  );
  const list = el("div", { class: "playlist-list" });
  const previewLimit = 240;
  let shown = Math.min(tracks.length, previewLimit);
  const downloadLabel = () => {
    if (!selected.size) return "下载 0 首";
    if (selected.size === tracks.length && tracks.length > 100) return `下载全部 ${selected.size} 首`;
    return `下载 ${selected.size} 首`;
  };
  const syncDownloadLabel = () => {
    const button = $("#modalDownload");
    if (!button) return;
    button.textContent = downloadLabel();
    button.disabled = selected.size === 0;
  };
  const appendTrack = (track) => {
    const checkbox = el("input", {
      type: "checkbox",
      class: "pl-check",
      checked: selected.has(track.uid),
      "aria-label": `选择 ${track.title}`,
      onchange: (event) => {
        if (event.target.checked) selected.add(track.uid);
        else selected.delete(track.uid);
        syncDownloadLabel();
      },
    });
    list.append(
      el(
        "div",
        {
          class: `playlist-item${state.unplayable[track.uid] ? " is-unplayable" : ""}`,
          dataset: { uid: track.uid },
          title: state.unplayable[track.uid] ? "这首在公开音源里没有可播放的音频" : "双击播放",
          onclick: (event) => {
            if (event.target.closest("input, label, button")) return;
            playTrack(track, { list: tracks, keepIfCurrent: true });
          },
          ondblclick: (event) => {
            if (event.target.closest("input, label, button")) return;
            playTrack(track, { list: tracks, keepIfCurrent: true });
          },
        },
        el("label", { class: "check" }, checkbox),
        el("span", { class: "pl-title", text: track.title, title: track.title }),
        el("span", { class: "pl-artist", text: track.artist_text }),
        el("span", {
          class: `badge q-${track.max_quality || "unknown"} pl-quality`,
          text: track.max_quality === "flac" ? "无损" : track.max_quality_label || "未知",
        })
      )
    );
  };
  const paintList = () => {
    list.replaceChildren();
    if (!tracks.length) {
      list.append(el("p", { class: "fine", text: `这个格式下没有曲目。当前是${formatFilterLabel()}，可以改成「全部格式」。` }));
      return;
    }
    for (const track of tracks.slice(0, shown)) appendTrack(track);
    if (shown < tracks.length) {
      list.append(
        el("p", {
          class: "fine playlist-batch-note",
          text: `还有 ${tracks.length - shown} 首已经选中，没有列在上面。点下载会一起加入，不会漏掉。`,
        }),
        el("button", {
          type: "button",
          class: "text-btn",
          text: "展开其余歌曲",
          onclick: () => {
            shown = tracks.length;
            paintList();
          },
        })
      );
    }
  };
  paintList();

  const nodes = [];
  if (typeof options.onBack === "function") {
    nodes.push(el("button", { type: "button", class: "text-btn charts-back", onclick: options.onBack }, "← 返回热榜"));
  }
  nodes.push(head);
  if (tracks.length > 80) {
    nodes.push(
      el("p", {
        class: "fine playlist-batch-note",
        text: "可以一次下载全部已选歌曲。已经在曲库、下载队列或下载目录里的同名文件会跳过，并提示「存在同名文件，跳过下载」。",
      })
    );
  }
  nodes.push(list);
  container.replaceChildren(...nodes);
  const foot = $("#modalFoot");
  if (!foot) return;
  foot.replaceChildren(
    el("button", { class: "btn btn-ghost", type: "button", onclick: closeModal }, "取消"),
    el("button", {
      class: "btn btn-primary",
      id: "modalDownload",
      type: "button",
      disabled: selected.size === 0,
    }, downloadLabel())
  );
  $("#modalDownload").addEventListener("click", async () => {
    const button = $("#modalDownload");
    const chosen = tracks.filter((track) => selected.has(track.uid));
    if (!chosen.length) {
      status.textContent = "至少选一首。";
      return;
    }
    const previous = button.textContent;
    button.disabled = true;
    try {
      await enqueueTracks(chosen, {
        onProgress: (text) => {
          button.textContent = text;
          status.textContent = text;
        },
      });
      closeModal();
    } catch (error) {
      button.disabled = false;
      button.textContent = previous;
      status.textContent = error.message || "加入队列没有完成，可以再点一次，已加入的不会重复。";
    }
  });
}

/* ---------- 通用弹窗 ---------- */

function openModal({ title, body, footer = null, onClose = null }) {
  $("#modalTitle").textContent = title;
  $("#modalBody").replaceChildren(body);
  const foot = $("#modalFoot");
  foot.replaceChildren();
  if (footer) foot.append(...(Array.isArray(footer) ? footer : [footer]));
  $("#modalLayer").hidden = false;
  document.body.classList.add("modal-open");
  $("#modalLayer").dataset.onClose = "";
  state.modalOnClose = onClose;
}

function closeModal() {
  $("#modalLayer").hidden = true;
  document.body.classList.remove("modal-open");
  state.modalPlaylist = null;
  const callback = state.modalOnClose;
  state.modalOnClose = null;
  if (typeof callback === "function") callback();
}

function confirmDialog(title, message) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      closeModal();
      resolve(value);
    };
    openModal({
      title,
      body: el("p", { style: "margin:0;color:var(--text-2);font-size:13px;line-height:1.8", text: message }),
      footer: [
        el("button", { class: "btn btn-ghost", type: "button", onclick: () => finish(false) }, "取消"),
        el("button", { class: "btn btn-danger", type: "button", onclick: () => finish(true) }, "确认删除"),
      ],
      onClose: () => finish(false),
    });
  });
}

/* ---------- 网页版登录与收藏 ---------- */

function applyPublicWebChrome() {
  if (!PUBLIC_WEB) return;
  document.body.classList.add("public-web");
  $$(".public-only").forEach((node) => {
    node.hidden = false;
  });
  const title = $("#searchTitle");
  const lead = $("#searchLead");
  if (title) title.innerHTML = "搜到想听的，<br>先听再收藏。";
  if (lead) lead.textContent = "多音源同时搜索，打开就能试听。登录喜相逢账号后，可以收藏歌曲，也可以自建歌单。";
  const chartsLead = $("#homeChartsLead");
  if (chartsLead) chartsLead.textContent = "打开就能看各平台公开榜单，点开后可以试听。";
  const settingsLead = $("#settingsLead");
  if (settingsLead) settingsLead.textContent = "网页版可以改界面颜色。收藏和自建歌单跟喜相逢账号走。边听边下载请用电脑版或安卓版。";
  applyLoginLinks();
  renderAuthChrome();
}

function loginReturnUrl() {
  if (PUBLIC_WEB) return "https://www.ak129.cn/m/";
  const port = location.port || "8765";
  return `https://cp.ak129.cn/musicdock/app-return?port=${encodeURIComponent(port)}`;
}

function loginHref() {
  return `${CMS_ORIGIN}/wx/login-guide?return=${encodeURIComponent(loginReturnUrl())}`;
}

function applyLoginLinks() {
  const authBtn = $("#authBtn");
  if (authBtn) authBtn.href = loginHref();
}

function usesCloudLibrary() {
  return PUBLIC_WEB || Boolean(state.cmsUser);
}

function bindAccountChrome() {
  const authLogout = $("#authLogout");
  if (!authLogout || authLogout.dataset.bound === "1") return;
  authLogout.dataset.bound = "1";
  authLogout.addEventListener("click", async (event) => {
    if (PUBLIC_WEB) return;
    event.preventDefault();
    try {
      await api("/api/account/session", { method: "DELETE" });
    } catch (error) {
      toast("没有退出成功", error.message || "请稍后重试。", "error");
      return;
    }
    state.cmsUser = null;
    state.favorites = [];
    state.minePlaylistId = "";
    state.minePlaylist = null;
    renderAuthChrome();
    renderFavorites();
    await loadMinePlaylists();
    toast("已退出", "这台设备上原来的歌单还在。", "success");
  });
  const refresh = () => {
    if (document.visibilityState && document.visibilityState !== "visible") return;
    refreshAccountData().catch((error) => console.error(error));
  };
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", refresh);
}

function renderAuthChrome() {
  const authBtn = $("#authBtn");
  const authName = $("#authName");
  const authLogout = $("#authLogout");
  if (!authBtn || !authName || !authLogout) return;
  if (!state.cmsUser) {
    authBtn.hidden = false;
    authName.hidden = true;
    authLogout.hidden = true;
    authName.textContent = "";
    return;
  }
  const name = state.cmsUser.display_name || state.cmsUser.wx_nickname || state.cmsUser.nickname || state.cmsUser.phone || "已登录";
  authBtn.hidden = true;
  authName.hidden = false;
  authLogout.hidden = false;
  authName.textContent = name;
  authName.title = name;
}

function favoriteKey(track) {
  return track?.uid || (track?.source && track?.source_id ? `${track.source}:${track.source_id}` : "");
}

function isFavorite(track) {
  const key = favoriteKey(track);
  return Boolean(key) && state.favorites.some((item) => favoriteKey(item) === key);
}

function favoritePayload(track) {
  return {
    ...trackPayload(track),
    artist_text: track.artist_text || (track.artists || []).join(" / ") || "",
    max_quality: track.max_quality || "",
    max_quality_label: track.max_quality_label || "",
  };
}

async function cmsFetch(path, options = {}) {
  const response = await nativeFetch(`${CMS_ORIGIN}${path}`, {
    credentials: "include",
    ...options,
    headers: { ...(options.headers || {}) },
  });
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  return { response, payload };
}

async function fetchCmsCsrf() {
  const { payload } = await cmsFetch("/api/interact/csrf");
  state.cmsCsrf = payload?.data?.token || "";
  return state.cmsCsrf;
}

async function loadAccount() {
  try {
    if (PUBLIC_WEB) {
      const { payload } = await cmsFetch("/api/user/current");
      state.cmsUser = payload && payload.code === 0 && payload.data ? payload.data : null;
    } else {
      const payload = await api("/api/account/me");
      state.cmsUser = payload && payload.logged_in && payload.user ? payload.user : null;
    }
  } catch {
    state.cmsUser = null;
  }
  renderAuthChrome();
  if (state.cmsUser) {
    await pullFavorites();
    await loadMinePlaylists();
    const params = new URLSearchParams(location.search);
    if (!PUBLIC_WEB && params.get("synced") === "1") {
      params.delete("synced");
      const next = `${location.pathname}${params.toString() ? `?${params}` : ""}${location.hash || "#favorites"}`;
      history.replaceState(null, "", next);
      await mergeLocalPlaylistsIntoAccount();
      toast("已登录", "收藏和歌单会跟这个账号同步。", "success");
    }
  } else {
    state.favorites = [];
    if (PUBLIC_WEB) {
      state.minePlaylists = [];
      state.minePlaylist = null;
      state.minePlaylistId = "";
      renderMinePlaylists();
    } else {
      await loadMinePlaylists();
    }
    renderFavorites();
  }
  if (state.order.length) renderResults();
}

async function refreshAccountData() {
  if (PUBLIC_WEB) {
    if (!state.cmsUser) return;
    await pullFavorites();
    await loadMinePlaylists();
    if (state.order.length) renderResults();
    return;
  }
  const wasLoggedIn = Boolean(state.cmsUser);
  try {
    const payload = await api("/api/account/me");
    state.cmsUser = payload && payload.logged_in && payload.user ? payload.user : null;
  } catch {
    return;
  }
  renderAuthChrome();
  if (state.cmsUser) {
    await pullFavorites();
    await loadMinePlaylists();
    if (!wasLoggedIn) await mergeLocalPlaylistsIntoAccount();
  } else if (wasLoggedIn) {
    state.favorites = [];
    renderFavorites();
    await loadMinePlaylists();
  }
  if (state.order.length) renderResults();
}

async function pullFavorites() {
  if (!state.cmsUser) return;
  try {
    if (PUBLIC_WEB) {
      const { payload } = await cmsFetch("/api/user/music-favorites");
      if (payload && payload.code === 0 && Array.isArray(payload.data?.favorites)) {
        state.favorites = payload.data.favorites;
      } else if (payload && payload.code === 401) {
        state.cmsUser = null;
        state.favorites = [];
        renderAuthChrome();
      }
    } else {
      const payload = await api("/api/account/favorites");
      if (Array.isArray(payload.favorites)) state.favorites = payload.favorites;
    }
  } catch (error) {
    if (!PUBLIC_WEB && String(error.message || "").includes("登录")) {
      state.cmsUser = null;
      state.favorites = [];
      renderAuthChrome();
    } else {
      toast("收藏暂时读不到", "请稍后刷新再试。", "error");
    }
  }
  renderFavorites();
}

async function saveFavorites() {
  if (!state.cmsUser || state.favoriteSaving) return false;
  state.favoriteSaving = true;
  try {
    const favorites = state.favorites.map(favoritePayload);
    if (!PUBLIC_WEB) {
      const payload = await api("/api/account/favorites", {
        method: "POST",
        body: JSON.stringify({ favorites }),
      });
      if (Array.isArray(payload.favorites)) {
        state.favorites = payload.favorites;
        return true;
      }
      toast("收藏没有保存成功", "请稍后重试。", "error");
      return false;
    }
    if (!state.cmsCsrf) await fetchCmsCsrf();
    const body = JSON.stringify({ favorites });
    const headers = { "Content-Type": "application/json", "X-CSRF-TOKEN": state.cmsCsrf || "" };
    let { response, payload } = await cmsFetch("/api/user/music-favorites", { method: "POST", headers, body });
    if (response.status === 403) {
      await fetchCmsCsrf();
      headers["X-CSRF-TOKEN"] = state.cmsCsrf || "";
      ({ response, payload } = await cmsFetch("/api/user/music-favorites", { method: "POST", headers, body }));
    }
    if (payload && payload.code === 0 && Array.isArray(payload.data?.favorites)) {
      state.favorites = payload.data.favorites;
      return true;
    }
    if (payload && payload.code === 401) {
      state.cmsUser = null;
      renderAuthChrome();
      toast("请先登录", "登录后才能收藏歌曲。", "info");
      return false;
    }
    toast("收藏没有保存成功", payload?.msg || "请稍后重试。", "error");
    return false;
  } catch (error) {
    if (!PUBLIC_WEB && String(error.message || "").includes("登录")) {
      state.cmsUser = null;
      renderAuthChrome();
      toast("请先登录", "登录后才能收藏歌曲。", "info");
      return false;
    }
    toast("收藏没有保存成功", error.message || "网络不通，请稍后重试。", "error");
    return false;
  } finally {
    state.favoriteSaving = false;
  }
}

async function toggleFavorite(track) {
  if (!track) return;
  if (!state.cmsUser) {
    toast("请先登录", "登录喜相逢账号后，就可以收藏歌曲。", "info");
    const authBtn = $("#authBtn");
    if (authBtn?.href) location.href = authBtn.href;
    return;
  }
  const key = favoriteKey(track);
  if (!key) return;
  const previous = state.favorites.slice();
  if (isFavorite(track)) {
    state.favorites = state.favorites.filter((item) => favoriteKey(item) !== key);
  } else {
    if (state.favorites.length >= 200) {
      toast("收藏已满", "最多收藏 200 首，请先取消一些再收藏。", "info");
      return;
    }
    state.favorites = [favoritePayload(track), ...state.favorites];
  }
  renderResults();
  renderFavorites();
  const saved = await saveFavorites();
  if (!saved) {
    state.favorites = previous;
    renderResults();
    renderFavorites();
    return;
  }
  toast(isFavorite(track) ? "已收藏" : "已取消收藏", track.title || "这首歌", "success");
}

function renderFavorites() {
  const list = $("#favoritesList");
  const stats = $("#favoritesStats");
  if (!list) return;
  if (!state.cmsUser) {
    if (stats) stats.textContent = "登录后，收藏会跟着喜相逢账号保存。";
    list.replaceChildren(
      el(
        "div",
        { class: "blank-state" },
        el("h2", { text: "还没有登录" }),
        el("p", { text: "登录喜相逢账号后，就可以收藏喜欢的歌。" }),
        el("a", { class: "btn btn-primary", href: $("#authBtn")?.href || loginHref(), text: "登录" })
      )
    );
    return;
  }
  if (stats) {
    stats.textContent = state.favorites.length ? `${state.favorites.length} 首，已跟账号保存。` : "还没有收藏。搜索歌曲后点爱心即可。";
  }
  if (!state.favorites.length) {
    list.replaceChildren(
      el(
        "div",
        { class: "blank-state" },
        el("h2", { text: "还没有收藏" }),
        el("p", { text: "去搜索里找到想听的歌，点爱心就能留下来。" })
      )
    );
    return;
  }
  list.replaceChildren(
    ...state.favorites.map((track) => {
      const item = { ...track, uid: favoriteKey(track), artist_text: track.artist_text || (track.artists || []).join(" / ") || "未知歌手" };
      const row = el("div", { class: "favorite-row", dataset: { uid: item.uid } });
      row.append(
        coverNode(item, "cover"),
        el(
          "div",
          { class: "track-text" },
          el("span", { class: "t-title", text: item.title || "未命名", title: item.title || "" }),
          el("span", { class: "t-artist", text: item.artist_text, title: item.artist_text })
        ),
        el(
          "button",
          {
            type: "button",
            class: "row-btn",
            dataset: { fav: "preview" },
            title: "试听",
            "aria-label": `试听 ${item.title || "歌曲"}`,
          },
          icon("play")
        ),
        el(
          "button",
          {
            type: "button",
            class: "row-btn is-fav",
            dataset: { fav: "remove" },
            title: "取消收藏",
            "aria-label": `取消收藏 ${item.title || "歌曲"}`,
            "aria-pressed": "true",
          },
          icon("heart")
        ),
        el(
          "button",
          {
            type: "button",
            class: "row-btn",
            dataset: { fav: "playlist" },
            title: "加入歌单",
            "aria-label": `把 ${item.title || "歌曲"} 加入歌单`,
          },
          icon("plus")
        )
      );
      return row;
    })
  );
}

function bindFavoriteList() {
  const list = $("#favoritesList");
  if (!list || list.dataset.bound === "1") return;
  list.dataset.bound = "1";
  list.addEventListener("click", (event) => {
    const row = event.target.closest("[data-uid]");
    if (!row) return;
    const track = state.favorites.find((item) => favoriteKey(item) === row.dataset.uid);
    if (!track) return;
    const action = event.target.closest("[data-fav]");
    if (action?.dataset.fav === "remove") {
      toggleFavorite(track);
      return;
    }
    if (action?.dataset.fav === "playlist") {
      openAddToPlaylist(track);
      return;
    }
    playTrack({ ...track, uid: favoriteKey(track), artist_text: track.artist_text || (track.artists || []).join(" / ") }, { keepIfCurrent: true });
  });
}

/* ---------- 自建歌单 ---------- */

const MINE_PLAYLIST_LIMIT = 30;
const MINE_PLAYLIST_TRACK_LIMIT = 200;

function mineTrackPayload(track) {
  return favoritePayload(track);
}

function mineTrackKey(track) {
  return favoriteKey(track);
}

async function saveListenDownload() {
  if (PUBLIC_WEB || !$("#listenDownload")) return;
  const enabled = $("#listenDownload").checked;
  try {
    const payload = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ listen_download: enabled }),
    });
    state.settings = { ...(state.settings || {}), ...payload };
    state.listenDownload = Boolean(payload.listen_download);
    $("#listenDownload").checked = state.listenDownload;
    toast(
      state.listenDownload ? "已打开边听边下载" : "已关闭边听边下载",
      state.listenDownload ? "之后试听时会同时下载这首歌。" : "试听时不再自动下载。",
      "success"
    );
  } catch (error) {
    $("#listenDownload").checked = state.listenDownload;
    toast("开关没有保存成功", error.message, "error");
  }
}

async function loadMinePlaylists() {
  try {
    if (usesCloudLibrary()) {
      if (!state.cmsUser) {
        state.minePlaylists = [];
        return;
      }
      if (PUBLIC_WEB) {
        const { payload } = await cmsFetch("/api/user/music-playlists");
        if (payload && payload.code === 0 && Array.isArray(payload.data?.playlists)) {
          state.minePlaylists = payload.data.playlists;
        } else if (payload && payload.code === 401) {
          state.cmsUser = null;
          state.minePlaylists = [];
          renderAuthChrome();
        }
      } else {
        const payload = await api("/api/account/playlists");
        state.minePlaylists = Array.isArray(payload.playlists) ? payload.playlists : [];
      }
    } else {
      const payload = await api("/api/playlists");
      state.minePlaylists = Array.isArray(payload.items) ? payload.items : [];
    }
  } catch (error) {
    toast("歌单暂时读不到", error.message || "请稍后刷新再试。", "error");
  }
  if (state.minePlaylistId) {
    const current = state.minePlaylists.find((item) => item.id === state.minePlaylistId);
    if (!current) {
      state.minePlaylistId = "";
      state.minePlaylist = null;
    }
  }
  renderMinePlaylists();
}

async function savePublicPlaylists() {
  if (!usesCloudLibrary() || !state.cmsUser || state.minePlaylistSaving) return false;
  state.minePlaylistSaving = true;
  try {
    if (!PUBLIC_WEB) {
      const payload = await api("/api/account/playlists", {
        method: "POST",
        body: JSON.stringify({ playlists: state.minePlaylists }),
      });
      if (Array.isArray(payload.playlists)) {
        state.minePlaylists = payload.playlists;
        return true;
      }
      toast("歌单没有保存成功", "请稍后重试。", "error");
      return false;
    }
    if (!state.cmsCsrf) await fetchCmsCsrf();
    const body = JSON.stringify({ playlists: state.minePlaylists });
    const headers = { "Content-Type": "application/json", "X-CSRF-TOKEN": state.cmsCsrf || "" };
    let { response, payload } = await cmsFetch("/api/user/music-playlists", { method: "POST", headers, body });
    if (response.status === 403) {
      await fetchCmsCsrf();
      headers["X-CSRF-TOKEN"] = state.cmsCsrf || "";
      ({ response, payload } = await cmsFetch("/api/user/music-playlists", { method: "POST", headers, body }));
    }
    if (payload && payload.code === 0 && Array.isArray(payload.data?.playlists)) {
      state.minePlaylists = payload.data.playlists;
      return true;
    }
    if (payload && payload.code === 401) {
      state.cmsUser = null;
      renderAuthChrome();
      toast("请先登录", "登录后才能保存歌单。", "info");
      return false;
    }
    toast("歌单没有保存成功", payload?.msg || "请稍后重试。", "error");
    return false;
  } catch (error) {
    toast("歌单没有保存成功", error.message || "网络不通，请稍后重试。", "error");
    return false;
  } finally {
    state.minePlaylistSaving = false;
  }
}

async function mergeLocalPlaylistsIntoAccount() {
  if (PUBLIC_WEB || !state.cmsUser) return;
  let localItems = [];
  try {
    const payload = await api("/api/playlists");
    localItems = Array.isArray(payload.items) ? payload.items : [];
  } catch {
    return;
  }
  if (!localItems.length) return;
  let changed = false;
  for (const summary of localItems) {
    let detail = null;
    try {
      detail = await api(`/api/playlists/${encodeURIComponent(summary.id)}`);
    } catch {
      continue;
    }
    const name = String(detail?.name || summary.name || "").trim();
    if (!name) continue;
    let target = state.minePlaylists.find((item) => item.name === name);
    if (!target) {
      if (state.minePlaylists.length >= MINE_PLAYLIST_LIMIT) continue;
      target = {
        id: `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
        name,
        tracks: [],
        track_count: 0,
        updated_at: new Date().toISOString(),
      };
      state.minePlaylists = [target, ...state.minePlaylists];
      changed = true;
    }
    const tracks = Array.isArray(target.tracks) ? target.tracks : [];
    const seen = new Set(tracks.map((item) => mineTrackKey(item)));
    for (const track of detail.tracks || []) {
      const payload = mineTrackPayload(track);
      const key = mineTrackKey(payload);
      if (!key || seen.has(key) || tracks.length >= MINE_PLAYLIST_TRACK_LIMIT) continue;
      tracks.unshift(payload);
      seen.add(key);
      changed = true;
    }
    target.tracks = tracks;
    target.track_count = tracks.length;
  }
  if (changed) await savePublicPlaylists();
}

function requirePlaylistAccount() {
  if (!PUBLIC_WEB) return true;
  if (state.cmsUser) return true;
  toast("请先登录", "登录喜相逢账号后，就可以自建歌单。", "info");
  const authBtn = $("#authBtn");
  if (authBtn?.href) location.href = authBtn.href;
  return false;
}

function askPlaylistName(title, initial = "") {
  return new Promise((resolve) => {
    const input = el("input", {
      type: "text",
      maxlength: "20",
      value: initial,
      placeholder: "例如：通勤路上",
      "aria-label": "歌单名称",
    });
    input.style.cssText = "width:100%;height:44px;padding:0 12px;border-radius:10px;border:1px solid var(--line);background:var(--input-bg);color:var(--text);font-size:16px;";
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      closeModal();
      resolve(value);
    };
    openModal({
      title,
      body: el("div", {}, el("p", { class: "fine", text: "最多 20 个字。" }), input),
      footer: [
        el("button", { class: "btn btn-ghost", type: "button", onclick: () => finish("") }, "取消"),
        el("button", { class: "btn btn-primary", type: "button", onclick: () => finish(input.value.trim()) }, "保存"),
      ],
      onClose: () => finish(""),
    });
    setTimeout(() => input.focus(), 30);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        finish(input.value.trim());
      }
    });
  });
}

async function createMinePlaylist(name) {
  const clean = String(name || "").trim();
  if (!clean) return null;
  if (state.minePlaylists.length >= MINE_PLAYLIST_LIMIT) {
    toast("歌单已满", `最多创建 ${MINE_PLAYLIST_LIMIT} 个歌单。`, "info");
    return null;
  }
  if (usesCloudLibrary()) {
    if (state.minePlaylists.some((item) => item.name === clean)) {
      toast("已经有同名歌单", clean, "info");
      return null;
    }
    const previous = state.minePlaylists.slice();
    const created = {
      id: `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
      name: clean,
      tracks: [],
      track_count: 0,
      updated_at: new Date().toISOString(),
    };
    state.minePlaylists = [created, ...state.minePlaylists];
    const saved = await savePublicPlaylists();
    if (!saved) {
      state.minePlaylists = previous;
      renderMinePlaylists();
      return null;
    }
    renderMinePlaylists();
    return created;
  }
  try {
    const created = await api("/api/playlists", { method: "POST", body: JSON.stringify({ name: clean }) });
    await loadMinePlaylists();
    return created;
  } catch (error) {
    toast("没有建成歌单", error.message, "error");
    return null;
  }
}

async function promptCreatePlaylist() {
  if (!requirePlaylistAccount()) return;
  const name = await askPlaylistName("新建歌单");
  if (!name) return;
  const created = await createMinePlaylist(name);
  if (created) toast("歌单已建好", created.name, "success");
}

async function openMinePlaylist(playlistId) {
  state.minePlaylistId = playlistId;
  if (usesCloudLibrary()) {
    state.minePlaylist = state.minePlaylists.find((item) => item.id === playlistId) || null;
  } else {
    try {
      state.minePlaylist = await api(`/api/playlists/${encodeURIComponent(playlistId)}`);
      const tracks = state.minePlaylist?.tracks || [];
      if (tracks.length) rememberTracks(tracks);
    } catch (error) {
      toast("歌单打不开", error.message, "error");
      state.minePlaylistId = "";
      state.minePlaylist = null;
    }
  }
  renderMinePlaylists();
}

function closeMinePlaylist() {
  state.minePlaylistId = "";
  state.minePlaylist = null;
  renderMinePlaylists();
}

async function renameMinePlaylist(playlist) {
  const name = await askPlaylistName("重命名歌单", playlist.name || "");
  if (!name || name === playlist.name) return;
  if (usesCloudLibrary()) {
    const previous = state.minePlaylists.map((item) => ({ ...item, tracks: [...(item.tracks || [])] }));
    if (state.minePlaylists.some((item) => item.id !== playlist.id && item.name === name)) {
      toast("已经有同名歌单", name, "info");
      return;
    }
    state.minePlaylists = state.minePlaylists.map((item) => (item.id === playlist.id ? { ...item, name } : item));
    if (state.minePlaylist?.id === playlist.id) state.minePlaylist = { ...state.minePlaylist, name };
    const saved = await savePublicPlaylists();
    if (!saved) state.minePlaylists = previous;
    renderMinePlaylists();
    return;
  }
  try {
    await api(`/api/playlists/${encodeURIComponent(playlist.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    });
    await loadMinePlaylists();
    if (state.minePlaylistId) await openMinePlaylist(state.minePlaylistId);
  } catch (error) {
    toast("没有改好名字", error.message, "error");
  }
}

async function deleteMinePlaylist(playlist) {
  const ok = await confirmDialog("删除歌单", `确定删除「${playlist.name}」吗？歌单里的歌会一起拿掉，已下载的文件还在。`);
  if (!ok) return;
  if (usesCloudLibrary()) {
    const previous = state.minePlaylists.slice();
    state.minePlaylists = state.minePlaylists.filter((item) => item.id !== playlist.id);
    const saved = await savePublicPlaylists();
    if (!saved) state.minePlaylists = previous;
    if (state.minePlaylistId === playlist.id) closeMinePlaylist();
    else renderMinePlaylists();
    return;
  }
  try {
    await api(`/api/playlists/${encodeURIComponent(playlist.id)}`, { method: "DELETE" });
    if (state.minePlaylistId === playlist.id) closeMinePlaylist();
    await loadMinePlaylists();
    toast("歌单已删除", playlist.name, "success");
  } catch (error) {
    toast("没有删掉歌单", error.message, "error");
  }
}

async function addTrackToMinePlaylist(playlistId, track) {
  const payload = mineTrackPayload(track);
  if (!payload.uid && payload.source && payload.source_id) payload.uid = `${payload.source}:${payload.source_id}`;
  if (usesCloudLibrary()) {
    const previous = state.minePlaylists.map((item) => ({ ...item, tracks: [...(item.tracks || [])] }));
    const target = state.minePlaylists.find((item) => item.id === playlistId);
    if (!target) return false;
    const tracks = Array.isArray(target.tracks) ? target.tracks : [];
    if (tracks.some((item) => mineTrackKey(item) === mineTrackKey(payload))) {
      toast("已经在这个歌单里", track.title || "这首歌", "info");
      return false;
    }
    if (tracks.length >= MINE_PLAYLIST_TRACK_LIMIT) {
      toast("歌单已满", `每个歌单最多 ${MINE_PLAYLIST_TRACK_LIMIT} 首。`, "info");
      return false;
    }
    target.tracks = [payload, ...tracks];
    target.track_count = target.tracks.length;
    const saved = await savePublicPlaylists();
    if (!saved) {
      state.minePlaylists = previous;
      return false;
    }
    if (state.minePlaylistId === playlistId) state.minePlaylist = state.minePlaylists.find((item) => item.id === playlistId) || null;
    renderMinePlaylists();
    return true;
  }
  try {
    await rememberTracks([track]);
    const result = await api(`/api/playlists/${encodeURIComponent(playlistId)}/tracks`, {
      method: "POST",
      body: JSON.stringify({ tracks: [payload] }),
    });
    if (!result.added) {
      toast("已经在这个歌单里", track.title || "这首歌", "info");
      return false;
    }
    await loadMinePlaylists();
    if (state.minePlaylistId === playlistId) await openMinePlaylist(playlistId);
    return true;
  } catch (error) {
    toast("没有加进歌单", error.message, "error");
    return false;
  }
}

async function openAddToPlaylist(track) {
  if (!track) return;
  if (!requirePlaylistAccount()) return;
  if (!state.minePlaylists.length) await loadMinePlaylists();
  const list = el("div", { class: "playlist-pick" });
  const draw = () => {
    list.replaceChildren();
    if (!state.minePlaylists.length) {
      list.append(el("p", { class: "fine", text: "还没有歌单。先建一个，再把这首歌放进去。" }));
    }
    for (const playlist of state.minePlaylists) {
      const count = playlist.track_count ?? (playlist.tracks || []).length;
      list.append(
        el(
          "button",
          {
            class: "btn btn-ghost",
            type: "button",
            onclick: async () => {
              const added = await addTrackToMinePlaylist(playlist.id, track);
              if (added) {
                closeModal();
                toast("已加入歌单", `${track.title || "这首歌"} · ${playlist.name}`, "success");
              }
            },
          },
          `${playlist.name} · ${count} 首`
        )
      );
    }
  };
  draw();
  openModal({
    title: "加入歌单",
    body: list,
    footer: [
      el("button", { class: "btn btn-ghost", type: "button", onclick: () => closeModal() }, "取消"),
      el(
        "button",
        {
          class: "btn btn-primary",
          type: "button",
          onclick: async () => {
            const name = await askPlaylistName("新建歌单");
            if (!name) {
              openAddToPlaylist(track);
              return;
            }
            const created = await createMinePlaylist(name);
            if (!created) {
              openAddToPlaylist(track);
              return;
            }
            const added = await addTrackToMinePlaylist(created.id, track);
            if (added) toast("已加入歌单", `${track.title || "这首歌"} · ${created.name}`, "success");
          },
        },
        "新建歌单"
      ),
    ],
  });
}

async function removeTrackFromMinePlaylist(playlistId, track) {
  const uid = mineTrackKey(track);
  if (usesCloudLibrary()) {
    const previous = state.minePlaylists.map((item) => ({ ...item, tracks: [...(item.tracks || [])] }));
    const target = state.minePlaylists.find((item) => item.id === playlistId);
    if (!target) return;
    target.tracks = (target.tracks || []).filter((item) => mineTrackKey(item) !== uid);
    target.track_count = target.tracks.length;
    const saved = await savePublicPlaylists();
    if (!saved) state.minePlaylists = previous;
    state.minePlaylist = state.minePlaylists.find((item) => item.id === playlistId) || null;
    renderMinePlaylists();
    return;
  }
  try {
    await api(`/api/playlists/${encodeURIComponent(playlistId)}/tracks/${encodeURIComponent(uid)}`, { method: "DELETE" });
    await openMinePlaylist(playlistId);
    await loadMinePlaylists();
  } catch (error) {
    toast("没有移出歌单", error.message, "error");
  }
}

function playlistPlayable(track) {
  return {
    ...track,
    uid: mineTrackKey(track),
    artist_text: track.artist_text || (track.artists || []).join(" / ") || "未知歌手",
  };
}

async function playMinePlaylist(playlist, startTrack = null) {
  const tracks = (playlist.tracks || []).map(playlistPlayable).filter((track) => track.uid);
  if (!tracks.length) {
    toast("歌单是空的", "先把歌加进来再播放。", "info");
    return;
  }
  await rememberTracks(tracks);
  const first = startTrack ? playlistPlayable(startTrack) : tracks[0];
  playTrack(first, { list: tracks, playAll: !startTrack, keepIfCurrent: Boolean(startTrack) });
}

function renderMinePlaylists() {
  const box = $("#minePlaylists");
  const stats = $("#playlistsStats");
  const back = $("#playlistBackBtn");
  const createBtn = $("#createPlaylistBtn");
  const title = $("#playlistsTitle");
  if (!box) return;
  if (PUBLIC_WEB && !state.cmsUser) {
    if (title) title.textContent = "歌单";
    if (stats) stats.textContent = "登录后，自建歌单会跟着喜相逢账号保存。";
    if (back) back.hidden = true;
    if (createBtn) createBtn.hidden = true;
    box.replaceChildren(
      el(
        "div",
        { class: "blank-state" },
        el("h2", { text: "还没有登录" }),
        el("p", { text: "登录喜相逢账号后，就可以自己建歌单。" }),
        el("a", {
          class: "btn btn-primary",
          href: $("#authBtn")?.href || loginHref(),
          text: "登录",
        })
      )
    );
    return;
  }
  if (createBtn) createBtn.hidden = Boolean(state.minePlaylistId);
  if (state.minePlaylistId && state.minePlaylist) {
    const playlist = state.minePlaylist;
    const tracks = playlist.tracks || [];
    if (title) title.textContent = playlist.name || "歌单";
    if (stats) stats.textContent = tracks.length ? `${tracks.length} 首` : "这个歌单还是空的。";
    if (back) back.hidden = false;
    const nodes = [
      el(
        "div",
        { class: "list-playbar" },
        el("span", { class: "fine", text: tracks.length ? "点歌曲即可试听" : "从搜索或收藏里把歌加进来" }),
        el(
          "div",
          { class: "list-play-actions" },
          el("button", { class: "btn btn-primary list-play-all", type: "button", onclick: () => playMinePlaylist(playlist) }, "播放全部"),
          el("button", { class: "btn btn-ghost", type: "button", onclick: () => renameMinePlaylist(playlist) }, "重命名"),
          el("button", { class: "btn btn-ghost", type: "button", onclick: () => deleteMinePlaylist(playlist) }, "删除歌单")
        )
      ),
    ];
    if (!tracks.length) {
      nodes.push(
        el(
          "div",
          { class: "blank-state" },
          el("h2", { text: "还没有歌" }),
          el("p", { text: "去搜索里找到想听的歌，点加号就能放进这个歌单。" })
        )
      );
    } else {
      for (const track of tracks) {
        const item = playlistPlayable(track);
        const row = el("div", { class: "mine-playlist-row", dataset: { uid: item.uid } });
        row.append(
          coverNode(item, "cover"),
          el(
            "div",
            { class: "track-text" },
            el("span", { class: "t-title", text: item.title || "未命名", title: item.title || "" }),
            el("span", { class: "t-artist", text: item.artist_text, title: item.artist_text })
          ),
          el(
            "button",
            { type: "button", class: "row-btn", dataset: { mine: "play" }, title: "试听", "aria-label": `试听 ${item.title || "歌曲"}` },
            icon("play")
          ),
          el(
            "button",
            { type: "button", class: "row-btn", dataset: { mine: "remove" }, title: "移出歌单", "aria-label": `把 ${item.title || "歌曲"} 移出歌单` },
            icon("trash")
          )
        );
        nodes.push(row);
      }
    }
    box.replaceChildren(...nodes);
    return;
  }
  if (title) title.textContent = "歌单";
  if (back) back.hidden = true;
  if (stats) {
    stats.textContent = state.minePlaylists.length
      ? `${state.minePlaylists.length} 个歌单${usesCloudLibrary() ? "，已跟账号保存。" : "，保存在这台设备上。"}`
      : PUBLIC_WEB
        ? "登录后可以自己建歌单。"
        : "自己建歌单，把想听的歌放进去。登录后会跟账号同步。";
  }
  if (!state.minePlaylists.length) {
    box.replaceChildren(
      el(
        "div",
        { class: "blank-state" },
        el("h2", { text: "还没有歌单" }),
        el("p", { text: "点「新建歌单」，再从搜索结果里把歌加进来。" }),
        el("button", { class: "btn btn-primary", type: "button", onclick: () => promptCreatePlaylist() }, "新建歌单")
      )
    );
    return;
  }
  box.replaceChildren(
    ...state.minePlaylists.map((playlist) => {
      const count = playlist.track_count ?? (playlist.tracks || []).length;
      const card = el("div", { class: "mine-playlist-card", dataset: { playlist: playlist.id } });
      card.append(
        el(
          "div",
          {},
          el("strong", { text: playlist.name || "未命名歌单" }),
          el("div", { class: "mine-playlist-meta", text: `${count} 首` })
        ),
        el(
          "div",
          { class: "mine-playlist-actions" },
          el("button", { class: "btn btn-ghost", type: "button", dataset: { mineList: "open" }, text: "打开" }),
          el("button", { class: "btn btn-ghost", type: "button", dataset: { mineList: "rename" }, text: "重命名" }),
          el("button", { class: "btn btn-ghost", type: "button", dataset: { mineList: "delete" }, text: "删除" })
        )
      );
      return card;
    })
  );
}

function bindMinePlaylists() {
  $("#createPlaylistBtn")?.addEventListener("click", () => promptCreatePlaylist());
  $("#playlistBackBtn")?.addEventListener("click", closeMinePlaylist);
  const box = $("#minePlaylists");
  if (!box || box.dataset.bound === "1") return;
  box.dataset.bound = "1";
  box.addEventListener("click", (event) => {
    const card = event.target.closest("[data-playlist]");
    if (card) {
      const playlist = state.minePlaylists.find((item) => item.id === card.dataset.playlist);
      if (!playlist) return;
      const action = event.target.closest("[data-mine-list]");
      if (action?.dataset.mineList === "rename") {
        renameMinePlaylist(playlist);
        return;
      }
      if (action?.dataset.mineList === "delete") {
        deleteMinePlaylist(playlist);
        return;
      }
      openMinePlaylist(playlist.id);
      return;
    }
    const row = event.target.closest("[data-uid]");
    if (!row || !state.minePlaylist) return;
    const track = (state.minePlaylist.tracks || []).find((item) => mineTrackKey(item) === row.dataset.uid);
    if (!track) return;
    const action = event.target.closest("[data-mine]");
    if (action?.dataset.mine === "remove") {
      removeTrackFromMinePlaylist(state.minePlaylist.id, track);
      return;
    }
    playMinePlaylist(state.minePlaylist, track);
  });
}

/* ---------- 视图切换 ---------- */

function switchView(view) {
  const allowed = PUBLIC_WEB ? ["search", "favorites", "playlists", "settings"] : ["search", "library", "favorites", "playlists", "settings"];
  if (!allowed.includes(view)) view = "search";
  state.view = view;
  $$(".view").forEach((section) => {
    section.hidden = section.id !== `view-${view}`;
  });
  const activeView = $(`#view-${view}`);
  if (activeView) {
    activeView.classList.remove("view-enter");
    void activeView.offsetWidth;
    activeView.classList.add("view-enter");
    activeView.addEventListener("animationend", () => activeView.classList.remove("view-enter"), { once: true });
  }
  $$(".tab, .phone-tab").forEach((tab) => {
    tab.classList.toggle("is-active", tab.dataset.view === view);
  });
  if (location.hash !== `#${view}`) {
    const url = new URL(location.href);
    url.hash = view;
    history.replaceState(null, "", url);
  }
  if (view === "library") loadLibrary();
  if (view === "favorites") {
    if (state.cmsUser) pullFavorites().catch((error) => console.error(error));
    else renderFavorites();
  }
  if (view === "playlists") {
    loadMinePlaylists().then(() => {
      if (state.minePlaylistId) openMinePlaylist(state.minePlaylistId);
      else renderMinePlaylists();
    });
  }
  if (view === "settings") loadSettings();
  if (view === "search") {
    syncHomeCharts();
    if (!$("#homeCharts")?.hidden && !homeChartsLoaded) loadHomeCharts();
  } else {
    const panel = $("#homeCharts");
    if (panel) panel.hidden = true;
  }
  window.scrollTo(0, 0);
  syncBackTop();
}

const BACK_TOP_AFTER = 420;

function pageScrollTop() {
  return window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0;
}

function syncBackTop() {
  const button = $("#backTop");
  if (!button) return;
  button.hidden = pageScrollTop() < BACK_TOP_AFTER;
}

function bindBackTop() {
  const button = $("#backTop");
  if (!button) return;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  button.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: reduce ? "auto" : "smooth" });
    button.hidden = true;
  });
  window.addEventListener("scroll", syncBackTop, { passive: true });
  document.addEventListener("scroll", syncBackTop, { passive: true });
  window.addEventListener("resize", syncBackTop);
  syncBackTop();
}

function routeFromHash() {
  const view = location.hash.replace("#", "");
  const allowed = PUBLIC_WEB ? ["search", "favorites", "playlists", "settings"] : ["search", "library", "favorites", "playlists", "settings"];
  switchView(allowed.includes(view) ? view : "search");
}

function libraryPlaceText() {
  if (state.isAndroid) return " · 保存在本机";
  return state.settings ? ` · ${state.settings.save_dir}` : "";
}

function isPhoneLayout() {
  return window.matchMedia("(max-width: 820px)").matches;
}

function syncPhoneChrome() {
  state.isAndroid = Boolean(window.MUSICDOCK_ANDROID || window.MUSICDOCK_MOBILE) || /android|iphone|ipad|ipod|openharmony|harmonyos/i.test(navigator.userAgent || "");
  const phone = isPhoneLayout();
  document.documentElement.classList.toggle("is-phone", phone);
  document.documentElement.classList.toggle("is-android", state.isAndroid);
  document.documentElement.classList.toggle("is-mobile", state.isAndroid);
  const more = $("#playerMore");
  if (more) more.hidden = !phone;
  if (!phone) setPlayerMore(false);
  syncAndroidChrome(document.documentElement.dataset.theme || "dark");
  applyAndroidSettingsChrome();
}

function applyAndroidSettingsChrome() {
  if (!state.isAndroid) return;
  const pick = $("#pickFolderBtn");
  const open = $("#openFolderBtn");
  const folder = $("#folderBtn");
  const libraryFolder = $("#libraryFolderBtn");
  const queueFolder = $("#queueFolderBtn");
  const saveDir = $("#saveDir");
  const hint = $("#saveDirHint");
  if (pick) pick.hidden = true;
  if (open) open.hidden = true;
  if (folder) folder.hidden = true;
  if (libraryFolder) libraryFolder.hidden = true;
  if (queueFolder) queueFolder.hidden = true;
  if (saveDir) {
    saveDir.readOnly = true;
    saveDir.setAttribute("aria-readonly", "true");
  }
  if (hint) {
    const path = saveDir?.value?.trim();
    hint.textContent = path
      ? `歌曲保存在这台手机：${path}。不用改路径，也不能打开电脑文件夹。`
      : "歌曲保存在这台手机的音乐坞目录里，不用改路径，也不能打开电脑文件夹。";
  }
}

function syncAndroidChrome(theme) {
  const bridge = window.MusicDockAndroid;
  if (!bridge || typeof bridge.setTheme !== "function") return;
  try {
    bridge.setTheme(theme === "light" ? "light" : "dark");
  } catch {
    /* 电脑端没有这个接口 */
  }
}

function setPlayerMore(open) {
  const player = $("#player");
  const more = $("#playerMore");
  if (!player || !more) return;
  player.classList.toggle("is-expanded", open);
  more.setAttribute("aria-expanded", open ? "true" : "false");
  more.setAttribute("aria-label", open ? "收起播放控制" : "展开播放控制");
  more.title = open ? "收起播放控制" : "展开播放控制";
}

function togglePlayerMore() {
  const player = $("#player");
  if (!player) return;
  setPlayerMore(!player.classList.contains("is-expanded"));
}

function bindPhoneChrome() {
  syncPhoneChrome();
  window.matchMedia("(max-width: 820px)").addEventListener("change", syncPhoneChrome);
  window.musicdockHandleBack = handlePhoneBack;
}

function handlePhoneBack() {
  if ($("#nowPlaying") && !$("#nowPlaying").hidden) {
    closeNowPlaying();
    return true;
  }
  if ($("#lyricsFloat") && !$("#lyricsFloat").hidden) {
    closeLyrics();
    return true;
  }
  if ($("#modalLayer") && !$("#modalLayer").hidden) {
    closeModal();
    return true;
  }
  if ($("#queueDrawer")?.classList.contains("is-open")) {
    closeQueue();
    return true;
  }
  if ($("#player")?.classList.contains("is-expanded")) {
    setPlayerMore(false);
    return true;
  }
  if (state.view === "playlists" && state.minePlaylistId) {
    closeMinePlaylist();
    return true;
  }
  if (state.view !== "search") {
    switchView("search");
    return true;
  }
  return false;
}

/* ---------- 动态背景 ---------- */

let ambientPulse = () => {};
let ambientRedraw = () => {};

function initAmbient() {
  const canvas = $("#ambient");
  if (!canvas) return;
  const ctx = canvas.getContext("2d", { alpha: true });
  if (!ctx) return;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const blobs = [
    { color: "198,122,76", x: 0.16, y: 0.2, r: 0.34, ax: 0.05, ay: 0.05, sx: 0.000085, sy: 0.000065, phase: 0.0, alpha: 0.6 },
    { color: "234,176,118", x: 0.5, y: 0.04, r: 0.2, ax: 0.06, ay: 0.05, sx: 0.00007, sy: 0.00011, phase: 2.1, alpha: 0.35 },
    { color: "110,158,136", x: 0.84, y: 0.42, r: 0.42, ax: 0.05, ay: 0.06, sx: 0.00006, sy: 0.00008, phase: 4.0, alpha: 0.5 },
    { color: "132,68,42", x: 0.2, y: 0.86, r: 0.34, ax: 0.04, ay: 0.05, sx: 0.000045, sy: 0.00006, phase: 1.2, alpha: 0.4 },
    { color: "50,88,82", x: 0.74, y: 0.82, r: 0.38, ax: 0.06, ay: 0.04, sx: 0.00008, sy: 0.00005, phase: 5.4, alpha: 0.42 },
    { color: "243,219,186", x: 0.66, y: 0.5, r: 0.12, ax: 0.04, ay: 0.03, sx: 0.00009, sy: 0.00007, phase: 3.2, alpha: 0.18 },
  ];
  const erasers = [
    { x: 0.42, y: 0.54, r: 0.3, ax: 0.04, ay: 0.05, sx: 0.00006, phase: 2.4, alpha: 0.55 },
    { x: 0.6, y: 0.16, r: 0.2, ax: 0.05, ay: 0.03, sx: 0.00008, phase: 5.0, alpha: 0.35 },
    { x: 0.13, y: 0.64, r: 0.16, ax: 0.04, ay: 0.04, sx: 0.00007, phase: 1.1, alpha: 0.3 },
  ];
  let width = 0;
  let height = 0;
  let energy = 0;
  let pointerTargetX = 0;
  let pointerTargetY = 0;
  let pointerX = 0;
  let pointerY = 0;
  let lastFrame = 0;

  const resize = () => {
    width = window.innerWidth;
    height = window.innerHeight;
    const scale = 0.52;
    canvas.width = Math.max(1, Math.floor(width * scale));
    canvas.height = Math.max(1, Math.floor(height * scale));
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    draw(9000, true);
  };

  const draw = (time, force = false) => {
    if (!force && time - lastFrame < 34) {
      requestAnimationFrame(draw);
      return;
    }
    lastFrame = time;
    pointerX += (pointerTargetX - pointerX) * 0.035;
    pointerY += (pointerTargetY - pointerY) * 0.035;
    energy *= 0.985;
    // 画布铺一层底色，再叠加光雾。浅色时改用更淡的光，避免把界面洗白。
    const light = document.documentElement.dataset.theme === "light";
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = light ? "#e7ebe6" : "#070908";
    ctx.fillRect(0, 0, width, height);
    ctx.globalCompositeOperation = light ? "source-over" : "lighter";
    for (const blob of blobs) {
      const baseX = (blob.x + Math.sin(time * blob.sx + blob.phase) * blob.ax + pointerX * 0.032) * width;
      const baseY = (blob.y + Math.cos(time * blob.sy + blob.phase) * blob.ay + pointerY * 0.028) * height;
      const baseRadius = blob.r * Math.min(width, height) * (1 + Math.sin(time * blob.sx * 0.7 + blob.phase) * 0.12 + energy * 0.06);
      const lobes = [
        { dx: 0, dy: 0, scale: 1, opacity: 1 },
        { dx: Math.sin(time * blob.sx * 1.6 + blob.phase) * 0.55, dy: Math.cos(time * blob.sy * 1.3 + blob.phase) * 0.45, scale: 0.58, opacity: 0.58 },
        { dx: Math.cos(time * blob.sx * 1.1 + blob.phase + 1.4) * 0.68, dy: Math.sin(time * blob.sy * 1.5 + blob.phase + 0.8) * 0.52, scale: 0.44, opacity: 0.44 },
      ];
      for (const lobe of lobes) {
        const x = baseX + lobe.dx * baseRadius;
        const y = baseY + lobe.dy * baseRadius;
        const radius = baseRadius * lobe.scale * (1 + Math.sin(time * blob.sx + lobe.dx) * 0.08);
        const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
        const alpha = blob.alpha * lobe.opacity * (1 + energy * 0.22) * (light ? 0.28 : 1);
        gradient.addColorStop(0, `rgba(${blob.color},${alpha})`);
        gradient.addColorStop(0.42, `rgba(${blob.color},${alpha * 0.38})`);
        gradient.addColorStop(1, `rgba(${blob.color},0)`);
        ctx.fillStyle = gradient;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    // 用深墨色块压出留白，形成泼墨的“空洞”
    ctx.globalCompositeOperation = "source-over";
    for (const eraser of erasers) {
      const x = (eraser.x + Math.sin(time * eraser.sx + eraser.phase) * eraser.ax) * width;
      const y = (eraser.y + Math.cos(time * eraser.sx * 0.8 + eraser.phase) * eraser.ay) * height;
      const radius = eraser.r * Math.min(width, height) * (1 + Math.sin(time * eraser.sx + eraser.phase) * 0.08);
      const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
      const blot = light ? "231,235,230" : "5,7,6";
      gradient.addColorStop(0, `rgba(${blot},${eraser.alpha})`);
      gradient.addColorStop(0.6, `rgba(${blot},${eraser.alpha * 0.55})`);
      gradient.addColorStop(1, `rgba(${blot},0)`);
      ctx.fillStyle = gradient;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fill();
    }
    if (!reduced) requestAnimationFrame(draw);
  };

  ambientPulse = () => {
    energy = 1;
  };
  // 减少动态效果时背景只画一帧。切换浅色或深色后必须重画，否则标题会落在旧底色上。
  ambientRedraw = () => {
    if (reduced) draw(performance.now(), true);
  };

  window.addEventListener("resize", resize, { passive: true });
  window.addEventListener(
    "pointermove",
    (event) => {
      pointerTargetX = event.clientX / window.innerWidth - 0.5;
      pointerTargetY = event.clientY / window.innerHeight - 0.5;
    },
    { passive: true }
  );
  resize();
  if (!reduced) requestAnimationFrame(draw);
}

function initPlaceholder() {
  const input = $("#searchInput");
  if (!input) return;
  const phrases = ["搜歌名、歌手，或歌单名…", "试试「一人一首成名曲」", "试试「晴天 周杰伦」", "也可以粘贴歌单链接"];
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let index = 0;
  let position = phrases[0].length;
  let deleting = true;

  const tick = () => {
    if (document.activeElement === input || input.value.trim()) {
      setTimeout(tick, 1400);
      return;
    }
    const phrase = phrases[index];
    if (deleting) {
      position -= 1;
      input.placeholder = phrase.slice(0, Math.max(0, position)) || " ";
      if (position <= 0) {
        deleting = false;
        index = (index + 1) % phrases.length;
        setTimeout(tick, 420);
        return;
      }
      setTimeout(tick, 26);
    } else {
      position += 1;
      input.placeholder = phrase.slice(0, position);
      if (position >= phrase.length) {
        deleting = true;
        setTimeout(tick, 2100);
        return;
      }
      setTimeout(tick, 62);
    }
  };
  setTimeout(tick, 5200);
}

init();
