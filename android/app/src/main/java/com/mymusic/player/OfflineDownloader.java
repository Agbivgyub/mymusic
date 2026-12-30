package com.mymusic.player;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ThreadFactory;

import android.webkit.CookieManager;

/**
 * Скачивает треки и обложки на телефон. Работает в фоне, поддерживает
 * докачку по Range и сообщает веб-интерфейсу о прогрессе.
 */
public final class OfflineDownloader {

    public interface Listener {
        void onDownloadsChanged();
    }

    private static OfflineDownloader instance;

    private final OfflineStore store;
    private final ExecutorService pool;
    private final Map<Long, Future<?>> jobs = new HashMap<>();
    private final Set<Long> cancelled = new HashSet<>();
    private volatile Listener listener;

    public static synchronized OfflineDownloader get(android.content.Context context) {
        if (instance == null) {
            instance = new OfflineDownloader(OfflineStore.get(context));
        }
        return instance;
    }

    /**
     * Сбрасывает загрузчик после смены папки (например, когда пользователь
     * выдал доступ к Music). Активные загрузки не трогаем — пусть закончатся.
     */
    public static synchronized boolean resetIfIdle() {
        if (instance == null) {
            return true;
        }
        synchronized (instance) {
            if (!instance.jobs.isEmpty()) {
                return false;
            }
        }
        instance = null;
        return true;
    }

    private OfflineDownloader(OfflineStore store) {
        this.store = store;
        this.pool = Executors.newFixedThreadPool(2, new ThreadFactory() {
            private int counter;

            @Override
            public Thread newThread(Runnable runnable) {
                Thread thread = new Thread(runnable, "mymusic-download-" + (++counter));
                thread.setDaemon(true);
                return thread;
            }
        });
    }

    public void setListener(Listener value) {
        listener = value;
    }

    public boolean isDownloading(long id) {
        synchronized (this) {
            return jobs.containsKey(id);
        }
    }

    public boolean isVideoDownloading(long id) {
        synchronized (this) {
            return jobs.containsKey(videoKey(id));
        }
    }

    /** Видео-задания живут в том же пуле, но под отдельными ключами. */
    private static long videoKey(long id) {
        // Audio ids are positive; negative keys keep the two job spaces apart.
        return -Math.abs(id);
    }

    public void download(JSONObject track) {
        if (enqueue(track)) {
            notifyChanged();
        }
    }

    /** Ставит в очередь сразу много треков: одна запись метаданных и одно обновление интерфейса. */
    public void downloadAll(JSONArray tracks) {
        boolean changed = false;
        store.beginBatch();
        try {
            // Один проход по локальной фонотеке вместо O(n²) проверок.
            java.util.Set<String> localKeys = store.doneNameKeys();
            for (int i = 0; i < tracks.length(); i += 1) {
                JSONObject track = tracks.optJSONObject(i);
                if (track == null) {
                    continue;
                }
                String key = OfflineStore.nameKey(
                        track.optString("artist", ""), track.optString("title", ""));
                if (!key.isEmpty() && localKeys.contains(key)) {
                    continue;
                }
                if (enqueue(track)) {
                    changed = true;
                    if (!key.isEmpty()) localKeys.add(key);
                }
            }
        } finally {
            store.endBatch();
        }
        if (changed) {
            notifyChanged();
        }
    }

    /** Ставит в очередь скачивание видео «на устройство». */
    public void downloadVideo(JSONObject video) {
        long id = video.optLong("id", 0);
        String url = video.optString("download_url", "");
        if (id <= 0 || url.isEmpty()) {
            return;
        }
        if (store.videoJson(id) != null) {
            return;
        }
        String ext = video.optString("ext", "mp4");
        if (ext.isEmpty()) {
            ext = "mp4";
        }
        synchronized (this) {
            long key = videoKey(id);
            if (jobs.containsKey(key)) {
                return;
            }
            if (!store.beginVideo(video, ext)) {
                return;
            }
            cancelled.remove(key);
            final String finalExt = ext;
            final String cookie = cookieFor(url);
            Future<?> future = pool.submit(
                    () -> runVideo(video, id, url, finalExt, cookie));
            jobs.put(key, future);
        }
        notifyChanged();
    }

    public void removeVideo(long id) {
        synchronized (this) {
            long key = videoKey(id);
            Future<?> future = jobs.remove(key);
            if (future != null) {
                cancelled.add(key);
                future.cancel(true);
            }
            store.removeVideo(id);
        }
        notifyChanged();
    }

    private void runVideo(JSONObject video, long id, String url, String ext,
                          String cookie) {
        File part = store.videoPartFile(id, ext);
        File target = store.videoTargetFile(id, ext);
        try {
            store.markVideoDownloading(id);
            notifyChanged();
            FetchResult result = fetch(url, cookie, "", part,
                    video.optLong("size", 0), videoKey(id), true, true);
            if (isCancelled(videoKey(id))) {
                //noinspection ResultOfMethodCallIgnored
                part.delete();
                return;
            }
            replace(part, target);
            if (isCancelled(videoKey(id)) || store.videoJson(id) == null) {
                //noinspection ResultOfMethodCallIgnored
                target.delete();
                return;
            }
            store.completeVideo(id, target.getName(), target.length(), result.mime);
        } catch (Exception error) {
            if (!isCancelled(videoKey(id))) {
                store.failVideo(id, describe(error));
            }
        } finally {
            synchronized (this) {
                jobs.remove(videoKey(id));
                cancelled.remove(videoKey(id));
            }
            notifyChanged();
        }
    }

    private boolean enqueue(JSONObject track) {
        long id = track.optLong("id", 0);
        String audioUrl = track.optString("audio_url", "");
        if (id <= 0 || audioUrl.isEmpty()) {
            return false;
        }
        if (store.isDone(id)) {
            return false;
        }
        String ext = track.optString("ext", "");
        if (ext.isEmpty()) {
            ext = extensionFromUrl(audioUrl);
        }
        if (ext.isEmpty()) {
            ext = "mp3";
        }

        synchronized (this) {
            if (jobs.containsKey(id)) {
                return false;
            }
            if (!store.begin(track, ext)) {
                return false;
            }
            cancelled.remove(id);
            final String finalExt = ext;
            // Cookie входа читаем сразу, на том же потоке, где пришёл вызов из
            // WebView. CookieManager не гарантирует работу из фонового потока
            // загрузки, а без cookie сервер отвечает 401.
            final String cookie = cookieFor(audioUrl);
            final String authToken = track.optString("download_token", "");
            Future<?> future = pool.submit(
                    () -> run(track, id, audioUrl, finalExt, cookie, authToken));
            jobs.put(id, future);
        }
        return true;
    }

    private static String cookieFor(String address) {
        try {
            String cookie = CookieManager.getInstance().getCookie(address);
            return cookie == null ? "" : cookie;
        } catch (RuntimeException ignored) {
            return "";
        }
    }

    public void remove(long id) {
        synchronized (this) {
            Future<?> future = jobs.remove(id);
            if (future != null) {
                cancelled.add(id);
                future.cancel(true);
            }
            store.remove(id);
        }
        notifyChanged();
    }

    public void removeAll() {
        synchronized (this) {
            // clearAll() очищает и аудио, и видео, поэтому отменяем все задания.
            for (Map.Entry<Long, Future<?>> entry : jobs.entrySet()) {
                cancelled.add(entry.getKey());
                entry.getValue().cancel(true);
            }
            jobs.clear();
            store.clearAll();
        }
        notifyChanged();
    }

    private void run(JSONObject track, long id, String audioUrl, String ext,
                     String cookie, String authToken) {
        File part = store.audioPartFile(id, ext);
        File audioTarget = store.audioTargetFile(id, ext);
        File coverTarget = null;
        String coverMime = "";
        try {
            store.markDownloading(id);
            notifyChanged();

            FetchResult audio = fetch(
                    audioUrl, cookie, authToken, part, track.optLong("file_size", 0), id, true);
            if (isCancelled(id)) {
                //noinspection ResultOfMethodCallIgnored
                part.delete();
                return;
            }
            replace(part, audioTarget);

            String coverUrl = track.optString("cover_url", "");
            if (!coverUrl.isEmpty()) {
                File coverPart = store.coverPartFile(id);
                coverTarget = store.coverTargetFile(id);
                try {
                    FetchResult cover = fetch(
                            coverUrl, cookie, authToken, coverPart, 0, 0, false);
                    replace(coverPart, coverTarget);
                    coverMime = cover.mime;
                } catch (Exception ignored) {
                    // Без обложки трек всё равно можно слушать.
                    //noinspection ResultOfMethodCallIgnored
                    coverPart.delete();
                    coverTarget = null;
                }
            }

            if (isCancelled(id) || store.entry(id) == null) {
                //noinspection ResultOfMethodCallIgnored
                audioTarget.delete();
                if (coverTarget != null) {
                    //noinspection ResultOfMethodCallIgnored
                    coverTarget.delete();
                }
                return;
            }

            store.complete(id, audioTarget.getName(),
                    coverTarget == null ? "" : coverTarget.getName(),
                    audioTarget.length(), audio.mime, coverMime);
        } catch (Exception error) {
            if (!isCancelled(id)) {
                store.fail(id, describe(error));
            }
        } finally {
            synchronized (this) {
                jobs.remove(id);
                cancelled.remove(id);
            }
            notifyChanged();
        }
    }

    private boolean isCancelled(long id) {
        synchronized (this) {
            return cancelled.contains(id) || Thread.currentThread().isInterrupted();
        }
    }

    private FetchResult fetch(String address, String cookie, String authToken,
                              File target, long hint, long id, boolean report)
            throws IOException {
        return fetch(address, cookie, authToken, target, hint, id, report, false);
    }

    private FetchResult fetch(String address, String cookie, String authToken,
                              File target, long hint, long id, boolean report,
                              boolean isVideo)
            throws IOException {
        File parent = target.getParentFile();
        if (parent != null) {
            //noinspection ResultOfMethodCallIgnored
            parent.mkdirs();
        }
        long existing = target.isFile() ? target.length() : 0;
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(address).openConnection();
            connection.setConnectTimeout(8000);
            connection.setReadTimeout(20000);
            connection.setInstanceFollowRedirects(true);
            connection.setRequestProperty("User-Agent", "MyMusicApp/1.0");
            connection.setRequestProperty("Accept-Encoding", "identity");
            if (cookie != null && !cookie.isEmpty()) {
                connection.setRequestProperty("Cookie", cookie);
            }
            if (authToken != null && !authToken.isEmpty()) {
                connection.setRequestProperty("Authorization", "Bearer " + authToken);
            }
            if (existing > 0) {
                connection.setRequestProperty("Range", "bytes=" + existing + "-");
            }

            int code = connection.getResponseCode();
            String mime = normalizeMime(connection.getContentType());
            if (code == 416 && existing > 0 && hint > 0 && existing >= hint) {
                return new FetchResult(mime, existing);
            }
            if (code != HttpURLConnection.HTTP_OK
                    && code != HttpURLConnection.HTTP_PARTIAL) {
                throw new IOException("HTTP " + code);
            }

            boolean append = code == HttpURLConnection.HTTP_PARTIAL && existing > 0;
            if (!append) {
                existing = 0;
            }
            long length = connection.getContentLengthLong();
            long total = length >= 0 ? existing + length : (hint > 0 ? hint : 0);

            long written = existing;
            long lastReport = 0;
            try (InputStream input = connection.getInputStream();
                 OutputStream output = new FileOutputStream(target, append)) {
                byte[] buffer = new byte[64 * 1024];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    if (isCancelled(id)) {
                        throw new IOException("Загрузка отменена");
                    }
                    output.write(buffer, 0, read);
                    written += read;
                    long now = System.currentTimeMillis();
                    if (report && now - lastReport > 600) {
                        lastReport = now;
                        if (isVideo) {
                            store.setVideoProgress(id, written, total);
                        } else {
                            store.setProgress(id, written, total);
                        }
                        notifyChanged();
                    }
                }
                output.flush();
            }

            if (length >= 0 && target.length() < existing + length) {
                throw new IOException("Файл скачался не полностью");
            }
            if (report) {
                if (isVideo) {
                    store.setVideoProgress(id, target.length(), total > 0 ? total : target.length());
                } else {
                    store.setProgress(id, target.length(), total > 0 ? total : target.length());
                }
            }
            return new FetchResult(mime, target.length());
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static void replace(File source, File target) throws IOException {
        //noinspection ResultOfMethodCallIgnored
        target.delete();
        if (!source.renameTo(target)) {
            try (InputStream input = new java.io.FileInputStream(source);
                 OutputStream output = new FileOutputStream(target)) {
                byte[] buffer = new byte[64 * 1024];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    output.write(buffer, 0, read);
                }
            }
            //noinspection ResultOfMethodCallIgnored
            source.delete();
        }
    }

    private static String normalizeMime(String value) {
        if (value == null) {
            return "";
        }
        int semicolon = value.indexOf(';');
        return (semicolon >= 0 ? value.substring(0, semicolon) : value).trim().toLowerCase();
    }

    private static String extensionFromUrl(String address) {
        try {
            String path = new URL(address).getPath();
            int dot = path.lastIndexOf('.');
            if (dot >= 0 && dot < path.length() - 1) {
                String ext = path.substring(dot + 1).toLowerCase().replaceAll("[^a-z0-9]", "");
                if (!ext.isEmpty() && ext.length() <= 5) {
                    return ext;
                }
            }
        } catch (Exception ignored) {
            // ignore
        }
        return "";
    }

    private static String describe(Exception error) {
        if (error instanceof UnknownHostException) {
            return "Сервер не найден";
        }
        if (error instanceof SocketTimeoutException) {
            return "Сервер не отвечает";
        }
        String message = error.getMessage();
        if (message != null && message.startsWith("HTTP 401")) {
            return "Нужно войти в аккаунт MyMusic";
        }
        if (message != null && message.startsWith("HTTP 403")) {
            return "Сервер отклонил запрос — войдите заново";
        }
        if (message != null && message.startsWith("HTTP 404")) {
            return "Файл не найден на сервере";
        }
        if (message != null && message.startsWith("HTTP ")) {
            return "Сервер вернул ошибку " + message.substring(5);
        }
        return message == null || message.isEmpty() ? "Не удалось скачать файл" : message;
    }

    private void notifyChanged() {
        Listener current = listener;
        if (current != null) {
            try {
                current.onDownloadsChanged();
            } catch (Exception ignored) {
                // Activity уже закрылась.
            }
        }
    }

    private static final class FetchResult {
        final String mime;
        final long bytes;

        FetchResult(String mime, long bytes) {
            this.mime = mime == null ? "" : mime;
            this.bytes = bytes;
        }
    }
}
