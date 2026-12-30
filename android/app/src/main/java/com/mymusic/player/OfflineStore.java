package com.mymusic.player;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Скачанные на телефон треки: аудио, обложки и небольшая база в JSON.
 * Основное место — общая папка Music/MyMusic, которую видно в файловом
 * менеджере и музыкальных плеерах. Если Android не даёт туда писать,
 * используется резервная папка приложения; старые загрузки из внутренней
 * памяти переносятся автоматически.
 */
public final class OfflineStore {

    private static final String FOLDER = "MyMusic";
    private static final String LEGACY_ROOT = "offline";
    private static final String META = "offline.json";

    private static OfflineStore instance;

    private final File root;
    private final File audioDir;
    private final File coverDir;
    private final File videoDir;
    private final File metaFile;
    private final JSONObject data;
    private final Object lock = new Object();
    private final Object scanLock = new Object();
    private final Object warmLock = new Object();
    private final List<Runnable> warmCallbacks = new ArrayList<>();
    private final boolean publicStorage;
    private Context appContext;
    private boolean batching;
    private boolean warming;
    private boolean warmed;
    private long dataVersion;
    private long doneCacheVersion = -1;
    private int doneCacheCount;
    private long lastReloadCheck;

    public static synchronized OfflineStore get(Context context) {
        if (instance == null) {
            instance = new OfflineStore(context.getApplicationContext());
            // Перенос старых загрузок и сканирование Music — в фоне, чтобы
            // запуск на старых телефонах не превращался в ANR.
            instance.warmUp(context, null);
        }
        return instance;
    }

    /**
     * Фоновая инициализация: перенос старых файлов, проверка целостности и
     * индексация Music/MyMusic. callback вызывается из фонового потока уже
     * после завершения — вызывающий сам решает, как вернуться в UI-поток.
     */
    public void warmUp(Context context, Runnable onDone) {
        final Context app = context == null || appContext == null
                ? appContext : context.getApplicationContext();
        synchronized (warmLock) {
            if (warmed) {
                if (onDone != null) onDone.run();
                return;
            }
            if (onDone != null) warmCallbacks.add(onDone);
            if (warming) return;
            warming = true;
        }
        Thread thread = new Thread(() -> {
            try {
                if (app != null) migrateLegacy(app);
                recoverInterrupted();
                if (app != null) refreshLocal(app);
            } catch (Throwable ignored) {
                // Проблемы со старой папкой не должны мешать слушать музыку.
            } finally {
                List<Runnable> callbacks;
                synchronized (warmLock) {
                    warmed = true;
                    warming = false;
                    callbacks = new ArrayList<>(warmCallbacks);
                    warmCallbacks.clear();
                }
                for (Runnable callback : callbacks) {
                    try {
                        callback.run();
                    } catch (RuntimeException ignored) {
                        // Один слушатель не должен ломать остальные.
                    }
                }
            }
        }, "mymusic-store-warmup");
        thread.setDaemon(true);
        thread.start();
    }

    public boolean isWarmed() {
        synchronized (warmLock) {
            return warmed;
        }
    }

    /** Сбрасывает синглтон, чтобы после выдачи разрешения перечитать папку. */
    public static synchronized void reset() {
        instance = null;
    }

    /** true, если загрузки лежат в общей папке Music/MyMusic. */
    public boolean isPublicStorage() {
        return publicStorage;
    }

    /** Путь, который пользователь видит в файловом менеджере. */
    public String downloadPath() {
        return root.getAbsolutePath();
    }

    /** Нужно ли пересоздать хранилище: например, после выдачи доступа к Music. */
    public static synchronized boolean needsReload(Context context) {
        if (instance == null) {
            return false;
        }
        // Не проверяем запись в Music на каждый onResume: это лишние
        // обращения к диску. Раз в полторы секунды достаточно.
        long now = System.currentTimeMillis();
        if (now - instance.lastReloadCheck < 1500) {
            return false;
        }
        instance.lastReloadCheck = now;
        return !instance.root.equals(chooseRoot(context.getApplicationContext()));
    }

    private static File publicRoot() {
        return new File(Environment.getExternalStoragePublicDirectory(
                Environment.DIRECTORY_MUSIC), FOLDER);
    }

    /**
     * Public Music доступна на Android 9 после WRITE_EXTERNAL_STORAGE, а на
     * Android 11+ — после «Доступа ко всем файлам». На Android 10 с обычными
     * разрешениями система не пускает в общую Music, поэтому там резервный
     * внешний каталог приложения.
     */
    private static File chooseRoot(Context context) {
        File music = publicRoot();
        if (writable(music)) {
            return music;
        }
        // На Android 10+ прямая запись в общую Music может быть запрещена
        // scoped storage, но там уже могут лежать скачанные/импортированные
        // файлы (после переустановки или со старой версии). Используем её как
        // корень для чтения, чтобы не "потерять" музыку.
        if (hasExistingStore(music)) {
            return music;
        }
        // На Android 9 общая Music недоступна без разрешения. Пока его нет,
        // остаёмся во внутренней папке: после выдачи разрешения её содержимое
        // переедет в Music/MyMusic одним переносом.
        if (Build.VERSION.SDK_INT <= 28) {
            return new File(context.getFilesDir(), LEGACY_ROOT);
        }
        File external = externalFallback(context);
        if (external != null && (writable(external) || hasExistingStore(external))) {
            return external;
        }
        return new File(context.getFilesDir(), LEGACY_ROOT);
    }

    private static boolean hasExistingStore(File dir) {
        if (dir == null || !dir.isDirectory()) {
            return false;
        }
        File meta = new File(dir, META);
        if (meta.isFile() && meta.length() > 0) {
            return true;
        }
        File audio = new File(dir, "audio");
        File[] files = audio.listFiles();
        return files != null && files.length > 0;
    }

    private static File externalFallback(Context context) {
        File external = context.getExternalFilesDir(Environment.DIRECTORY_MUSIC);
        return external == null ? null : new File(external, FOLDER);
    }

    private static boolean writable(File dir) {
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) {
                return false;
            }
            File probe = new File(dir, ".mymusic-write-test");
            try (FileOutputStream stream = new FileOutputStream(probe)) {
                stream.write(1);
            }
            //noinspection ResultOfMethodCallIgnored
            probe.delete();
            return true;
        } catch (Exception error) {
            return false;
        }
    }

    private OfflineStore(Context context) {
        appContext = context.getApplicationContext();
        root = chooseRoot(context);
        publicStorage = root.equals(publicRoot());
        audioDir = new File(root, "audio");
        coverDir = new File(root, "covers");
        videoDir = new File(root, "videos");
        metaFile = new File(root, META);
        //noinspection ResultOfMethodCallIgnored
        audioDir.mkdirs();
        //noinspection ResultOfMethodCallIgnored
        coverDir.mkdirs();
        //noinspection ResultOfMethodCallIgnored
        videoDir.mkdirs();

        JSONObject loaded = null;
        if (metaFile.isFile()) {
            try {
                loaded = new JSONObject(readText(metaFile));
            } catch (Exception ignored) {
                loaded = null;
            }
        }
        if (loaded == null) {
            loaded = new JSONObject();
        }
        data = loaded;
        try {
            if (!data.has("tracks") || data.optJSONObject("tracks") == null) {
                data.put("tracks", new JSONObject());
            }
            if (!data.has("videos") || data.optJSONObject("videos") == null) {
                data.put("videos", new JSONObject());
            }
            data.put("version", 1);
        } catch (JSONException ignored) {
            // org.json на Android практически не бросает исключения на put.
        }
        // migrateLegacy / recoverInterrupted / refreshLocal теперь выполняет
        // warmUp() в фоновом потоке (см. get()).
        warmed = false;
    }

    /**
     * Переносит скачанное из старой внутренней папки files/offline в новую.
     * Файлы копируются по одному и удаляются только после успешной проверки,
     * поэтому обновление не теряет уже скачанную музыку и не занимает место
     * двумя копиями сразу.
     */
    private void migrateLegacy(Context context) {
        File internal = new File(context.getFilesDir(), LEGACY_ROOT);
        migrateFrom(internal);
        // Резервная папка Android/data тоже может содержать старые загрузки:
        // например, если доступ к Music выдали уже после первых скачиваний.
        migrateFrom(externalFallback(context));
        // И наоборот: если доступ к Music отозвали, забираем файлы оттуда.
        migrateFrom(publicRoot());
        deleteEmpty(internal);
    }

    private void migrateFrom(File legacy) {
        if (legacy == null || !legacy.isDirectory() || legacy.equals(root)) {
            return;
        }
        migrateDir(new File(legacy, "audio"), audioDir);
        migrateDir(new File(legacy, "covers"), coverDir);
        migrateDir(new File(legacy, "videos"), videoDir);
        File legacyMeta = new File(legacy, META);
        if (legacyMeta.isFile()) {
            migrateMeta(legacyMeta);
        }
        deleteEmpty(legacy);
    }

    private static void migrateDir(File sourceDir, File targetDir) {
        File[] files = sourceDir.listFiles();
        if (files == null) {
            return;
        }
        //noinspection ResultOfMethodCallIgnored
        targetDir.mkdirs();
        for (File source : files) {
            if (!source.isFile()) {
                continue;
            }
            File target = new File(targetDir, source.getName());
            if (copyFile(source, target)) {
                //noinspection ResultOfMethodCallIgnored
                source.delete();
            }
        }
    }

    private void migrateMeta(File legacyMeta) {
        try {
            JSONObject old = new JSONObject(readText(legacyMeta));
            JSONObject oldTracks = old.optJSONObject("tracks");
            boolean complete = true;
            if (oldTracks != null) {
                synchronized (lock) {
                    JSONObject current = tracksLocked();
                    Iterator<String> keys = oldTracks.keys();
                    while (keys.hasNext()) {
                        String key = keys.next();
                        JSONObject entry = oldTracks.optJSONObject(key);
                        if (entry == null) {
                            continue;
                        }
                        if (!current.has(key)) {
                            current.put(key, new JSONObject(entry.toString()));
                        }
                        if ("done".equals(entry.optString("status"))) {
                            File audio = fileFor(entry.optString("audio_file", ""), audioDir);
                            if (audio == null || !audio.isFile() || audio.length() == 0) {
                                complete = false;
                            }
                        }
                    }
                    saveLocked();
                }
            } else {
                synchronized (lock) {
                    saveLocked();
                }
            }
            JSONObject oldVideos = old.optJSONObject("videos");
            if (oldVideos != null) {
                synchronized (lock) {
                    JSONObject current = videosLocked();
                    Iterator<String> keys = oldVideos.keys();
                    while (keys.hasNext()) {
                        String key = keys.next();
                        JSONObject entry = oldVideos.optJSONObject(key);
                        if (entry != null && !current.has(key)) {
                            current.put(key, new JSONObject(entry.toString()));
                        }
                    }
                    saveLocked();
                }
            }
            // Старый JSON удаляем только когда все файлы действительно
            // перенесены. Иначе следующий запуск повторит миграцию.
            if (complete && metaFile.isFile() && metaFile.length() > 0) {
                //noinspection ResultOfMethodCallIgnored
                legacyMeta.delete();
            }
        } catch (Exception ignored) {
            // Старый JSON останется на месте — попробуем в следующий запуск.
        }
    }

    private static boolean copyFile(File source, File target) {
        try {
            if (target.isFile() && target.length() == source.length()) {
                return true;
            }
            File parent = target.getParentFile();
            if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
                return false;
            }
            File temp = new File(parent, target.getName() + ".migrating");
            try (InputStream input = new FileInputStream(source);
                 OutputStream output = new FileOutputStream(temp)) {
                byte[] buffer = new byte[64 * 1024];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    output.write(buffer, 0, read);
                }
                output.flush();
            }
            if (temp.length() != source.length()) {
                //noinspection ResultOfMethodCallIgnored
                temp.delete();
                return false;
            }
            if (target.exists()) {
                //noinspection ResultOfMethodCallIgnored
                target.delete();
            }
            if (!temp.renameTo(target)) {
                //noinspection ResultOfMethodCallIgnored
                temp.delete();
                return false;
            }
            return true;
        } catch (Exception error) {
            return false;
        }
    }

    private static void deleteEmpty(File dir) {
        File[] files = dir.listFiles();
        if (files != null) {
            for (File file : files) {
                if (file.isDirectory()) {
                    deleteEmpty(file);
                }
            }
        }
        File[] left = dir.listFiles();
        if (left != null && left.length == 0) {
            //noinspection ResultOfMethodCallIgnored
            dir.delete();
        }
    }

    private String readText(File file) throws IOException {
        try (InputStreamReader reader = new InputStreamReader(
                new FileInputStream(file), StandardCharsets.UTF_8)) {
            StringBuilder builder = new StringBuilder();
            char[] buffer = new char[8192];
            int read;
            while ((read = reader.read(buffer)) != -1) {
                builder.append(buffer, 0, read);
            }
            return builder.toString();
        }
    }

    /** После падения процесса незавершённые загрузки снова становятся доступны для повтора. */
    private void recoverInterrupted() {
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            boolean changed = false;
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry == null) {
                    continue;
                }
                String status = entry.optString("status", "");
                if ("queued".equals(status) || "downloading".equals(status)) {
                    try {
                        entry.put("status", "error");
                        entry.put("error", "Загрузка была прервана");
                        entry.put("progress", 0);
                    } catch (JSONException ignored) {
                        // ignore
                    }
                    changed = true;
                } else if ("done".equals(status)) {
                    String localPath = entry.optString("local_path", "");
                    if (!localPath.isEmpty()) {
                        File local = new File(localPath);
                        if (!local.isFile()) {
                            tracks.remove(key);
                            changed = true;
                        }
                        continue;
                    }
                    File audio = fileFor(entry.optString("audio_file", ""), audioDir);
                    if (audio == null || !audio.isFile() || audio.length() == 0) {
                        tracks.remove(key);
                        changed = true;
                    }
                }
            }
            JSONObject videos = videosLocked();
            keys = videos.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = videos.optJSONObject(key);
                if (entry == null) {
                    continue;
                }
                String status = entry.optString("status", "");
                if ("queued".equals(status) || "downloading".equals(status)) {
                    try {
                        entry.put("status", "error");
                        entry.put("error", "Загрузка была прервана");
                        entry.put("progress", 0);
                    } catch (JSONException ignored) {
                        // ignore
                    }
                    changed = true;
                } else if ("done".equals(status)) {
                    File video = fileFor(entry.optString("video_file", ""), videoDir);
                    if (video == null || !video.isFile() || video.length() == 0) {
                        videos.remove(key);
                        changed = true;
                    }
                }
            }
            if (changed) {
                saveLocked();
            }
        }
    }

    private static final String[] AUDIO_EXTS = {
            "mp3", "m4a", "aac", "ogg", "oga", "opus", "flac", "wav", "webm", "wma"
    };

    /**
     * Индексирует аудиофайлы, лежащие в общей Music/MyMusic (и вложенных
     * папках). Файлы не копируются: запись в offline.json хранит local_path,
     * а плеер читает их по месту. Повторный вызов ничего не дублирует.
     */
    public interface RefreshCallback {
        void onRefreshed(int added);
    }

    /**
     * Сканирует Music/MyMusic в фоне. На больших библиотеках синхронный
     * вызов с UI-потока подвешивал приложение.
     */
    public void refreshLocalAsync(Context context, RefreshCallback callback) {
        final Context app = (context == null ? appContext : context).getApplicationContext();
        Thread thread = new Thread(() -> {
            int added = 0;
            try {
                if (app != null) added = refreshLocal(app);
            } catch (Throwable ignored) {
                // Ошибка чтения папки — просто не добавляем новые треки.
            }
            if (callback != null) {
                try {
                    callback.onRefreshed(added);
                } catch (RuntimeException ignored) {
                    // callback живёт своей жизнью.
                }
            }
        }, "mymusic-library-scan");
        thread.setDaemon(true);
        thread.start();
    }

    public int refreshLocal(Context context) {
        synchronized (scanLock) {
            return refreshLocalLocked(context);
        }
    }

    private int refreshLocalLocked(Context context) {
        // Текущая папка хранилища, а не только общая Music: на Android 10
        // приложение может работать в резервном каталоге, и скачанный туда
        // файл тоже должен появиться в офлайн-плеере.
        File dir = root;
        if (dir == null || !dir.isDirectory()) {
            return 0;
        }
        Map<String, MediaInfo> media = readMediaInfo(context, dir);
        int added = 0;
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Set<String> hidden = hiddenLocked();
            Set<String> knownPaths = new HashSet<>();
            Set<String> knownNames = new HashSet<>();
            long minId = 0;
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                JSONObject entry = tracks.optJSONObject(keys.next());
                if (entry == null) {
                    continue;
                }
                long id = entry.optLong("id", 0);
                if (id < minId) {
                    minId = id;
                }
                String localPath = entry.optString("local_path", "");
                if (!localPath.isEmpty()) {
                    knownPaths.add(localPath);
                }
                String nameKey = nameKey(entry.optString("artist", ""), entry.optString("title", ""));
                if (!nameKey.isEmpty()) {
                    knownNames.add(nameKey);
                }
            }

            List<File> files = new ArrayList<>();
            collectAudio(dir, files, 0);
            // Даже если система не даёт листинг папки, MediaStore знает пути
            // к проиндексированным аудиофайлам — добавляем их отдельно.
            Set<String> listed = new HashSet<>();
            for (File file : files) {
                listed.add(canonicalPath(file));
            }
            String managedAudio = new File(dir, "audio").getAbsolutePath() + File.separator;
            for (String mediaPath : media.keySet()) {
                if (mediaPath.startsWith(managedAudio)) {
                    // Это служебная папка загрузок приложения, а не «свалка».
                    continue;
                }
                if (!listed.contains(mediaPath)) {
                    File file = new File(mediaPath);
                    if (file.isFile() || media.containsKey(mediaPath)) {
                        files.add(file);
                    }
                }
            }
            for (File file : files) {
                String path = canonicalPath(file);
                if (path.isEmpty() || hidden.contains(path) || knownPaths.contains(path)) {
                    continue;
                }
                String ext = extension(file.getName());
                if (ext.isEmpty()) {
                    continue;
                }
                MediaInfo info = media.get(path);
                String artist = info == null ? "" : info.artist;
                String title = info == null ? "" : info.title;
                String album = info == null ? "" : info.album;
                long duration = info == null ? 0 : info.duration;
                long bytes = info != null && info.size > 0 ? info.size : file.length();
                if (bytes < 64 * 1024) {
                    continue;
                }
                if (title.isEmpty()) {
                    String base = stripExtension(file.getName());
                    int dash = base.indexOf(" - ");
                    if (dash > 0 && dash + 3 < base.length()) {
                        artist = base.substring(0, dash).trim();
                        title = base.substring(dash + 3).trim();
                    } else {
                        title = base.trim();
                    }
                }
                title = cleanTitle(title);
                if (title.isEmpty()) {
                    continue;
                }
                String nameKey = nameKey(artist, title);
                if (!nameKey.isEmpty() && knownNames.contains(nameKey)) {
                    // Такая песня уже есть в «Скачанном» — не плодим дубликаты.
                    continue;
                }
                long id = --minId;
                JSONObject entry = new JSONObject();
                try {
                    entry.put("id", id);
                    entry.put("title", title);
                    entry.put("artist", artist);
                    if (!album.isEmpty()) {
                        entry.put("album", album);
                    }
                    if (duration > 0) {
                        entry.put("duration", duration / 1000.0);
                    }
                    entry.put("status", "done");
                    entry.put("progress", 100);
                    entry.put("bytes", bytes);
                    entry.put("downloaded", bytes);
                    entry.put("total", bytes);
                    entry.put("audio_file", "");
                    entry.put("local_path", path);
                    entry.put("imported", true);
                    entry.put("ext", ext);
                    entry.put("mime", mimeFor(ext));
                    entry.put("cover_file", "");
                    entry.put("cover_mime", "");
                    entry.put("liked", false);
                    entry.put("disliked", false);
                    entry.put("play_count", 0);
                    entry.put("completed_plays", 0);
                    entry.put("skip_count", 0);
                    entry.put("last_played", 0);
                    entry.put("added_at", file.lastModified() / 1000.0);
                    tracks.put(String.valueOf(id), entry);
                } catch (JSONException ignored) {
                    continue;
                }
                knownPaths.add(path);
                if (!nameKey.isEmpty()) {
                    knownNames.add(nameKey);
                }
                added += 1;
            }
            if (added > 0) {
                saveLocked();
            }
        }
        return added;
    }

    private Set<String> hiddenLocked() {
        Set<String> result = new HashSet<>();
        JSONArray hidden = data.optJSONArray("hidden");
        if (hidden == null) {
            return result;
        }
        for (int i = 0; i < hidden.length(); i += 1) {
            String path = hidden.optString(i, "");
            if (!path.isEmpty()) {
                result.add(path);
            }
        }
        return result;
    }

    private void hideLocked(String path) {
        if (path == null || path.isEmpty()) {
            return;
        }
        try {
            JSONArray hidden = data.optJSONArray("hidden");
            if (hidden == null) {
                hidden = new JSONArray();
                data.put("hidden", hidden);
            }
            for (int i = 0; i < hidden.length(); i += 1) {
                if (path.equals(hidden.optString(i, ""))) {
                    return;
                }
            }
            hidden.put(path);
        } catch (JSONException ignored) {
            // ignore
        }
    }

    private static void collectAudio(File dir, List<File> out, int depth) {
        if (depth > 8) {
            return;
        }
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        for (File file : files) {
            String name = file.getName();
            if (name.startsWith(".")) {
                continue;
            }
            if (file.isDirectory()) {
                if ("audio".equals(name) || "covers".equals(name) || "videos".equals(name)) {
                    continue;
                }
                collectAudio(file, out, depth + 1);
            } else if (!extension(name).isEmpty()) {
                out.add(file);
            }
        }
    }

    private static Map<String, MediaInfo> readMediaInfo(Context context, File dir) {
        Map<String, MediaInfo> result = new HashMap<>();
        try {
            ContentResolver resolver = context.getContentResolver();
            String[] projection = {
                    MediaStore.Audio.Media.DATA,
                    MediaStore.Audio.Media.TITLE,
                    MediaStore.Audio.Media.ARTIST,
                    MediaStore.Audio.Media.ALBUM,
                    MediaStore.Audio.Media.DURATION,
                    MediaStore.Audio.Media.SIZE,
            };
            String selection = MediaStore.Audio.Media.DATA + " LIKE ?";
            String[] args = {dir.getAbsolutePath() + "/%"};
            try (Cursor cursor = resolver.query(
                    MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                    projection, selection, args, null)) {
                while (cursor != null && cursor.moveToNext()) {
                    String path = cursor.getString(0);
                    if (path == null || path.isEmpty()) {
                        continue;
                    }
                    MediaInfo info = new MediaInfo();
                    info.title = cleanTitle(cursor.getString(1));
                    info.artist = cleanValue(cursor.getString(2));
                    info.album = cleanValue(cursor.getString(3));
                    info.duration = cursor.getLong(4);
                    info.size = cursor.getLong(5);
                    result.put(path, info);
                }
            }
        } catch (Exception ignored) {
            // Без READ_MEDIA_AUDIO/доступа к файлам останутся имена файлов.
        }
        return result;
    }

    private static String cleanValue(String value) {
        if (value == null) {
            return "";
        }
        String text = value.trim();
        if (text.isEmpty() || "<unknown>".equalsIgnoreCase(text)) {
            return "";
        }
        return text;
    }

    private static String cleanTitle(String value) {
        if (value == null) {
            return "";
        }
        return value.trim().replaceFirst("\\s*\\[[A-Za-z0-9_-]{11}\\]\\s*$", "").trim();
    }

    public static String nameKey(String artist, String title) {
        String cleanArtist = normalize(artist);
        String cleanTitle = normalize(title);
        if (cleanTitle.isEmpty()) {
            return "";
        }
        return cleanArtist + "|" + cleanTitle;
    }

    private static String normalize(String value) {
        if (value == null) {
            return "";
        }
        return value.toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]+", "");
    }

    private static String canonicalPath(File file) {
        try {
            return file.getCanonicalPath();
        } catch (IOException error) {
            return file.getAbsolutePath();
        }
    }

    private static String stripExtension(String name) {
        int dot = name.lastIndexOf('.');
        return dot > 0 ? name.substring(0, dot) : name;
    }

    private static String extension(String name) {
        int dot = name.lastIndexOf('.');
        if (dot <= 0 || dot == name.length() - 1) {
            return "";
        }
        String ext = name.substring(dot + 1).toLowerCase(Locale.ROOT);
        for (String known : AUDIO_EXTS) {
            if (known.equals(ext)) {
                return ext;
            }
        }
        return "";
    }

    private static String mimeFor(String ext) {
        switch (ext) {
            case "m4a":
            case "aac":
                return "audio/mp4";
            case "ogg":
            case "oga":
                return "audio/ogg";
            case "opus":
                return "audio/opus";
            case "flac":
                return "audio/flac";
            case "wav":
                return "audio/wav";
            case "webm":
                return "audio/webm";
            case "wma":
                return "audio/x-ms-wma";
            default:
                return "audio/mpeg";
        }
    }

    private static final class MediaInfo {
        String title = "";
        String artist = "";
        String album = "";
        long duration;
        long size;
    }

    private JSONObject tracksLocked() {
        JSONObject tracks = data.optJSONObject("tracks");
        if (tracks == null) {            tracks = new JSONObject();
            try {
                data.put("tracks", tracks);
            } catch (JSONException ignored) {
                // ignore
            }
        }
        return tracks;
    }

    private JSONObject videosLocked() {
        JSONObject videos = data.optJSONObject("videos");
        if (videos == null) {
            videos = new JSONObject();
            try {
                data.put("videos", videos);
            } catch (JSONException ignored) {
                // ignore
            }
        }
        return videos;
    }

    private static JSONObject copy(JSONObject source) {
        if (source == null) {
            return null;
        }
        try {
            // Быстрое копирование без сериализации в строку и повторного
            // разбора — на больших фонотеках это заметно дешевле.
            String[] names = new String[source.length()];
            Iterator<String> keys = source.keys();
            int index = 0;
            while (keys.hasNext()) {
                names[index++] = keys.next();
            }
            return new JSONObject(source, names);
        } catch (JSONException error) {
            return null;
        }
    }

    public JSONObject entry(long id) {
        synchronized (lock) {
            return copy(tracksLocked().optJSONObject(String.valueOf(id)));
        }
    }

    public String status(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            return entry == null ? "none" : entry.optString("status", "none");
        }
    }

    public boolean isDone(long id) {
        return "done".equals(status(id));
    }

    /**
     * Запоминает метаданные и переводит трек в очередь.
     * Возвращает false, если трек уже скачан.
     */
    public boolean begin(JSONObject track, String ext) {
        long id = track.optLong("id", 0);
        if (id <= 0) {
            return false;
        }
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            String key = String.valueOf(id);
            JSONObject existing = tracks.optJSONObject(key);
            if (existing != null && "done".equals(existing.optString("status"))) {
                return false;
            }

            JSONObject entry = new JSONObject();
            String[] fields = {
                    "title", "artist", "album", "album_artist", "genre", "year",
                    "track_no", "disc_no", "duration", "bpm", "energy",
                    "danceability", "valence", "brightness", "loudness",
                    "key_index", "key_mode", "key",
            };
            for (String field : fields) {
                if (track.has(field)) {
                    try {
                        entry.put(field, track.opt(field));
                    } catch (JSONException ignored) {
                        // ignore
                    }
                }
            }
            try {
                entry.put("id", id);
                entry.put("ext", ext);
                entry.put("status", "queued");
                entry.put("progress", 0);
                entry.put("downloaded", 0);
                entry.put("total", track.optLong("file_size", 0));
                entry.put("error", "");
                entry.put("mime", "");
                entry.put("cover_mime", "");
                entry.put("audio_file", "");
                entry.put("cover_file", "");
                entry.put("remote_audio", track.optString("audio_url", ""));
                entry.put("remote_cover", track.optString("cover_url", ""));
                entry.put("liked", existing != null
                        ? existing.optBoolean("liked", track.optBoolean("liked", false))
                        : track.optBoolean("liked", false));
                entry.put("disliked", existing != null
                        ? existing.optBoolean("disliked", false) : false);
                entry.put("play_count", existing != null ? existing.optLong("play_count", 0) : 0);
                entry.put("completed_plays", existing != null ? existing.optLong("completed_plays", 0) : 0);
                entry.put("skip_count", existing != null ? existing.optLong("skip_count", 0) : 0);
                entry.put("last_played", existing != null ? existing.optDouble("last_played", 0) : 0);
                entry.put("added_at", existing != null
                        ? existing.optDouble("added_at", now()) : now());
                tracks.put(key, entry);
            } catch (JSONException ignored) {
                return false;
            }
            if (!batching) {
                saveLocked();
            }
            return true;
        }
    }

    /**
     * Пакетная постановка в очередь: при скачивании сотен треков метаданные
     * пишутся на диск один раз, а не после каждого трека.
     */
    public void beginBatch() {
        synchronized (lock) {
            batching = true;
        }
    }

    public void endBatch() {
        synchronized (lock) {
            batching = false;
            saveLocked();
        }
    }

    public void setProgress(long id, long downloaded, long total) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("downloaded", Math.max(0, downloaded));
                entry.put("total", Math.max(0, total));
                entry.put("progress", total > 0
                        ? Math.min(100, (int) Math.round(downloaded * 100.0 / total)) : -1);
            } catch (JSONException ignored) {
                // ignore
            }
        }
    }

    public void markDownloading(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "downloading");
                entry.put("error", "");
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void complete(long id, String audioFile, String coverFile, long bytes,
                         String mime, String coverMime) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "done");
                entry.put("progress", 100);
                entry.put("downloaded", bytes);
                entry.put("total", bytes);
                entry.put("bytes", bytes);
                entry.put("error", "");
                entry.put("audio_file", audioFile == null ? "" : audioFile);
                entry.put("cover_file", coverFile == null ? "" : coverFile);
                entry.put("mime", mime == null ? "" : mime);
                entry.put("cover_mime", coverMime == null ? "" : coverMime);
                entry.put("finished_at", now());
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void fail(long id, String message) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "error");
                entry.put("error", message == null ? "Не удалось скачать" : message);
                entry.put("progress", 0);
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void remove(long id) {
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            String key = String.valueOf(id);
            JSONObject entry = tracks.optJSONObject(key);
            if (entry != null) {
                if (entry.optBoolean("imported", false)) {
                    // Файл пользователя не удаляем — только убираем из приложения.
                    hideLocked(entry.optString("local_path", ""));
                }
                deleteEntryFilesLocked(entry);
                tracks.remove(key);
                saveLocked();
            }
        }
    }

    public void clearAll() {
        synchronized (lock) {
            JSONObject videos = videosLocked();
            Iterator<String> videoKeys = videos.keys();
            List<String> videoList = new ArrayList<>();
            while (videoKeys.hasNext()) {
                videoList.add(videoKeys.next());
            }
            for (String key : videoList) {
                JSONObject entry = videos.optJSONObject(key);
                if (entry != null) {
                    File file = fileFor(entry.optString("video_file", ""), videoDir);
                    if (file != null) {
                        //noinspection ResultOfMethodCallIgnored
                        file.delete();
                    }
                }
                videos.remove(key);
            }
            deleteChildren(videoDir);
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            List<String> list = new ArrayList<>();
            while (keys.hasNext()) {
                list.add(keys.next());
            }
            for (String key : list) {
                JSONObject entry = tracks.optJSONObject(key);
                if (entry != null) {
                    if (entry.optBoolean("imported", false)) {
                        hideLocked(entry.optString("local_path", ""));
                    }
                    deleteEntryFilesLocked(entry);
                }
                tracks.remove(key);
            }
            deleteChildren(audioDir);
            deleteChildren(coverDir);
            saveLocked();
        }
    }

    private void deleteEntryFilesLocked(JSONObject entry) {
        File audio = fileFor(entry.optString("audio_file", ""), audioDir);
        if (audio != null) {
            //noinspection ResultOfMethodCallIgnored
            audio.delete();
        }
        File cover = fileFor(entry.optString("cover_file", ""), coverDir);
        if (cover != null) {
            //noinspection ResultOfMethodCallIgnored
            cover.delete();
        }
        long id = entry.optLong("id", 0);
        if (id > 0) {
            deletePartFiles(audioDir, String.valueOf(id));
            deletePartFiles(coverDir, String.valueOf(id));
        }
    }

    private static void deletePartFiles(File dir, String prefix) {
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        for (File file : files) {
            if (file.getName().startsWith(prefix + ".")) {
                //noinspection ResultOfMethodCallIgnored
                file.delete();
            }
        }
    }

    private static void deleteChildren(File dir) {
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        for (File file : files) {
            //noinspection ResultOfMethodCallIgnored
            file.delete();
        }
    }

    public File audioFile(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null || !"done".equals(entry.optString("status"))) {
                return null;
            }
            String localPath = entry.optString("local_path", "");
            if (!localPath.isEmpty()) {
                File local = new File(localPath);
                return local.isFile() ? local : null;
            }
            return fileFor(entry.optString("audio_file", ""), audioDir);
        }
    }

    public File audioPartFile(long id, String ext) {
        return new File(audioDir, id + "." + safeExt(ext) + ".part");
    }

    public File audioTargetFile(long id, String ext) {
        return new File(audioDir, id + "." + safeExt(ext));
    }

    public File coverPartFile(long id) {
        return new File(coverDir, id + ".jpg.part");
    }

    public File coverTargetFile(long id) {
        return new File(coverDir, id + ".jpg");
    }

    private static String safeExt(String ext) {
        if (ext == null) {
            return "mp3";
        }
        String value = ext.toLowerCase().replaceAll("[^a-z0-9]", "");
        return value.isEmpty() ? "mp3" : value;
    }

    public File coverFile(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return null;
            }
            return fileFor(entry.optString("cover_file", ""), coverDir);
        }
    }

    public String coverName(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            return entry == null ? "" : entry.optString("cover_file", "");
        }
    }

    public String mime(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            return entry == null ? "" : entry.optString("mime", "");
        }
    }

    public String coverMime(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            return entry == null ? "" : entry.optString("cover_mime", "");
        }
    }

    private static File fileFor(String name, File base) {
        if (name == null || name.isEmpty() || name.contains("/") || name.contains("\\")) {
            return null;
        }
        File file = new File(base, name);
        try {
            String basePath = base.getCanonicalPath();
            String filePath = file.getCanonicalPath();
            if (!filePath.startsWith(basePath + File.separator)) {
                return null;
            }
        } catch (IOException error) {
            return null;
        }
        return file;
    }

    public List<JSONObject> doneTracks() {
        return listByStatus("done");
    }

    /** Есть ли уже локальная копия этой песни (в том числе импортированная из Music/MyMusic). */
    public boolean hasLocalMatch(String artist, String title) {
        String key = nameKey(artist, title);
        if (key.isEmpty()) {
            return false;
        }
        return doneNameKeys().contains(key);
    }

    /**
     * Снимок нормализованных «исполнитель|название» всех скачанных треков.
     * Позволяет проверить пачку треков за один проход, а не O(n²).
     */
    public Set<String> doneNameKeys() {
        Set<String> result = new HashSet<>();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                JSONObject entry = tracks.optJSONObject(keys.next());
                if (entry == null || !"done".equals(entry.optString("status"))) {
                    continue;
                }
                String key = nameKey(
                        entry.optString("artist", ""), entry.optString("title", ""));
                if (!key.isEmpty()) {
                    result.add(key);
                }
            }
        }
        return result;
    }

    public List<JSONObject> listByStatus(String status) {
        List<JSONObject> result = new ArrayList<>();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                JSONObject entry = tracks.optJSONObject(keys.next());
                if (entry == null) {
                    continue;
                }
                if (status != null && !status.equals(entry.optString("status"))) {
                    continue;
                }
                JSONObject item = copy(entry);
                if (item != null) {
                    result.add(item);
                }
            }
        }
        result.sort(new Comparator<JSONObject>() {
            @Override
            public int compare(JSONObject left, JSONObject right) {
                int byAdded = Double.compare(
                        right.optDouble("added_at", 0), left.optDouble("added_at", 0));
                if (byAdded != 0) {
                    return byAdded;
                }
                return Long.compare(left.optLong("id", 0), right.optLong("id", 0));
            }
        });
        return result;
    }

    public int doneCount() {
        synchronized (lock) {
            if (doneCacheVersion == dataVersion) {
                return doneCacheCount;
            }
            int count = 0;
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                JSONObject entry = tracks.optJSONObject(keys.next());
                if (entry != null && "done".equals(entry.optString("status"))) {
                    count += 1;
                }
            }
            doneCacheCount = count;
            doneCacheVersion = dataVersion;
            return count;
        }
    }

    public long doneBytes() {
        long bytes = 0;
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                JSONObject entry = tracks.optJSONObject(keys.next());
                if (entry != null && "done".equals(entry.optString("status"))) {
                    bytes += Math.max(0, entry.optLong("bytes", entry.optLong("downloaded", 0)));
                }
            }
        }
        return bytes;
    }

    public void setLiked(long id, boolean liked) {
        setLiked(id, liked, true);
    }

    /** @param markDirty true когда лайк поставлен локально (офлайн) и его надо отправить на сервер. */
    public void setLiked(long id, boolean liked, boolean markDirty) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("liked", liked);
                if (liked) {
                    entry.put("disliked", false);
                    entry.remove("disliked_dirty");
                }
                if (markDirty && id > 0) {
                    entry.put("liked_dirty", true);
                } else if (id > 0) {
                    entry.remove("liked_dirty");
                }
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void setDisliked(long id, boolean disliked, boolean markDirty) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("disliked", disliked);
                if (disliked) {
                    entry.put("liked", false);
                    entry.remove("liked_dirty");
                }
                if (markDirty && id > 0) {
                    entry.put("disliked_dirty", true);
                } else if (id > 0) {
                    entry.remove("disliked_dirty");
                }
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public String dislikedDirtyJson() {
        JSONArray items = new JSONArray();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry == null || !entry.optBoolean("disliked_dirty", false)) continue;
                try {
                    long id = Long.parseLong(key);
                    if (id > 0) items.put(new JSONObject().put("id", id)
                            .put("disliked", entry.optBoolean("disliked", false)));
                } catch (Exception ignored) { }
            }
        }
        return items.toString();
    }

    public void clearDislikedDirty(String idsJson) {
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            boolean changed = false;
            try {
                JSONArray ids = new JSONArray(idsJson == null ? "[]" : idsJson);
                for (int i = 0; i < ids.length(); i++) {
                    long id = ids.optLong(i, 0);
                    if (id <= 0) continue;
                    JSONObject entry = tracks.optJSONObject(String.valueOf(id));
                    if (entry != null && entry.optBoolean("disliked_dirty", false)) {
                        entry.remove("disliked_dirty");
                        changed = true;
                    }
                }
            } catch (Exception ignored) { return; }
            if (changed) saveLocked();
        }
    }

    public String dislikedIdsJson() {
        JSONArray ids = new JSONArray();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry != null && entry.optBoolean("disliked", false)) {
                    try { ids.put(Long.parseLong(key)); } catch (NumberFormatException ignored) { }
                }
            }
        }
        return ids.toString();
    }

    public void applyServerDislikedIds(String idsJson) {
        HashSet<Long> disliked = new HashSet<Long>();
        try {
            JSONArray ids = new JSONArray(idsJson == null ? "[]" : idsJson);
            for (int i = 0; i < ids.length(); i++) {
                long id = ids.optLong(i, 0);
                if (id > 0) disliked.add(id);
            }
        } catch (Exception ignored) { return; }
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            boolean changed = false;
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry == null || entry.optBoolean("disliked_dirty", false)) continue;
                long id;
                try { id = Long.parseLong(key); } catch (NumberFormatException e) { continue; }
                if (id <= 0) continue;
                boolean want = disliked.contains(id);
                if (entry.optBoolean("disliked", false) != want) {
                    try {
                        entry.put("disliked", want);
                        if (want) entry.put("liked", false);
                        changed = true;
                    } catch (JSONException ignored) { }
                }
            }
            if (changed) saveLocked();
        }
    }

    /** Лайки, изменённые офлайн и ещё не отправленные на сервер. */
    public String likedDirtyJson() {
        JSONArray items = new JSONArray();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry == null || !entry.optBoolean("liked_dirty", false)) {
                    continue;
                }
                try {
                    long id = Long.parseLong(key);
                    if (id > 0) items.put(new JSONObject()
                            .put("id", id)
                            .put("liked", entry.optBoolean("liked", false)));
                } catch (Exception ignored) {
                    // ignore
                }
            }
        }
        return items.toString();
    }

    /** Помечает лайки как синхронизированные с сервером. */
    public void clearLikedDirty(String idsJson) {
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            boolean changed = false;
            try {
                JSONArray ids = new JSONArray(idsJson == null ? "[]" : idsJson);
                for (int i = 0; i < ids.length(); i++) {
                    long id = ids.optLong(i, 0);
                    if (id <= 0) continue;
                    JSONObject entry = tracks.optJSONObject(String.valueOf(id));
                    if (entry != null && entry.optBoolean("liked_dirty", false)) {
                        entry.remove("liked_dirty");
                        changed = true;
                    }
                }
            } catch (Exception ignored) {
                return;
            }
            if (changed) saveLocked();
        }
    }

    /** Все локально лайкнутые id (для мержа при входе в онлайн). */
    public String likedIdsJson() {
        JSONArray ids = new JSONArray();
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry != null && entry.optBoolean("liked", false)) {
                    try { ids.put(Long.parseLong(key)); } catch (NumberFormatException ignored) { }
                }
            }
        }
        return ids.toString();
    }

    /**
     * Применяет лайки с сервера к локальным скачанным трекам.
     * Не трогает записи с liked_dirty (их нужно отправить на сервер первым).
     */
    public void applyServerLikedIds(String idsJson) {
        HashSet<Long> liked = new HashSet<Long>();
        try {
            JSONArray ids = new JSONArray(idsJson == null ? "[]" : idsJson);
            for (int i = 0; i < ids.length(); i++) {
                long id = ids.optLong(i, 0);
                if (id > 0) liked.add(id);
            }
        } catch (Exception ignored) {
            return;
        }
        synchronized (lock) {
            JSONObject tracks = tracksLocked();
            Iterator<String> keys = tracks.keys();
            boolean changed = false;
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = tracks.optJSONObject(key);
                if (entry == null || entry.optBoolean("liked_dirty", false)) continue;
                long id;
                try { id = Long.parseLong(key); } catch (NumberFormatException e) { continue; }
                if (id <= 0) continue;
                boolean want = liked.contains(id);
                if (entry.optBoolean("liked", false) != want) {
                    try {
                        entry.put("liked", want);
                        if (want) entry.put("disliked", false);
                        changed = true;
                    } catch (JSONException ignored) { }
                }
            }
            if (changed) saveLocked();
        }
    }

    public void recordPlay(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("play_count", entry.optLong("play_count", 0) + 1);
                entry.put("last_played", now());
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void finishPlay(long id, boolean completed) {
        if (!completed) return;
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) return;
            try {
                entry.put("completed_plays", entry.optLong("completed_plays", 0) + 1);
            } catch (JSONException ignored) { }
            saveLocked();
        }
    }

    public void recordSkip(long id) {
        synchronized (lock) {
            JSONObject entry = tracksLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("skip_count", entry.optLong("skip_count", 0) + 1);
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    /** Метаданные локальных треков для подмешивания в онлайн-режиме. */
    public String localTracksJson(String baseUrl) {
        String base = baseUrl == null ? "" : baseUrl;
        while (base.endsWith("/")) base = base.substring(0, base.length() - 1);
        JSONArray out = new JSONArray();
        synchronized (lock) {
            JSONObject source = tracksLocked();
            Iterator<String> keys = source.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = source.optJSONObject(key);
                if (entry == null || !"done".equals(entry.optString("status"))) continue;
                try {
                    JSONObject track = new JSONObject();
                    String[] fields = {"id", "title", "artist", "album", "album_artist", "genre", "year",
                            "track_no", "disc_no", "duration", "bpm", "energy", "danceability",
                            "valence", "brightness", "loudness", "key_index", "key_mode", "key",
                            "play_count", "completed_plays", "last_played", "skip_count", "added_at"};
                    for (String field : fields) {
                        if (entry.has(field)) track.put(field, entry.opt(field));
                    }
                    long id = entry.optLong("id", 0);
                    track.put("liked", entry.optBoolean("liked", false));
                    track.put("disliked", entry.optBoolean("disliked", false));
                    String cover = entry.optString("cover_file", "");
                    track.put("cover_url", cover.isEmpty() ? "" : base + "/api/cover/" + cover);
                    track.put("audio_url", base + "/api/audio/" + id);
                    track.put("ext", entry.optString("ext", ""));
                    track.put("file_size", entry.optLong("bytes", entry.optLong("downloaded", 0)));
                    track.put("offline", true);
                    track.put("local", true);
                    track.put("imported", entry.optBoolean("imported", false));
                    out.put(track);
                } catch (JSONException ignored) { }
            }
        }
        return out.toString();
    }

    /** Состояние загрузок для веб-интерфейса. */
    public String statusJson() {
        JSONObject result = new JSONObject();
        JSONObject active = new JSONObject();
        JSONArray doneIds = new JSONArray();
        int done = 0;
        long bytes = 0;
        synchronized (lock) {
            JSONObject source = tracksLocked();
            Iterator<String> keys = source.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = source.optJSONObject(key);
                if (entry == null) {
                    continue;
                }
                String status = entry.optString("status", "none");
                if ("done".equals(status)) {
                    done += 1;
                    bytes += Math.max(0,
                            entry.optLong("bytes", entry.optLong("downloaded", 0)));
                    // Для готовых треков интерфейсу достаточно id и статуса:
                    // не раздуваем ответ прогрессом и ошибками.
                    try {
                        doneIds.put(Long.parseLong(key));
                    } catch (NumberFormatException ignored) {
                        // Некорректный ключ — пропускаем.
                    }
                    continue;
                }
                try {
                    active.put(key, new JSONObject()
                            .put("status", status)
                            .put("progress", entry.optInt("progress", 0))
                            .put("downloaded", entry.optLong("downloaded", 0))
                            .put("total", entry.optLong("total", 0))
                            .put("error", entry.optString("error", "")));
                } catch (JSONException ignored) {
                    // ignore
                }
            }
        }
        JSONObject activeVideos = new JSONObject();
        JSONArray doneVideoIds = new JSONArray();
        int doneVideos = 0;
        synchronized (lock) {
            JSONObject source = videosLocked();
            Iterator<String> keys = source.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                JSONObject entry = source.optJSONObject(key);
                if (entry == null) {
                    continue;
                }
                String status = entry.optString("status", "none");
                if ("done".equals(status)) {
                    doneVideos += 1;
                    try {
                        doneVideoIds.put(Long.parseLong(key));
                    } catch (NumberFormatException ignored) {
                        // ignore
                    }
                    continue;
                }
                try {
                    activeVideos.put(key, new JSONObject()
                            .put("status", status)
                            .put("progress", entry.optInt("progress", 0))
                            .put("downloaded", entry.optLong("downloaded", 0))
                            .put("total", entry.optLong("total", 0))
                            .put("error", entry.optString("error", "")));
                } catch (JSONException ignored) {
                    // ignore
                }
            }
        }
        try {
            result.put("tracks", active);
            result.put("done", doneIds);
            result.put("count", done);
            result.put("bytes", bytes);
            result.put("videos", activeVideos);
            result.put("video_done", doneVideoIds);
            result.put("video_count", doneVideos);
        } catch (JSONException ignored) {
            // ignore
        }
        return result.toString();
    }

    private void saveLocked() {
        dataVersion += 1;
        try {
            //noinspection ResultOfMethodCallIgnored
            root.mkdirs();
            File temp = new File(root, META + ".tmp");
            try (OutputStreamWriter writer = new OutputStreamWriter(
                    new FileOutputStream(temp), StandardCharsets.UTF_8)) {
                writer.write(data.toString());
            }
            if (!temp.renameTo(metaFile)) {
                // На некоторых ФС rename поверх существующего файла не работает.
                //noinspection ResultOfMethodCallIgnored
                metaFile.delete();
                //noinspection ResultOfMethodCallIgnored
                temp.renameTo(metaFile);
            }
        } catch (Exception ignored) {
            // Нечего делать: при следующем изменении попробуем снова.
        }
    }

    // --- видео ---------------------------------------------------------

    /** Запись о видео для веб-интерфейса (совпадает с полями сервера). */
    public JSONObject videoJson(long id) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null || !"done".equals(entry.optString("status"))) {
                return null;
            }
            JSONObject result = copy(entry);
            if (result == null) {
                return null;
            }
            File file = videoFile(id);
            try {
                result.put("id", id);
                result.put("title", entry.optString("title", "Видео"));
                result.put("channel", entry.optString("channel", ""));
                result.put("source_url", entry.optString("source_url", ""));
                result.put("duration", entry.optDouble("duration", 0));
                result.put("size", file == null ? 0 : file.length());
                result.put("thumbnail", entry.optString("thumbnail", ""));
                result.put("added_at", entry.optDouble("added_at", now()));
                result.put("play_count", entry.optLong("play_count", 0));
                result.put("last_played", entry.optDouble("last_played", 0));
            } catch (JSONException ignored) {
                // ignore
            }
            return result;
        }
    }

    public boolean beginVideo(JSONObject video, String ext) {
        long id = video.optLong("id", 0);
        if (id <= 0) {
            return false;
        }
        synchronized (lock) {
            JSONObject videos = videosLocked();
            String key = String.valueOf(id);
            JSONObject existing = videos.optJSONObject(key);
            if (existing != null && "done".equals(existing.optString("status"))) {
                return false;
            }
            JSONObject entry = new JSONObject();
            String[] fields = {"title", "channel", "source_url", "duration", "thumbnail"};
            for (String field : fields) {
                if (video.has(field)) {
                    try {
                        entry.put(field, video.opt(field));
                    } catch (JSONException ignored) {
                        // ignore
                    }
                }
            }
            try {
                entry.put("id", id);
                entry.put("ext", ext);
                entry.put("status", "queued");
                entry.put("progress", 0);
                entry.put("downloaded", 0);
                entry.put("total", video.optLong("size", 0));
                entry.put("error", "");
                entry.put("mime", "");
                entry.put("video_file", "");
                entry.put("remote_video", video.optString("download_url", ""));
                entry.put("play_count", existing != null ? existing.optLong("play_count", 0) : 0);
                entry.put("last_played", existing != null ? existing.optDouble("last_played", 0) : 0);
                entry.put("added_at", existing != null
                        ? existing.optDouble("added_at", now()) : now());
                videos.put(key, entry);
            } catch (JSONException ignored) {
                return false;
            }
            if (!batching) {
                saveLocked();
            }
            return true;
        }
    }

    public void setVideoProgress(long id, long downloaded, long total) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("downloaded", Math.max(0, downloaded));
                entry.put("total", Math.max(0, total));
                entry.put("progress", total > 0
                        ? Math.min(100, (int) Math.round(downloaded * 100.0 / total)) : -1);
            } catch (JSONException ignored) {
                // ignore
            }
        }
    }

    public void markVideoDownloading(long id) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "downloading");
                entry.put("error", "");
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void completeVideo(long id, String videoFile, long bytes, String mime) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "done");
                entry.put("progress", 100);
                entry.put("downloaded", bytes);
                entry.put("total", bytes);
                entry.put("bytes", bytes);
                entry.put("error", "");
                entry.put("video_file", videoFile == null ? "" : videoFile);
                entry.put("mime", mime == null ? "video/mp4" : mime);
                entry.put("finished_at", now());
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void failVideo(long id, String message) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("status", "error");
                entry.put("error", message == null ? "Не удалось скачать" : message);
                entry.put("progress", 0);
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    public void removeVideo(long id) {
        synchronized (lock) {
            JSONObject videos = videosLocked();
            String key = String.valueOf(id);
            JSONObject entry = videos.optJSONObject(key);
            if (entry == null) {
                return;
            }
            File file = fileFor(entry.optString("video_file", ""), videoDir);
            if (file != null) {
                //noinspection ResultOfMethodCallIgnored
                file.delete();
            }
            videos.remove(key);
            saveLocked();
        }
    }

    public File videoFile(long id) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null || !"done".equals(entry.optString("status"))) {
                return null;
            }
            return fileFor(entry.optString("video_file", ""), videoDir);
        }
    }

    public File videoPartFile(long id, String ext) {
        return new File(videoDir, id + "." + safeVideoExt(ext) + ".part");
    }

    public File videoTargetFile(long id, String ext) {
        return new File(videoDir, id + "." + safeVideoExt(ext));
    }

    private static String safeVideoExt(String ext) {
        if (ext == null) {
            return "mp4";
        }
        String value = ext.toLowerCase().replaceAll("[^a-z0-9]", "");
        return value.isEmpty() ? "mp4" : value;
    }

    public String videoMime(long id) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return "video/mp4";
            }
            String mime = entry.optString("mime", "");
            if (mime.startsWith("video/")) {
                return mime;
            }
            String name = entry.optString("video_file", "").toLowerCase(Locale.ROOT);
            if (name.endsWith(".webm")) {
                return "video/webm";
            }
            return "video/mp4";
        }
    }

    public List<JSONObject> doneVideos() {
        List<JSONObject> result = new ArrayList<>();
        synchronized (lock) {
            JSONObject videos = videosLocked();
            Iterator<String> keys = videos.keys();
            while (keys.hasNext()) {
                JSONObject entry = videos.optJSONObject(keys.next());
                if (entry == null || !"done".equals(entry.optString("status"))) {
                    continue;
                }
                JSONObject item = videoJson(entry.optLong("id", 0));
                if (item != null) {
                    result.add(item);
                }
            }
        }
        result.sort(new Comparator<JSONObject>() {
            @Override
            public int compare(JSONObject left, JSONObject right) {
                return Double.compare(right.optDouble("added_at", 0),
                        left.optDouble("added_at", 0));
            }
        });
        return result;
    }

    public int videoCount() {
        int count = 0;
        synchronized (lock) {
            JSONObject videos = videosLocked();
            Iterator<String> keys = videos.keys();
            while (keys.hasNext()) {
                JSONObject entry = videos.optJSONObject(keys.next());
                if (entry != null && "done".equals(entry.optString("status"))) {
                    count += 1;
                }
            }
        }
        return count;
    }

    public void recordVideoPlay(long id) {
        synchronized (lock) {
            JSONObject entry = videosLocked().optJSONObject(String.valueOf(id));
            if (entry == null) {
                return;
            }
            try {
                entry.put("play_count", entry.optLong("play_count", 0) + 1);
                entry.put("last_played", now());
            } catch (JSONException ignored) {
                // ignore
            }
            saveLocked();
        }
    }

    private static double now() {
        return System.currentTimeMillis() / 1000.0;
    }
}
