package com.mymusic.player;

import android.content.Context;
import android.content.res.AssetManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * Небольшой локальный HTTP-сервер для офлайн-режима.
 *
 * Он отдаёт тот же веб-интерфейс (из assets), но данные и аудио берёт из
 * OfflineStore. Благодаря HTTP Range перемотка скачанных треков работает
 * так же, как у сервера на компьютере.
 */
public final class OfflineServer {

    private final Context context;
    private final OfflineStore store;
    private final Object state = new Object();

    private ServerSocket serverSocket;
    private ExecutorService clients;
    private Thread acceptThread;
    private String baseUrl;
    private volatile boolean running;

    public OfflineServer(Context context, OfflineStore store) {
        this.context = context.getApplicationContext();
        this.store = store;
    }

    public String start() throws IOException {
        synchronized (state) {
            if (running && baseUrl != null) {
                return baseUrl;
            }
            serverSocket = new ServerSocket(0, 40, InetAddress.getByName("127.0.0.1"));
            baseUrl = "http://127.0.0.1:" + serverSocket.getLocalPort();
            running = true;
            clients = Executors.newCachedThreadPool(new ThreadFactory() {
                private int counter;

                @Override
                public Thread newThread(Runnable runnable) {
                    Thread thread = new Thread(runnable, "mymusic-offline-http-" + (++counter));
                    thread.setDaemon(true);
                    return thread;
                }
            });
            acceptThread = new Thread(this::acceptLoop, "mymusic-offline-http");
            acceptThread.setDaemon(true);
            acceptThread.start();
            return baseUrl;
        }
    }

    public String baseUrl() {
        return baseUrl;
    }

    public boolean isRunning() {
        return running;
    }

    public void stop() {
        synchronized (state) {
            running = false;
            if (serverSocket != null) {
                try {
                    serverSocket.close();
                } catch (IOException ignored) {
                    // ignore
                }
                serverSocket = null;
            }
            if (clients != null) {
                clients.shutdownNow();
                clients = null;
            }
        }
    }

    private void acceptLoop() {
        while (running) {
            ServerSocket listener = serverSocket;
            if (listener == null) {
                return;
            }
            try {
                Socket socket = listener.accept();
                ExecutorService pool = clients;
                if (pool == null) {
                    socket.close();
                    return;
                }
                pool.execute(() -> handle(socket));
            } catch (IOException error) {
                // Сокет закрылся при остановке или сервер ещё не готов.
                if (!running) {
                    return;
                }
            } catch (Exception error) {
                // Не даём этому потоку упасть вместе с приложением.
                if (!running) {
                    return;
                }
            }
        }
    }

    private void handle(Socket socket) {
        try (Socket client = socket) {
            client.setSoTimeout(20000);
            Request request = readRequest(client.getInputStream());
            if (request == null) {
                return;
            }
            Response response;
            try {
                response = route(request);
            } catch (Exception error) {
                response = json(500, "Ошибка офлайн-сервера: " + error.getMessage());
            }
            writeResponse(client.getOutputStream(), request, response);
        } catch (Exception ignored) {
            // Браузер закрыл соединение — это нормально для аудиопотока.
        }
    }

    /* ------------------------------------------------------------------ */
    /* HTTP                                                               */
    /* ------------------------------------------------------------------ */

    private static Request readRequest(InputStream input) throws IOException {
        ByteArrayOutputStream header = new ByteArrayOutputStream();
        int state = 0;
        int value;
        while ((value = input.read()) != -1) {
            header.write(value);
            if ((state == 0 || state == 2) && value == '\r') {
                state += 1;
            } else if ((state == 1 || state == 3) && value == '\n') {
                state += 1;
            } else {
                state = value == '\r' ? 1 : 0;
            }
            if (state == 4) {
                break;
            }
            if (header.size() > 64 * 1024) {
                throw new IOException("Слишком длинный заголовок");
            }
        }
        if (header.size() == 0) {
            return null;
        }
        String text = new String(header.toByteArray(), StandardCharsets.ISO_8859_1);
        String[] lines = text.split("\r\n");
        String[] first = lines.length == 0 ? new String[0] : lines[0].trim().split("\\s+");
        if (first.length < 2) {
            return null;
        }
        Request request = new Request();
        request.method = first[0].toUpperCase();
        String target = first[1];
        int question = target.indexOf('?');
        String rawPath = question >= 0 ? target.substring(0, question) : target;
        String rawQuery = question >= 0 ? target.substring(question + 1) : "";
        try {
            request.path = URLDecoder.decode(rawPath, "UTF-8");
        } catch (IllegalArgumentException error) {
            request.path = rawPath;
        }
        request.query = parseQuery(rawQuery);
        for (int i = 1; i < lines.length; i += 1) {
            int colon = lines[i].indexOf(':');
            if (colon > 0) {
                request.headers.put(
                        lines[i].substring(0, colon).trim().toLowerCase(),
                        lines[i].substring(colon + 1).trim());
            }
        }
        int length = 0;
        try {
            length = Integer.parseInt(request.headers.getOrDefault("content-length", "0"));
        } catch (NumberFormatException ignored) {
            length = 0;
        }
        if (length > 0) {
            request.body = readExactly(input, Math.min(length, 16 * 1024 * 1024));
        }
        return request;
    }

    private static byte[] readExactly(InputStream input, int length) throws IOException {
        byte[] data = new byte[length];
        int offset = 0;
        while (offset < length) {
            int read = input.read(data, offset, length - offset);
            if (read == -1) {
                break;
            }
            offset += read;
        }
        if (offset == length) {
            return data;
        }
        byte[] shorter = new byte[offset];
        System.arraycopy(data, 0, shorter, 0, offset);
        return shorter;
    }

    private static Map<String, String> parseQuery(String raw) {
        Map<String, String> query = new LinkedHashMap<>();
        if (raw == null || raw.isEmpty()) {
            return query;
        }
        for (String pair : raw.split("&")) {
            if (pair.isEmpty()) {
                continue;
            }
            int equals = pair.indexOf('=');
            String key = equals >= 0 ? pair.substring(0, equals) : pair;
            String value = equals >= 0 ? pair.substring(equals + 1) : "";
            try {
                key = URLDecoder.decode(key, "UTF-8");
                value = URLDecoder.decode(value, "UTF-8");
            } catch (Exception ignored) {
                // оставляем как есть
            }
            if (!query.containsKey(key)) {
                query.put(key, value);
            }
        }
        return query;
    }

    private static void writeResponse(OutputStream output, Request request, Response response)
            throws IOException {
        long length;
        if (response.bytes != null) {
            length = response.bytes.length;
        } else if (response.file != null) {
            length = response.end - response.start + 1;
        } else {
            length = 0;
        }

        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 ").append(response.status).append(' ')
                .append(reason(response.status)).append("\r\n");
        head.append("Connection: close\r\n");
        head.append("Content-Type: ").append(response.contentType).append("\r\n");
        head.append("Content-Length: ").append(length).append("\r\n");
        if (response.file != null) {
            head.append("Accept-Ranges: bytes\r\n");
            if (response.status == 206) {
                head.append("Content-Range: bytes ").append(response.start).append('-')
                        .append(response.end).append('/').append(response.total).append("\r\n");
            }
        }
        head.append("Cache-Control: ").append(response.cacheControl).append("\r\n");
        for (Map.Entry<String, String> header : response.headers.entrySet()) {
            head.append(header.getKey()).append(": ").append(header.getValue()).append("\r\n");
        }
        head.append("\r\n");
        output.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));

        if ("HEAD".equals(request.method)) {
            output.flush();
            return;
        }
        if (response.bytes != null) {
            output.write(response.bytes);
        } else if (response.file != null) {
            try (FileInputStream file = new FileInputStream(response.file)) {
                skipFully(file, response.start);
                copy(file, output, length);
            }
        }
        output.flush();
    }

    private static void skipFully(InputStream input, long bytes) throws IOException {
        long left = bytes;
        while (left > 0) {
            long skipped = input.skip(left);
            if (skipped <= 0) {
                if (input.read() == -1) {
                    break;
                }
                left -= 1;
            } else {
                left -= skipped;
            }
        }
    }

    private static void copy(InputStream input, OutputStream output, long bytes) throws IOException {
        byte[] buffer = new byte[64 * 1024];
        long left = bytes;
        while (left > 0) {
            int read = input.read(buffer, 0, (int) Math.min(buffer.length, left));
            if (read == -1) {
                break;
            }
            output.write(buffer, 0, read);
            left -= read;
        }
    }

    private static String reason(int status) {
        switch (status) {
            case 200:
                return "OK";
            case 206:
                return "Partial Content";
            case 400:
                return "Bad Request";
            case 404:
                return "Not Found";
            case 405:
                return "Method Not Allowed";
            case 416:
                return "Range Not Satisfiable";
            default:
                return "Internal Server Error";
        }
    }

    /* ------------------------------------------------------------------ */
    /* маршруты                                                           */
    /* ------------------------------------------------------------------ */

    private Response route(Request request) throws Exception {
        String path = request.path;
        if ("/".equals(path) || "/index.html".equals(path)) {
            return asset("web/index.html", "text/html; charset=utf-8");
        }
        if ("/app.js".equals(path)) {
            return asset("web/app.js", "text/javascript; charset=utf-8");
        }
        if ("/style.css".equals(path)) {
            return asset("web/style.css", "text/css; charset=utf-8");
        }
        if (!path.startsWith("/api/")) {
            return json(404, "not found");
        }
        if ("POST".equals(request.method)) {
            return apiPost(request);
        }
        if ("DELETE".equals(request.method)) {
            return apiDelete(request);
        }
        if (!"GET".equals(request.method) && !"HEAD".equals(request.method)) {
            return json(405, "method not allowed");
        }
        return apiGet(request);
    }

    private Response apiGet(Request request) throws Exception {
        String path = request.path;
        if ("/api/bootstrap".equals(path)) {
            return json(bootstrap());
        }
        if ("/api/tracks".equals(path)) {
            return json(tracks(request.query));
        }
        if (path.startsWith("/api/tracks/")) {
            return json(trackDetails(idFromPath(path)));
        }
        if ("/api/wave".equals(path)) {
            return json(wave(request.query));
        }
        if ("/api/wave/filters".equals(path)) {
            return json(waveFilters());
        }
        if ("/api/collection".equals(path) || path.startsWith("/api/collection/")) {
            String key = path.startsWith("/api/collection/")
                    ? path.substring("/api/collection/".length())
                    : request.query.getOrDefault("key", "");
            return json(collection(key));
        }
        if ("/api/scan".equals(path)) {
            return json(new JSONObject().put("scan", scanState()));
        }
        if (path.startsWith("/api/cover/")) {
            return cover(path.substring("/api/cover/".length()));
        }
        if (path.startsWith("/api/audio/")) {
            return audio(request, idFromPath(path));
        }
        if ("/api/videos".equals(path)) {
            JSONArray videos = new JSONArray();
            for (JSONObject video : store.doneVideos()) {
                videos.put(video);
            }
            return json(new JSONObject().put("videos", videos));
        }
        if (path.startsWith("/api/videos/")) {
            JSONObject video = store.videoJson(idFromPath(path));
            return video == null ? json(404, "video not found")
                    : json(new JSONObject().put("video", video));
        }
        if (path.startsWith("/api/video/")) {
            return video(request, idFromPath(path));
        }
        return json(404, "not found");
    }

    private Response apiDelete(Request request) throws Exception {
        String path = request.path;
        if (path.startsWith("/api/videos/")) {
            long id = idFromPath(path);
            store.removeVideo(id);
            return json(new JSONObject().put("ok", true));
        }
        return json(404, "not found");
    }

    private Response apiPost(Request request) throws Exception {
        JSONObject body = request.body == null || request.body.length == 0
                ? new JSONObject()
                : new JSONObject(new String(request.body, StandardCharsets.UTF_8));
        if ("/api/like".equals(request.path)) {
            long id = body.optLong("id", 0);
            boolean liked = body.optBoolean("liked", false);
            // Помечаем как dirty, чтобы онлайн-режим отправил лайк на сервер при подключении.
            store.setLiked(id, liked, true);
            return json(new JSONObject().put("ok", true).put("id", id).put("liked", liked));
        }
        if ("/api/dislike".equals(request.path)) {
            long id = body.optLong("id", 0);
            boolean disliked = body.optBoolean("disliked", false);
            store.setDisliked(id, disliked, true);
            return json(new JSONObject().put("ok", true).put("id", id).put("disliked", disliked));
        }
        if ("/api/play".equals(request.path)) {
            long id = body.optLong("id", 0);
            if (body.optBoolean("finish", false)) {
                store.finishPlay(id, body.optBoolean("completed", false));
            } else {
                store.recordPlay(id);
            }
            return json(new JSONObject().put("ok", true));
        }
        if ("/api/skip".equals(request.path)) {
            store.recordSkip(body.optLong("id", 0));
            return json(new JSONObject().put("ok", true));
        }
        if ("/api/scan".equals(request.path)) {
            return json(new JSONObject().put("started", false).put("scan", scanState()));
        }
        if (request.path.startsWith("/api/video/")
                && request.path.endsWith("/play")) {
            String tail = request.path.substring("/api/video/".length(),
                    request.path.length() - "/play".length());
            try {
                store.recordVideoPlay(Long.parseLong(tail));
                return json(new JSONObject().put("ok", true));
            } catch (NumberFormatException ignored) {
                return json(404, "video not found");
            }
        }
        return json(404, "not found");
    }

    private JSONObject scanState() throws Exception {
        int total = store.doneCount();
        return new JSONObject()
                .put("running", false)
                .put("phase", "done")
                .put("total", total)
                .put("done", total)
                .put("analyzed", total)
                .put("added", 0)
                .put("removed", 0)
                .put("seconds", 0);
    }

    private JSONObject bootstrap() throws Exception {
        List<JSONObject> entries = store.doneTracks();
        List<JSONObject> tracks = new ArrayList<>();
        for (JSONObject entry : entries) {
            tracks.add(serialize(entry));
        }

        List<JSONObject> liked = new ArrayList<>();
        List<JSONObject> played = new ArrayList<>();
        Map<String, List<JSONObject>> artistGroups = new LinkedHashMap<>();
        Map<String, List<JSONObject>> genreGroups = new LinkedHashMap<>();
        for (JSONObject track : tracks) {
            if (track.optBoolean("liked", false)) {
                liked.add(track);
            }
            if (track.optDouble("last_played", 0) > 0) {
                played.add(track);
            }
            String artist = track.optString("artist", "").trim();
            if (artist.isEmpty()) {
                artist = "Неизвестный исполнитель";
            }
            artistGroups.computeIfAbsent(artist, key -> new ArrayList<>()).add(track);

            String genre = track.optString("genre", "");
            int comma = genre.indexOf(',');
            if (comma >= 0) {
                genre = genre.substring(0, comma);
            }
            genre = genre.trim();
            if (!genre.isEmpty()) {
                genreGroups.computeIfAbsent(genre, key -> new ArrayList<>()).add(track);
            }
        }

        played.sort((left, right) -> Double.compare(
                right.optDouble("last_played", 0), left.optDouble("last_played", 0)));

        List<JSONObject> collections = new ArrayList<>();
        List<JSONObject> newest = new ArrayList<>(tracks);
        newest.sort((left, right) -> Double.compare(
                right.optDouble("added_at", 0), left.optDouble("added_at", 0)));
        if (newest.size() > 20) newest = new ArrayList<>(newest.subList(0, 20));
        collections.add(collectionPayload("new", "Новое",
                "Последние " + newest.size() + " новых треков — оцените, что нравится", newest, 4));
        collections.add(collectionPayload("offline:all", "Скачанное",
                "Музыка на телефоне — доступна без сервера", tracks, 4));
        if (!liked.isEmpty()) {
            collections.add(collectionPayload("offline:liked", "Любимое офлайн",
                    "Лайки, сохранённые на телефоне", liked, 4));
        }

        List<JSONObject> genres = new ArrayList<>();
        for (Map.Entry<String, List<JSONObject>> group : genreGroups.entrySet()) {
            genres.add(collectionPayload("genre:" + group.getKey(), group.getKey(),
                    "Скачанные треки этого жанра", group.getValue(), 4));
        }
        genres.sort((left, right) -> Integer.compare(
                right.optInt("count", 0), left.optInt("count", 0)));
        if (genres.size() > 8) {
            genres = new ArrayList<>(genres.subList(0, 8));
        }

        List<JSONObject> artists = new ArrayList<>();
        for (Map.Entry<String, List<JSONObject>> group : artistGroups.entrySet()) {
            String cover = "";
            for (JSONObject track : group.getValue()) {
                if (!track.optString("cover_url", "").isEmpty()) {
                    cover = track.optString("cover_url", "");
                    break;
                }
            }
            artists.add(new JSONObject()
                    .put("name", group.getKey())
                    .put("count", group.getValue().size())
                    .put("cover_url", cover));
        }
        artists.sort((left, right) -> Integer.compare(
                right.optInt("count", 0), left.optInt("count", 0)));
        if (artists.size() > 12) {
            artists = new ArrayList<>(artists.subList(0, 12));
        }

        List<JSONObject> recentEntries = new ArrayList<>(entries);
        recentEntries.sort((left, right) -> Double.compare(
                right.optDouble("added_at", 0), left.optDouble("added_at", 0)));
        List<JSONObject> recent = new ArrayList<>();
        for (JSONObject entry : recentEntries) {
            if (recent.size() >= 12) {
                break;
            }
            recent.add(serialize(entry));
        }

        List<JSONObject> continuation = new ArrayList<>();
        if (!played.isEmpty()) {
            for (JSONObject track : played) {
                if (continuation.size() >= 10) {
                    break;
                }
                continuation.add(summarize(track));
            }
        } else {
            for (int i = 0; i < recent.size() && i < 6; i += 1) {
                continuation.add(summarize(recent.get(i)));
            }
        }

        JSONArray likedIds = new JSONArray();
        JSONArray dislikedIds = new JSONArray();
        for (JSONObject track : tracks) {
            if (track.optBoolean("liked", false)) likedIds.put(track.optLong("id"));
            if (track.optBoolean("disliked", false)) dislikedIds.put(track.optLong("id"));
        }

        return new JSONObject()
                .put("library", "Память телефона · офлайн")
                .put("tracks_count", tracks.size())
                .put("analyzed_count", tracks.size())
                .put("liked_count", liked.size())
                .put("scan", scanState())
                .put("collections", new JSONArray(collections))
                .put("genres", new JSONArray(genres))
                .put("recent", new JSONArray(recent))
                .put("artists", new JSONArray(artists))
                .put("liked_ids", likedIds)
                .put("disliked_ids", dislikedIds)
                .put("continuation", new JSONArray(continuation))
                .put("videos_count", store.videoCount())
                .put("offline", true);
    }

    private JSONObject tracks(Map<String, String> query) throws Exception {
        String q = query.getOrDefault("q", "").trim().toLowerCase();
        String artist = query.getOrDefault("artist", "");
        String album = query.getOrDefault("album", "");
        boolean likedOnly = "1".equals(query.getOrDefault("liked", ""));

        JSONArray result = new JSONArray();
        for (JSONObject entry : store.doneTracks()) {
            JSONObject track = serialize(entry);
            if (likedOnly && !track.optBoolean("liked", false)) {
                continue;
            }
            if (!artist.isEmpty() && !artist.equalsIgnoreCase(track.optString("artist", ""))) {
                continue;
            }
            if (!album.isEmpty() && !album.equalsIgnoreCase(track.optString("album", ""))) {
                continue;
            }
            if (!q.isEmpty()) {
                String haystack = (track.optString("title", "") + " "
                        + track.optString("artist", "") + " "
                        + track.optString("album", "") + " "
                        + track.optString("genre", "")).toLowerCase();
                if (!haystack.contains(q)) {
                    continue;
                }
            }
            result.put(track);
        }
        return new JSONObject().put("tracks", result).put("count", result.length());
    }

    private JSONObject trackDetails(long id) throws Exception {
        JSONObject entry = findEntry(id);
        if (entry == null) {
            return new JSONObject().put("error", "track not found");
        }
        JSONObject track = serialize(entry);
        List<JSONObject> similar = new ArrayList<>();
        for (JSONObject other : store.doneTracks()) {
            if (other.optLong("id", 0) == id) {
                continue;
            }
            similar.add(serialize(other));
            if (similar.size() >= 12) {
                break;
            }
        }
        return new JSONObject().put("track", track).put("similar", new JSONArray(similar));
    }

    private JSONObject wave(Map<String, String> query) throws Exception {
        int limit = 20;
        try {
            limit = Math.min(50, Math.max(1, Integer.parseInt(query.getOrDefault("limit", "20"))));
        } catch (NumberFormatException ignored) {
            limit = 20;
        }
        Set<Long> exclude = new HashSet<>();
        for (String value : query.getOrDefault("exclude", "").split("[,\\s]+")) {
            try {
                exclude.add(Long.parseLong(value.trim()));
            } catch (NumberFormatException ignored) {
                // ignore
            }
        }
        Set<String> excludedArtists = lowerList(query.get("not_artists"));
        Set<String> excludedGenres = lowerList(query.get("not_genres"));
        long seedId = 0;
        try {
            seedId = Long.parseLong(query.getOrDefault("seed", "0"));
        } catch (NumberFormatException ignored) {
            seedId = 0;
        }

        List<JSONObject> candidates = new ArrayList<>();
        for (JSONObject entry : store.doneTracks()) {
            long id = entry.optLong("id", 0);
            if (exclude.contains(id) || id == seedId) {
                continue;
            }
            if (!excludedArtists.isEmpty()
                    && excludedArtists.contains(
                    entry.optString("artist", "").trim().toLowerCase(Locale.ROOT))) {
                continue;
            }
            if (!excludedGenres.isEmpty() && hasExcludedGenre(entry, excludedGenres)) {
                continue;
            }
            candidates.add(entry);
        }
        if (candidates.isEmpty()) {
            return new JSONObject().put("seed", JSONObject.NULL).put("tracks", new JSONArray());
        }
        JSONObject seed = seedId > 0 ? findEntry(seedId) : null;
        if (seed != null) {
            final JSONObject reference = seed;
            candidates.sort((left, right) -> Double.compare(
                    similarity(reference, left) / affinity(left),
                    similarity(reference, right) / affinity(right)));
        } else {
            final Map<JSONObject, Double> keys = new HashMap<>();
            for (JSONObject candidate : candidates) {
                double w = Math.max(0.15, affinity(candidate));
                keys.put(candidate, Math.pow(Math.random(), 1.0 / w));
            }
            candidates.sort((left, right) -> Double.compare(
                    keys.get(right), keys.get(left)));
        }

        JSONArray tracks = new JSONArray();
        for (JSONObject entry : candidates) {
            if (tracks.length() >= limit) {
                break;
            }
            tracks.put(serialize(entry));
        }
        return new JSONObject()
                .put("seed", seedId > 0 ? seedId : JSONObject.NULL)
                .put("tracks", tracks);
    }

    /** Список из query: JSON-массив или строка через запятую. */
    private static Set<String> lowerList(String raw) {
        Set<String> out = new HashSet<>();
        if (raw == null || raw.trim().isEmpty()) {
            return out;
        }
        try {
            JSONArray array = new JSONArray(raw);
            for (int i = 0; i < array.length(); i += 1) {
                String value = array.optString(i, "").trim();
                if (!value.isEmpty()) {
                    out.add(value.toLowerCase(Locale.ROOT));
                }
            }
            return out;
        } catch (Exception ignored) {
            // Старый клиент мог прислать просто строку через запятую.
        }
        for (String part : raw.split(",")) {
            String value = part.trim();
            if (!value.isEmpty()) {
                out.add(value.toLowerCase(Locale.ROOT));
            }
        }
        return out;
    }

    private static boolean hasExcludedGenre(JSONObject entry, Set<String> excluded) {
        for (String part : entry.optString("genre", "").split("[,;/]")) {
            String name = part.trim().toLowerCase(Locale.ROOT);
            if (!name.isEmpty() && excluded.contains(name)) {
                return true;
            }
        }
        return false;
    }

    /** Все исполнители и жанры скачанной музыки для фильтра волны. */
    private JSONObject waveFilters() throws Exception {
        Map<String, Integer> artistCounts = new HashMap<>();
        Map<String, String> artistNames = new HashMap<>();
        Map<String, Integer> genreCounts = new HashMap<>();
        Map<String, String> genreNames = new HashMap<>();
        for (JSONObject entry : store.doneTracks()) {
            String artist = entry.optString("artist", "").trim();
            if (!artist.isEmpty()) {
                String key = artist.toLowerCase(Locale.ROOT);
                artistNames.putIfAbsent(key, artist);
                artistCounts.put(key, artistCounts.getOrDefault(key, 0) + 1);
            }
            Set<String> seen = new HashSet<>();
            for (String part : entry.optString("genre", "").split("[,;/]")) {
                String name = part.trim();
                String key = name.toLowerCase(Locale.ROOT);
                if (name.isEmpty() || !seen.add(key)) {
                    continue;
                }
                genreNames.putIfAbsent(key, name);
                genreCounts.put(key, genreCounts.getOrDefault(key, 0) + 1);
            }
        }
        return new JSONObject()
                .put("artists", countArray(artistCounts, artistNames))
                .put("genres", countArray(genreCounts, genreNames));
    }

    private static JSONArray countArray(Map<String, Integer> counts, Map<String, String> names)
            throws Exception {
        List<JSONObject> items = new ArrayList<>();
        for (Map.Entry<String, Integer> entry : counts.entrySet()) {
            items.add(new JSONObject()
                    .put("name", names.getOrDefault(entry.getKey(), entry.getKey()))
                    .put("count", entry.getValue()));
        }
        items.sort((left, right) -> {
            int byCount = Integer.compare(
                    right.optInt("count", 0), left.optInt("count", 0));
            if (byCount != 0) {
                return byCount;
            }
            return left.optString("name", "").compareToIgnoreCase(
                    right.optString("name", ""));
        });
        return new JSONArray(items);
    }

    private static double affinity(JSONObject entry) {
        long plays = entry.optLong("play_count", 0);
        long completed = entry.optLong("completed_plays", 0);
        long skips = entry.optLong("skip_count", 0);
        double confidence = plays <= 0 ? 0.1 : Math.min(1.0, 0.2 * plays);
        double explicit = (entry.optBoolean("liked", false) ? 1.0 : 0.0)
                - (entry.optBoolean("disliked", false) ? 1.0 : 0.0);
        double implicit = plays > 0 ? (double) completed / plays - (double) skips / (plays + skips) * 0.5 : 0.0;
        double rep = Math.max(-1.0, Math.min(1.0, (explicit * 0.7 + implicit * 0.3) * confidence));
        return rep >= 0 ? 1.0 + 0.5 * rep : Math.max(0.15, 1.0 + 0.85 * rep);
    }

    private static double similarity(JSONObject seed, JSONObject candidate) {
        double bpmDiff = Math.abs(seed.optDouble("bpm", 0) - candidate.optDouble("bpm", 0));
        if (bpmDiff > 100) {
            bpmDiff = 100;
        }
        double energyDiff = Math.abs(
                seed.optDouble("energy", 0) - candidate.optDouble("energy", 0)) * 100;
        double valenceDiff = Math.abs(
                seed.optDouble("valence", 0) - candidate.optDouble("valence", 0)) * 60;
        return bpmDiff + energyDiff + valenceDiff;
    }

    private JSONObject collection(String key) throws Exception {
        if (key == null || key.isEmpty()) {
            return new JSONObject().put("error", "collection not found");
        }
        List<JSONObject> selected = new ArrayList<>();
        String title = "Скачанное";
        String description = "Музыка на телефоне";
        if ("new".equals(key)) {
            title = "Новое";
            description = "Последние добавленные треки — оцените, что нравится";
            selected = new ArrayList<>(store.doneTracks());
            selected.sort((left, right) -> Double.compare(
                    right.optDouble("added_at", 0), left.optDouble("added_at", 0)));
            if (selected.size() > 20) selected = new ArrayList<>(selected.subList(0, 20));
        } else if ("offline:all".equals(key)) {
            selected = store.doneTracks();
        } else if ("offline:liked".equals(key)) {
            title = "Любимое офлайн";
            description = "Лайки, сохранённые на телефоне";
            for (JSONObject entry : store.doneTracks()) {
                if (entry.optBoolean("liked", false)) {
                    selected.add(entry);
                }
            }
        } else if (key.startsWith("genre:")) {
            title = key.substring("genre:".length());
            description = "Скачанные треки этого жанра";
            for (JSONObject entry : store.doneTracks()) {
                String genre = entry.optString("genre", "");
                int comma = genre.indexOf(',');
                if (comma >= 0) {
                    genre = genre.substring(0, comma);
                }
                if (genre.trim().equalsIgnoreCase(title)) {
                    selected.add(entry);
                }
            }
        } else {
            return new JSONObject().put("error", "collection not found");
        }

        List<JSONObject> tracks = new ArrayList<>();
        for (JSONObject entry : selected) {
            tracks.add(serialize(entry));
        }
        JSONObject payload = collectionPayload(key, title, description, tracks,
                Math.max(1, tracks.size()));
        return new JSONObject()
                .put("collection", payload)
                .put("tracks", new JSONArray(tracks));
    }

    private static JSONObject collectionPayload(String key, String title, String description,
                                                List<JSONObject> tracks, int idLimit)
            throws Exception {
        JSONArray ids = new JSONArray();
        List<String> covers = new ArrayList<>();
        for (JSONObject track : tracks) {
            if (ids.length() < idLimit) {
                ids.put(track.optLong("id"));
            }
            String cover = track.optString("cover_url", "");
            if (!cover.isEmpty() && !covers.contains(cover) && covers.size() < 4) {
                covers.add(cover);
            }
        }
        return new JSONObject()
                .put("key", key)
                .put("title", title)
                .put("description", description)
                .put("count", tracks.size())
                .put("covers", new JSONArray(covers))
                .put("track_ids", ids);
    }

    private JSONObject serialize(JSONObject entry) throws Exception {
        JSONObject track = new JSONObject();
        String[] fields = {
                "id", "title", "artist", "album", "album_artist", "genre", "year",
                "track_no", "disc_no", "duration", "bpm", "energy", "danceability",
                "valence", "brightness", "loudness", "key_index", "key_mode", "key",
                "play_count", "completed_plays", "last_played", "skip_count", "added_at",
        };
        for (String field : fields) {
            if (entry.has(field)) {
                track.put(field, entry.opt(field));
            }
        }
        String cover = entry.optString("cover_file", "");
        track.put("cover_url", cover.isEmpty() ? "" : "/api/cover/" + cover);
        track.put("audio_url", "/api/audio/" + entry.optLong("id", 0));
        track.put("liked", entry.optBoolean("liked", false));
        track.put("disliked", entry.optBoolean("disliked", false));
        track.put("ext", entry.optString("ext", ""));
        track.put("file_size", entry.optLong("bytes", entry.optLong("downloaded", 0)));
        track.put("offline", true);
        return track;
    }

    private static JSONObject summarize(JSONObject track) throws Exception {
        return new JSONObject()
                .put("id", track.optLong("id", 0))
                .put("title", track.optString("title", ""))
                .put("artist", track.optString("artist", ""))
                .put("album", track.optString("album", ""))
                .put("duration", track.optDouble("duration", 0))
                .put("cover_url", track.optString("cover_url", ""))
                .put("audio_url", track.optString("audio_url", ""))
                .put("liked", track.optBoolean("liked", false))
                .put("disliked", track.optBoolean("disliked", false));
    }

    private JSONObject findEntry(long id) {
        if (id == 0) {
            return null;
        }
        JSONObject entry = store.entry(id);
        return entry != null && "done".equals(entry.optString("status")) ? entry : null;
    }

    /* ------------------------------------------------------------------ */
    /* файлы                                                              */
    /* ------------------------------------------------------------------ */

    private Response asset(String name, String mime) {
        try (InputStream input = context.getAssets().open(name, AssetManager.ACCESS_STREAMING)) {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[16 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) {
                output.write(buffer, 0, read);
            }
            Response response = new Response();
            response.status = 200;
            response.contentType = mime;
            response.bytes = output.toByteArray();
            response.cacheControl = "no-cache";
            return response;
        } catch (IOException error) {
            return json(404, "not found");
        }
    }

    private Response cover(String name) throws Exception {
        String clean = name;
        int slash = clean.lastIndexOf('/');
        if (slash >= 0) {
            clean = clean.substring(slash + 1);
        }
        int dot = clean.indexOf('.');
        long id;
        try {
            id = Long.parseLong(dot > 0 ? clean.substring(0, dot) : clean);
        } catch (NumberFormatException error) {
            return json(404, "cover not found");
        }
        if (!clean.equals(store.coverName(id))) {
            return json(404, "cover not found");
        }
        File file = store.coverFile(id);
        if (file == null || !file.isFile()) {
            return json(404, "cover not found");
        }
        Response response = new Response();
        response.status = 200;
        response.contentType = store.coverMime(id).isEmpty()
                ? "image/jpeg" : store.coverMime(id);
        response.bytes = readFile(file);
        response.cacheControl = "no-cache";
        return response;
    }

    private Response audio(Request request, long id) throws Exception {
        File file = store.audioFile(id);
        return serveFileRange(request, file,
                mimeForAudio(store.mime(id), file == null ? "" : file.getName()), "no-cache");
    }

    private Response video(Request request, long id) throws Exception {
        return serveFileRange(request, store.videoFile(id), store.videoMime(id), "no-cache");
    }

    private Response serveFileRange(Request request, File file, String mime,
                                    String cacheControl) throws Exception {
        if (file == null || !file.isFile()) {
            return json(404, "file missing");
        }
        long size = file.length();
        long start = 0;
        long end = size - 1;
        int status = 200;

        String range = request.headers.get("range");
        if (range != null && range.startsWith("bytes=")) {
            String spec = range.substring("bytes=".length()).split(",")[0].trim();
            int dash = spec.indexOf('-');
            if (dash >= 0) {
                String left = spec.substring(0, dash).trim();
                String right = spec.substring(dash + 1).trim();
                try {
                    if (!left.isEmpty()) {
                        start = Long.parseLong(left);
                    } else if (!right.isEmpty()) {
                        long suffix = Long.parseLong(right);
                        start = Math.max(0, size - suffix);
                    }
                    if (!right.isEmpty() && !left.isEmpty()) {
                        end = Math.min(Long.parseLong(right), size - 1);
                    }
                    if (start < 0 || start >= size || end < start) {
                        Response invalid = new Response();
                        invalid.status = 416;
                        invalid.contentType = "text/plain; charset=utf-8";
                        invalid.bytes = new byte[0];
                        invalid.headers.put("Content-Range", "bytes */" + size);
                        return invalid;
                    }
                    status = 206;
                } catch (NumberFormatException ignored) {
                    start = 0;
                    end = size - 1;
                    status = 200;
                }
            }
        }

        Response response = new Response();
        response.status = status;
        response.contentType = mime == null || mime.isEmpty() ? "application/octet-stream" : mime;
        response.file = file;
        response.start = start;
        response.end = end;
        response.total = size;
        response.cacheControl = cacheControl;
        return response;
    }

    private static String mimeForAudio(String stored, String filename) {
        if (stored != null && !stored.isEmpty()) {
            return stored;
        }
        String name = filename.toLowerCase(Locale.ROOT);
        if (name.endsWith(".flac")) {
            return "audio/flac";
        }
        if (name.endsWith(".m4a") || name.endsWith(".aac")) {
            return "audio/mp4";
        }
        if (name.endsWith(".ogg") || name.endsWith(".oga")) {
            return "audio/ogg";
        }
        if (name.endsWith(".opus")) {
            return "audio/opus";
        }
        if (name.endsWith(".wav")) {
            return "audio/wav";
        }
        if (name.endsWith(".webm")) {
            return "audio/webm";
        }
        return "audio/mpeg";
    }

    private static byte[] readFile(File file) throws IOException {
        try (FileInputStream input = new FileInputStream(file)) {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[16 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) {
                output.write(buffer, 0, read);
            }
            return output.toByteArray();
        }
    }

    private static long idFromPath(String path) {
        String tail = path.substring(path.lastIndexOf('/') + 1);
        try {
            return Long.parseLong(tail);
        } catch (NumberFormatException error) {
            return 0;
        }
    }

    /* ------------------------------------------------------------------ */
    /* ответы                                                             */
    /* ------------------------------------------------------------------ */

    private static Response json(JSONObject payload) {
        return json(200, payload);
    }

    private static Response json(int status, JSONObject payload) {
        Response response = new Response();
        response.status = status;
        response.contentType = "application/json; charset=utf-8";
        response.bytes = payload.toString().getBytes(StandardCharsets.UTF_8);
        response.cacheControl = "no-store";
        return response;
    }

    private static Response json(int status, String message) {
        JSONObject payload = new JSONObject();
        try {
            payload.put("error", message);
        } catch (Exception ignored) {
            // ignore
        }
        return json(status, payload);
    }

    private static final class Request {
        String method = "GET";
        String path = "/";
        Map<String, String> query = new HashMap<>();
        Map<String, String> headers = new HashMap<>();
        byte[] body;
    }

    private static final class Response {
        int status = 200;
        String contentType = "application/json; charset=utf-8";
        String cacheControl = "no-store";
        byte[] bytes;
        File file;
        long start;
        long end;
        long total;
        Map<String, String> headers = new HashMap<>();
    }
}
