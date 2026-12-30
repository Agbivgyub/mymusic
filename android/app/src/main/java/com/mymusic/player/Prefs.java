package com.mymusic.player;

import android.content.Context;
import android.content.SharedPreferences;

/** Настройки приложения: единственное, что хранится на телефоне, — адрес сервера. */
public final class Prefs {

    private static final String FILE = "mymusic";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_BLUETOOTH = "bluetooth_auto";
    private static final String KEY_THEME = "appearance_theme";
    private static final String KEY_ACCENT = "appearance_accent";

    /** Адрес по умолчанию — сервер в Tailscale. Его можно поменять в настройках. */
    public static final String DEFAULT_SERVER = "http://100.117.233.120:8765";

    private Prefs() {
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    public static String serverUrl(Context context) {
        return normalize(prefs(context).getString(KEY_SERVER, DEFAULT_SERVER));
    }

    public static void setServerUrl(Context context, String url) {
        prefs(context).edit().putString(KEY_SERVER, normalize(url)).apply();
    }

    /**
     * Пауза при отключении Bluetooth-наушников и продолжение при подключении.
     * По умолчанию включено: так плеер не «орёт» на всю комнату.
     */
    public static boolean bluetoothAuto(Context context) {
        return prefs(context).getBoolean(KEY_BLUETOOTH, true);
    }

    public static void setBluetoothAuto(Context context, boolean enabled) {
        prefs(context).edit().putBoolean(KEY_BLUETOOTH, enabled).apply();
    }

    /** Тема, выбранная в плеере; нативный экран настроек красится ею же. */
    public static String appearanceTheme(Context context) {
        String theme = prefs(context).getString(KEY_THEME, "graphite");
        return theme == null ? "graphite" : theme;
    }

    /** Пользовательский акцент (может быть пустым — тогда цвет темы). */
    public static String appearanceAccent(Context context) {
        String accent = prefs(context).getString(KEY_ACCENT, "");
        return accent == null ? "" : accent;
    }

    public static void setAppearance(Context context, String theme, String accent) {
        String safeTheme = theme == null ? "graphite" : theme;
        if (!safeTheme.matches("graphite|ocean|violet|light")) {
            safeTheme = "graphite";
        }
        String safeAccent = accent == null ? "" : accent.trim();
        if (!safeAccent.matches("#[0-9a-fA-F]{6}")) {
            safeAccent = "";
        }
        prefs(context).edit()
                .putString(KEY_THEME, safeTheme)
                .putString(KEY_ACCENT, safeAccent)
                .apply();
    }

    /** Приводит адрес к виду http://host:port без завершающего слеша. */
    public static String normalize(String raw) {
        String url = raw == null ? "" : raw.trim();
        if (url.isEmpty()) {
            return DEFAULT_SERVER;
        }
        if (!url.matches("(?i)^[a-z][a-z0-9+.-]*://.*$")) {
            url = "http://" + url;
        }
        while (url.endsWith("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }
}
