// --- DOM Helpers (добавлено для исправления ошибки ИИ) ---
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => document.querySelectorAll(selector);
// -----------------------------------------------------------

/* MyMusic — клиентская логика */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const audio = $("#audio");
  const viewEl = $("#view");
  const searchInput = $("#search-input");
  // В Android-приложении WebView добавляет этот объект; в браузере его нет.
  const androidBridge = window.MyMusicAndroid || null;

  const APPEARANCE_KEY = "mymusic_appearance_v1";
  const THEMES = [
    { id: "graphite", name: "Графит", color: "#ffdd55", glow: "120,90,255" },
    { id: "ocean", name: "Океан", color: "#67d4ff", glow: "70,130,255" },
    { id: "violet", name: "Фиолет", color: "#c79bff", glow: "255,120,200" },
    { id: "light", name: "Светлая", color: "#d69a00", glow: "120,160,255" },
  ];
  const SIDEBAR_ITEMS = [
    { id: "nav-home", label: "Главная" },
    { id: "nav-wave", label: "Волна" },
    { id: "nav-liked", label: "Любимое" },
    { id: "nav-library", label: "Коллекция" },
    { id: "collections-block", label: "Подборки в сайдбаре" },
    { id: "lib-path", label: "Путь к фонотеке" },
    { id: "requests-btn", label: "Запросы" },
    { id: "youtube-btn", label: "Скачать с YouTube" },
    { id: "appearance-btn", label: "Оформление" },
    { id: "app-settings-btn", label: "Настройки приложения" },
    { id: "offline-btn", label: "Слушать скачанное" },
    { id: "rescan-btn", label: "Обновить фонотеку" },
  ];
  const PLAYER_ITEMS = [
    { id: "player-cover", label: "Обложка и название" },
    { id: "player-like", label: "Кнопка «Нравится»" },
    { id: "player-progress", label: "Прогресс/время" },
    { id: "player-shuffle", label: "Перемешать" },
    { id: "player-prev", label: "Предыдущий" },
    { id: "player-play", label: "Пуск/пауза" },
    { id: "player-next", label: "Следующий" },
    { id: "player-repeat", label: "Повтор" },
    { id: "player-seed", label: "Волна по треку" },
    { id: "player-volume", label: "Громкость" },
  ];
  const TRACK_LIST_ITEMS = [
    { id: "col-index", label: "Номер" },
    { id: "col-cover", label: "Обложка" },
    { id: "col-title", label: "Название/исполнитель" },
    { id: "col-album", label: "Альбом" },
    { id: "col-tags", label: "Теги (BPM/тональность/жанр)" },
    { id: "col-duration", label: "Время" },
    { id: "col-actions", label: "Действия (скачать/лайк/в подборку)" },
  ];

  function defaultAppearance() {
    return {
      theme: "graphite",
      accent: "#ffdd55",
      accentCustom: false,
      playerCompact: false,
      playerLayout: "default",
      sidebarHidden: [],
      sidebarOrder: SIDEBAR_ITEMS.map((item) => item.id),
      playerHidden: [],
      playerOrder: PLAYER_ITEMS.map((item) => item.id),
      trackColsHidden: [],
      trackColsOrder: TRACK_LIST_ITEMS.map((item) => item.id),
      waveShowNext: true,
      waveNextCount: 15,
      waveFilter: "all",
    };
  }

  function normalizeOrder(order, items) {
    const known = items.map((item) => item.id);
    const seen = new Set();
    const out = [];
    (Array.isArray(order) ? order : []).forEach((id) => {
      if (known.indexOf(id) !== -1 && !seen.has(id)) { seen.add(id); out.push(id); }
    });
    known.forEach((id) => { if (!seen.has(id)) out.push(id); });
    return out;
  }

  function normalizeHidden(hidden, items) {
    const known = items.map((item) => item.id);
    const out = [];
    (Array.isArray(hidden) ? hidden : []).forEach((id) => {
      if (known.indexOf(id) !== -1 && out.indexOf(id) === -1) out.push(id);
    });
    return out;
  }

  function normalizeHexColor(value, fallback) {
    const v = String(value || "").trim();
    return /^#[0-9a-fA-F]{6}$/.test(v) ? v.toLowerCase() : fallback;
  }

  function hexToRgb(hex) {
    const v = normalizeHexColor(hex, "#ffdd55").slice(1);
    return {
      r: parseInt(v.slice(0, 2), 16),
      g: parseInt(v.slice(2, 4), 16),
      b: parseInt(v.slice(4, 6), 16),
    };
  }

  function mixColor(hex, target, amount) {
    const c = hexToRgb(hex);
    const t = target;
    const m = Math.max(0, Math.min(1, amount));
    const ch = (a, b) => Math.round(a + (b - a) * m);
    return `rgb(${ch(c.r, t.r)}, ${ch(c.g, t.g)}, ${ch(c.b, t.b)})`;
  }

  function rgba(hex, alpha) {
    const c = hexToRgb(hex);
    return `rgba(${c.r}, ${c.g}, ${c.b}, ${alpha})`;
  }

  function textOn(hex) {
    const c = hexToRgb(hex);
    const yiq = (c.r * 299 + c.g * 587 + c.b * 114) / 1000;
    return yiq >= 150 ? "#17130a" : "#f8f8fb";
  }

  function loadAppearance() {
    try {
      const raw = localStorage.getItem(APPEARANCE_KEY);
      if (!raw) return defaultAppearance();
      const data = JSON.parse(raw);
      const def = defaultAppearance();
      const theme = THEMES.some((t) => t.id === data.theme) ? data.theme : def.theme;
      const themeDef = THEMES.find((t) => t.id === theme) || THEMES[0];
      const accent = normalizeHexColor(data.accent, themeDef.color);
      const playerLayout = ["default", "stacked", "wide"].indexOf(data.playerLayout) !== -1 ? data.playerLayout : "default";
      const waveNextCount = Math.max(5, Math.min(50, Number(data.waveNextCount) || 15));
      const waveFilter = ["all", "liked", "unheard", "genre"].indexOf(data.waveFilter) !== -1 ? data.waveFilter : "all";
      return {
        theme,
        accent,
        accentCustom: !!data.accentCustom,
        playerCompact: !!data.playerCompact,
        playerLayout,
        sidebarHidden: normalizeHidden(data.sidebarHidden, SIDEBAR_ITEMS),
        sidebarOrder: normalizeOrder(data.sidebarOrder, SIDEBAR_ITEMS),
        playerHidden: normalizeHidden(data.playerHidden, PLAYER_ITEMS),
        playerOrder: normalizeOrder(data.playerOrder, PLAYER_ITEMS),
        trackColsHidden: normalizeHidden(data.trackColsHidden, TRACK_LIST_ITEMS),
        trackColsOrder: normalizeOrder(data.trackColsOrder, TRACK_LIST_ITEMS),
        waveShowNext: data.waveShowNext !== false,
        waveNextCount,
        waveFilter,
      };
    } catch (error) {
      return defaultAppearance();
    }
  }

  function saveAppearance() {
    try { localStorage.setItem(APPEARANCE_KEY, JSON.stringify(state.appearance)); }
    catch (error) { /* старый WebView/приватный режим */ }
  }

  function updateAccentIcons(accent) {
    try {
      const color = normalizeHexColor(accent, "#ffdd55").replace("#", "%23");
      const ink = (textOn(accent) === "#f8f8fb") ? "%23f8f8fb" : "%2317130a";
      const svg = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='" + color + "'/%3E%3Cpath d='M13 10v11.5a3.5 3.5 0 1 1-2-3.15V12l10-2v9.5a3.5 3.5 0 1 1-2-3.15V7z' fill='" + ink + "'/%3E%3C/svg%3E";
      let link = document.querySelector("link[rel~='icon']");
      if (!link) {
        link = document.createElement("link");
        link.rel = "icon";
        document.head.appendChild(link);
      }
      link.setAttribute("href", svg);
      let meta = document.querySelector("meta[name='theme-color']");
      if (!meta) {
        meta = document.createElement("meta");
        meta.name = "theme-color";
        document.head.appendChild(meta);
      }
      meta.setAttribute("content", normalizeHexColor(accent, "#ffdd55"));
    } catch (error) { /* ignore */ }
  }

  function applyTheme() {
    const a = state.appearance || defaultAppearance();
    const theme = a.theme || "graphite";
    const themeDef = THEMES.find((t) => t.id === theme) || THEMES[0];
    const accent = normalizeHexColor(a.accent, themeDef.color);
    const root = document.documentElement;
    root.setAttribute("data-theme", theme);
    root.setAttribute("data-player-layout", a.playerLayout || "default");
    root.style.setProperty("--accent", accent);
    root.style.setProperty("--accent-soft", mixColor(accent, { r: 255, g: 255, b: 255 }, 0.18));
    root.style.setProperty("--accent-strong", mixColor(accent, { r: 0, g: 0, b: 0 }, 0.16));
    root.style.setProperty("--accent-ink", textOn(accent));
    root.style.setProperty("--accent-glow", rgba(accent, theme === "light" ? 0.18 : 0.24));
    root.style.setProperty("--accent-glow-2", "rgba(" + (themeDef.glow || "120,90,255") + "," + (theme === "light" ? "0.10" : "0.22") + ")");
    root.style.setProperty("--accent-bg", rgba(accent, 0.13));
    root.classList.toggle("player-compact", !!a.playerCompact);
    updateAccentIcons(accent);
  }

  const state = {
    appearance: loadAppearance(),
    boot: null,
    view: "home",
    params: {},
    preSearch: null,
    context: [],
    queue: [],
    queueIndex: -1,
    current: null,
    waveMode: false,
    waveSeed: null,
    waveExhausted: false,
    shuffle: false,
    repeat: "off",
    liked: new Set(),
    viewToken: 0,
    playReported: false,
    scanTimer: null,
    searchTimer: null,
    volume: 0.85,
    offline: false,
    downloads: {},
    downloadPrev: {},
    downloadTimer: null,
    downloadThrottleTimer: null,
    downloadToken: "",
    autoSyncBusy: false,
    knownTracks: new Map(),
    user: null,
    authMode: "login",
    authBusy: false,
  };

  /* ------------------------------------------------------------------ */
  /* утилиты                                                             */
  /* ------------------------------------------------------------------ */

  const esc = (value) =>
    String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));

  const fmtTime = (seconds) => {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const total = Math.round(seconds);
    const rest = total % 60;
    return `${Math.floor(total / 60)}:${rest < 10 ? "0" : ""}${rest}`;
  };

  const plural = (n, one, few, many) => {
    const mod10 = n % 10;
    const mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  };

  /** Длительность пачки треков: «2 ч 15 мин» или «42 мин». */
  const fmtTotalDuration = (seconds) => {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.round((total % 3600) / 60);
    if (!hours) return `${minutes} мин`;
    return `${hours} ч ${minutes} мин`;
  };

  async function api(path, options = {}) {
    const opts = Object.assign({}, options);
    if (opts.body !== undefined) {
      opts.body = JSON.stringify(opts.body);
      opts.headers = Object.assign(
        { "Content-Type": "application/json" }, opts.headers || {});
    }
    const request = Object.assign({ credentials: "same-origin" }, opts);
    const response = await fetch(path, request);
    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try { message = (await response.json()).error || message; } catch (error) { /* ignore */ }
      // Сессия истекла или её нет — показываем экран входа. Запросы самого
      // экрана входа (неверный пароль и т. п.) обрабатываются формой.
      if (response.status === 401 && !path.startsWith("/api/auth/")) {
        showAuth();
        const authError = new Error(message);
        authError.authRequired = true;
        throw authError;
      }
      throw new Error(message);
    }
    return response.json();
  }

  /* ------------------------------------------------------------------ */
  /* вход и профили                                                      */
  /* ------------------------------------------------------------------ */

  function renderUser() {
    const account = $("#account");
    const loginButton = $("#login-btn");
    if (!account) return;
    const user = state.user;
    account.classList.toggle("hidden", !user);
    if (loginButton) {
      loginButton.classList.toggle("hidden", !!user || state.offline);
    }
    updateYoutubeButton();
    if (!user) return;
    const name = (user.display_name || user.username || "").trim() || "Профиль";
    $("#account-name").textContent = name;
    $("#account-avatar").textContent = name.charAt(0);
    $("#account-sub").textContent = user.is_admin ? "администратор" : "личный профиль";
  }

  function setAuthMode(mode) {
    state.authMode = mode === "register" ? "register" : "login";
    const register = state.authMode === "register";
    $$("[data-auth-tab]").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.authTab === state.authMode);
    });
    $("#auth-display-row").classList.toggle("hidden", !register);
    $("#auth-submit").textContent = register ? "Создать аккаунт" : "Войти";
    const password = $("#auth-password");
    password.setAttribute("autocomplete", register ? "new-password" : "current-password");
    password.setAttribute("minlength", register ? "8" : "1");
    $("#auth-note").textContent = register
      ? "Пароль не короче 8 символов. Имя — 3–32 символа: буквы, цифры, точка, дефис, подчёркивание. Первый аккаунт получит лайки и историю, накопленные раньше."
      : "Пароль хранится только в виде необратимого хеша. Лайки, история и рекомендации у каждого профиля свои.";
    $("#auth-error").classList.add("hidden");
  }

  function showAuth(mode = "login") {
    setAuthMode(mode);
    $("#auth-screen").classList.remove("hidden");
    if (!state.authBusy) {
      setTimeout(() => {
        const input = $("#auth-username");
        if (input && !$("#auth-screen").classList.contains("hidden")) input.focus();
      }, 80);
    }
  }

  function hideAuth() {
    $("#auth-screen").classList.add("hidden");
  }

  function cleanEntryUrl() {
    const path = location.pathname.replace(/\/+$/, "");
    if (path === "/login" || path === "/register" || path === "/join") {
      try {
        history.replaceState(null, "", "/" + location.hash);
      } catch (error) { /* старый WebView — не критично */ }
    }
  }

  async function submitAuth(event) {
    event.preventDefault();
    if (state.authBusy) return;
    const register = state.authMode === "register";
    const username = $("#auth-username").value.trim();
    const password = $("#auth-password").value;
    const display = $("#auth-display").value.trim();
    const errorEl = $("#auth-error");
    const button = $("#auth-submit");
    const label = button.textContent;

    state.authBusy = true;
    button.disabled = true;
    button.textContent = register ? "Создаём…" : "Входим…";
    errorEl.classList.add("hidden");

    let data;
    try {
      const body = register
        ? { username, password, display_name: display || username }
        : { username, password };
      data = await api(register ? "/api/auth/register" : "/api/auth/login",
        { method: "POST", body });
    } catch (error) {
      errorEl.textContent = error.message;
      errorEl.classList.remove("hidden");
      $("#auth-password").select();
      return;
    } finally {
      state.authBusy = false;
      button.disabled = false;
      button.textContent = label;
    }

    state.user = data.user || null;
    state.boot = null;
    hideAuth();
    cleanEntryUrl();
    $("#auth-password").value = "";
    renderUser();
    try {
      await ensureBoot(true);
      await renderView();
      toast(register
        ? `Аккаунт «${state.user.username}» создан`
        : `С возвращением, ${state.user.display_name || state.user.username}`);
    } catch (error) {
      toast(`Вход выполнен, но данные не загрузились: ${error.message}`);
    }
  }

  async function logout() {
    try {
      await api("/api/auth/logout", { method: "POST", body: {} });
    } catch (error) { /* выходим локально в любом случае */ }
    audio.pause();
    audio.removeAttribute("src");
    location.reload();
  }

  let toastTimer = null;
  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  const ICON = {
    play: '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>',
    pause: '<svg viewBox="0 0 24 24"><path d="M7 5h4v14H7zM13 5h4v14h-4z"/></svg>',
    heart: '<svg viewBox="0 0 24 24"><path d="M12 20s-7.5-4.6-7.5-9.6A4.4 4.4 0 0 1 12 7a4.4 4.4 0 0 1 7.5 3.4C19.5 15.4 12 20 12 20z"/></svg>',
    wave: '<svg viewBox="0 0 24 24"><path d="M3 12c1.5 0 1.5-5 3-5s1.5 10 3 10 1.5-13 3-13 1.5 16 3 16 1.5-10 3-10 1.5 5 3 5"/></svg>',
    shuffle: '<svg viewBox="0 0 24 24"><path d="M4 7h3l3.5 5M4 17h3l10-10h3M14 17h6M17 4l3 3-3 3M17 14l3 3-3 3"/></svg>',
    download: '<svg viewBox="0 0 24 24"><path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14"/></svg>',
    check: '<svg viewBox="0 0 24 24"><path d="m5 12 5 5L20 7"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 4h4M9 7v12M15 7v12M6 7l1 13h10l1-13"/></svg>',
    retry: '<svg viewBox="0 0 24 24"><path d="M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6"/></svg>',
    upload: '<svg viewBox="0 0 24 24"><path d="M12 20V9m0 0 4 4m-4-4-4 4M5 5h14"/></svg>',
  };

  function coverStyle(url) {
    return url ? ` style="background-image:url('${esc(url)}')"` : "";
  }

  function coverImg(url, alt = "") {
    return url
      ? `<img src="${esc(url)}" alt="${esc(alt)}" loading="lazy">`
      : `<span>♪</span>`;
  }

  function collage(covers) {
    const list = (covers || []).filter(Boolean);
    if (!list.length) return `<div class="collage"><div class="collage-empty">♪</div></div>`;
    if (list.length === 1) {
      return `<div class="collage single"><img src="${esc(list[0])}" alt="" loading="lazy"></div>`;
    }
    const imgs = list.slice(0, 4);
    while (imgs.length < 4) imgs.push(list[imgs.length % list.length]);
    return `<div class="collage">${imgs.map((url) => `<img src="${esc(url)}" alt="" loading="lazy">`).join("")}</div>`;
  }

  const liked = (id) => state.liked.has(id);

  /* ------------------------------------------------------------------ */
  /* скачивание для офлайна (Android и десктоп-клиент)                  */
  /* ------------------------------------------------------------------ */

  const bridgeMethod = (name) => !!(androidBridge && typeof androidBridge[name] === "function");

  const bridgeCall = (name, ...args) => {
    if (!bridgeMethod(name)) return null;
    try { return androidBridge[name](...args); } catch (error) { return null; }
  };

  // Слабые телефоны: отключаем тяжёлые blur-эффекты и анимации. Это сильно
  // снижает нагрузку на GPU/CPU старых WebView, не меняя логику плеера.
  function isLowEndDevice() {
    try {
      if (androidBridge) {
        if (typeof androidBridge.isLowEnd === "function" && androidBridge.isLowEnd()) {
          return true;
        }
        // Старые версии Android без обновлённого WebView.
        const match = navigator.userAgent.match(/Android\s+(\d+)/i);
        if (match && Number(match[1]) < 9) return true;
      }
      if (navigator.deviceMemory && navigator.deviceMemory <= 2) return true;
      if (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 2) return true;
    } catch (error) { /* не критично */ }
    return false;
  }

  try {
    if (isLowEndDevice()) document.documentElement.classList.add("perf-low");
  } catch (error) { /* ignore */ }

  // Десктоп-клиент использует тот же мост, что и Android, но скачивает
  // треки не «на телефон», а в локальное офлайн-хранилище компьютера.
  const isDesktopClient = () => !!(bridgeMethod("isDesktop") && bridgeCall("isDesktop"));
  const downloadTarget = () => (isDesktopClient() ? "для офлайна" : "на телефон");
  const downloadDoneTitle = () => (isDesktopClient()
    ? "Скачано для офлайна · нажмите, чтобы удалить"
    : "Скачано на телефон · нажмите, чтобы удалить");

  function rememberTrack(track) {
    if (track && track.id != null) state.knownTracks.set(Number(track.id), track);
  }

  function absUrl(url) {
    if (!url) return "";
    try { return new URL(url, location.href).href; } catch (error) { return url; }
  }

  // Отдельный токен для нативного загрузчика. Cookie входа — HttpOnly,
  // и Android WebView не всегда отдаёт её из фонового потока, поэтому
  // файлы дополнительно авторизуются через Authorization: Bearer.
  async function ensureDownloadToken(force = false) {
    if (state.offline || !bridgeMethod("downloadTrack")) return "";
    if (!force && state.downloadToken) return state.downloadToken;
    try {
      const data = await api("/api/auth/download-token", { method: "POST", body: {} });
      state.downloadToken = data && data.token ? data.token : "";
    } catch (error) {
      state.downloadToken = "";
    }
    return state.downloadToken;
  }

  const AUTO_WINDOW = 30 * 24 * 60 * 60;
  const AUTO_BATCH = 50;
  // Фонк, «slowed»-заливка и похожий мусор не должны попадать в офлайн
  // автоматически. Фильтр смотрит название, исполнителя и альбом.
  const JUNK_TRACK = /phonk|funk|tekk|montagem|nightcore|slowed|reverb|sped\s*up|speed\s*up|hardstyle|hardbass|bass\s*boost/i;

  function isJunkTrack(track) {
    if (!track) return true;
    return JUNK_TRACK.test(`${track.title || ""} ${track.artist || ""} ${track.album || ""}`);
  }

  function autoCandidate(track) {
    if (!track || !track.id || isJunkTrack(track)) return false;
    const status = downloadStatus(track.id);
    return status !== "done" && status !== "queued" && status !== "downloading";
  }

  function newestFirst(left, right) {
    return (Number(right.added_at) || 0) - (Number(left.added_at) || 0)
      || Number(right.id) - Number(left.id);
  }

  /**
   * Догружает в офлайн-папку только то, что выбрал сам пользователь:
   * его лайки, без фонка и похожего мусора. Если лайков ещё нет — берёт
   * недавние треки за последний месяц, тоже без мусора. За один запуск
   * скачивается не больше AUTO_BATCH штук, чтобы не забить память разом.
   */
  async function autoSyncNewTracks() {
    if (state.autoSyncBusy || state.offline || !state.boot) return;
    if (!bridgeMethod("downloadTrack")) return;
    state.autoSyncBusy = true;
    try {
      refreshDownloads(true);
      let tracks = [];
      if (state.liked.size) {
        try {
          const likedData = await api("/api/tracks?liked=1");
          tracks = (likedData.tracks || []).filter((track) => track && track.id);
        } catch (error) {
          tracks = [];
        }
      }
      if (!tracks.length) {
        // У нового аккаунта ещё нет лайков — подхватываем недавние треки.
        try {
          const since = Math.max(0, Date.now() / 1000 - AUTO_WINDOW);
          const data = await api(`/api/tracks/new?since=${encodeURIComponent(since)}&limit=500`);
          tracks = (data.tracks || []).filter((track) => track && track.id);
        } catch (error) {
          return;
        }
      }
      const missing = tracks.filter(autoCandidate);
      missing.sort(newestFirst);
      const batch = missing.slice(0, AUTO_BATCH);
      if (!batch.length) return;
      const added = await downloadMany(batch, { silent: true });
      if (added) {
        toast(`Автозагрузка: ${added} ${plural(added, "трек", "трека", "треков")}`);
      }
    } finally {
      state.autoSyncBusy = false;
    }
  }

  function downloadEntry(trackId) {
    return state.downloads[String(trackId)] || null;
  }

  function downloadStatus(trackId) {
    const entry = downloadEntry(trackId);
    return entry ? entry.status || "none" : "none";
  }

  function downloadButton(track, extra = "") {
    if (!bridgeMethod("downloadTrack")) return "";
    const entry = downloadEntry(track.id) || {};
    const status = entry.status || "none";
    const progress = Number(entry.progress);
    let title = `Скачать ${downloadTarget()}`;
    if (status === "done") title = downloadDoneTitle();
    else if (status === "downloading") title = Number.isFinite(progress) && progress >= 0
      ? `Скачивается: ${Math.round(progress)}%` : "Скачивается…";
    else if (status === "queued") title = "В очереди на скачивание";
    else if (status === "error") title = "Ошибка скачивания · нажмите, чтобы повторить";
    return `<button class="icon-btn download-btn ${extra}${status !== "none" ? ` ${status}` : ""}"
      data-action="download" data-id="${track.id}" title="${esc(title)}">${status === "done" ? ICON.check : ICON.download}</button>`;
  }

  function queueButton(track, extra = "") {
    if (!track || !track.id) return "";
    return `<button class="icon-btn queue-btn ${extra}" data-action="queue-add" data-id="${track.id}" title="Добавить в очередь">` +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h10M4 12h10M4 17h6M16 13v8M12 17h8"/></svg>' +
      `</button>`;
  }

  // Отдельная, явно подписанная кнопка удаления. Она нужна рядом с зелёной
  // галочкой, чтобы удаление скачанного было очевидным, а не скрытым в
  // повторном нажатии на стрелку.
  function removeDownloadButton(track, extra = "") {
    if (!bridgeMethod("removeDownload")) return "";
    const done = downloadStatus(track.id) === "done";
    return `<button class="icon-btn remove-download ${extra}${done ? "" : " hidden"}"
      data-action="remove-download" data-id="${track.id}"
      title="Удалить из скачанных">${ICON.trash}</button>`;
  }

  /**
   * Только в Android-приложении: отправить уже скачанный трек на главный
   * сервер. Попадёт в общую фонотеку после подтверждения администратора.
   * Кнопка видна и в онлайн-режиме — важно, что файл есть локально.
   */
  function addToServerButton(track, extra = "") {
    if (!bridgeMethod("requestAddToServer")) return "";
    const done = downloadStatus(track.id) === "done";
    return `<button class="icon-btn add-server ${extra}${done ? "" : " hidden"}"
      data-action="request-add-server" data-id="${track.id}"
      title="Отправить на главный сервер">${ICON.upload}</button>`;
  }

  function removeDownload(id) {
    if (!bridgeMethod("removeDownload")) return false;
    androidBridge.removeDownload(id);
    delete state.downloads[String(id)];
    applyDownloadButtons();
    toast("Удалено из скачанного");
    if (state.offline) renderView();
    return true;
  }

  function applyDownloadButtons() {
    $$("[data-action='remove-download']").forEach((btn) => {
      btn.classList.toggle("hidden", downloadStatus(btn.dataset.id) !== "done");
    });
    $$("[data-action='request-add-server']").forEach((btn) => {
      btn.classList.toggle("hidden", downloadStatus(btn.dataset.id) !== "done");
    });
    $$("[data-action='download']").forEach((btn) => {
      const entry = downloadEntry(btn.dataset.id) || {};
      const status = entry.status || "none";
      const progress = Number(entry.progress);
      btn.classList.toggle("done", status === "done");
      btn.classList.toggle("busy", status === "queued" || status === "downloading");
      btn.classList.toggle("error", status === "error");
      if (status === "done") {
        btn.innerHTML = ICON.check;
        btn.title = downloadDoneTitle();
      } else if (status === "error") {
        btn.innerHTML = ICON.retry;
        btn.title = `Ошибка: ${entry.error || "не удалось скачать"} · нажмите, чтобы повторить`;
      } else if (status === "queued" || status === "downloading") {
        btn.innerHTML = '<span class="dl-spinner"></span>';
        btn.title = Number.isFinite(progress) && progress >= 0
          ? `Скачивается: ${Math.round(progress)}%` : "Скачивается…";
      } else {
        btn.innerHTML = ICON.download;
        btn.title = `Скачать ${downloadTarget()}`;
      }
    });
  }

  function updateOfflineSwitch() {
    const button = $("#open-offline-btn");
    if (!button) return;
    const available = bridgeMethod("openOffline")
      && bridgeCall("hasDownloads")
      && !state.offline;
    button.classList.toggle("hidden", !available);
    // В офлайн-режиме покажем понятную метку у лайков/синхронизации.
  }

  function reportDownloadError(trackId, entry) {
    // Пишем ошибку в журнал сервера: по ней видно, почему загрузка не идёт
    // (401, 404, нехватка места, обрыв связи), даже если телефон далеко.
    try {
      fetch("/api/client/diag", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "download-error",
          track_id: Number(trackId),
          error: entry.error || "",
          status: entry.status || "",
          offline: !!state.offline,
          href: location.href,
          ua: navigator.userAgent,
        }),
      }).catch(() => { });
    } catch (error) { /* диагностика не должна мешать */ }
  }

  function detectDownloadErrors() {
    const ids = new Set(Object.keys(state.downloads));
    Object.keys(state.downloadPrev).forEach((id) => {
      if (!ids.has(id)) delete state.downloadPrev[id];
    });
    ids.forEach((id) => {
      const entry = state.downloads[id] || {};
      const previous = state.downloadPrev[id];
      if (entry.status === "error" && previous !== "error") {
        const message = entry.error || "неизвестная ошибка";
        if (/401|Нужно войти/i.test(message)) state.downloadToken = "";
        toast(`Не удалось скачать: ${message}`);
        reportDownloadError(id, entry);
      }
      state.downloadPrev[id] = entry.status || "none";
    });
  }

  let lastDownloadsRefresh = 0;

  function refreshDownloads(quiet = false) {
    const startedAt = Date.now();
    // Android шлёт «изменилось» часто; не чаще двух раз в секунду.
    if (quiet && startedAt - lastDownloadsRefresh < 500) {
      if (!state.downloadThrottleTimer) {
        state.downloadThrottleTimer = setTimeout(() => {
          state.downloadThrottleTimer = null;
          refreshDownloads(true);
        }, 500);
      }
      return;
    }
    lastDownloadsRefresh = startedAt;
    updateOfflineSwitch();
    if (!bridgeMethod("getDownloads")) return;
    const raw = bridgeCall("getDownloads");
    if (raw == null) return;
    let data = raw;
    if (typeof raw === "string") {
      try { data = JSON.parse(raw); } catch (error) { return; }
    }
    if (!data || typeof data !== "object") return;
    // Сервер отдаёт готовые треки отдельным массивом id — это заметно
    // меньше JSON, чем полный прогресс по каждому скачанному треку.
    const merged = {};
    if (Array.isArray(data.done)) {
      data.done.forEach((id) => { merged[String(id)] = { status: "done" }; });
    }
    const active = data.tracks || {};
    Object.keys(active).forEach((id) => { merged[id] = active[id]; });
    state.downloads = merged;
    detectDownloadErrors();
    applyDownloadButtons();
    clearTimeout(state.downloadTimer);
    const busy = Object.keys(state.downloads).some(
      (id) => state.downloads[id]
        && (state.downloads[id].status === "queued"
          || state.downloads[id].status === "downloading")
    );
    if (busy) {
      state.downloadTimer = setTimeout(() => refreshDownloads(true), 1500);
    } else if (!quiet && state.offline) {
      // В офлайн-режиме удаление или завершение загрузки меняет содержимое
      // коллекции — перерисуем текущий экран.
      renderView();
    }
  }

  function downloadPayload(track, token = "") {
    return Object.assign({}, track, {
      audio_url: absUrl(track.audio_url),
      cover_url: absUrl(track.cover_url),
      liked: liked(track.id),
      download_token: token,
    });
  }

  async function startDownload(track, { silent = false } = {}) {
    if (!track || !bridgeMethod("downloadTrack")) {
      if (!silent) toast("Скачивание доступно в приложениях MyMusic для Android и Linux");
      return false;
    }
    if (track.offline) {
      if (!silent) toast("Этот трек уже скачан");
      return false;
    }
    const status = downloadStatus(track.id);
    if (status === "done") {
      if (!silent) toast("Трек уже скачан");
      return false;
    }
    if (status === "queued" || status === "downloading") {
      if (!silent) toast("Трек уже скачивается");
      return false;
    }
    const token = await ensureDownloadToken();
    if (!token) {
      if (!silent) toast("Не удалось авторизовать скачивание. Войдите заново.");
      return false;
    }
    rememberTrack(track);
    const payload = downloadPayload(track, token);
    try {
      androidBridge.downloadTrack(JSON.stringify(payload));
    } catch (error) {
      if (!silent) toast("Не удалось начать скачивание");
      return false;
    }
    state.downloads[String(track.id)] = { status: "queued", progress: 0 };
    state.downloadPrev[String(track.id)] = "queued";
    applyDownloadButtons();
    refreshDownloads(true);
    if (!silent) toast(`Скачиваем: ${track.title}`);
    return true;
  }

  async function downloadMany(tracks, { silent = false } = {}) {
    if (!bridgeMethod("downloadTrack")) {
      if (!silent) toast("Скачивание доступно в приложениях MyMusic для Android и Linux");
      return 0;
    }
    const token = await ensureDownloadToken();
    if (!token) {
      if (!silent) toast("Не удалось авторизовать скачивание. Войдите заново.");
      return 0;
    }
    const payloads = [];
    (tracks || []).forEach((track) => {
      if (!track || track.offline) return;
      const status = downloadStatus(track.id);
      if (status === "done" || status === "queued" || status === "downloading") return;
      rememberTrack(track);
      payloads.push(downloadPayload(track, token));
      state.downloads[String(track.id)] = { status: "queued", progress: 0 };
      state.downloadPrev[String(track.id)] = "queued";
    });
    if (!payloads.length) {
      if (!silent) toast("Всё из этого списка уже скачано");
      return 0;
    }
    try {
      if (bridgeMethod("downloadTracks")) {
        androidBridge.downloadTracks(JSON.stringify(payloads));
      } else {
        payloads.forEach((payload) => androidBridge.downloadTrack(JSON.stringify(payload)));
      }
    } catch (error) {
      if (!silent) toast("Не удалось начать скачивание");
      return 0;
    }
    applyDownloadButtons();
    refreshDownloads(true);
    if (!silent) toast(`Скачивание: ${payloads.length} ${plural(payloads.length, "трек", "трека", "треков")}`);
    return payloads.length;
  }

  function likeButton(track, extra = "") {
    const active = liked(track.id);
    return `<button class="icon-btn like-btn ${active ? "liked" : ""} ${extra}"
      data-action="like" data-id="${track.id}" title="${active ? "Убрать из любимого" : "Нравится"}">
      ${ICON.heart}</button>`;
  }

  function eqOrNum(track, index, isCurrent) {
    if (isCurrent) {
      const paused = audio.paused ? " paused" : "";
      return `<div class="eq${paused}"><i></i><i></i><i></i></div>`;
    }
    return `<span class="num">${index + 1}</span><span class="num-play">${ICON.play}</span>`;
  }

  function trackColsConfig() {
    const a = (state && state.appearance) ? state.appearance : defaultAppearance();
    const hidden = new Set(Array.isArray(a.trackColsHidden) ? a.trackColsHidden : []);
    const order = normalizeOrder(a.trackColsOrder, TRACK_LIST_ITEMS);
    return { hidden, order };
  }

  function trackRow(track, index, isCurrent) {
    rememberTrack(track);
    const cfg = trackColsConfig();
    const grid = trackGridTemplate();
    const tags = [];
    if (track.bpm) tags.push(`${Math.round(track.bpm)} BPM`);
    if (track.key) tags.push(track.key);
    if (!tags.length && track.genre) tags.push(track.genre.split(",")[0]);

    const cells = {
      "col-index": `<div class="track-num col-index">${eqOrNum(track, index, isCurrent)}</div>`,
      "col-cover": `<div class="track-cover col-cover">${coverImg(track.cover_url, track.title)}</div>`,
      "col-title": `<div class="track-main col-title">
          <div class="track-title">${esc(track.title)}</div>
          <div class="track-artist">${track.artist ? `<span data-action="artist" data-name="${esc(track.artist)}">${esc(track.artist)}</span>` : "Неизвестный исполнитель"}</div>
        </div>`,
      "col-album": `<div class="track-album col-album">${esc(track.album || "")}</div>`,
      "col-tags": `<div class="track-tags col-tags">${tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>`,
      "col-duration": `<div class="track-dur col-duration">${fmtTime(track.duration)}</div>`,
      "col-actions": `<div class="track-actions col-actions">${queueButton(track)}${downloadButton(track)}${removeDownloadButton(track)}${addToServerButton(track)}${likeButton(track)}</div>`,
    };
    const visible = cfg.order.filter((id) => !cfg.hidden.has(id));
    const row = visible.map((id) => cells[id] || "").join("");
    return `
      <div class="track${isCurrent ? " current" : ""}" data-action="play-track" data-id="${track.id}" data-index="${index}">
        ${row}
      </div>`;
  }

  function trackGridTemplate() {
    const cfg = trackColsConfig();
    const tpl = {
      "col-index": "34px",
      "col-cover": "42px",
      "col-title": "minmax(0,1.8fr)",
      "col-album": "minmax(120px,1fr)",
      "col-tags": "minmax(90px,140px)",
      "col-duration": "56px",
      "col-actions": "minmax(74px,132px)",
    };
    const cols = cfg.order.filter((id) => !cfg.hidden.has(id));
    return cols.map((id) => tpl[id] || "minmax(0,1fr)").join(" ");
  }

  function trackList(tracks, { head = true } = {}) {
    if (!tracks.length) {
      return `<div class="empty"><p>Здесь пока пусто.</p></div>`;
    }
    state.context = tracks;
    const cfg = trackColsConfig();
    const labels = {
      "col-index": "#",
      "col-cover": "",
      "col-title": "Трек",
      "col-album": "Альбом",
      "col-tags": "Темп",
      "col-duration": "Время",
      "col-actions": "",
    };
    const visible = cfg.order.filter((id) => !cfg.hidden.has(id));
    const grid = trackGridTemplate();
    const header = head
      ? `<div class="tracklist-head">${visible.map((id) => `<span class="h-${id}">${esc(labels[id] || "")}</span>`).join("")}</div>`
      : "";
    return `<div class="tracklist" style="--track-grid:${esc(grid)}">${header}${tracks.map((track, i) =>
      trackRow(track, i, state.current && state.current.id === track.id)).join("")}</div>`;
  }

  // Масти для «карточного» оформления подборок по настроению на главной.
  const MOOD_SUITS = ["♠", "♥", "♦", "♣"];
  const MOOD_NUMBERS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"];

  function moodCard(collection, index) {
    const suit = MOOD_SUITS[index % MOOD_SUITS.length];
    const red = suit === "♥" || suit === "♦";
    const rank = MOOD_NUMBERS[index % MOOD_NUMBERS.length];
    const covers = (collection.covers || []).filter(Boolean).slice(0, 4);
    const art = covers.length
      ? `<div class="mood-art${covers.length === 1 ? " single" : ""}">${covers.map((url) => `<img src="${esc(url)}" alt="" loading="lazy">`).join("")}</div>`
      : `<div class="mood-art empty"><span class="mood-pip big">${suit}</span></div>`;
    return `
      <div class="card mood-card${red ? " red" : ""}" style="--tilt:${(((index * 7) % 5) - 2) * 0.7}deg"
           data-action="collection" data-key="${esc(collection.key)}">
        <span class="mood-corner tl"><b>${rank}</b><i>${suit}</i></span>
        <span class="mood-corner br"><b>${rank}</b><i>${suit}</i></span>
        <span class="mood-pip bg">${suit}</span>
        ${art}
        <div class="mood-info">
          <div class="card-title">${esc(collection.title)}</div>
          <div class="card-sub">${esc(collection.description || "")}</div>
        </div>
        <button class="card-play" data-action="play-collection" data-key="${esc(collection.key)}" title="Слушать">
          ${ICON.play}
        </button>
      </div>`;
  }

  function collectionCard(collection, action = "collection") {
    return `
      <div class="card" data-action="${action}" data-key="${esc(collection.key)}">
        ${collage(collection.covers)}
        <div>
          <div class="card-title">${esc(collection.title)}</div>
          <div class="card-sub">${esc(collection.description || "")}</div>
        </div>
        <button class="card-play" data-action="play-collection" data-key="${esc(collection.key)}" title="Слушать">
          ${ICON.play}
        </button>
      </div>`;
  }

  function trackCard(track) {
    rememberTrack(track);
    return `
      <div class="card" data-action="play-single" data-id="${track.id}">
        <div class="collage single">${coverImg(track.cover_url, track.title)}</div>
        ${downloadButton(track, "card-download")}
        ${removeDownloadButton(track, "card-remove")}
        ${addToServerButton(track, "card-add-server")}
        <div>
          <div class="card-title">${esc(track.title)}</div>
          <div class="card-sub">${esc(track.artist || "")}</div>
        </div>
        <button class="card-play" data-action="play-single" data-id="${track.id}" title="Слушать">${ICON.play}</button>
      </div>`;
  }

  function artistCard(artist) {
    return `
      <div class="artist-card" data-action="artist" data-name="${esc(artist.name)}">
        <div class="avatar"${coverStyle(artist.cover_url)}>${artist.cover_url ? "" : esc((artist.name || "?").slice(0, 1))}</div>
        <div class="name">${esc(artist.name)}</div>
        <div class="count">${artist.count} ${plural(artist.count, "трек", "трека", "треков")}</div>
      </div>`;
  }

  function section(title, content, more) {
    return `
      <section class="section">
        <div class="section-head"><h2>${esc(title)}</h2>${more || ""}</div>
        ${content}
      </section>`;
  }

  function emptyLibrary(boot) {
    if (boot.offline) {
      return `
        <div class="empty">
          <h2>${isDesktopClient() ? "Пока нет скачанной музыки" : "На телефоне пока нет музыки"}</h2>
          <p>Офлайн-режим показывает только треки, скачанные ${isDesktopClient() ? "на этот компьютер" : "на телефон"}.</p>
          <p>Подключитесь к серверу и нажмите стрелку скачивания рядом с треком
             (или «Скачать всё» в коллекции).</p>
          <p style="margin-top:18px">
            <button class="btn primary" data-action="go-online">${ICON.wave} Вернуться онлайн</button>
          </p>
        </div>`;
    }
    return `
      <div class="empty">
        <h2>Фонотека пока пуста</h2>
        <p>MyMusic ищет музыку в папке:</p>
        <code>${esc(boot.library)}</code>
        <p>Скопируйте туда скачанные треки (mp3, flac, m4a, ogg, opus, wav) и нажмите кнопку —
           теги, обложки и аудиопризнаки подтянутся автоматически.</p>
        <p style="margin-top:18px">
          <button class="btn primary" data-action="scan">${ICON.wave} Сканировать фонотеку</button>
        </p>
        <p class="wave-note">Папку можно изменить переменной окружения <code>MYMUSIC_LIBRARY</code>.</p>
      </div>`;
  }

  /* ------------------------------------------------------------------ */
  /* загрузка данных                                                     */
  /* ------------------------------------------------------------------ */

  // Синхронизация лайков между офлайн и онлайн режимами (Android bridge).
  // 1) Если есть офлайн-лайки с dirty-флагом — отправляем их на сервер.
  // 2) Затем берём лайки с сервера и применяем к локальным скачанным трекам.
  // Синхронизация лайков между офлайн и онлайн режимами (Android bridge).
  // 1) Если есть офлайн-лайки с dirty-флагом — отправляем их на сервер.
  // 2) Затем берём лайки с сервера и применяем к локальным скачанным трекам.
  // Также, если сервер пустой по лайкам, но локально есть лайки (старые данные),
  // пушим локальные лайки на сервер (one-way merge).
  async function syncLikesWithServer() {
    if (state.offline || !bridgeMethod("getLikedDirty")) return;
    try {
      const dirtyRaw = bridgeCall("getLikedDirty");
      const dirty = JSON.parse(dirtyRaw || "[]");
      if (Array.isArray(dirty) && dirty.length) {
        const sent = [];
        for (let i = 0; i < dirty.length; i += 1) {
          const item = dirty[i] || {};
          const id = Number(item.id);
          if (!id) continue;
          try {
            await api("/api/like", { method: "POST", body: { id, liked: !!item.liked } });
            sent.push(id);
          } catch (error) { /* попробуем в следующий раз */ }
        }
        if (sent.length && bridgeMethod("clearLikedDirty")) {
          androidBridge.clearLikedDirty(JSON.stringify(sent));
        }
      }
    } catch (error) { /* ignore */ }

    try {
      const likedData = await api("/api/tracks?liked=1");
      let ids = (likedData.tracks || []).map((t) => Number(t.id)).filter(Boolean);

      // Мягкий merge: если на сервере нет лайков, но в офлайн-хранилище есть,
      // отправляем локальные на сервер (полезно при первом включении синка).
      if (!ids.length && bridgeMethod("getOfflineLikedIds")) {
        let localIds = [];
        try { localIds = JSON.parse(bridgeCall("getOfflineLikedIds") || "[]"); } catch (e) { localIds = []; }
        if (Array.isArray(localIds) && localIds.length) {
          for (let i = 0; i < localIds.length; i += 1) {
            const id = Number(localIds[i]);
            if (!id) continue;
            try { await api("/api/like", { method: "POST", body: { id, liked: true } }); } catch (e) { /* ignore */ }
          }
          const again = await api("/api/tracks?liked=1");
          ids = (again.tracks || []).map((t) => Number(t.id)).filter(Boolean);
        }
      }

      // Обновляем состояние онлайн-сессии лайками с сервера.
      state.liked = new Set(ids);
      if (state.boot) {
        state.boot.liked_ids = ids;
        state.boot.liked_count = ids.length;
      }
      if (bridgeMethod("applyServerLikedIds")) {
        androidBridge.applyServerLikedIds(JSON.stringify(ids));
      }
      syncLikeButtons();
      if (state.view === "liked") renderView();
    } catch (error) { /* нет сети/авторизации — оставим как есть */ }
  }

  async function ensureBoot(force = false) {
    if (!state.boot || force) {
      state.boot = await api("/api/bootstrap");
      state.offline = !!state.boot.offline;
      state.user = state.boot.user || null;
      state.liked = new Set(state.boot.liked_ids || []);
      $("#lib-path").textContent = state.boot.library;
      renderUser();
      const offlineBadge = $("#offline-badge");
      if (offlineBadge) offlineBadge.classList.toggle("hidden", !state.offline);
      $("#rescan-btn").classList.toggle("hidden", state.offline);
      renderSide();
      syncLikeButtons();
      applyDownloadButtons();
      updateOfflineSwitch();
      handleScanState(state.boot.scan);
      // Сначала синхронизируем лайки (офлайн <-> сервер), потом автоскачивание.
      syncLikesWithServer().catch(() => { }).finally(() => {
        autoSyncNewTracks().catch(() => { });
      });
    }
    return state.boot;
  }

  function renderSide() {
    if (!state.boot) return;
    const items = [...(state.boot.collections || []), ...(state.boot.genres || [])];
    $("#side-collections").innerHTML = items.map((c) => `
      <button class="side-item${state.view === "collection" && state.params.key === c.key ? " active" : ""}"
              data-action="collection" data-key="${esc(c.key)}">
        <span class="side-dot"></span><span>${esc(c.title)}</span>
      </button>`).join("");
  }

  function setActiveNav() {
    $$(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === state.view);
    });
  }

  function navigate(view, params = {}) {
    state.view = view;
    state.params = params;
    state.query = "";
    searchInput.value = "";
    updateHash(view, params);
    setActiveNav();
    renderSide();
    renderView();
  }

  function updateHash(view, params) {
    let hash = "";
    if (view === "wave" || view === "liked" || view === "library") hash = `#${view}`;
    else if (view === "collection" && params.key) hash = `#collection/${encodeURIComponent(params.key)}`;
    else if (view === "artist" && params.name) hash = `#artist/${encodeURIComponent(params.name)}`;
    const url = hash || (location.pathname + location.search);
    try { history.replaceState(null, "", url); } catch (error) { /* file:// */ }
  }

  function readHash() {
    const hash = decodeURIComponent(location.hash.replace(/^#/, ""));
    if (!hash) return null;
    if (hash === "wave" || hash === "liked" || hash === "library") {
      return { view: hash, params: {} };
    }
    if (hash.startsWith("collection/")) {
      return { view: "collection", params: { key: hash.slice("collection/".length) } };
    }
    if (hash.startsWith("artist/")) {
      return { view: "artist", params: { name: hash.slice("artist/".length) } };
    }
    return null;
  }

  async function renderView() {
    const token = ++state.viewToken;
    setActiveNav();
    const builder = VIEWS[state.view] || VIEWS.home;
    try {
      const html = await builder();
      if (token !== state.viewToken) return;
      viewEl.innerHTML = html;
      viewEl.scrollTop = 0;
      updateCurrentHighlight();
    } catch (error) {
      if (token !== state.viewToken) return;
      if (error.authRequired) {
        viewEl.innerHTML = "";
        return;
      }
      const canOffline = !state.offline && bridgeMethod("openOffline")
        && bridgeCall("hasDownloads");
      viewEl.innerHTML = `<div class="empty"><h2>Не получилось</h2><p>${esc(error.message)}</p>
        <p><button class="btn ghost" data-action="reload">Попробовать снова</button></p>
        ${canOffline ? `<p style="margin-top:14px"><button class="btn primary"
          data-action="go-offline">${ICON.download} Слушать скачанное</button></p>` : ""}</div>`;
    }
  }

  /* ------------------------------------------------------------------ */
  /* экраны                                                              */
  /* ------------------------------------------------------------------ */

  const VIEWS = {
    async home() {
      const boot = await ensureBoot();
      if (!boot.tracks_count) return emptyLibrary(boot);

      const heroCovers = (boot.recent || []).map((t) => t.cover_url).filter(Boolean);
      let heroArt = "";
      if (heroCovers.length === 1) {
        heroArt = `<div class="hero-art single"><div class="mini-cover"${coverStyle(heroCovers[0])}></div></div>`;
      } else if (heroCovers.length > 1) {
        const four = heroCovers.slice(0, 4);
        while (four.length < 4) four.push(heroCovers[four.length % heroCovers.length]);
        heroArt = `<div class="hero-art">${four.map((url) => `<div class="mini-cover"${coverStyle(url)}></div>`).join("")}</div>`;
      }

      const wavePlaying = state.waveMode && state.current;
      const waveButton = wavePlaying
        ? `<button class="btn primary" id="home-wave-btn" data-action="toggle-play">${audio.paused ? ICON.play + " Продолжить" : ICON.pause + " Пауза"}</button>`
        : `<button class="btn primary" id="home-wave-btn" data-action="play-wave">${ICON.play} Включить волну</button>`;

      const hero = `
        <section class="hero">
          <div class="hero-text">
            <div class="hero-kicker">${ICON.wave} персональный поток</div>
            <h1>Волна</h1>
            <p>Бесконечная очередь из вашей фонотеки: темп, энергия и тембр подбирают треки,
               которые звучат рядом. Чем больше лайков — тем точнее.</p>
            <div class="hero-actions">
              ${waveButton}
              <button class="btn ghost" data-action="view-wave">Настроить</button>
              ${bridgeMethod("downloadTrack") && !state.offline
          ? `<button class="btn ghost" data-action="download-library">${ICON.download} Скачать всё</button>` : ""}
            </div>
          </div>
          ${heroArt}
        </section>`;

      const collections = boot.collections.length
        ? section("Подборки по настроению",
          `<div class="grid mood-grid">${boot.collections.map((c, i) => moodCard(c, i)).join("")}</div>`)
        : "";

      const genres = (boot.genres || []).length
        ? section("Жанры",
          `<div class="grid">${boot.genres.map((c) => collectionCard(c)).join("")}</div>`)
        : "";

      const recent = (boot.recent || []).length
        ? section("Недавно добавленные",
          `<div class="row-scroll">${boot.recent.map(trackCard).join("")}</div>`,
          `<button class="more" data-action="library">Вся коллекция →</button>`)
        : "";

      const artists = (boot.artists || []).length
        ? section("Исполнители",
          `<div class="row-scroll">${boot.artists.map(artistCard).join("")}</div>`)
        : "";

      const continuation = (boot.continuation || []).length
        ? section("Продолжить слушать",
          `<div class="row-scroll">${boot.continuation.map(trackCard).join("")}</div>`)
        : "";

      const stats = `<p class="coll-meta">${boot.tracks_count} ${plural(boot.tracks_count, "трек", "трека", "треков")}
        · проанализировано ${boot.analyzed_count} · любимых ${boot.liked_ids.length}
        ${boot.liked_count ? ` (${fmtTotalDuration(boot.liked_seconds || 0)})` : ""}</p>`;

      return hero + stats + collections + genres + recent + artists + continuation;
    },

    async collection() {
      const key = state.params.key;
      const data = await api(`/api/collection/${encodeURIComponent(key)}`);
      const c = data.collection;
      const kind = key.startsWith("genre:") ? "Жанр" : key.startsWith("offline:") ? "Офлайн" : "Подборка";
      return `
        <div class="coll-head">
          <div class="coll-art">${collage(c.covers)}</div>
          <div class="coll-info">
            <div class="coll-kind">${kind}</div>
            <h1>${esc(c.title)}</h1>
            <p>${esc(c.description || "")}</p>
            <div class="hero-actions">
              <button class="btn primary" data-action="play-context">${ICON.play} Слушать</button>
              <button class="btn ghost" data-action="shuffle-context">${ICON.shuffle} Перемешать</button>
              ${bridgeMethod("downloadTrack") && !state.offline
          ? `<button class="btn ghost" data-action="download-context">${ICON.download} Скачать всё</button>` : ""}
            </div>
            <div class="coll-meta">${c.tracks_count || c.track_ids.length} ${plural(c.track_ids.length, "трек", "трека", "треков")}</div>
          </div>
        </div>
        ${trackList(data.tracks)}`;
    },

    async liked() {
      const data = await api("/api/tracks?liked=1");
      if (!data.tracks.length) {
        return `<div class="page-head"><h1>Любимое</h1><p>Треки, которые вам нравятся. Они же — основа «Волны».</p></div>
          <div class="empty"><h2>Пока пусто</h2><p>Нажмите на сердечко рядом с треком — он появится здесь.</p></div>`;
      }
      const totalSeconds = data.tracks.reduce(
        (sum, track) => sum + (Number(track.duration) || 0), 0);
      return `
        <div class="page-head"><h1>Любимое</h1><p>${data.tracks.length} ${plural(data.tracks.length, "трек", "трека", "треков")} · ${fmtTotalDuration(totalSeconds)} · основа для «Волны»</p></div>
        <div class="hero-actions" style="margin-bottom:18px">
          <button class="btn ghost" data-action="play-context">${ICON.play} Слушать всё</button>
          <button class="btn ghost" data-action="shuffle-context">${ICON.shuffle} Перемешать</button>
          ${bridgeMethod("downloadTrack") && !state.offline
          ? `<button class="btn ghost" data-action="download-context">${ICON.download} Скачать всё</button>` : ""}
        </div>
        ${trackList(data.tracks)}`;
    },

    async library() {
      const data = await api("/api/tracks");
      return `
        <div class="page-head"><h1>Коллекция</h1>
          <p>${data.tracks.length} ${plural(data.tracks.length, "трек", "трека", "треков")} в фонотеке</p></div>
        <div class="hero-actions" style="margin-bottom:18px">
          <button class="btn ghost" data-action="play-context">${ICON.play} Слушать всё</button>
          <button class="btn ghost" data-action="shuffle-context">${ICON.shuffle} Перемешать</button>
          ${bridgeMethod("downloadTrack") && !state.offline
          ? `<button class="btn ghost" data-action="download-context">${ICON.download} Скачать всё</button>` : ""}
          ${state.offline ? "" : `<button class="btn ghost" data-action="scan">Сканировать</button>`}
        </div>
        ${trackList(data.tracks)}`;
    },

    async artist() {
      const name = state.params.name || "";
      const data = await api(`/api/tracks?artist=${encodeURIComponent(name)}`);
      return `
        <div class="coll-head">
          <div class="coll-art">${collage([(data.tracks.find((t) => t.cover_url) || {}).cover_url])}</div>
          <div class="coll-info">
            <div class="coll-kind">Исполнитель</div>
            <h1>${esc(name)}</h1>
            <p>${data.tracks.length} ${plural(data.tracks.length, "трек", "трека", "треков")} в фонотеке</p>
            <div class="hero-actions">
              <button class="btn primary" data-action="play-context">${ICON.play} Слушать</button>
              <button class="btn ghost" data-action="shuffle-context">${ICON.shuffle} Перемешать</button>
              ${bridgeMethod("downloadTrack") && !state.offline
          ? `<button class="btn ghost" data-action="download-context">${ICON.download} Скачать всё</button>` : ""}
            </div>
          </div>
        </div>
        ${trackList(data.tracks)}`;
    },

    async search() {
      const q = state.params.q || "";
      const data = await api(`/api/tracks?q=${encodeURIComponent(q)}`);
      if (!data.tracks.length) {
        return `<div class="page-head"><h1>Поиск</h1><p>Ничего не найдено по запросу «${esc(q)}»</p></div>`;
      }
      return `
        <div class="page-head"><h1>Поиск</h1>
          <p>${data.tracks.length} ${plural(data.tracks.length, "результат", "результата", "результатов")} по запросу «${esc(q)}»</p></div>
        ${trackList(data.tracks)}`;
    },

    async wave() {
      const boot = await ensureBoot();
      if (!boot.tracks_count) return emptyLibrary(boot);

      const current = state.current;
      const playingNow = state.waveMode && current;
      const art = playingNow && current.cover_url
        ? `<div class="wave-art"${coverStyle(current.cover_url)}></div>`
        : `<div class="wave-art"><div class="wave-glyph">〜</div></div>`;

      const nowLine = playingNow
        ? `<div class="wave-now"><b>${esc(current.title)}</b> <span>— ${esc(current.artist || "неизвестный исполнитель")}</span></div>`
        : `<div class="wave-now"><span>Волна ещё не запущена. Лайки и история прослушиваний помогут подобрать первые треки.</span></div>`;

      const a = state.appearance || defaultAppearance();
      const waveCount = Math.max(5, Math.min(50, Number(a.waveNextCount) || 15));
      let upNext = state.waveMode
        ? state.queue.slice(state.queueIndex + 1, state.queueIndex + 1 + waveCount)
        : [];
      if (upNext.length && a.waveFilter && a.waveFilter !== "all") {
        if (a.waveFilter === "liked") upNext = upNext.filter((t) => liked(t.id));
        else if (a.waveFilter === "unheard") upNext = upNext.slice().sort((x, y) => (Number(x.play_count || 0) - Number(y.play_count || 0)));
        else if (a.waveFilter === "genre") {
          const g = String((current && current.genre) || "").split(",")[0].trim().toLowerCase();
          if (g) upNext = upNext.filter((t) => String(t.genre || "").toLowerCase().indexOf(g) !== -1);
        }
      }

      const buttons = playingNow
        ? `<button class="btn primary" data-action="toggle-play">${audio.paused ? ICON.play + " Продолжить" : ICON.pause + " Пауза"}</button>
           <button class="btn ghost" data-action="refresh-wave">${ICON.wave} Другая волна</button>`
        : `<button class="btn primary" data-action="play-wave">${ICON.play} Включить волну</button>`;

      const list = (a.waveShowNext !== false && upNext.length)
        ? section("Дальше в волне", trackList(upNext, { head: false }))
        : "";

      const recentSeed = (boot.continuation || []).slice(0, 6);
      const seedBlock = !playingNow && recentSeed.length
        ? section("Начать с любимого", `<div class="row-scroll">${recentSeed.map(trackCard).join("")}</div>`)
        : "";

      return `
        <section class="wave-hero">
          ${art}
          <div class="wave-info">
            <div class="hero-kicker">${ICON.wave} бесконечный поток</div>
            <h1>Волна</h1>
            <p class="wave-sub">Похожие по звучанию треки из вашей фонотеки — без интернета и рекомендаций извне.</p>
            ${nowLine}
            <div class="wave-actions">${buttons}</div>
            <div class="wave-note">Волна смешивает три сигнала: ваши лайки, недавнюю историю и аудиопризнаки
              (темп, энергия, тональность, тембр). Поставьте лайк или пропустите трек — следующие подстроятся.</div>
          </div>
        </section>
        ${list}
        ${seedBlock}`;
    },
  };

  /* ------------------------------------------------------------------ */
  /* воспроизведение                                                     */
  /* ------------------------------------------------------------------ */

  function setNowPlaying(track) {
    rememberTrack(track);
    $("#np-cover").innerHTML = coverImg(track.cover_url, track.title);
    $("#np-title").textContent = track.title;
    $("#np-title").title = track.title;
    $("#np-artist").textContent = track.artist || "Неизвестный исполнитель";
    $("#np-like").disabled = false;
    const dl = $("#npo-download");
    if (dl && bridgeMethod("downloadTrack")) {
      dl.disabled = false;
      dl.dataset.id = String(track.id);
      dl.dataset.action = "download";
    }
    $("#btn-seed-wave").disabled = false;
    syncLikeButtons();
    applyDownloadButtons();
    updateMediaSession(track);
    document.title = `${track.title} — ${track.artist || "MyMusic"}`;
    reportAndroid(true);
  }

  function updateMediaSession(track) {
    if (!("mediaSession" in navigator) || typeof MediaMetadata === "undefined") return;
    navigator.mediaSession.metadata = new MediaMetadata({
      title: track.title,
      artist: track.artist || "",
      album: track.album || "",
      artwork: track.cover_url ? [{ src: track.cover_url, sizes: "512x512", type: "image/jpeg" }] : [],
    });
  }

  let androidReportAt = 0;

  // Сообщает Android-приложению, что играет: из этого строится уведомление
  // с обложкой и кнопками на экране блокировки.
  function reportAndroid(force = false) {
    if (!androidBridge) return;
    const now = Date.now();
    if (!force && now - androidReportAt < 1500) return;
    androidReportAt = now;
    const track = state.current;
    let cover = "";
    if (track && track.cover_url) {
      try { cover = new URL(track.cover_url, location.href).href; } catch (error) { cover = ""; }
    }
    const duration = Number.isFinite(audio.duration) ? audio.duration : ((track && track.duration) || 0);
    try {
      androidBridge.updatePlayback(
        !!track && !audio.paused,
        track ? track.title || "" : "",
        track ? track.artist || "" : "",
        cover,
        duration,
        Number.isFinite(audio.currentTime) ? audio.currentTime : 0,
        !!track,
        !!track && liked(track.id),
      );
    } catch (error) { /* мост недоступен — обычный браузер */ }
  }

  function playTrack(track, index = 0, { recordSkip = true } = {}) {
    if (!track) return;
    if (recordSkip && state.current && state.current.id !== track.id
      && state.playReported && audio.currentTime > 1 && audio.currentTime < 20) {
      api("/api/skip", { method: "POST", body: { id: state.current.id } }).catch(() => { });
    }

    state.current = track;
    state.queueIndex = index;
    state.playReported = false;
    audio.src = track.audio_url;
    audio.play().then(() => {
      state.playReported = true;
      api("/api/play", { method: "POST", body: { id: track.id, seconds: 0 } }).catch(() => { });
    }).catch((error) => {
      if (error && (error.name === "AbortError" || error.name === "NotAllowedError")) return;
      toast("Не удалось воспроизвести файл");
    });

    setNowPlaying(track);
    updatePlayButton();
    updateCurrentHighlight();
    if ($("#now-playing").classList.contains("open")) renderNowPlaying();
    if (state.view === "wave") renderView();
  }

  function playById(trackId, list) {
    const queue = (list && list.length ? list : state.context);
    const index = queue.findIndex((t) => t.id === trackId);
    if (index === -1) return;
    // Индекс трека всегда должен относиться к той же очереди, из которой он
    // выбран. Иначе next/prev берут соседа из старого списка (например, из
    // волны) и могут упереться в конец — переключение выглядит как зависшее.
    state.queue = queue;
    playTrack(queue[index], index);
  }

  // Восстанавливает соответствие current, queue и queueIndex. Плеер живёт
  // долго, а списки меняются при навигации, офлайне и догрузке волны.
  function syncQueue() {
    if (!state.current) return;
    if (state.queueIndex >= 0 && state.queueIndex < state.queue.length
      && state.queue[state.queueIndex]
      && state.queue[state.queueIndex].id === state.current.id) {
      return;
    }
    let index = state.queue.findIndex((t) => t.id === state.current.id);
    if (index !== -1) {
      state.queueIndex = index;
      return;
    }
    const inContext = state.context.findIndex((t) => t.id === state.current.id);
    if (inContext !== -1) {
      state.queue = state.context;
      state.queueIndex = inContext;
    } else {
      state.queue = [state.current];
      state.queueIndex = 0;
    }
    state.waveMode = false;
  }

  function togglePlay() {
    if (!state.current) {
      const first = state.context[0];
      if (first) {
        state.queue = state.context;
        playTrack(first, 0);
      } else toast("Выберите трек");
      return;
    }
    if (audio.paused) {
      audio.play().catch(() => { });
      if (!state.playReported) {
        state.playReported = true;
        api("/api/play", { method: "POST", body: { id: state.current.id, seconds: 0 } }).catch(() => { });
      }
    } else {
      audio.pause();
    }
  }

  async function fetchWaveMore(limit = 15) {
    const exclude = state.queue.slice(-50).map((t) => t.id);
    const seed = state.waveSeed ? `&seed=${state.waveSeed}` : "";
    const data = await api(`/api/wave?limit=${limit}&exclude=${exclude.join(",")}${seed}`);
    let fresh = (data.tracks || []).filter((t) => !state.queue.some((q) => q.id === t.id));
    const a = state.appearance || defaultAppearance();
    if (a.waveFilter === "liked") fresh = fresh.filter((t) => liked(t.id));
    if (a.waveFilter === "genre") {
      const g = String((state.current && state.current.genre) || "").split(",")[0].trim().toLowerCase();
      if (g) fresh = fresh.filter((t) => String(t.genre || "").toLowerCase().indexOf(g) !== -1);
    }
    state.queue.push(...fresh);
    return fresh.length;
  }

  async function nextTrack(manual = true) {
    if (!state.queue.length) return;
    syncQueue();

    if (!manual && state.repeat === "one") {
      audio.currentTime = 0;
      audio.play().catch(() => { });
      return;
    }

    let next = state.queueIndex + 1;
    if (state.shuffle && state.queue.length > 1) {
      do {
        next = Math.floor(Math.random() * state.queue.length);
      } while (next === state.queueIndex);
    }

    if (next >= state.queue.length || next < 0 || !state.queue[next]) {
      if (state.waveMode) {
        if (state.waveExhausted) {
          // Новых треков больше нет (например, офлайн-библиотека вся уже
          // в очереди) — продолжаем с начала вместо паузы на последнем.
          next = state.queue.length > 1 ? 0 : -1;
        } else {
          let added = 0;
          let failed = false;
          try {
            added = await fetchWaveMore();
          } catch (error) {
            // Сервер или сеть пропали: волна не должна останавливаться
            // на последнем треке из-за одного неудачного запроса.
            failed = true;
          }
          if (added > 0) {
            state.waveExhausted = false;
            next = state.queueIndex + 1;
          } else {
            state.waveExhausted = true;
            next = state.queue.length > 1 ? 0 : -1;
            toast(failed
              ? "Нет связи с сервером — повторяем очередь"
              : "Волна закончилась — повторяем очередь");
          }
        }
      } else if (state.repeat === "all") {
        next = 0;
      } else {
        audio.pause();
        audio.currentTime = 0;
        updatePlayButton();
        return;
      }
    }

    if (next < 0 || !state.queue[next]) {
      toast("Волна закончилась — включите другую");
      audio.pause();
      audio.currentTime = 0;
      updatePlayButton();
      return;
    }
    playTrack(state.queue[next], next, { recordSkip: false });
  }

  function prevTrack() {
    if (!state.queue.length) return;
    syncQueue();
    if (audio.currentTime > 3) {
      audio.currentTime = 0;
      return;
    }
    let prev = state.queueIndex - 1;
    if (prev < 0) prev = state.repeat === "all" ? state.queue.length - 1 : 0;
    playTrack(state.queue[prev], prev, { recordSkip: false });
  }

  async function startWave(seed = null) {
    try {
      const seedParam = seed ? `&seed=${seed}` : "";
      const data = await api(`/api/wave?limit=25${seedParam}`);
      if (!data.tracks.length) {
        toast("Добавьте музыку в фонотеку");
        return;
      }
      state.waveMode = true;
      state.waveSeed = seed || data.seed || null;
      state.waveExhausted = false;
      state.queue = data.tracks;
      playTrack(data.tracks[0], 0);
      if (state.view !== "wave") navigate("wave");
      else renderView();
      toast("Волна запущена");
    } catch (error) {
      toast(error.message);
    }
  }

  function updatePlayButton() {
    const playing = state.current && !audio.paused;
    $$("[data-play-icon='play']").forEach((el) => el.classList.toggle("hidden", !!playing));
    $$("[data-play-icon='pause']").forEach((el) => el.classList.toggle("hidden", !playing));
    $("#btn-play").title = playing ? "Пауза" : "Играть";
    $$("[data-play-toggle]").forEach((el) => { el.title = playing ? "Пауза" : "Играть"; });

    // Кнопка на главной меняется вместе с плеером: волна играет — «Пауза»,
    // пауза — «Продолжить», иначе — «Включить волну».
    const homeWave = $("#home-wave-btn");
    if (homeWave) {
      if (state.waveMode && state.current) {
        homeWave.dataset.action = "toggle-play";
        homeWave.innerHTML = audio.paused
          ? `${ICON.play} Продолжить` : `${ICON.pause} Пауза`;
      } else {
        homeWave.dataset.action = "play-wave";
        homeWave.innerHTML = `${ICON.play} Включить волну`;
      }
    }

    // Кнопка внутри экрана «Волна» обновляется точечно, без полной
    // перерисовки страницы на каждый play/pause.
    const waveToggle = $(".wave-actions [data-action='toggle-play']");
    if (waveToggle) {
      waveToggle.innerHTML = audio.paused
        ? `${ICON.play} Продолжить` : `${ICON.pause} Пауза`;
    }

    updateCurrentHighlight();
    syncEq();
  }

  function syncModes() {
    $$("#btn-shuffle, [data-player='shuffle']").forEach((btn) => {
      btn.classList.toggle("active", state.shuffle);
      btn.title = state.shuffle ? "Перемешивание включено" : "Перемешать";
    });
    $$("#btn-repeat, [data-player='repeat']").forEach((btn) => {
      btn.classList.toggle("active", state.repeat !== "off");
      btn.title = state.repeat === "all" ? "Повтор всех"
        : state.repeat === "one" ? "Повтор одного" : "Повтор выключен";
      btn.dataset.mode = state.repeat;
    });
  }

  function toggleShuffle() {
    state.shuffle = !state.shuffle;
    syncModes();
    toast(state.shuffle ? "Перемешивание включено" : "Перемешивание выключено");
  }

  function cycleRepeat() {
    state.repeat = state.repeat === "off" ? "all" : state.repeat === "all" ? "one" : "off";
    syncModes();
    toast(state.repeat === "all" ? "Повтор всей очереди"
      : state.repeat === "one" ? "Повтор одного трека" : "Повтор выключен");
  }

  function syncEq() {
    $$(".eq").forEach((el) => el.classList.toggle("paused", audio.paused));
  }

  function updateProgress() {
    const duration = Number.isFinite(audio.duration) ? audio.duration : ((state.current && state.current.duration) || 0);
    const current = audio.currentTime || 0;
    const ratio = duration > 0 ? Math.min(current / duration, 1) : 0;
    const bufferRatio = duration && audio.buffered.length
      ? Math.min(audio.buffered.end(audio.buffered.length - 1) / duration, 1)
      : 0;

    $$("[data-progress]").forEach((el) => {
      const fill = el.querySelector(".progress-fill");
      const buffer = el.querySelector(".progress-buffer");
      if (fill) fill.style.width = `${ratio * 100}%`;
      if (buffer) buffer.style.width = `${bufferRatio * 100}%`;
    });
    $$("[data-time='cur']").forEach((el) => { el.textContent = fmtTime(current); });
    $$("[data-time='dur']").forEach((el) => { el.textContent = fmtTime(duration); });
    syncEq();
  }

  function seekBy(delta) {
    if (!state.current) return;
    const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
    if (!duration) return;
    audio.currentTime = Math.min(Math.max(audio.currentTime + delta, 0), duration);
    updateProgress();
  }

  function updateCurrentHighlight() {
    $$(".track").forEach((row) => {
      const isCurrent = state.current && Number(row.dataset.id) === state.current.id;
      row.classList.toggle("current", !!isCurrent);
      const num = row.querySelector(".track-num");
      if (num) {
        const index = Number(row.dataset.index) || 0;
        num.innerHTML = eqOrNum({ id: Number(row.dataset.id) }, index, !!isCurrent);
      }
    });

    // Карточки на главной: у текущего трека кнопка показывает паузу,
    // когда музыка играет, и возвращается к «играть» на паузе.
    $$(".card[data-action='play-single']").forEach((card) => {
      const isCurrent = state.current && Number(card.dataset.id) === state.current.id;
      card.classList.toggle("current", !!isCurrent);
      const button = card.querySelector(".card-play");
      if (!button) return;
      const playing = !!isCurrent && !audio.paused;
      button.innerHTML = playing ? ICON.pause : ICON.play;
      button.title = playing ? "Пауза" : "Слушать";
      button.dataset.action = "play-single";
      button.dataset.id = card.dataset.id;
    });

    const np = $("#np-like");
    if (state.current) {
      np.disabled = false;
      np.classList.toggle("liked", liked(state.current.id));
      $("#np-title").textContent = state.current.title;
      $("#np-artist").textContent = state.current.artist || "Неизвестный исполнитель";
      $("#np-cover").innerHTML = coverImg(state.current.cover_url, state.current.title);
    }
  }

  function syncLikeButtons() {
    $$("[data-action='like']").forEach((btn) => {
      const id = Number(btn.dataset.id);
      btn.classList.toggle("liked", liked(id));
      btn.title = liked(id) ? "Убрать из любимого" : "Нравится";
    });
    if (state.current) $("#np-like").classList.toggle("liked", liked(state.current.id));
  }

  async function toggleLike(trackId) {
    const id = Number(trackId);
    const isLiked = !liked(id);
    if (isLiked) state.liked.add(id); else state.liked.delete(id);
    syncLikeButtons();
    reportAndroid(true);            // сердце в уведомлении следует состоянию
    if (state.boot) {
      state.boot.liked_ids = Array.from(state.liked);
      state.boot.liked_count = state.liked.size;
    }
    try {
      await api("/api/like", { method: "POST", body: { id, liked: isLiked } });
      // Зеркалим в локальное офлайн-хранилище (чтобы офлайн-режим видел то же).
      if (!state.offline && bridgeMethod("setOfflineLiked")) {
        try { androidBridge.setOfflineLiked(id, isLiked); } catch (e) { /* ignore */ }
      }
      toast(isLiked ? "Добавлено в любимое" : "Убрано из любимого");
      if (state.view === "liked") renderView();
    } catch (error) {
      // В офлайн-режиме локальный сервер уже сохранил лайк (пометил dirty).
      if (state.offline) {
        toast(isLiked ? "Добавлено в любимое (синхронизируется при подключении)" : "Убрано из любимого");
        if (state.view === "liked") renderView();
        return;
      }
      if (isLiked) state.liked.delete(id); else state.liked.add(id);
      syncLikeButtons();
      reportAndroid(true);
      toast(error.message);
    }
  }

  /* ------------------------------------------------------------------ */
  /* полноэкранный плеер                                                 */
  /* ------------------------------------------------------------------ */

  function openNowPlaying() {
    if (!state.current) {
      toast("Сначала выберите трек");
      return;
    }
    renderNowPlaying();
    $("#now-playing").classList.add("open");
    $("#now-playing").setAttribute("aria-hidden", "false");
  }

  function closeNowPlaying() {
    $("#now-playing").classList.remove("open");
    $("#now-playing").setAttribute("aria-hidden", "true");
  }

  function renderNowPlaying() {
    const track = state.current;
    if (!track) return;

    $("#npo-backdrop").style.backgroundImage = track.cover_url ? `url("${track.cover_url}")` : "none";
    $("#npo-art").innerHTML = coverImg(track.cover_url, track.title);
    $("#npo-title").textContent = track.title;
    $("#npo-title").title = track.title;
    $("#npo-artist").textContent = track.artist || "Неизвестный исполнитель";
    $("#npo-meta").textContent = [track.album, track.year].filter(Boolean).join(" · ");

    const tags = [];
    if (track.bpm) tags.push(`<span class="tag accent">${Math.round(track.bpm)} BPM</span>`);
    if (track.key) tags.push(`<span class="tag">${esc(track.key)}</span>`);
    if (track.genre) tags.push(`<span class="tag">${esc(String(track.genre).split(",")[0])}</span>`);
    if (track.duration) tags.push(`<span class="tag">${fmtTime(track.duration)}</span>`);
    $("#npo-tags").innerHTML = tags.join("");

    $("#npo-source").textContent = state.waveMode ? "Волна · сейчас играет" : "Сейчас играет";

    const likeBtn = $("#npo-like");
    likeBtn.disabled = false;
    likeBtn.dataset.action = "like";
    likeBtn.dataset.id = String(track.id);
    likeBtn.classList.toggle("liked", liked(track.id));
    likeBtn.title = liked(track.id) ? "Убрать из любимого" : "Нравится";
    const dlBtn = $("#npo-download");
    if (dlBtn && bridgeMethod("downloadTrack")) {
      dlBtn.disabled = false;
      dlBtn.dataset.action = "download";
      dlBtn.dataset.id = String(track.id);
    }
    $("#npo-wave-btn").disabled = false;
    applyDownloadButtons();

    renderNowQueue();
    syncModes();
    updatePlayButton();
    updateProgress();
  }

  function renderNowQueue() {
    const el = $("#npo-queue");
    if (!state.queue.length) {
      el.innerHTML = `<h2>Очередь</h2><div class="npo-queue-empty">Очередь пуста — включите волну или любой трек.</div>`;
      return;
    }
    const start = Math.max(0, state.queueIndex);
    const rows = state.queue.slice(start, start + 26).map((track, offset) => {
      const index = start + offset;
      const isCurrent = index === state.queueIndex;
      return `
        <div class="npo-track${isCurrent ? " current" : ""}" data-queue-index="${index}">
          <div class="npo-track-cover">${coverImg(track.cover_url, track.title)}</div>
          <div>
            <div class="npo-track-title">${esc(track.title)}</div>
            <div class="npo-track-artist">${esc(track.artist || "Неизвестный исполнитель")}</div>
          </div>
          <div class="npo-track-dur">${fmtTime(track.duration)}</div>
          <div>${isCurrent ? '<div class="eq"><i></i><i></i><i></i></div>' : ""}</div>
        </div>`;
    }).join("");
    el.innerHTML = `<h2>${state.waveMode ? "Дальше в волне" : "Очередь"}</h2>${rows}`;
  }

  /* ------------------------------------------------------------------ */
  /* свайпы влево/вправо: следующий и предыдущий трек                    */
  /* ------------------------------------------------------------------ */

  // После свайпа браузер не должен досылать click по обложке или кнопке.
  let swipeGuardUntil = 0;
  document.addEventListener("click", (event) => {
    if (Date.now() < swipeGuardUntil) {
      event.preventDefault();
      event.stopPropagation();
    }
  }, true);

  function queueNeighbour(direction) {
    return state.queue[state.queueIndex + direction] || null;
  }

  function canSwitch(direction) {
    if (!state.current) return false;
    if (direction < 0) return true;            // назад всегда: в начале трек начнётся заново
    if (state.shuffle) return state.queue.length > 1;
    if (state.queueIndex + 1 < state.queue.length) return true;
    if (state.waveMode) return true;           // волна догрузит продолжение
    return state.repeat === "all" && state.queue.length > 1;
  }

  function switchTrack(direction) {
    if (direction < 0) {
      prevTrack();
      return Promise.resolve();
    }
    return nextTrack(true);
  }

  /* Тянем карточку за пальцем; при достаточном смещении меняем трек.
     Работает и мышью, и тачем, и горизонтальным свайпом тачпада (wheel). */
  function attachSwipe(surface, options) {
    const { shift, onChange, canChange, hint } = options;
    const threshold = options.threshold || 0.2;
    const minDistance = options.minDistance || 64;

    let pointerId = null;
    let startX = 0;
    let startY = 0;
    let dx = 0;
    let startedAt = 0;
    let axis = null;
    let moved = false;

    const widthOf = () => surface.getBoundingClientRect().width || window.innerWidth;
    const limit = () => Math.max(minDistance, widthOf() * threshold);

    function settleBack() {
      shift.classList.add("settling");
      shift.style.transform = "";
      shift.style.opacity = "";
      setTimeout(() => shift.classList.remove("settling"), 340);
    }

    function perform(direction) {
      const width = widthOf();
      shift.classList.remove("settling");
      shift.classList.add("instant");
      shift.style.transform = `translateX(${direction * -width * 0.55}px)`;
      shift.style.opacity = "0";
      void shift.offsetWidth;
      shift.classList.remove("instant");
      shift.classList.add("settling");
      setTimeout(() => {
        Promise.resolve(onChange(direction)).then(() => {
          shift.classList.remove("settling");
          shift.classList.add("instant");
          shift.style.transform = `translateX(${direction * width * 0.28}px)`;
          shift.style.opacity = "0";
          void shift.offsetWidth;
          shift.classList.remove("instant");
          shift.classList.add("settling");
          shift.style.transform = "";
          shift.style.opacity = "";
          setTimeout(() => {
            shift.classList.remove("settling");
            hint(0, false);
          }, 340);
        });
      }, 160);
    }

    function ignored(target) {
      // Полосу перемотки и громкость не перехватываем: там свой drag.
      return !!(target && target.closest
        && target.closest("button, a, input, textarea, select, [data-progress], [data-no-swipe]"));
    }

    function finish(event) {
      if (pointerId === null || (event && event.pointerId !== pointerId)) return;
      try { surface.releasePointerCapture(pointerId); } catch (error) { /* ignore */ }
      const distance = Math.abs(dx);
      const elapsed = Math.max(1, performance.now() - startedAt);
      const speed = distance / elapsed;
      const direction = dx < 0 ? 1 : -1;
      const cancelled = !!event && event.type === "pointercancel";
      const armed = !cancelled
        && (distance >= limit() || (speed > 0.6 && distance > 26));
      pointerId = null;
      axis = null;
      if (moved) {
        swipeGuardUntil = Date.now() + 450;
        moved = false;
      }
      if (armed && canChange(direction)) {
        perform(direction);
      } else {
        settleBack();
        hint(0, false);
      }
      dx = 0;
    }

    surface.addEventListener("pointerdown", (event) => {
      if (pointerId !== null) return;
      if (event.pointerType === "mouse" && event.button !== 0) return;
      if (ignored(event.target)) return;
      pointerId = event.pointerId;
      startX = event.clientX;
      startY = event.clientY;
      startedAt = performance.now();
      dx = 0;
      axis = null;
      moved = false;
    });

    surface.addEventListener("pointermove", (event) => {
      if (event.pointerId !== pointerId) return;
      const moveX = event.clientX - startX;
      const moveY = event.clientY - startY;
      if (axis === null) {
        if (Math.abs(moveX) < 8 && Math.abs(moveY) < 8) return;
        axis = Math.abs(moveX) > Math.abs(moveY) * 1.2 ? "x" : "y";
        if (axis === "y") {
          pointerId = null;   // вертикальный жест оставляем странице
          return;
        }
        try { surface.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
        shift.classList.remove("settling");
      }
      if (axis !== "x") return;
      dx = moveX;
      moved = Math.abs(dx) > 4;
      const direction = dx < 0 ? 1 : -1;
      const allowed = canChange(direction);
      shift.style.transform = `translateX(${dx * (allowed ? 1 : 0.32)}px)`;
      shift.style.opacity = String(1 - Math.min(0.5, Math.abs(dx) / widthOf() * 0.8));
      hint(direction, allowed && Math.abs(dx) >= limit());
    });

    surface.addEventListener("pointerup", finish);
    surface.addEventListener("pointercancel", finish);

    // Горизонтальный свайп двумя пальцами на тачпаде.
    let wheelSum = 0;
    let wheelTimer = 0;
    let wheelLock = 0;
    surface.addEventListener("wheel", (event) => {
      if (event.ctrlKey || ignored(event.target)) return;
      if (Math.abs(event.deltaX) < Math.abs(event.deltaY) * 1.4) {
        wheelSum = 0;
        return;
      }
      const now = performance.now();
      if (now < wheelLock) return;
      wheelSum += event.deltaX;
      clearTimeout(wheelTimer);
      wheelTimer = setTimeout(() => { wheelSum = 0; }, 200);
      if (Math.abs(wheelSum) < 90) return;
      const direction = wheelSum < 0 ? 1 : -1;
      wheelSum = 0;
      if (!canChange(direction)) return;
      event.preventDefault();
      wheelLock = now + 700;
      perform(direction);
    }, { passive: false });
  }

  function setupSwipeGestures() {
    const source = $("#npo-source");
    const sourceText = () => (state.waveMode ? "Волна · сейчас играет" : "Сейчас играет");

    attachSwipe($(".npo-main"), {
      shift: $(".npo-main"),
      onChange: switchTrack,
      canChange: canSwitch,
      hint: (direction, armed) => {
        if (!direction) {
          source.textContent = sourceText();
          source.classList.remove("armed");
          return;
        }
        if (!canSwitch(direction)) {
          source.textContent = "Конец очереди";
          source.classList.remove("armed");
          return;
        }
        const track = queueNeighbour(direction);
        const title = direction > 0 ? "Следующий" : "Предыдущий";
        source.textContent = track ? `${title} · ${track.title}` : title;
        source.classList.toggle("armed", !!armed);
      },
    });

    attachSwipe($(".np"), {
      shift: $(".np"),
      onChange: switchTrack,
      canChange: canSwitch,
      hint: () => { },
      threshold: 0.22,
      minDistance: 56,
    });
  }

  /* ------------------------------------------------------------------ */
  /* сканирование                                                        */
  /* ------------------------------------------------------------------ */

  let scanning = false;

  function handleScanState(scan) {
    const badge = $("#scan-badge");
    if (!scan) return;
    scanning = !!scan.running;
    if (!scan.running) {
      badge.classList.add("hidden");
      return;
    }
    badge.classList.remove("hidden");
    const phase = scan.phase === "analyze" ? "Анализ" : "Сканирование";
    badge.innerHTML = `<span class="spinner"></span><span>${phase} <b>${scan.done || 0}</b> / ${scan.total || "…"}</span>`;
    startScanPolling();
  }

  function startScanPolling() {
    clearTimeout(state.scanTimer);
    state.scanTimer = setTimeout(async () => {
      try {
        const data = await api("/api/scan");
        const scan = data.scan;
        if (scan.running) {
          handleScanState(scan);
        } else {
          const badge = $("#scan-badge");
          badge.classList.add("hidden");
          const hadTracks = (state.boot && state.boot.tracks_count) || 0;
          await ensureBoot(true);
          if (state.boot.tracks_count > hadTracks || hadTracks === 0) {
            toast(`Библиотека обновлена: ${state.boot.tracks_count} треков`);
          }
          renderView();
        }
      } catch (error) {
        state.scanTimer = setTimeout(startScanPolling, 2000);
      }
    }, 1000);
  }

  async function triggerScan() {
    try {
      const data = await api("/api/scan", { method: "POST", body: {} });
      if (data.started) toast("Сканирование запущено");
      handleScanState(data.scan);
    } catch (error) {
      toast(error.message);
    }
  }

  /* ------------------------------------------------------------------ */
  /* обработчики                                                         */
  /* ------------------------------------------------------------------ */

  document.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;

    if (action === "like") {
      event.stopPropagation();
      toggleLike(target.dataset.id);
      return;
    }

    if (action === "remove-download") {
      event.stopPropagation();
      removeDownload(Number(target.dataset.id));
      return;
    }

    if (action === "request-add-server") {
      event.stopPropagation();
      const id = Number(target.dataset.id);
      const track = state.knownTracks.get(id)
        || (state.current && state.current.id === id ? state.current : null);
      if (!track) {
        toast("Трек не найден в локальной фонотеке");
        return;
      }
      const started = window.mymusicRequestAddToServer
        ? window.mymusicRequestAddToServer(track) : false;
      if (!started) toast("Не удалось отправить запрос на сервер");
      return;
    }

    if (action === "download") {
      event.stopPropagation();
      const id = Number(target.dataset.id);
      const status = downloadStatus(id);
      if (status === "done") {
        removeDownload(id);
        return;
      }
      if (status === "queued" || status === "downloading") {
        toast("Трек уже скачивается");
        return;
      }
      if (status === "error") {
        const previous = downloadEntry(id) || {};
        toast(`Прошлая ошибка: ${previous.error || "не удалось скачать"}`);
      }
      let track = state.knownTracks.get(id) || (state.current && state.current.id === id ? state.current : null);
      if (!track) {
        try {
          const data = await api(`/api/tracks/${id}`);
          track = data.track;
        } catch (error) {
          toast(error.message);
          return;
        }
      }
      startDownload(track);
      return;
    }

    if (action === "download-context") {
      if (!state.context.length) return toast("Список пуст");
      downloadMany(state.context);
      return;
    }

    if (action === "download-library") {
      try {
        const data = await api("/api/tracks");
        if (!data.tracks.length) return toast("Фонотека пуста");
        downloadMany(data.tracks);
      } catch (error) {
        toast(error.message);
      }
      return;
    }

    if (action === "go-online") {
      if (bridgeMethod("openOnline")) androidBridge.openOnline();
      else toast("Онлайн-режим доступен в приложениях MyMusic для Android и Linux");
      return;
    }

    if (action === "go-offline") {
      if (bridgeMethod("openOffline")) androidBridge.openOffline();
      else toast("Скачанное доступно в приложениях MyMusic для Android и Linux");
      return;
    }

    if (action === "queue-add") {
      event.stopPropagation();
      const id = Number(target.dataset.id);
      const track = state.cache.get(id) || state.context.find((t) => t.id === id) || (state.current && state.current.id === id ? state.current : null);
      if (!track) return;
      const exists = state.queue.some((t) => t && t.id === track.id);
      if (!exists) {
        state.queue.push(track);
        toast("Добавлено в очередь: " + (track.title || "трек"));
        if (state.view === "wave") renderView();
      } else {
        toast("Уже в очереди");
      }
      return;
    }

    if (action === "play-track") {
      const id = Number(target.dataset.id);
      if (state.waveMode && state.view === "wave") {
        const idx = state.queue.findIndex((t) => t.id === id);
        if (idx !== -1) {
          playTrack(state.queue[idx], idx);
          return;
        }
      }
      state.waveMode = false;
      playById(id, state.context);
      return;
    }

    if (action === "play-single") {
      event.stopPropagation();
      const id = Number(target.dataset.id);
      if (state.current && state.current.id === id) {
        togglePlay();
        return;
      }
      if (state.waveMode) state.waveMode = false;
      const boot = state.boot;
      const pool = [...((boot && boot.continuation) || []), ...((boot && boot.recent) || [])];
      const index = pool.findIndex((t) => t.id === id);
      if (index !== -1) {
        state.queue = pool;
        playTrack(pool[index], index);
      } else {
        const data = await api(`/api/tracks/${id}`);
        state.queue = [data.track];
        playTrack(data.track, 0);
      }
      return;
    }

    if (action === "collection") {
      navigate("collection", { key: target.dataset.key });
      return;
    }

    if (action === "artist") {
      event.stopPropagation();
      navigate("artist", { name: target.dataset.name });
      return;
    }

    if (action === "play-collection") {
      event.stopPropagation();
      try {
        const data = await api(`/api/collection/${encodeURIComponent(target.dataset.key)}`);
        if (!data.tracks.length) return toast("В подборке нет треков");
        state.queue = data.tracks;
        playTrack(data.tracks[0], 0);
        toast(`Играет: ${data.collection.title}`);
      } catch (error) {
        toast(error.message);
      }
      return;
    }

    if (action === "play-context") {
      if (!state.context.length) return toast("Список пуст");
      state.queue = state.context;
      playTrack(state.context[0], 0);
      return;
    }

    if (action === "shuffle-context") {
      if (!state.context.length) return toast("Список пуст");
      state.queue = [...state.context];
      state.shuffle = true;
      $("#btn-shuffle").classList.add("active");
      const index = Math.floor(Math.random() * state.queue.length);
      playTrack(state.queue[index], index);
      return;
    }

    if (action === "play-wave") {
      startWave(null);
      return;
    }

    if (action === "refresh-wave") {
      startWave(state.current ? state.current.id : null);
      return;
    }

    if (action === "view-wave") {
      navigate("wave");
      return;
    }

    if (action === "toggle-play") {
      togglePlay();
      return;
    }

    if (action === "library") {
      navigate("library");
      return;
    }

    if (action === "scan") {
      triggerScan();
      return;
    }

    if (action === "reload") {
      renderView();
    }
  });

  $("#btn-play").addEventListener("click", togglePlay);
  $("#btn-next").addEventListener("click", () => nextTrack(true));
  $("#btn-prev").addEventListener("click", prevTrack);
  $("#np-like").addEventListener("click", () => state.current && toggleLike(state.current.id));
  $("#btn-seed-wave").addEventListener("click", () => {
    if (state.current) startWave(state.current.id);
  });

  /* --- полноэкранный плеер --- */
  $("#np-cover").addEventListener("click", openNowPlaying);
  $("#np-meta").addEventListener("click", openNowPlaying);
  $("#npo-close").addEventListener("click", closeNowPlaying);
  $("#npo-wave-btn").addEventListener("click", () => {
    if (!state.current) return;
    const id = state.current.id;
    closeNowPlaying();
    startWave(id);
  });
  $$("[data-player]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.player === "toggle") togglePlay();
      else if (btn.dataset.player === "next") nextTrack(true);
      else if (btn.dataset.player === "prev") prevTrack();
      else if (btn.dataset.player === "shuffle") toggleShuffle();
      else if (btn.dataset.player === "repeat") cycleRepeat();
    });
  });
  $("#npo-queue").addEventListener("click", (event) => {
    const row = event.target.closest("[data-queue-index]");
    if (!row) return;
    const index = Number(row.dataset.queueIndex);
    if (!Number.isInteger(index) || !state.queue[index]) return;
    playTrack(state.queue[index], index);
    renderNowPlaying();
  });

  $("#btn-shuffle").addEventListener("click", toggleShuffle);
  $("#btn-repeat").addEventListener("click", cycleRepeat);

  setupSwipeGestures();

  $("#rescan-btn").addEventListener("click", triggerScan);
  $("#menu-btn").addEventListener("click", () => document.body.classList.toggle("sidebar-open"));
  $("#sidebar-scrim").addEventListener("click", () => document.body.classList.remove("sidebar-open"));

  $$(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.body.classList.remove("sidebar-open");
      navigate(btn.dataset.view);
    });
  });

  searchInput.addEventListener("input", () => {
    clearTimeout(state.searchTimer);
    const q = searchInput.value.trim();
    if (!q) {
      const back = state.preSearch || { view: "home", params: {} };
      state.preSearch = null;
      navigate(back.view, back.params);
      return;
    }
    if (state.view !== "search" && !state.preSearch) {
      state.preSearch = { view: state.view, params: Object.assign({}, state.params) };
    }
    state.view = "search";
    state.params = { q };
    state.searchTimer = setTimeout(renderView, 220);
  });

  /* --- перемотка --- */
  function setupSeek(el) {
    let dragging = false;
    const ratioAt = (clientX) => {
      const rect = el.getBoundingClientRect();
      if (!rect.width) return 0;
      const ratio = (clientX - rect.left) / rect.width;
      return Number.isFinite(ratio) ? Math.min(Math.max(ratio, 0), 1) : 0;
    };
    const preview = (clientX) => {
      const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
      if (!duration || !state.current) return;
      const target = ratioAt(clientX) * duration;
      if (!Number.isFinite(target)) return;
      audio.currentTime = target;
      updateProgress();
    };
    el.addEventListener("pointerdown", (event) => {
      if (!state.current) return;
      event.preventDefault();
      dragging = true;
      el.classList.add("dragging");
      try { el.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
      preview(event.clientX);
    });
    el.addEventListener("pointermove", (event) => {
      if (dragging) preview(event.clientX);
    });
    const finish = (event) => {
      if (!dragging) return;
      dragging = false;
      el.classList.remove("dragging");
      try { el.releasePointerCapture(event.pointerId); } catch (error) { /* ignore */ }
      preview(event.clientX);
    };
    el.addEventListener("pointerup", finish);
    el.addEventListener("pointercancel", finish);
    el.addEventListener("keydown", (event) => {
      if (event.code === "ArrowRight") {
        event.preventDefault();
        event.stopPropagation();
        seekBy(5);
      } else if (event.code === "ArrowLeft") {
        event.preventDefault();
        event.stopPropagation();
        seekBy(-5);
      }
    });
    el.tabIndex = 0;
    el.setAttribute("role", "slider");
    el.setAttribute("aria-label", "Перемотка");
  }
  $$("[data-progress]").forEach(setupSeek);

  /* --- громкость --- */
  const volumeEls = $$("#volume, .volume-slider");
  function applyVolume(value) {
    state.volume = value;
    audio.volume = value;
    volumeEls.forEach((el) => {
      el.value = value;
      el.style.setProperty("--vol", `${value * 100}%`);
    });
    $("#btn-mute").classList.toggle("active", value === 0);
  }
  volumeEls.forEach((el) => {
    el.addEventListener("input", () => applyVolume(Number(el.value)));
  });
  $("#btn-mute").addEventListener("click", () => {
    applyVolume(state.volume > 0 ? 0 : 0.85);
  });

  /* --- клавиатура --- */
  document.addEventListener("keydown", (event) => {
    const tag = (event.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea") return;
    if (event.code === "Space") {
      event.preventDefault();
      togglePlay();
    } else if (event.code === "ArrowRight" && event.shiftKey) {
      nextTrack(true);
    } else if (event.code === "ArrowLeft" && event.shiftKey) {
      prevTrack();
    } else if (event.code === "ArrowRight") {
      event.preventDefault();
      seekBy(5);
    } else if (event.code === "ArrowLeft") {
      event.preventDefault();
      seekBy(-5);
    } else if (event.code === "Escape") {
      const ap = document.getElementById("appearance-modal");
      if (ap && !ap.classList.contains("hidden")) { hideAppearanceModal(); return; }
      closeNowPlaying();
    } else if ((event.key === "l" || event.key === "L" || event.key === "д") && state.current) {
      toggleLike(state.current.id);
    }
  });

  /* --- события аудио --- */
  audio.addEventListener("play", () => {
    updatePlayButton();
    reportAndroid(true);
  });
  audio.addEventListener("pause", () => {
    updatePlayButton();
    reportAndroid(true);
  });
  audio.addEventListener("timeupdate", () => {
    updateProgress();
    reportAndroid();
  });
  audio.addEventListener("durationchange", updateProgress);
  audio.addEventListener("progress", updateProgress);
  audio.addEventListener("ended", () => nextTrack(false).catch(() => { }));
  audio.addEventListener("error", () => {
    if (state.current) {
      const canOffline = !state.offline && bridgeMethod("openOffline")
        && bridgeCall("hasDownloads");
      toast(canOffline
        ? `Не удалось открыть «${state.current.title}». Сервер недоступен — откройте «Слушать скачанное» в меню`
        : `Не удалось открыть «${state.current.title}»`);
    }
  });

  if ("mediaSession" in navigator) {
    navigator.mediaSession.setActionHandler("play", togglePlay);
    navigator.mediaSession.setActionHandler("pause", () => audio.pause());
    navigator.mediaSession.setActionHandler("nexttrack", () => nextTrack(true).catch(() => { }));
    navigator.mediaSession.setActionHandler("previoustrack", prevTrack);
    navigator.mediaSession.setActionHandler("seekbackward", () => seekBy(-10));
    navigator.mediaSession.setActionHandler("seekforward", () => seekBy(10));
    try {
      navigator.mediaSession.setActionHandler("seekto", (details) => {
        if (Number.isFinite(details.seekTime)) {
          audio.currentTime = details.seekTime;
          updateProgress();
        }
      });
    } catch (error) { /* необязательный обработчик */ }
  }

  /* --- оформление (тема, видимость и порядок) --- */
  const appearanceBtn = $("#appearance-btn");
  if (appearanceBtn) appearanceBtn.addEventListener("click", showAppearanceModal);
  const appearanceModal = $("#appearance-modal");
  const appearanceBody = $("#appearance-body");

  function setUiHidden(id, hidden) {
    $$(`[data-ui="${id}"]`).forEach((el) => { el.style.display = hidden ? "none" : ""; });
  }

  function reorderContainer(container, ids) {
    if (!container) return;
    ids.forEach((id) => {
      const el = container.querySelector(`[data-ui="${id}"]`);
      if (el) container.appendChild(el);
    });
  }

  function applyAppearance() {
    applyTheme();
    const a = state.appearance;
    SIDEBAR_ITEMS.forEach((item) => setUiHidden(item.id, a.sidebarHidden.indexOf(item.id) !== -1));
    PLAYER_ITEMS.forEach((item) => setUiHidden(item.id, a.playerHidden.indexOf(item.id) !== -1));

    // Sidebar order: nav items, collections block, then footer items.
    const nav = $("#nav");
    const sideBlock = document.querySelector('[data-ui="collections-block"]');
    const footer = document.querySelector(".side-footer");
    const sidebar = document.querySelector(".sidebar");
    a.sidebarOrder.forEach((id) => {
      if (id.indexOf("nav-") === 0) {
        const el = nav && nav.querySelector(`[data-ui="${id}"]`);
        if (el && nav) nav.appendChild(el);
        return;
      }
      if (id === "collections-block") {
        if (sideBlock && footer && sidebar) sidebar.insertBefore(sideBlock, footer);
        return;
      }
      if (footer) {
        const el = footer.querySelector(`[data-ui="${id}"]`);
        if (el) footer.appendChild(el);
      }
    });

    // Player controls order.
    const controls = document.querySelector(".player .controls");
    const controlOrder = a.playerOrder.filter((id) => ["player-shuffle", "player-prev", "player-play", "player-next", "player-repeat"].indexOf(id) !== -1);
    reorderContainer(controls, controlOrder);
    const right = document.querySelector(".player-right");
    const rightOrder = a.playerOrder.filter((id) => ["player-seed", "player-volume"].indexOf(id) !== -1);
    // Volume has two elements (button+range) sharing data-ui.
    rightOrder.forEach((id) => {
      $$(".player-right [data-ui=\"" + id + "\"]").forEach((el) => right.appendChild(el));
    });

    // NP block: cover/like order.
    const np = document.querySelector(".player .np");
    if (np) {
      ["player-cover", "player-like"].forEach((id) => {
        const el = np.querySelector('[data-ui="' + id + '"]');
        if (el) np.appendChild(el);
      });
      // Respect chosen order among these two.
      a.playerOrder.filter((id) => id === "player-cover" || id === "player-like").forEach((id) => {
        const el = np.querySelector('[data-ui="' + id + '"]');
        if (el) np.appendChild(el);
      });
    }

    // Progress row position inside center (before/after controls by chosen order).
    const center = document.querySelector(".player-center");
    const progressRow = center ? center.querySelector('.progress-row[data-ui="player-progress"]') : null;
    if (center && progressRow && controls) {
      const pIndex = a.playerOrder.indexOf("player-progress");
      const cIndex = Math.min.apply(null, ["player-shuffle", "player-prev", "player-play", "player-next", "player-repeat"].map((id) => {
        const i = a.playerOrder.indexOf(id); return i === -1 ? 999 : i;
      }));
      if (pIndex !== -1 && pIndex < cIndex) center.insertBefore(progressRow, controls);
      else center.appendChild(progressRow);
    }

    const likeBtn = document.getElementById("np-like");
    if (np && likeBtn) np.classList.toggle("no-like", likeBtn.style.display === "none");

    ensureVisibleActiveNav();
  }

  function firstVisibleNavView() {
    const navs = $$("#nav .nav-item");
    for (let i = 0; i < navs.length; i += 1) {
      if (navs[i].style.display !== "none") return navs[i].dataset.view;
    }
    return "home";
  }

  function ensureVisibleActiveNav() {
    const active = $(`#nav .nav-item[data-view="${state.view}"]`);
    if (active && active.style.display === "none") {
      // Avoid navigate() during initial load before boot; just switch view.
      const next = firstVisibleNavView();
      state.view = next;
      state.params = {};
      updateHash(next, {});
      setActiveNav();
      renderSide();
    }
  }

  function appearanceRow(item, group) {
    let hiddenList = state.appearance.sidebarHidden;
    if (group === "player") hiddenList = state.appearance.playerHidden;
    if (group === "trackcols") hiddenList = state.appearance.trackColsHidden || [];
    const hidden = hiddenList.indexOf(item.id) !== -1;
    return `
      <div class="ap-row" data-ap-group="${group}" data-ap-id="${esc(item.id)}">
        <label class="ap-check">
          <input type="checkbox" data-ap-toggle ${hidden ? "" : "checked"}>
          <span>${esc(item.label)}</span>
        </label>
        <div class="ap-move">
          <button type="button" class="icon-btn" data-ap-move="up" title="Выше" aria-label="Выше">
            <svg viewBox="0 0 24 24"><path d="m6 14 6-6 6 6"/></svg>
          </button>
          <button type="button" class="icon-btn" data-ap-move="down" title="Ниже" aria-label="Ниже">
            <svg viewBox="0 0 24 24"><path d="m6 10 6 6 6-6"/></svg>
          </button>
        </div>
      </div>`;
  }

  function renderAppearanceModal() {
    if (!appearanceBody) return;
    const a = state.appearance;
    const themeCards = THEMES.map((t) => `
      <button type="button" class="theme-card${a.theme === t.id ? " active" : ""}" data-theme-id="${t.id}" style="--swatch:${t.color}">
        <span class="theme-swatch"></span>
        <span class="theme-name">${esc(t.name)}</span>
      </button>`).join("");
    const sidebarRows = a.sidebarOrder.map((id) => SIDEBAR_ITEMS.find((x) => x.id === id)).filter(Boolean).map((item) => appearanceRow(item, "sidebar")).join("");
    const playerRows = a.playerOrder.map((id) => PLAYER_ITEMS.find((x) => x.id === id)).filter(Boolean).map((item) => appearanceRow(item, "player")).join("");
    const trackRows = (a.trackColsOrder || TRACK_LIST_ITEMS.map((x) => x.id)).map((id) => TRACK_LIST_ITEMS.find((x) => x.id === id)).filter(Boolean).map((item) => appearanceRow(item, "trackcols")).join("");
    const accent = normalizeHexColor(a.accent, (THEMES.find((t) => t.id === a.theme) || THEMES[0]).color);
    appearanceBody.innerHTML = `
      <div class="ap-section">
        <div class="ap-title">Тема</div>
        <div class="ap-themes">${themeCards}</div>
      </div>
      <div class="ap-section">
        <div class="ap-title">Акцентный цвет</div>
        <div class="ap-note">Цвет влияет на кнопки, активные элементы и градиенты на главной.</div>
        <div class="ap-accent-row">
          <label class="ap-color-picker">
            <input type="color" id="accent-color" value="${esc(accent)}" aria-label="Акцентный цвет">
            <span>${esc(accent.toUpperCase())}</span>
          </label>
          <button type="button" class="btn ghost ap-accent-reset" id="accent-reset">Цвет темы</button>
        </div>
      </div>
      <div class="ap-section">
        <div class="ap-title">Волна</div>
        <div class="ap-note">Настройка блока «Дальше в волне».</div>
        <label class="ap-check ap-compact-toggle">
          <input type="checkbox" id="wave-show-next"${a.waveShowNext !== false ? " checked" : ""}>
          <span>Показывать «Дальше в волне»</span>
        </label>
        <div class="ap-accent-row" style="margin-bottom:10px">
          <label class="ap-radio" style="gap:8px">
            <span>Сколько треков</span>
            <input type="number" id="wave-next-count" min="5" max="50" value="${Number(a.waveNextCount) || 15}" style="width:72px;min-height:34px;padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text)">
          </label>
        </div>
        <div class="ap-layouts">
          <label class="ap-radio"><input type="radio" name="wave-filter" value="all"${(a.waveFilter || 'all') === 'all' ? ' checked' : ''}><span>Все</span></label>
          <label class="ap-radio"><input type="radio" name="wave-filter" value="liked"${a.waveFilter === 'liked' ? ' checked' : ''}><span>Только любимые</span></label>
          <label class="ap-radio"><input type="radio" name="wave-filter" value="unheard"${a.waveFilter === 'unheard' ? ' checked' : ''}><span>Менее прослушанные</span></label>
          <label class="ap-radio"><input type="radio" name="wave-filter" value="genre"${a.waveFilter === 'genre' ? ' checked' : ''}><span>Похожий жанр</span></label>
        </div>
      </div>
      <div class="ap-section">
        <div class="ap-title">Список треков (везде)</div>
        <div class="ap-note">Колонки и действия в списках треков (коллекция, поиск, плейлисты, волна и т.д.).</div>
        <div class="ap-list">${trackRows}</div>
      </div>
      <div class="ap-section">
        <div class="ap-title">Плеер</div>
        <div class="ap-note">Можно скрыть/переставить элементы нижнего плеера (он виден на всех страницах), а также изменить его компоновку.</div>
        <label class="ap-check ap-compact-toggle">
          <input type="checkbox" id="player-compact"${a.playerCompact ? " checked" : ""}>
          <span>Компактный нижний плеер</span>
        </label>
        <div class="ap-layouts">
          <label class="ap-radio"><input type="radio" name="player-layout" value="default"${(a.playerLayout || 'default') === 'default' ? ' checked' : ''}><span>Обычный</span></label>
          <label class="ap-radio"><input type="radio" name="player-layout" value="stacked"${a.playerLayout === 'stacked' ? ' checked' : ''}><span>Компактный центр</span></label>
          <label class="ap-radio"><input type="radio" name="player-layout" value="wide"${a.playerLayout === 'wide' ? ' checked' : ''}><span>Широкий</span></label>
        </div>
        <div class="ap-list">${playerRows}</div>
      </div>
      <div class="ap-section">
        <div class="ap-title">Боковое меню</div>
        <div class="ap-note">Снимите галочку, чтобы скрыть пункт. Стрелками меняйте порядок.</div>
        <div class="ap-list">${sidebarRows}</div>
      </div>`;
  }

  function showAppearanceModal() {
    renderAppearanceModal();
    appearanceModal.classList.remove("hidden");
    document.body.classList.remove("sidebar-open");
  }
  function hideAppearanceModal() { appearanceModal.classList.add("hidden"); }
  window.mymusicOpenAppearance = showAppearanceModal;

  function moveAppearanceItem(group, id, dir) {
    const key = group === "sidebar" ? "sidebarOrder" : group === "player" ? "playerOrder" : "trackColsOrder";
    const list = (state.appearance[key] || []).slice();
    const idx = list.indexOf(id);
    const next = idx + dir;
    if (idx < 0 || next < 0 || next >= list.length) return;
    const tmp = list[idx]; list[idx] = list[next]; list[next] = tmp;
    state.appearance[key] = list;
    saveAppearance();
    applyAppearance();
    renderAppearanceModal();
    if (group === "trackcols") renderView();
  }

  function toggleAppearanceItem(group, id, visible) {
    const key = group === "sidebar" ? "sidebarHidden" : group === "player" ? "playerHidden" : "trackColsHidden";
    const hidden = new Set(state.appearance[key] || []);
    if (visible) hidden.delete(id); else hidden.add(id);

    // Guardrails: keep at least one nav view visible and keep appearance/play controls available.
    if (group === "sidebar") {
      const navIds = SIDEBAR_ITEMS.filter((x) => x.id.indexOf("nav-") === 0).map((x) => x.id);
      const visibleNav = navIds.filter((nid) => !hidden.has(nid));
      if (!visibleNav.length) { toast("Нужен хотя бы один раздел в меню"); renderAppearanceModal(); return; }
      if (hidden.has("appearance-btn")) hidden.delete("appearance-btn");
      if (hidden.has("app-settings-btn")) hidden.delete("app-settings-btn");
    }
    if (group === "player") {
      if (hidden.has("player-play")) hidden.delete("player-play");
    }
    if (group === "trackcols") {
      if (hidden.has("col-title")) hidden.delete("col-title");
      if (hidden.has("col-actions")) hidden.delete("col-actions");
    }

    state.appearance[key] = Array.from(hidden);
    saveAppearance();
    applyAppearance();
    renderAppearanceModal();
    if (group === "trackcols") renderView();
  }

  if (appearanceBtn) {
    appearanceBtn.addEventListener("click", showAppearanceModal);
  }
  if (appearanceModal) {
    appearanceModal.addEventListener("click", (event) => {
      const target = event.target.closest("[data-appearance-close], #appearance-close, #appearance-done");
      if (target) { hideAppearanceModal(); return; }
      const themeBtn = event.target.closest("[data-theme-id]");
      if (themeBtn) {
        const themeId = themeBtn.dataset.themeId;
        const def = THEMES.find((t) => t.id === themeId) || THEMES[0];
        state.appearance.theme = themeId;
        if (!state.appearance.accentCustom) state.appearance.accent = def.color;
        saveAppearance(); applyAppearance(); renderAppearanceModal();
        return;
      }
      if (event.target.closest("#accent-reset")) {
        const def = THEMES.find((t) => t.id === state.appearance.theme) || THEMES[0];
        state.appearance.accent = def.color;
        state.appearance.accentCustom = false;
        saveAppearance(); applyAppearance(); renderAppearanceModal();
        return;
      }
      const moveBtn = event.target.closest("[data-ap-move]");
      if (moveBtn) {
        const row = moveBtn.closest(".ap-row");
        moveAppearanceItem(row.dataset.apGroup, row.dataset.apId, moveBtn.dataset.apMove === "up" ? -1 : 1);
      }
    });
    appearanceModal.addEventListener("input", (event) => {
      if (event.target && event.target.id === "accent-color") {
        state.appearance.accent = normalizeHexColor(event.target.value, state.appearance.accent);
        state.appearance.accentCustom = true;
        saveAppearance(); applyAppearance();
        const label = appearanceModal.querySelector(".ap-color-picker span");
        if (label) label.textContent = state.appearance.accent.toUpperCase();
      }
    });
    appearanceModal.addEventListener("change", (event) => {
      if (event.target && event.target.id === "player-compact") {
        state.appearance.playerCompact = !!event.target.checked;
        saveAppearance(); applyAppearance();
        return;
      }
      if (event.target && event.target.name === "player-layout") {
        state.appearance.playerLayout = event.target.value || "default";
        saveAppearance(); applyAppearance();
        return;
      }
      if (event.target && event.target.id === "wave-show-next") {
        state.appearance.waveShowNext = !!event.target.checked;
        saveAppearance(); if (state.view === "wave") renderView();
        return;
      }
      if (event.target && event.target.id === "wave-next-count") {
        const v = Math.max(5, Math.min(50, Number(event.target.value) || 15));
        state.appearance.waveNextCount = v;
        saveAppearance(); if (state.view === "wave") renderView();
        return;
      }
      if (event.target && event.target.name === "wave-filter") {
        state.appearance.waveFilter = event.target.value || "all";
        saveAppearance(); if (state.view === "wave") renderView();
        return;
      }
      const toggle = event.target.closest("[data-ap-toggle]");
      if (!toggle) return;
      const row = toggle.closest(".ap-row");
      toggleAppearanceItem(row.dataset.apGroup, row.dataset.apId, toggle.checked);
    });
  }
  const appearanceReset = $("#appearance-reset");
  if (appearanceReset) {
    appearanceReset.addEventListener("click", () => {
      state.appearance = defaultAppearance();
      saveAppearance(); applyAppearance(); renderAppearanceModal();
      toast("Оформление сброшено");
    });
  }

  /* --- скачивание с YouTube (yt-dlp) --- */

  const youtubeBtn = $("#youtube-btn");
  const ytModal = $("#yt-modal");
  const ytForm = $("#yt-form");
  const ytSubmit = $("#yt-submit");
  const ytUrlInput = $("#yt-url");
  const ytConfirm = $("#yt-confirm");
  const ytStatusBox = $("#yt-status");
  const ytProgressBar = $("#yt-progress-bar");
  const ytStatusText = $("#yt-status-text");
  const ytErrorBox = $("#yt-error");
  let ytPollTimer = null;
  let ytTarget = "device";
  // id заданий, для которых сохранение на устройство уже запущено.
  const ytSavedJobs = new Set();

  function ytIsAdmin() {
    return !!(state.user && state.user.is_admin);
  }

  function updateYoutubeButton() {
    if (!youtubeBtn) return;
    // Скачивать на своё устройство может любой профиль; в общую фонотеку —
    // только администратор (переключатель внутри окна).
    const visible = !!state.user && !state.offline;
    youtubeBtn.classList.toggle("hidden", !visible);
  }

  function ytApplyTarget() {
    if (!ytModal) return;
    if (!ytIsAdmin()) ytTarget = "device";
    $$("[data-yt-target]").forEach((btn) => {
      const target = btn.getAttribute("data-yt-target");
      if (target === "library") btn.classList.toggle("hidden", !ytIsAdmin());
      btn.classList.toggle("active", target === ytTarget);
      btn.setAttribute("aria-selected", target === ytTarget ? "true" : "false");
    });
    const note = $("#yt-target-note");
    if (note) {
      note.textContent = ytTarget === "library"
        ? "Файл попадёт в общую фонотеку на сервере и станет доступен всем профилям."
        : "Файл скачается на телефон или компьютер и не попадёт в общую фонотеку.";
    }
  }

  function ytShowError(message) {
    if (!ytErrorBox) return;
    ytErrorBox.textContent = message || "";
    ytErrorBox.classList.toggle("hidden", !message);
  }

  function ytSetProgress(percent, text) {
    if (!ytStatusBox) return;
    ytStatusBox.classList.remove("hidden");
    ytProgressBar.style.width = Math.max(0, Math.min(100, Number(percent) || 0)) + "%";
    ytStatusText.textContent = text || "";
  }

  const YT_ACTIVE = ["queued", "downloading", "converting", "importing", "scanning"];

  /** Запускает сохранение готового файла на устройство пользователя. */
  function ytDeliverToDevice(job) {
    const relative = job.download_url || "";
    if (!relative) return;
    const url = new URL(relative, window.location.href).href;
    const filename = job.filename || "youtube-audio.mp3";
    ytSetProgress(100, "Сохраняем на устройство…");
    if (androidBridge && typeof androidBridge.saveYoutubeAudio === "function") {
      let started = false;
      try {
        started = !!androidBridge.saveYoutubeAudio(url, filename);
      } catch (error) {
        started = false;
      }
      if (started) {
        toast("Скачиваем на устройство: " + filename);
        return;
      }
    }
    // Браузер: обычная загрузка файла.
    try {
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
      toast("Файл скачивается: " + filename);
    } catch (error) {
      ytShowError("Не удалось начать сохранение файла");
    }
  }

  function ytRenderJob(job, available, mode) {
    if (!ytModal || !ytSubmit) return;
    if (!job) {
      ytStatusBox.classList.add("hidden");
      ytShowError("");
      ytSubmit.disabled = available === false;
      if (available === false) {
        ytShowError("yt-dlp не установлен на сервере. Установите его, чтобы скачивать с YouTube.");
      }
      return;
    }
    const active = YT_ACTIVE.indexOf(job.status) !== -1;
    ytSubmit.disabled = active;
    const labels = {
      queued: "В очереди…",
      downloading: "Скачивание с YouTube…",
      converting: "Конвертация в mp3…",
      importing: "Добавление в фонотеку…",
      scanning: "Обновление фонотеки…",
      ready: "Готово — сохраняем на устройство…",
      done: mode === "library"
        ? "Готово — трек добавлен в фонотеку"
        : "Файл сохранён на устройство",
      error: "Ошибка",
    };
    const detail = job.detail || labels[job.status] || job.status;
    let text = job.status === "error"
      ? (job.error || "Не удалось скачать видео")
      : detail;
    if (mode === "library" && job.title && job.status === "done") {
      text += `: ${job.title}`;
    }
    if (mode === "device" && job.filename && job.status !== "error") {
      text += `: ${job.filename}`;
    }
    ytSetProgress(job.status === "ready" || job.status === "done" ? 100 : (job.progress || 0), text);
    ytShowError(job.status === "error" ? (job.error || text) : "");

    clearTimeout(ytPollTimer);
    if (active) {
      ytPollTimer = setTimeout(ytPollStatus, 1200);
    } else if (mode === "device" && job.status === "ready") {
      const key = String(job.id || "");
      if (key && !ytSavedJobs.has(key)) {
        ytSavedJobs.add(key);
        ytDeliverToDevice(job);
      }
      // Ждём, пока сервер отметит файл выданным (Android качает его в фоне).
      ytPollTimer = setTimeout(ytPollStatus, 3000);
    } else if (job.status === "done") {
      ytConfirm.checked = false;
      if (mode === "library") {
        // Файл уже в папке; сканер подхватит его и обновит библиотеку.
        startScanPolling();
      }
    }
  }

  async function ytPollStatus() {
    if (!ytModal || ytModal.classList.contains("hidden")) return;
    const mode = ytTarget;
    const endpoint = mode === "library"
      ? "/api/youtube/status"
      : "/api/youtube/device/status";
    try {
      const data = await api(endpoint);
      if (mode !== ytTarget) return;
      ytRenderJob(data && data.job, data && data.available, mode);
    } catch (error) {
      if (error.status === 401) {
        hideYoutubeModal();
        toast("Войдите, чтобы скачивать с YouTube", "bad");
        return;
      }
      if (error.status === 403 && mode === "library") {
        ytTarget = "device";
        ytApplyTarget();
        ytPollStatus();
        return;
      }
      ytShowError(error.message);
    }
  }

  function showYoutubeModal() {
    if (!ytModal) return;
    if (state.offline) {
      toast("Скачивание с YouTube доступно при подключении к серверу");
      return;
    }
    if (!state.user) {
      toast("Войдите, чтобы скачивать с YouTube");
      return;
    }
    ytApplyTarget();
    ytModal.classList.remove("hidden");
    ytModal.setAttribute("aria-hidden", "false");
    ytShowError("");
    // Подхватываем уже запущенную загрузку, если окно закрывали.
    ytPollStatus();
    setTimeout(() => {
      try { ytUrlInput.focus(); } catch (error) { /* ignore */ }
    }, 80);
  }

  function hideYoutubeModal() {
    if (!ytModal) return;
    ytModal.classList.add("hidden");
    ytModal.setAttribute("aria-hidden", "true");
    clearTimeout(ytPollTimer);
  }

  if (youtubeBtn) {
    youtubeBtn.addEventListener("click", showYoutubeModal);
  }
  if (ytModal) {
    $("#yt-close").addEventListener("click", hideYoutubeModal);
    $("#yt-cancel").addEventListener("click", hideYoutubeModal);
    ytModal.addEventListener("click", (event) => {
      if (event.target.closest("[data-yt-close]")) hideYoutubeModal();
    });
    $$("[data-yt-target]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-yt-target");
        if (target === "library" && !ytIsAdmin()) return;
        ytTarget = target === "library" ? "library" : "device";
        ytApplyTarget();
        ytShowError("");
        ytStatusBox.classList.add("hidden");
        clearTimeout(ytPollTimer);
        ytPollStatus();
      });
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !ytModal.classList.contains("hidden")) {
        hideYoutubeModal();
      }
    });
  }

  if (ytForm) {
    ytForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      ytShowError("");
      if (!state.user) {
        ytShowError("Войдите, чтобы скачивать с YouTube");
        return;
      }
      if (ytTarget === "library" && !ytIsAdmin()) {
        ytShowError("Добавлять в общую фонотеку может только администратор");
        return;
      }
      if (!ytConfirm.checked) {
        ytShowError("Подтвердите, что вы отвечаете за соблюдение авторских прав.");
        return;
      }
      const url = ytUrlInput.value.trim();
      if (!url) {
        ytShowError("Вставьте ссылку на видео или плейлист YouTube");
        return;
      }
      ytSubmit.disabled = true;
      ytSetProgress(0, "Отправляем запрос…");
      const endpoint = ytTarget === "library"
        ? "/api/youtube/download"
        : "/api/youtube/device";
      try {
        const data = await api(endpoint, {
          method: "POST",
          body: { url, confirm: true },
        });
        ytRenderJob(data.job, true, ytTarget);
      } catch (error) {
        ytSubmit.disabled = false;
        ytShowError(error.message);
      }
    });
  }

  /* --- запросы и обмен музыкой --- */
  const requestsBtn = $("#open-requests-btn");
  const requestsBadge = $("#requests-badge");
  if (requestsBtn) {
    requestsBtn.addEventListener("click", () => {
      if (bridgeMethod("openRequests")) {
        try { androidBridge.openRequests(); } catch (error) { /* ignore */ }
      } else {
        window.location.href = "/requests.html";
      }
    });
  }

  // Лёгкий счётчик входящих: один маленький запрос раз в полминуты,
  // только пока вкладка видима. Ошибки (нет входа/сети) просто игнорируем.
  const refreshRequestsBadge = () => {
    if (!requestsBadge || document.hidden) return;
    api("/api/share/count").then((data) => {
      const count = Number((data && data.pending) || 0);
      requestsBadge.textContent = count > 99 ? "99+" : String(count);
      requestsBadge.classList.toggle("hidden", !count);
      if (requestsBtn) requestsBtn.title = count
        ? `Входящие запросы: ${count}` : "Запросы и обмен музыкой";
    }).catch(() => { /* нет входа или сети — бейдж не трогаем */ });
  };
  refreshRequestsBadge();
  setInterval(refreshRequestsBadge, 30000);
  document.addEventListener("visibilitychange", refreshRequestsBadge);

  /* --- настройки / оформление (единая точка) --- */
  const settingsBtn = $("#app-settings-btn");
  if (settingsBtn) {
    settingsBtn.addEventListener("click", () => {
      if (androidBridge && bridgeMethod("openSettings")) {
        try { androidBridge.openSettings(); return; } catch (error) { /* fallback below */ }
      }
      showAppearanceModal();
    });
  }
  // Из офлайн-фонотеки: запросить установку скачанного трека на главный сервер.
  window.mymusicRequestAddToServer = (track) => {
    if (!bridgeMethod("requestAddToServer") || !track || track.id == null) return false;
    const payload = {
      id: track.id,
      title: track.title || "",
      artist: track.artist || "",
      album: track.album || "",
      note: track.note || "",
      download_token: "",
    };
    const send = (token) => {
      payload.download_token = token || "";
      try {
        return androidBridge.requestAddToServer(JSON.stringify(payload));
      } catch (error) { return false; }
    };
    // Токен может понадобиться, если WebView не отдаёт HttpOnly-cookie
    // фоновому потоку. В офлайне токен взять негде — пробуем без него.
    if (!state.offline) {
      ensureDownloadToken().then(send).catch(() => send(""));
      return true;
    }
    return send("");
  };
  const openOfflineBtn = $("#open-offline-btn");
  if (openOfflineBtn) {
    openOfflineBtn.addEventListener("click", () => {
      try { androidBridge.openOffline(); } catch (error) { /* ignore */ }
    });
  }
  updateOfflineSwitch();
  const offlineBadge = $("#offline-badge");
  offlineBadge.addEventListener("click", () => {
    if (bridgeMethod("openOnline")) androidBridge.openOnline();
    else toast("Онлайн-режим доступен в приложениях MyMusic для Android и Linux");
  });
  refreshDownloads(true);

  // Пока приложение открыто, периодически подхватываем новые треки,
  // добавленные в фонотеку на компьютере.
  if (bridgeMethod("downloadTrack")) {
    setInterval(() => autoSyncNewTracks().catch(() => {}), 2 * 60 * 1000);
  }

  // Android сообщает, что статус скачивания изменился.
  window.mymusicDownloadsChanged = () => refreshDownloads(true);

  // Команды из уведомления и с экрана блокировки.
  window.mymusicCommand = (command, value) => {
    if (command === "play") {
      if (audio.src) audio.play().catch(() => {});
      else if (state.current) playTrack(state.current, state.queueIndex);
    } else if (command === "pause") {
      audio.pause();
    } else if (command === "toggle") {
      if (!audio.paused) audio.pause();
      else if (audio.src) audio.play().catch(() => {});
      else if (state.current) playTrack(state.current, state.queueIndex);
    } else if (command === "next") {
      nextTrack(true).catch(() => {});
    } else if (command === "prev") {
      prevTrack();
    } else if (command === "seek" && Number.isFinite(value)) {
      const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
      audio.currentTime = Math.min(Math.max(value, 0), duration || value);
      updateProgress();
      reportAndroid(true);
    } else if (command === "like") {
      // Кнопка «в любимое» в уведомлении/на экране блокировки.
      if (state.current) toggleLike(state.current.id);
    }
  };

  // Системная кнопка «Назад»: сначала закрывает полноэкранный плеер,
  // потом меню, потом возвращает на главную.
  window.mymusicHandleBack = () => {
    const ap = document.getElementById("appearance-modal");
    if (ap && !ap.classList.contains("hidden")) { hideAppearanceModal(); return true; }
    const yt = document.getElementById("yt-modal");
    if (yt && !yt.classList.contains("hidden")) { hideYoutubeModal(); return true; }
    if ($("#now-playing").classList.contains("open")) { closeNowPlaying(); return true; }
    if (document.body.classList.contains("sidebar-open")) {
      document.body.classList.remove("sidebar-open");
      return true;
    }
    if (state.view !== "home") { navigate("home"); return true; }
    return false;
  };

  /* --- аккаунт --- */
  $$("[data-auth-tab]").forEach((tab) => {
    tab.addEventListener("click", () => setAuthMode(tab.dataset.authTab));
  });
  $("#auth-form").addEventListener("submit", submitAuth);
  $("#logout-btn").addEventListener("click", logout);
  $("#login-btn").addEventListener("click", () => showAuth("login"));
  setAuthMode("login");
  renderUser();

  /* --- прямая ссылка на вход --- */
  const entryPath = location.pathname.replace(/\/+$/, "");
  const entryMode = entryPath === "/register" || entryPath === "/join"
    ? "register"
    : entryPath === "/login" ? "login" : null;
  if (entryMode) showAuth(entryMode);

  /* --- запуск --- */
  applyAppearance();
  applyVolume(0.85);
  const initial = readHash();
  if (initial) {
    state.view = initial.view;
    state.params = initial.params;
  }
  setActiveNav();
  (async () => {
    try {
      const boot = await ensureBoot();
      if (boot.offline || boot.user) hideAuth();
      if (boot.user) cleanEntryUrl();
      if (boot.scan && boot.scan.running) startScanPolling();
      await renderView();
    } catch (error) {
      if (error.authRequired) {
        viewEl.innerHTML = "";
        showAuth(entryMode || "login");
        return;
      }
      viewEl.innerHTML = `<div class="empty"><h2>Сервер не отвечает</h2><p>${esc(error.message)}</p></div>`;
    }
  })();
})();
