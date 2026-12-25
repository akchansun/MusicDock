const LRC_TIME = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;

function applyDesktopTheme() {
  try {
    const pref = localStorage.getItem("musicdock.theme") || "dark";
    const dark = pref === "dark" || (pref !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
  } catch (e) {}
}
applyDesktopTheme();
window.addEventListener("storage", (event) => {
  if (!event.key || event.key === "musicdock.theme") applyDesktopTheme();
});
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyDesktopTheme);

const bar = document.getElementById("lyricsFloat");
const full = document.getElementById("nowPlaying");
const card = document.getElementById("nowPlayingCard");
const lineNode = document.getElementById("lyricsText");
const nextNode = document.getElementById("lyricsNext");
const titleNode = document.getElementById("nowPlayingTitle");
const artistNode = document.getElementById("nowPlayingArtist");
const linesNode = document.getElementById("nowPlayingLyrics");
const coverNode = document.getElementById("nowPlayingCover");
const fallbackNode = document.getElementById("nowPlayingFallback");

let lyricKey = "";
let lines = [];
let loadToken = 0;
let lastStyle = "";
let lastActive = null;
let renderedKey = "";
let coverKey = "";
let pinned = false;

function bridge() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function parseLrc(text) {
  const parsed = [];
  for (const raw of String(text || "").split(/\r?\n/)) {
    const stamps = [...raw.matchAll(LRC_TIME)];
    const content = raw.replace(/\[[^\]]*\]/g, "").trim();
    if (!stamps.length || !content) continue;
    for (const match of stamps) {
      const fraction = match[3] ? Number(`0.${match[3].padEnd(3, "0")}`) : 0;
      parsed.push({
        time: Number(match[1]) * 60 + Number(match[2]) + fraction,
        text: content,
        trans: "",
      });
    }
  }
  return parsed.sort((a, b) => a.time - b.time);
}

function attachTranslations(parsed, translated) {
  const extras = parseLrc(translated).filter((line) => line.text && line.text !== "//");
  if (!extras.length) return parsed;
  return parsed.map((line) => {
    const hit = extras.find((item) => Math.abs(item.time - line.time) <= 0.4);
    return { ...line, trans: hit ? hit.text : "" };
  });
}

function lyricIndex(current) {
  let index = -1;
  for (let i = 0; i < lines.length; i += 1) {
    if (lines[i].time <= current + 0.12) index = i;
    else break;
  }
  return index;
}

function currentStyle(snapshot) {
  if (snapshot.style === "line" || snapshot.style === "pair" || snapshot.style === "full") {
    return snapshot.style;
  }
  return "full";
}

function markStyle(style) {
  document.querySelectorAll("[data-lyrics-style]").forEach((button) => {
    const on = button.dataset.lyricsStyle === style;
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function markPinned() {
  document.querySelectorAll("[data-desktop-lyrics]").forEach((button) => {
    button.classList.toggle("is-on", pinned);
    button.setAttribute("aria-pressed", pinned ? "true" : "false");
    const label = pinned ? "取消钉住" : "钉在桌面";
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
    if (button.classList.contains("now-playing-pin")) button.textContent = label;
  });
}

function musicIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#i-music");
  svg.append(use);
  return svg;
}

function showCover(snapshot) {
  const key = snapshot.kind === "library" ? `lib:${snapshot.id}` : String(snapshot.cover || snapshot.uid || "");
  if (key === coverKey) return;
  coverKey = key;
  const title = snapshot.title || "歌曲";
  const remote = snapshot.cover && /^https?:\/\//i.test(snapshot.cover) ? snapshot.cover : "";
  const local = snapshot.kind === "library" && snapshot.id ? `/api/library/${snapshot.id}/cover` : "";
  const url = remote || local;
  if (!url) {
    coverNode.hidden = true;
    coverNode.removeAttribute("src");
    fallbackNode.hidden = false;
    fallbackNode.replaceChildren(musicIcon());
    return;
  }
  coverNode.hidden = false;
  fallbackNode.hidden = true;
  coverNode.src = url;
  coverNode.alt = `${title} 封面`;
  coverNode.onerror = () => {
    coverNode.hidden = true;
    fallbackNode.hidden = false;
    fallbackNode.replaceChildren(musicIcon());
  };
}

function showCompact(style, text, next) {
  bar.hidden = false;
  full.hidden = true;
  bar.classList.toggle("is-pair", style === "pair");
  lineNode.textContent = text;
  const showNext = style === "pair" && Boolean(next);
  nextNode.hidden = !showNext;
  nextNode.textContent = showNext ? next : "";
}

function renderFullLines(active, message) {
  const key = `${lyricKey}:${lines.length}:${message || ""}`;
  if (renderedKey !== key) {
    linesNode.replaceChildren();
    if (message) {
      const empty = document.createElement("p");
      empty.className = "fine";
      empty.textContent = message;
      linesNode.append(empty);
    } else if (!lines.length) {
      const empty = document.createElement("p");
      empty.className = "fine";
      empty.textContent = lineNode.textContent || "这首暂时没有歌词";
      linesNode.append(empty);
    } else {
      lines.forEach((line, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "now-playing-line";
        button.dataset.index = String(index);
        const original = document.createElement("span");
        original.className = "now-playing-original";
        original.textContent = line.text;
        button.append(original);
        if (line.trans) {
          const trans = document.createElement("span");
          trans.className = "now-playing-trans";
          trans.textContent = line.trans;
          button.append(trans);
        }
        button.addEventListener("click", () => {
          if (Number.isFinite(line.time)) bridge()?.desktop_lyrics_seek?.(line.time);
        });
        linesNode.append(button);
      });
    }
    renderedKey = key;
  }
  [...linesNode.querySelectorAll(".now-playing-line")].forEach((node, index) => {
    node.classList.toggle("is-active", index === active);
    node.classList.toggle("is-near", Math.abs(index - active) === 1);
  });
  if (active !== lastActive) {
    const current = linesNode.querySelector(".now-playing-line.is-active");
    current?.scrollIntoView({ block: "center", behavior: "smooth" });
    lastActive = active;
  }
}

function showFull(snapshot, active, message) {
  bar.hidden = true;
  full.hidden = false;
  titleNode.textContent = snapshot.title || "未在播放";
  artistNode.textContent = snapshot.artist || "";
  showCover(snapshot);
  renderFullLines(active, message);
}

async function loadLyrics(snapshot) {
  const key = snapshot.kind === "library" ? `lib:${snapshot.id}` : String(snapshot.uid || "");
  if (!key || key === lyricKey) return;
  lyricKey = key;
  lines = [];
  renderedKey = "";
  const token = ++loadToken;
  lineNode.textContent = "正在加载歌词…";
  nextNode.hidden = true;
  const url = snapshot.kind === "library"
    ? `/api/library/${snapshot.id}/lyrics`
    : `/api/lyrics/${encodeURIComponent(snapshot.uid)}`;
  try {
    const response = await fetch(url);
    const payload = await response.json();
    if (token !== loadToken) return;
    const lyricPayload = payload?.lyrics && typeof payload.lyrics === "object" ? payload.lyrics : payload;
    lines = attachTranslations(parseLrc(lyricPayload?.lrc), lyricPayload?.translated);
    if (!lines.length) lineNode.textContent = "这首暂时没有歌词";
  } catch {
    if (token !== loadToken) return;
    lyricKey = "";
    lineNode.textContent = "歌词加载失败";
  }
}

function paint(snapshot) {
  const style = currentStyle(snapshot);
  if (style !== lastStyle) {
    lastStyle = style;
    bridge()?.desktop_lyrics_fit?.(style);
  }
  markStyle(style);
  markPinned();
  if (!snapshot.has_track) {
    lyricKey = "";
    lines = [];
    coverKey = "";
    if (style === "full") showFull(snapshot, -1, "还没有在播放");
    else showCompact(style, "还没有在播放", "");
    fitWindow();
    return;
  }
  const current = Number(snapshot.current) || 0;
  const index = lines.length ? lyricIndex(current) : -1;
  const shown = index >= 0 ? index : 0;
  const line = lines[shown];
  const trans = style === "line" ? "" : (line?.trans || "");
  const text = !lines.length
    ? (lineNode.textContent || "正在加载歌词…")
    : (trans ? `${line.text}  ${trans}` : line.text);
  const next = lines[shown + 1]?.text || "";
  if (style === "full") showFull(snapshot, index);
  else showCompact(style, text, next);
  fitWindow();
}

let lastFit = "";

function fitWindow() {
  const node = full.hidden ? bar : card;
  const rect = node.getBoundingClientRect();
  const width = Math.ceil(rect.width);
  const height = Math.ceil(rect.height);
  const key = `${width}x${height}`;
  if (!width || !height || key === lastFit) return;
  lastFit = key;
  bridge()?.desktop_lyrics_resize?.(width, height);
}

window.renderDesktopLyrics = function renderDesktopLyrics(snapshot) {
  const data = snapshot && typeof snapshot === "object" ? snapshot : {};
  if (typeof data.pinned === "boolean") pinned = data.pinned;
  if (Array.isArray(data.lines) && data.lines.length) {
    const key = data.kind === "library" ? `lib:${data.id}` : String(data.uid || "");
    if (key && key !== lyricKey) {
      lyricKey = key;
      renderedKey = "";
    }
    lines = data.lines;
  }
  paint(data);
  if (data.has_track && !(Array.isArray(data.lines) && data.lines.length)) {
    loadLyrics(data).then(() => paint(data));
  }
};

document.querySelectorAll("[data-lyrics-style]").forEach((button) => {
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    bridge()?.desktop_lyrics_style?.(button.dataset.lyricsStyle);
  });
});

document.querySelectorAll("[data-desktop-lyrics]").forEach((button) => {
  button.addEventListener("click", async (event) => {
    event.stopPropagation();
    const api = bridge();
    if (!api) return;
    pinned = Boolean(
      typeof api.desktop_lyrics_pin === "function"
        ? await api.desktop_lyrics_pin(!pinned)
        : await api.desktop_lyrics_set(!pinned)
    );
    markPinned();
  });
});

function closeLyrics() {
  bridge()?.desktop_lyrics_close?.();
}
document.getElementById("lyricsClose").addEventListener("click", closeLyrics);
document.getElementById("nowPlayingClose").addEventListener("click", closeLyrics);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeLyrics();
});

function bindDrag(node) {
  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  node.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest("button")) return;
    dragging = true;
    lastX = event.screenX;
    lastY = event.screenY;
    node.classList.add("is-dragging");
    node.setPointerCapture(event.pointerId);
  });
  node.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    const dx = event.screenX - lastX;
    const dy = event.screenY - lastY;
    lastX = event.screenX;
    lastY = event.screenY;
    if (dx || dy) bridge()?.desktop_lyrics_nudge?.(dx, dy);
  });
  const stop = () => {
    dragging = false;
    node.classList.remove("is-dragging");
  };
  node.addEventListener("pointerup", stop);
  node.addEventListener("pointercancel", stop);
  node.addEventListener("dblclick", (event) => {
    if (event.target.closest("button")) return;
    bridge()?.restore_main?.();
  });
}
bindDrag(bar);
bindDrag(card);
