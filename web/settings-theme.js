/* Общая тема для служебных страниц MyMusic (/settings, /requests).
 *
 * Плеер хранит оформление в localStorage. Эти страницы того же origin,
 * поэтому читают тот же ключ и сразу подставляют цвета темы и акцента.
 */
(function () {
  "use strict";

  var KEY = "mymusic_appearance_v1";
  var THEMES = {
    graphite: { accent: "#ffdd55" },
    ocean: { accent: "#67d4ff" },
    violet: { accent: "#c79bff" },
    light: { accent: "#d69a00" }
  };

  function normalizeHex(value, fallback) {
    var text = String(value || "").trim();
    if (/^#[0-9a-f]{6}$/i.test(text)) return text.toLowerCase();
    if (/^#[0-9a-f]{3}$/i.test(text)) {
      return ("#" + text[1] + text[1] + text[2] + text[2] + text[3] + text[3]).toLowerCase();
    }
    return fallback;
  }

  function textOn(hex) {
    var value = hex.replace("#", "");
    var r = parseInt(value.slice(0, 2), 16);
    var g = parseInt(value.slice(2, 4), 16);
    var b = parseInt(value.slice(4, 6), 16);
    return (r * 299 + g * 587 + b * 114) / 1000 >= 150 ? "#17130a" : "#f8f8fb";
  }

  function rgba(hex, alpha) {
    var value = hex.replace("#", "");
    return "rgba(" + parseInt(value.slice(0, 2), 16) + ","
      + parseInt(value.slice(2, 4), 16) + ","
      + parseInt(value.slice(4, 6), 16) + "," + alpha + ")";
  }

  function mix(hex, other, amount) {
    function parts(value) {
      var text = value.replace("#", "");
      return [parseInt(text.slice(0, 2), 16),
        parseInt(text.slice(2, 4), 16), parseInt(text.slice(4, 6), 16)];
    }
    var a = parts(hex);
    var b = parts(other);
    var out = a.map(function (channel, index) {
      return Math.round(channel + (b[index] - channel) * amount);
    });
    return "#" + out.map(function (channel) {
      return ("0" + channel.toString(16)).slice(-2);
    }).join("");
  }

  function apply() {
    var data = {};
    try {
      data = JSON.parse(localStorage.getItem(KEY) || "{}") || {};
    } catch (error) {
      data = {};
    }
    var theme = THEMES[data.theme] ? data.theme : "graphite";
    var accent = normalizeHex(data.accent, THEMES[theme].accent);
    var root = document.documentElement;
    root.setAttribute("data-theme", theme);
    root.style.setProperty("--accent", accent);
    root.style.setProperty("--accent-soft", mix(accent, "#ffffff", 0.18));
    root.style.setProperty("--accent-ink", textOn(accent));
    root.style.setProperty("--accent-bg", rgba(accent, 0.13));
    root.style.setProperty("--accent-glow", rgba(accent, 0.22));
    root.style.setProperty("--accent-line", rgba(accent, 0.30));
    var meta = document.querySelector("meta[name='theme-color']");
    if (meta) meta.setAttribute("content", accent);
  }

  apply();
  window.addEventListener("storage", function (event) {
    if (!event || event.key === KEY) apply();
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) apply();
  });
  window.mymusicApplySettingsTheme = apply;
})();
