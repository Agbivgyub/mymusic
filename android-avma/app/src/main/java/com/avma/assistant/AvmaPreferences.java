package com.avma.assistant;

import android.content.Context;

/** Небольшие настройки AVMA, чтобы не тащить зависимости. */
public final class AvmaPreferences {
    private static final String PREFS = "avma";
    private static final String KEY_CITY = "city";
    private static final String KEY_PC_HOST = "pc_host";
    private static final String KEY_PC_PORT = "pc_port";
    private static final String DEFAULT_CITY = "Москва";
    private static final String DEFAULT_PC_HOST = "192.168.1.50";
    private static final int DEFAULT_PC_PORT = 8767;

    private AvmaPreferences() {
    }

    public static String getCity(Context context) {
        String value = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getString(KEY_CITY, DEFAULT_CITY);
        return value == null || value.trim().isEmpty() ? DEFAULT_CITY : value.trim();
    }

    public static void setCity(Context context, String city) {
        String value = city == null ? "" : city.trim();
        if (value.isEmpty()) value = DEFAULT_CITY;
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_CITY, value)
                .apply();
    }

    public static String getPcHost(Context context) {
        String value = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getString(KEY_PC_HOST, DEFAULT_PC_HOST);
        return value == null ? "" : value.trim();
    }

    public static void setPcHost(Context context, String host) {
        String value = host == null ? "" : host.trim();
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_PC_HOST, value)
                .apply();
    }

    public static int getPcPort(Context context) {
        int value = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getInt(KEY_PC_PORT, DEFAULT_PC_PORT);
        if (value <= 0 || value > 65535) value = DEFAULT_PC_PORT;
        return value;
    }

    public static void setPcPort(Context context, int port) {
        if (port <= 0 || port > 65535) port = DEFAULT_PC_PORT;
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putInt(KEY_PC_PORT, port)
                .apply();
    }
}
