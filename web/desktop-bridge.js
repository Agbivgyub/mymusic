/* Мост между веб-интерфейсом MyMusic и десктоп-клиентом.
 *
 * Интерфейс ожидает объект window.MyMusicAndroid — тот же, что предоставляет
 * Android-приложение. Здесь он реализован поверх локального HTTP API
 * (/local/*). getDownloads() синхронный: данные уже вложены в страницу при
 * отдаче index.html и обновляются после каждого действия и во время загрузки.
 */
(function () {
  "use strict";

  var snapshot = window.__MYMUSIC_DESKTOP__ || {};
  var state = snapshot.status || { tracks: {}, count: 0, bytes: 0 };
  state.tracks = state.tracks || {};
  state.count = state.count || 0;
  state.bytes = state.bytes || 0;

  var pollTimer = null;

  function hasActive() {
    var tracks = state.tracks || {};
    return Object.keys(tracks).some(function (key) {
      var entry = tracks[key];
      return entry && (entry.status === "queued" || entry.status === "downloading");
    });
  }

  function schedule() {
    clearTimeout(pollTimer);
    if (!hasActive()) return;
    pollTimer = setTimeout(function () {
      pollTimer = null;
      pull();
    }, 800);
  }

  function apply(data) {
    if (!data || typeof data !== "object") return;
    state.tracks = data.tracks || {};
    state.count = Number(data.count) || 0;
    state.bytes = Number(data.bytes) || 0;
    if (typeof window.mymusicDownloadsChanged === "function") {
      try { window.mymusicDownloadsChanged(); } catch (error) { /* ignore */ }
    }
    schedule();
  }

  function pull() {
    return fetch("/local/status", { cache: "no-store" })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(apply)
      .catch(function () { /* сервер перезапускается — повторим позже */ })
      .then(schedule);
  }

  function request(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) { apply(data); return data; })
      .catch(function () { return null; });
  }

  function parseTrack(raw) {
    if (!raw) return null;
    if (typeof raw === "string") {
      try { return JSON.parse(raw); } catch (error) { return null; }
    }
    return typeof raw === "object" ? raw : null;
  }

  function markQueued(tracks) {
    (tracks || []).forEach(function (track) {
      if (!track || !track.id) return;
      state.tracks[String(track.id)] = { status: "queued", progress: 0 };
    });
    if (typeof window.mymusicDownloadsChanged === "function") {
      try { window.mymusicDownloadsChanged(); } catch (error) { /* ignore */ }
    }
  }

  var bridge = {
    isDesktop: function () {
      return true;
    },

    getDownloads: function () {
      return JSON.stringify(state);
    },

    hasDownloads: function () {
      return Number(state.count) > 0 || Object.keys(state.tracks).some(function (key) {
        var entry = state.tracks[key];
        return entry && entry.status === "done";
      });
    },

    isOffline: function () {
      return !!snapshot.offline;
    },

    downloadTrack: function (raw) {
      var track = parseTrack(raw);
      if (!track) return;
      markQueued([track]);
      request("/local/download", { tracks: [track] });
    },

    downloadTracks: function (raw) {
      var tracks = null;
      try { tracks = typeof raw === "string" ? JSON.parse(raw) : raw; } catch (error) { tracks = null; }
      if (!Array.isArray(tracks)) return;
      markQueued(tracks);
      request("/local/download", { tracks: tracks });
    },

    removeDownload: function (id) {
      var key = String(id);
      delete state.tracks[key];
      request("/local/remove", { id: Number(id) });
    },

    removeAllDownloads: function () {
      state.tracks = {};
      state.count = 0;
      state.bytes = 0;
      request("/local/remove-all", {});
    },

    openOffline: function () {
      request("/local/mode", { mode: "offline" }).then(function () {
        location.reload();
      });
    },

    openOnline: function () {
      request("/local/mode", { mode: "online" }).then(function () {
        location.reload();
      });
    },

    openSettings: function () {
      var opened = null;
      try { opened = window.open("/settings", "_blank"); } catch (error) { opened = null; }
      if (!opened) location.href = "/settings";
    },

    /* Используется Android-приложением для уведомления на экране блокировки.
       В десктоп-клиенте достаточно стандартного Media Session браузера. */
    updatePlayback: function (playing, title, artist, cover, duration, position) {
      window.__mymusicPlayback = {
        playing: !!playing, title: title || "", artist: artist || "",
        cover: cover || "", duration: Number(duration) || 0,
        position: Number(position) || 0,
      };
    },
  };

  window.MyMusicAndroid = bridge;

  // Если сервер пропал во время работы, локальный сервер отвечает 502 с этим
  // заголовком. Один раз переключаемся на скачанное и перезагружаем страницу.
  if (typeof window.fetch === "function") {
    var nativeFetch = window.fetch.bind(window);
    var recovering = false;
    window.fetch = function (input, init) {
      var method = (init && init.method) || (input && input.method) || "GET";
      return nativeFetch(input, init).then(function (response) {
        if (!recovering && String(method).toUpperCase() === "GET"
            && response.status === 502
            && response.headers
            && response.headers.get("X-MyMusic-Server-Down") === "1"
            && bridge.hasDownloads()) {
          recovering = true;
          request("/local/mode", { mode: "offline" }).then(function () {
            location.reload();
          });
        }
        return response;
      });
    };
  }

  // Догоняем состояние, если загрузка уже шла в момент открытия страницы.
  pull();
})();
