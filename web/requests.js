/* MyMusic — запросы на скачивание и добавление музыки на сервер. */
(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };

  var state = {
    me: null,
    admin: false,
    selectedTrack: null,
    users: [],
    adminUsers: [],
    credentials: {},
    priority: {},
    priorityOpen: {},
    priorityAll: {},
    priorityLimit: {},
    incoming: [],
    outgoing: [],
    searchTimer: null,
    searchSeq: 0,
    pollTimer: null,
    uploading: false,
    busy: false
  };

  /* ---------- мелкие помощники ---------- */

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function toast(text, kind) {
    var el = $("toast");
    if (!el) return;
    el.textContent = text;
    el.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () {
      el.className = "toast" + (kind ? " " + kind : "");
    }, 3200);
  }

  function api(path, options) {
    var opts = Object.assign({ credentials: "same-origin" }, options || {});
    if (opts.body !== undefined && !(opts.body instanceof FormData)) {
      opts.body = JSON.stringify(opts.body);
      opts.headers = Object.assign(
        { "Content-Type": "application/json" }, opts.headers || {});
    }
    return fetch(path, opts).then(function (response) {
      return response.json().catch(function () { return null; })
        .then(function (data) {
          if (!response.ok) {
            var error = new Error((data && data.error) || ("HTTP " + response.status));
            error.status = response.status;
            throw error;
          }
          return data;
        });
    });
  }

  function relTime(seconds) {
    if (!seconds) return "";
    var diff = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
    if (diff < 60) return "только что";
    if (diff < 3600) return Math.floor(diff / 60) + " мин назад";
    if (diff < 86400) return Math.floor(diff / 3600) + " ч назад";
    if (diff < 7 * 86400) return Math.floor(diff / 86400) + " дн назад";
    try {
      return new Date(seconds * 1000).toLocaleDateString("ru-RU",
        { day: "numeric", month: "short" });
    } catch (error) { return ""; }
  }

  function plural(n, one, few, many) {
    var mod10 = n % 10, mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
    return many;
  }

  function isLowEnd() {
    try {
      if (window.androidBridge && typeof androidBridge.isLowEnd === "function"
          && androidBridge.isLowEnd()) return true;
      var match = navigator.userAgent.match(/Android\s+(\d+)/i);
      if (match && Number(match[1]) < 9) return true;
      if (navigator.deviceMemory && navigator.deviceMemory <= 2) return true;
      if (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 2) return true;
    } catch (error) { /* ignore */ }
    return false;
  }

  function cover(url) {
    if (!url) return "";
    return esc(url.charAt(0) === "/" ? url : "/" + url);
  }

  /* ---------- вкладки ---------- */

  function setTab(name) {
    var tabs = document.querySelectorAll(".tab");
    for (var i = 0; i < tabs.length; i += 1) {
      tabs[i].classList.toggle("active", tabs[i].getAttribute("data-tab") === name);
    }
    var panels = document.querySelectorAll(".panel");
    for (var j = 0; j < panels.length; j += 1) {
      panels[j].classList.toggle("active",
        panels[j].getAttribute("data-panel") === name);
    }
    if (name === "users" && state.admin) loadAdminUsers();
    if (name === "send") {
      var search = $("share-search");
      if (search && !search.value && !state.selectedTrack) {
        try { search.focus(); } catch (error) { /* ignore */ }
      }
    }
  }

  $("tabs").addEventListener("click", function (event) {
    var tab = event.target.closest(".tab");
    if (tab) setTab(tab.getAttribute("data-tab"));
  });

  /* ---------- поиск трека ---------- */

  function closeResults() {
    $("share-results").classList.remove("open");
  }

  function trackSubtitle(track) {
    var parts = [];
    if (track.artist) parts.push(track.artist);
    if (track.album) parts.push(track.album);
    return parts.join(" · ");
  }

  function renderResults(tracks) {
    var box = $("share-results");
    if (!tracks.length) {
      box.innerHTML = "<div class='pick-empty'>Ничего не найдено</div>";
    } else {
      box.innerHTML = tracks.map(function (track) {
        var art = track.cover_url
          ? "<img src='" + cover(track.cover_url) + "' alt='' loading='lazy'>"
          : "<img alt=''>";
        return "<button type='button' class='pick' data-id='" + track.id + "'>"
          + art + "<span class='pt'><b>" + esc(track.title || "Без названия") + "</b>"
          + "<span>" + esc(trackSubtitle(track) || "неизвестный исполнитель") + "</span>"
          + "</span></button>";
      }).join("");
    }
    box.classList.add("open");
  }

  function searchTracks(query) {
    var seq = ++state.searchSeq;
    var url = "/api/tracks?limit=12";
    if (query) url += "&q=" + encodeURIComponent(query);
    api(url).then(function (data) {
      if (seq !== state.searchSeq) return;
      var tracks = (data && data.tracks) || [];
      state.lastResults = tracks;
      renderResults(tracks);
    }).catch(function (error) {
      if (seq !== state.searchSeq) return;
      renderResults([]);
      if (error.status !== 401) toast(error.message, "bad");
    });
  }

  $("share-search").addEventListener("input", function () {
    var value = this.value.trim();
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(function () { searchTracks(value); }, 260);
  });

  $("share-search").addEventListener("focus", function () {
    if (!state.lastResults) searchTracks("");
    else $("share-results").classList.add("open");
  });

  $("share-search").addEventListener("keydown", function (event) {
    if (event.key === "Escape") closeResults();
  });

  document.addEventListener("click", function (event) {
    if (!event.target.closest(".picker")) closeResults();
  });

  function selectTrack(track) {
    state.selectedTrack = track;
    $("share-selected-title").textContent = track.title || "Без названия";
    $("share-selected-artist").textContent =
      trackSubtitle(track) || "неизвестный исполнитель";
    var img = $("share-selected-cover");
    if (track.cover_url) {
      img.src = cover(track.cover_url);
      img.style.display = "";
    } else {
      img.removeAttribute("src");
      img.style.display = "none";
    }
    $("share-selected").classList.remove("hidden");
    $("share-search").value = "";
    closeResults();
  }

  $("share-results").addEventListener("click", function (event) {
    var pick = event.target.closest(".pick");
    if (!pick) return;
    var id = Number(pick.getAttribute("data-id"));
    var tracks = state.lastResults || [];
    for (var i = 0; i < tracks.length; i += 1) {
      if (Number(tracks[i].id) === id) { selectTrack(tracks[i]); return; }
    }
  });

  $("share-clear").addEventListener("click", function () {
    state.selectedTrack = null;
    $("share-selected").classList.add("hidden");
  });

  /* ---------- пользователи ---------- */

  function loadUsers() {
    return api("/api/users").then(function (data) {
      state.users = (data && data.users) || [];
      var select = $("share-to");
      if (!state.users.length) {
        select.innerHTML = "<option value=''>нет других пользователей</option>";
        return;
      }
      select.innerHTML = state.users.map(function (user) {
        var name = user.display_name || user.username || "пользователь";
        return "<option value='" + user.id + "'>" + esc(name) + "</option>";
      }).join("");
    }).catch(function (error) {
      if (error.status !== 401) toast(error.message, "bad");
    });
  }

  /* ---------- администратор: пользователи и пароли ---------- */

  function copyText(text) {
    var value = String(text == null ? "" : text);
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard.writeText(value).then(function () {
          toast("Скопировано", "ok");
        }).catch(function () { legacyCopy(value); });
      }
    } catch (error) { /* старый WebView — ниже резервный способ */ }
    legacyCopy(value);
  }

  function legacyCopy(value) {
    try {
      var area = document.createElement("textarea");
      area.value = value;
      area.setAttribute("readonly", "");
      area.style.cssText = "position:fixed;left:-9999px;top:0";
      document.body.appendChild(area);
      area.select();
      var ok = document.execCommand("copy");
      document.body.removeChild(area);
      toast(ok ? "Скопировано" : "Не удалось скопировать", ok ? "ok" : "bad");
    } catch (error) {
      toast("Не удалось скопировать", "bad");
    }
  }

  function fmtDate(seconds) {
    if (!seconds) return "вход ещё не выполнялся";
    try {
      return new Date(Number(seconds) * 1000).toLocaleString("ru-RU", {
        day: "numeric", month: "long", year: "numeric",
        hour: "2-digit", minute: "2-digit"
      });
    } catch (error) {
      return new Date(Number(seconds) * 1000).toLocaleDateString("ru-RU");
    }
  }

  function findAdminUser(id) {
    for (var i = 0; i < state.adminUsers.length; i += 1) {
      if (Number(state.adminUsers[i].id) === Number(id)) return state.adminUsers[i];
    }
    return null;
  }

  function fmtWeight(value) {
    var n = Number(value);
    if (!isFinite(n)) n = 1;
    return "×" + n.toFixed(2);
  }

  function prioritySummaryHtml(summary) {
    if (!summary || summary.tracks_total === undefined) return "";
    var avg = summary.avg_signal_affinity != null
      ? summary.avg_signal_affinity : summary.avg_affinity;
    return "<div class='priority-summary'>"
      + "<span class='ps-item'><b>" + Number(summary.tracks_with_signal || 0) + "</b> / "
      + Number(summary.tracks_total || 0) + " треков с сигналами</span>"
      + "<span class='ps-item'>♥ <b>" + Number(summary.liked || 0) + "</b></span>"
      + "<span class='ps-item'>👎 <b>" + Number(summary.disliked || 0) + "</b></span>"
      + "<span class='ps-item'>▶ <b>" + Number(summary.plays || 0) + "</b></span>"
      + "<span class='ps-item'>⏭ <b>" + Number(summary.skips || 0) + "</b></span>"
      + "<span class='ps-item'>ср. вес <b>" + esc(fmtWeight(avg)) + "</b></span>"
      + "</div>";
  }

  function renderPriorityPanel(id, pdata) {
    if (!pdata || pdata.loading) {
      return "<div class='priority-box'><div class='hint'>Загружаем веса приоритета…</div></div>";
    }
    if (pdata.error) {
      return "<div class='priority-box'><div class='hint'>Не удалось загрузить: "
        + esc(pdata.error) + "</div></div>";
    }
    var data = pdata.data || {};
    var tracks = data.tracks || [];
    var showAll = !!state.priorityAll[id];
    var filtered = showAll ? tracks : tracks.filter(function (t) { return t.has_signal; });
    var limit = state.priorityLimit[id] || 20;
    var shown = filtered.slice(0, limit);
    var rows = shown.map(function (t) {
      var cls = t.affinity > 1.001 ? "prio-up" : (t.affinity < 0.999 ? "prio-down" : "");
      var signals = [];
      if (t.liked) signals.push("<span class='p-signal like'>♥ нравится</span>");
      if (t.disliked) signals.push("<span class='p-signal dislike'>👎 не нравится</span>");
      if (t.plays) {
        signals.push("<span class='p-signal'>▶ " + Number(t.plays)
          + (t.completed ? " (полных " + Number(t.completed) + ")" : "") + "</span>");
      }
      if (t.skips) signals.push("<span class='p-signal'>⏭ " + Number(t.skips) + "</span>");
      if (!signals.length) signals.push("<span class='p-signal muted'>нет сигналов</span>");
      return "<div class='priority-row'>"
        + "<div class='priority-main'>"
        + "<b>" + esc(t.title || "Без названия") + "</b>"
        + "<span>" + esc(t.artist || "неизвестный исполнитель")
        + (t.album ? " · " + esc(t.album) : "") + "</span>"
        + "<div class='priority-signals'>" + signals.join("") + "</div>"
        + "</div>"
        + "<div class='priority-values'>"
        + "<span class='priority-weight " + cls + "'>" + esc(fmtWeight(t.affinity))
        + "<small>" + Number(t.weight_percent || 0) + "%</small></span>"
        + "<span class='priority-rep'>реп. " + (Number(t.reputation) > 0 ? "+" : "")
        + Number(t.reputation || 0).toFixed(2)
        + " · увер. " + Number(t.confidence || 0).toFixed(1) + "</span>"
        + "</div></div>";
    }).join("");
    var more = filtered.length > limit
      ? "<button class='btn small' type='button' data-priority-more='" + id + "'>"
        + "Показать ещё (" + (filtered.length - limit) + ")</button>"
      : "";
    var toggleAll = "<button class='btn small' type='button' data-priority-all='" + id + "'>"
      + (showAll ? "Только с сигналами" : "Показать все треки (" + tracks.length + ")")
      + "</button>";
    return "<div class='priority-box'>"
      + "<div class='priority-head'>"
      + "<div><b>Веса приоритета треков</b>"
      + "<div class='hint'>Множитель, с которым трек попадает в «Волну»: "
      + "1.0 — как обычно, до 1.5 — чаще, до 0.15 — реже. "
      + "Уверенность растёт с прослушиваниями: 1-е — 0.2, 2-е — 0.4, 3-е — 0.6, дальше 0.8 и 1.0. "
      + "Лайк/дизлайк и полные прослушивания/скипы умножаются на уверенность.</div></div>"
      + "<div class='priority-actions'>" + toggleAll + "</div>"
      + "</div>"
      + (shown.length
        ? "<div class='priority-list'>" + rows + "</div>"
        : "<div class='empty'><b>Пока пусто</b>У пользователя ещё нет оценок и прослушиваний.</div>")
      + (more ? "<div class='priority-more'>" + more + "</div>" : "")
      + "</div>";
  }

  function userCard(user) {
    var id = Number(user.id);
    var name = user.display_name || user.username || "пользователь";
    var initial = String(name).slice(0, 1).toUpperCase() || "?";
    var admin = user.is_admin ? "<span class='badge-admin'>админ</span>" : "";
    var credential = state.credentials[id];
    var credHtml = "";
    if (credential) {
      credHtml = "<div class='credential'>"
        + "<div class='label'>Новый пароль — передайте его лично. Больше он не покажется.</div>"
        + "<div class='pw'>" + esc(credential.password) + "</div>"
        + "<div class='user-tools'>"
        + "<button class='btn small primary' type='button' data-copy-pair='" + id + "'>Скопировать имя и пароль</button>"
        + "<button class='btn small' type='button' data-copy-password='" + id + "'>Копировать пароль</button>"
        + "</div>"
        + "<p class='hint'>Старый пароль больше не действует. Если человек уже вошёл на телефоне, "
        + "выходить и входить заново не нужно.</p>"
        + "</div>";
    }
    var priorityOpen = !!state.priorityOpen[id];
    var priorityHtml = priorityOpen
      ? renderPriorityPanel(id, state.priority[id]) : "";
    return "<div class='user-card' data-user='" + id + "'>"
      + "<div class='user-top'>"
      + "<div class='user-avatar'>" + esc(initial) + "</div>"
      + "<div class='user-main'>"
      + "<div class='user-login'>" + esc(user.username) + admin + "</div>"
      + "<div class='user-name'>" + esc(name) + "</div>"
      + "<div class='user-meta'>Создан: " + esc(fmtDate(user.created_at))
      + " · Последний вход: " + esc(fmtDate(user.last_login)) + "</div>"
      + prioritySummaryHtml(user.priority)
      + "</div></div>"
      + "<div class='user-tools'>"
      + "<button class='btn small primary' type='button' data-user-pass='" + id + "'>Новый пароль</button>"
      + "<button class='btn small' type='button' data-user-priority='" + id + "'>"
      + (priorityOpen ? "Скрыть приоритеты" : "Приоритеты треков") + "</button>"
      + "<button class='btn small' type='button' data-copy-login='" + id + "'>Копировать имя</button>"
      + "</div>"
      + credHtml
      + priorityHtml
      + "</div>";
  }

  function renderAdminUsers() {
    var box = $("admin-users-list");
    if (!box) return;
    if (!state.adminUsers.length) {
      box.innerHTML = emptyBlock("Пользователей нет",
        "Зарегистрируйте первого пользователя на экране входа.");
      return;
    }
    box.innerHTML = state.adminUsers.map(userCard).join("");
  }

  function loadAdminUsers() {
    if (!state.admin) return Promise.resolve();
    return api("/api/admin/users").then(function (data) {
      state.adminUsers = (data && data.users) || [];
      renderAdminUsers();
    }).catch(function (error) {
      var box = $("admin-users-list");
      if (box) box.innerHTML = emptyBlock("Не удалось загрузить",
        error.message || "Попробуйте обновить страницу.");
    });
  }

  function toggleUserPriority(id) {
    var open = !state.priorityOpen[id];
    state.priorityOpen[id] = open;
    if (!open) {
      renderAdminUsers();
      return;
    }
    var existing = state.priority[id];
    if (existing && existing.data) {
      renderAdminUsers();
      return;
    }
    state.priority[id] = { loading: true };
    renderAdminUsers();
    api("/api/admin/users/" + id + "/priority").then(function (data) {
      state.priority[id] = { data: data };
      renderAdminUsers();
    }).catch(function (error) {
      state.priority[id] = { error: error.message || "ошибка" };
      renderAdminUsers();
    });
  }

  function resetAdminPassword(id) {
    var user = findAdminUser(id);
    if (!user) return;
    var name = user.display_name || user.username || "пользователя";
    if (!window.confirm("Создать новый пароль для «" + name + "»?\n\n"
        + "Старый пароль сразу перестанет работать.")) return;
    var button = document.querySelector("[data-user-pass='" + id + "']");
    if (button) {
      button.disabled = true;
      button.textContent = "Создаём…";
    }
    api("/api/admin/users/" + id + "/password", { method: "POST", body: {} })
      .then(function (data) {
        state.credentials[id] = {
          username: data.username,
          password: data.password
        };
        renderAdminUsers();
        toast("Новый пароль для «" + name + "» создан", "ok");
      })
      .catch(function (error) {
        toast(error.message, "bad");
        renderAdminUsers();
      });
  }

  /* ---------- карточки запросов ---------- */

  var STATUS_LABEL = {
    pending: "ожидает",
    accepted: "принято",
    declined: "отклонено",
    cancelled: "отменено"
  };
  var STATUS_CLASS = {
    pending: "st-pending",
    accepted: "st-accepted",
    declined: "st-declined",
    cancelled: "st-cancelled"
  };

  function requestCard(request, incoming) {
    var track = request.track || {};
    var who = incoming
      ? (request.from_display || request.from_username)
      : (request.to_display || request.to_username);
    var status = STATUS_LABEL[request.status] || request.status;
    var statusClass = STATUS_CLASS[request.status] || "";
    var actions = "";

    if (request.status === "pending") {
      if (incoming) {
        actions = "<button class='btn primary small' data-act='accept' data-id='"
          + request.id + "'>Принять</button>"
          + "<button class='btn danger small' data-act='decline' data-id='"
          + request.id + "'>Отклонить</button>";
      } else {
        actions = "<button class='btn small' data-act='cancel' data-id='"
          + request.id + "'>Отменить</button>";
      }
    } else if (request.status === "accepted" && track.audio_url) {
      actions = "<a class='btn primary small' href='" + cover(track.audio_url)
        + "' download>Скачать</a>";
    }

    var art = track.cover_url
      ? "<img class='req-cover' src='" + cover(track.cover_url)
        + "' alt='' loading='lazy'>"
      : "<div class='req-cover'>♪</div>";

    return "<div class='req'>" + art + "<div class='req-main'>"
      + "<div class='req-title'>" + esc(track.title || "Трек недоступен") + "</div>"
      + "<div class='req-sub'>" + esc(track.artist || "")
      + (who ? (track.artist ? " · " : "") + (incoming ? "от " : "кому ")
        + esc(who) : "") + "</div>"
      + (request.note
        ? "<div class='req-note'>" + esc(request.note) + "</div>" : "")
      + "<div class='req-foot'>"
      + "<span class='status " + statusClass + "'>" + esc(status) + "</span>"
      + actions
      + "<span class='req-time'>" + esc(relTime(request.created_at)) + "</span>"
      + "</div></div></div>";
  }

  function emptyBlock(title, text) {
    return "<div class='empty'><b>" + esc(title) + "</b>" + esc(text) + "</div>";
  }

  function setPill(count) {
    var pill = $("pill-incoming");
    pill.textContent = count;
    pill.classList.toggle("zero", !count);
  }

  function loadShare() {
    return Promise.all([
      api("/api/share/incoming"),
      api("/api/share/outgoing")
    ]).then(function (results) {
      state.incoming = (results[0] && results[0].requests) || [];
      state.outgoing = (results[1] && results[1].requests) || [];

      var pending = state.incoming.filter(function (r) {
        return r.status === "pending";
      }).length;
      setPill(pending);

      $("share-incoming").innerHTML = state.incoming.length
        ? state.incoming.map(function (r) { return requestCard(r, true); }).join("")
        : emptyBlock("Пока пусто",
            "Когда кто-то захочет поделиться с вами треком, запрос появится здесь.");

      $("share-outgoing").innerHTML = state.outgoing.length
        ? state.outgoing.map(function (r) { return requestCard(r, false); }).join("")
        : emptyBlock("Запросов нет",
            "Отправьте трек на вкладке «Отправить» — он появится здесь.");
    }).catch(function (error) {
      if (error.status === 401) {
        showLogin();
        return;
      }
      toast(error.message, "bad");
      $("share-incoming").innerHTML = emptyBlock("Не удалось загрузить",
        "Проверьте соединение с сервером и попробуйте ещё раз.");
    });
  }

  function handleRequestAction(button) {
    if (state.busy) return;
    var id = button.getAttribute("data-id");
    var act = button.getAttribute("data-act");
    if (!id || !act) return;
    state.busy = true;
    var buttons = button.parentNode.querySelectorAll("button");
    for (var i = 0; i < buttons.length; i += 1) buttons[i].disabled = true;
    api("/api/share/" + id + "/" + act, { method: "POST", body: {} })
      .then(function () {
        toast(act === "accept" ? "Запрос принят"
          : act === "decline" ? "Запрос отклонён" : "Запрос отменён", "ok");
        return loadShare();
      })
      .catch(function (error) { toast(error.message, "bad"); })
      .then(function () { state.busy = false; });
  }

  /* ---------- заявки на главный сервер ---------- */

  var LIB_LABEL = {
    pending: "ожидает проверки",
    added: "добавлено в фонотеку",
    rejected: "отклонено",
    failed: "ошибка"
  };
  var LIB_CLASS = {
    pending: "st-pending",
    added: "st-added",
    rejected: "st-rejected",
    failed: "st-failed"
  };

  function libCard(request, admin) {
    var status = LIB_LABEL[request.status] || request.status;
    var statusClass = LIB_CLASS[request.status] || "";
    var title = request.title || request.original_name || "Без названия";
    var sub = [];
    if (request.artist) sub.push(request.artist);
    if (request.album) sub.push(request.album);
    if (request.original_name) sub.push(request.original_name);
    if (admin) {
      sub.push("от " + (request.user_display || request.user_username || "пользователя"));
    }

    var actions = "";
    if (admin && request.status === "pending") {
      actions = "<button class='btn primary small' data-act='approve' data-id='"
        + request.id + "'>Подтвердить</button>"
        + "<button class='btn danger small' data-act='reject' data-id='"
        + request.id + "'>Отклонить</button>";
    }

    return "<div class='req'><div class='req-cover'>↥</div><div class='req-main'>"
      + "<div class='req-title'>" + esc(title) + "</div>"
      + "<div class='req-sub'>" + esc(sub.join(" · ")) + "</div>"
      + (request.note
        ? "<div class='req-note'>" + esc(request.note) + "</div>" : "")
      + (request.error
        ? "<div class='req-note' style='color:#ff9caa'>" + esc(request.error) + "</div>" : "")
      + "<div class='req-foot'>"
      + "<span class='status " + statusClass + "'>" + esc(status) + "</span>"
      + actions
      + "<span class='req-time'>" + esc(relTime(request.created_at)) + "</span>"
      + "</div></div></div>";
  }

  function loadLibraryRequests() {
    return api("/api/library-requests").then(function (data) {
      var mine = (data && data.requests) || [];
      $("lib-mine").innerHTML = mine.length
        ? mine.map(function (r) { return libCard(r, false); }).join("")
        : emptyBlock("Заявок нет",
            "Загрузите файл выше — администратор проверит его и добавит в общую фонотеку.");
      if (!state.admin) return null;
      return api("/api/library-requests?all=1").then(function (all) {
        var requests = (all && all.requests) || [];
        $("lib-admin").innerHTML = requests.length
          ? requests.map(function (r) { return libCard(r, true); }).join("")
          : emptyBlock("Заявок нет", "Новые заявки появятся здесь.");
      });
    }).catch(function (error) {
      if (error.status === 401) return;
      toast(error.message, "bad");
    });
  }

  function handleLibraryAction(button) {
    if (state.busy) return;
    var id = button.getAttribute("data-id");
    var act = button.getAttribute("data-act");
    if (!id || !act) return;
    state.busy = true;
    button.disabled = true;
    api("/api/library-request/" + id + "/" + act, { method: "POST", body: {} })
      .then(function () {
        toast(act === "approve"
          ? "Заявка подтверждена — трек добавлен в фонотеку"
          : "Заявка отклонена", "ok");
        return loadLibraryRequests();
      })
      .catch(function (error) { toast(error.message, "bad"); })
      .then(function () { state.busy = false; });
  }

  /* ---------- отправка запроса ---------- */

  $("share-form").addEventListener("submit", function (event) {
    event.preventDefault();
    if (state.busy) return;
    if (!state.selectedTrack) { toast("Выберите трек", "bad"); return; }
    var to = $("share-to").value;
    if (!to) { toast("Выберите получателя", "bad"); return; }

    state.busy = true;
    var button = $("share-send");
    button.disabled = true;
    api("/api/share", {
      method: "POST",
      body: {
        track_id: Number(state.selectedTrack.id),
        to_user_id: Number(to),
        note: $("share-note").value.trim()
      }
    }).then(function (data) {
      toast(data && data.duplicate
        ? "Такой запрос уже отправлен этому пользователю"
        : "Запрос отправлен — ждём подтверждения получателя", "ok");
      state.selectedTrack = null;
      $("share-selected").classList.add("hidden");
      $("share-note").value = "";
      setTab("outgoing");
      return loadShare();
    }).catch(function (error) {
      toast(error.message, "bad");
    }).then(function () {
      state.busy = false;
      button.disabled = false;
    });
  });

  /* ---------- загрузка файла (с прогрессом) ---------- */

  $("lib-file").addEventListener("change", function () {
    var file = this.files && this.files[0];
    $("lib-file-name").textContent = file
      ? file.name + " · " + (file.size / (1024 * 1024)).toFixed(1) + " МБ"
      : "MP3, FLAC, M4A, OGG, OPUS, WAV…";
    if (file && !$("lib-title").value) {
      $("lib-title").value = file.name.replace(/\.[^.]+$/, "");
    }
  });

  function uploadFile(formData) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/library-request/upload", true);
      xhr.withCredentials = true;
      xhr.upload.onprogress = function (event) {
        if (!event.lengthComputable) return;
        var percent = Math.max(1, Math.round(event.loaded / event.total * 100));
        $("lib-progress").style.width = percent + "%";
        $("lib-state").textContent = "Загрузка… " + percent + "%";
      };
      xhr.onload = function () {
        var data = null;
        try { data = JSON.parse(xhr.responseText); } catch (error) { /* ignore */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(data);
        else {
          var failure = new Error(
            (data && data.error) || ("HTTP " + xhr.status));
          failure.status = xhr.status;
          reject(failure);
        }
      };
      xhr.onerror = function () {
        reject(new Error("Не удалось соединиться с сервером"));
      };
      xhr.send(formData);
    });
  }

  $("lib-form").addEventListener("submit", function (event) {
    event.preventDefault();
    if (state.uploading) return;
    var file = $("lib-file").files && $("lib-file").files[0];
    if (!file) { toast("Выберите аудиофайл", "bad"); return; }

    var form = new FormData();
    form.append("file", file, file.name);
    form.append("title", $("lib-title").value.trim());
    form.append("artist", $("lib-artist").value.trim());
    form.append("album", $("lib-album").value.trim());
    form.append("note", $("lib-note").value.trim());

    state.uploading = true;
    $("lib-submit").disabled = true;
    $("lib-progress-wrap").classList.remove("hidden");
    $("lib-state").classList.remove("hidden");
    $("lib-progress").style.width = "0%";
    $("lib-state").textContent = "Загрузка… 0%";

    uploadFile(form).then(function () {
      toast("Файл отправлен — ждёт подтверждения администратора", "ok");
      $("lib-form").reset();
      $("lib-file-name").textContent = "MP3, FLAC, M4A, OGG, OPUS, WAV…";
      $("lib-state").textContent = "Готово";
      setTimeout(function () {
        $("lib-progress-wrap").classList.add("hidden");
        $("lib-state").classList.add("hidden");
      }, 1600);
      return loadLibraryRequests();
    }).catch(function (error) {
      toast(error.message, "bad");
      $("lib-state").textContent = "Ошибка: " + error.message;
    }).then(function () {
      state.uploading = false;
      $("lib-submit").disabled = false;
    });
  });

  /* ---------- вход / инициализация ---------- */

  function showLogin() {
    var wrap = document.querySelector("main.wrap");
    wrap.innerHTML = "<div class='card' style='margin-top:30px;text-align:center'>"
      + "<h2>Нужно войти в аккаунт</h2>"
      + "<p class='hint'>Запросы и обмен музыкой доступны после входа. "
      + "Аккаунт общий с веб-плеером MyMusic.</p>"
      + "<a class='btn primary' href='/login'>Войти</a></div>";
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-act]");
    if (!button) return;
    var action = button.getAttribute("data-act");
    if (action === "accept" || action === "decline" || action === "cancel") {
      handleRequestAction(button);
    } else if (action === "approve" || action === "reject") {
      handleLibraryAction(button);
    }
  });

  var adminUsersList = $("admin-users-list");
  if (adminUsersList) {
    adminUsersList.addEventListener("click", function (event) {
      var reset = event.target.closest("[data-user-pass]");
      if (reset) {
        resetAdminPassword(reset.getAttribute("data-user-pass"));
        return;
      }
      var priority = event.target.closest("[data-user-priority]");
      if (priority) {
        toggleUserPriority(Number(priority.getAttribute("data-user-priority")));
        return;
      }
      var more = event.target.closest("[data-priority-more]");
      if (more) {
        var mid = Number(more.getAttribute("data-priority-more"));
        state.priorityLimit[mid] = (state.priorityLimit[mid] || 20) + 30;
        renderAdminUsers();
        return;
      }
      var allBtn = event.target.closest("[data-priority-all]");
      if (allBtn) {
        var aid = Number(allBtn.getAttribute("data-priority-all"));
        state.priorityAll[aid] = !state.priorityAll[aid];
        state.priorityLimit[aid] = 20;
        renderAdminUsers();
        return;
      }
      var login = event.target.closest("[data-copy-login]");
      if (login) {
        var loginUser = findAdminUser(login.getAttribute("data-copy-login"));
        if (loginUser) copyText(loginUser.username);
        return;
      }
      var password = event.target.closest("[data-copy-password]");
      if (password) {
        var cred = state.credentials[Number(password.getAttribute("data-copy-password"))];
        if (cred) copyText(cred.password);
        return;
      }
      var pair = event.target.closest("[data-copy-pair]");
      if (pair) {
        var pairCred = state.credentials[Number(pair.getAttribute("data-copy-pair"))];
        if (pairCred) {
          copyText("MyMusic\nИмя: " + pairCred.username + "\nПароль: " + pairCred.password);
        }
      }
    });
  }

  function poll() {
    if (document.hidden || !state.me) return;
    api("/api/share/incoming").then(function (data) {
      var requests = (data && data.requests) || [];
      var pending = requests.filter(function (r) {
        return r.status === "pending";
      }).length;
      var before = state.incoming.filter(function (r) {
        return r.status === "pending";
      }).length;
      state.incoming = requests;
      setPill(pending);
      if (pending > before) {
        toast("Новый запрос на скачивание", "ok");
      }
      var current = document.querySelector(".panel[data-panel='incoming']");
      if (current && current.classList.contains("active")) {
        $("share-incoming").innerHTML = requests.length
          ? requests.map(function (r) { return requestCard(r, true); }).join("")
          : emptyBlock("Пока пусто",
              "Когда кто-то захочет поделиться с вами треком, запрос появится здесь.");
      }
    }).catch(function () { /* тихо: повторим позже */ });
  }

  function init() {
    if (isLowEnd()) document.documentElement.classList.add("perf-low");
    $("share-search").value = "";

    api("/api/auth/status").then(function (status) {
      if (!status || !status.authenticated) { showLogin(); return null; }
      state.me = status.user || {};
      state.admin = !!(status.user && status.user.is_admin);
      $("who").textContent = state.me.display_name || state.me.username || "";
      $("admin-box").classList.toggle("hidden", !state.admin);
      $("tab-users").classList.toggle("hidden", !state.admin);
      return Promise.all([
        loadUsers(), loadShare(), loadLibraryRequests(), searchTracks(""),
        state.admin ? loadAdminUsers() : Promise.resolve()
      ]);
    }).catch(function (error) {
      if (error.status === 401) { showLogin(); return; }
      toast(error.message, "bad");
    });

    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(poll, 20000);
  }

  /* Периодическое обновление заявок на сервер (реже, чем запросы). */
  setInterval(function () {
    if (!document.hidden && state.me) loadLibraryRequests();
  }, 45000);

  init();
})();
