package com.mymusic.player;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.webkit.CookieManager;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Запрос «добавить музыку на главный сервер» из своей офлайн-фонотеки.
 *
 * Берёт уже скачанный/импортированный файл из {@link OfflineStore},
 * загружает его multipart/form-data на POST /api/library-request/upload.
 * На сервере запрос ждёт подтверждения администратора (approve/reject);
 * в общую фонотеку файл попадает только после approve.
 *
 * Авторизация: Cookie входа (CookieManager) + опционально download-token
 * (Authorization: Bearer). Нативный загрузчик не всегда видит HttpOnly-cookie.
 */
public final class LibraryRequester {

    public interface Callback {
        void onResult(boolean ok, String message, JSONObject response);
    }

    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private LibraryRequester() {
    }

    public static void requestAddToServer(Context context, OfflineStore store,
                                          String serverUrl, long trackId,
                                          String title, String artist, String album,
                                          String note, Callback callback) {
        requestAddToServer(context, store, serverUrl, trackId, title, artist, album, note, null, callback);
    }

    public static void requestAddToServer(Context context, OfflineStore store,
                                          String serverUrl, long trackId,
                                          String title, String artist, String album,
                                          String note, String downloadToken, Callback callback) {
        final String base = serverUrl == null ? "" : serverUrl.trim();
        final String cookie = readCookie(base);
        new Thread(() -> {
            boolean ok = false;
            String message;
            JSONObject response = new JSONObject();
            try {
                if (base.isEmpty()) {
                    throw new IllegalStateException("Не задан адрес сервера");
                }
                File audio = store == null ? null : store.audioFile(trackId);
                if (audio == null || !audio.isFile() || audio.length() <= 0) {
                    throw new IllegalStateException("Скачанный файл не найден");
                }

                String trackTitle = title;
                String trackArtist = artist;
                String trackAlbum = album;
                String ext = "";
                JSONObject entry = store.entry(trackId);
                if (entry != null) {
                    if (trackTitle == null || trackTitle.isEmpty()) trackTitle = entry.optString("title", "");
                    if (trackArtist == null) trackArtist = entry.optString("artist", "");
                    if (trackAlbum == null) trackAlbum = entry.optString("album", "");
                    ext = entry.optString("ext", "");
                }
                if (ext == null || ext.isEmpty()) {
                    String name = audio.getName();
                    int dot = name.lastIndexOf('.');
                    if (dot >= 0 && dot < name.length() - 1) ext = name.substring(dot + 1);
                }
                // Имя файла для сервера: как на диске; теги не переписываем.
                String originalName = safeName(audio.getName());
                if (!originalName.contains(".") && !ext.isEmpty()) originalName = originalName + "." + ext;

                String token = downloadToken;
                if ((token == null || token.isEmpty()) && (cookie != null && !cookie.isEmpty())) {
                    token = fetchDownloadToken(trimSlash(base), cookie);
                }

                response = upload(trimSlash(base) + "/api/library-request/upload",
                        audio, originalName,
                        nullToEmpty(trackTitle), nullToEmpty(trackArtist), nullToEmpty(trackAlbum),
                        nullToEmpty(note), cookie, token);
                ok = true;
                message = "Запрос отправлен, ждёт подтверждения администратора";
            } catch (Exception error) {
                message = error.getMessage() == null || error.getMessage().isEmpty()
                        ? "Не удалось отправить запрос" : error.getMessage();
            }
            final boolean finalOk = ok;
            final String finalMessage = message;
            final JSONObject finalResponse = response;
            MAIN.post(() -> {
                if (callback != null) callback.onResult(finalOk, finalMessage, finalResponse);
            });
        }, "mymusic-library-request").start();
    }

    private static String readCookie(String url) {
        try {
            String cookie = CookieManager.getInstance().getCookie(url);
            return cookie == null ? "" : cookie;
        } catch (RuntimeException ignored) {
            return "";
        }
    }

    private static String trimSlash(String url) {
        String value = url == null ? "" : url.trim();
        while (value.endsWith("/")) value = value.substring(0, value.length() - 1);
        return value;
    }

    private static String nullToEmpty(String value) {
        return value == null ? "" : value;
    }

    private static String safeName(String name) {
        String base = name == null ? "track" : name.replace('\\', '/');
        int slash = base.lastIndexOf('/');
        if (slash >= 0) base = base.substring(slash + 1);
        base = base.replaceAll("[\\x00-\\x1f]", "").replaceAll("[^A-Za-z0-9._ \\-()\\[\\]+,]", "_").trim();
        if (base.isEmpty()) base = "track";
        return base;
    }

    private static String fetchDownloadToken(String base, String cookie) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(base + "/api/auth/download-token").openConnection();
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(8000);
            connection.setReadTimeout(10000);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("Content-Length", "2");
            if (cookie != null && !cookie.isEmpty()) connection.setRequestProperty("Cookie", cookie);
            connection.setDoOutput(true);
            connection.getOutputStream().write("{}".getBytes(StandardCharsets.UTF_8));
            int code = connection.getResponseCode();
            if (code < 200 || code >= 300) return "";
            JSONObject data = new JSONObject(readStream(connection.getInputStream()));
            return data.optString("token", "");
        } catch (Exception ignored) {
            return "";
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static JSONObject upload(String address, File file, String originalName,
                                     String title, String artist, String album, String note,
                                     String cookie, String token) throws Exception {
        String boundary = "----MyMusic" + System.currentTimeMillis();
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        try {
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(15000);
            connection.setReadTimeout(60000);
            connection.setDoOutput(true);
            connection.setUseCaches(false);
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
            connection.setRequestProperty("User-Agent", "MyMusicApp/1.0");
            if (cookie != null && !cookie.isEmpty()) connection.setRequestProperty("Cookie", cookie);
            if (token != null && !token.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + token);

            // Без chunked: считаем длину, чтобы не требовать временных файлов.
            byte[] preamble = buildPreamble(boundary, originalName, title, artist, album, note, file.getName());
            byte[] closing = ("\r\n--" + boundary + "--\r\n").getBytes(StandardCharsets.UTF_8);
            long fileLength = file.length();
            connection.setFixedLengthStreamingMode(preamble.length + fileLength + closing.length);

            try (OutputStream out = connection.getOutputStream()) {
                out.write(preamble);
                try (InputStream in = new FileInputStream(file)) {
                    byte[] buffer = new byte[64 * 1024];
                    int read;
                    while ((read = in.read(buffer)) != -1) out.write(buffer, 0, read);
                }
                out.write(closing);
                out.flush();
            }

            int code = connection.getResponseCode();
            String body = readStream(code >= 400 && connection.getErrorStream() != null
                    ? connection.getErrorStream() : connection.getInputStream());
            JSONObject json = body.isEmpty() ? new JSONObject() : new JSONObject(body);
            if (code < 200 || code >= 300) {
                String error = json.optString("error", "HTTP " + code);
                throw new IllegalStateException(error);
            }
            return json;
        } finally {
            connection.disconnect();
        }
    }

    private static byte[] buildPreamble(String boundary, String originalName,
                                        String title, String artist, String album, String note,
                                        String fallbackName) {
        StringBuilder sb = new StringBuilder();
        appendField(sb, boundary, "title", title);
        appendField(sb, boundary, "artist", artist);
        appendField(sb, boundary, "album", album);
        appendField(sb, boundary, "note", note);
        sb.append("--").append(boundary).append("\r\n");
        sb.append("Content-Disposition: form-data; name=\"file\"; filename=\"")
                .append(safeName(originalName.isEmpty() ? fallbackName : originalName)).append("\"\r\n");
        sb.append("Content-Type: application/octet-stream\r\n\r\n");
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    private static void appendField(StringBuilder sb, String boundary, String name, String value) {
        sb.append("--").append(boundary).append("\r\n");
        sb.append("Content-Disposition: form-data; name=\"").append(name).append("\"\r\n\r\n");
        sb.append(value == null ? "" : value.replace("\r", " ").replace("\n", " ")).append("\r\n");
    }

    private static String readStream(InputStream input) throws Exception {
        if (input == null) return "";
        try (InputStream in = input) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[16 * 1024];
            int read;
            while ((read = in.read(buffer)) != -1) out.write(buffer, 0, read);
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }
}
